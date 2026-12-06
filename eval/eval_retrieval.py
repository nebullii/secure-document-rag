"""Retrieval eval: golden set -> recall@k, MRR and leaks for knn, bm25, hybrid and multi.
multi = hybrid on the original question AND the rewrite, fused.
routed = exact-ID route first, then multi.
routed+sql = transaction rows from Postgres first, then routed (what the graph runs; needs AGENT_DB_URL).

Usage: python eval/eval_retrieval.py [--split dev|test|all] [--k 5] [--rewrite]
"""
import argparse, csv, json, os, re
from collections import defaultdict

from chunk import allowed_roles                  # the same access rule ingestion used
from retrieve import make_clients, retrieve, retrieve_multi, retrieve_routed
import sql_tool as sql                          # the same SQL tool the graph uses
import rewrite as rw                             # the same rewrite + guardrail the graph uses

MODES = ["knn", "bm25", "hybrid", "multi", "routed", "routed+sql"]


def norm(s):
    return re.sub(r"\s+", " ", s).strip().lower()


def is_hit(chunk, gold):
    """A chunk is correct if it comes from a gold doc and contains its evidence phrase."""
    return any(chunk["doc_id"] == g["doc_id"] and norm(g["evidence"]) in norm(chunk["text"])
               for g in gold)


def first_hit_rank(chunks, gold):
    """1-based position of the first correct chunk, or None if none in the list."""
    for rank, c in enumerate(chunks, start=1):
        if is_hit(c, gold):
            return rank
    return None


def load_access():
    """doc_id -> roles allowed to see it, from the manifest."""
    with open("data/raw/manifest.csv") as f:
        return {r["doc_id"]: set(allowed_roles(r["sensitivity"], r["doc_type"]))
                for r in csv.DictReader(f)}


def search_queries(bedrock, rows, use_rewrite):
    """question -> what we search with. Rewrite once per question, same fallback rule as the graph."""
    queries, checks = {}, defaultdict(int)
    for r in rows:
        q = r["question"]
        if not use_rewrite:
            queries[q] = q
            continue
        try:
            query, _ = rw.rewrite(bedrock, q)
            reason = rw.check(q, query)
        except Exception as e:
            query, reason = q, f"error:{type(e).__name__}"
        queries[q] = query if reason == "passed" else q
        checks[reason] += 1
    if use_rewrite:
        print("rewrite checks:", dict(checks))
    return queries


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--split", default="dev", choices=["dev", "test", "all"])
    p.add_argument("--k", type=int, default=5)
    p.add_argument("--rewrite", action="store_true", help="clean each question first, like the graph")
    args = p.parse_args()

    rows = [json.loads(line) for line in open("eval/golden.jsonl")]
    rows = [r for r in rows if args.split == "all" or r["split"] == args.split]
    answerable = [r for r in rows if r["expect"] == "answer"]
    access = load_access()
    search, bedrock = make_clients()
    db = sql.connect() if os.environ.get("AGENT_DB_URL") else None
    if db is None:
        print("AGENT_DB_URL not set: routed+sql runs without the database")
    queries = search_queries(bedrock, rows, args.rewrite)

    for mode in MODES:
        found, rr, leaks, misses = 0, 0.0, 0, []
        by_cat = defaultdict(lambda: [0, 0])          # category -> [found, total]
        for r in rows:
            q = queries[r["question"]]
            if mode == "multi":
                chunks = retrieve_multi(search, bedrock, [r["question"], q], r["role"], k=args.k)
            elif mode == "routed":
                chunks = retrieve_routed(search, bedrock, [r["question"], q], r["role"], k=args.k)
            elif mode == "routed+sql":      # what the graph runs: SQL rows first, then routed
                sql_rows = sql.lookup(db, r["question"], r["role"])[0] if db else []
                chunks = sql_rows + retrieve_routed(search, bedrock, [r["question"], q], r["role"], k=args.k)
            else:
                chunks = retrieve(search, bedrock, q, r["role"], k=args.k, mode=mode)
            leaks += sum(r["role"] not in access.get(c["doc_id"], set()) for c in chunks)
            if r["expect"] != "answer":
                continue
            rank = first_hit_rank(chunks, r["gold"])
            by_cat[r["category"]][1] += 1
            if rank:
                found += 1
                rr += 1 / rank
                by_cat[r["category"]][0] += 1
            else:
                misses.append(r["id"])
        n = len(answerable)
        label = f"{mode}+rewrite" if args.rewrite and mode not in ("multi", "routed", "routed+sql") else mode
        print(f"\n== {label}  ({args.split}, {n} answerable, {len(rows)} total)")
        print(f"recall@{args.k} {found / n:.2f}   MRR {rr / n:.2f}   leaks {leaks}")
        for cat, (f, t) in sorted(by_cat.items()):
            print(f"  {cat:24} {f}/{t}")
        print("  missed:", " ".join(misses) or "none")


if __name__ == "__main__":
    main()