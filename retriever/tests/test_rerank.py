import pytest

import rerank as rr


class FakeScorer:
    """Scores a chunk by the number in its text, so the expected order is obvious."""
    def __init__(self, fail=None, drop=False):
        self.fail, self.drop, self.seen = fail, drop, []

    def score(self, query, texts):
        self.seen.append((query, texts))
        if self.fail:
            raise self.fail
        scores = [float(t.split()[-1]) for t in texts]
        return scores[:-1] if self.drop else scores


def chunk(i, score, route=None):
    return {"chunk_id": f"c{i}", "doc_id": "D", "text": f"text {score}", **({"route": route} if route else {})}


def ids(chunks):
    return [c["chunk_id"] for c in chunks]


def test_reranker_lifts_a_chunk_it_strongly_prefers():
    # c5 is search #6; the model ranks it far above the rest, so it enters the top 5 (q085)
    scores = [0, -1, -2, -3, -4, 100, -6, -7]
    out, check = rr.rerank(FakeScorer(), "q", [chunk(i, s) for i, s in enumerate(scores)])
    assert check == "passed"
    assert ids(out) == ["c0", "c1", "c2", "c5", "c3"]
    assert out[3]["rerank_score"] == 100.0


def test_reranker_cannot_drop_the_search_best():
    # the model disagrees with search on everything; search #1 still stays in the top 5 (q040, q064)
    out, _ = rr.rerank(FakeScorer(), "q", [chunk(i, i) for i in range(8)])
    assert "c0" in ids(out)


def test_agreeing_reranker_keeps_the_search_order():
    out, _ = rr.rerank(FakeScorer(), "q", [chunk(i, -i) for i in range(8)])
    assert ids(out) == ["c0", "c1", "c2", "c3", "c4"]


def test_pinned_chunks_stay_first_and_are_not_scored():
    s = FakeScorer()
    chunks = [chunk(0, 0, "sql"), chunk(1, 0, "id"), chunk(2, 1), chunk(3, 9)]
    out, _ = rr.rerank(s, "q", chunks, k=3)
    assert ids(out)[:2] == ["c0", "c1"]
    assert s.seen[0][1] == ["text 1", "text 9"]          # only unpinned chunks reach the model


def test_reads_only_the_top_candidates_and_cuts_long_text():
    s = FakeScorer()
    chunks = [chunk(i, i) for i in range(30)]
    chunks[0]["text"] = "x" * 5000 + " 0"
    rr.rerank(s, "q", chunks)
    texts = s.seen[0][1]
    assert len(texts) == rr.CANDIDATES
    assert len(texts[0]) == rr.MAX_CHARS


@pytest.mark.parametrize("scorer, reason", [
    (FakeScorer(fail=RuntimeError("model missing")), "rerank_error:RuntimeError"),
    (FakeScorer(drop=True), "rerank_error:ValueError"),
])
def test_failure_falls_back_to_search_order(scorer, reason):
    out, check = rr.rerank(scorer, "q", [chunk(0, 1, "id"), chunk(1, 1), chunk(2, 9)], k=3)
    assert check == reason
    assert ids(out) == ["c0", "c1", "c2"]


def test_only_pinned_needs_no_model():
    out, check = rr.rerank(FakeScorer(fail=AssertionError("must not run")), "q", [chunk(0, 0, "sql")])
    assert (ids(out), check) == (["c0"], "nothing_to_rerank")
