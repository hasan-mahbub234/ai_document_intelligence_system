"""Test configuration.

* Uses a separate database (docintel_test, or TEST_DATABASE_URL) — schema re-created per session.
* Celery runs eagerly (in-process) so API tests exercise the full pipeline.
* No AI provider is ever called: all API keys are blanked (heuristic extractor, no embeddings),
  and tests that need the LLM / embeddings path patch the call sites with deterministic fakes
  (see `fake_llm`, `fake_embeddings`), so real Gemini/Groq/OpenRouter keys in .env are ignored.
"""

import hashlib
import os
import random
import shutil
import tempfile
from pathlib import Path

import numpy as np
import pytest

from app.core import config as cfg

_base = cfg.get_settings()
TEST_DB = os.environ.get("TEST_DATABASE_URL") or _base.database_url.rsplit("/", 1)[0] + "/docintel_test"
_tmp_storage = tempfile.mkdtemp(prefix="docintel-test-")
os.environ.update(
    DATABASE_URL=TEST_DB,
    CELERY_TASK_ALWAYS_EAGER="true",
    STORAGE_DIR=_tmp_storage,
    LLM_PROVIDER="gemini",
    LLM_MODEL="",
    GEMINI_MODEL="",
    GROQ_MODEL="",
    OPENROUTER_MODEL="",
    LLM_FALLBACK_PROVIDERS="",
    LLM_STRUCTURED_METHOD="",
    GOOGLE_API_KEY="",
    GEMINI_API_KEY="",
    GROQ_API_KEY="",
    OPENROUTER_API_KEY="",
    EMBEDDING_PROVIDER="gemini",
    EMBEDDING_MODEL="gemini-embedding-2",
    EMBEDDING_DIM="768",
    REDIS_URL=os.environ.get("TEST_REDIS_URL", "redis://localhost:6380/15"),
    LOGIN_RATE_LIMIT_PER_MINUTE="1000",
    UPLOAD_RATE_LIMIT_PER_MINUTE="1000",
    MAX_UPLOAD_MB="5",
)
cfg.get_settings.cache_clear()
cfg.settings = cfg.get_settings()
assert "docintel_test" in cfg.settings.database_url or os.environ.get("TEST_DATABASE_URL")

from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.db.session import async_engine, sync_engine  # noqa: E402
from app.models import Base  # noqa: E402
from evaluation import synth  # noqa: E402

TABLES = ["verification_runs", "corrections", "document_chunks", "validation_issues", "invoices",
          "processing_events", "document_pages", "documents", "users"]


@pytest.fixture(scope="session", autouse=True)
def _schema():
    with sync_engine.begin() as conn:
        Base.metadata.drop_all(conn)
        for enum_name in ("user_role", "document_status", "file_type", "issue_severity", "invoice_status"):
            conn.execute(text(f"DROP TYPE IF EXISTS {enum_name} CASCADE"))
        Base.metadata.create_all(conn)
    yield
    shutil.rmtree(_tmp_storage, ignore_errors=True)


@pytest.fixture(autouse=True)
def _clean_db():
    with sync_engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {', '.join(TABLES)} RESTART IDENTITY CASCADE"))
    try:
        import redis

        redis.Redis.from_url(cfg.settings.redis_url).flushdb()
    except Exception:
        pass
    yield


@pytest.fixture(scope="session", autouse=True)
async def _dispose_async_engine():
    yield
    await async_engine.dispose()


@pytest.fixture
def rng() -> random.Random:
    return random.Random(1234)


@pytest.fixture
def tmp(tmp_path: Path) -> Path:
    return tmp_path


@pytest.fixture
async def client():
    from app.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def register(client, email="alice@example.com", password="Secret123!") -> dict:
    r = await client.post("/api/v1/auth/register", json={"email": email, "password": password, "full_name": "Alice"})
    assert r.status_code == 201, r.text
    client.cookies.clear()  # tests authenticate with bearer tokens unless they test cookies explicitly
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
async def auth(client) -> dict:
    return await register(client)


# ---------------------------------------------------------------- fakes for the AI providers
def _fake_vector(text_: str) -> list[float]:
    """Deterministic bag-of-words embedding: texts sharing words are close in cosine space."""
    dim = cfg.settings.embedding_dim
    v = np.zeros(dim, dtype=np.float32)
    for w in text_.lower().split():
        w = "".join(ch for ch in w if ch.isalnum())
        if w:
            v[int(hashlib.md5(w.encode()).hexdigest(), 16) % dim] += 1.0
    n = np.linalg.norm(v)
    return (v / n if n else v + 1e-3).tolist()


@pytest.fixture(autouse=True)
def _no_real_ai_calls(monkeypatch):
    """Safety net: any code path that reaches a real Gemini/Groq/OpenRouter client fails loudly."""
    from app.extraction import llm
    from app.services import embeddings

    def blocked(*_a, **_k):
        raise AssertionError("A test tried to call a real AI provider; use the fake_llm / fake_embeddings fixtures")

    monkeypatch.setattr(llm, "structured_extractor", blocked)
    monkeypatch.setattr(embeddings, "get_embedder", blocked)


@pytest.fixture
def fake_embeddings(monkeypatch):
    from app.services import embeddings

    monkeypatch.setattr(cfg.settings, "google_api_key", "test-key")
    monkeypatch.setattr(cfg.settings, "embeddings_enabled", True)
    monkeypatch.setattr(cfg.settings, "semantic_min_similarity", 0.0)
    # strip the Gemini task/title prefixes so the bag-of-words fake compares the content itself
    monkeypatch.setattr(embeddings, "_embed_batch", lambda texts, task="document": [
        _fake_vector(t.split(" | text: ", 1)[-1].split(" | query: ", 1)[-1]) for t in texts])
    return _fake_vector


@pytest.fixture
def fake_llm(monkeypatch):
    """Patch the LLM call with an extractor that reads labelled values from the text.

    Returns a list that records every prompt sent, so tests can assert on calls.
    """
    from app.extraction import llm
    from app.extraction.heuristic import heuristic_extract
    from app.extraction.schemas import LLMExtraction, LLMFieldConfidence, LLMInvoice, LLMLineItem
    from app.extraction.segmentation import Segment
    from app.pipeline.types import PageText

    calls: list[str] = []

    def fake_call(user_content: str):
        calls.append(user_content)
        body = user_content.split("<document_text>")[1].split("</document_text>")[0]
        recs = heuristic_extract(Segment(pages=[PageText(1, body, "digital")]))
        invoices = []
        for r in recs:
            invoices.append(LLMInvoice(
                document_kind="receipt" if "RECEIPT" in body.upper() else "invoice",
                invoice_number=r.invoice_number, invoice_date=r.invoice_date, supplier_name=r.supplier_name,
                customer_name=r.customer_name, subtotal=r.subtotal, tax=r.tax, total=r.total, currency=r.currency,
                line_items=[LLMLineItem(description="item", quantity=None, unit_price=None, amount=None)],
                confidence=LLMFieldConfidence(invoice_number=0.98, invoice_date=0.97, supplier_name=0.95,
                                              customer_name=0.9, subtotal=0.97, tax=0.97, total=0.99,
                                              currency=0.9, line_items=0.8),
                uncertain_fields=[], evidence=None))
        return LLMExtraction(invoices=invoices, notes=None), {
            "provider": "gemini", "model": "fake-model", "total_tokens": 100}

    monkeypatch.setattr(cfg.settings, "google_api_key", "test-key")
    # never hit the real API in tests; request `fake_embeddings` *after* `fake_llm` to re-enable
    monkeypatch.setattr(cfg.settings, "embeddings_enabled", False)
    monkeypatch.setattr(llm, "_call_llm", fake_call)
    return calls


@pytest.fixture
def make_files(tmp_path, rng):
    """Factory for sample documents on disk."""

    class F:
        def digital_pdf(self, n=1, **kw) -> tuple[Path, list]:
            specs = [synth.make_invoice(rng, layout="classic", **kw) for _ in range(n)]
            p = tmp_path / f"digital_{rng.randint(0, 1_000_000)}.pdf"
            synth.render_pdf(specs, p)
            return p, specs

        def csv(self, n=3) -> tuple[Path, list]:
            specs = [synth.make_invoice(rng) for _ in range(n)]
            p = tmp_path / f"register_{rng.randint(0, 1_000_000)}.csv"
            synth.write_csv_register(specs, p)
            return p, specs

        def xlsx(self, sheets=None) -> tuple[Path, dict]:
            sheets = sheets or {"Jan": [synth.make_invoice(rng) for _ in range(2)],
                                "Feb": [synth.make_invoice(rng) for _ in range(2)]}
            p = tmp_path / f"register_{rng.randint(0, 1_000_000)}.xlsx"
            synth.write_xlsx_register(sheets, p)
            return p, sheets

    return F()
