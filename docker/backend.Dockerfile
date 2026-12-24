FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPENCV_IO_MAX_IMAGE_PIXELS=16777216
RUN apt-get update && apt-get install -y --no-install-recommends libglib2.0-0 libgl1 && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 uiagent
WORKDIR /app

FROM ghcr.io/astral-sh/uv:0.11.27 AS uv

FROM base AS runtime-deps
COPY --from=uv /uv /uvx /bin/
COPY backend/pyproject.toml backend/uv.lock ./backend/
ENV UV_PROJECT_ENVIRONMENT=/opt/venv
RUN uv sync --project backend --frozen --no-dev --no-install-project

FROM runtime-deps AS test-deps
ENV UV_PROJECT_ENVIRONMENT=/opt/test-venv
RUN uv sync --project backend --frozen --group dev --no-install-project

FROM base AS runtime
COPY --from=runtime-deps /opt/venv /opt/venv
COPY backend/src ./backend/src
COPY schemas ./schemas
COPY examples ./examples
ENV PATH="/opt/venv/bin:$PATH" PYTHONPATH=/app/backend/src
RUN chown -R uiagent:uiagent /app /opt/venv
USER uiagent
EXPOSE 8000 15088
HEALTHCHECK --interval=10s --timeout=3s --retries=5 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=2)"
CMD ["uvicorn", "uiagent.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]

FROM runtime AS test
COPY --from=test-deps /opt/test-venv /opt/test-venv
COPY pyproject.toml ./pyproject.toml
COPY backend/pyproject.toml ./backend/pyproject.toml
COPY tests ./tests
ENV PATH="/opt/test-venv/bin:$PATH"
USER uiagent
CMD ["pytest", "-q"]
