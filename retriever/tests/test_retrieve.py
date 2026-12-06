import io, json

import pytest

import retrieve as r


class FakeBedrock:
    def __init__(self):
        self.calls = 0

    def invoke_model(self, modelId, body):
        self.calls += 1
        return {"body": io.BytesIO(json.dumps({"embedding": [0.1] * 4}).encode())}


class FakeSearch:
    """Returns a fixed ranked list per query kind; records every body it was sent."""
    def __init__(self, knn_ids, bm25_ids, id_ids=()):
        self.bodies, self.ids = [], {"knn": knn_ids, "bm25": bm25_ids, "id": list(id_ids)}

    def search(self, index, body):
        self.bodies.append(body)
        q = body["query"]
        kind = "knn" if "knn" in q else "id" if "terms" in json.dumps(q) else "bm25"
        return {"hits": {"hits": [{"_source": {"chunk_id": c}, "_score": 1.0} for c in self.ids[kind]]}}


def test_rrf_rewards_chunks_found_by_both_lists():
    out = r.rrf({"a": [{"chunk_id": "x"}, {"chunk_id": "y"}], "b": [{"chunk_id": "y"}]}, k=5)
    assert [c["chunk_id"] for c in out] == ["y", "x"]
    assert out[0]["a_rank"] == 2 and out[0]["b_rank"] == 1


def test_two_queries_run_four_searches_with_the_same_role_filter():
    s, b = FakeSearch(["k1"], ["b1"]), FakeBedrock()
    r.retrieve_multi(s, b, ["overdraft fe?", "overdraft fee"], "teller")
    assert len(s.bodies) == 4 and b.calls == 2
    filters = [json.dumps(bd["query"]["knn"]["embedding"]["filter"]["bool"]["must"]) if "knn" in bd["query"]
               else json.dumps(bd["query"]["bool"]["filter"]) for bd in s.bodies]
    assert len(set(filters)) == 1 and '"teller"' in filters[0]


def test_repeated_or_empty_queries_are_searched_once():
    s, b = FakeSearch(["k1"], ["b1"]), FakeBedrock()
    r.retrieve_multi(s, b, ["same", "same", ""], "teller")
    assert len(s.bodies) == 2 and b.calls == 1


def test_bad_role_is_denied_before_any_search():
    s, b = FakeSearch([], []), FakeBedrock()
    with pytest.raises(PermissionError):
        r.retrieve_multi(s, b, ["q"], "intern")
    assert s.bodies == [] and b.calls == 0


def test_no_query_is_an_error_not_an_empty_search():
    with pytest.raises(ValueError):
        r.retrieve_multi(FakeSearch([], []), FakeBedrock(), ["", None], "teller")


# --- exact-ID route ---------------------------------------------------------

@pytest.mark.parametrize("question, ids", [
    ("What was the decision on HELOC application LA-10300?", ["APP-LA-10300"]),   # prefix added
    ("decision on app-la-10300", ["APP-LA-10300"]),                                # any case
    ("Minimum DSCR in POL-LEND-005?", ["POL-LEND-005"]),
    ("Closing balance on STMT-4821993-2026-10?", ["STMT-4821993-2026-10"]),
    ("LA-1 LA-2 LA-1 LA-3 LA-4", ["APP-LA-1", "APP-LA-2", "APP-LA-3"]),            # dedupe, max 3
    ("What is an overdraft fee?", []),
    ("Who was the counterparty on transaction T2088?", []),                        # a row, not a doc
])
def test_find_ids(question, ids):
    assert r.find_ids(question) == ids


def test_named_doc_goes_first_with_role_filter():
    s = FakeSearch(["k1", "x"], ["b1"], id_ids=["x"])
    out = r.retrieve_routed(s, FakeBedrock(), ["decision on LA-10300?"], "loan_officer")
    assert [c["chunk_id"] for c in out][:1] == ["x"] and out[0]["route"] == "id"
    assert [c["chunk_id"] for c in out].count("x") == 1                  # no duplicate from hybrid
    f = json.dumps(s.bodies[0]["query"]["bool"]["filter"])
    assert '"loan_officer"' in f and '"is_active"' in f and '"APP-LA-10300"' in f


def test_hidden_or_missing_doc_falls_back_to_normal_search():
    s = FakeSearch(["k1"], ["b1"], id_ids=[])        # role cannot see it: id search finds nothing
    out = r.retrieve_routed(s, FakeBedrock(), ["decision on LA-10302?"], "teller")
    assert [c["chunk_id"] for c in out] == ["k1", "b1"] and all("route" not in c for c in out)


def test_no_id_means_no_id_search():
    s = FakeSearch(["k1"], ["b1"])
    r.retrieve_routed(s, FakeBedrock(), ["what is an overdraft fee?"], "teller")
    assert len(s.bodies) == 2                        # just knn + bm25


def test_routed_denies_bad_role_before_any_search():
    s = FakeSearch([], [], id_ids=["x"])
    with pytest.raises(PermissionError):
        r.retrieve_routed(s, FakeBedrock(), ["LA-10300"], "intern")
    assert s.bodies == []


def test_client_fails_fast_and_retries(monkeypatch):
    monkeypatch.setenv("OS_HOST", "example.com")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-2")
    search, _ = r.make_clients()
    t = search.transport
    assert t.max_retries == 2 and t.retry_on_timeout is True
    assert t.kwargs.get("timeout") == 5 or t.connection_pool.connections[0].timeout == 5
