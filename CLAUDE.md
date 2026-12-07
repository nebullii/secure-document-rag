# Project rules

## HARD RULE: zero money out of pocket

This is a learning project. Real money must never be charged. AWS credits may pay for the services Neha already approved (list below). Anything else that could cost money needs her explicit "yes" in chat for that specific charge.

Free: Neon Postgres (free plan, no overage billing).

Approved, paid from credits:
- OpenSearch domain `bank-rag-search` (one t3.small.search node): the hybrid search index.
- Bedrock: Titan Text Embeddings V2 (embeddings) and Nova Lite (rewrite + generate). Calls go through the code only: the embedder, the agent, the eval and the CI gate.
- S3, SQS, DynamoDB (PII vault), KMS, CloudWatch Logs, as defined in `infra/`.

Rules:
- Before creating ANY new cloud resource, state whether it is always-free, free-tier, or paid. If paid or unsure, stop and ask.
- Never create without a "yes": EC2, ECS/Fargate, NAT Gateway, Load Balancers, RDS, SageMaker endpoints/notebooks, Elastic IPs, a second OpenSearch domain, or new Bedrock models.
- Prefer local and free: Kubernetes runs in kind on the Mac (worker, embedder); the reranker is a local model (fastembed, CPU).
- Everything in Terraform (`infra/`) or Kubernetes YAML (`k8s/`).
- Data is synthetic only (`data/raw/`). No real people, no real bank data.

## RULE: no shortcuts

Build it the way a real bank system works, even when an easier stand-in exists. Example: raw documents are PDF (some scanned), CSV and Excel, never markdown. If a simplification is unavoidable, say so before doing it.

## Architecture (see README.md for the full picture)

- Documents: S3 -> SQS -> worker (kind) -> PII tokens -> chunks -> Delta on S3 -> embedder -> OpenSearch.
- Transactions: CSV -> load job -> Postgres on Neon (free plan, project `bank-rag`, Ohio; read-only `agent_ro` for the agent). Not vectorized. Setup: `k8s/neon-setup.sh`. `k8s/postgres.yaml` holds the shared schema SQL and is the local fallback.
- Agent: LangGraph rewrite -> sql -> retrieve (exact-ID route + multi-query hybrid + rerank) -> generate -> guard.
- Every node ships with a guardrail, one JSON log line, and a failure test.
- Eval: `eval/golden.jsonl`; CI gate fails on any leak or a drop below `eval/baseline.json`.
