# syntax=docker/dockerfile:1.7
# Kochi Tide & Monsoon Commute Forecaster - production image.
# Build:  docker build -t kochi-forecaster:1.1.0 .
# Run:    docker compose up --build

FROM python:3.13-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore

WORKDIR /build
COPY requirements-prod.txt ./
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --upgrade pip \
    && /opt/venv/bin/pip install -r requirements-prod.txt \
    && find /opt/venv -name '__pycache__' -type d -prune -exec rm -rf {} + \
    && find /opt/venv -name '*.pyc' -delete

FROM python:3.13-slim AS runtime

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONHASHSEED=random \
    HOME=/tmp \
    KOCHI_ENV=production \
    KOCHI_DB=/data/kochi.db \
    PORT=8080

RUN groupadd --gid 10001 kochi \
    && useradd --uid 10001 --gid kochi --no-create-home --home-dir /app --shell /usr/sbin/nologin kochi

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY app ./app
COPY hazard_brief ./hazard_brief
COPY frontend ./frontend
COPY benchmark ./benchmark
COPY entrypoint.sh ./entrypoint.sh
RUN chmod 0555 ./entrypoint.sh \
    && mkdir -p /data \
    && chown -R kochi:kochi /app /data \
    && chmod -R a-w /app

USER kochi:kochi
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
  CMD python -c "import os,httpx,sys; port=os.getenv('PORT','8080'); sys.exit(0 if httpx.get(f'http://127.0.0.1:{port}/health', timeout=2).status_code == 200 else 1)"

ENTRYPOINT ["./entrypoint.sh"]
