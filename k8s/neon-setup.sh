#!/usr/bin/env bash
# Move the transactions database to Neon (managed Postgres, free plan).
# 1. Asks for the Neon OWNER connection string (hidden input, never printed or saved).
# 2. Runs the SAME schema script as k8s/postgres.yaml (table + loader + agent_ro roles).
# 3. Saves app URLs as Kubernetes secrets:
#      ingestion/loader-db  LOADER_DB_URL  (load-transactions Job now writes to Neon)
#      data/neon-creds      AGENT_DB_URL   (agent + eval read as agent_ro)
# The owner password is used once and dropped. Prints only names, never values.
set -euo pipefail
CTX=kind-bank-rag
K="kubectl --context $CTX"
cd "$(dirname "$0")/.."

read -rsp "Paste the Neon owner connection string (input hidden): " OWNER_URL; echo
[[ "$OWNER_URL" == postgresql://* ]] || { echo "not a postgresql:// URL"; exit 1; }

# Direct endpoint, not the pooler: the agent sets statement_timeout at connect time,
# and Neon's pooler (PgBouncer, transaction mode) does not accept startup options.
read -r OWNER_USER HOST < <(python3 - "$OWNER_URL" <<'PY'
import sys, urllib.parse as u
p = u.urlparse(sys.argv[1])
print(p.username, p.hostname.replace("-pooler", ""))
PY
)
OWNER_URL=$(python3 - "$OWNER_URL" <<'PY'
import sys, urllib.parse as u
p = u.urlparse(sys.argv[1])
host = p.hostname.replace("-pooler", "")
netloc = f"{p.username}:{p.password}@{host}"
print(u.urlunparse(p._replace(netloc=netloc, path="/bank", query="sslmode=require")))
PY
)
export OWNER_URL
export LOADER_PASSWORD=$(openssl rand -hex 24) AGENT_RO_PASSWORD=$(openssl rand -hex 24)

# Same schema script prod runs. psql 16 runs in a container so \getenv works.
# POSTGRES_DB holds a full connection string: psql accepts one in --dbname.
yq 'select(.kind=="ConfigMap") | .data["10-bank-schema.sh"]' k8s/postgres.yaml \
  | docker run --rm -i -e LOADER_PASSWORD -e AGENT_RO_PASSWORD \
      -e POSTGRES_USER="$OWNER_USER" -e POSTGRES_DB="$OWNER_URL" postgres:16 sh
unset OWNER_URL

$K create namespace ingestion --dry-run=client -o yaml | $K apply -f - >/dev/null
$K create namespace data --dry-run=client -o yaml | $K apply -f - >/dev/null
$K -n ingestion create secret generic loader-db \
  --from-literal=LOADER_DB_URL="postgresql://loader:${LOADER_PASSWORD}@${HOST}/bank?sslmode=require" \
  --dry-run=client -o yaml | $K apply -f - >/dev/null
$K -n data create secret generic neon-creds \
  --from-literal=AGENT_DB_URL="postgresql://agent_ro:${AGENT_RO_PASSWORD}@${HOST}/bank?sslmode=require" \
  --dry-run=client -o yaml | $K apply -f - >/dev/null
unset LOADER_PASSWORD AGENT_RO_PASSWORD
echo "saved: ingestion/loader-db (points to Neon), data/neon-creds"
