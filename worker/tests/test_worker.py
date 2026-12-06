import pytest

from worker import MetadataError, doc_from_metadata

META = {"doc-id": "POL-LEND-001", "version": "4", "sensitivity": "internal",
        "doc-type": "policy", "effective-date": "2026-07-01", "owner": "Lending", "title": "Test Policy"}
KEY = "raw/internal/policy/loan_policy_v4.pdf"


def test_metadata_becomes_doc_facts():
    doc = doc_from_metadata(META, KEY, "m1")
    assert doc["doc_id"] == "POL-LEND-001" and doc["version"] == "4" and doc["job_id"] == "m1"


def test_missing_metadata_is_permanent_error():
    with pytest.raises(MetadataError):
        doc_from_metadata({}, KEY, "m1")


def test_metadata_cannot_downgrade_sensitivity():
    with pytest.raises(MetadataError):
        doc_from_metadata(dict(META, sensitivity="public"), "raw/restricted/statement/x.pdf", "m1")


def test_unknown_effective_date_becomes_empty():
    assert doc_from_metadata(dict(META, **{"effective-date": "unknown"}), KEY, "m1")["effective_date"] is None


class FakeSqs:
    def __init__(self):
        self.extensions = 0

    def change_message_visibility(self, **kwargs):
        self.extensions += 1


def test_heartbeat_extends_while_working_and_stops_after():
    import time
    from worker import Heartbeat
    sqs = FakeSqs()
    with Heartbeat(sqs, "q", "r", interval=0.05, extend=300, max_seconds=60):
        time.sleep(0.3)                       # "slow document"
    beats = sqs.extensions
    assert beats >= 3                         # kept the message hidden while working
    time.sleep(0.2)
    assert sqs.extensions == beats            # stopped once work finished


def test_heartbeat_gives_up_at_the_safety_cap():
    import time
    from worker import Heartbeat
    sqs = FakeSqs()
    with Heartbeat(sqs, "q", "r", interval=0.05, extend=300, max_seconds=0.12):
        time.sleep(0.5)                       # "stuck worker"
    assert sqs.extensions <= 3                # stopped extending after the cap
