"""
Pipeline tests with stubbed ingestion and a fake model that answers by prompt (stages run in parallel,
so the order of calls is not fixed).

@author Cristian Encarnacion
"""
import pytest

from auditor import pipeline
from auditor.claims.extract import EXTRACT_SYSTEM
from auditor.llm import FakeLLM
from auditor.verify.assess import ASSESS_SYSTEM, DECISION_SYSTEM, GAPS_SYSTEM
from tests.core.test_claims import RESPONSE

VERDICT = {"verdict": "Verified", "rationale": "ok", "confidence": 0.7,
           "citations": [{"span_id": "data/table_3.csv#R1", "quote": "c_statistic_with_score=0.581"}]}
GAPS = {"gaps": [{"kind": "documented_problem", "text": "unsupported accusation"}]}
DECISION = {"questions": [f"Q{i}?" for i in range(20)], "recommendation": "Minor revision",
            "recommendation_confidence": "medium", "recommendation_rationale": "fine"}


class RoutedLLM(FakeLLM):
    """Returns the answer registered for the system prompt it is called with."""

    def __init__(self, routes):
        super().__init__()
        self.routes = routes

    def complete_json(self, system, user, tier="fast", images=None, max_tokens=4096, context=None):
        self.calls.append({"system": system, "tier": tier})
        return self.routes.get(system, {})


@pytest.fixture
def run(store, tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "build_evidence", lambda paper_dir, work_dir: store)
    paper = tmp_path / "01_demo"
    paper.mkdir()
    llm = RoutedLLM({EXTRACT_SYSTEM: RESPONSE, ASSESS_SYSTEM: VERDICT, GAPS_SYSTEM: GAPS,
                     DECISION_SYSTEM: DECISION})
    return lambda: pipeline.review_paper(paper, tmp_path / "out", llm)


def test_review_paper_end_to_end(run, tmp_path):
    d = run()
    assert d.assessments[0].verdict.value == "Verified"
    assert d.gaps == []                                        # uncited "problem" dropped
    assert d.recommendation.value == "Minor revision"
    assert len(d.questions) <= 6                               # output caps are enforced in code
    assert {"ingest", "claims", "verdicts"} <= set(d.stats.stage_seconds)
    for name in ("dossier.json", "dossier.md", "dossier.html", "evidence.json", "claims.json", "findings.json"):
        assert (tmp_path / "out" / "01_demo" / name).exists()


def test_a_failing_analysis_is_reported_and_the_review_continues(run, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("sandbox unavailable")
    monkeypatch.setattr(pipeline, "reproduce", boom)
    d = run()
    assert d.assessments and d.assessments[0].verdict.value == "Verified"
    assert any("Re-analysis of the data: not run (RuntimeError: sandbox unavailable)" in n for n in d.not_run)


def test_no_claims_retries_with_the_strong_model(store, tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "build_evidence", lambda paper_dir, work_dir: store)
    paper = tmp_path / "01_demo"
    paper.mkdir()
    llm = RoutedLLM({})                                        # the model never returns claims
    d = pipeline.review_paper(paper, tmp_path / "out", llm)
    tiers = [c["tier"] for c in llm.calls if c["system"] == EXTRACT_SYSTEM]
    assert tiers == ["fast", "strong"]
    assert d.claims == [] and pipeline.NOTE_NO_CLAIMS in d.not_run


def test_evaluate_rechecks_citations(run, tmp_path):
    from auditor.evaluate import evaluate_paper, to_markdown
    run()
    row = evaluate_paper(tmp_path / "out" / "01_demo")
    assert row["citations"] >= 1 and row["citations_verbatim"] == row["citations"]
    assert "100.0%" in to_markdown([row])


def test_an_unusable_model_fails_the_review_with_its_reason(store, tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "build_evidence", lambda paper_dir, work_dir: store)
    paper = tmp_path / "01_demo"
    paper.mkdir()
    llm = RoutedLLM({})
    llm.unusable_reason = "AuthenticationError: invalid x-api-key"
    with pytest.raises(pipeline.ModelUnavailableError, match="invalid x-api-key"):
        pipeline.review_paper(paper, tmp_path / "out", llm)
