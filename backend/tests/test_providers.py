"""Provider switching (Gemini / Groq / OpenRouter via LangChain), retries, fallbacks and Gemini embeddings.

No network: chat models are only constructed, and every call site is replaced by a fake.
"""

import numpy as np
import pytest
from pydantic import ValidationError

from app.core import config as cfg
from app.core import retry
from app.extraction import llm, providers
from app.extraction.providers import ProviderSpec, build_chat_model, provider_chain
from app.extraction.schemas import LLMExtraction
from app.services import embeddings


@pytest.fixture
def keys(monkeypatch):
    def set_keys(**kw):
        for name in ("google_api_key", "groq_api_key", "openrouter_api_key"):
            monkeypatch.setattr(cfg.settings, name, kw.get(name.split("_")[0], ""))
    return set_keys


@pytest.fixture
def no_sleep(monkeypatch):
    waits: list[float] = []
    monkeypatch.setattr(retry.time, "sleep", waits.append)
    return waits


# ------------------------------------------------------------------ settings / provider chain
def test_chain_uses_main_provider_then_fallbacks_with_keys(monkeypatch, keys):
    keys(google="g", groq="q", openrouter="o")
    monkeypatch.setattr(cfg.settings, "llm_provider", "gemini")
    monkeypatch.setattr(cfg.settings, "llm_fallback_providers", ["groq", "openrouter", "gemini"])
    monkeypatch.setattr(cfg.settings, "llm_model", "")
    chain = provider_chain()
    assert [c.label for c in chain] == ["gemini:gemini-3.5-flash", "groq:openai/gpt-oss-120b",
                                        "openrouter:nvidia/nemotron-3.5-super-vl:free"]
    assert [c.method for c in chain] == ["json_schema", "function_calling", "function_calling"]


def test_chain_skips_providers_without_key_and_llm_model_applies_to_main_only(monkeypatch, keys):
    keys(groq="q", openrouter="o")  # no Gemini key
    monkeypatch.setattr(cfg.settings, "llm_provider", "openrouter")
    monkeypatch.setattr(cfg.settings, "llm_model", "google/gemma-4-31b-it:free")
    monkeypatch.setattr(cfg.settings, "llm_fallback_providers", ["gemini", "groq"])
    chain = provider_chain()
    assert [c.label for c in chain] == ["openrouter:google/gemma-4-31b-it:free",
                                        "groq:openai/gpt-oss-120b"]


def test_per_provider_models_apply_to_fallbacks_too(monkeypatch, keys):
    # the bug this prevents: LLM_MODEL=gemini-... with LLM_PROVIDER=openrouter sent a Gemini id to OpenRouter
    keys(google="g", groq="q", openrouter="o")
    monkeypatch.setattr(cfg.settings, "llm_provider", "openrouter")
    monkeypatch.setattr(cfg.settings, "llm_model", "")
    monkeypatch.setattr(cfg.settings, "gemini_model", "gemini-3.5-flash-lite")
    monkeypatch.setattr(cfg.settings, "groq_model", "qwen/qwen3.8-27b")
    monkeypatch.setattr(cfg.settings, "llm_fallback_providers", ["gemini", "groq"])
    assert [c.label for c in provider_chain()] == ["openrouter:nvidia/nemotron-3.5-super-vl:free",
                                                   "gemini:gemini-3.5-flash-lite",
                                                   "groq:qwen/qwen3.8-27b"]
    monkeypatch.setattr(cfg.settings, "openrouter_model", "google/gemma-4-31b-it:free")
    monkeypatch.setattr(cfg.settings, "llm_model", "ignored-when-provider-model-set")
    assert provider_chain()[0].label == "openrouter:google/gemma-4-31b-it:free"


def test_openrouter_model_must_be_vendor_slash_model():
    with pytest.raises(ValidationError, match="vendor/model"):
        cfg.Settings(openrouter_model="gemini-3.5-flash-lite")


def test_provider_none_disables_llm_even_with_fallbacks(monkeypatch, keys):
    keys(google="g", groq="q")
    monkeypatch.setattr(cfg.settings, "llm_provider", "none")
    monkeypatch.setattr(cfg.settings, "llm_fallback_providers", ["groq"])
    assert provider_chain() == []
    assert not cfg.settings.llm_available and cfg.settings.llm_label == "heuristic"


def test_structured_method_override(monkeypatch, keys):
    keys(groq="q")
    monkeypatch.setattr(cfg.settings, "llm_provider", "groq")
    monkeypatch.setattr(cfg.settings, "llm_structured_method", "json_schema")
    assert provider_chain()[0].method == "json_schema"


def test_settings_parse_and_validate_providers(monkeypatch):
    s = cfg.Settings(llm_provider=" Groq ", llm_fallback_providers="gemini, OpenRouter", gemini_api_key="k")
    assert s.llm_provider == "groq" and s.llm_fallback_providers == ["gemini", "openrouter"]
    assert s.google_api_key == "k"  # GEMINI_API_KEY is accepted as an alias of GOOGLE_API_KEY
    with pytest.raises(ValidationError):
        cfg.Settings(llm_provider="openai")
    with pytest.raises(ValidationError):
        cfg.Settings(llm_fallback_providers="groq,claude")
    with pytest.raises(ValidationError):
        cfg.Settings(embedding_provider="openai")


@pytest.mark.parametrize("name,model,cls", [
    ("gemini", "gemini-3.5-flash", "ChatGoogleGenerativeAI"),
    ("groq", "openai/gpt-oss-120b", "ChatGroq"),
    ("openrouter", "nvidia/nemotron-3.5-super-vl:free", "ChatOpenAI"),
])
def test_build_chat_model_and_structured_output(keys, name, model, cls):
    keys(google="g", groq="q", openrouter="o")
    spec = ProviderSpec(name, model, providers.DEFAULT_METHOD[name])
    chat = build_chat_model(spec)
    assert type(chat).__name__ == cls
    assert model in (getattr(chat, "model", None) or getattr(chat, "model_name", ""))
    if name == "openrouter":
        assert chat.openai_api_base == cfg.settings.openrouter_base_url
    # the invoice schema is accepted by every provider's structured-output adapter
    assert chat.with_structured_output(LLMExtraction, method=spec.method, include_raw=True) is not None


# ------------------------------------------------------------------ retry classification
class FakeHTTPError(Exception):
    def __init__(self, msg, code):
        super().__init__(msg)
        self.code = code


def test_transient_classification():
    assert retry.is_transient(FakeHTTPError("Too Many Requests", 429))
    assert retry.is_transient(FakeHTTPError("backend error", 503))
    assert retry.is_transient(TimeoutError("read timed out"))
    assert retry.is_transient(RuntimeError("RESOURCE_EXHAUSTED: quota per minute"))
    assert not retry.is_transient(FakeHTTPError("API key not valid", 400))
    assert not retry.is_transient(FakeHTTPError("permission denied", 403))
    daily = FakeHTTPError("429 RESOURCE_EXHAUSTED quota exceeded: GenerateRequestsPerDayPerProjectPerModel", 429)
    assert retry.is_daily_quota(daily) and not retry.is_transient(daily)


def test_retry_delay_uses_server_hint(monkeypatch):
    monkeypatch.setattr(cfg.settings, "llm_retry_max_wait_seconds", 60.0)
    assert 23 <= retry.retry_delay(RuntimeError("Please retry in 23.4s."), 1) <= 24.5
    assert 7 <= retry.retry_delay(RuntimeError("{'retryDelay': '7s'}"), 1) <= 8.1
    assert retry.retry_delay(RuntimeError("retry in 500s"), 1) <= 60.0  # capped
    assert 4 <= retry.retry_delay(RuntimeError("boom 503"), 2) <= 5  # exponential backoff


def test_call_with_retry(no_sleep):
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise FakeHTTPError("rate limited", 429)
        return "ok"

    assert retry.call_with_retry(flaky, what="t", max_attempts=5) == "ok"
    assert calls["n"] == 3 and len(no_sleep) == 2

    def bad_key():
        calls["n"] += 1
        raise FakeHTTPError("API key not valid", 400)

    calls["n"] = 0
    with pytest.raises(FakeHTTPError):
        retry.call_with_retry(bad_key, what="t", max_attempts=5)
    assert calls["n"] == 1  # not retried


# ------------------------------------------------------------------ provider fallback in _call_llm
def _ok(spec):
    return LLMExtraction(invoices=[], notes=f"from {spec.name}"), {"provider": spec.name, "model": spec.model}


def test_call_llm_falls_back_to_next_provider(monkeypatch, keys, no_sleep):
    keys(google="g", groq="q")
    monkeypatch.setattr(cfg.settings, "llm_provider", "gemini")
    monkeypatch.setattr(cfg.settings, "llm_fallback_providers", ["groq"])
    monkeypatch.setattr(cfg.settings, "llm_max_retries", 3)
    tried: list[str] = []

    def fake_invoke(spec, content):
        tried.append(spec.name)
        if spec.name == "gemini":
            raise FakeHTTPError("429 RESOURCE_EXHAUSTED", 429)
        return _ok(spec)

    monkeypatch.setattr(llm, "_invoke", fake_invoke)
    parsed, usage = llm._call_llm("text")
    assert tried == ["gemini", "gemini", "gemini", "groq"]  # 3 attempts on gemini, then groq
    assert parsed.notes == "from groq" and usage["provider"] == "groq"
    assert usage["fallback_from"] == ["gemini:gemini-3.5-flash"]


def test_daily_quota_skips_retries(monkeypatch, keys, no_sleep):
    keys(google="g", openrouter="o")
    monkeypatch.setattr(cfg.settings, "llm_provider", "gemini")
    monkeypatch.setattr(cfg.settings, "llm_fallback_providers", ["openrouter"])
    tried: list[str] = []

    def fake_invoke(spec, content):
        tried.append(spec.name)
        if spec.name == "gemini":
            raise FakeHTTPError("429 quota exceeded for GenerateRequestsPerDay", 429)
        return _ok(spec)

    monkeypatch.setattr(llm, "_invoke", fake_invoke)
    _, usage = llm._call_llm("text")
    assert tried == ["gemini", "openrouter"] and no_sleep == []


def test_malformed_output_retried_once_then_next_provider(monkeypatch, keys, no_sleep):
    keys(groq="q", openrouter="o")
    monkeypatch.setattr(cfg.settings, "llm_provider", "groq")
    monkeypatch.setattr(cfg.settings, "llm_fallback_providers", ["openrouter"])
    tried: list[str] = []

    def fake_invoke(spec, content):
        tried.append(spec.name)
        if spec.name == "groq":
            raise llm.LLMOutputError("no valid structured output")
        return _ok(spec)

    monkeypatch.setattr(llm, "_invoke", fake_invoke)
    _, usage = llm._call_llm("text")
    assert tried == ["groq", "groq", "openrouter"] and usage["provider"] == "openrouter"


def test_all_providers_failing_raises(monkeypatch, keys, no_sleep):
    keys(google="g")
    monkeypatch.setattr(cfg.settings, "llm_provider", "gemini")
    monkeypatch.setattr(cfg.settings, "llm_fallback_providers", [])

    def fake_invoke(spec, content):
        raise FakeHTTPError("API key not valid", 400)

    monkeypatch.setattr(llm, "_invoke", fake_invoke)
    with pytest.raises(llm.LLMExtractionError, match="gemini:gemini-3.5-flash"):
        llm._call_llm("text")


def test_invoke_reads_parsed_result_and_token_usage(monkeypatch):
    class Raw:
        usage_metadata = {"input_tokens": 1200, "output_tokens": 300, "total_tokens": 1500}

    class Runnable:
        def __init__(self, out):
            self.out = out

        def invoke(self, messages):
            assert messages[0][0] == "system" and messages[1] == ("human", "doc")
            return self.out

    spec = ProviderSpec("groq", "m", "function_calling")
    good = {"raw": Raw(), "parsed": LLMExtraction(invoices=[], notes=None), "parsing_error": None}
    monkeypatch.setattr(llm, "structured_extractor", lambda s: Runnable(good))
    parsed, usage = llm._invoke(spec, "doc")
    assert usage == {"provider": "groq", "model": "m", "input_tokens": 1200, "output_tokens": 300,
                     "total_tokens": 1500}
    bad = {"raw": Raw(), "parsed": None, "parsing_error": ValueError("missing field total")}
    monkeypatch.setattr(llm, "structured_extractor", lambda s: Runnable(bad))
    with pytest.raises(llm.LLMOutputError, match="missing field total"):
        llm._invoke(spec, "doc")


# ------------------------------------------------------------------ Gemini embeddings
class FakeEmbedder:
    def __init__(self, dim):
        self.dim, self.calls = dim, []

    def embed_documents(self, texts, **kw):
        self.calls.append(("documents", list(texts), kw))
        return [[3.0, 4.0] + [0.0] * (self.dim - 2) for _ in texts]

    def embed_query(self, text, **kw):
        self.calls.append(("query", [text], kw))
        return [0.0, 5.0] + [0.0] * (self.dim - 2)


@pytest.fixture
def fake_embedder(monkeypatch):
    monkeypatch.setattr(cfg.settings, "embedding_dim", 768)
    fake = FakeEmbedder(768)
    monkeypatch.setattr(embeddings, "get_embedder", lambda: fake)
    return fake


def test_gemini_embedding_2_uses_text_task_prefixes(monkeypatch, fake_embedder):
    monkeypatch.setattr(cfg.settings, "embedding_model", "gemini-embedding-2")
    monkeypatch.setattr(cfg.settings, "embedding_batch_size", 2)
    vecs = embeddings.embed_texts(["a", "b", "c"], title="inv.pdf")
    assert len(vecs) == 3 and len(fake_embedder.calls) == 2  # batched 2 + 1
    kind, texts, kw = fake_embedder.calls[0]
    assert kind == "documents" and texts == ["title: inv.pdf | text: a", "title: inv.pdf | text: b"]
    assert kw == {"output_dimensionality": 768, "batch_size": 2}  # no task_type for embedding-2
    assert np.allclose(np.linalg.norm(vecs[0]), 1.0) and vecs[0][:2] == pytest.approx([0.6, 0.8])

    q = embeddings.embed_query("frozen seafood")
    kind, texts, kw = fake_embedder.calls[-1]
    assert kind == "query" and texts == ["task: search result | query: frozen seafood"]
    assert q[:2] == pytest.approx([0.0, 1.0])


def test_gemini_embedding_001_uses_task_type(monkeypatch, fake_embedder):
    monkeypatch.setattr(cfg.settings, "embedding_model", "gemini-embedding-001")
    embeddings.embed_texts(["page text"])
    embeddings.embed_query("q")
    (_, docs, dkw), (_, query, qkw) = fake_embedder.calls
    assert docs == ["page text"] and dkw["task_type"] == "RETRIEVAL_DOCUMENT"
    assert query == ["q"] and qkw["task_type"] == "RETRIEVAL_QUERY"


def test_embedding_dimension_mismatch_is_an_error(monkeypatch, fake_embedder):
    monkeypatch.setattr(cfg.settings, "embedding_dim", 1536)  # model still returns 768
    with pytest.raises(embeddings.EmbeddingError, match="EMBEDDING_DIM=1536"):
        embeddings.embed_texts(["x"])


def test_embeddings_need_google_key(monkeypatch):
    monkeypatch.setattr(cfg.settings, "embeddings_enabled", True)
    monkeypatch.setattr(cfg.settings, "embedding_provider", "gemini")
    monkeypatch.setattr(cfg.settings, "google_api_key", "")
    assert not cfg.settings.embeddings_available
    monkeypatch.setattr(cfg.settings, "google_api_key", "k")
    assert cfg.settings.embeddings_available
    monkeypatch.setattr(cfg.settings, "embedding_provider", "none")
    assert not cfg.settings.embeddings_available


def test_vector_resize_sql_guards_hnsw_limit():
    from app.db.vector_admin import resize_statements

    sql = resize_statements(768)
    assert any("vector(768)" in s for s in sql) and any("hnsw" in s for s in sql)
    with pytest.raises(ValueError):
        resize_statements(3072)
