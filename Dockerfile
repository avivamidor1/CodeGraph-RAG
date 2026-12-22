# syntax=docker/dockerfile:1.7
# CodeGraph RAG images (Stage 10.10), built with uv as its Docker guide recommends: a builder with
# uv syncs the locked dependencies first (a cached layer), then the project; the runtime image
# holds only the virtual environment, no uv, no compilers, no source tree.
#
#   docker build --target api -t codegraph-api .
#   docker build --target ui  -t codegraph-ui  .
#
# api: the FastAPI service (the root project with the `api` extra). ui: the NiceGUI client, built
# from ui/, its own uv project with its own lock (D13). backup: the nightly database dump (12.9).
# Data never goes into an image: the serving bundle is mounted read-only at /data/serve and
# caches live on a volume at /data/cache; in production both are on one volume at /data.
#
# A host that cannot name a target (Railway builds the last stage) sets the build variable
# SERVICE to api, ui or backup instead (12.9). For the same host there are no cache mounts: it
# accepts only ids with its own service id written in. Layers do the caching.
ARG SERVICE=api

# The builder's interpreter must be the runtime's (same path), so both are Python 3.12 on
# Debian trixie; uv is the version that wrote the locks. Pinned by digest.
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.6-python3.12-trixie-slim@sha256:bf889bda77474aa50c351caf1538b855ef2b7a30add45f26ca50dcb6ade06402
ARG PYTHON_IMAGE=python:3.12-slim-trixie@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14
ARG POSTGRES_IMAGE=postgres:17@sha256:0d938e975177bef9f1f61f3f9dbcf2e0aa0a139568f66d3415ed8892eb97f6ac

# --- api: build -----------------------------------------------------------------------------
FROM ${UV_IMAGE} AS api-build
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_DEV=1 \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=0
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-install-project --extra api
COPY README.md ./
COPY src ./src
RUN uv sync --locked --extra api --no-editable
# Voyage counts tokens with its tokenizer from Hugging Face; fetch it now so the container
# starts without network access to the Hub (found in 10.6).
ARG EMBEDDING_MODEL=voyage-code-4
ENV HF_HOME=/opt/hf
RUN /app/.venv/bin/python -c "from tokenizers import Tokenizer; \
Tokenizer.from_pretrained('MongoDB/${EMBEDDING_MODEL}')"

# --- api: runtime ---------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS api
ARG VERSION=0.1.0
ARG REVISION=unknown
LABEL org.opencontainers.image.title="codegraph-api" \
      org.opencontainers.image.description="CodeGraph RAG API: questions about a Python codebase, answered with file:line citations" \
      org.opencontainers.image.source="https://github.com/avivamidor1/CodeGraph-RAG" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}"
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --home-dir /nonexistent \
    --shell /usr/sbin/nologin app \
 && mkdir -p /data/serve /data/cache \
 && chown app:app /data/cache
# Owned by root, so the app cannot change its own code.
COPY --from=api-build /app/.venv /app/.venv
COPY --from=api-build /opt/hf /opt/hf
COPY deploy/ca /etc/codegraph/ca
COPY deploy/entrypoint.sh /usr/local/bin/entrypoint.sh
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HF_HOME=/opt/hf \
    HF_HUB_OFFLINE=1 \
    DATA_DIR=/data \
    APP_UID=10001 \
    APP_VOLUME_DIRS="/data/serve /data/cache" \
    APP_HOST=0.0.0.0 \
    APP_PORT=8000
WORKDIR /app
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=90s --retries=3 \
  CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"]
ENTRYPOINT ["entrypoint.sh"]
CMD ["codegraph", "serve", "api"]

# --- ui: build ------------------------------------------------------------------------------
FROM ${UV_IMAGE} AS ui-build
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_DEV=1 \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=0
WORKDIR /app
COPY ui/pyproject.toml ui/uv.lock ./
RUN uv sync --locked --no-install-project
COPY ui/README.md ./
COPY ui/src ./src
RUN uv sync --locked --no-editable

# --- ui: runtime ----------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS ui
ARG VERSION=0.1.0
ARG REVISION=unknown
LABEL org.opencontainers.image.title="codegraph-ui" \
      org.opencontainers.image.description="CodeGraph RAG chat UI, a client of the API's OpenAPI contract" \
      org.opencontainers.image.source="https://github.com/avivamidor1/CodeGraph-RAG" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}"
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --home-dir /nonexistent \
    --shell /usr/sbin/nologin app
COPY --from=ui-build /app/.venv /app/.venv
# NiceGUI keeps per-tab and per-user storage on disk: /tmp, a tmpfs with a read-only root.
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    NICEGUI_STORAGE_PATH=/tmp/nicegui \
    UI_HOST=0.0.0.0 \
    UI_PORT=8080
WORKDIR /app
USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=3s --start-period=30s --retries=3 \
  CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/', timeout=2).status == 200 else 1)"]
CMD ["codegraph-ui"]

# --- backup: the nightly pg_dump (12.9) ------------------------------------------------------
# Postgres 17's own client: pg_dump must be at least as new as the server.
FROM ${POSTGRES_IMAGE} AS backup
COPY deploy/ca /etc/codegraph/ca
COPY deploy/entrypoint.sh deploy/backup.sh /usr/local/bin/
ENV APP_UID=999 \
    APP_VOLUME_DIRS=/backups \
    BACKUP_DIR=/backups
RUN install -d -o postgres -g postgres /backups
# postgres, by number: a host can check it is not root without reading the image.
USER 999:999
ENTRYPOINT ["entrypoint.sh"]
CMD ["backup.sh"]

# --- the stage a build without --target gets -------------------------------------------------
FROM ${SERVICE} AS selected
