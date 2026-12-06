"""Retire one document from search: its active chunks become is_active = false in Delta.
The embedder then deletes them from OpenSearch. Delta keeps the history (time travel).

Usage: python retire_doc.py TXN-2026-10
"""
import json, os, re, sys, time

from deltalake import DeltaTable

from store import s3_options

DOC_ID = re.compile(r"^[A-Z]+(?:-[A-Z0-9]+)+$")     # guardrail: the value goes into a predicate


def retire(table, doc_id):
    if not DOC_ID.match(doc_id):
        raise ValueError("bad doc_id")
    result = table.update(predicate=f"doc_id = '{doc_id}' AND is_active = true",
                          new_values={"is_active": False})
    return result.get("num_updated_rows", 0)


def main():
    started = time.monotonic()
    region = os.environ.get("AWS_REGION", "us-east-2")
    table = DeltaTable(os.environ["SILVER_URI"], storage_options=s3_options(region))
    doc_id = sys.argv[1]
    rows = retire(table, doc_id)
    print(json.dumps({"level": "INFO", "msg": "document retired", "doc_id": doc_id,
                      "chunks_deactivated": rows, "delta_version": table.version(),
                      "ms": round((time.monotonic() - started) * 1000)}))


if __name__ == "__main__":
    main()
