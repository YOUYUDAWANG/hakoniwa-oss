FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_SYSTEM_PYTHON=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv

COPY pyproject.toml uv.lock ./
COPY hakoniwa ./hakoniwa

RUN uv pip install --system --no-cache .

RUN mkdir -p /data/blobs /data/cover-cache /data/gallery-cache /data/voice-models

ENV HAKONIWA_HOST=0.0.0.0 \
    HAKONIWA_PORT=8890 \
    HAKONIWA_BLOB_DIR=/data/blobs \
    HAKONIWA_COVER_CACHE_DIR=/data/cover-cache \
    HAKONIWA_GALLERY_CACHE_DIR=/data/gallery-cache \
    HAKONIWA_VOICE_MODEL_DIR=/data/voice-models \
    HAKONIWA_BACKGROUND_LOOPS=true

EXPOSE 8890

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8890/health || exit 1

CMD ["hakoniwa-server"]
