# ---- base: everything production needs ----
FROM python:3.13-slim AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY worker.py extract.py pii.py chunk.py store.py load_transactions.py retire_doc.py ./
COPY contracts/ contracts/
RUN useradd --create-home --uid 10001 worker

# ---- test: base + pytest + tests (never shipped) ----
FROM base AS test
COPY requirements-dev.txt .
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY tests/ tests/
USER worker
CMD ["python", "-m", "pytest", "-q", "tests"]

# ---- prod: the image Kubernetes runs ----
FROM base AS prod
USER worker
CMD ["python", "worker.py"]
