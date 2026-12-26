import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.deps import get_redis
from app.api.routes import auth, documents, invoices, search, verify
from app.core.config import settings
from app.core.logging import incoming_request_id, request_id_var, setup_logging
from app.db.session import async_engine

setup_logging()
log = logging.getLogger("docintel")


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings.storage_dir.mkdir(parents=True, exist_ok=True)
    yield
    await async_engine.dispose()


app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    description=(
        "AI-powered document intelligence: upload invoices/receipts as PDF, images or spreadsheets, "
        "extract structured data with OCR + an LLM (Gemini, Groq or OpenRouter via LangChain), validate it, review/correct it and search it.\n\n"
        "Authenticate with **POST /api/v1/auth/token** (Authorize button) or send a Bearer token."
    ),
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Requested-With", "X-Request-ID"],
    expose_headers=["X-Request-ID"],
)


@app.middleware("http")
async def request_id(request: Request, call_next):
    rid = incoming_request_id(request.headers.get("x-request-id"))
    token = request_id_var.set(rid)
    try:
        response = await call_next(request)
    finally:
        request_id_var.reset(token)
    response.headers["X-Request-ID"] = rid
    return response


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if settings.cookie_secure:
        response.headers.setdefault("Strict-Transport-Security", "max-age=63072000; includeSubDomains")
    return response


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    log.exception("Unhandled error on %s %s", request.method, request.url.path)
    # the id lets a user report the failure without the server leaking any detail
    return JSONResponse(status_code=500, content={"detail": "Internal server error",
                                                  "request_id": request_id_var.get()})


for r in (auth.router, documents.router, invoices.router, search.router, verify.router):
    app.include_router(r, prefix=settings.api_prefix)


@app.get("/api/v1/health", tags=["health"])
async def health():
    checks = {}
    try:
        async with async_engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:
        checks["database"] = f"error: {type(exc).__name__}"
    try:
        await get_redis().ping()
        checks["redis"] = "ok"
    except Exception as exc:
        checks["redis"] = f"error: {type(exc).__name__}"
    # unauthenticated endpoint: say whether AI is on, not which provider/model is behind it
    checks["llm"] = "configured" if settings.llm_available else "disabled (heuristic extractor)"
    checks["embeddings"] = "configured" if settings.embeddings_available else "disabled (keyword search only)"
    ok = checks["database"] == "ok" and checks["redis"] == "ok"
    return JSONResponse(status_code=200 if ok else 503, content={"status": "ok" if ok else "degraded", **checks})
