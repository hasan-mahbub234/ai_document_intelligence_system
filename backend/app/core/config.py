"""Application settings, loaded from environment variables / the repository-level .env file."""

from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_DIR = BACKEND_DIR.parent
LLM_PROVIDERS = ("gemini", "groq", "openrouter")
DEFAULT_JWT_SECRET = "change-me-in-production-please-32+chars"
PRODUCTION_ENVIRONMENTS = ("production", "prod", "staging")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(REPO_DIR / ".env", BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Document Intelligence System"
    environment: str = "development"
    api_prefix: str = "/api/v1"

    # --- Infrastructure ---
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/docintel_db"
    redis_url: str = "redis://localhost:6380/0"
    celery_task_always_eager: bool = False

    # --- Storage / uploads ---
    storage_dir: Path = Path("./storage")
    max_upload_mb: int = 100
    max_files_per_upload: int = 50

    # --- Security ---
    jwt_secret: str = Field(default=DEFAULT_JWT_SECRET, min_length=32)
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 60 * 12
    cookie_name: str = "docintel_session"
    cookie_secure: bool = False
    cors_origins: Annotated[list[str], NoDecode] = ["http://localhost:3000"]
    login_rate_limit_per_minute: int = 10
    upload_rate_limit_per_minute: int = 30
    allow_registration: bool = True  # set false to stop self-service sign-up
    # proxies whose X-Forwarded-For is trusted for the client IP (rate limits); the Next.js server
    # proxies /api, so without this every user would share the proxy's rate-limit bucket
    trusted_proxies: Annotated[list[str], NoDecode] = ["127.0.0.1/32", "::1/128"]

    # --- LLM (invoice extraction), via LangChain ---
    # provider: gemini | groq | openrouter | none (none = rule-based heuristic extractor only)
    llm_provider: str = "gemini"
    # model per provider; blank = that provider's default (see app/extraction/providers.py)
    gemini_model: str = ""
    groq_model: str = ""
    openrouter_model: str = ""
    llm_model: str = ""  # legacy: model for the main provider only; prefer the per-provider settings
    # tried in order when the main provider fails or is rate-limited, e.g. "groq,openrouter"
    llm_fallback_providers: Annotated[list[str], NoDecode] = []
    # structured output: function_calling | json_schema | json_mode; blank = provider default
    llm_structured_method: str = ""
    llm_temperature: float | None = None  # blank = provider default (Gemini 3 recommends its default)
    google_api_key: str = Field(default="", validation_alias=AliasChoices("google_api_key", "gemini_api_key"))
    groq_api_key: str = ""
    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    llm_max_concurrency: int = 2  # free tiers allow only a few requests per minute
    llm_max_retries: int = 6  # attempts per provider on rate limits / transient errors
    llm_retry_max_wait_seconds: float = 60.0
    llm_timeout_seconds: float = 120.0
    llm_max_input_chars: int = 28_000
    llm_enabled: bool = True

    # --- Embeddings (semantic search): Gemini ---
    embedding_provider: str = "gemini"  # gemini | none
    embedding_model: str = "gemini-embedding-2"
    embedding_dim: int = 768  # gemini-embedding-2 supports 128-3072; pgvector HNSW indexes at most 2000 dims
    embedding_batch_size: int = 50
    embeddings_enabled: bool = True
    semantic_min_similarity: float = 0.3  # cosine similarity floor for semantic hits

    # --- OCR / processing ---
    ocr_dpi: int = 200
    ocr_min_text_chars: int = 25  # a PDF page with fewer digital chars is OCR'd
    ocr_lang: str = "en"
    ocr_batch_size: int = 25  # pages per OCR sub-task when fanning out large scanned PDFs
    ocr_fanout_threshold: int = 40  # fan OCR out to parallel sub-tasks above this many pages
    spreadsheet_rows_per_page: int = 150
    max_pages_per_invoice_segment: int = 12

    # --- Validation ---
    amount_tolerance: float = 0.02
    low_confidence_threshold: float = 0.7

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, v):
        if isinstance(v, str) and not v.strip().startswith("["):
            return [o.strip() for o in v.split(",") if o.strip()]
        return v

    @field_validator("trusted_proxies", mode="before")
    @classmethod
    def _split_proxies(cls, v):
        if isinstance(v, str):
            return [p.strip() for p in v.split(",") if p.strip()]
        return v

    @field_validator("trusted_proxies", mode="after")
    @classmethod
    def _check_proxies(cls, v: list[str]) -> list[str]:
        import ipaddress

        for p in v:
            ipaddress.ip_network(p, strict=False)  # raises ValueError with the bad entry
        return v

    @property
    def is_production(self) -> bool:
        return self.environment.strip().lower() in PRODUCTION_ENVIRONMENTS

    @model_validator(mode="after")
    def _production_safety(self):
        """Refuse insecure settings outside development, with a message naming each problem."""
        if not self.is_production:
            return self
        problems = []
        if self.jwt_secret == DEFAULT_JWT_SECRET:
            problems.append("JWT_SECRET is the public default; set 32+ random characters")
        if not self.cookie_secure:
            problems.append("COOKIE_SECURE must be true (HTTPS)")
        if self.celery_task_always_eager:
            problems.append("CELERY_TASK_ALWAYS_EAGER must be false")
        if "*" in self.cors_origins:
            problems.append("CORS_ORIGINS must not contain '*'")
        if problems:
            raise ValueError(f"Unsafe configuration for ENVIRONMENT={self.environment}: " + "; ".join(problems))
        return self

    @field_validator("storage_dir", mode="after")
    @classmethod
    def _abs_storage(cls, v: Path) -> Path:
        return v if v.is_absolute() else (BACKEND_DIR / v).resolve()

    @property
    def sync_database_url(self) -> str:
        return self.database_url.replace("+asyncpg", "+psycopg2")

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @field_validator("llm_fallback_providers", mode="before")
    @classmethod
    def _split_providers(cls, v):
        if isinstance(v, str) and not v.strip().startswith("["):
            return [p.strip().lower() for p in v.split(",") if p.strip()]
        return v

    @field_validator("llm_provider", "embedding_provider", mode="before")
    @classmethod
    def _lower(cls, v):
        return v.strip().lower() if isinstance(v, str) else v

    @field_validator("llm_provider", mode="after")
    @classmethod
    def _check_provider(cls, v: str) -> str:
        if v not in LLM_PROVIDERS + ("none",):
            raise ValueError(f"LLM_PROVIDER must be one of {', '.join(LLM_PROVIDERS)}, none (got '{v}')")
        return v

    @field_validator("llm_fallback_providers", mode="after")
    @classmethod
    def _check_fallbacks(cls, v: list[str]) -> list[str]:
        bad = [p for p in v if p not in LLM_PROVIDERS]
        if bad:
            raise ValueError(f"LLM_FALLBACK_PROVIDERS: unknown provider(s) {bad}; use {', '.join(LLM_PROVIDERS)}")
        return v

    @field_validator("embedding_provider", mode="after")
    @classmethod
    def _check_embedding_provider(cls, v: str) -> str:
        if v not in ("gemini", "none"):
            raise ValueError(f"EMBEDDING_PROVIDER must be gemini or none (got '{v}')")
        return v

    @field_validator("openrouter_model", mode="after")
    @classmethod
    def _check_openrouter_model(cls, v: str) -> str:
        if v and "/" not in v:
            raise ValueError(f"OPENROUTER_MODEL={v!r}: OpenRouter ids look like 'vendor/model', "
                             "e.g. nvidia/nemotron-3.5-super-vl:free")
        return v

    @field_validator("llm_temperature", mode="before")
    @classmethod
    def _blank_temperature(cls, v):
        return None if isinstance(v, str) and not v.strip() else v

    def provider_key(self, provider: str) -> str:
        return {"gemini": self.google_api_key, "groq": self.groq_api_key,
                "openrouter": self.openrouter_api_key}.get(provider, "")

    @property
    def llm_available(self) -> bool:
        """True when at least one configured LLM provider has an API key."""
        if not self.llm_enabled:
            return False
        from app.extraction.providers import provider_chain

        return bool(provider_chain())

    @property
    def llm_label(self) -> str:
        if not self.llm_available:
            return "heuristic"
        from app.extraction.providers import provider_chain

        return " -> ".join(p.label for p in provider_chain())

    @property
    def embeddings_available(self) -> bool:
        return (self.embeddings_enabled and self.embedding_provider == "gemini"
                and bool(self.google_api_key))

    @property
    def embedding_label(self) -> str:
        return f"{self.embedding_provider}:{self.embedding_model} ({self.embedding_dim}d)"


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
