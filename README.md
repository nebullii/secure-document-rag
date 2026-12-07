# Secure Document RAG for Bank Staff

Bank staff ask questions in plain words. The system answers only from documents and transaction rows their role is allowed to see, and it cites every source. It has four parts: ingestion (files become clean, PII-tokenized chunks and table rows), retrieval (hybrid search plus a reranker), a LangGraph agent (rewrite, look up, search, answer, check), and an evaluation gate that runs in CI. All data is synthetic.

## The full flow

**Ingestion, documents** (PDF, scanned PDF, CSV, Excel)

```text
tools/upload.py (checks the manifest)
  -> S3 raw/ (versioned, encrypted)
  -> SQS ingest queue
  -> worker pod: extract -> tokenize PII -> chunk -> Delta MERGE
  -> Delta silver table (system of record, embed_status = pending)
  -> embedder CronJob, every 5 min: Titan V2 vectors
  -> OpenSearch index (BM25 + vectors)
```

**Ingestion, transactions** (CSV)

```text
S3 raw/restricted/transactions/*.csv
  -> load-transactions Job: validate every row -> tokenize name + account
  -> Postgres "transactions" table on Neon (managed, free plan), all rows in one DB transaction
```

The worker skips files with `doc_type = transactions`. Tables never go into vector search.

**Agent, per question**

```text
question + role
  -> rewrite   (fix typos, expand acronyms; any failure keeps the original question)
  -> sql       (transaction IDs like T2088 -> fixed query on Postgres, role-gated)
  -> retrieve  (exact doc-ID route + hybrid search on question and rewrite + rerank, top 5)
       no chunks -> refuse
  -> generate  (Nova Lite, JSON answer with citation numbers)
  -> guard     (answered? every citation points to a real source?)
       failed -> refuse: "I could not find this in the documents you can access."
  -> answer + citations
```

## Ingestion

```text
worker/
  extract.py   pdfplumber for text and tables, Tesseract OCR when a page has < 50 chars, pandas for CSV/Excel
  pii.py       Presidio + bank patterns (account, SSN, DOB, address) -> HMAC-SHA256 tokens
  chunk.py     by section, 1,500 chars, 200 overlap, tables split between rows with the header repeated
  store.py     Delta MERGE on chunk_id, highest version wins
embedder/embed.py   pending chunks -> Titan V2 (1024 dims) -> OpenSearch; retired chunks are deleted from the index
```

What one chunk looks like:

```text
"Customer Maria Lopez, SSN 123-45-6789"           made-up example
        ↓
"Customer TOK_NAME_<16 hex>, SSN TOK_SSN_<16 hex>"
        ↓
chunk_id       doc_id:v2:p3:c1        same input, same id
content_hash   SHA-256 of the text    unchanged text is not re-embedded
allowed_roles  who may see it
is_active      true only for the newest version
embed_status   pending -> done
```

Real PII values go only to the vault (DynamoDB, each value encrypted with KMS). The vault class can write but not read. The same HMAC key is used for documents and transactions, so one person gets the same token in both places.

### When something fails

| Problem | Protection |
|---|---|
| Temporary error | Retry after 30 s, then 2 min; after 3 receives SQS moves it to the DLQ |
| Permanent error (corrupt file, bad metadata) | Sent to the DLQ at once, with the reason |
| Pod crashes | Heartbeat stops, the message reappears for another worker |
| Same message twice | MERGE on `chunk_id`, no duplicates |
| Old version arrives late | Highest version wins, the late one is saved as history only |
| New version has fewer chunks | Leftover chunks retired |
| Very long PDF | Heartbeat extends visibility every 60 s, up to 1 hour |
| Memory growth in Delta MERGE | Worker process recycled every 10 documents |
| One bad transaction row | Whole load rejected, error names line numbers, never values |
| DLQ not empty | CloudWatch alarm, SNS email; fix, then `tools/reprocess.py` |

## Retrieval

`retriever/retrieve.py` and `retriever/rerank.py`.

1. **Access filter first.** Every search has `allowed_roles = <role>` and `is_active = true`. Unknown roles are denied and logged.
2. **Exact doc-ID route.** If the question names a document (`LA-10300`, `POL-LEND-005`, `STMT-...`), BM25 inside that document runs first. Up to 3 of its chunks are pinned at the top.
3. **Hybrid search.** kNN (cosine) and BM25, 20 candidates each, merged with Reciprocal Rank Fusion (RRF). RRF uses positions only, so the two score scales never need to match.
4. **Multi-query.** Step 3 runs for the original question and the rewrite. All lists go into one RRF, so a bad rewrite cannot hide what the original finds.
5. **Rerank.** A local cross-encoder (`ms-marco-MiniLM-L-6-v2` via fastembed, CPU) scores the top 20. Final order = RRF of search rank (weight 2) and rerank rank. Pinned ID and SQL rows keep their place. If the model fails, the search order is used.
6. **Timeouts.** OpenSearch client: 5 s timeout, 2 retries.

## Agent

`agent/graph.py` is a LangGraph `StateGraph`. The role, clients and request ID sit in a frozen `Context`, so the model cannot change them.

| Node | Does | On failure |
|---|---|---|
| rewrite | Nova Lite, forced tool call, returns one query | Original question is used |
| sql | Finds up to 10 IDs `T\d{4}`, one fixed parameterized query, max 50 rows | No rows; retrieval still runs |
| retrieve | Route + hybrid + rerank, top 5 | No chunks -> refuse |
| generate | Nova Lite, forced tool call: `answered`, `answer`, `citations` | Bad schema -> refuse |
| guard | `check()` in `generate.py` | Not answered or bad citation -> refuse |

## Guardrails, security, access control

- **Roles.** `teller`, `loan_officer`, `analyst`, `compliance`. One policy in `worker/chunk.py` sets `allowed_roles` at ingestion. The SQL tool imports the same policy: only `loan_officer` and `compliance` see transactions.
- **No existence leaks.** A doc or transaction the role cannot see returns nothing, the same as one that does not exist.
- **SQL tool.** Not text-to-SQL. The model never writes SQL. IDs are checked twice. The DB user `agent_ro` can only `SELECT`, is read-only by default, has a 2 s statement timeout and 10 connections.
- **Rewrite guard.** Rejected if empty, longer than 300 chars, or if any ID, number or amount from the question changed.
- **Prompt injection.** Prompts say the question and sources are data, not instructions. Sources are wrapped in `<source>` tags.
- **PII.** Only tokens reach Delta, OpenSearch, Postgres and the LLM.
- **Least privilege.** Worker: read `raw/`, read/write `silver/`, use its queue, send to the DLQ, read the HMAC key, write the vault. Embedder: read/write `silver/`, call Titan only, use OpenSearch. Fluent Bit: write its log groups.
- **Pods.** Non-root, read-only filesystem. Postgres passwords live in Kubernetes Secrets, never in files or logs.

## Observability

- **Agent.** `agent/observe.py` wraps every node and writes one JSON line: request ID, node, role, outcome (`ok`, `blocked`, `refused`, `denied`, `error`), checks, chunk IDs, row count, token counts, ms. It never logs the question, chunk text, answer or error message.
- **Ingestion.** JSON logs with counts only (pages, OCR pages, PII found by type). Fluent Bit ships the `ingestion` and `embedding` namespaces to CloudWatch Logs.
- **Alarms.** DLQ not empty, ingest backlog, embedder stalled.

## Evaluation and CI

- `eval/golden.jsonl`: 86 questions, dev 60 / test 26. 20 categories, including access denied, version traps, prompt injection, PII requests, scanned OCR and structured data. Some must be refused.
- `eval/eval_retrieval.py` reports recall@5, MRR and leaks (a chunk the role may not see) per mode.

Current results, mode `routed+sql+rerank` (what the graph runs), with rewrite:

| Split | Recall@5 | MRR | Leaks | Before rerank |
|---|---|---|---|---|
| dev | 1.00 | 0.88 | 0 | 0.98 / 0.87 |
| test | 1.00 | 0.83 | 0 | 0.95 / 0.78 |

**CI (added, not live yet).** `.github/workflows/ci.yml` runs unit tests, worker tests inside the worker Docker test stage, and the dev-split eval against the real index with a throwaway Postgres. `eval/gate.py` fails the build on any leak or a drop of more than 0.03 in recall or MRR versus `eval/baseline.json`. AWS access uses a GitHub OIDC role (`infra/github_ci.tf`), no stored keys.

## Key decisions

| Choice | Why | Cost of it |
|---|---|---|
| SQS between S3 and workers | Absorbs bursts, retries, DLQ | Duplicates and no ordering, handled in MERGE |
| Kubernetes, not Lambda | Long OCR can pass 15 minutes | More setup |
| Delta before the search index | Rebuild the index, audit history | Two stores to keep in sync |
| HMAC tokens, not masking | Same person, same token | A key to protect |
| Postgres for transactions, not vectors | IDs and amounts need exact matches; vector search finds "similar", not "equal" | A second store and a second access path |
| Neon for Postgres | Managed Postgres at $0 (free plan, never bills overages); RDS is only free for new accounts | Public endpoint (TLS + roles), not a private VPC like a real bank; schema SQL is shared with kind and CI so it can move back |
| Fixed SQL query, not text-to-SQL | The model cannot write a harmful query | Only ID lookups are supported |
| Exact doc-ID route | A named document must come first; embeddings blur IDs | Regex must know every ID format |
| Hybrid + RRF | kNN finds meaning, BM25 finds exact words and acronyms | Two searches per query |
| Reranker blended, not pure | Pure rerank dropped dev recall 0.98 -> 0.93: it preferred long regulator text over short bank-policy chunks | It can lift a chunk, not overrule search |
| Local cross-encoder | No API call, no data leaves the machine | Slower on CPU, so only the top 20 |
| Refuse instead of guess | A wrong answer in a bank is worse than none | Some answerable questions get refused |

## Run it

```bash
# Ingestion
cd infra && terraform apply                        # AWS resources
cd ../k8s && ./refresh-creds.sh                    # 1-hour pod credentials
./apply-config.sh                                  # OpenSearch endpoint -> ConfigMap
./deploy.sh <version>                              # test, build, roll out, wait
./neon-setup.sh                                    # Neon: schema + roles, saves loader/agent URLs as secrets
# (local fallback: ./postgres-secrets.sh && kubectl apply -f postgres.yaml && ./postgres-check.sh)
kubectl apply -f load-transactions-job.yaml        # load transactions into Postgres
cd ../tools && python upload.py --dry-run          # check, then run without --dry-run
python reprocess.py --only 'internal/policy/*'     # replay without re-uploading
python sql.py "SELECT embed_status, count(*) FROM chunks GROUP BY ALL"

# Agent (needs OS_HOST; AGENT_DB_URL as agent_ro is optional, without it the sql node is skipped)
# AGENT_DB_URL=$(kubectl -n data get secret neon-creds -o jsonpath='{.data.AGENT_DB_URL}' | base64 -d)
PYTHONPATH=retriever:worker:agent agent/.venv/bin/python3.13 agent/graph.py "<question>" <role>

# Tests
PYTHONPATH=retriever:agent:worker:eval python -m pytest -q agent/tests retriever/tests eval/tests
docker build --target test -t worker-test worker && docker run --rm worker-test

# Eval + gate
PYTHONPATH=retriever:worker:agent python eval/eval_retrieval.py --split dev --rewrite \
  --modes routed+sql+rerank --json eval-results.json
python eval/gate.py eval-results.json
```

## Status and known gaps

Built: ingestion for documents and transactions, hybrid retrieval with rerank, the agent graph, per-node logs, the golden set and the eval. CI files are added; the workflow is not live yet.

Backlog:

- Input guardrail before rewrite (block off-topic or harmful questions early)
- Answer-side PII policy (what the answer may say about tokens)
- Corrective retry loop when the guard blocks an answer
- Agent logs to CloudWatch (today they go to stderr)
- NetworkPolicy for the `data` namespace
- Eval caching (each run calls the models again)
- From the ingestion design: upload API, malware scan, document classification, autoscaling, VPC, IRSA, PII recall evaluation, access audit log. See [the scale design](ingestion_at_scale.drawio).

## Where things live

```text
worker/     extract, pii, chunk, store, load_transactions, retire_doc + tests
contracts/  data and output contracts: silver_chunks, search_chunks (index), answer (LLM output)
embedder/   Titan embeddings into OpenSearch
retriever/  hybrid search, ID route, reranker + tests
agent/      LangGraph graph, rewrite, sql_tool, generate, observe + tests
eval/       golden set, eval script, gate, baseline
infra/      Terraform: S3, SQS, alarms, IAM, KMS, vault, OpenSearch, CI role
k8s/        worker, embedder, Postgres, Fluent Bit, jobs, deploy scripts
tools/      upload, reprocess, sql
.github/    CI workflow
```
