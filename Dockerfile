# OpsFin API (FastAPI). The React frontend is not part of this image.
#
# Build: docker build -t opsfin-api .
# Run:   docker run -p 8000:8000 -e DATABASE_PUBLIC_URL=postgresql://... opsfin-api
# Configuration comes from environment variables at run time; no .env is copied in.

# Exact Python version, pinned by digest so a rebuild uses the same base image.
FROM python:3.12.16-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Dependencies first: this layer is reused while only the code changes.
COPY requirements.txt .
RUN pip install -r requirements.txt

# Only the code the API imports.
COPY pipeline/ pipeline/
COPY dashboard/__init__.py dashboard/api.py dashboard/metrics.py dashboard/

# Run as an unprivileged user, not root.
RUN useradd --create-home --uid 10001 app
USER app

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"]
CMD ["uvicorn", "dashboard.api:app", "--host", "0.0.0.0", "--port", "8000"]
