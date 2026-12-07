"""Retriever v1: question + role -> top_k allowed chunks (vector search only)."""
import boto3
from botocore.config import Config
import json, logging, os, re, sys
from opensearchpy import AWSV4SignerAuth, OpenSearch, RequestsHttpConnection

REGION = "us-east-2"
INDEX = "bank-rag-chunks"
MODEL_ID = "amazon.titan-embed-text-v2:0"      # must match the embedder
ROLES = {"teller", "loan_officer", "analyst", "compliance"}
FIELDS = ["chunk_id", "doc_id", "title", "section", "page", "text"]
# Searches take ~50 ms. If no reply in 5 s the request was lost on the network:
# retry on a fresh connection instead of waiting 30 s and failing.
TIMEOUT_S, MAX_RETRIES = 5, 2


logging.basicConfig(stream=sys.stderr, level=logging.WARNING, format="%(message)s")
log = logging.getLogger("retriever")


def check_role(role):
    """Deny by default, and leave an audit line."""
    if role not in ROLES:
        log.warning(json.dumps({"level": "WARN", "msg": "access denied",
                                "reason": "role not allowed", "role": str(role)[:40]}))
        raise PermissionError(f"role not allowed: {role!r}")


def embed(bedrock, question):
    """Question -> 1024 numbers, with the same model and settings as the chunks."""
    body = json.dumps({"inputText": question, "dimensions": 1024, "normalize": True})
    resp = bedrock.invoke_model(modelId=MODEL_ID, body=body)
    return json.loads(resp["body"].read())["embedding"]


def allowed_filter(role):
    """One filter for both searches, so they can never disagree on access."""
    return [{"term": {"allowed_roles": role}}, {"term": {"is_active": True}}]


def knn_query(vector, role, k):
    """Vector search: meaning."""
    return {"size": k, "_source": FIELDS, "query": {"knn": {"embedding": {
        "vector": vector, "k": k, "filter": {"bool": {"must": allowed_filter(role)}}}}}}


def bm25_query(question, role, k):
    """BM25 search: exact words."""
    return {"size": k, "_source": FIELDS, "query": {"bool": {
        "must": [{"match": {"embed_text": question}}], "filter": allowed_filter(role)}}}


# Doc IDs in the question, e.g. "LA-10300" or "POL-LEND-005"
ID_RE = re.compile(r"\b(?:APP-)?LA-\d+\b|\b(?:POL|PROC|MEMO|FAQ)-[A-Z]+-\d+\b|\bSTMT-\d+-\d{4}-\d{2}\b")
MAX_IDS = 3
ID_SLOTS = 3          # at most 3 of the top k come from the named docs


def find_ids(question):
    """Return up to 3 doc IDs; 'LA-10300' becomes 'APP-LA-10300'."""
    ids = [f"APP-{m}" if m.startswith("LA-") else m for m in ID_RE.findall(question.upper())]
    return list(dict.fromkeys(ids))[:MAX_IDS]


def id_query(question, ids, role, k):
    """BM25 inside the named docs only, with the same access filter."""
    return {"size": k, "_source": FIELDS, "query": {"bool": {
        "must": [{"match": {"embed_text": question}}],
        "filter": allowed_filter(role) + [{"terms": {"doc_id": ids}}]}}}


def search(client, body):
    hits = client.search(index=INDEX, body=body)["hits"]["hits"]
    return [{**h["_source"], "score": h["_score"]} for h in hits]


def rrf(lists, k, c=60):
    """Reciprocal Rank Fusion: score = sum of 1/(c + rank) over every list the chunk is in.
    Uses only positions, so cosine (0-1) and BM25 (0-20+) never have to be compared."""
    fused = {}
    for name, hits in lists.items():
        for rank, h in enumerate(hits, start=1):
            entry = fused.setdefault(h["chunk_id"], {**h, "score": 0.0})
            entry["score"] += 1 / (c + rank)
            entry[f"{name}_rank"] = rank
    return sorted(fused.values(), key=lambda h: h["score"], reverse=True)[:k]


def retrieve(client, bedrock, question, role, k=5, mode="knn", candidates=20):
    check_role(role)
    if mode == "bm25":
        return search(client, bm25_query(question, role, k))
    if mode == "knn":
        return search(client, knn_query(embed(bedrock, question), role, k))
    if mode == "hybrid":
        return rrf({"knn": search(client, knn_query(embed(bedrock, question), role, candidates)),
                    "bm25": search(client, bm25_query(question, role, candidates))}, k)
    raise ValueError(f"unknown mode: {mode!r}")


def retrieve_multi(client, bedrock, queries, role, k=5, candidates=20):
    """Multi-query hybrid: knn + BM25 for every distinct query, all lists fused with one RRF.
    A bad rewrite can no longer hide what the original question finds."""
    check_role(role)
    queries = list(dict.fromkeys(q for q in queries if q))       # drop empties and repeats, keep order
    if not queries:
        raise ValueError("no query to search")
    lists = {}
    for i, q in enumerate(queries):
        lists[f"knn{i}"] = search(client, knn_query(embed(bedrock, q), role, candidates))
        lists[f"bm25{i}"] = search(client, bm25_query(q, role, candidates))
    return rrf(lists, k)


def retrieve_routed(client, bedrock, queries, role, k=5):
    """Exact-ID route: if the question names a doc, its chunks go first; the rest comes from
    multi-query hybrid. A doc the role cannot see (or that does not exist) simply returns nothing,
    so the answer never reveals whether it exists."""
    check_role(role)
    ids = find_ids(queries[0])                       # IDs come from the original question
    pinned = search(client, id_query(queries[0], ids, role, ID_SLOTS)) if ids else []
    pinned = [{**c, "route": "id"} for c in pinned]
    seen = {c["chunk_id"] for c in pinned}
    rest = [c for c in retrieve_multi(client, bedrock, queries, role, k=k)
            if c["chunk_id"] not in seen]
    return (pinned + rest)[:k]


def make_clients():
    bedrock = boto3.client("bedrock-runtime", region_name=REGION,
                           config=Config(retries={"mode": "adaptive", "max_attempts": 5}))
    auth = AWSV4SignerAuth(boto3.Session().get_credentials(), REGION, "es")
    search = OpenSearch(hosts=[{"host": os.environ["OS_HOST"], "port": 443}], http_auth=auth,
                        use_ssl=True, verify_certs=True,
                        connection_class=RequestsHttpConnection, timeout=TIMEOUT_S,
                        max_retries=MAX_RETRIES, retry_on_timeout=True)
    return search, bedrock


def main():
    question, role, mode = sys.argv[1], sys.argv[2], sys.argv[3]
    search, bedrock = make_clients()
    for c in retrieve(search, bedrock, question, role, mode=mode):
        ranks = f'knn#{c.get("knn_rank", "-")} bm25#{c.get("bm25_rank", "-")}' if mode == "hybrid" else ""
        print(round(c["score"], 4), ranks, c["doc_id"], "p", c["page"], "|", c["text"][:80])


if __name__ == "__main__":
    main()
