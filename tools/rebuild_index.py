"""Rebuild the search index from silver (blue/green) when the index contract changes.

Silver is the system of record, so a new index is filled from it, never copied from the old one:
  1. mark  : every ACTIVE silver row -> embed_status = 'pending' (one Delta update)
  2. the embedder CronJob (new contract) creates the new index and fills it; the alias still
     points at the old index, so the agent keeps working the whole time
  3. count : compare active rows with docs in the new index
  4. switch: move the alias old -> new in ONE atomic call. Rollback = switch back.

Usage:
  python rebuild_index.py mark --confirm
  python rebuild_index.py count  --index bank-rag-chunks-v3-titan-v2-1024
  python rebuild_index.py switch --index bank-rag-chunks-v3-titan-v2-1024 --confirm
"""
import argparse
import os

import boto3
from deltalake import DeltaTable
from opensearchpy import AWSV4SignerAuth, OpenSearch, RequestsHttpConnection

URI = "s3://bank-rag-docs-219244752688/silver/chunks"
ALIAS = "bank-rag-chunks"
REGION = "us-east-2"


def search_client():
    auth = AWSV4SignerAuth(boto3.Session().get_credentials(), REGION, "es")
    return OpenSearch(hosts=[{"host": os.environ["OS_HOST"], "port": 443}], http_auth=auth, use_ssl=True,
                      verify_certs=True, connection_class=RequestsHttpConnection, timeout=30)


def active_rows():
    t = DeltaTable(URI, storage_options={"AWS_REGION": REGION})
    rows = t.to_pyarrow_table(columns=["is_active", "title"], engine="datafusion").to_pylist()
    active = [r for r in rows if r["is_active"]]
    return len(active), sum(r["title"] is None for r in active)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["mark", "count", "switch"])
    ap.add_argument("--index")
    ap.add_argument("--confirm", action="store_true")
    a = ap.parse_args()
    if a.step == "mark":
        n, untitled = active_rows()
        if untitled:
            raise SystemExit(f"{untitled} active rows have no title: replay them first")
        if not a.confirm:
            raise SystemExit(f"would mark {n} active rows pending; add --confirm")
        DeltaTable(URI, storage_options={"AWS_REGION": REGION}).update(
            predicate="is_active = true", new_values={"embed_status": "pending"})
        print(f"marked {n} active rows pending")
    elif a.step == "count":
        n, untitled = active_rows()
        docs = search_client().count(index=a.index)["count"]
        print(f"silver active {n} (untitled {untitled}) | {a.index} docs {docs} | {'MATCH' if n == docs else 'DIFFERENT'}")
    else:
        c = search_client()
        old = list(c.indices.get_alias(name=ALIAS))
        n, _ = active_rows()
        docs = c.count(index=a.index)["count"]
        if docs != n:
            raise SystemExit(f"refusing: {a.index} has {docs} docs, silver has {n} active rows")
        if not a.confirm:
            raise SystemExit(f"would move {ALIAS}: {old} -> {a.index}; add --confirm")
        c.indices.update_aliases(body={"actions": [{"remove": {"index": i, "alias": ALIAS}} for i in old]
                                       + [{"add": {"index": a.index, "alias": ALIAS}}]})
        print(f"{ALIAS}: {old} -> {a.index}")


if __name__ == "__main__":
    main()
