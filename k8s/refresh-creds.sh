#!/usr/bin/env bash
# Give each component short-lived credentials for its OWN least-privilege role.
# Local kind only: on EKS each pod gets its role automatically via IRSA / Pod Identity.
set -euo pipefail
CTX=kind-bank-rag

refresh() {  # refresh <iam-role> <namespace> <workload>
  local role=$1 ns=$2 workload=$3
  local arn creds
  arn=$(aws iam get-role --role-name "$role" --query Role.Arn --output text)
  creds=$(aws sts assume-role --role-arn "$arn" --role-session-name "$role-local" \
    --duration-seconds 3600 --query Credentials --output json)
  kubectl --context $CTX -n "$ns" create secret generic aws-creds \
    --from-literal=AWS_ACCESS_KEY_ID="$(echo "$creds" | python3 -c 'import json,sys;print(json.load(sys.stdin)["AccessKeyId"])')" \
    --from-literal=AWS_SECRET_ACCESS_KEY="$(echo "$creds" | python3 -c 'import json,sys;print(json.load(sys.stdin)["SecretAccessKey"])')" \
    --from-literal=AWS_SESSION_TOKEN="$(echo "$creds" | python3 -c 'import json,sys;print(json.load(sys.stdin)["SessionToken"])')" \
    --dry-run=client -o yaml | kubectl --context $CTX apply -f - >/dev/null
  [ "${NO_RESTART:-}" = 1 ] || kubectl --context $CTX -n "$ns" rollout restart "$workload" >/dev/null 2>&1 || true
  echo "$role → $ns valid until $(echo "$creds" | python3 -c 'import json,sys;print(json.load(sys.stdin)["Expiration"])')"
}

refresh bank-rag-ingest-worker ingestion deployment/ingest-worker
refresh bank-rag-fluent-bit    logging   daemonset/fluent-bit
refresh bank-rag-embedder    embedding cronjob/embedder
