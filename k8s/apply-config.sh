#!/usr/bin/env bash
# Non-secret settings: Terraform output → ConfigMap. Run after terraform apply.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
ENDPOINT=$(terraform -chdir="$ROOT/infra" output -raw opensearch_endpoint)
: "${ENDPOINT:?opensearch_endpoint is empty}"
kubectl --context kind-bank-rag -n embedding create configmap embedder-config \
  --from-literal=OPENSEARCH_ENDPOINT="$ENDPOINT" --dry-run=client -o yaml \
  | kubectl --context kind-bank-rag apply -f -
