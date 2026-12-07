import json

import pytest

import judge as jd

CHUNKS = [{"doc_id": "MEMO-TRES-031", "title": "Internal Memo - Savings Rate Change",
           "text": "Savings APY drops from 4.10% to 3.85%. Existing 12-month CDs are not affected."}]
CLAIMS = [{"text": "The 12-month CD rate is 3.85%.", "source": 1, "quote": "drops from 4.10% to 3.85%"},
          {"text": "The savings APY is 3.85%.", "source": 1, "quote": "drops from 4.10% to 3.85%"}]


class Bedrock:
    def __init__(self, *inputs):
        self.inputs, self.req = inputs, None

    def converse(self, **req):
        self.req = req
        return {"output": {"message": {"content": [{"toolUse": {"input": i}} for i in self.inputs]}},
                "usage": {"inputTokens": 40, "outputTokens": 6}}


def verdicts(*flags):
    return {"verdicts": [{"claim": i, "supported": f} for i, f in enumerate(flags, start=1)]}


def test_all_supported_are_kept_and_tokens_reported():
    assert jd.judge(Bedrock(verdicts(True, True)), CLAIMS, CHUNKS) == (
        CLAIMS, {"input_tokens": 40, "output_tokens": 6})


def test_unsupported_claim_is_dropped_and_the_rest_kept():
    assert jd.judge(Bedrock(verdicts(False, True)), CLAIMS, CHUNKS)[0] == [CLAIMS[1]]


def test_no_supported_claims_keeps_nothing():
    assert jd.judge(Bedrock(verdicts(False, False)), CLAIMS, CHUNKS)[0] == []


def test_claim_without_a_verdict_is_dropped():
    assert jd.judge(Bedrock(verdicts(True)), CLAIMS, CHUNKS)[0] == [CLAIMS[0]]


def test_duplicate_verdict_any_no_wins():
    for first, second in [(True, False), (False, True)]:      # order must not matter
        out = {"verdicts": [{"claim": 1, "supported": first}, {"claim": 1, "supported": second},
                            {"claim": 2, "supported": True}]}
        assert jd.judge(Bedrock(out), CLAIMS, CHUNKS)[0] == [CLAIMS[1]]


def test_verdict_for_a_claim_that_does_not_exist_adds_nothing():
    out = {"verdicts": [{"claim": 1, "supported": True}, {"claim": 2, "supported": False},
                        {"claim": 3, "supported": True}]}
    assert jd.judge(Bedrock(out), CLAIMS, CHUNKS)[0] == [CLAIMS[0]]


@pytest.mark.parametrize("inputs", [
    (),                                                           # no tool call
    (verdicts(True, True), verdicts(True, True)),                 # two tool calls
    ({"verdicts": "yes"},),
    ({"verdicts": [{"claim": "1", "supported": True}]},),         # claim number as text
    ({"verdicts": [{"claim": 1, "supported": "true"}]},),         # 'true' as text is not true
])
def test_broken_output_raises(inputs):
    with pytest.raises(ValueError):
        jd.judge(Bedrock(*inputs), CLAIMS, CHUNKS)


def test_judge_sees_claim_quote_and_source_and_is_forced_to_use_the_tool():
    b = Bedrock(verdicts(True, True))
    jd.judge(b, CLAIMS, CHUNKS)
    prompt = b.req["messages"][0]["content"][0]["text"]
    assert CLAIMS[0]["text"] in prompt and CLAIMS[0]["quote"] in prompt and "12-month CDs are not affected" in prompt
    assert b.req["toolConfig"]["toolChoice"] == {"tool": {"name": "give_verdicts"}}
    assert b.req["inferenceConfig"]["temperature"] == 0


def test_judge_sees_which_document_each_source_is_from():
    b = Bedrock(verdicts(True, True))
    jd.judge(b, CLAIMS, CHUNKS)
    assert 'doc="MEMO-TRES-031" title="Internal Memo - Savings Rate Change"' in b.req["messages"][0]["content"][0]["text"]


def test_missing_title_says_unknown_instead_of_crashing():
    b = Bedrock(verdicts(True, True))
    jd.judge(b, CLAIMS, [{"doc_id": "D", "text": CHUNKS[0]["text"]}])
    assert 'title="unknown"' in b.req["messages"][0]["content"][0]["text"]
