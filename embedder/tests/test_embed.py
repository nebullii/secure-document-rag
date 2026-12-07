import json

import pyarrow as pa
import pytest
from deltalake import DeltaTable, write_deltalake

import embed


class FakeIndices:
    def __init__(self):
        self.indexes, self.aliases = set(), {}
    def exists(self, index): return index in self.indexes
    def create(self, index, body): self.indexes.add(index)
    def exists_alias(self, name): return name in self.aliases
    def put_alias(self, index, name): self.aliases[name] = index


class FakeOpenSearch:
    def __init__(self, fail_ids=()):
        self.indices, self.docs, self.fail_ids = FakeIndices(), {}, set(fail_ids)


def fake_bulk(client, actions, **kwargs):
    """Stands in for opensearchpy.helpers.bulk: applies actions to the fake client."""
    errors = []
    for a in actions:
        if a["_id"] in client.fail_ids:
            errors.append({a["_op_type"]: {"_id": a["_id"], "status": 500}})
        elif a["_op_type"] == "index":
            client.docs[a["_id"]] = a["_source"]
        else:
            client.docs.pop(a["_id"], None)
    return len(actions) - len(errors), errors


@pytest.fixture(autouse=True)
def no_real_opensearch(monkeypatch):
    monkeypatch.setattr(embed.helpers, "bulk", fake_bulk)


CONTRACT = json.loads(embed.CONTRACT.read_text())


def fake_embed(text):
    return [0.001] * 1024


def row(cid, active=True, status="pending"):
    return {"chunk_id": cid, "doc_id": "D", "title": "Auto Loan Policy", "version": "1", "doc_type": "policy", "sensitivity": "internal",
            "allowed_roles": ["analyst"], "is_active": active, "effective_date": None, "section": "S",
            "page": 1, "source_key": "k", "text": f"text {cid}", "embed_text": f"header\ntext {cid}",
            "embed_status": status}


def table(tmp_path, rows):
    uri = str(tmp_path / "chunks")
    write_deltalake(uri, pa.Table.from_pylist(rows))
    return uri


def statuses(uri):
    return {r["chunk_id"]: r["embed_status"]
            for r in DeltaTable(uri).to_pyarrow_table(engine="datafusion").to_pylist()}


def test_embeds_only_active_pending_and_marks_done(tmp_path):
    uri = table(tmp_path, [row("a"), row("b"), row("old", active=False), row("x", status="done")])
    client = FakeOpenSearch()
    result = embed.run(client, CONTRACT, fake_embed, uri, batch_size=1)
    assert set(client.docs) == {"a", "b"} and result["embedded"] == 2
    assert statuses(uri) == {"a": "done", "b": "done", "old": "pending", "x": "done"}


def test_search_doc_matches_the_index_contract_exactly():
    """The index is "dynamic": "strict": any extra or missing field would be rejected or empty."""
    doc = embed.build_doc(row("a"), fake_embed("t"))
    assert set(doc) == set(CONTRACT["mappings"]["properties"])
    assert len(doc["embedding"]) == 1024
    assert doc["title"] == "Auto Loan Policy"           # v3: the model sees which document a chunk is from


def test_index_name_has_model_and_alias_points_to_it(tmp_path):
    client = FakeOpenSearch()
    embed.run(client, CONTRACT, fake_embed, table(tmp_path, [row("a")]))
    assert client.indices.aliases[embed.INDEX_ALIAS] == "bank-rag-chunks-v3-titan-v2-1024"


def test_second_run_does_nothing(tmp_path):
    uri, client = table(tmp_path, [row("a")]), FakeOpenSearch()
    embed.run(client, CONTRACT, fake_embed, uri)
    assert embed.run(client, CONTRACT, fake_embed, uri)["embedded"] == 0


def test_stale_chunks_are_removed_from_the_index(tmp_path):
    uri, client = table(tmp_path, [row("gone", active=False, status="done")]), FakeOpenSearch()
    client.docs["gone"] = {"chunk_id": "gone"}
    result = embed.run(client, CONTRACT, fake_embed, uri)
    assert "gone" not in client.docs and result["removed"] == 1 and statuses(uri)["gone"] == "pending"


def test_failed_upsert_stays_pending_for_next_run(tmp_path):
    uri = table(tmp_path, [row("ok"), row("bad")])
    result = embed.run(FakeOpenSearch(fail_ids={"bad"}), CONTRACT, fake_embed, uri)
    assert result["embedded"] == 1 and result["failed"] == 1
    assert statuses(uri) == {"ok": "done", "bad": "pending"}


def test_max_per_run_caps_the_work(tmp_path):
    uri = table(tmp_path, [row(f"c{i}") for i in range(5)])
    result = embed.run(FakeOpenSearch(), CONTRACT, fake_embed, uri, max_per_run=2)
    assert result["embedded"] == 2 and result["remaining"] == 3
