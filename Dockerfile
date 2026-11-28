# syntax=docker/dockerfile:1
# DocDig: one image, Angular SPA embedded in the FastAPI app, all state on the /data volume.
# All stages are Alpine (musl). Keep the Alpine version (3.24) the same in every FROM.

# ---------- 1) frontend build ----------
# Pinned: Node >= 26.12.1 fixes the Brotli RCE (CVE-2026-111497). Keep in sync with test:frontend in CI.
FROM node:26.13.0-alpine3.24 AS web
WORKDIR /web
# Keep the pnpm version in sync with "packageManager" in frontend/package.json.
RUN npm install -g --no-audit --no-fund pnpm@12.15.0
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN --mount=type=cache,id=pnpm,target=/pnpm-store pnpm install --frozen-lockfile --store-dir /pnpm-store
COPY frontend/ ./
RUN pnpm build

# ---------- 2) python dependencies (runtime set only, no OCR/dev groups) ----------
FROM python:3.12-alpine3.24 AS py
# Compilers for the minimal OpenCV build ([tool.uv] no-binary-package in pyproject.toml). Only in this stage.
# nasm = libjpeg-turbo SIMD (JPEG 2-5x faster); samurai provides ninja.
# The built wheel lands in the uv cache mount, so it compiles again only when that cache is gone. uv does not notice
# new system tools: after changing this line, bump the cache id (or build with --no-cache).
RUN apk add --no-cache g++ make cmake samurai linux-headers nasm
COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,id=uv-alpine,target=/root/.cache/uv \
    uv sync --frozen --no-default-groups --no-install-project

# ---------- 3) runtime ----------
FROM python:3.12-alpine3.24 AS final
# poppler-utils: pdftoppm for the PDF -> image step. libstdc++: the OpenCV extension links it.
# mimalloc: musl's malloc makes OpenCV/numpy ~2x slower; preloaded below for every process.
RUN apk add --no-cache poppler-utils libstdc++ mimalloc2 \
 && adduser -D -u 1000 docdig \
 && mkdir /data && chown docdig:docdig /data

WORKDIR /app
COPY --from=py /app/.venv /app/.venv
COPY pyproject.toml ./
COPY backend/ backend/
COPY data/prompts/ prompts/
COPY --from=web /web/dist/browser static/

ENV PATH=/app/.venv/bin:$PATH \
    PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    WEB_DATA_DIR=/data \
    WEB_FRONTEND_DIR=/app/static \
    LLM_PROMPT_FILE=/app/prompts/llm_prompt.txt \
    LD_PRELOAD=/usr/lib/libmimalloc.so.2

USER docdig
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health')"

# 1 Granian worker on purpose: the app is the only DB writer and runs the pipeline itself (bounded asyncio tasks).
CMD ["granian", "--interface", "asgi", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--loop", "uvloop", "backend.api.app:app"]
