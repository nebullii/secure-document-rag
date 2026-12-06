#!/usr/bin/env bash
# Create the Postgres passwords once. Safe to re-run: existing secrets are kept.
#   data/postgres-creds   POSTGRES_PASSWORD, LOADER_PASSWORD, AGENT_RO_PASSWORD
#   ingestion/loader-db   LOADER_DB_URL (for the load-transactions Job)
# Prints only secret names, never values.
set -euo pipefail
CTX=kind-bank-rag
K="kubectl --context $CTX"

$K create namespace data --dry-run=client -o yaml | $K apply -f - >/dev/null
$K create namespace ingestion --dry-run=client -o yaml | $K apply -f - >/dev/null

if $K -n data get secret postgres-creds >/dev/null 2>&1; then
  echo "data/postgres-creds exists, kept"
else
  # hex passwords: safe inside a URL without escaping
  $K -n data create secret generic postgres-creds \
    --from-literal=POSTGRES_PASSWORD="$(openssl rand -hex 24)" \
    --from-literal=LOADER_PASSWORD="$(openssl rand -hex 24)" \
    --from-literal=AGENT_RO_PASSWORD="$(openssl rand -hex 24)" >/dev/null
  echo "data/postgres-creds created"
fi

if $K -n ingestion get secret loader-db >/dev/null 2>&1; then
  echo "ingestion/loader-db exists, kept"
else
  # Read the loader password into a variable only; it is never echoed
  pw=$($K -n data get secret postgres-creds -o jsonpath='{.data.LOADER_PASSWORD}' | base64 -d)
  $K -n ingestion create secret generic loader-db \
    --from-literal=LOADER_DB_URL="postgresql://loader:${pw}@postgres.data.svc:5432/bank" >/dev/null
  unset pw
  echo "ingestion/loader-db created"
fi
