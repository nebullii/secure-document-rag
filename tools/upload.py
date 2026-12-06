"""Upload documents to S3 raw/ with their manifest metadata attached.

Usage:
  python upload.py --dry-run                   # validate + show what would upload
  python upload.py --only "internal/policy/*"  # upload a subset
  python upload.py                             # upload everything that changed
"""

import argparse
import base64
import csv
import fnmatch
import hashlib
import pathlib
import re
import sys

import boto3

SENSITIVITY = {"public", "internal", "restricted"}
DOC_TYPES = {"faq", "regulation", "complaints", "policy", "memo", "procedure",
             "statement", "application", "transactions"}
SAFE_ID = re.compile(r"^[A-Za-z0-9._:-]+$")
DATE = re.compile(r"^(\d{4}-\d{2}-\d{2}|unknown)$")


def validate(row, data_dir):
    """Return a list of problems with one manifest row (empty list = valid)."""
    problems = []
    for field in ("doc_id", "path", "sensitivity", "doc_type", "version", "effective_date", "owner", "title"):
        if not row.get(field, "").strip():
            problems.append(f"missing {field}")
    if row.get("sensitivity") not in SENSITIVITY:
        problems.append(f"bad sensitivity {row.get('sensitivity')!r}")
    if row.get("doc_type") not in DOC_TYPES:
        problems.append(f"bad doc_type {row.get('doc_type')!r}")
    if not SAFE_ID.match(row.get("doc_id", "")) or not SAFE_ID.match(row.get("version", "")):
        problems.append("doc_id/version has unsafe characters")
    if not row.get("version", "").isdigit():
        problems.append(f"version must be a whole number, got {row.get('version')!r}")
    if not DATE.match(row.get("effective_date", "")):
        problems.append(f"bad effective_date {row.get('effective_date')!r}")
    path = (data_dir / row.get("path", "")).resolve()
    if data_dir.resolve() not in path.parents:
        problems.append("path escapes the data folder")
    elif not path.is_file():
        problems.append("file not found")
    if not row.get("path", "").startswith(f"{row.get('sensitivity')}/"):
        problems.append("path folder does not match sensitivity")
    return problems


def sha256_b64(path):
    return base64.b64encode(hashlib.sha256(path.read_bytes()).digest()).decode()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default="../data/raw")
    ap.add_argument("--bucket", default="bank-rag-docs-219244752688")
    ap.add_argument("--region", default="us-east-2")
    ap.add_argument("--only", default="*", help="glob on manifest path, e.g. 'internal/policy/*'")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    data_dir = pathlib.Path(args.data_dir)
    rows = [r for r in csv.DictReader(open(data_dir / "manifest.csv")) if fnmatch.fnmatch(r["path"], args.only)]

    # 1. Validate EVERYTHING before uploading ANYTHING
    bad = {r["path"]: p for r in rows if (p := validate(r, data_dir))}
    if bad:
        for path, problems in bad.items():
            print(f"INVALID {path}: {', '.join(problems)}")
        sys.exit(1)
    print(f"{len(rows)} rows valid")

    s3 = boto3.client("s3", region_name=args.region)
    counts = {"uploaded": 0, "unchanged": 0}
    for r in rows:
        file = data_dir / r["path"]
        key = f"raw/{r['path']}"
        checksum = sha256_b64(file)
        metadata = {"doc-id": r["doc_id"], "version": r["version"], "effective-date": r["effective_date"],
                    "sensitivity": r["sensitivity"], "doc-type": r["doc_type"], "owner": r["owner"], "title": r["title"]}

        # 2. Skip unchanged files: same bytes AND same metadata already in S3
        try:
            head = s3.head_object(Bucket=args.bucket, Key=key, ChecksumMode="ENABLED")
            if head.get("ChecksumSHA256") == checksum and head.get("Metadata") == metadata:
                counts["unchanged"] += 1
                continue
        except s3.exceptions.ClientError:
            pass  # not in S3 yet

        if args.dry_run:
            print(f"WOULD UPLOAD {key}  {metadata}")
            continue
        # 3. Upload with checksum: S3 rejects the file if the bytes arrive corrupted
        s3.put_object(Bucket=args.bucket, Key=key, Body=file.read_bytes(),
                      ChecksumSHA256=checksum, Metadata=metadata)
        counts["uploaded"] += 1
        print(f"UPLOADED {key}")
    print(counts)


if __name__ == "__main__":
    main()
