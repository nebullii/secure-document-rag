import pytest

from pii import PiiTokenizer


class FakeVault:
    def __init__(self):
        self.items = {}

    def store(self, token, label, value):
        self.items[token] = (label, value)


@pytest.fixture(scope="module")
def tok():
    return PiiTokenizer(b"test-key-not-a-real-secret", FakeVault())


APP = ("Applicant: Jordan A. Whitfield\nDate of birth: 1991-08-23\nSSN: 900-41-7720\n"
       "Phone: (555) 014-7732\nAddress: 418 Maple Terrace, Apt 3B, Springfield, NY 10599\n"
       "Email: jordan.whitfield@example.com\nAccount number: 4821-9934-0071")


def test_all_pii_removed(tok):
    out, found = tok.tokenize(APP)
    for secret in ["Whitfield", "1991-08-23", "900-41-7720", "014-7732", "418 Maple", "@example.com", "4821-9934-0071"]:
        assert secret not in out, secret
    assert {"NAME", "DOB", "SSN", "PHONE", "ADDR", "EMAIL", "ACCT"} <= {f["label"] for f in found}


def test_same_value_same_token_any_format(tok):
    assert tok.token_for("SSN", "900-41-7720") == tok.token_for("SSN", "900 41 7720")
    assert tok.token_for("NAME", "Jordan  A. Whitfield") == tok.token_for("NAME", "jordan a. whitfield")


def test_different_key_different_token():
    a = PiiTokenizer(b"key-one", FakeVault(), analyzer=object())
    b = PiiTokenizer(b"key-two", FakeVault(), analyzer=object())
    assert a.token_for("SSN", "900417720") != b.token_for("SSN", "900417720")


def test_policy_text_left_alone(tok):
    policy = "Minimum credit score: 660. Maximum debt-to-income (DTI) ratio: 40%. Effective: 2026-07-01"
    out, found = tok.tokenize(policy)
    assert out == policy and found == []


def test_vault_gets_real_value_text_gets_token(tok):
    out, found = tok.tokenize("SSN: 900-41-7720")
    token = next(f["token"] for f in found if f["label"] == "SSN")
    assert token in out and tok.vault.items[token] == ("SSN", "900-41-7720")
