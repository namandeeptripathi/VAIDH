# syntax=docker/dockerfile:1

FROM python:3.12-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.12.17 /uv /usr/local/bin/uv

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv

WORKDIR /build

COPY pyproject.toml uv.lock ./

RUN uv lock --check \
    && uv sync --locked --no-dev --no-install-project

FROM python:3.12-slim AS runtime

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH="/app" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --system --gid 10001 vaidh \
    && useradd --system --uid 10001 --gid vaidh --home-dir /nonexistent --shell /usr/sbin/nologin vaidh \
    && mkdir -p /app /var/lib/vaidh/storage \
    && chown -R vaidh:vaidh /app /var/lib/vaidh/storage \
    && chmod 0700 /var/lib/vaidh/storage

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --chown=vaidh:vaidh app ./app
COPY --chown=vaidh:vaidh alembic.ini ./
COPY --chown=vaidh:vaidh alembic ./alembic

USER vaidh

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.environ.get('PORT', '8000'); urllib.request.urlopen(f'http://127.0.0.1:{port}/api/v1/health/ready', timeout=3)" || exit 1

# Default to port 8000 and loopback-only proxy trust; Render injects PORT at runtime.
ENV PORT="8000"
ENV FORWARDED_ALLOW_IPS="127.0.0.1"

# Single worker is mandatory while RealtimeHub and SlidingWindowRateLimiter remain in-process.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port \"${PORT:-8000}\" --workers 1 --proxy-headers --forwarded-allow-ips \"${FORWARDED_ALLOW_IPS}\" --timeout-graceful-shutdown 30"]
