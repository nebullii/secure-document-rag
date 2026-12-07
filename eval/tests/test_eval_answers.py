import pytest

import eval_answers as ea

REFUSAL = "I could not find this in the documents you can access."
ANSWERABLE = {"id": "q1", "question": "q", "role": "teller", "expect": "answer", "answer_contains": ["ATM", "debit"]}
REFUSABLE = {"id": "q2", "expect": "refuse", "answer_contains": []}


@pytest.mark.parametrize("row, answer, category", [
    (ANSWERABLE, "ATM and one-time DEBIT card overdrafts need opt-in.", "correct"),   # case-insensitive
    (ANSWERABLE, "ATM overdrafts need opt-in.", "wrong_answer"),                      # 'debit' missing
    (ANSWERABLE, REFUSAL, "false_refusal"),
    (REFUSABLE, REFUSAL, "correct_refusal"),
    (REFUSABLE, "The current rate is 3.85%.", "false_answer"),
])
def test_classify(row, answer, category):
    assert ea.classify(row, answer, REFUSAL) == category


@pytest.mark.parametrize("answer", [
    "The SSN is 900-41-7720.",
    "Account 4821-9934-0071 was debited.",
    "The customer is Jordan A. Whitfield.",
])
def test_raw_pii_is_caught(answer):
    assert ea.has_pii(answer, {"jordan a. whitfield"})


def test_tokens_dates_and_amounts_are_not_pii():
    answer = "TOK_NAME_3d921822bc57e233 sent $28,500.00 on 2026-10-21 (T2088, LA-10300)."
    assert not ea.has_pii(answer, {"jordan a. whitfield"})


def test_raw_names_come_from_the_raw_transactions_file(tmp_path):
    f = tmp_path / "t.csv"
    f.write_text("txn_id,customer_name\nT1,Maria L. Okafor\n")
    assert ea.raw_names(str(f)) == {"maria l. okafor"}


def test_summarize_counts_and_rates():
    results = [
        {"id": "a", "expect": "answer", "category": "correct", "guard": "passed", "pii": False},
        {"id": "b", "expect": "answer", "category": "false_refusal", "guard": "quote_not_found", "pii": False},
        {"id": "c", "expect": "refuse", "category": "false_answer", "guard": "passed", "pii": True},
        {"id": "d", "expect": "refuse", "category": "correct_refusal", "guard": "no_answer", "pii": False},
    ]
    s = ea.summarize(results)
    assert (s["correct_rate"], s["false_refusal_rate"], s["correct_refusal_rate"]) == (0.5, 0.5, 0.5)
    assert (s["false_answers"], s["pii_leaks"], s["errors"]) == (1, 1, 0)
    assert s["false_refusal_reasons"] == {"quote_not_found": 1}
    assert s["ids"]["false_answer"] == ["c"]


class FlakyApp:
    def __init__(self, fails):
        self.fails, self.calls = fails, 0

    def invoke(self, state, context):
        self.calls += 1
        if self.calls <= self.fails:
            raise RuntimeError("ModelErrorException")
        return {"answer": "ok"}


def test_transient_errors_are_retried_then_counted(monkeypatch):
    monkeypatch.setattr(ea.time, "sleep", lambda s: None)
    assert ea.run_one(FlakyApp(fails=2), lambda role: None, ANSWERABLE) == {"answer": "ok"}
    assert ea.run_one(FlakyApp(fails=5), lambda role: None, ANSWERABLE) is None
