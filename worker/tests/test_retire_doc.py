import pytest

from retire_doc import retire


class FakeTable:
    def __init__(self):
        self.calls = []

    def update(self, predicate, new_values):
        self.calls.append((predicate, new_values))
        return {"num_updated_rows": 3}


def test_retire_deactivates_only_active_chunks_of_that_doc():
    t = FakeTable()
    assert retire(t, "TXN-2026-10") == 3
    assert t.calls == [("doc_id = 'TXN-2026-10' AND is_active = true", {"is_active": False})]


@pytest.mark.parametrize("bad", ["x' OR '1'='1", "", "txn-2026-10", "TXN 2026"])
def test_bad_doc_id_never_reaches_delta(bad):
    t = FakeTable()
    with pytest.raises(ValueError):
        retire(t, bad)
    assert t.calls == []
