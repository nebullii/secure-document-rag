"""Unmask: swap PII tokens in a CHECKED answer for real values, only for roles allowed to see them.

The LLM never sees real values: it writes tokens (TOK_NAME_...), and this code swaps them
back after the guard passed. The guard already proved every token was copied exactly from
a source, so the model cannot invent a token and get it unmasked.
Guardrails: role policy per token type, max tokens per answer, vault errors keep the tokens,
and the log gets token types and counts only, never values or tokens.
"""
import re

TOKEN = re.compile(r"\bTOK_([A-Z]+)_[0-9a-f]{16}\b")
# Which token types each role may see as real values (least privilege).
POLICY = {
    "compliance":   {"NAME", "ACCT", "SSN", "DOB", "ADDR", "PHONE", "EMAIL"},   # investigations
    "loan_officer": {"NAME", "ACCT", "ADDR", "PHONE", "EMAIL"},                 # works the file, never SSN
    "analyst":      set(),
    "teller":       set(),
}
MAX_TOKENS = 20           # one answer never unmasks more than this: stops bulk extraction
TABLE = "bank-rag-pii-vault"


class VaultReader:
    """Reads token -> real value. Decrypt is bound to the token (KMS encryption context),
    so a ciphertext copied onto another token's row will not decrypt."""
    def __init__(self, kms, dynamodb, table=TABLE):
        self.kms, self.ddb, self.table = kms, dynamodb, table

    def get(self, tokens):
        found = {}
        keys = [{"token": {"S": t}} for t in tokens]
        resp = self.ddb.batch_get_item(RequestItems={self.table: {"Keys": keys}})
        if resp.get("UnprocessedKeys"):
            raise RuntimeError("vault did not return every key")
        for item in resp["Responses"].get(self.table, []):
            token = item["token"]["S"]
            if TOKEN.fullmatch(token).group(1) != item["label"]["S"]:
                continue                            # label mismatch: never trust that row
            plain = self.kms.decrypt(CiphertextBlob=item["ciphertext"]["B"],
                                     EncryptionContext={"token": token})["Plaintext"]
            found[token] = plain.decode()
        return found


def unmask(reader, answer, role):
    """Returns (text, check, counts). 'not_allowed' means the answer holds a token type this role
    may not see; the graph then refuses the whole answer. Other checks: 'passed', 'no_tokens', 'too_many',
    'no_vault' or 'vault_error:<Type>'. counts: token type -> how many were unmasked."""
    tokens = list(dict.fromkeys(m.group(0) for m in TOKEN.finditer(answer)))
    if not tokens:
        return answer, "no_tokens", {}
    allowed = [t for t in tokens if TOKEN.fullmatch(t).group(1) in POLICY.get(role, set())]
    if len(allowed) < len(tokens):              # a value this role may not see: the graph refuses
        return answer, "not_allowed", {}
    if len(allowed) > MAX_TOKENS:
        return answer, "too_many", {}
    if reader is None:
        return answer, "no_vault", {}
    try:
        values = reader.get(allowed)
    except Exception as e:                      # vault or KMS down: tokens are safe to show
        return answer, f"vault_error:{type(e).__name__}", {}
    counts = {}
    for token, value in values.items():
        answer = answer.replace(token, value)
        label = TOKEN.fullmatch(token).group(1)
        counts[label] = counts.get(label, 0) + 1
    return answer, "passed", counts
