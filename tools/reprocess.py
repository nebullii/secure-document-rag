"""Re-run documents through the pipeline WITHOUT re-uploading them (replay).

Sends the same kind of message S3 sends, straight into the ingest queue.
raw/ stays untouched: it remains the true record of what the bank received.

Usage:
  python reprocess.py --only "internal/policy/loan_policy_v3.pdf" --dry-run
  python reprocess.py --only "internal/policy/*"
"""

import argparse
import csv
import fnmatch
import json
import pathlib
import urllib.parse

import boto3


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", required=True, help="glob on manifest path; required so nobody replays everything by accident")
    ap.add_argument("--data-dir", default="../data/raw")
    ap.add_argument("--bucket", default="bank-rag-docs-219244752688")
    ap.add_argument("--queue", default="bank-rag-ingest")
    ap.add_argument("--region", default="us-east-2")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    rows = [r for r in csv.DictReader(open(pathlib.Path(args.data_dir) / "manifest.csv"))
            if fnmatch.fnmatch(r["path"], args.only)]
    if not rows:
        raise SystemExit(f"no manifest rows match {args.only!r}")

    s3 = boto3.client("s3", region_name=args.region)
    sqs = boto3.client("sqs", region_name=args.region)
    queue_url = sqs.get_queue_url(QueueName=args.queue)["QueueUrl"]

    for r in rows:
        key = f"raw/{r['path']}"
        s3.head_object(Bucket=args.bucket, Key=key)          # fail fast if the file was never uploaded
        message = {"Records": [{"eventSource": "bank-rag:reprocess",
                                "s3": {"bucket": {"name": args.bucket},
                                       "object": {"key": urllib.parse.quote_plus(key)}}}]}
        if args.dry_run:
            print(f"WOULD REPLAY {key}")
            continue
        sqs.send_message(QueueUrl=queue_url, MessageBody=json.dumps(message))
        print(f"REPLAYED {key}")


if __name__ == "__main__":
    main()
