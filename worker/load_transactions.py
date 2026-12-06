"""One-shot job: load the October transactions CSV into Postgres with PII tokenized.

S3 raw CSV -> validate every row -> tokenize name + account -> upsert in ONE DB transaction.
A single bad row fails the whole load, so the table is never half-written.
Uses the same HMAC key as the document worker, so a person gets the same token in both places.
"""

import csv
import io
import os
import re
import sys
import time
from datetime import date
from decimal import Decimal, InvalidOperation

import boto3

from pii import DynamoVault, PiiTokenizer
from worker import HMAC_SECRET_ID, PII_KMS_KEY, REGION, VAULT_TABLE, error, info

BUCKET = os.environ.get("RAW_BUCKET", "bank-rag-docs-219244752688")
KEY = os.environ.get("TXN_KEY", "raw/restricted/transactions/transactions_2026-10.csv")
SOURCE_DOC = os.environ.get("TXN_SOURCE_DOC", "TXN-2026-10")
MAX_ROWS = int(os.environ.get("MAX_ROWS", "100000"))        # guardrail: refuse runaway files
MAX_BYTES = int(os.environ.get("MAX_BYTES", str(20 * 1024 * 1024)))

COLUMNS = ["txn_id", "date", "account_number", "customer_name", "type", "amount",
           "merchant_or_counterparty", "channel"]
TXN_ID = re.compile(r"^T[0-9]{4}$")
MAX_AMOUNT = Decimal("999999999999.99")                     # fits numeric(14,2)

UPSERT = """
INSERT INTO transactions (txn_id, date, account_token, customer_token, type, amount,
                          counterparty, channel, source_doc)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (txn_id) DO UPDATE SET
  date = EXCLUDED.date, account_token = EXCLUDED.account_token,
  customer_token = EXCLUDED.customer_token, type = EXCLUDED.type, amount = EXCLUDED.amount,
  counterparty = EXCLUDED.counterparty, channel = EXCLUDED.channel,
  source_doc = EXCLUDED.source_doc, loaded_at = now()
"""


class LoadError(Exception):
    """The file is not loadable. Messages carry row numbers and field names, never values."""

    def __init__(self, msg, rejected=0):
        super().__init__(msg)
        self.rejected = rejected


def _row_problems(row):
    """Return a list of problem names for one CSV row (empty list = valid)."""
    problems = [f"missing {c}" for c in COLUMNS if not (row.get(c) or "").strip()]
    if problems:
        return problems
    if not TXN_ID.match(row["txn_id"].strip()):
        problems.append("bad txn_id")
    try:
        date.fromisoformat(row["date"].strip())
    except ValueError:
        problems.append("bad date")
    try:
        amount = Decimal(row["amount"].strip())
        if not amount.is_finite() or abs(amount) > MAX_AMOUNT or amount.as_tuple().exponent < -2:
            problems.append("bad amount")
    except InvalidOperation:
        problems.append("bad amount")
    return problems


def parse_rows(text):
    """Validate the whole file. Return clean rows, or raise LoadError naming every bad row."""
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames != COLUMNS:
        raise LoadError(f"unexpected header {reader.fieldnames}")
    rows, bad, seen = [], {}, set()
    for line, row in enumerate(reader, start=2):        # line 1 is the header
        if len(rows) + len(bad) >= MAX_ROWS:
            raise LoadError(f"more than {MAX_ROWS} rows")
        if None in row:                                    # extra columns on this line
            bad[line] = ["extra columns"]
            continue
        problems = _row_problems(row)
        if not problems and row["txn_id"].strip() in seen:
            problems.append("duplicate txn_id")
        if problems:
            bad[line] = problems
            continue
        seen.add(row["txn_id"].strip())
        rows.append({k: row[k].strip() for k in COLUMNS})
    if bad:
        detail = "; ".join(f"line {n}: {', '.join(p)}" for n, p in list(bad.items())[:20])
        raise LoadError(f"{len(bad)} bad rows: {detail}", rejected=len(bad))
    if not rows:
        raise LoadError("file has no data rows")
    return rows


def tokenize_rows(rows, tokenizer):
    """Swap name and account for tokens. Real values go only to the vault."""
    stored, out = set(), []
    for r in rows:
        tokens = {}
        for label, field in (("NAME", "customer_name"), ("ACCT", "account_number")):
            token = tokenizer.token_for(label, r[field])
            if token not in stored:
                tokenizer.vault.store(token, label, r[field])
                stored.add(token)
            tokens[label] = token
        out.append((r["txn_id"], date.fromisoformat(r["date"]), tokens["ACCT"], tokens["NAME"],
                    r["type"], Decimal(r["amount"]), r["merchant_or_counterparty"], r["channel"],
                    SOURCE_DOC))
    return out


def upsert(conn, records):
    """All rows in one transaction: any failure rolls everything back."""
    with conn.transaction():
        with conn.cursor() as cur:
            cur.executemany(UPSERT, records)
    return len(records)


def run(s3, tokenizer, connect, bucket=BUCKET, key=KEY):
    """Download, validate, tokenize, load. Returns the stats that were logged."""
    started = time.monotonic()
    try:
        obj = s3.get_object(Bucket=bucket, Key=key)
        if obj.get("ContentLength", 0) > MAX_BYTES:
            raise LoadError(f"file larger than {MAX_BYTES} bytes")
        rows = parse_rows(obj["Body"].read().decode("utf-8-sig"))
        records = tokenize_rows(rows, tokenizer)        # vault writes happen before the DB load
        with connect() as conn:
            loaded = upsert(conn, records)
    except LoadError as exc:
        stats = {"rows_loaded": 0, "rows_rejected": exc.rejected,
                 "ms": round((time.monotonic() - started) * 1000)}
        error("transactions load rejected", key=key, reason=str(exc), **stats)
        raise
    stats = {"rows_loaded": loaded, "rows_rejected": 0, "ms": round((time.monotonic() - started) * 1000)}
    info("transactions loaded", key=key, **stats)
    return stats


def main():
    try:
        import psycopg                                     # imported here so tests need no driver
        db_url = os.environ["LOADER_DB_URL"]               # from the loader-db secret, never logged
        hmac_key = boto3.client("secretsmanager", region_name=REGION).get_secret_value(
            SecretId=HMAC_SECRET_ID)["SecretString"].encode()
        vault = DynamoVault(boto3.client("kms", region_name=REGION),
                            boto3.client("dynamodb", region_name=REGION), PII_KMS_KEY, VAULT_TABLE)
        tokenizer = PiiTokenizer(hmac_key, vault)          # analyzer stays unbuilt: token_for only
        s3 = boto3.client("s3", region_name=REGION)
        run(s3, tokenizer, lambda: psycopg.connect(db_url, connect_timeout=10))
    except LoadError:
        sys.exit(1)                                        # run() already logged the reason
    except Exception as exc:  # noqa: BLE001 - one JSON line for any failure, then non-zero exit
        # type, SQLSTATE and AWS error code only: driver messages can echo row values
        resp = getattr(exc, "response", None)
        code = resp.get("Error", {}).get("Code") if isinstance(resp, dict) else None
        error("transactions load failed", error_type=type(exc).__name__,
              sqlstate=getattr(exc, "sqlstate", None), aws_error=code)
        sys.exit(1)


if __name__ == "__main__":
    main()
