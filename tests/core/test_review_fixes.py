"""
Regressions for the problems an external code review found: papers that could be left without a
review, citations that could drift from what the model wrote, and contradictions imposed on the
wrong claim. No network; the model is a fake.

@author Cristian Encarnacion
"""
from pathlib import Path

import pytest

from auditor import cli, pipeline
from auditor.checks import run_checks, statcheck
from auditor.ingest import build_evidence
from auditor.ingest.transcribe import MAX_PAGES, transcribe_scanned_pages
from auditor.llm import FakeLLM
from auditor.models import Citation, Claim, ClaimType, EvidenceStore, ReportedValue, Span, SpanKind, Verdict
from auditor.reproduce.compare import printed_decimals
from auditor.reproduce.runner import _cite_output
from auditor.reproduce.sandbox import run_script
from auditor.verify.assess import assess_claims, synthesize_dossier
from auditor.verify.citations import check_citation
from auditor.verify.retrieval import tokenize

PDF_HEADER = b"%PDF-1.4\n"


def _text(span_id: str, text: str, file: str = "paper.pdf", kind: SpanKind = SpanKind.TEXT) -> Span:
    return Span(id=span_id, kind=kind, file=file, page=1, line_start=1, line_end=5, text=text)


def _paper(folder: Path, name: str = "paper.pdf") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(PDF_HEADER)
    return folder


# ------------------------------------------------------------------ finding the papers
def test_papers_are_found_under_an_extra_folder_level(tmp_path):
    bundle = tmp_path / "papers" / "Unzipped_Bundle"
    for name in ("02_B", "01_A"):
        _paper(bundle / name)
    assert [p.name for p in cli.find_papers(tmp_path / "papers")] == ["01_A", "02_B"]


def test_a_stray_pdf_next_to_the_paper_folders_does_not_hide_them(tmp_path):
    root = tmp_path / "collection"
    _paper(root / "01_A")
    _paper(root / "02_B")
    (root / "overview.pdf").write_bytes(PDF_HEADER)
    assert [p.name for p in cli.find_papers(root)] == ["01_A", "02_B"]


def test_a_single_folder_with_any_pdf_name_is_one_paper(tmp_path):
    assert cli.find_papers(_paper(tmp_path / "upper", "PAPER.PDF")) == [tmp_path / "upper"]
    assert cli.find_papers(_paper(tmp_path / "other", "article.pdf")) == [tmp_path / "other"]
    assert cli.find_papers(tmp_path / "missing") == []


# ------------------------------------------------------------------ a damaged answer or paper
def test_null_lists_in_a_model_answer_do_not_sink_the_review(store):
    claim = Claim(claim_id="C1", text="Score improves C statistic", quote="increased the C statistic",
                  type=ClaimType.QUANTITATIVE, span_ids=["paper.pdf#p5:L10-L14"])
    answer = {"verdict": "Verified", "confidence": 0.9, "rationale": "r", "citations": None, "finding_ids": None}
    assessments, _ = assess_claims([claim], store, [], FakeLLM([answer]), workers=1)
    assert assessments[0].verdict == Verdict.CANNOT_BE_ASSESSED      # no citation survived, and no crash
    out = synthesize_dossier([claim], assessments, [], store,
                             FakeLLM([{"gaps": None}, {"questions": None, "recommendation": "Accept"}]))
    assert out["gaps"] == [] and out["questions"] == []


def test_a_paper_without_readable_text_is_not_sent_to_the_model(tmp_path, monkeypatch):
    readme_only = EvidenceStore(paper_id="p", spans=[_text("README.md#L1-L2", "A study.", "README.md", SpanKind.README)])
    monkeypatch.setattr(pipeline, "build_evidence", lambda paper_dir, work_dir: readme_only)
    llm = FakeLLM()
    with pytest.raises(pipeline.UnreadablePaperError, match="paper.pdf"):
        pipeline.review_paper(_paper(tmp_path / "01_demo"), tmp_path / "out", llm)
    assert llm.calls == []


def test_links_inside_the_folder_are_not_followed(tmp_path):
    secret = tmp_path / "outside.csv"
    secret.write_text("k,v\nprivate,1\n", encoding="utf-8")
    folder = tmp_path / "p"
    folder.mkdir()
    try:
        (folder / "link.csv").symlink_to(secret)
    except OSError:
        pytest.skip("this platform does not allow creating links here")
    assert build_evidence(folder, tmp_path / "work").files_seen == []


def test_a_large_table_keeps_its_row_count_but_only_previews_rows(tmp_path):
    folder = tmp_path / "p" / "data"
    folder.mkdir(parents=True)
    (folder / "big.csv").write_text("id,value\n" + "".join(f"{i},{i * 2}\n" for i in range(5001)), encoding="utf-8")
    spans = build_evidence(folder.parent, tmp_path / "work").spans
    assert [s.kind for s in spans] == [SpanKind.DATA_TABLE] and "5001" in spans[0].text


# ------------------------------------------------------------------ citations
def test_a_near_match_with_a_different_number_is_not_accepted():
    source = _text("paper.pdf#p1:L1-L5", "After adjustment, the observed rate was 17.4% in the control group of the trial.")
    store = EvidenceStore(paper_id="p", spans=[source])
    wrong = Citation(span_id=source.id, quote="After adjustment, the observed rate was 87.4% in the control group")
    slip = Citation(span_id=source.id, quote="After adjustement, the observed rate was 17.4% in the control group")
    assert check_citation(wrong, store) is None
    assert check_citation(slip, store).quote in source.text


def test_digits_around_a_dash_are_not_joined_but_broken_words_are():
    source = _text("paper.pdf#p1:L1-L5", "The dose was 10− 5 mg for hyper-\ntension, in the first acción.")
    store = EvidenceStore(paper_id="p", spans=[source])
    assert check_citation(Citation(span_id=source.id, quote="dose was 105 mg"), store) is None
    assert check_citation(Citation(span_id=source.id, quote="mg for hypertension"), store) is not None
    assert check_citation(Citation(span_id=source.id, quote="first acción"), store) is not None   # accent as a mark


def test_prose_cannot_be_cited_without_a_quote_but_a_data_row_can():
    prose = _text("paper.pdf#p1:L1-L5", "Results were robust across all sensitivity analyses performed.")
    row = _text("data/t.csv#R1", "group=app, mean=71.565", "data/t.csv", SpanKind.DATA_CELL)
    store = EvidenceStore(paper_id="p", spans=[prose, row])
    assert check_citation(Citation(span_id=prose.id, quote=""), store) is None
    assert check_citation(Citation(span_id=row.id, quote=""), store).quote == row.text


def test_an_unknown_id_is_repaired_in_the_cited_file_first():
    sentence = "The intervention reduced mortality in the treated group."
    readme = _text("README.md#L1-L2", sentence, "README.md", SpanKind.README)
    paper = _text("paper.pdf#p2:L1-L5", sentence)
    store = EvidenceStore(paper_id="p", spans=[readme, paper])
    assert check_citation(Citation(span_id="paper.pdf#nowhere", quote=sentence), store).span_id == paper.id


# ------------------------------------------------------------------ contradictions on the right claim
def test_a_p_value_adjusted_for_multiple_testing_is_not_recomputed():
    adjusted = _text("paper.pdf#p1:L1-L5", "The difference was z = 2.00, Bonferroni adjusted p = 0.091, in both cohorts.")
    raw = _text("paper.pdf#p1:L1-L5", "The difference was z = 2.00, p = 0.091, in both cohorts.")
    assert statcheck.check(EvidenceStore(paper_id="p", spans=[adjusted]), []) == []
    assert [f.status for f in statcheck.check(EvidenceStore(paper_id="p", spans=[raw]), [])] == [Verdict.CONTRADICTED]


def test_a_contradiction_is_not_passed_to_a_neighbouring_result():
    span = _text("paper.pdf#p1:L1-L5", "Group A: t(20) = 1.00, p = 0.001. Group B: z = 3.29, p = 0.001.")

    def claim(cid: str, quote: str, name: str, value: float) -> Claim:
        return Claim(claim_id=cid, text=quote, quote=quote, type=ClaimType.QUANTITATIVE, span_ids=[span.id],
                     reported_values=[ReportedValue(name=name, value=value, span_id=span.id, p_value="0.001")])

    claims = [claim("C1", "Group A: t(20) = 1.00, p = 0.001", "t", 1.0),
              claim("C2", "Group B: z = 3.29, p = 0.001", "z", 3.29)]
    wrong = [f for f in run_checks(EvidenceStore(paper_id="p", spans=[span]), claims)
             if f.source == "check:statcheck" and f.status == Verdict.CONTRADICTED]
    assert len(wrong) == 1 and "C2" not in wrong[0].claim_ids


def test_the_failed_value_is_the_one_quoted_from_the_script_output():
    line = '{"recomputed": {"Mean exam score, app": 71.565, "Share with two mutations": 26.9565}, "exact": true}'
    output = _text("repro/claim_C8.py#OUT", line, "repro/claim_C8.py", SpanKind.COMPUTED)
    assert _cite_output(output, ["Share with two mutations"]).quote == '"Share with two mutations": 26.9565'
    assert _cite_output(output, ["Mean exam score, app"]).quote == '"Mean exam score, app": 71.565'   # comma in the name


def test_tiny_values_keep_a_tight_tolerance():
    assert printed_decimals(1e-6) == 6 and printed_decimals(0.2) == 1 and printed_decimals(1200.0) == 0


# ------------------------------------------------------------------ scans, sandbox, search
def test_the_paper_is_transcribed_before_its_supplements_and_the_limit_is_reported():
    def image(file: str, page: int) -> Span:
        return Span(id=f"{file}#p{page}:IMG", kind=SpanKind.PAGE_IMAGE, file=file, page=page, text="x.png")

    store = EvidenceStore(paper_id="p", spans=[image(f, n) for f in ("a_supplement.pdf", "paper.pdf")
                                               for n in range(1, MAX_PAGES + 1)])
    llm = FakeLLM([{"lines": ["one line"]}] * MAX_PAGES)
    assert transcribe_scanned_pages(store, llm) == MAX_PAGES
    assert {s.file for s in store.spans if s.kind == SpanKind.TEXT} == {"paper.pdf"}
    assert any(f"{MAX_PAGES} page(s) were not read" in note for note in store.notes)


def test_a_script_runs_from_a_copy_outside_the_output_folder(tmp_path):
    paper = tmp_path / "paper"
    paper.mkdir()
    (paper / "d.csv").write_text("a\n1\n", encoding="utf-8")
    out = tmp_path / "out" / "repro"
    out.mkdir(parents=True)
    script = out / "claim_C1.py"
    script.write_text("import sys, pathlib\nprint(pathlib.Path(__file__).resolve().parent)\n", encoding="utf-8")
    result = run_script(script, paper)
    assert result.ok and str(out.resolve()) not in result.stdout


def test_search_tokens_keep_accents_and_other_scripts():
    assert tokenize("Análisis de supervivencia 0.75") == ["análisis", "de", "supervivencia", "0.75"]
    assert tokenize("結果 生存率") == ["結果", "生存率"]
