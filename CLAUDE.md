# Project rules

## HARD RULE: zero money

This is a learning project. It must cost $0. No exceptions without Neha's explicit "yes" in chat for that specific charge.

- Before creating ANY cloud resource, state whether it is always-free, free-tier, or paid. If paid or unsure, stop and ask.
- A zero-spend AWS Budget alert must exist before any AWS resource is created.
- Prefer LocalStack (local S3/SQS/DynamoDB) over real AWS whenever it teaches the same thing.
- Never create: EC2, ECS/Fargate, NAT Gateway, Load Balancers, OpenSearch, SageMaker endpoints/notebooks, RDS, Elastic IPs, KMS customer-managed keys.
- Bedrock is pay-per-call: do not call it. Use local models instead (sentence-transformers for embeddings, Ollama for the LLM).
- Pinecone: Starter (free) plan only, one index.
- Everything in Terraform, and run `terraform destroy` at the end of each session that created real AWS resources.
- Data is synthetic only (data/raw/). No real people, no real bank data.

## RULE: no shortcuts

Build it the way a real bank system works, even when an easier stand-in exists. Example: raw documents are PDF (some scanned), CSV and Excel, never markdown. If a simplification is unavoidable, say so before doing it.
