"""One-off schema migration: silver_chunks v1 -> v2 (adds the nullable 'title' column).

Run BEFORE deploying a worker that writes v2 rows. Explicit migration on purpose:
the worker never changes the table schema by itself. Old rows get title = null until
they are replayed (tools/reprocess.py); same text means no re-embedding.

Usage: python migrate_silver_v2.py [--dry-run]
"""
import argparse

from deltalake import DeltaTable
from deltalake.schema import Field, PrimitiveType

URI = "s3://bank-rag-docs-219244752688/silver/chunks"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--uri", default=URI)
    ap.add_argument("--region", default="us-east-2")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    table = DeltaTable(args.uri, storage_options={"AWS_REGION": args.region})
    names = [f.name for f in table.schema().fields]
    if "title" in names:
        print(f"already v2 (table version {table.version()})")
        return
    if args.dry_run:
        print(f"WOULD ADD title to {len(names)} columns at table version {table.version()}")
        return
    table.alter.add_columns([Field("title", PrimitiveType("string"), nullable=True)])
    print(f"added title: table version {table.version()}")


if __name__ == "__main__":
    main()
