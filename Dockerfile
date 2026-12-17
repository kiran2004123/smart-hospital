FROM python:3.11-slim

WORKDIR /app
RUN useradd --create-home --shell /bin/bash appuser

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY common ./common
COPY data ./data
COPY services ./services
COPY gateway ./gateway
COPY agents ./agents
RUN chown -R appuser:appuser /app

USER appuser

ARG SERVICE_MODULE=services.identity.app.main:app
ARG PORT=8000
ENV SERVICE_MODULE=${SERVICE_MODULE}
ENV PORT=${PORT}
ENV PYTHONPATH=/app

HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD python -c "import urllib.request, os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", 8000)}/health')"

CMD ["sh", "-c", "uvicorn $SERVICE_MODULE --host 0.0.0.0 --port $PORT"]
