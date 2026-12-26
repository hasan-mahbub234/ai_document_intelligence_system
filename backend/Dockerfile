# syntax=docker/dockerfile:1
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy \
    PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True
# runtime libraries for OpenCV / Paddle
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libgomp1 curl \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv
RUN useradd --create-home --uid 1000 app
WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY app ./app
COPY alembic ./alembic
COPY alembic.ini ./
ENV PATH="/app/.venv/bin:$PATH"

USER app
# Bake the OCR models into the image so workers start without network access. A failure here fails
# the build (it used to be ignored, leaving an image that downloads models at first OCR or cannot OCR
# offline). For a build without network access pass --build-arg BAKE_OCR_MODELS=0 deliberately.
ARG BAKE_OCR_MODELS=1
RUN if [ "$BAKE_OCR_MODELS" = "1" ]; then python -c "from app.pipeline.ocr import get_engine; get_engine()"; \
    else echo "Skipping OCR model download (models fetched on first use)"; fi
RUN mkdir -p /app/storage
EXPOSE 8000
# Migrations are a separate step (`alembic upgrade head`; the compose `migrate` service), so several
# API replicas never race to migrate. Client IPs are resolved from X-Forwarded-For by the app itself
# (TRUSTED_PROXIES), so uvicorn's own proxy-header rewriting is not used.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
