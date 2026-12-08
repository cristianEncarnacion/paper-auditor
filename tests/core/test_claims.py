"""
Claim extraction anchoring tests.

@author Cristian Encarnacion
"""
from auditor.claims import extract_claims
from auditor.llm import FakeLLM

RESPONSE = {"title": "Demo", "summary": "word " * 200, "claims": [
    {"text": "Score improves discrimination", "quote": "increased the C statistic from 0.534 to 0.581",
     "span_ids": ["paper.pdf#p1:L1-L4"], "type": "quantitative", "importance": 1,
     "reported_values": [{"name": "C statistic with score", "value": 0.581, "span_id": "paper.pdf#p1:L1-L4"},
                         {"name": "invented", "value": 0.999, "span_id": "paper.pdf#p5:L10-L14"}]},
    {"text": "Hallucinated claim", "quote": "the score cures diabetes", "span_ids": ["paper.pdf#p5:L10-L14"],
     "type": "causal"},
]}


def test_claims_are_anchored_and_values_checked(store):
    meta, claims = extract_claims(store, FakeLLM([RESPONSE]))
    assert len(claims) == 1                                   # hallucinated claim dropped
    c = claims[0]
    assert c.span_ids[0] == "paper.pdf#p5:L10-L14"            # re-anchored to the real sentence
    assert [v.value for v in c.reported_values] == [0.581]    # invented number dropped
    assert c.reported_values[0].span_id != "paper.pdf#p1:L1-L4"
    assert len(meta["summary"].split()) <= 150
