#!/usr/bin/env bash
# Deploy a worker version safely:  ./deploy.sh 0.6.0
# Order matters: test → build → creds (no restart) → ONE rollout → wait until fully rolled out.
set -euo pipefail
VERSION=${1:?usage: ./deploy.sh <version>}
CTX=kind-bank-rag
ROOT=$(cd "$(dirname "$0")/.." && pwd)

cd "$ROOT"
echo "1/5 tests";  docker build -q -f worker/Dockerfile --target test -t bank-rag-worker:test . >/dev/null
docker run --rm -v "$ROOT/data/raw:/data:ro" -e DATA_DIR=/data bank-rag-worker:test | tail -1
echo "2/5 build";  docker build -q -f worker/Dockerfile --target prod -t "bank-rag-worker:$VERSION" . >/dev/null
kind load docker-image "bank-rag-worker:$VERSION" --name bank-rag >/dev/null
echo "3/5 credentials (no restart)"; NO_RESTART=1 "$ROOT/k8s/refresh-creds.sh"
echo "4/5 rollout";  sed -i '' -E "s|bank-rag-worker:[0-9.]+|bank-rag-worker:$VERSION|" "$ROOT/k8s/worker-deployment.yaml"
kubectl --context $CTX apply -f "$ROOT/k8s/worker-deployment.yaml" >/dev/null
echo "5/5 waiting for every pod to run $VERSION"
kubectl --context $CTX -n ingestion rollout status deployment/ingest-worker --timeout=180s
echo "DEPLOYED $VERSION: safe to send work"
