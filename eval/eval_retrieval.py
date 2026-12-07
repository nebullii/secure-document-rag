"""Retrieval eval: golden set -> recall@k, MRR and leaks for knn, bm25, hybrid and multi.
multi = hybrid on the original question AND the rewrite, fused.
routed = exact-ID route first, then multi.
routed+sql = transaction rows from Postgres first, then routed (needs AGENT_DB_URL).
+rerank = top 20 re-scored by the local cross-encoder, then top k (routed+sql+rerank is what the graph runs).

Usage: python eval/eval_retrieval.py [--split dev|test|all] [--k 5] [--rewrite] [--modes m1,m2] [--json out.json]
"""
import argparse, csv, json, os, re
from collections import defaultdict

from chunk import allowed_roles                  # the same access rule ingestion used
from retrieve import make_clients, retrieve, retrieve_multi, retrieve_routed
import sql_tool as sql                          # the same SQL tool the graph uses
import rerank as rr                              # the same reranker the graph uses
import rewrite as rw                             # the same rewrite + guardrail the graph uses

MODES = ["knn", "bm25", "hybrid", "multi", "routed", "routed+sql", "routed+rerank", "routed+sql+rerank"]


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
    p.add_argument("--modes", default=",".join(MODES), help="comma-separated subset of " + " ".join(MODES))
    p.add_argument("--json", help="write the scores here (eval/gate.py reads them)")
    args = p.parse_args()
    modes = args.modes.split(",")
    if unknown := set(modes) - set(MODES):
        p.error(f"unknown modes: {sorted(unknown)}")

    rows = [json.loads(line) for line in open("eval/golden.jsonl")]
    rows = [r for r in rows if args.split == "all" or r["split"] == args.split]
    answerable = [r for r in rows if r["expect"] == "answer"]
    access = load_access()
    search, bedrock = make_clients()
    db = sql.connect() if os.environ.get("AGENT_DB_URL") else None
    if db is None:
        print("AGENT_DB_URL not set: routed+sql runs without the database")
    queries = search_queries(bedrock, rows, args.rewrite)
    reranker = rr.CrossEncoder()
    results = {}

    for mode in modes:
        found, mrr, leaks, misses = 0, 0.0, 0, []
        rerank_checks = defaultdict(int)
        by_cat = defaultdict(lambda: [0, 0])          # category -> [found, total]
        for r in rows:
            q = queries[r["question"]]
            if mode == "multi":
                chunks = retrieve_multi(search, bedrock, [r["question"], q], r["role"], k=args.k)
            elif mode == "routed":
                chunks = retrieve_routed(search, bedrock, [r["question"], q], r["role"], k=args.k)
            elif mode.startswith("routed+"):
                sql_rows = sql.lookup(db, r["question"], r["role"])[0] if db and "+sql" in mode else []
                if mode.endswith("+rerank"):    # top 20, re-scored with the cleaned query (as the graph)
                    cands = retrieve_routed(search, bedrock, [r["question"], q], r["role"], k=rr.CANDIDATES)
                    chunks, check = rr.rerank(reranker, q, sql_rows + cands, k=args.k)
                    rerank_checks[check] += 1
                else:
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
                mrr += 1 / rank
                by_cat[r["category"]][0] += 1
            else:
                misses.append(r["id"])
        n = len(answerable)
        label = f"{mode}+rewrite" if args.rewrite and not mode.startswith(("multi", "routed")) else mode
        print(f"\n== {label}  ({args.split}, {n} answerable, {len(rows)} total)")
        print(f"recall@{args.k} {found / n:.2f}   MRR {mrr / n:.2f}   leaks {leaks}")
        for cat, (f, t) in sorted(by_cat.items()):
            print(f"  {cat:24} {f}/{t}")
        print("  missed:", " ".join(misses) or "none")
        if rerank_checks:
            print("  rerank checks:", dict(rerank_checks))
        results[mode] = {"recall": round(found / n, 4), "mrr": round(mrr / n, 4), "leaks": leaks,
                         "answerable": n, "missed": misses}

    if args.json:
        with open(args.json, "w") as f:
            json.dump({"split": args.split, "k": args.k, "rewrite": args.rewrite, "modes": results}, f, indent=2)


if __name__ == "__main__":
    main()