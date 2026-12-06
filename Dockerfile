FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATABASE_PATH=/app/data/email_triage.db \
    WEB_HOST=0.0.0.0 \
    WEB_PORT=8080

WORKDIR /app

RUN pip install --no-cache-dir uv

COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY samples ./samples

RUN uv sync --no-dev --system || pip install --no-cache-dir .

VOLUME ["/app/data"]
EXPOSE 8080

CMD ["email-triage", "serve", "--host", "0.0.0.0", "--port", "8080"]
