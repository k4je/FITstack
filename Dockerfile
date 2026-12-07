FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FITSTACK_HOST=0.0.0.0 \
    FITSTACK_PORT=8090 \
    FITSTACK_DATA_DIR=/data \
    FITSTACK_DB_PATH=/data/fitstack.db \
    FITSTACK_BACKUP_DIR=/data/backups \
    FITSTACK_TOKENS_PATH=/data/tokens.json \
    FITSTACK_CLIENT_ID_PATH=/data/client_id.txt

WORKDIR /app

COPY pyproject.toml README.md LICENSE ./
COPY config ./config
COPY fitstack ./fitstack
COPY scripts ./scripts

RUN mkdir -p /data /data/backups && \
    adduser --disabled-password --gecos "" fitstack && \
    chown -R fitstack:fitstack /app /data

USER fitstack

EXPOSE 8090

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/healthz', timeout=3)"

CMD ["python3", "-m", "fitstack", "serve"]
