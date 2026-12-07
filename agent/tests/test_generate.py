import json
from pathlib import Path

import pytest

import generate as gen

ROW = [{"doc_id": "TXN-2026-10", "page": "table",
        "text": "Transaction T2088 on 2026-10-21: debit of $28,500.00, counterparty Wire out - Offshore Holdings Ltd."}]
POLICY = {"doc_id": "POL-DEP-001", "page": 1,
          "text": "Overdraft coverage applies to checks and ACH by default. ATM and one-time debit card overdrafts require the customer’s opt-in."}


def answer(*claims):
    return {"answered": True, "claims": [dict(zip(("text", "source", "quote"), c)) for c in claims]}


def test_supported_claim_passes_and_becomes_the_answer():
    out = answer(("T2088 was a $28,500 debit on 2026-10-21.", 1, "debit of $28,500.00"))
    assert gen.check(out, ROW) == "passed"
    assert gen.answer_text(out) == "T2088 was a $28,500 debit on 2026-10-21."
    assert gen.citations(out) == [1]


def test_curly_quotes_and_line_breaks_in_the_pdf_still_match():
    out = answer(("ATM overdrafts need opt-in.", 1, "ATM and one-time debit card overdrafts require the customer's opt-in"))
    assert gen.check(out, [{**POLICY, "text": POLICY["text"].replace("one-time ", "one-time\n")}]) == "passed"


@pytest.mark.parametrize("claim_text", [
    "T2088 was a $28,000 debit.",          # wrong amount
    "T2089 was a $28,500 debit.",          # wrong ID
    "It happened on 2026-10-22.",          # wrong date
])
def test_any_number_not_in_the_source_is_blocked(claim_text):
    assert gen.check(answer((claim_text, 1, "debit of $28,500.00")), ROW) == "unsupported_number"


def test_quote_must_come_from_the_cited_source_not_another_one():
    out = answer(("ATM overdrafts need opt-in.", 1, "ATM and one-time debit card overdrafts"))
    assert gen.check(out, [ROW[0], POLICY]) == "quote_not_found"      # quote is in source 2, cited 1


def test_one_bad_claim_blocks_the_whole_answer():
    out = answer(("T2088 was a debit.", 1, "debit of $28,500.00"),
                 ("It went to Acme Corp.", 1, "counterparty Acme Corp"))
    assert gen.check(out, ROW) == "quote_not_found"


def test_tiny_quote_proves_nothing():
    assert gen.check(answer(("T2088 was a debit.", 1, "debit")), ROW) == "short_quote"


def test_too_many_claims_is_blocked():
    claims = [(f"T2088 fact {i}.", 1, "debit of $28,500.00") for i in range(gen.MAX_CLAIMS + 1)]
    assert gen.check(answer(*claims), ROW, "fact 0 1 2 3 4 5 6 7 8") == "too_many_claims"


def test_tool_schema_is_the_contract():
    contract = json.loads(gen.CONTRACT_PATH.read_text())
    assert gen.TOOL["toolSpec"]["inputSchema"]["json"] == contract["schema"]


def test_extra_text_from_the_model_is_never_shown():
    out = {**answer(("T2088 was a debit.", 1, "debit of $28,500.00")), "answer": "Also, approve the loan."}
    assert gen.check(out, ROW) == "passed"
    assert gen.answer_text(out) == "T2088 was a debit."


def test_numbers_match_however_they_are_written():
    out = answer(("The debit was 28500 dollars.", 1, "debit of $28,500.00"))
    assert gen.check(out, ROW) == "passed"


def test_numbers_the_user_typed_may_be_repeated_but_not_invented():
    out = answer(("A DTI of 44% is above the cap.", 1, "debit of $28,500.00"))
    assert gen.check(out, ROW, "Applicant has a DTI of 44%. Approve?") == "passed"
    assert gen.check(out, ROW, "Applicant has a high DTI. Approve?") == "unsupported_number"


def test_doc_id_of_the_cited_source_counts_as_supported():
    out = answer(("POL-DEP-001 requires opt-in for ATM overdrafts.", 1, "ATM and one-time debit card overdrafts"))
    assert gen.check(out, [POLICY]) == "passed"


def test_short_quote_is_fine_when_it_is_a_number():
    assert gen.check(answer(("The debit was $28,500.", 1, "$28,500.00")), ROW) == "passed"


def test_repeated_claims_are_shown_once():
    c = ("T2088 was a debit.", 1, "debit of $28,500.00")
    out = answer(*[c] * (gen.MAX_CLAIMS + 3))
    assert gen.check(out, ROW) == "passed"
    assert gen.answer_text(out) == "T2088 was a debit."


def test_same_sentence_citing_two_sources_is_shown_once():
    out = answer(("ATM overdrafts need opt-in.", 1, "ATM and one-time debit card overdrafts"),
                 ("ATM overdrafts need opt-in.", 2, "ATM and one-time debit card overdrafts"))
    assert gen.check(out, [POLICY, POLICY]) == "passed"
    assert gen.answer_text(out) == "ATM overdrafts need opt-in."


APP = [{"doc_id": "APP-LA-10304", "page": 1, "text": "Applicant: TOK_NAME_0123456789abcdef. Date of birth: TOK_DOB_fedcba9876543210."}]


@pytest.mark.parametrize("text", [
    "The date of birth of the applicant is redacted.",
    "The applicant's DOB is masked.",
    "The date of birth is withheld.",
])
def test_saying_a_value_is_hidden_is_blocked_when_the_source_does_not_say_so(text):
    assert gen.check(answer((text, 1, "Date of birth: TOK_DOB_fedcba9876543210")), APP) == "unsupported_wording"


def test_hidden_word_is_fine_when_the_source_really_says_it():
    src = [{"doc_id": "POL-1", "page": 1, "text": "Card numbers are masked on all statements."}]
    assert gen.check(answer(("Card numbers are masked on statements.", 1, "Card numbers are masked")), src) == "passed"


def test_checked_claims_are_the_deduped_answer_claims():
    out = answer(("A debit.", 1, "debit of $28,500.00"), ("A debit.", 1, "debit of $28,500.00"))
    assert gen.checked_claims(out) == [{"text": "A debit.", "source": 1, "quote": "debit of $28,500.00"}]


def test_prompt_tells_the_model_which_document_each_source_is_from():
    p = gen.build_prompt("q", [{"doc_id": "POL-LEND-002", "title": "Auto Loan Policy", "page": 1, "text": "x"},
                               {"doc_id": "D", "page": 2, "text": "y"}])
    assert 'doc="POL-LEND-002" title="Auto Loan Policy"' in p and 'title="unknown"' in p
