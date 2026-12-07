# Build from the PROJECT ROOT (so it can read the shared contracts/):
#   docker build -f worker/Dockerfile --target prod -t bank-rag-worker:<version> .
# ---- base: everything production needs ----
FROM python:3.13-slim AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY worker/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY worker/worker.py worker/extract.py worker/pii.py worker/chunk.py worker/store.py worker/load_transactions.py worker/retire_doc.py ./
COPY contracts/silver_chunks.v1.json contracts/
RUN useradd --create-home --uid 10001 worker

# ---- test: base + pytest + tests (never shipped) ----
FROM base AS test
COPY worker/requirements-dev.txt .
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY worker/tests/ tests/
USER worker
CMD ["python", "-m", "pytest", "-q", "tests"]

# ---- prod: the image Kubernetes runs ----
FROM base AS prod
USER worker
CMD ["python", "worker.py"]
