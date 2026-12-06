"""Ingestion worker: poll SQS, download, extract, tokenize PII.

Polls SQS for S3 upload notes, downloads each file, and deletes the note
only after the file was handled. Extraction, chunking and embedding come later.
"""

import json
import logging
import multiprocessing
import os
import signal
import sys
import tempfile
import threading
import time
import urllib.parse

import boto3

from extract import ExtractionError, extract
from pii import DynamoVault, PiiTokenizer
from chunk import chunk_document
from store import ChunkStore, s3_options

# --- Config from environment (12-factor: no settings hard-coded) -----------
QUEUE_NAME = os.environ.get("QUEUE_NAME", "bank-rag-ingest")
DLQ_NAME = os.environ.get("DLQ_NAME", "bank-rag-ingest-dlq")
REGION = os.environ.get("AWS_REGION", "us-east-2")
WAIT_SECONDS = int(os.environ.get("WAIT_SECONDS", "20"))  # long polling
# Errors a retry can never fix: bad file, malformed message
class MetadataError(Exception):
    """File in S3 has missing or inconsistent manifest metadata. Retrying cannot fix it."""


PERMANENT_ERRORS = (ExtractionError, MetadataError, json.JSONDecodeError, KeyError)
HMAC_SECRET_ID = os.environ.get("HMAC_SECRET_ID", "bank-rag/pii-hmac-key")
PII_KMS_KEY = os.environ.get("PII_KMS_KEY", "alias/bank-rag-pii")
VAULT_TABLE = os.environ.get("VAULT_TABLE", "bank-rag-pii-vault")
SILVER_URI = os.environ.get("SILVER_URI", "s3://bank-rag-docs-219244752688/silver/chunks")
HEARTBEAT_SECONDS = int(os.environ.get("HEARTBEAT_SECONDS", "60"))        # how often to say "still working"
VISIBILITY_EXTEND = int(os.environ.get("VISIBILITY_EXTEND", "300"))       # each heartbeat: hidden 5 more min
MAX_PROCESSING_SECONDS = int(os.environ.get("MAX_PROCESSING_SECONDS", "3600"))  # stuck-worker safety cap
# delta-rs MERGE retains ~19 MB per call (measured): recycle the process before memory builds up
MAX_DOCS_PER_PROCESS = int(os.environ.get("MAX_DOCS_PER_PROCESS", "10"))
# Tables go to Postgres (load_transactions.py), never into vector search
STRUCTURED_TYPES = {"transactions"}
BACKOFF_SECONDS = [30, 120]  # retry delays for attempt 1 and 2; attempt 3 goes to DLQ


# --- Structured JSON logs (one line per event, easy to search later) -------
class JsonFormatter(logging.Formatter):
    def format(self, record):
        entry = {"level": record.levelname, "msg": record.getMessage(), "time": self.formatTime(record)}
        entry.update(getattr(record, "extra_fields", {}))
        return json.dumps(entry)


handler = logging.StreamHandler(sys.stdout)
handler.setFormatter(JsonFormatter())
log = logging.getLogger("worker")
log.addHandler(handler)
log.setLevel(logging.INFO)


def info(msg, **fields):
    log.info(msg, extra={"extra_fields": fields})


def error(msg, **fields):
    log.error(msg, extra={"extra_fields": fields})


# --- Graceful shutdown: Kubernetes sends SIGTERM before stopping a pod ----
running = True


def stop(signum, _frame):
    global running
    info("shutdown requested, finishing current message", signal=signum)
    running = False


signal.signal(signal.SIGTERM, stop)
signal.signal(signal.SIGINT, stop)


class Heartbeat:
    """Keep a message hidden while it is being processed (like feeding a parking meter).

    Every `interval` seconds: extend visibility by `extend` seconds.
    Stops when processing ends, or after `max_seconds` so a stuck worker cannot hold a file forever.
    If the worker crashes, heartbeats stop and SQS hands the message to another worker.
    """

    def __init__(self, sqs, queue_url, receipt, interval=HEARTBEAT_SECONDS,
                 extend=VISIBILITY_EXTEND, max_seconds=MAX_PROCESSING_SECONDS):
        self.sqs, self.queue_url, self.receipt = sqs, queue_url, receipt
        self.interval, self.extend, self.max_seconds = interval, extend, max_seconds
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        started = time.monotonic()
        while not self._stop.wait(self.interval):
            if time.monotonic() - started > self.max_seconds:
                error("heartbeat cap reached, releasing message", max_seconds=self.max_seconds)
                return
            try:
                self.sqs.change_message_visibility(QueueUrl=self.queue_url, ReceiptHandle=self.receipt,
                                                   VisibilityTimeout=self.extend)
            except Exception as exc:  # noqa: BLE001 - a missed heartbeat must not crash processing
                error("heartbeat failed", error=repr(exc))

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join()


def parse_note(body):
    """Return a list of (bucket, key) from an S3 event note. Empty for test notes."""
    note = json.loads(body)
    if note.get("Event") == "s3:TestEvent":
        return []
    files = []
    for record in note.get("Records", []):
        bucket = record["s3"]["bucket"]["name"]
        # S3 URL-encodes keys in events ("my file.pdf" arrives as "my+file.pdf")
        key = urllib.parse.unquote_plus(record["s3"]["object"]["key"])
        files.append((bucket, key))
    return files


def doc_from_metadata(meta, key, job_id):
    """Turn the S3 object metadata (set by tools/upload.py) into document facts for the chunker."""
    missing = [f for f in ("doc-id", "version", "sensitivity", "doc-type", "title") if not meta.get(f)]
    if missing:
        raise MetadataError(f"missing metadata {missing} on {key}")
    # Defense: metadata may not claim a lower sensitivity than the folder the file sits in
    if not key.startswith(f"raw/{meta['sensitivity']}/"):
        raise MetadataError(f"sensitivity {meta['sensitivity']!r} does not match path {key}")
    effective = meta.get("effective-date")
    return {"doc_id": meta["doc-id"], "version": meta["version"], "key": key, "title": meta["title"],
            "sensitivity": meta["sensitivity"], "doc_type": meta["doc-type"],
            "effective_date": None if effective in (None, "unknown") else effective, "job_id": job_id}


def handle_file(s3, tokenizer, store, bucket, key, job_id):
    """Download, extract, tokenize PII, chunk, save to Delta. Real values go only to the vault."""
    doc = doc_from_metadata(s3.head_object(Bucket=bucket, Key=key)["Metadata"], key, job_id)
    if doc["doc_type"] in STRUCTURED_TYPES:
        info("skipped structured file", key=key, doc_id=doc["doc_id"], doc_type=doc["doc_type"],
             reason="loaded into postgres by load_transactions")
        return []
    suffix = os.path.splitext(key)[1]
    with tempfile.NamedTemporaryFile(suffix=suffix) as tmp:
        s3.download_fileobj(bucket, key, tmp)
        tmp.flush()
        started = time.monotonic()
        pages = extract(tmp.name)
    pii_counts = {}
    for p in pages:
        p["text"], found = tokenizer.tokenize(p["text"])
        p["tables"] = [tokenizer.tokenize(t)[0] for t in p["tables"]]
        for f in found:
            pii_counts[f["label"]] = pii_counts.get(f["label"], 0) + 1
    ocr_pages = [p for p in pages if p["method"] == "ocr"]
    info("extracted", key=key, pages=len(pages),
         methods=sorted({p["method"] for p in pages}),
         tables=sum(len(p["tables"]) for p in pages),
         ocr_pages=len(ocr_pages),
         min_ocr_confidence=min((p["ocr_confidence"] for p in ocr_pages), default=None),
         chars=sum(len(p["text"]) for p in pages),
         pii_found=pii_counts,  # counts by type only, never values
         seconds=round(time.monotonic() - started, 2))
    chunks = chunk_document(pages, doc)
    store.save(chunks)
    info("saved to delta", key=key, doc_id=doc["doc_id"], version=doc["version"], chunks=len(chunks))
    return chunks


def main(max_docs=MAX_DOCS_PER_PROCESS):
    sqs = boto3.client("sqs", region_name=REGION)
    s3 = boto3.client("s3", region_name=REGION)
    queue_url = sqs.get_queue_url(QueueName=QUEUE_NAME)["QueueUrl"]
    dlq_url = sqs.get_queue_url(QueueName=DLQ_NAME)["QueueUrl"]
    # Load the HMAC key and the NLP model ONCE at startup, not per file
    hmac_key = boto3.client("secretsmanager", region_name=REGION).get_secret_value(
        SecretId=HMAC_SECRET_ID)["SecretString"].encode()
    vault = DynamoVault(boto3.client("kms", region_name=REGION),
                        boto3.client("dynamodb", region_name=REGION), PII_KMS_KEY, VAULT_TABLE)
    tokenizer = PiiTokenizer(hmac_key, vault)
    store = ChunkStore(SILVER_URI, s3_options(REGION))
    info("worker started", queue=QUEUE_NAME, region=REGION, pid=os.getpid())
    handled = 0

    while running:
        resp = sqs.receive_message(
            QueueUrl=queue_url,
            MaxNumberOfMessages=1,
            WaitTimeSeconds=WAIT_SECONDS,
            AttributeNames=["ApproximateReceiveCount"],
        )
        for msg in resp.get("Messages", []):
            attempt = int(msg["Attributes"]["ApproximateReceiveCount"])
            try:
                files = parse_note(msg["Body"])
                if not files:
                    info("skipped test note", message_id=msg["MessageId"])
                with Heartbeat(sqs, queue_url, msg["ReceiptHandle"]):
                    for bucket, key in files:
                        handle_file(s3, tokenizer, store, bucket, key, msg["MessageId"])
                # Delete ONLY after success: this is how SQS knows the work is done
                sqs.delete_message(QueueUrl=queue_url, ReceiptHandle=msg["ReceiptHandle"])
            except PERMANENT_ERRORS as exc:
                # Poison message: retrying cannot fix it, so park it in the DLQ with the reason
                sqs.send_message(
                    QueueUrl=dlq_url,
                    MessageBody=msg["Body"],
                    MessageAttributes={
                        "error_type": {"DataType": "String", "StringValue": type(exc).__name__},
                        "error": {"DataType": "String", "StringValue": str(exc)[:1000]},
                        "original_message_id": {"DataType": "String", "StringValue": msg["MessageId"]},
                    },
                )
                sqs.delete_message(QueueUrl=queue_url, ReceiptHandle=msg["ReceiptHandle"])
                error("poison message sent to DLQ", message_id=msg["MessageId"],
                      error_type=type(exc).__name__, error=str(exc))
            except Exception as exc:  # noqa: BLE001 - log every failure, let SQS retry
                delay = BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS)) - 1]
                error("failed, will retry", message_id=msg["MessageId"], attempt=attempt,
                      retry_in_seconds=delay, error=repr(exc))
                # Exponential-style backoff: hide the note longer after each failure
                sqs.change_message_visibility(QueueUrl=queue_url, ReceiptHandle=msg["ReceiptHandle"],
                                              VisibilityTimeout=delay)
            handled += 1
            if handled >= max_docs:
                info("recycling: fresh process to release library memory", handled=handled, pid=os.getpid())
                return
    info("worker stopped")


def supervise():
    """Parent process: start a fresh worker process after each recycle (like gunicorn max_requests).
    Kubernetes only sees this process, so recycling never shows up as a container restart."""
    ctx = multiprocessing.get_context("spawn")      # fresh interpreter each time: nothing inherited
    child = {"proc": None}

    def forward(signum, _frame):
        global running
        running = False
        if child["proc"] is not None and child["proc"].is_alive():
            os.kill(child["proc"].pid, signum)      # worker finishes its current message, then exits

    signal.signal(signal.SIGTERM, forward)
    signal.signal(signal.SIGINT, forward)
    while running:
        child["proc"] = ctx.Process(target=main, name="ingest-worker")
        child["proc"].start()
        child["proc"].join()
        if child["proc"].exitcode != 0 and running:
            error("worker process died, starting a fresh one", exit_code=child["proc"].exitcode)
            time.sleep(5)                           # avoid a hot restart loop
    info("supervisor stopped")


if __name__ == "__main__":
    supervise()
