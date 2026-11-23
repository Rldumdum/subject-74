# syntax=docker/dockerfile:1.7
# Subject 74 backend image: the API (default), the standalone worker and the LiveKit voice agent
# all run from it, e.g. `docker run subject74 voice-agent`. The web UI has its own image (web/Dockerfile);
# compose.yaml wires everything together.

# ---- build: resolve the locked dependencies into /app/.venv ----------------------------------
FROM python:3.12.12-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.8.18 /uv /uvx /bin/
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app

# Dependencies first, so code changes don't reinstall them.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-dev --no-install-project

COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

# ---- runtime ---------------------------------------------------------------------------------
FROM python:3.12.12-slim-bookworm

# libgl1 + libglib2.0-0: OpenCV, which rapidocr uses to OCR scanned pages.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Non-root user with a real home: the Claude Code CLI keeps its state in ~/.claude.
RUN useradd --create-home --uid 1000 app \
    && mkdir -p /app/data \
    && chown app:app /app/data
WORKDIR /app
COPY --from=build --chown=app:app /app/.venv /app/.venv

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    SUBJECT74_HOST=0.0.0.0 \
    SUBJECT74_DATA_DIR=/app/data \
    HF_HOME=/app/data/hf

USER app
# Uploaded originals (blobs), the signing secret and downloaded models (embeddings, reranker, Whisper).
VOLUME ["/app/data"]
EXPOSE 8100

HEALTHCHECK --interval=30s --timeout=5s --start-period=90s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('SUBJECT74_PORT', '8100') + '/api/health', timeout=4)" || exit 1

ENTRYPOINT ["subject74"]
CMD ["serve"]
