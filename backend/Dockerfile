# UIAgent 后端运行镜像（uiagent-v2-backend）
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    UIAGENT_DATA_DIR=/data \
    UIAGENT_EXAMPLES_DIR=/app/examples

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends libglib2.0-0 libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY backend/pyproject.toml /app/backend/pyproject.toml
COPY backend/src /app/backend/src
RUN pip install --no-cache-dir /app/backend

COPY examples /app/examples

RUN useradd --create-home --uid 10001 uiagent \
    && mkdir -p /data \
    && chown -R uiagent:uiagent /data /app

USER uiagent
EXPOSE 8000 5000

HEALTHCHECK --interval=10s --timeout=5s --start-period=15s --retries=5 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/api/v1/health', timeout=3)"

CMD ["uvicorn", "uiagent.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
