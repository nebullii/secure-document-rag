"""Silver layer: chunks as a Delta table on S3, the system of record.

The table schema comes from contracts/silver_chunks.v2.json (single source of truth).
- MERGE on chunk_id: a retry or re-upload updates rows instead of duplicating them.
- New document version: older versions of the same doc_id get is_active = false
  (kept for audit and time travel, excluded from search).
"""

import json
import pathlib
import re

import pyarrow as pa
from deltalake import DeltaTable, write_deltalake
from deltalake.exceptions import DeltaError, TableNotFoundError

def contract_path(name):
    """contracts/ sits next to this file inside the image, and at the repo root in development."""
    here = pathlib.Path(__file__).parent
    for folder in (here / "contracts", here.parent / "contracts"):
        if (folder / name).exists():
            return folder / name
    raise FileNotFoundError(f"contract {name} not found")


CONTRACT = contract_path("silver_chunks.v2.json")
TYPES = {"string": pa.string(), "int32": pa.int32(), "float64": pa.float64(),
         "bool": pa.bool_(), "list<string>": pa.list_(pa.string())}
SAFE_ID = re.compile(r"^[A-Za-z0-9._:-]+$")  # doc_id/version go into SQL predicates: allow-list only


def load_schema(path=CONTRACT):
    """Build the Delta/Arrow schema from the contract file."""
    contract = json.loads(path.read_text())
    return pa.schema([pa.field(c["name"], TYPES[c["type"]], nullable=c["nullable"])
                      for c in contract["columns"]])


SCHEMA = load_schema()


class ChunkStore:
    def __init__(self, table_uri, storage_options=None):
        self.uri = table_uri
        self.opts = storage_options or {}

    def save(self, chunks):
        if not chunks:
            return
        doc_id, version = chunks[0]["doc_id"], chunks[0]["version"]
        if not (SAFE_ID.match(doc_id) and SAFE_ID.match(version)):
            raise ValueError(f"unsafe doc_id/version: {doc_id!r} {version!r}")
        if not version.isdigit():
            raise ValueError(f"version must be a whole number, got {version!r}")

        try:
            table = DeltaTable(self.uri, storage_options=self.opts)
        except TableNotFoundError:
            try:
                write_deltalake(self.uri, pa.Table.from_pylist(chunks, schema=SCHEMA),
                                storage_options=self.opts)   # first write creates the table
                return
            except DeltaError as exc:
                if "already exists" not in str(exc):
                    raise
                # Race: another worker created the table a moment ago. Open it and merge normally.
                table = DeltaTable(self.uri, storage_options=self.opts)

        # Out-of-order arrival: SQS does not guarantee order, so the HIGHEST version must win
        newest = self._newest_version(table, doc_id)
        is_latest = newest is None or int(version) >= newest
        if not is_latest:
            chunks = [dict(c, is_active=False) for c in chunks]   # older version arrived late: history only
        data = pa.Table.from_pylist(chunks, schema=SCHEMA)   # fails loudly if a chunk breaks the contract

        keep_status = {c: f"s.{c}" for c in SCHEMA.names if c != "embed_status"}
        (table.merge(source=data, predicate="t.chunk_id = s.chunk_id",
                     source_alias="s", target_alias="t")
              # Same text as before: refresh metadata but keep embed_status (no paying to re-embed)
              .when_matched_update(updates=keep_status, predicate="t.content_hash = s.content_hash")
              # Text changed: take the new row, embed_status = "pending"
              .when_matched_update_all(predicate="t.content_hash <> s.content_hash")
              .when_not_matched_insert_all()
              .execute())

        # Orphans: rows of this same doc version that this run no longer produced
        ids = [c["chunk_id"] for c in chunks]
        if not all(SAFE_ID.match(i) for i in ids):
            raise ValueError("unsafe chunk_id")
        id_list = ", ".join(f"'{i}'" for i in ids)
        table.update(predicate=f"doc_id = '{doc_id}' AND version = '{version}' AND is_active = true "
                               f"AND chunk_id NOT IN ({id_list})",
                     new_values={"is_active": False})

        # Only the newest version may retire the others
        if is_latest:
            table.update(predicate=f"doc_id = '{doc_id}' AND version != '{version}' AND is_active = true",
                         new_values={"is_active": False})

    def _newest_version(self, table, doc_id):
        rows = table.to_pyarrow_table(columns=["doc_id", "version"], engine="datafusion").to_pylist()
        versions = [int(r["version"]) for r in rows if r["doc_id"] == doc_id and r["version"].isdigit()]
        return max(versions, default=None)

def s3_options(region):
    """Delta on S3. delta-rs 1.x makes concurrent commits safe with S3 conditional writes
    (S3 rejects a second writer for the same commit number). No lock table needed."""
    return {"AWS_REGION": region}
