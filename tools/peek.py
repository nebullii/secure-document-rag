"""Look inside one chunk: index settings, vector, BM25 terms and scores, nearest neighbors. Read-only."""
import json, os, urllib.request
import boto3
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest

HOST, INDEX = os.environ["OS_HOST"], "/bank-rag-chunks"
CREDS = boto3.Session().get_credentials()
PUBLIC = {"term": {"sensitivity": "public"}}

def call(method, path, body=None):
    url, data = f"https://{HOST}{path}", json.dumps(body) if body else None
    req = AWSRequest(method=method, url=url, data=data, headers={"Content-Type": "application/json"})
    SigV4Auth(CREDS.get_frozen_credentials(), "es", "us-east-2").add_auth(req)
    r = urllib.request.Request(url, data=data.encode() if data else None, method=method, headers=dict(req.headers))
    return json.load(urllib.request.urlopen(r, timeout=60))

def show(e, depth=0):
    if depth < 5:
        print("  " * depth, round(e["value"], 3), e["description"][:80])
        for d in e["details"]:
            show(d, depth + 1)

print("== 1. INDEX SETTINGS")
props = list(call("GET", INDEX + "/_mapping").values())[0]["mappings"]["properties"]
print("text     ", props["text"], "\nembedding", props["embedding"])

hit = call("POST", INDEX + "/_search", {"size": 1, "explain": True, "query": {"bool": {
    "must": {"match": {"text": "minimum payment"}}, "filter": PUBLIC}}})["hits"]["hits"][0]
src = hit["_source"]
vec = src["embedding"]

print("\n== 2. THE CHUNK\n", src["chunk_id"], "| roles:", src["allowed_roles"], "| active:", src["is_active"])
print(src["text"][:200])

print("\n== 3. VECTOR\n", len(vec), "dims, first 5:", vec[:5])

print("\n== 4. WORDS BM25 STORED (stemmed, with count)")
tv = call("POST", INDEX + "/_mtermvectors", {"docs": [{"_id": hit["_id"], "fields": ["text"]}]})
terms = tv["docs"][0]["term_vectors"]["text"]["terms"]
print({t: v["term_freq"] for t, v in sorted(terms.items(), key=lambda x: -x[1]["term_freq"])[:12]})

print("\n== 5. BM25 SCORE for 'minimum payment':", hit["_score"])
show(hit["_explanation"])

print("\n== 6. NEAREST NEIGHBORS (HNSW, cosine)")
for h in call("POST", INDEX + "/_search", {"size": 3, "_source": ["section"], "query": {"knn": {
        "embedding": {"vector": vec, "k": 3, "filter": PUBLIC}}}})["hits"]["hits"]:
    print(round(h["_score"], 4), h["_id"], "|", h["_source"].get("section"))
