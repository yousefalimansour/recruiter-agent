# playwright-svc — FastAPI + Playwright (Chromium) microservice.
# Base image ships Chromium + all OS deps + Xvfb, matching the pinned
# playwright client in requirements.txt (Phase 3 §2 headful-under-Xvfb).
FROM mcr.microsoft.com/playwright/python:v1.47.0-jammy

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    HEADLESS=false \
    DATA_DIR=/data \
    RESUME_TEMPLATE_DIR=/app/resume

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && python -m playwright install chromium

COPY app ./app

# Runtime dirs: shared /data volume + per-ATS session storage.
RUN mkdir -p /data/resumes /data/screenshots /app/app/sessions

EXPOSE 8080

# Default: headful Chromium under a virtual display (less bot-flagged).
# Set HEADLESS=true to skip Xvfb and run Chromium headless (CI/local).
CMD if [ "$HEADLESS" = "true" ]; then \
      exec uvicorn app.main:app --host 0.0.0.0 --port 8080; \
    else \
      exec xvfb-run -a --server-args="-screen 0 1440x900x24" \
        uvicorn app.main:app --host 0.0.0.0 --port 8080; \
    fi
