"""
Scanned-PDF fallback: pages without a text layer are transcribed into ordinary citable spans.

@author Cristian Encarnacion
"""
from auditor.ingest.transcribe import NOTE, transcribe_scanned_pages
from auditor.llm import FakeLLM
from auditor.models import EvidenceStore, Span, SpanKind

FILE = "paper.pdf"
LINES = [f"line {n} of the scanned page" for n in range(1, 8)]


def _image(page: int) -> Span:
    return Span(id=f"{FILE}#p{page}:IMG", kind=SpanKind.PAGE_IMAGE, file=FILE, page=page, text=f"/tmp/p{page}.png")


def _text(page: int) -> Span:
    return Span(id=f"{FILE}#p{page}:L1-L2", kind=SpanKind.TEXT, file=FILE, page=page, line_start=1, line_end=2,
                text="native text\nsecond line")


def test_scanned_pages_become_text_spans_with_a_note():
    store = EvidenceStore(paper_id="scan", spans=[_image(1)])
    done = transcribe_scanned_pages(store, FakeLLM([{"lines": LINES}]))
    text = [s for s in store.spans if s.kind == SpanKind.TEXT]
    assert done == 1
    assert text[0].id == f"{FILE}#p1:L1-L5" and text[0].text.splitlines() == LINES[:5]
    assert text[-1].text.splitlines()[-1] == LINES[-1]
    assert all(s.label == "transcribed scan" for s in text)
    assert store.notes == [NOTE.format(file=FILE, pages=1)]


def test_a_pdf_with_mostly_native_text_is_left_alone():
    store = EvidenceStore(paper_id="native", spans=[_text(1), _text(2), _text(3), _image(4)])
    llm = FakeLLM([{"lines": LINES}])
    assert transcribe_scanned_pages(store, llm) == 0
    assert llm.calls == [] and store.notes == []


def test_a_failed_or_malformed_transcription_adds_nothing():
    class Broken(FakeLLM):
        def complete_json(self, *args, **kwargs):
            raise RuntimeError("vision model unavailable")

    for llm in (Broken(), FakeLLM([["not", "a", "dict"]]), FakeLLM([{"lines": "not a list"}])):
        store = EvidenceStore(paper_id="scan", spans=[_image(1)])
        assert transcribe_scanned_pages(store, llm) == 0
        assert [s.kind for s in store.spans] == [SpanKind.PAGE_IMAGE] and store.notes == []
