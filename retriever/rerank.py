"""Rerank: re-score the top candidates with a cross-encoder that reads question + chunk together.

Search (knn + BM25 + RRF) is fast but scores the question and each chunk separately.
A cross-encoder is slower but more precise, so it only runs on the top 20.
Runs locally on CPU (ONNX via fastembed): no API call, no cost, no data leaves the machine.
Guardrails: pinned chunks keep their place, any failure falls back to the search order.

The reranker is a vote, not the judge: final order = RRF of search rank (weight 2) and rerank rank.
Pure rerank lost short bank-policy chunks to long regulator text (MS MARCO bias): dev recall 0.98 -> 0.93.
The blend lets it lift a chunk it strongly likes (q085: #6 -> top 5) but not drop search's best.
"""
MODEL = "Xenova/ms-marco-MiniLM-L-6-v2"   # small and fast; chosen by the dev eval
CANDIDATES = 20                             # how many search results the reranker reads
MAX_CHARS = 2000                            # the model reads ~512 tokens anyway
PINNED = {"id", "sql"}                      # exact matches (named doc, transaction row) stay first
SEARCH_WEIGHT = 2                           # chosen on the dev split; check on test before trusting it
RRF_C = 60


class CrossEncoder:
    """Loads the model on first use, so importing this file is cheap."""
    def __init__(self, model=MODEL):
        self.model = model
        self._ce = None

    def score(self, query, texts):
        if self._ce is None:
            from fastembed.rerank.cross_encoder import TextCrossEncoder
            self._ce = TextCrossEncoder(self.model)
        return list(self._ce.rerank(query, texts))


def rerank(scorer, query, chunks, k=5):
    """Returns (top k chunks, check). check is 'passed', 'nothing_to_rerank' or 'rerank_error:<Type>'."""
    pinned = [c for c in chunks if c.get("route") in PINNED]
    rest = [c for c in chunks if c.get("route") not in PINNED][:CANDIDATES]
    if not rest:
        return pinned[:k], "nothing_to_rerank"
    try:
        scores = [float(s) for s in scorer.score(query, [c["text"][:MAX_CHARS] for c in rest])]
        if len(scores) != len(rest):
            raise ValueError("one score per chunk expected")
    except Exception as e:                  # model missing or broken: search order is still good
        return (pinned + rest)[:k], f"rerank_error:{type(e).__name__}"
    by_model = sorted(range(len(rest)), key=lambda i: -scores[i])
    model_rank = {i: n for n, i in enumerate(by_model)}
    blend = [SEARCH_WEIGHT / (RRF_C + i) + 1 / (RRF_C + model_rank[i]) for i in range(len(rest))]
    order = sorted(range(len(rest)), key=lambda i: -blend[i])  # ties keep the search order
    ranked = [{**rest[i], "rerank_score": scores[i], "blend": blend[i]} for i in order]
    return (pinned + ranked)[:k], "passed"
