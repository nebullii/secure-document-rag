# Secure Document RAG: Ingestion Layer

Turns bank documents (PDF, scans, CSV, Excel) into clean, PII-tokenized, versioned chunks, ready for AI search.

## The flow

```mermaid
flowchart TD
    UP["tools/upload.py<br/>validates the manifest"] --> RAW[("S3 raw/<br/>versioned, encrypted")]
    RAW -->|event per file| SQS["SQS ingest queue"]
    SQS -->|long polling| W

    subgraph W["Worker pod"]
        direction TB
        E["1 · Extract<br/>pdfplumber, Tesseract OCR, pandas"] --> P["2 · Tokenize PII<br/>Presidio, HMAC-SHA256"]
        P --> C["3 · Chunk<br/>by section, 1,500 chars, 200 overlap"]
        C --> S["4 · Save<br/>Delta MERGE on chunk_id"]
    end

    P -->|real values, write-only| V[("PII vault<br/>DynamoDB + KMS")]
    K["Secrets Manager<br/>HMAC key"] -.-> P
    S --> D[("Delta silver<br/>system of record")]
    D -->|embed_status = pending| EMB["Embedder CronJob"]
    EMB --> OS[("OpenSearch<br/>BM25 + vectors")]
    W -->|failed| DLQ["Dead-letter queue"]
    DLQ --> AL["CloudWatch alarm, SNS email"]
    W -.->|JSON logs| CW["Fluent Bit, CloudWatch Logs"]
```

## What one chunk looks like

```text
"Customer Maria Lopez, SSN 123-45-6789"           made-up example
        ↓
"Customer TOK_NAME_<16 hex>, SSN TOK_SSN_<16 hex>"
        ↓
chunk_id       doc_id:v2:p3:c1        same input, same id
content_hash   SHA-256 of the text    unchanged text is not re-embedded
allowed_roles  who may see it
is_active      true only for the newest version
embed_status   pending → done
```

## When something fails

```mermaid
flowchart LR
    M["Message"] --> R{"Result?"}
    R -->|saved| OK["Delete message"]
    R -->|temporary error| B["Wait 30 s, then 2 min"] --> M
    B -->|3 tries used| DLQ["DLQ"]
    R -->|"permanent error<br/>(corrupt file, bad metadata)"| DLQ
    R -->|pod crashes| BACK["Message reappears"] --> M
    DLQ --> F["Alarm, fix, tools/reprocess.py"]
```

| Problem | Protection |
|---|---|
| Same message twice | MERGE on `chunk_id`, no duplicates |
| Old version arrives late | Highest version wins |
| New version has fewer chunks | Leftover chunks retired |
| Very long PDF | Heartbeat extends visibility, up to 1 hour |
| Memory leak in Delta MERGE | Worker process recycled every 10 documents |

## Security

| Component | Can do only this |
|---|---|
| Worker role | Read `raw/`, read/write `silver/`, use its queue, send to DLQ, read HMAC key, **write** vault |
| Embedder role | Read/write `silver/`, call Titan V2, use OpenSearch |
| Fluent Bit role | Write one log group |

Worker and embedder pods run as non-root with a read-only filesystem. PII values are never logged, only counts.

## Key decisions

| Choice | Why | Cost of it |
|---|---|---|
| SQS between S3 and workers | Absorbs bursts, retries, DLQ | Duplicates and no ordering, handled in MERGE |
| Kubernetes, not Lambda | Long OCR can pass 15 minutes | More setup |
| Delta before vector search | Rebuild the index, audit history | Two stores to keep in sync |
| HMAC tokens, not masking | Same person, same token | A key to protect |

## Run it

```bash
cd infra && terraform apply                        # AWS resources
cd ../k8s && ./refresh-creds.sh                    # 1-hour pod credentials
./deploy.sh 0.8.0                                  # test, build, roll out, wait
cd ../tools && python upload.py --dry-run          # check, then run without --dry-run
python reprocess.py --only 'internal/policy/*'     # replay without re-uploading
python sql.py "SELECT embed_status, count(*) FROM chunks GROUP BY ALL"
```

## Status

| Verified | Result |
|---|---|
| Documents ingested | 65 |
| Chunks | 4,429 active + 1,479 history |
| Delta vs OpenSearch | 4,429 = 4,429, 0 pending |
| Worker tests | 38 passing |

**Not built yet:** upload API, malware scan, document classification, autoscaling, VPC, IRSA, PII recall evaluation, access audit log. See [the scale design](ingestion_at_scale.drawio).

## Where things live

```text
infra/     Terraform: S3, SQS, alarms, IAM, KMS, vault, OpenSearch
worker/    extract, pii, chunk, store + tests + data contract
embedder/  Titan embeddings into OpenSearch
k8s/       manifests, deploy.sh, refresh-creds.sh
tools/     upload, reprocess, sql
```
