"""Find PII with Presidio, replace it with deterministic HMAC tokens, store the mapping in the vault.

"SSN: 900-41-7720"  ->  "SSN: TOK_SSN_3f9c1a2b7d4e8f60"
Same value -> same token in every document, so the LLM can still tell people apart.
"""

import hashlib
import hmac
import re

from presidio_analyzer import AnalyzerEngine, Pattern, PatternRecognizer
from presidio_analyzer.nlp_engine import NlpEngineProvider

MIN_SCORE = 0.5

# Presidio entity -> our short token label
LABELS = {"PERSON": "NAME", "US_SSN": "SSN", "BANK_SSN": "SSN", "PHONE_NUMBER": "PHONE",
          "EMAIL_ADDRESS": "EMAIL", "BANK_ACCOUNT": "ACCT", "DOB": "DOB", "STREET_ADDRESS": "ADDR"}


def _bank_recognizers():
    """Bank-specific patterns Presidio does not ship with."""
    return [
        PatternRecognizer(supported_entity="BANK_ACCOUNT", patterns=[
            Pattern("account", r"\b\d{4}-\d{4}-\d{4}\b", 0.85)]),
        PatternRecognizer(supported_entity="BANK_SSN", patterns=[
            Pattern("ssn", r"\b\d{3}-\d{2}-\d{4}\b", 0.6)], context=["ssn", "social security"]),
        PatternRecognizer(supported_entity="DOB", patterns=[
            Pattern("dob", r"(?<=Date of birth: )\d{4}-\d{2}-\d{2}", 0.9)]),
        PatternRecognizer(supported_entity="STREET_ADDRESS", patterns=[
            Pattern("street", r"\b\d{1,5} (?:[A-Z][a-z]+ ){1,3}(?:St|Ave|Rd|Dr|Blvd|Lane|Terrace|Court|Way)\b[^\n]*", 0.7)]),
    ]


def build_analyzer():
    nlp = NlpEngineProvider(nlp_configuration={
        "nlp_engine_name": "spacy",
        "models": [{"lang_code": "en", "model_name": "en_core_web_lg"}]}).create_engine()
    analyzer = AnalyzerEngine(nlp_engine=nlp, supported_languages=["en"])
    for r in _bank_recognizers():
        analyzer.registry.add_recognizer(r)
    return analyzer


def _normalize(label, value):
    """Same real-world value -> same token, whatever the formatting."""
    if label in ("SSN", "PHONE", "ACCT"):
        return re.sub(r"\D", "", value)
    if label == "NAME":
        return " ".join(value.split()).casefold()
    return value.strip().casefold()


class PiiTokenizer:
    def __init__(self, hmac_key: bytes, vault, analyzer=None):
        self.key = hmac_key
        self.vault = vault
        self._analyzer = analyzer  # built on first tokenize(), so token_for() alone never loads spaCy
        self._stored = set()  # tokens already written in this process (avoid repeat writes)

    @property
    def analyzer(self):
        if self._analyzer is None:
            self._analyzer = build_analyzer()
        return self._analyzer

    def token_for(self, label, value):
        digest = hmac.new(self.key, _normalize(label, value).encode(), hashlib.sha256).hexdigest()
        return f"TOK_{label}_{digest[:16]}"

    def tokenize(self, text):
        """Return (tokenized_text, list of {"label", "token"}). Real values never leave this function."""
        results = self.analyzer.analyze(text=text, language="en", entities=list(LABELS), score_threshold=MIN_SCORE)
        # Keep the highest-scoring result where findings overlap
        chosen = []
        for r in sorted(results, key=lambda r: (-r.score, r.start)):
            if all(r.end <= c.start or r.start >= c.end for c in chosen):
                chosen.append(r)
        found = []
        for r in sorted(chosen, key=lambda r: r.start, reverse=True):  # replace from the end
            label = LABELS[r.entity_type]
            value = text[r.start:r.end]
            token = self.token_for(label, value)
            if token not in self._stored:
                self.vault.store(token, label, value)
                self._stored.add(token)
            text = text[:r.start] + token + text[r.end:]
            found.append({"label": label, "token": token})
        return text, found


class DynamoVault:
    """Writes token -> KMS-encrypted value. Write-only: this class cannot read values back."""

    def __init__(self, kms, dynamodb, kms_key_id, table):
        self.kms, self.ddb, self.key_id, self.table = kms, dynamodb, kms_key_id, table

    def store(self, token, label, value):
        ciphertext = self.kms.encrypt(KeyId=self.key_id, Plaintext=value.encode(),
                                      EncryptionContext={"token": token})["CiphertextBlob"]
        try:
            self.ddb.put_item(
                TableName=self.table,
                Item={"token": {"S": token}, "label": {"S": label}, "ciphertext": {"B": ciphertext}},
                ConditionExpression="attribute_not_exists(#t)",  # first write wins; repeats are no-ops
                ExpressionAttributeNames={"#t": "token"})
        except self.ddb.exceptions.ConditionalCheckFailedException:
            pass  # token already in the vault: same value, nothing to do
