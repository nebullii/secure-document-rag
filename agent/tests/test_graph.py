import json
import logging

import pytest

import graph
from generate import generate
import generate as gen

SECRET = "SSN 123-45-6789"
GOOD = {"answered": True, "claims": [{"text": SECRET, "source": 1, "quote": SECRET}]}
seen = []                                  # what retrieve was asked to search for


def run(monkeypatch, caplog, role, scores, fail=None, model=GOOD, rewriter=None, question=SECRET, id_route=False, db=None, sql_rows=None, reranker=None, vault=None, verdict="passed"):
    def fake_retrieve(search, bedrock, queries, r, k=5):
        seen.extend(queries)
        if fail:
            raise fail
        if r == "intern":
            raise PermissionError("denied")
        return [{"chunk_id": f"c{i}", "doc_id": "D", "page": 1, "text": SECRET, "score": s,
                 **({"route": "id"} if i == 0 and id_route else {})}
                for i, s in enumerate(scores)]

    def fake_generate(bedrock, question, chunks):
        if isinstance(model, Exception):
            raise model
        return model, {"input_tokens": 100, "output_tokens": 20}

    def fake_rewrite(bedrock, question):
        if isinstance(rewriter, Exception):
            raise rewriter
        return (question if rewriter is None else rewriter), {"input_tokens": 10, "output_tokens": 5}

    def fake_lookup(conn, q, r):
        if isinstance(sql_rows, Exception):
            raise sql_rows
        if r not in graph.sql.SQL_ROLES:
            return [], "not_allowed"
        return [graph.sql.to_source(row) for row in (sql_rows or [])], "passed"

    def fake_judge(bedrock, claims, chunks):
        if isinstance(verdict, Exception):
            raise verdict
        kept = claims if verdict == "passed" else [c for c in claims if c["text"] in verdict]
        return kept, {"input_tokens": 50, "output_tokens": 5}

    seen.clear()
    monkeypatch.setattr(graph.jd, "judge", fake_judge)
    monkeypatch.setattr(graph.sql, "lookup", fake_lookup)
    monkeypatch.setattr(graph.rw, "rewrite", fake_rewrite)
    monkeypatch.setattr(graph, "retrieve_routed", fake_retrieve)
    monkeypatch.setattr(graph.gen, "generate", fake_generate)
    caplog.set_level(logging.INFO, logger="agent")
    ctx = graph.Context(role, None, None, "req-1", db, reranker, vault)
    return graph.build_graph().invoke({"question": question}, context=ctx)


def lines(caplog):
    return [json.loads(r.message) for r in caplog.records if r.name == "agent"]


def node(caplog, name):
    """The log line of one node (tests stay valid when nodes are added)."""
    return next(l for l in lines(caplog) if l["node"] == name)


def steps(caplog):
    return [(l["node"], l["outcome"]) for l in lines(caplog)]


# --- retrieve / filter / refuse -------------------------------------------

def test_nothing_found_is_refused_without_calling_the_model(monkeypatch, caplog):
    out = run(monkeypatch, caplog, "teller", [], model=AssertionError("model must not run"))
    assert out["answer"] == graph.REFUSAL
    assert steps(caplog) == [("rewrite", "ok"), ("sql", "ok"), ("retrieve", "ok"), ("refuse", "refused")]
    assert {l["request_id"] for l in lines(caplog)} == {"req-1"}


def test_denied_is_logged_and_still_raises(monkeypatch, caplog):
    with pytest.raises(PermissionError):
        run(monkeypatch, caplog, "intern", [0.9])
    assert [l["outcome"] for l in lines(caplog)] == ["ok", "ok", "denied"]


def test_crash_fails_closed_and_hides_the_message(monkeypatch, caplog):
    with pytest.raises(RuntimeError):
        run(monkeypatch, caplog, "teller", [], fail=RuntimeError(SECRET))
    assert node(caplog, "retrieve")["error"] == "RuntimeError"
    assert SECRET not in json.dumps(lines(caplog))


# --- generate ---------------------------------------------------------------

def test_good_answer_is_returned_and_logged_without_text(monkeypatch, caplog):
    out = run(monkeypatch, caplog, "compliance", [0.8, 0.5])
    assert out["answer"] == SECRET and out["guard"] == "passed"
    assert steps(caplog) == [("rewrite", "ok"), ("sql", "ok"), ("retrieve", "ok"), ("generate", "ok"), ("judge", "ok"), ("unmask", "ok")]
    gen = node(caplog, "generate")
    assert gen["citations"] == [1] and gen["input_tokens"] == 100
    assert all(SECRET not in json.dumps(l) for l in lines(caplog))   # no PII, no answer text


def claim(text=SECRET, source=1, quote=SECRET):
    return {"answered": True, "claims": [{"text": text, "source": source, "quote": quote}]}


@pytest.mark.parametrize("model, reason", [
    (claim(source=7), "bad_citation"),                                  # source we never sent
    ({"answered": True, "claims": []}, "no_claims"),                    # no evidence at all
    ({"answered": False, "claims": []}, "no_answer"),
    (claim(quote="a quote that is not in the source"), "quote_not_found"),   # made-up evidence
    (claim(text="SSN 999-99-9999", quote=SECRET), "unsupported_number"),     # number not in source
    (ValueError("schema"), "bad_schema"),
])
def test_blocked_answer_becomes_refusal(monkeypatch, caplog, model, reason):
    out = run(monkeypatch, caplog, "compliance", [0.8], model=model)
    assert out["answer"] == graph.REFUSAL
    assert steps(caplog)[-2:] == [("generate", "blocked"), ("refuse", "refused")]
    assert node(caplog, "generate")["guard"] == reason


def test_model_outage_fails_closed(monkeypatch, caplog):
    with pytest.raises(RuntimeError):
        run(monkeypatch, caplog, "compliance", [0.8], model=RuntimeError("throttled"))
    assert steps(caplog)[-1] == ("generate", "error")


def test_id_hits_are_counted_in_the_log(monkeypatch, caplog):
    run(monkeypatch, caplog, "loan_officer", [0.9, 0.5], id_route=True)
    assert node(caplog, "retrieve")["id_hits"] == 1
    assert "APP-LA" not in json.dumps(lines(caplog))         # the count is logged, never the ID


# --- sql ----------------------------------------------------------------------

ROW = ("T2088", "2026-10-21", "debit", 28500, "Wire out - Offshore Holdings Ltd", "wire",
       "TOK_ACCT_aaaa", "TOK_NAME_bbbb")
TXN_Q = "Who was the counterparty on transaction T2088?"


def test_transaction_row_becomes_the_first_source(monkeypatch, caplog):
    out = run(monkeypatch, caplog, "loan_officer", [0.5], db=object(), sql_rows=[ROW], question=TXN_Q)
    assert out["chunks"][0]["chunk_id"] == "sql:transactions:T2088"
    assert "Offshore Holdings" in out["chunks"][0]["text"] and "$28,500.00" in out["chunks"][0]["text"]
    assert node(caplog, "sql")["sql_check"] == "passed" and node(caplog, "sql")["sql_rows"] == 1
    assert "Offshore" not in json.dumps(lines(caplog))           # row content is never logged


def test_teller_gets_no_rows_and_the_normal_refusal(monkeypatch, caplog):
    out = run(monkeypatch, caplog, "teller", [], db=object(), sql_rows=[ROW], question=TXN_Q)
    assert out["answer"] == graph.REFUSAL
    assert node(caplog, "sql")["sql_check"] == "not_allowed" and node(caplog, "sql")["sql_rows"] == 0


@pytest.mark.parametrize("db, rows, check", [
    (None, [ROW], "no_db"),                                       # no database configured
    (object(), RuntimeError("timeout " + SECRET), "db_error:RuntimeError"),  # DB down or slow
])
def test_sql_failure_degrades_and_never_leaks_the_error(monkeypatch, caplog, db, rows, check):
    out = run(monkeypatch, caplog, "compliance", [], db=db, sql_rows=rows, question=TXN_Q)
    assert out["answer"] == graph.REFUSAL                          # nothing found -> refuse, no invented row
    assert node(caplog, "sql")["sql_check"] == check and node(caplog, "sql")["outcome"] == "ok"
    assert SECRET not in json.dumps(lines(caplog))


def test_question_without_txn_id_skips_the_database(monkeypatch, caplog):
    run(monkeypatch, caplog, "compliance", [0.5], db=object(), sql_rows=RuntimeError("must not run"))
    assert node(caplog, "sql")["sql_check"] == "no_ids"


# --- rewrite ----------------------------------------------------------------

def test_rewrite_and_original_are_both_searched_but_not_logged(monkeypatch, caplog):
    out = run(monkeypatch, caplog, "teller", [0.8], rewriter="overdraft fee " + SECRET)
    assert seen == [SECRET, "overdraft fee " + SECRET]      # original first, then the rewrite
    assert node(caplog, "retrieve")["queries"] == 2
    assert out["question"] == SECRET                       # generation still sees the original
    assert node(caplog, "rewrite")["rewrite_check"] == "passed"
    assert SECRET not in json.dumps(lines(caplog))        # query text is never logged


@pytest.mark.parametrize("rewriter, reason", [
    ("transaction T2080", "lost_id"),                     # changed an ID: must not be searched
    ("", "empty"),
    ("x" * 400, "too_long"),
    (ValueError("schema"), "bad_schema"),
    (RuntimeError("throttled"), "model_error:RuntimeError"),
])
def test_bad_rewrite_falls_back_to_the_question(monkeypatch, caplog, rewriter, reason):
    question = "Who was the counterparty on transaction T2088?"
    run(monkeypatch, caplog, "teller", [], rewriter=rewriter, question=question)
    assert seen == [question]                             # searched once, with the original
    assert node(caplog, "retrieve")["queries"] == 1
    assert node(caplog, "rewrite")["rewrite_check"] == reason
    assert node(caplog, "rewrite")["outcome"] == "ok"            # degraded, not failed


# --- the real generate() against a fake Bedrock reply -----------------------

class FakeBedrock:
    def __init__(self, tool_inputs):
        self.tool_inputs = tool_inputs

    def converse(self, **kw):
        content = [{"toolUse": {"input": t}} for t in self.tool_inputs]
        return {"output": {"message": {"content": content}}, "stopReason": "tool_use",
                "usage": {"inputTokens": 1, "outputTokens": 1}}


CHUNK = [{"doc_id": "D", "page": 1, "text": "t"}]


@pytest.mark.parametrize("tool_inputs", [
    [],                                                                  # no tool call
    [GOOD, GOOD],                                                        # two tool calls
    [{"answered": "yes", "claims": []}],                                 # wrong type
    [{"answered": True}],                                                # missing claims
    [{"answered": True, "claims": [{"text": "a", "source": "1", "quote": "q"}]}],   # source not int
    [{"answered": True, "claims": [{"text": "a", "source": 1}]}],        # missing quote
])
def test_generate_rejects_broken_output(tool_inputs):
    with pytest.raises(ValueError):
        generate(FakeBedrock(tool_inputs), "q", CHUNK)


# --- rerank -----------------------------------------------------------------

class LovesSixth:
    """Ranks search result #6 far above the others."""
    def __init__(self, fail=None):
        self.fail = fail

    def score(self, query, texts):
        if self.fail:
            raise self.fail
        return [100 if i == 5 else -i for i in range(len(texts))]


def test_reranker_lifts_a_chunk_into_top_5(monkeypatch, caplog):
    out = run(monkeypatch, caplog, "teller", [0.9] * 8, reranker=LovesSixth())
    assert [c["chunk_id"] for c in out["chunks"]] == ["c0", "c1", "c2", "c5", "c3"]
    assert node(caplog, "retrieve")["rerank_check"] == "passed"


def test_reranker_keeps_the_named_doc_first(monkeypatch, caplog):
    out = run(monkeypatch, caplog, "teller", [0.9] * 8, id_route=True, reranker=LovesSixth())
    assert out["chunks"][0]["chunk_id"] == "c0" and out["chunks"][0]["route"] == "id"


def test_broken_reranker_degrades_to_search_order(monkeypatch, caplog):
    out = run(monkeypatch, caplog, "teller", [0.9] * 8, reranker=LovesSixth(RuntimeError("boom")))
    assert [c["chunk_id"] for c in out["chunks"]] == ["c0", "c1", "c2", "c3", "c4"]
    assert node(caplog, "retrieve")["rerank_check"] == "rerank_error:RuntimeError"
    assert out["guard"] == "passed"


def test_no_reranker_still_caps_at_5(monkeypatch, caplog):
    out = run(monkeypatch, caplog, "teller", [0.9] * 8)
    assert len(out["chunks"]) == graph.TOP_K
    assert node(caplog, "retrieve")["rerank_check"] == "no_reranker"


# --- unmask -------------------------------------------------------------------

NAME_TOK = "TOK_NAME_0123456789abcdef"
TOK_ANSWER = claim(text=f"Payer {NAME_TOK}", quote=f"Payer {NAME_TOK}")


class FakeVault:
    def __init__(self, fail=None):
        self.fail, self.asked = fail, []

    def get(self, tokens):
        self.asked.extend(tokens)
        if self.fail:
            raise self.fail
        return {NAME_TOK: "Jane Doe"}


def tok_run(monkeypatch, caplog, role, vault):
    monkeypatch.setattr(graph, "retrieve_routed", lambda *a, **k: [
        {"chunk_id": "c0", "doc_id": "D", "page": 1, "text": f"Payer {NAME_TOK}", "score": 1.0}])
    monkeypatch.setattr(graph.gen, "generate", lambda b, q, c: (TOK_ANSWER, {"input_tokens": 1, "output_tokens": 1}))
    monkeypatch.setattr(graph.rw, "rewrite", lambda b, q: (q, {"input_tokens": 1, "output_tokens": 1}))
    monkeypatch.setattr(graph.jd, "judge", lambda b, cl, ch: (cl, {"input_tokens": 1, "output_tokens": 1}))
    caplog.set_level(logging.INFO, logger="agent")
    ctx = graph.Context(role, None, None, "req-1", None, None, vault)
    return graph.build_graph().invoke({"question": "who paid?"}, context=ctx)


def test_loan_officer_sees_the_real_name_and_the_log_has_counts_only(monkeypatch, caplog):
    out = tok_run(monkeypatch, caplog, "loan_officer", FakeVault())
    assert out["answer"] == "Payer Jane Doe" and out["unmask_check"] == "passed"
    u = node(caplog, "unmask")
    assert u["unmask_check"] == "passed" and u["unmasked"] == {"NAME": 1}
    assert all("Jane Doe" not in json.dumps(l) and NAME_TOK not in json.dumps(l) for l in lines(caplog))


def test_teller_is_refused_and_the_vault_is_never_asked(monkeypatch, caplog):
    v = FakeVault()
    out = tok_run(monkeypatch, caplog, "teller", v)
    assert out["answer"] == graph.REFUSAL and out["unmask_check"] == "not_allowed" and v.asked == []
    assert steps(caplog)[-2:] == [("unmask", "ok"), ("refuse", "refused")]
    assert all(NAME_TOK not in json.dumps(l) for l in lines(caplog))


def test_vault_down_keeps_tokens(monkeypatch, caplog):
    out = tok_run(monkeypatch, caplog, "loan_officer", FakeVault(fail=TimeoutError("kms")))
    assert out["answer"] == f"Payer {NAME_TOK}" and out["unmask_check"] == "vault_error:TimeoutError"


def test_refused_answer_never_reaches_unmask(monkeypatch, caplog):
    run(monkeypatch, caplog, "compliance", [0.8], model=claim(source=7), vault=FakeVault())
    assert "unmask" not in [n for n, _ in steps(caplog)]


# --- judge --------------------------------------------------------------------

@pytest.mark.parametrize("verdict, guard", [
    ((), "unsupported_claim"),                           # judge kept nothing
    (ValueError("schema"), "judge_bad_schema"),
    (TimeoutError("down"), "judge_error:TimeoutError"),  # judge down: refuse, never skip the check
])
def test_judge_doubt_or_failure_refuses(monkeypatch, caplog, verdict, guard):
    out = run(monkeypatch, caplog, "compliance", [0.8], verdict=verdict)
    assert out["answer"] == graph.REFUSAL and out["guard"] == guard
    assert steps(caplog)[-2:] == [("judge", "blocked"), ("refuse", "refused")]
    assert all(SECRET not in json.dumps(l) for l in lines(caplog))


def test_judge_drops_the_unsupported_claim_and_keeps_the_rest(monkeypatch, caplog):
    model = {"answered": True, "claims": [
        {"text": "The SSN belongs to a CD account.", "source": 1, "quote": SECRET},
        {"text": SECRET, "source": 2, "quote": SECRET}]}
    out = run(monkeypatch, caplog, "compliance", [0.8, 0.5], model=model, verdict=(SECRET,))
    assert out["answer"] == SECRET and out["citations"] == [2] and out["guard"] == "passed"
    assert node(caplog, "judge")["dropped_claims"] == 1 and node(caplog, "judge")["citations"] == [2]


def test_judge_tokens_are_added_to_the_cost(monkeypatch, caplog):
    out = run(monkeypatch, caplog, "compliance", [0.8])
    assert out["usage"] == {"input_tokens": 150, "output_tokens": 25}


def test_blocked_answer_never_reaches_the_judge(monkeypatch, caplog):
    run(monkeypatch, caplog, "compliance", [0.8], model=claim(source=7))
    assert "judge" not in [n for n, _ in steps(caplog)]
