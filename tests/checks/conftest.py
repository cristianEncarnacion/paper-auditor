"""
Shared helpers for the check tests: span builders and real-paper loaders (skipped if the folder is absent).

@author Cristian Encarnacion
"""
from __future__ import annotations

import csv
from pathlib import Path

import pytest

from auditor.models import EvidenceStore, Span, SpanKind

PAPERS_DIR = Path(__file__).resolve().parents[2] / "papers" / "AI_Robotix_Hackathon_Papers"


def text_span(text: str, page: int = 1, start: int = 1, file: str = "paper.pdf") -> Span:
    end = start + text.count("\n")
    return Span(id=f"{file}#p{page}:L{start}-L{end}", kind=SpanKind.TEXT, file=file, page=page,
                line_start=start, line_end=end, text=text)


def row_span(file: str, index: int, row: dict) -> Span:
    text = ", ".join(f"{k}={v}" for k, v in row.items() if str(v) != "")
    return Span(id=f"{file}#R{index}", kind=SpanKind.DATA_CELL, file=file, line_start=index, line_end=index, text=text)


def csv_row_spans(path: Path, rel: str) -> list[Span]:
    with path.open(encoding="utf-8", newline="") as handle:
        return [row_span(rel, i, r) for i, r in enumerate(csv.DictReader(handle), 1)]


def store_of(*spans: Span) -> EvidenceStore:
    return EvidenceStore(paper_id="test", spans=list(spans))


def pdf_page_spans(paper_dir: str, pdf: str = "paper.pdf", pages: range | None = None) -> list[Span]:
    pypdfium2 = pytest.importorskip("pypdfium2")
    path = PAPERS_DIR / paper_dir / pdf
    if not path.exists():
        pytest.skip(f"missing {path}")
    doc = pypdfium2.PdfDocument(str(path))
    spans = []
    for i in (pages or range(1, len(doc) + 1)):
        text = doc[i - 1].get_textpage().get_text_range().replace("\r\n", "\n")
        if text.strip():
            spans.append(text_span(text, page=i, file=pdf))
    return spans


def paper_store(paper_dir: str) -> EvidenceStore:
    """Real paper: PDF page text plus one row span per csv row."""
    spans = pdf_page_spans(paper_dir)
    folder = PAPERS_DIR / paper_dir / "data"
    for csv_path in sorted(folder.glob("*.csv")):
        spans += csv_row_spans(csv_path, f"data/{csv_path.name}")
    return store_of(*spans)
