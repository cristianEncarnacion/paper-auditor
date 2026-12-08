"""
Regressions for the last external review: numbers a citation could cut in half, script answers that
are not numbers, output folders that collide without case, evidence added from two threads, and
compressed files that unpack to far more than they weigh.

@author Cristian Encarnacion
"""
import gzip
import threading
from pathlib import Path

from auditor import cli
from auditor.claims.extract import extract_claims
from auditor.evidence import put_spans
from auditor.ingest import data as data_module
from auditor.llm import FakeLLM
from auditor.models import Citation, EvidenceStore, Span, SpanKind
from auditor.reproduce.runner import UNSAFE_CODE, parse_output
from auditor.verify.citations import check_citation

SPAN_ID = "paper.pdf#p1:L1-L5"


def _store(text: str) -> EvidenceStore:
    return EvidenceStore(paper_id="demo", spans=[
        Span(id=SPAN_ID, kind=SpanKind.TEXT, file="paper.pdf", page=1, line_start=1, line_end=5, text=text)])


def _checked(quote: str, text: str) -> Citation | None:
    return check_citation(Citation(span_id=SPAN_ID, quote=quote), _store(text))


# ------------------------------------------------------------------ citations
def test_a_quote_cannot_drop_the_sign_of_a_number():
    assert _checked("the mean change was 2.50", "In the treated group the mean change was 2.50 points.") is not None
    assert _checked("change of 2.50 points", "We observed a change of −2.50 points overall.") is None


def test_a_quote_cannot_stop_in_the_middle_of_a_number():
    source = "The reported survival rate was 12.4% at five years."
    assert _checked("The reported survival rate was 12", source) is None
    assert _checked("The reported survival rate was 12.4%", source) is not None
    repaired = _checked("reported survival rate was 12.4", source)                # the percent sign is part of it:
    assert repaired is not None and repaired.quote.endswith("12.4%")              # the source's own text is cited
    assert _checked("between 10 and 20", "Doses between 10 and 20 mg were used.") is not None
    assert _checked("doses of 10-20 mg", "We gave doses of 10-20 mg daily.") is not None   # a range, not a sign


# ------------------------------------------------------------------ re-analysis output
def test_a_script_answer_that_is_true_or_false_is_not_a_number():
    output = parse_output('{"recomputed": {"p value": true, "mean": 71.6}, "exact": true}')
    assert output is not None and output["recomputed"] == {"mean": 71.6}


def test_scripts_that_would_run_other_code_are_refused():
    assert UNSAFE_CODE.search("import runpy\nrunpy.run_path('data/code/analysis.py')")
    assert UNSAFE_CODE.search("import importlib")
    assert not UNSAFE_CODE.search("import pandas as pd\nimport re\npattern = re.compile('x')")


# ------------------------------------------------------------------ claims
def test_one_malformed_claim_does_not_cost_the_others():
    text = "Results. The mean final score was 71.6 in the app group and 66.7 in the control group."
    answer = {"title": {"not": "a string"}, "summary": "A trial.", "claims": [
        {"text": "bad", "quote": "The mean final score was 71.6", "span_ids": None,
         "reported_values": [{"name": "", "value": 71.6, "span_id": "nowhere"}]},
        {"text": "ok", "quote": "66.7 in the control group", "span_ids": [SPAN_ID], "reported_values": "none"}]}
    store = _store(text)
    store.title = "From the folder"
    meta, claims = extract_claims(store, FakeLLM([answer]))
    assert [c.text for c in claims] == ["bad", "ok"] and meta["title"] == "From the folder"


# ------------------------------------------------------------------ output folders
def test_folders_that_differ_only_in_case_get_different_output_folders(tmp_path):
    first, second = tmp_path / "A" / "Study", tmp_path / "B" / "study"
    ids = cli.paper_ids([first, second], tmp_path)
    assert len({name.casefold() for name in ids.values()}) == 2


# ------------------------------------------------------------------ evidence added side by side
def test_evidence_added_from_two_threads_is_all_kept():
    store = _store("text")

    def add(prefix: str) -> None:
        for i in range(200):
            put_spans(store, [Span(id=f"{prefix}{i}", kind=SpanKind.COMPUTED, file=prefix, text=str(i))])

    threads = [threading.Thread(target=add, args=(name,)) for name in ("repro#", "figure#")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(store.spans) == 401 and len({s.id for s in store.spans}) == 401
    put_spans(store, [Span(id="repro#0", kind=SpanKind.COMPUTED, file="repro#", text="again")])
    assert len(store.spans) == 401 and store.get("repro#0").text == "again"


# ------------------------------------------------------------------ compressed files
def test_a_small_compressed_file_that_unpacks_large_is_only_previewed(tmp_path: Path, monkeypatch):
    path = tmp_path / "big.csv.gz"
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        handle.write("a,b\n" + "1,2\n" * 50_000)
    assert not data_module._is_large(path)
    monkeypatch.setattr(data_module, "LARGE_FILE_BYTES", 10_000)
    assert data_module._is_large(path)
    assert data_module._count_rows(path) == 50_000
