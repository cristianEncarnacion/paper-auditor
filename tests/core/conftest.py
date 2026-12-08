"""
Shared fixtures for the core (claims / verify / pipeline) tests.

@author Cristian Encarnacion
"""
import pytest

from auditor.models import EvidenceStore, Span, SpanKind

RESULTS_TEXT = ("Adding the genotype score increased the C statistic from 0.534 to 0.581 "
                "in the model adjusted for sex (P=0.01). The cumulative incidence was 6.8% "
                "in the lowest score category.")


@pytest.fixture
def store() -> EvidenceStore:
    return EvidenceStore(paper_id="demo", spans=[
        Span(id="paper.pdf#p1:L1-L4", kind=SpanKind.TEXT, file="paper.pdf", page=1, section="Abstract",
             line_start=1, line_end=4,
             text="Conclusions: A genotype score modestly improved prediction of type 2 diabe-\ntes."),
        Span(id="paper.pdf#p5:L10-L14", kind=SpanKind.TEXT, file="paper.pdf", page=5, section="Results",
             line_start=10, line_end=14, text=RESULTS_TEXT),
        Span(id="data/table_3.csv#R1", kind=SpanKind.DATA_CELL, file="data/table_3.csv",
             text="model=Sex, c_statistic_without_score=0.534, c_statistic_with_score=0.581, p=0.01"),
    ])
