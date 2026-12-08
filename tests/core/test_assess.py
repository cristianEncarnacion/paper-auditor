"""
Verdict calibration tests (no network: FakeLLM).

@author Cristian Encarnacion
"""
from auditor.llm import FakeLLM
from auditor.models import (
    Citation,
    Claim,
    ClaimAssessment,
    ClaimType,
    Finding,
    GapKind,
    Recommendation,
    Verdict,
)
from auditor.verify.assess import _decision_by_rule, apply_rules, assess_claims, synthesize_dossier

CLAIM = Claim(claim_id="C1", text="Score improves C statistic", quote="increased the C statistic",
              type=ClaimType.QUANTITATIVE, span_ids=["paper.pdf#p1:L1-L4"])


EVIDENCE = Citation(span_id="paper.pdf#p5:L10-L14", quote="from 0.534 to 0.581")


def test_no_citation_means_cannot_be_assessed():
    v, conf, _ = apply_rules(CLAIM, Verdict.VERIFIED, [], [], 0.9)
    assert v == Verdict.CANNOT_BE_ASSESSED and conf <= 0.5


def test_circular_support_is_not_verified():
    own = [Citation(span_id="paper.pdf#p1:L1-L4", quote="x" * 10)]
    v, _, note = apply_rules(CLAIM, Verdict.VERIFIED, own, [], 0.9)
    assert v == Verdict.CANNOT_BE_ASSESSED and "circular" in note


def test_deterministic_contradiction_overrides_model():
    f = Finding(finding_id="F1", source="check:statcheck", claim_ids=["C1"], status=Verdict.CONTRADICTED, summary="x",
                severity=1, citations=[EVIDENCE])
    v, _, _ = apply_rules(CLAIM, Verdict.VERIFIED, [Citation(span_id="a", quote="b")], [f], 0.4)
    assert v == Verdict.CONTRADICTED


def test_a_reanalysis_mismatch_lowers_confidence_but_does_not_replace_the_judge():
    """The script is written by a model and can be the one that is wrong (another grouping, another subset)."""
    f = Finding(finding_id="R-C1", source="repro", claim_ids=["C1"], status=Verdict.CONTRADICTED, summary="x",
                severity=1, citations=[EVIDENCE])
    v, conf, note = apply_rules(CLAIM, Verdict.VERIFIED, [Citation(span_id="data/x.csv#R1", quote="independent")], [f], 0.9)
    assert v == Verdict.VERIFIED and conf <= 0.6 and not note
    v, _, _ = apply_rules(CLAIM, Verdict.CONTRADICTED, [Citation(span_id="data/x.csv#R1", quote="independent")], [f], 0.9)
    assert v == Verdict.CONTRADICTED          # the judge can still conclude it from the same finding


def test_a_contradiction_of_its_own_sentence_does_not_make_a_claim_verified():
    own = [Citation(span_id=CLAIM.span_ids[0], quote=CLAIM.quote)]
    f = Finding(finding_id="F1", source="check:percent", claim_ids=["C1"], status=Verdict.CONTRADICTED,
                summary="x", severity=2, citations=own)
    v, _, note = apply_rules(CLAIM, Verdict.VERIFIED, own, [f], 0.9)
    assert v == Verdict.CANNOT_BE_ASSESSED and "circular" in note


def test_an_approximate_reanalysis_that_agrees_does_not_earn_high_confidence():
    f = Finding(finding_id="R-C1", source="repro", claim_ids=["C1"], status=Verdict.VERIFIED, summary="x",
                approximate=True, citations=[Citation(span_id="repro/claim_C1.py#OUT", quote='{"recomputed": {}}')])
    v, conf, _ = apply_rules(CLAIM, Verdict.VERIFIED, [Citation(span_id="data/x.csv#R1", quote="independent")], [f], 0.95)
    assert v == Verdict.VERIFIED and conf <= 0.75


def test_a_finding_without_its_own_citation_never_overrides():
    f = Finding(finding_id="F1", source="check:statcheck", claim_ids=["C1"], status=Verdict.CONTRADICTED,
                summary="x", severity=1)
    v, _, note = apply_rules(CLAIM, Verdict.VERIFIED, [], [f], 0.2)
    assert v == Verdict.CANNOT_BE_ASSESSED and "no verifiable citation" in note


def test_the_same_sentence_in_an_overlapping_block_is_not_independent_support():
    again = [Citation(span_id="paper.pdf#p1:L4-L8", quote=CLAIM.quote)]
    v, _, note = apply_rules(CLAIM, Verdict.VERIFIED, again, [], 0.9)
    assert v == Verdict.CANNOT_BE_ASSESSED and "circular" in note


def test_wrong_number_that_keeps_conclusion_does_not_override():
    f = Finding(finding_id="F1", source="check:groupdiff", claim_ids=["C1"], status=Verdict.CONTRADICTED,
                summary="Z misreported but more significant", severity=2, citations=[EVIDENCE])
    own = [Citation(span_id="data/x.csv#R1", quote="independent")]
    v, conf, _ = apply_rules(CLAIM, Verdict.VERIFIED, own, [f], 0.9)
    assert v == Verdict.VERIFIED and conf <= 0.6


def test_assess_end_to_end_drops_fake_citation(store):
    llm = FakeLLM([{"verdict": "Verified", "rationale": "Table 3 shows 0.534 to 0.581.",
                    "confidence": 0.9,
                    "citations": [{"span_id": "paper.pdf#p5:L10-L14", "quote": "from 0.534 to 0.581"},
                                  {"span_id": "paper.pdf#p7:L1-L2", "quote": "invented sentence here"}]}])
    assessments, removed = assess_claims([CLAIM], store, [], llm, workers=1)
    assert removed == 1
    assert assessments[0].verdict == Verdict.VERIFIED
    assert all(c.quote in store.get(c.span_id).text for c in assessments[0].citations)
    assert assessments[0].confidence <= 0.75  # capped without an executed check


# --------------------------------------------------------------------------- when the model is not there
class _DownLLM(FakeLLM):
    """A model whose every call fails, as with an expired key or an account without credit."""

    def complete_json(self, *args, **kwargs):
        raise ConnectionError("model API unreachable")


def _finding(status: Verdict, severity: int = 2) -> Finding:
    return Finding(finding_id="B01", source="check:statcheck", claim_ids=["C1"], status=status, severity=severity,
                   summary="The reported p does not match its test statistic.",
                   citations=[Citation(span_id="paper.pdf#p5:L10-L14", quote="from 0.534 to 0.581")])


def test_a_failed_verdict_call_is_stated_not_disguised_as_missing_evidence(store):
    assessments, _ = assess_claims([CLAIM], store, [], _DownLLM(), workers=1)
    assert assessments[0].verdict == Verdict.CANNOT_BE_ASSESSED
    assert "model call for this claim failed (ConnectionError)" in assessments[0].rationale


def test_synthesis_without_a_model_keeps_what_the_checks_proved(store):
    headline = CLAIM.model_copy(update={"importance": 1})
    decisive = _finding(Verdict.CONTRADICTED, severity=1)
    assessments, _ = assess_claims([headline], store, [decisive], _DownLLM(), workers=1)
    out = synthesize_dossier([headline], assessments, [decisive, _finding(Verdict.VERIFIED)], store, _DownLLM())
    assert assessments[0].verdict == Verdict.CONTRADICTED          # the executed check still decides
    assert [g.kind for g in out["gaps"]] == [GapKind.PROBLEM]
    assert out["gaps"][0].citations[0].quote in store.get("paper.pdf#p5:L10-L14").text
    assert out["questions"] == [] and out["recommendation_confidence"] == "low"
    assert out["recommendation"] == Recommendation.MAJOR           # a headline claim is contradicted
    assert len(out["notes"]) == 2 and all("model call failed (ConnectionError)" in n for n in out["notes"])


def test_rule_based_recommendation_follows_the_verdicts():
    def verdicts(*values: Verdict) -> list[ClaimAssessment]:
        return [ClaimAssessment(claim_id=f"C{i}", verdict=v, rationale="r", confidence=0.5)
                for i, v in enumerate(values, 1)]

    claims = [CLAIM.model_copy(update={"claim_id": f"C{i}", "importance": 2}) for i in range(1, 4)]
    all_good = _decision_by_rule(claims, verdicts(Verdict.VERIFIED, Verdict.VERIFIED, Verdict.VERIFIED))
    one_open = _decision_by_rule(claims, verdicts(Verdict.VERIFIED, Verdict.VERIFIED, Verdict.CANNOT_BE_ASSESSED))
    mostly_open = _decision_by_rule(claims, verdicts(Verdict.VERIFIED, Verdict.CANNOT_BE_ASSESSED,
                                                     Verdict.CANNOT_BE_ASSESSED))
    assert all_good["recommendation"] == Recommendation.ACCEPT.value
    assert one_open["recommendation"] == Recommendation.MINOR.value
    assert mostly_open["recommendation"] == Recommendation.MAJOR.value
    assert _decision_by_rule(claims, [])["recommendation"] == Recommendation.MAJOR.value
