import pytest

import unmask as um

NAME = "TOK_NAME_0123456789abcdef"
SSN = "TOK_SSN_fedcba9876543210"
VALUES = {NAME: "Jane Doe", SSN: "123-45-6789"}


class Vault:
    def __init__(self, fail=None, values=VALUES):
        self.fail, self.values, self.asked = fail, values, []

    def get(self, tokens):
        self.asked.append(list(tokens))
        if self.fail:
            raise self.fail
        return {t: self.values[t] for t in tokens if t in self.values}


def test_allowed_type_is_swapped():
    text, check, counts = um.unmask(Vault(), f"Payer {NAME}.", "loan_officer")
    assert (text, check, counts) == ("Payer Jane Doe.", "passed", {"NAME": 1})


def test_loan_officer_never_sees_ssn_even_next_to_a_name():
    v = Vault()
    text, check, _ = um.unmask(v, f"{NAME} has SSN {SSN}", "loan_officer")
    assert text == f"Jane Doe has SSN {SSN}" and check == "passed"
    assert v.asked == [[NAME]]                       # the SSN token was never even looked up


def test_compliance_sees_ssn():
    text, _, counts = um.unmask(Vault(), f"SSN {SSN}", "compliance")
    assert text == "SSN 123-45-6789" and counts == {"SSN": 1}


@pytest.mark.parametrize("role", ["teller", "analyst", "intern"])   # intern: unknown role gets nothing
def test_roles_without_rights_keep_tokens_and_skip_the_vault(role):
    v = Vault()
    assert um.unmask(v, f"Payer {NAME}", role) == (f"Payer {NAME}", "not_allowed", {})
    assert v.asked == []


def test_no_tokens_skips_the_vault():
    v = Vault()
    assert um.unmask(v, "Fee is $25.", "compliance") == ("Fee is $25.", "no_tokens", {})
    assert v.asked == []


def test_repeated_token_is_looked_up_once_and_all_copies_swapped():
    v = Vault()
    text, _, counts = um.unmask(v, f"{NAME} paid {NAME}", "loan_officer")
    assert text == "Jane Doe paid Jane Doe" and v.asked == [[NAME]] and counts == {"NAME": 1}


def test_too_many_tokens_is_refused_whole():
    many = " ".join(f"TOK_NAME_{i:016x}" for i in range(um.MAX_TOKENS + 1))
    v = Vault()
    assert um.unmask(v, many, "loan_officer") == (many, "too_many", {}) and v.asked == []


def test_exactly_max_tokens_is_allowed():
    toks = [f"TOK_NAME_{i:016x}" for i in range(um.MAX_TOKENS)]
    _, check, _ = um.unmask(Vault(values={t: "x" for t in toks}), " ".join(toks), "loan_officer")
    assert check == "passed"


def test_vault_error_keeps_tokens_and_hides_the_message():
    text, check, counts = um.unmask(Vault(fail=RuntimeError("secret detail")), f"Payer {NAME}", "loan_officer")
    assert text == f"Payer {NAME}" and check == "vault_error:RuntimeError" and counts == {}


def test_no_vault_keeps_tokens():
    assert um.unmask(None, f"Payer {NAME}", "loan_officer") == (f"Payer {NAME}", "no_vault", {})


def test_token_missing_from_vault_stays_a_token():
    text, check, counts = um.unmask(Vault(values={}), f"Payer {NAME}", "loan_officer")
    assert text == f"Payer {NAME}" and check == "passed" and counts == {}


@pytest.mark.parametrize("fake", ["TOK_NAME_0123", "XTOK_NAME_0123456789abcdef", "TOK_NAME_0123456789ABCDEF"])
def test_lookalikes_are_not_tokens(fake):
    assert um.unmask(Vault(), fake, "compliance")[1] == "no_tokens"


# --- VaultReader: DynamoDB + KMS -------------------------------------------------

class Ddb:
    def __init__(self, items, unprocessed=None):
        self.items, self.unprocessed, self.req = items, unprocessed or {}, None

    def batch_get_item(self, RequestItems):
        self.req = RequestItems
        return {"Responses": {um.TABLE: self.items}, "UnprocessedKeys": self.unprocessed}


class Kms:
    def __init__(self):
        self.calls = []

    def decrypt(self, CiphertextBlob, EncryptionContext):
        self.calls.append(EncryptionContext)
        return {"Plaintext": CiphertextBlob[::-1]}


def item(token, label, plain):
    return {"token": {"S": token}, "label": {"S": label}, "ciphertext": {"B": plain[::-1]}}


def test_reader_decrypts_bound_to_the_token():
    kms = Kms()
    r = um.VaultReader(kms, Ddb([item(NAME, "NAME", b"Jane Doe")]))
    assert r.get([NAME]) == {NAME: "Jane Doe"}
    assert kms.calls == [{"token": NAME}]


def test_reader_skips_a_row_whose_label_does_not_match_the_token():
    kms = Kms()
    r = um.VaultReader(kms, Ddb([item(NAME, "SSN", b"123-45-6789")]))
    assert r.get([NAME]) == {} and kms.calls == []


def test_reader_fails_when_keys_come_back_unprocessed():
    r = um.VaultReader(Kms(), Ddb([], unprocessed={um.TABLE: {"Keys": [{}]}}))
    with pytest.raises(RuntimeError):
        r.get([NAME])
