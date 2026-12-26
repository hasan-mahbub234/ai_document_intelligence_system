"""Reliability and security hardening: overlapping runs, duplicate delivery, stale-job recovery,
production configuration, JWT claims, registration switch, proxy-aware client IP."""

from datetime import UTC, datetime, timedelta

import jwt
import pytest
from pydantic import ValidationError
from sqlalchemy import select, update

from app.core import config as cfg
from app.core.config import settings
from app.db.session import sync_session
from app.models import Document, DocumentStatus, Invoice, ProcessingEvent
from app.services import processing, recovery
from app.workers import tasks
from evaluation import synth
from tests.test_tasks import _doc, _make_doc

API = "/api/v1"


# ------------------------------------------------------------------ overlapping runs
def test_superseded_run_cannot_write(tmp, rng):
    """Two runs of one document overlap (redelivered message / forced reprocess): only the newer
    run's results are kept, never a mix and never duplicates."""
    p = tmp / "x.csv"
    synth.write_csv_register([synth.make_invoice(rng) for _ in range(3)], p)
    doc_id = _make_doc(p)
    _, old_run = processing.begin_run(doc_id)
    _, new_run = processing.begin_run(doc_id)  # a second delivery starts while the first is running
    assert new_run == old_run + 1
    with pytest.raises(processing.SupersededRun):
        processing.finalize(doc_id, old_run)
    with sync_session() as s:
        assert s.scalar(select(Invoice.id).where(Invoice.document_id == doc_id)) is None  # nothing written
    assert processing.finalize(doc_id, new_run) in (DocumentStatus.completed, DocumentStatus.needs_review)
    with sync_session() as s:
        assert len(s.scalars(select(Invoice).where(Invoice.document_id == doc_id)).all()) == 3


def test_superseded_run_does_not_mark_failed(tmp, rng):
    p = tmp / "x.csv"
    synth.write_csv_register([synth.make_invoice(rng)], p)
    doc_id = _make_doc(p)
    _, old_run = processing.begin_run(doc_id)
    processing.begin_run(doc_id)
    processing.mark_failed(doc_id, "late failure of the old run", "pipeline", old_run)
    assert _doc(doc_id).status == DocumentStatus.processing  # the newer run still owns it


def test_duplicate_delivery_of_finished_document_is_skipped(tmp, rng):
    p = tmp / "x.csv"
    synth.write_csv_register([synth.make_invoice(rng)], p)
    doc_id = _make_doc(p)
    assert tasks.process_document.apply(args=[str(doc_id)]).get() in ("completed", "needs_review")
    attempts = _doc(doc_id).attempts
    assert tasks.process_document.apply(args=[str(doc_id)]).get() == "skipped"
    assert _doc(doc_id).attempts == attempts  # not re-run


def test_old_task_messages_without_run_token_still_work(tmp, rng):
    p = tmp / "x.csv"
    synth.write_csv_register([synth.make_invoice(rng)], p)
    doc_id = _make_doc(p)
    processing.start_and_parse(doc_id)  # legacy entry point
    assert tasks.finalize_document.apply(args=[str(doc_id)]).get() in ("completed", "needs_review")


def test_redis_visibility_timeout_exceeds_task_limit():
    from app.workers.celery_app import TASK_TIME_LIMIT, celery_app

    assert celery_app.conf.broker_transport_options["visibility_timeout"] > TASK_TIME_LIMIT


# ------------------------------------------------------------------ stale-job recovery
def _age(doc_id, status, minutes, task_id=None):
    with sync_session() as s:
        s.execute(update(Document).where(Document.id == doc_id).values(
            status=status, task_id=task_id, updated_at=datetime.now(UTC) - timedelta(minutes=minutes)))


def test_recovery_requeues_lost_documents_only(tmp, rng):
    p = tmp / "x.csv"
    synth.write_csv_register([synth.make_invoice(rng)], p)
    never_queued, worker_lost, fresh, in_broker, done = (_make_doc(p) for _ in range(5))
    _age(never_queued, DocumentStatus.queued, 30)
    _age(worker_lost, DocumentStatus.processing, 60 * 4, task_id="t-old")
    _age(fresh, DocumentStatus.queued, 1)
    _age(in_broker, DocumentStatus.queued, 30, task_id="t-waiting")  # still in the broker
    _age(done, DocumentStatus.completed, 60 * 24)
    sent = []
    out = recovery.recover_stale_documents(enqueue=lambda i: sent.append(i) or f"task-{i}")
    assert set(out["requeued"]) == {str(never_queued), str(worker_lost)} and not out["failed"]
    assert set(sent) == set(out["requeued"])
    d = _doc(worker_lost)
    assert d.status == DocumentStatus.queued and d.task_id == f"task-{worker_lost}"
    with sync_session() as s:
        ev = s.scalars(select(ProcessingEvent).where(ProcessingEvent.document_id == worker_lost,
                                                     ProcessingEvent.stage == "recovery")).all()
        assert ev and "worker lost" in ev[0].message


def test_recovery_keeps_document_when_broker_is_down(tmp, rng):
    p = tmp / "x.csv"
    synth.write_csv_register([synth.make_invoice(rng)], p)
    doc_id = _make_doc(p)
    _age(doc_id, DocumentStatus.queued, 30)

    def down(_):
        raise ConnectionError("redis down")

    out = recovery.recover_stale_documents(enqueue=down)
    assert out["failed"] == [str(doc_id)] and _doc(doc_id).status == DocumentStatus.queued


# ------------------------------------------------------------------ configuration / auth
def test_production_refuses_unsafe_settings():
    with pytest.raises(ValidationError) as e:
        cfg.Settings(environment="production", jwt_secret=cfg.DEFAULT_JWT_SECRET, cookie_secure=False)
    msg = str(e.value)
    assert "JWT_SECRET" in msg and "COOKIE_SECURE" in msg
    ok = cfg.Settings(environment="production", jwt_secret="x" * 40, cookie_secure=True,
                      celery_task_always_eager=False)
    assert ok.is_production
    assert not cfg.Settings(environment="development").is_production  # dev keeps working


def test_trusted_proxies_are_validated():
    with pytest.raises(ValidationError):
        cfg.Settings(trusted_proxies="not-an-ip")
    assert cfg.Settings(trusted_proxies="10.0.0.0/8, 127.0.0.1").trusted_proxies == ["10.0.0.0/8", "127.0.0.1"]


async def test_token_without_expiry_is_rejected(client, auth):
    me = (await client.get(f"{API}/auth/me", headers=auth)).json()
    forged = jwt.encode({"sub": me["id"], "type": "access"}, settings.jwt_secret, algorithm="HS256")
    r = await client.get(f"{API}/auth/me", headers={"Authorization": f"Bearer {forged}"})
    assert r.status_code == 401


async def test_expired_token_is_rejected(client, auth):
    me = (await client.get(f"{API}/auth/me", headers=auth)).json()
    past = datetime.now(UTC) - timedelta(hours=1)
    token = jwt.encode({"sub": me["id"], "type": "access", "iat": past - timedelta(hours=1), "exp": past},
                       settings.jwt_secret, algorithm="HS256")
    assert (await client.get(f"{API}/auth/me", headers={"Authorization": f"Bearer {token}"})).status_code == 401


async def test_registration_can_be_disabled(client, monkeypatch):
    monkeypatch.setattr(settings, "allow_registration", False)
    r = await client.post(f"{API}/auth/register", json={"email": "x@example.com", "password": "Secret123!"})
    assert r.status_code == 403


class _Req:
    def __init__(self, peer, xff=None):
        self.client = type("C", (), {"host": peer})()
        self.headers = {"x-forwarded-for": xff} if xff else {}


def test_client_ip_trusts_forwarded_for_only_from_trusted_proxies(monkeypatch):
    from app.api import deps

    monkeypatch.setattr(settings, "trusted_proxies", ["127.0.0.1/32", "172.16.0.0/12"])
    deps._trusted_networks.cache_clear()
    try:
        assert deps.client_ip(_Req("127.0.0.1", "203.0.113.7")) == "203.0.113.7"  # via the Next.js proxy
        assert deps.client_ip(_Req("172.18.0.5", "198.51.100.1, 203.0.113.7")) == "203.0.113.7"
        assert deps.client_ip(_Req("203.0.113.9", "1.2.3.4")) == "203.0.113.9"  # untrusted peer: no spoofing
        assert deps.client_ip(_Req("127.0.0.1")) == "127.0.0.1"
    finally:
        deps._trusted_networks.cache_clear()


async def test_request_id_is_echoed_and_sanitised(client):
    r = await client.get("/api/v1/health", headers={"X-Request-ID": "abc-123"})
    assert r.headers["x-request-id"] == "abc-123"
    r = await client.get("/api/v1/health", headers={"X-Request-ID": "bad id\nforged log line"})
    assert r.headers["x-request-id"] != "bad id\nforged log line" and len(r.headers["x-request-id"]) == 32


async def test_health_does_not_disclose_models(client):
    body = (await client.get("/api/v1/health")).json()
    assert body["llm"] in ("configured", "disabled (heuristic extractor)")
    assert ":" not in body["llm"] and "gemini" not in str(body).lower()
