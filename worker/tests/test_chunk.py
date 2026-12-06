from chunk import MAX_CHARS, chunk_document

DOC = {"doc_id": "POL-LEND-001", "title": "Consumer Loan Policy", "version": 4, "key": "raw/internal/policy/loan_policy_v4.pdf",
       "sensitivity": "internal", "doc_type": "policy", "effective_date": "2026-07-01", "job_id": "m1"}


def page(text, tables=(), n=1):
    return {"page": n, "text": text, "tables": list(tables), "method": "text", "ocr_confidence": None}


def test_sections_detected_and_used():
    chunks = chunk_document([page("## 1. Purpose\nThis policy sets rules.\n## 2. Eligibility\nMinimum credit score: 660.")], DOC)
    assert [c["section"] for c in chunks] == ["1. Purpose", "2. Eligibility"]
    assert "Section: 2. Eligibility" in chunks[1]["embed_text"]


def test_long_text_capped_and_overlapping():
    lines = "\n".join(f"Line {i}: " + "word " * 20 for i in range(80))
    chunks = chunk_document([page(lines)], DOC)
    assert len(chunks) > 1 and all(len(c["text"]) <= MAX_CHARS for c in chunks)
    last_line = chunks[0]["text"].splitlines()[-1]
    assert chunks[1]["text"].startswith(last_line)          # overlap carried forward


def test_table_split_between_rows_with_header_repeated():
    header = "| Date | Description | Amount |\n|---|---|---|"
    table = header + "\n" + "\n".join(f"| 2026-10-{i:02d} | Card purchase number {i} at a store | -{i}.00 |" for i in range(1, 60))
    chunks = [c for c in chunk_document([page("", [table])], DOC) if c["kind"] == "table"]
    assert len(chunks) > 1
    for c in chunks:
        assert c["text"].startswith("| Date | Description | Amount |")
        assert all(r.startswith("|") and r.endswith("|") for r in c["text"].splitlines())


def test_ids_and_hashes_are_deterministic():
    a = chunk_document([page("1. Purpose\nSame text.")], DOC)
    b = chunk_document([page("1. Purpose\nSame text.")], DOC)
    assert [c["chunk_id"] for c in a] == [c["chunk_id"] for c in b]
    assert [c["content_hash"] for c in a] == [c["content_hash"] for c in b]


def test_roles_follow_sensitivity():
    aml = dict(DOC, sensitivity="restricted", doc_type="procedure")
    app = dict(DOC, sensitivity="restricted", doc_type="application")
    assert chunk_document([page("AML text here.")], aml)[0]["allowed_roles"] == ["compliance"]
    assert "analyst" not in chunk_document([page("Applicant TOK_NAME_x.")], app)[0]["allowed_roles"]


def test_new_chunks_are_pending_and_active():
    c = chunk_document([page("Some text.")], DOC)[0]
    assert c["embed_status"] == "pending" and c["is_active"] is True


def test_numbered_sentence_is_not_a_section():
    chunks = chunk_document([page("## Background\n1. To appraise the quality of the bank's compliance system.")], DOC)
    assert [c["section"] for c in chunks] == ["Background"]


def test_title_in_header_and_header_change_reembeds():
    pages = [page("## 2. Eligibility\nApplicant must have 12 months of continuous employment.")]
    a = chunk_document(pages, DOC)[0]
    b = chunk_document(pages, dict(DOC, title="Personal Loan Policy"))[0]
    assert a["embed_text"].startswith("Consumer Loan Policy (POL-LEND-001 v4)")
    assert a["text"] == b["text"]                       # what the LLM reads is unchanged
    assert a["content_hash"] != b["content_hash"]       # but a new header means re-embed
