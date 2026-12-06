#!/usr/bin/env bash
# Failure tests for Postgres guardrails, run as agent_ro inside the pod.
# The password goes from the secret into PGPASSWORD inside the container; it is never printed.
set -uo pipefail
CTX=kind-bank-rag
fails=0

q() {  # q <sql>: run as agent_ro, print output and errors
  kubectl --context $CTX -n data exec -i postgres-0 -- sh -c \
    'PGPASSWORD="$AGENT_RO_PASSWORD" psql -h 127.0.0.1 -U agent_ro -d bank -tA -v ON_ERROR_STOP=1 -c "$1"' _ "$1" 2>&1
}
check() {  # check <name> <output> <pattern>
  if grep -qE "$3" <<<"$2"; then echo "PASS $1"; else echo "FAIL $1"; fails=$((fails + 1)); fi
}

check "count is 220"        "$(q 'select count(*) from transactions')" '^220$'
check "insert refused"      "$(q "insert into transactions(txn_id,date,account_token,customer_token,type,amount,counterparty,channel) values ('T0000','2026-10-01','a','b','c',1,'d','e')")" 'read-only transaction'
check "insert refused even in a read-write tx" "$(q "set transaction read write; insert into transactions(txn_id,date,account_token,customer_token,type,amount,counterparty,channel) values ('T0000','2026-10-01','a','b','c',1,'d','e')")" 'permission denied'
check "2s timeout"          "$(q 'select pg_sleep(3)')" 'statement timeout'
check "no create table"     "$(q 'set transaction read write; create table x(i int)')" 'permission denied|read-only'
check "T2088 is tokenized"  "$(q "select left(customer_token, 9) from transactions where txn_id='T2088'")" '^TOK_NAME_$'

echo "{\"level\":\"INFO\",\"msg\":\"postgres check\",\"failed\":$fails}"
exit $fails
