# agent-core service image.
# See CONTRACT.md §0/§1. FastAPI app served by uvicorn on :8000.
FROM python:3.12-slim

# Avoid .pyc files, unbuffered logs for container-friendly output.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Install dependencies first so Docker layer caching works across code changes.
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

# Copy the application package.
COPY app ./app

EXPOSE 8000

# Shell form so ${PORT} expands: Render injects its own PORT; locally/compose it
# falls back to 8000 (matches CONTRACT service ports).
CMD uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}
