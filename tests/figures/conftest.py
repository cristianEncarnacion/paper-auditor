"""
Fixtures for the figure-reading tests: evidence stores built from the real starter PDFs
(text lines per page, ids like ingest's `paper.pdf#p6:L1-L8`), no network.

@author Cristian Encarnacion
"""
from pathlib import Path

import pypdfium2 as pdfium
import pytest

from auditor.models import Claim, ClaimType, EvidenceStore, Span, SpanKind

PAPERS = Path(__file__).resolve().parents[2] / "papers" / "AI_Robotix_Hackathon_Papers"
MEIGS = PAPERS / "01_Meigs_2008_Type_2_Diabetes"
STRITTMATTER = PAPERS / "03_Strittmatter_1993_APOE_Alzheimers"
LINES_PER_SPAN = 8


def pdf_spans(paper_dir: Path, rel: str) -> list[Span]:
    spans: list[Span] = []
    pdf = pdfium.PdfDocument(str(paper_dir / rel))
    try:
        for page_no in range(1, len(pdf) + 1):
            lines = pdf[page_no - 1].get_textpage().get_text_range().splitlines()
            for start in range(0, len(lines), LINES_PER_SPAN):
                chunk = lines[start:start + LINES_PER_SPAN]
                a, b = start + 1, start + len(chunk)
                spans.append(Span(id=f"{rel}#p{page_no}:L{a}-L{b}", kind=SpanKind.TEXT, file=rel,
                                  page=page_no, line_start=a, line_end=b, text="\n".join(chunk)))
    finally:
        pdf.close()
    return spans


def span_with(store: EvidenceStore, needle: str) -> Span:
    return next(s for s in store.spans if needle in s.text)


@pytest.fixture
def meigs_store() -> EvidenceStore:
    if not MEIGS.exists():
        pytest.skip("starter papers not available")
    return EvidenceStore(paper_id=MEIGS.name,
                         spans=pdf_spans(MEIGS, "paper.pdf") + pdf_spans(MEIGS, "supplements/correction.pdf"))


@pytest.fixture
def meigs_claims(meigs_store) -> list[Claim]:
    incidence = span_with(meigs_store, "with increasing score (P<0.001) (Fig. 1,")
    return [
        Claim(claim_id="C1", text="Cumulative incidence of diabetes rises with genotype score (Fig. 1).",
              quote="cumulative incidence of diabetes increased", type=ClaimType.QUANTITATIVE,
              importance=1, span_ids=[incidence.id]),
        Claim(claim_id="C2", text="The C statistic improved slightly with the score.", quote="C statistic",
              type=ClaimType.QUANTITATIVE, importance=1, span_ids=[]),
    ]
