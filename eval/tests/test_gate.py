import pytest

import gate

BASE = {"split": "dev", "k": 5, "rewrite": True,
        "modes": {"routed+sql+rerank": {"recall": 1.0, "mrr": 0.88, "leaks": 0, "missed": []}}}


def results(recall=1.0, mrr=0.88, leaks=0, **settings):
    return {**{"split": "dev", "k": 5, "rewrite": True}, **settings,
            "modes": {"routed+sql+rerank": {"recall": recall, "mrr": mrr, "leaks": leaks, "missed": []}}}


def test_same_score_passes():
    assert gate.check(results(), BASE) == []


def test_one_flaky_miss_passes_two_fail():
    assert gate.check(results(recall=1 - 1 / 46), BASE) == []
    assert gate.check(results(recall=1 - 2 / 46), BASE) != []


def test_mrr_drop_fails():
    assert "mrr" in gate.check(results(mrr=0.80), BASE)[0]


def test_any_leak_fails_even_with_perfect_recall():
    assert gate.check(results(leaks=1), BASE) == ["routed+sql+rerank: 1 leaks"]


@pytest.mark.parametrize("setting", [{"split": "test"}, {"k": 10}, {"rewrite": False}])
def test_different_settings_fail(setting):
    # k=10 or no rewrite would make the score look different for the wrong reason
    assert gate.check(results(**setting), BASE) != []


def test_missing_mode_fails():
    assert gate.check({**results(), "modes": {}}, BASE) == ["routed+sql+rerank: not in results"]


# --- answer runs --------------------------------------------------------------

ABASE = {"kind": "answers", "split": "dev", "correct_rate": 0.87, "false_refusal_rate": 0.09, "false_answers": 2}


def answers(**over):
    return {**{"kind": "answers", "split": "dev", "correct_rate": 0.87, "false_refusal_rate": 0.09,
               "false_answers": 2, "pii_leaks": 0}, **over}


def test_answer_run_at_baseline_passes():
    assert gate.check(answers(), ABASE) == []


def test_two_flaky_answers_pass_three_fail():
    assert gate.check(answers(correct_rate=0.87 - 2 / 46), ABASE) == []
    assert gate.check(answers(correct_rate=0.87 - 3 / 46), ABASE) != []


def test_any_pii_leak_fails():
    assert gate.check(answers(pii_leaks=1), ABASE) == ["1 answers contain raw PII"]


def test_one_new_false_answer_fails():
    assert "false answers" in gate.check(answers(false_answers=3), ABASE)[0]


def test_more_false_refusals_fail():
    assert "false refusals" in gate.check(answers(false_refusal_rate=0.20), ABASE)[0]


def test_retrieval_results_cannot_pass_the_answer_gate():
    assert gate.check({"split": "dev", "modes": {}}, ABASE) == ["results are not an answer run"]
