"""
Builds minimal EvidenceStores from the real starter papers (PDF text lines with pypdfium2 and
CSV rows as DATA_CELL spans) while the ingest module is not available. Read-only, no network.

@author Cristian Encarnacion
"""
from __future__ import annotations

import csv
from pathlib import Path

import pypdfium2 as pdfium

from auditor.models import EvidenceStore, Span, SpanKind

PAPERS = Path(__file__).resolve().parents[2] / "papers" / "AI_Robotix_Hackathon_Papers"
MEIGS = PAPERS / "01_Meigs_2008_Type_2_Diabetes"
STRITTMATTER = PAPERS / "03_Strittmatter_1993_APOE_Alzheimers"
MATHYS = PAPERS / "05_Mathys_2019_Alzheimers_Single_Cell"
LINES_PER_SPAN = 8


def pdf_spans(paper: Path, rel: str, lines_per_span: int = LINES_PER_SPAN) -> list[Span]:
    spans: list[Span] = []
    pdf = pdfium.PdfDocument(str(paper / rel))
    try:
        for page in range(1, len(pdf) + 1):
            lines = pdf[page - 1].get_textpage().get_text_range().splitlines()
            for start in range(0, len(lines), lines_per_span):
                chunk = lines[start:start + lines_per_span]
                a, b = start + 1, start + len(chunk)
                spans.append(Span(id=f"{rel}#p{page}:L{a}-L{b}", kind=SpanKind.TEXT, file=rel, page=page,
                                  line_start=a, line_end=b, text="\n".join(chunk)))
    finally:
        pdf.close()
    return spans


def csv_spans(paper: Path, rel: str) -> list[Span]:
    with open(paper / rel, encoding="utf-8") as fh:
        return [Span(id=f"{rel}#R{i}", kind=SpanKind.DATA_CELL, file=rel,
                     text=", ".join(f"{k}={v}" for k, v in row.items()))
                for i, row in enumerate(csv.DictReader(fh), 1)]


def paper_store(paper: Path, lines_per_span: int = LINES_PER_SPAN) -> EvidenceStore:
    spans: list[Span] = []
    for pdf in sorted(paper.rglob("*.pdf")):
        spans += pdf_spans(paper, pdf.relative_to(paper).as_posix(), lines_per_span)
    for table in sorted(paper.rglob("*.csv")):
        spans += csv_spans(paper, table.relative_to(paper).as_posix())
    return EvidenceStore(paper_id=paper.name, spans=spans)
