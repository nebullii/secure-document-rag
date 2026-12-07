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
