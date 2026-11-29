import os
import pathlib
import re

import pytest

from extract import ExtractionError, extract

DATA = pathlib.Path(os.environ.get("DATA_DIR", "../data/raw"))


def test_text_pdf_reads_policy_values():
    pages = extract(DATA / "internal/policy/loan_policy_v4.pdf")
    assert pages[0]["method"] == "text"
    assert "Minimum credit score: 660" in pages[0]["text"]


def test_scanned_pdf_uses_ocr_with_confidence():
    pages = extract(DATA / "restricted/application/loan_application_LA-10234.pdf")
    assert pages[0]["method"] == "ocr"
    assert "Applicant" in pages[0]["text"]
    assert pages[0]["ocr_confidence"] > 60


def test_statement_table_kept_as_markdown_and_not_duplicated():
    page = extract(DATA / "restricted/statement/statement_2026-10_ACCT-4821993.pdf")[0]
    assert any(t.startswith("| Date | Description | Amount |") for t in page["tables"])
    assert "Greenleaf Grocers" not in page["text"]  # table rows live only in tables


def test_long_pdf_headers_and_footers_removed():
    pages = extract(DATA / "public/regulation/occ_fair_credit_reporting.pdf")
    norm = lambda l: re.sub(r"\d+", "#", l.strip().lower())
    edges = [norm(l) for p in pages for l in p["text"].splitlines()[:2] if l.strip()]
    most_common_share = max(edges.count(e) for e in set(edges)) / len(pages)
    assert most_common_share < 0.5


def test_csv_keeps_leading_zeros(tmp_path):
    f = tmp_path / "t.csv"
    f.write_text("account_number,amount\n0042,10.00\n")
    assert "account_number: 0042" in extract(f)[0]["text"]


def test_excel_reads_every_sheet():
    pages = extract(DATA / "restricted/transactions/transactions_2026-10.xlsx")
    assert pages[0]["sheet"] == "Oct-2026"


def test_corrupt_pdf_raises_clear_error(tmp_path):
    f = tmp_path / "bad.pdf"
    f.write_bytes(b"this is not a pdf")
    with pytest.raises(ExtractionError):
        extract(f)


def test_unsupported_type_raises_clear_error(tmp_path):
    f = tmp_path / "notes.txt"
    f.write_text("hi")
    with pytest.raises(ExtractionError):
        extract(f)


def test_headings_found_by_layout_letterhead_ignored():
    text = extract(DATA / "internal/policy/loan_policy_v4.pdf")[0]["text"]
    assert "## 2. Eligibility" in text
    assert "## HARBORVIEW SAVINGS BANK" not in text


def test_numbered_sentences_in_handbook_are_not_headings():
    pages = extract(DATA / "public/regulation/occ_fair_credit_reporting.pdf")
    heads = [l for p in pages for l in p["text"].splitlines() if l.startswith("## ")]
    assert heads and not any(h.startswith(("## 1. To", "## 2. To")) for h in heads)
