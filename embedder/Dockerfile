# Build from the PROJECT ROOT (so it can read the shared contract):
#   docker build -f embedder/Dockerfile --target prod -t bank-rag-embedder:0.1.0 .
FROM python:3.13-slim AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY embedder/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY embedder/embed.py .
COPY worker/contracts/search_chunks.v2.json contracts/
RUN useradd --create-home --uid 10001 embedder

FROM base AS test
COPY embedder/requirements-dev.txt .
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY embedder/tests/ tests/
USER embedder
CMD ["python", "-m", "pytest", "-q", "tests"]

FROM base AS prod
USER embedder
CMD ["python", "embed.py"]
