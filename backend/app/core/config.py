"""Application settings, loaded from environment variables / the repository-level .env file."""

from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_DIR = BACKEND_DIR.parent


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
    jwt_secret: str = Field(default="change-me-in-production-please-32+chars", min_length=32)
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 60 * 12
    cookie_name: str = "docintel_session"
    cookie_secure: bool = False
    cors_origins: Annotated[list[str], NoDecode] = ["http://localhost:3000"]
    login_rate_limit_per_minute: int = 10
    upload_rate_limit_per_minute: int = 30

    # --- LLM ---
    openai_api_key: str = ""
    openai_model: str = "gpt-4o"
    openai_embedding_model: str = "text-embedding-3-small"
    embedding_dim: int = 1536
    llm_max_concurrency: int = 6
    llm_timeout_seconds: float = 90.0
    llm_max_input_chars: int = 28_000
    llm_enabled: bool = True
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

    @property
    def llm_available(self) -> bool:
        return self.llm_enabled and bool(self.openai_api_key)

    @property
    def embeddings_available(self) -> bool:
        return self.embeddings_enabled and bool(self.openai_api_key)


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
