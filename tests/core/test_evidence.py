"""
Read-only questions about an evidence store: main document, correction notices, named datasets.

@author Cristian Encarnacion
"""
from auditor.evidence import correction_files, detect_datasets, main_pdf, spans_by_file
from auditor.models import EvidenceStore, Span, SpanKind


def _span(file: str, text: str, kind: SpanKind = SpanKind.TEXT, n: int = 1) -> Span:
    return Span(id=f"{file}#p1:L{n}-L{n}", kind=kind, file=file, page=1, line_start=n, line_end=n, text=text)


def test_main_pdf_prefers_paper_pdf_then_the_ingested_choice():
    both = EvidenceStore(paper_id="p", spans=[_span("paper.pdf", "a"), _span("supplements/s1.pdf", "b")])
    renamed = EvidenceStore(paper_id="p", main_document="article.pdf",
                            spans=[_span("article.pdf", "a"), _span("supplements/s1.pdf", "b")])
    assert main_pdf(both) == "paper.pdf"
    assert main_pdf(renamed) == "article.pdf"
    assert main_pdf(EvidenceStore(paper_id="empty")) == "paper.pdf"


def test_spans_are_grouped_by_file_in_order():
    store = EvidenceStore(paper_id="p", spans=[_span("paper.pdf", "a", n=1), _span("x.csv", "b"),
                                               _span("paper.pdf", "c", n=2)])
    grouped = spans_by_file(store)
    assert [s.text for s in grouped["paper.pdf"]] == ["a", "c"] and list(grouped) == ["paper.pdf", "x.csv"]


def test_correction_notices_are_found_by_name_or_opening_text_but_never_the_readme():
    store = EvidenceStore(paper_id="p", spans=[
        _span("paper.pdf", "This paper mentions a correction of baseline values."),
        _span("supplements/correction_2009.pdf", "Table 2 should read 0.8%."),
        _span("supplements/notice.pdf", "Erratum. In the original article the units were wrong."),
        _span("supplements/methods.pdf", "Supplementary methods."),
        _span("README.md", "See the correction notice in supplements/.", kind=SpanKind.README),
    ])
    assert correction_files(store) == ["supplements/correction_2009.pdf", "supplements/notice.pdf"]


def test_datasets_and_cohorts_are_detected_once_each():
    store = EvidenceStore(paper_id="p", spans=[
        _span("paper.pdf", "Data are in dbGaP (phs000007.v29.p10) and GEO GSE12345; cohort: Framingham Offspring."),
        _span("README.md", "Uses GSE12345 and the Religious Orders Study.", kind=SpanKind.README),
    ])
    assert detect_datasets(store) == ["Cohort: Framingham Offspring", "Cohort: Religious Orders Study",
                                      "GEO: GSE12345", "dbGaP: phs000007.v29.p10"]
