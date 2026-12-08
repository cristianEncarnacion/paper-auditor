"""
Fixtures for the report / CLI tests: a hand-built dossier and evidence store.

@author Cristian Encarnacion
"""
from pathlib import Path

import pytest

from auditor.models import (
    Citation,
    Claim,
    ClaimAssessment,
    ClaimType,
    Dossier,
    EvidenceStore,
    Finding,
    GapKind,
    Recommendation,
    ReportedValue,
    ReportingGap,
    ReproAttempt,
    RunStats,
    Span,
    SpanKind,
    Verdict,
)

RESULTS_TEXT = ("Adding the genotype score increased the C statistic from 0.534 to 0.581\n"
                "in the model adjusted for sex (P=0.01). The cumulative incidence was 6.8%\n"
                "in the lowest score category.")
LONG_SUMMARY = " ".join(["This sentence has exactly eight words in it."] * 25)


@pytest.fixture
def store() -> EvidenceStore:
    return EvidenceStore(paper_id="01_Demo", spans=[
        Span(id="paper.pdf#p5:L10-L14", kind=SpanKind.TEXT, file="paper.pdf", page=5, section="Results",
             line_start=10, line_end=14, text=RESULTS_TEXT),
        Span(id="data/table_3.csv#R4:c_statistic", kind=SpanKind.DATA_CELL, file="data/table_3.csv",
             text="c_statistic=0.581"),
        Span(id="data/supp.xlsx#S4!B12", kind=SpanKind.DATA_CELL, file="data/supp.xlsx", text="0.534"),
        Span(id="code/a.R#L40-L52", kind=SpanKind.CODE, file="code/a.R", line_start=40, line_end=52,
             text="fit <- glm(y ~ score, family = binomial)"),
        Span(id="repro/claim_C2.py#OUT", kind=SpanKind.COMPUTED, file="repro/claim_C2.py",
             text="incidence_lowest=7.9"),
    ])


@pytest.fixture
def dossier() -> Dossier:
    c_res = Citation(span_id="paper.pdf#p5:L10-L14", quote="increased the C statistic from 0.534 to 0.581")
    return Dossier(
        paper_id="01_Demo", title="Genotype score and type 2 diabetes <demo>", summary=LONG_SUMMARY,
        claims=[
            Claim(claim_id="C1", text="The score improves discrimination.", type=ClaimType.QUANTITATIVE,
                  quote="increased the C statistic from 0.534 to 0.581", span_ids=["paper.pdf#p5:L10-L14"],
                  reported_values=[ReportedValue(name="c-statistic", value=0.581, span_id="paper.pdf#p5:L10-L14")]),
            Claim(claim_id="C2", text="Incidence in the lowest category is 6.8%.", type=ClaimType.QUANTITATIVE,
                  quote="The cumulative incidence was 6.8%", span_ids=["paper.pdf#p5:L10-L14"]),
            Claim(claim_id="C3", text="The model is well calibrated.", type=ClaimType.METHODOLOGICAL,
                  quote="", span_ids=[]),
        ],
        assessments=[
            ClaimAssessment(claim_id="C1", verdict=Verdict.VERIFIED, rationale="Data match the text.",
                            citations=[c_res, Citation(span_id="data/table_3.csv#R4:c_statistic",
                                                       quote="c_statistic=0.581")], confidence=0.9),
            ClaimAssessment(claim_id="C2", verdict=Verdict.CONTRADICTED, rationale="Recomputed 7.9%.",
                            citations=[Citation(span_id="repro/claim_C2.py#OUT", quote="incidence_lowest=7.9")],
                            finding_ids=["F1"]),
        ],
        data_code_check=[
            Finding(finding_id="F1", source="repro", claim_ids=["C2"], status=Verdict.CONTRADICTED,
                    summary="Incidence differs.", expected="6.8%", observed="7.9%", artifact="repro/claim_C2.py",
                    citations=[Citation(span_id="data/supp.xlsx#S4!B12", quote="0.534")]),
            Finding(finding_id="F2", source="check:statcheck", status=Verdict.VERIFIED, summary="p consistent.",
                    citations=[Citation(span_id="code/a.R#L40-L52", quote="family = binomial")]),
        ],
        repro_attempts=[ReproAttempt(claim_id="C2", script_path="repro/claim_C2.py", ran=True, exit_code=0,
                                     reported={"incidence": 6.8}, recomputed={"incidence": 7.9},
                                     within_tolerance=False, seconds=1.2)],
        not_run=["Claim C3: no calibration data supplied."],
        gaps=[ReportingGap(kind=GapKind.PROBLEM, text="Incidence mismatch.", citations=[c_res]),
              ReportingGap(kind=GapKind.MISSING, text="Calibration not reported.")],
        questions=["How was calibration assessed?"],
        recommendation=Recommendation.MAJOR, recommendation_confidence="medium",
        recommendation_rationale="One headline number could not be reproduced.",
        citations_removed=1,
        stats=RunStats(seconds=42.5, input_tokens=12000, output_tokens=900, cost_usd=0.0123,
                       models=["claude-sonnet-5-5"]))


@pytest.fixture
def paper_dir(tmp_path: Path) -> Path:
    folder = tmp_path / "papers" / "01_Demo"
    folder.mkdir(parents=True)
    (folder / "paper.pdf").write_bytes(b"%PDF-1.4\n")
    return folder
