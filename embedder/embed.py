"""Embedder: Delta (active + pending chunks) -> Titan V2 -> OpenSearch -> mark done in Delta."""

import json
import logging
import os
import pathlib
import sys
from concurrent.futures import ThreadPoolExecutor

import boto3
import pyarrow as pa
from botocore.config import Config
from deltalake import DeltaTable
from opensearchpy import AWSV4SignerAuth, OpenSearch, RequestsHttpConnection, helpers

MODEL_ID = "amazon.titan-embed-text-v2:0"
DIMENSIONS = 1024
REGION = os.environ.get("AWS_REGION", "us-east-2")
SILVER_URI = os.environ.get("SILVER_URI", "s3://bank-rag-docs-219244752688/silver/chunks")
OPENSEARCH_ENDPOINT = os.environ.get("OPENSEARCH_ENDPOINT", "")
MAX_PER_RUN = int(os.environ.get("MAX_PER_RUN", "1000"))
BATCH_SIZE = int(os.environ.get("BATCH_SIZE", "50"))
WORKERS = int(os.environ.get("WORKERS", "4"))
def contract_path(name):
    """contracts/ sits next to this file inside the image, and at the repo root in development."""
    here = pathlib.Path(__file__).parent
    for folder in (here / "contracts", here.parent / "contracts"):
        if (folder / name).exists():
            return folder / name
    raise FileNotFoundError(f"contract {name} not found")


CONTRACT = contract_path("search_chunks.v3.json")

COLUMNS = ["chunk_id", "doc_id", "title", "version", "doc_type", "sensitivity", "allowed_roles", "is_active",
           "effective_date", "section", "page", "source_key", "text", "embed_text", "embed_status"]
INDEX_FIELDS = [c for c in COLUMNS if c != "embed_status"]

logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")
log = logging.getLogger("embedder")


def info(msg, **fields):
    log.info(json.dumps({"level": "INFO", "msg": msg, **fields}))


def titan_embed(bedrock, text):
    """One chunk -> 1024 numbers. Fails loudly if the size is ever wrong."""
    resp = bedrock.invoke_model(modelId=MODEL_ID, contentType="application/json", accept="application/json",
                                body=json.dumps({"inputText": text, "dimensions": DIMENSIONS, "normalize": True}))
    vector = json.loads(resp["body"].read())["embedding"]
    if len(vector) != DIMENSIONS:
        raise ValueError(f"expected {DIMENSIONS} dims, got {len(vector)}")
    return vector


def read_work(table_uri, storage_options, max_per_run=MAX_PER_RUN):
    """Step 1: what needs doing?
    - todo:  active chunks not yet in the index (embed_status = pending), at most max_per_run
    - stale: retired chunks that are still in the index (inactive but embed_status = done)
    """
    rows = DeltaTable(table_uri, storage_options=storage_options).to_pyarrow_table(
        columns=COLUMNS, engine="datafusion").to_pylist()
    pending = [r for r in rows if r["is_active"] and r["embed_status"] == "pending"]
    stale = [r["chunk_id"] for r in rows if not r["is_active"] and r["embed_status"] == "done"]
    return pending[:max_per_run], stale, len(pending)


def build_doc(row, vector):
    """Step 3: Delta row + its vector -> the document OpenSearch stores.
    Keeps the search fields (text, filters, citation info), adds the vector,
    and leaves out embed_text / embed_status (pipeline bookkeeping, not search data).
    """
    doc = {field: row[field] for field in INDEX_FIELDS}
    doc["embedding"] = vector
    return doc


INDEX_ALIAS = "bank-rag-chunks"   # what search queries; points at exactly one real index


def index_name(contract):
    """Contract version + model + size in the name, e.g. bank-rag-chunks-v1-titan-v2-1024."""
    return f"{contract['name']}-titan-v2-{DIMENSIONS}"


def ensure_index(client, contract):
    """Step 4: create the index from the contract if missing; point the alias at it the first time.
    An existing alias is never moved automatically: switching models is a deliberate cutover."""
    name = index_name(contract)
    if not client.indices.exists(index=name):
        client.indices.create(index=name, body={"settings": contract["settings"],
                                                "mappings": contract["mappings"]})
    if not client.indices.exists_alias(name=INDEX_ALIAS):
        client.indices.put_alias(index=name, name=INDEX_ALIAS)
    return name


def bulk_upsert(client, index, docs):
    """Step 5: send many documents to OpenSearch in ONE request.
    _id = chunk_id, so sending the same chunk again REPLACES it (never a duplicate).
    Returns the chunk_ids that failed, so they stay "pending" and retry next run."""
    actions = [{"_op_type": "index", "_index": index, "_id": d["chunk_id"], "_source": d} for d in docs]
    _, errors = helpers.bulk(client, actions, raise_on_error=False, raise_on_exception=False)
    return {item["_id"] for err in errors for item in err.values()}


def mark_status(table_uri, storage_options, statuses):
    """Step 6: write embed_status back to Delta for many chunks in ONE merge.
    statuses = {chunk_id: "done" or "pending"}. Only embed_status changes; every other column is untouched.
    One merge per run on purpose: delta-rs MERGE retains ~19 MB per call (measured)."""
    if not statuses:
        return
    source = pa.table({"chunk_id": list(statuses), "embed_status": list(statuses.values())})
    (DeltaTable(table_uri, storage_options=storage_options)
        .merge(source=source, predicate="t.chunk_id = s.chunk_id", source_alias="s", target_alias="t")
        .when_matched_update(updates={"embed_status": "s.embed_status"})
        .execute())


def bulk_delete(client, index, chunk_ids):
    """Step 7: remove retired chunks from the search index.
    "Not found" (404) counts as success: already gone is the goal.
    Returns the chunk_ids that failed, so they get retried next run."""
    actions = [{"_op_type": "delete", "_index": index, "_id": cid} for cid in chunk_ids]
    _, errors = helpers.bulk(client, actions, raise_on_error=False, raise_on_exception=False)
    return {item["_id"] for err in errors for item in err.values() if item.get("status") != 404}


def run(client, contract, embed_fn, table_uri, storage_options=None,
        max_per_run=MAX_PER_RUN, batch_size=BATCH_SIZE, workers=WORKERS):
    """One CronJob run: steps 1 to 7 in order."""
    opts = storage_options or {}
    index = ensure_index(client, contract)                                  # step 4
    todo, stale, total_pending = read_work(table_uri, opts, max_per_run)    # step 1

    statuses, failed = {}, 0
    with ThreadPoolExecutor(workers) as pool:
        for i in range(0, len(todo), batch_size):                           # 50 at a time
            batch = todo[i:i + batch_size]
            vectors = list(pool.map(embed_fn, [r["embed_text"] for r in batch]))   # step 2, 4 in parallel
            docs = [build_doc(r, v) for r, v in zip(batch, vectors)]        # step 3
            bad = bulk_upsert(client, index, docs)                          # step 5
            failed += len(bad)
            statuses.update({d["chunk_id"]: "done" for d in docs if d["chunk_id"] not in bad})

    if stale:
        bad = bulk_delete(client, index, stale)                             # step 7
        statuses.update({cid: "pending" for cid in stale if cid not in bad})

    mark_status(table_uri, opts, statuses)                                  # step 6, ONE merge at the end
    result = {"embedded": sum(s == "done" for s in statuses.values()), "failed": failed,
              "removed": sum(s == "pending" for s in statuses.values()),
              "remaining": total_pending - len(todo)}
    info("embed run finished", index=index, **result)
    return result


def main():
    """Entry point for the CronJob: build the AWS clients, then do one run."""
    if not OPENSEARCH_ENDPOINT:
        raise SystemExit("OPENSEARCH_ENDPOINT is not set")
    # Titan client: "adaptive" retries slow down automatically when AWS throttles us
    bedrock = boto3.client("bedrock-runtime", region_name=REGION,
                           config=Config(retries={"mode": "adaptive", "max_attempts": 10}))
    # OpenSearch client: every request signed with the embedder's IAM credentials (SigV4)
    auth = AWSV4SignerAuth(boto3.Session().get_credentials(), REGION, "es")
    client = OpenSearch(hosts=[{"host": OPENSEARCH_ENDPOINT, "port": 443}], http_auth=auth,
                        use_ssl=True, verify_certs=True, connection_class=RequestsHttpConnection,
                        pool_maxsize=WORKERS * 2,
                        timeout=60, retry_on_timeout=True, max_retries=3)  # small nodes are slow at one-off ops (index creation)
    contract = json.loads(CONTRACT.read_text())
    run(client, contract, lambda text: titan_embed(bedrock, text), SILVER_URI, {"AWS_REGION": REGION})


if __name__ == "__main__":
    main()
