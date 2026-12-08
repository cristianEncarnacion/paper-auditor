"""
Tests for the dossier writers (JSON, Markdown, HTML) and the collection summary.

@author Cristian Encarnacion
"""
import json
import re
from pathlib import Path

from auditor.models import CollectionSummary, Dossier, EvidenceStore, Span, SpanKind
from auditor.pipeline import failed_dossier
from auditor.report import write_collection, write_dossier
from auditor.report.common import (
    ALLOWED_VERDICTS,
    MAX_SUMMARY_WORDS,
    SECTION_TITLES,
    citation_label,
    locate_quote,
    truncate_summary,
)

FORBIDDEN_LABELS = ["Supported", "Refuted", "Unverified", "Partially", "Inconclusive", "Not verified"]
EXTERNAL = re.compile(r"https?://|<link\b|@import|url\((?!data:)|\bsrc\s*=", re.I)  # inline data: fonts are allowed


def _write(dossier: Dossier, store: EvidenceStore, paper_dir: Path, tmp_path: Path) -> Path:
    out = tmp_path / "outputs" / dossier.paper_id
    write_dossier(dossier, store, paper_dir, out)
    return out


def _in_order(text: str, needles: list[str]) -> bool:
    positions = [text.find(n) for n in needles]
    return all(p >= 0 for p in positions) and positions == sorted(positions)


def test_three_files_written(dossier, store, paper_dir, tmp_path):
    out = _write(dossier, store, paper_dir, tmp_path)
    for name in ("dossier.json", "dossier.md", "dossier.html"):
        assert (out / name).is_file()
    data = json.loads((out / "dossier.json").read_text(encoding="utf-8"))
    assert data["paper_id"] == "01_Demo"


def test_sections_in_order(dossier, store, paper_dir, tmp_path):
    out = _write(dossier, store, paper_dir, tmp_path)
    md = (out / "dossier.md").read_text(encoding="utf-8")
    assert _in_order(md, [f"## {i}. {t}" for i, t in enumerate(SECTION_TITLES, 1)])
    html = (out / "dossier.html").read_text(encoding="utf-8")
    main = html[html.index("<main"):]
    assert _in_order(main, [f'{i}.</span>{t}' for i, t in enumerate(SECTION_TITLES, 1)])
    assert _in_order(md, ["### Documented problems", "### Missing information"])


def test_only_allowed_verdict_labels(dossier, store, paper_dir, tmp_path):
    out = _write(dossier, store, paper_dir, tmp_path)
    md = (out / "dossier.md").read_text(encoding="utf-8")
    html = (out / "dossier.html").read_text(encoding="utf-8")
    md_verdicts = re.findall(r"^### C\d+ — (.+)$", md, flags=re.M)
    assert md_verdicts == ["Verified", "Contradicted", "Cannot be assessed"]
    badges = re.findall(r'<span class="badge v-[a-z]+">([^<]+)</span>', html)
    assert badges and set(badges) <= set(ALLOWED_VERDICTS)
    for word in FORBIDDEN_LABELS:
        assert word not in md and word not in html


def test_html_is_self_contained(dossier, store, paper_dir, tmp_path):
    html = (_write(dossier, store, paper_dir, tmp_path) / "dossier.html").read_text(encoding="utf-8")
    assert not EXTERNAL.search(html)
    assert "@media print" in html
    assert "<script>" in html and "<style>" in html


def test_viewer_features(dossier, store, paper_dir, tmp_path):
    html = (_write(dossier, store, paper_dir, tmp_path) / "dossier.html").read_text(encoding="utf-8")
    assert "3 claims · 1 verified · 1 contradicted · 1 cannot be assessed" in html
    assert "100% of citations verified against source" in html
    assert 'data-filter="Contradicted"' in html
    data = json.loads(re.search(r'id="cite-data">(.*?)</script>', html, re.S).group(1))
    pdf = next(c for c in data if c["id"] == "paper.pdf#p5:L10-L14")
    assert pdf["href"].endswith("papers/01_Demo/paper.pdf#page=5")
    assert pdf["match"] == "increased the C statistic from 0.534 to 0.581"
    assert "&lt;demo&gt;" in html  # title is escaped


def test_readable_citations(store):
    assert citation_label("paper.pdf#p5:L10-L14", store.get("paper.pdf#p5:L10-L14")) == \
        "[paper.pdf, p. 5, Results, lines 10–14]"
    assert citation_label("data/table_3.csv#R4:c_statistic", None) == \
        "[data/table_3.csv, row 4, column c_statistic]"
    assert citation_label("data/supp.xlsx#S4!B12", None) == "[data/supp.xlsx, sheet S4, cell B12]"
    assert citation_label("code/a.R#L40-L52", None) == "[code/a.R, lines 40–52]"
    assert citation_label("paper.pdf#p5:T2", None) == "[paper.pdf, p. 5, table 2]"


def test_quote_located_across_line_breaks():
    text = "the C statistic\nfrom 0.534 to 0.581 in"
    start, end = locate_quote(text, "C statistic from 0.534")
    assert text[start:end] == "C statistic\nfrom 0.534"


def test_summary_truncated_to_limit(dossier, store, paper_dir, tmp_path):
    assert len(truncate_summary(dossier.summary).split()) <= MAX_SUMMARY_WORDS
    out = _write(dossier, store, paper_dir, tmp_path)
    data = json.loads((out / "dossier.json").read_text(encoding="utf-8"))
    assert len(data["summary"].split()) <= MAX_SUMMARY_WORDS
    assert data["summary"].endswith(".")


def test_failed_dossier_renders(paper_dir, tmp_path):
    d = failed_dossier(paper_dir, ValueError("boom"))
    out = _write(d, EvidenceStore(paper_id=d.paper_id), paper_dir, tmp_path)
    html = (out / "dossier.html").read_text(encoding="utf-8")
    assert "Review failed: ValueError: boom" in html
    assert "No citations to verify" in html


def test_missing_span_is_flagged(dossier, paper_dir, tmp_path):
    out = _write(dossier, EvidenceStore(paper_id="01_Demo"), paper_dir, tmp_path)
    html = (out / "dossier.html").read_text(encoding="utf-8")
    assert "0% of citations verified" in html
    assert 'class="cite missing"' in html


def test_collection_summary(dossier, store, tmp_path):
    out = tmp_path / "outputs"
    second = dossier.model_copy(update={"paper_id": "02_Other", "title": "Other"})
    cohort = Span(id="paper.pdf#p1:L1-L2", kind=SpanKind.TEXT, file="paper.pdf", page=1,
                  text="Participants from the Framingham Offspring Study (dbGaP phs000007.v29.p10).")
    for paper_id in ("01_Demo", "02_Other"):
        (out / paper_id).mkdir(parents=True)
        s = EvidenceStore(paper_id=paper_id, spans=[*store.spans, cohort])
        (out / paper_id / "evidence.json").write_text(s.model_dump_json(), encoding="utf-8")
    summary = CollectionSummary(paper_ids=["01_Demo", "02_Other"], conflicting_findings=["None found."])
    write_collection(summary, [dossier, second], out)
    for ext in ("json", "md", "html"):
        assert (out / f"collection_summary.{ext}").is_file()
    data = json.loads((out / "collection_summary.json").read_text(encoding="utf-8"))
    assert "dbGaP: phs000007.v29.p10" in data["datasets_shared"]
    assert data["datasets_shared"]["Cohort: Framingham Offspring"] == ["01_Demo", "02_Other"]
    html = (out / "collection_summary.html").read_text(encoding="utf-8")
    assert 'href="01_Demo/dossier.html"' in html and not EXTERNAL.search(html)


def test_repro_attempt_without_script_renders(tmp_path):
    """Regression: a claim judged not reproducible has script_path == '' and must not crash."""
    from auditor.models import Dossier, EvidenceStore, Recommendation, ReproAttempt
    from auditor.report import write_dossier
    d = Dossier(paper_id="p", summary="s", claims=[], assessments=[],
                repro_attempts=[ReproAttempt(claim_id="C1", script_path="", ran=False, error="no data")],
                recommendation=Recommendation.MINOR, recommendation_confidence="low",
                recommendation_rationale="r")
    write_dossier(d, EvidenceStore(paper_id="p"), tmp_path, tmp_path / "out")
    assert "not reproducible" in (tmp_path / "out" / "dossier.md").read_text(encoding="utf-8")


def test_hostile_paper_text_cannot_inject_markup_or_links(dossier, store, paper_dir, tmp_path):
    """Paper text is untrusted: it must never become markup, script or an active link."""
    from auditor.models import Finding, Verdict
    from auditor.report.common import content_security_policy, safe_href
    payload = '<img src=x onerror=alert(1)><script>alert(2)</script>'
    hostile = dossier.model_copy(deep=True)
    hostile.title = payload
    hostile.claims[0].text = payload
    hostile.questions = [payload]
    hostile.data_code_check.append(Finding(finding_id="X1", source="repro", status=Verdict.VERIFIED,
                                           summary=payload, artifact="javascript:alert(3)"))
    html = (_write(hostile, store, paper_dir, tmp_path) / "dossier.html").read_text(encoding="utf-8")
    assert "<img src=x" not in html and "<script>alert" not in html
    assert "javascript:alert" not in html
    assert html.count("<script") == 2                      # the data block and our own script, nothing else
    script = html[html.rindex("<script>") + len("<script>"):html.rindex("</script>")]
    assert content_security_policy(script) in html         # the hash in the policy is the hash of that script
    assert "default-src 'none'" in html
    assert safe_href("repro/claim_C1.py") == "repro/claim_C1.py"
    assert safe_href("repro\\claim_C1.py") == "repro/claim_C1.py"
    assert safe_href("//evil.example/x") == "" and safe_href(" JavaScript:alert(1)") == ""
    assert safe_href("data:text/html,x") == ""


def test_accessibility_structure(dossier, store, paper_dir, tmp_path):
    html = (_write(dossier, store, paper_dir, tmp_path) / "dossier.html").read_text(encoding="utf-8")
    assert '<html lang="en">' in html and 'class="skip"' in html
    assert 'role="dialog" aria-modal="true" aria-labelledby="panel-title" inert' in html
    assert 'role="status"' in html and 'aria-pressed="true"' in html
    assert "prefers-reduced-motion" in html and "forced-colors" in html
    assert html.count("<h1") == 1 and '<th scope="col">' in html
    assert 'class="back" href="../collection_summary.html"' in html   # way back to the list of papers


def test_collection_links_survive_odd_folder_names_and_show_wall_clock_time(dossier, tmp_path):
    odd = dossier.model_copy(update={"paper_id": "Paper (final) v2"})
    write_collection(CollectionSummary(paper_ids=[odd.paper_id]), [odd], tmp_path, wall_seconds=30.0)
    markdown = (tmp_path / "collection_summary.md").read_text(encoding="utf-8")
    assert "(Paper%20%28final%29%20v2/dossier.md)" in markdown
    assert "30.0 s of wall-clock time" in markdown


def test_a_dossier_that_stands_alone_has_no_link_to_a_collection(dossier, store, paper_dir, tmp_path):
    write_dossier(dossier, store, paper_dir, tmp_path / "with")
    write_dossier(dossier, store, paper_dir, tmp_path / "alone", collection_href=None)
    assert "All papers</a>" in (tmp_path / "with" / "dossier.html").read_text(encoding="utf-8")
    assert "All papers</a>" not in (tmp_path / "alone" / "dossier.html").read_text(encoding="utf-8")
