"""LLM providers for invoice extraction, through LangChain.

Switch providers in .env, no code change:

    LLM_PROVIDER=gemini                 # gemini | groq | openrouter | none
    GEMINI_MODEL= GROQ_MODEL= OPENROUTER_MODEL=   # model per provider; blank = default below
    LLM_FALLBACK_PROVIDERS=groq         # optional, tried in order

Every provider is wrapped with ``with_structured_output(LLMExtraction)`` so the rest of the
pipeline always receives the same validated Pydantic object, whichever model produced it.
"""

from dataclasses import dataclass
from functools import lru_cache

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.runnables import Runnable

from app.core.config import LLM_PROVIDERS, settings
from app.extraction.schemas import LLMExtraction

SUPPORTED = LLM_PROVIDERS

# Defaults: common models, each verified with a live extraction on a free key (Dec 2026).
# Free models get retired or rate-limited: override with GEMINI_MODEL / GROQ_MODEL / OPENROUTER_MODEL.
DEFAULT_MODEL = {
    "gemini": "gemini-3.5-flash",
    "groq": "openai/gpt-oss-120b",
    "openrouter": "nvidia/nemotron-3.5-super-vl:free",
}
# How each provider returns structured output most reliably:
#   gemini     - native JSON schema (response_schema)
#   groq       - tool calling (works across Groq models; strict json_schema only on some)
#   openrouter - tool calling (free models differ; most support tools, fewer json_schema)
DEFAULT_METHOD = {"gemini": "json_schema", "groq": "function_calling", "openrouter": "function_calling"}


class ProviderConfigError(ValueError):
    pass


@dataclass(frozen=True)
class ProviderSpec:
    name: str
    model: str
    method: str

    @property
    def label(self) -> str:
        return f"{self.name}:{self.model}"


def _spec(name: str, primary: bool) -> ProviderSpec:
    model = (getattr(settings, f"{name}_model", "")
             or (settings.llm_model if primary else "")
             or DEFAULT_MODEL[name])
    method = settings.llm_structured_method or DEFAULT_METHOD[name]
    return ProviderSpec(name=name, model=model, method=method)


def provider_chain() -> list[ProviderSpec]:
    """Main provider then fallbacks, skipping duplicates and providers without an API key.

    Model per provider: GEMINI_MODEL / GROQ_MODEL / OPENROUTER_MODEL, else (main provider only)
    the legacy LLM_MODEL, else the default in DEFAULT_MODEL.
    """
    if settings.llm_provider == "none":
        return []
    names = [settings.llm_provider, *settings.llm_fallback_providers]
    chain: list[ProviderSpec] = []
    for i, name in enumerate(names):
        if name in ("", "none") or name in {c.name for c in chain}:
            continue
        if settings.provider_key(name):
            chain.append(_spec(name, primary=(i == 0)))
    return chain


def build_chat_model(spec: ProviderSpec) -> BaseChatModel:
    """Create the LangChain chat model. SDK-level retries are off: app.core.retry handles them."""
    key = settings.provider_key(spec.name)
    temp = settings.llm_temperature
    if spec.name == "gemini":
        from langchain_google_genai import ChatGoogleGenerativeAI

        kw = {} if temp is None else {"temperature": temp}
        return ChatGoogleGenerativeAI(model=spec.model, google_api_key=key, max_retries=0,
                                      timeout=settings.llm_timeout_seconds, **kw)
    if spec.name == "groq":
        from langchain_groq import ChatGroq

        return ChatGroq(model=spec.model, api_key=key, temperature=0.0 if temp is None else temp,
                        max_retries=0, timeout=settings.llm_timeout_seconds)
    if spec.name == "openrouter":
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(model=spec.model, api_key=key, base_url=settings.openrouter_base_url,
                          temperature=0.0 if temp is None else temp, max_retries=0,
                          timeout=settings.llm_timeout_seconds,
                          default_headers={"X-Title": settings.app_name})
    raise ProviderConfigError(f"Unknown LLM provider '{spec.name}'")


@lru_cache(maxsize=16)
def structured_extractor(spec: ProviderSpec) -> Runnable:
    """Chat model -> {"raw": AIMessage, "parsed": LLMExtraction | None, "parsing_error": ...}."""
    return build_chat_model(spec).with_structured_output(LLMExtraction, method=spec.method, include_raw=True)
