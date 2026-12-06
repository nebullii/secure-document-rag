import json
import pathlib

import pytest
from deltalake import DeltaTable

from chunk import chunk_document
from store import CONTRACT, ChunkStore


def doc(version):
    return {"doc_id": "POL-LEND-001", "title": "Consumer Loan Policy", "version": version, "key": f"raw/internal/policy/v{version}.pdf",
            "sensitivity": "internal", "doc_type": "policy", "effective_date": "2026-07-01", "job_id": "m1"}


def page(text):
    return [{"page": 1, "text": text, "tables": [], "method": "text", "ocr_confidence": None}]


def rows(uri):
    return DeltaTable(uri).to_pyarrow_table(engine="datafusion").to_pylist()


def test_chunks_match_the_contract_exactly():
    """Producer check: the chunker writes exactly the contract's columns, no more, no fewer."""
    contract_cols = {c["name"] for c in json.loads(CONTRACT.read_text())["columns"]}
    chunk_cols = set(chunk_document(page("Some text."), doc(1))[0])
    assert chunk_cols == contract_cols


def test_first_write_creates_table(tmp_path):
    uri = str(tmp_path / "chunks")
    ChunkStore(uri).save(chunk_document(page("## 1. Purpose\nRules."), doc(3)))
    assert len(rows(uri)) == 1


def test_retry_does_not_duplicate(tmp_path):
    uri = str(tmp_path / "chunks")
    chunks = chunk_document(page("## 1. Purpose\nRules.\n## 2. Eligibility\nScore 640."), doc(3))
    ChunkStore(uri).save(chunks)
    ChunkStore(uri).save(chunks)              # same message processed twice
    assert len(rows(uri)) == 2


def test_new_version_retires_old_but_keeps_it(tmp_path):
    uri = str(tmp_path / "chunks")
    ChunkStore(uri).save(chunk_document(page("## 2. Eligibility\nScore 640."), doc(3)))
    ChunkStore(uri).save(chunk_document(page("## 2. Eligibility\nScore 660."), doc(4)))
    assert {(r["version"], r["is_active"]) for r in rows(uri)} == {("3", False), ("4", True)}


def test_rejects_unsafe_ids(tmp_path):
    bad = chunk_document(page("x"), dict(doc(1), doc_id="X' OR '1'='1"))
    with pytest.raises(ValueError):
        ChunkStore(str(tmp_path / "chunks")).save(bad)


def test_reprocessing_with_fewer_chunks_retires_orphans(tmp_path):
    uri = str(tmp_path / "chunks")
    ChunkStore(uri).save(chunk_document(page("## 1. Purpose\nRules.\n## 2. Eligibility\nScore 660."), doc(4)))
    ChunkStore(uri).save(chunk_document(page("## 1. Purpose\nRules."), doc(4)))   # same version, now 1 chunk
    active = [r for r in rows(uri) if r["is_active"]]
    assert len(active) == 1 and len(rows(uri)) == 2                               # orphan kept for audit, but inactive


def test_unchanged_text_keeps_embed_status_changed_text_resets_it(tmp_path):
    uri = str(tmp_path / "chunks")
    store = ChunkStore(uri)
    store.save(chunk_document(page("## 1. Purpose\nRules."), doc(4)))
    DeltaTable(uri).update(new_values={"embed_status": "done"})                   # pretend it was embedded
    store.save(chunk_document(page("## 1. Purpose\nRules."), doc(4)))              # same message again
    assert rows(uri)[0]["embed_status"] == "done"                                  # no re-embedding
    store.save(chunk_document(page("## 1. Purpose\nNew rules."), doc(4)))          # text changed
    assert rows(uri)[0]["embed_status"] == "pending"                               # must re-embed


def test_two_workers_racing_to_create_the_table(tmp_path, monkeypatch):
    """Worker B checks 'no table' just before worker A creates it. B must merge, not fail."""
    import store
    uri = str(tmp_path / "chunks")
    ChunkStore(uri).save(chunk_document(page("## 1. Purpose\nRules."), doc(4)))    # worker A created it

    real_open, calls = store.DeltaTable, {"n": 0}
    def stale_first_check(*args, **kwargs):                                      # B's stale first look
        calls["n"] += 1
        if calls["n"] == 1:
            raise store.TableNotFoundError("no table (stale view)")
        return real_open(*args, **kwargs)
    monkeypatch.setattr(store, "DeltaTable", stale_first_check)

    ChunkStore(uri).save(chunk_document(page("## 2. Eligibility\nScore 660."), dict(doc(4), doc_id="POL-LEND-002")))
    assert len(rows(uri)) == 2                                                   # both saved, no error


def test_older_version_arriving_late_never_wins(tmp_path):
    """SQS gives no ordering guarantee: v4 processed first, then v3 shows up late."""
    uri = str(tmp_path / "chunks")
    ChunkStore(uri).save(chunk_document(page("## 2. Eligibility\nScore 660."), doc(4)))
    ChunkStore(uri).save(chunk_document(page("## 2. Eligibility\nScore 640."), doc(3)))   # late arrival
    assert {(r["version"], r["is_active"]) for r in rows(uri)} == {("3", False), ("4", True)}


def test_version_must_be_a_number(tmp_path):
    with pytest.raises(ValueError):
        ChunkStore(str(tmp_path / "chunks")).save(chunk_document(page("x"), doc("current")))
