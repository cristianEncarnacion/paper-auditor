"""
Cited resources: what the paper names is found, downloaded within limits and added to the evidence.
The network is replaced by a table of canned answers.

@author Cristian Encarnacion
"""
import io
import json
import os
import sys
import zipfile
from pathlib import Path

import pytest

from auditor import cli, pipeline
from auditor.evidence import correction_files
from auditor.llm import FakeLLM
from auditor.models import Citation, EvidenceStore, Span, SpanKind
from auditor.report.common import CitationIndex
from auditor.reproduce.sandbox import run_script
from auditor.resources import ENV_FETCH, gather
from auditor.resources import downloader as obtain_module
from auditor.resources.downloader import DownloadRefused, http_get
from auditor.resources.finder import MAX_RESOURCES, REASON_ASSESSMENT, REASON_RESTRICTED, REASON_TOO_MANY, identify
from auditor.verify.citations import check_citation

NOTES = ("# Trial of an app\n\nThe authors' scripts and the trial data are in their repository: "
         "https://github.com/example-lab/app-trial. The processed table is archived at "
         "https://doi.org/10.5281/zenodo.424242 and participant-level records at dbGaP phs000123.v2.p1.")
PAPER = ("Data availability. Expression data were deposited in GEO under accession GSE12345. "
         "Dimensionality reduction used Multicore-TSNE (https://github.com/someone/Multicore-TSNE).")
REFERENCES = "12. Smith J. Tools for trials. https://github.com/smith/trial-tools (2019)."


def _span(span_id: str, text: str, kind: SpanKind = SpanKind.TEXT, file: str = "paper.pdf",
          section: str | None = None) -> Span:
    return Span(id=span_id, kind=kind, file=file, page=1, line_start=1, line_end=5, text=text, section=section)


def _store() -> EvidenceStore:
    return EvidenceStore(paper_id="demo", spans=[
        _span("paper.pdf#p1:L1-L5", PAPER, section="Methods"),
        _span("paper.pdf#p9:L1-L5", REFERENCES, section="References"),
        _span("README.md#L1-L6", NOTES, kind=SpanKind.README, file="README.md")])


def _zip(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, body in files.items():
            archive.writestr(name, body)
    return buffer.getvalue()


FILES = {"README.md": b"# App trial\nRun analysis.R on data/trial.csv\n",
         "analysis.R": b"d <- read.csv('data/trial.csv')\nt.test(score ~ group, d)\n",
         "data/trial.csv": b"group,score\napp,71\ncontrol,66\n"}
RAW = "https://raw.githubusercontent.com/example-lab/app-trial/HEAD/"
TREE = "https://api.github.com/repos/example-lab/app-trial/git/trees/HEAD?recursive=1"
ARCHIVE = "https://github.com/example-lab/app-trial/archive/HEAD.zip"
LISTING = {"tree": [{"path": name, "type": "blob", "size": len(body)} for name, body in FILES.items()]
           + [{"path": "figures/plot.png", "type": "blob", "size": 900}, {"path": "data", "type": "tree"},
              {"path": "data/raw_reads.csv", "type": "blob", "size": 10**10}]}
ANSWERS = {
    TREE: json.dumps(LISTING).encode(),
    **{RAW + name: body for name, body in FILES.items()},
    "https://zenodo.org/api/records/424242": json.dumps({"files": [
        {"key": "processed.csv", "size": 20, "links": {"self": "https://zenodo.org/api/records/424242/files/a/content"}},
        {"key": "huge.csv", "size": 10**10, "links": {"self": "https://zenodo.org/never"}}]}).encode(),
    "https://zenodo.org/api/records/424242/files/a/content": b"id,value\n1,2.5\n2,3.5\n",
}


@pytest.fixture()
def online(monkeypatch):
    """Downloads on, answered from ANSWERS; anything else is a server that does not answer."""
    asked: list[str] = []

    def fake_get(url: str, limit: int, timeout: float = 0.0) -> bytes:
        asked.append(url)
        if url not in ANSWERS:
            raise OSError("unreachable in tests")
        return ANSWERS[url]

    monkeypatch.setenv(ENV_FETCH, "1")
    monkeypatch.setattr(obtain_module, "http_get", fake_get)
    return asked


def test_what_the_paper_cites_is_found_where_it_cites_it():
    store = _store()
    found = {r.name: r for r in identify(store)}
    assert list(found) == ["github.com/example-lab/app-trial", "Zenodo record 424242", "dbGaP phs000123", "GEO GSE12345"]
    assert found["dbGaP phs000123"].host is None and found["dbGaP phs000123"].reason == REASON_RESTRICTED
    for resource in found.values():      # every one is cited with words that are in the folder
        assert check_citation(resource.citation, store) is not None


def test_a_tool_the_authors_used_and_a_reference_are_not_the_papers_material():
    names = [r.name for r in identify(_store())]
    assert not any("Multicore-TSNE" in n or "trial-tools" in n for n in names)


def test_cited_data_and_code_are_downloaded_and_become_evidence(tmp_path, online, monkeypatch):
    store = _store()
    listed = {r.name: r for r in gather(store, tmp_path / "paper", tmp_path / "out")}
    repository, record = listed["github.com/example-lab/app-trial"], listed["Zenodo record 424242"]
    assert repository.obtained and repository.files == [
        "fetched/github.com_example-lab_app-trial/README.md", "fetched/github.com_example-lab_app-trial/analysis.R",
        "fetched/github.com_example-lab_app-trial/data/trial.csv"]
    assert "2 other file(s) left out" in repository.detail          # the image and the file over the size limit
    assert not any("raw_reads" in url for url in online)
    assert record.obtained and record.files == ["fetched/Zenodo_record_424242/processed.csv"]
    assert "https://zenodo.org/never" not in online                   # the oversized file was never requested
    assert not listed["dbGaP phs000123"].obtained and not listed["GEO GSE12345"].obtained
    assert "did not arrive" in listed["GEO GSE12345"].detail
    row = store.get("fetched/github.com_example-lab_app-trial/data/trial.csv#R1")
    assert row is not None and row.kind == SpanKind.DATA_CELL and "score=71" in row.text
    code = [s for s in store.spans if s.file.endswith("analysis.R")]
    assert code and code[0].kind == SpanKind.CODE
    # the version of the code the paper points to is the one downloaded, not the latest
    asked = len(online)
    found = _found("Our analysis code is available at https://github.com/example-lab/app-trial/tree/v1.2.")
    resource = found["github.com/example-lab/app-trial"]
    assert resource.ref == "v1.2" and resource.url.endswith("/app-trial/tree/v1.2")
    assert _found("Our analysis code is available at github.com/example-lab/app-trial.")[resource.name].ref == ""
    versioned = {TREE.replace("HEAD", "v1.2"): json.dumps({"tree": [{"path": "old.R", "type": "blob", "size": 9}]}).encode(),
                 RAW.replace("HEAD", "v1.2") + "old.R": b"x <- 1.2\n"}
    monkeypatch.setattr(sys.modules[__name__], "ANSWERS", {**ANSWERS, **versioned})
    fetched, reason = obtain_module.obtain(resource, tmp_path / "fetched", obtain_module.Budget())
    assert not reason and fetched.files == ["old.R"]
    assert not any("HEAD" in url for url in online[asked:])


def test_nothing_is_downloaded_when_it_is_switched_off(tmp_path):
    listed = gather(_store(), tmp_path / "paper", tmp_path / "out")     # the default of the test suite: off
    assert listed and not any(r.obtained for r in listed)
    assert not (tmp_path / "out" / "fetched").exists()


def test_only_public_web_addresses_are_requested():
    for url in ("file:///etc/passwd", "http://localhost:8080/x.csv", "http://192.168.1.5/x.csv", "ftp://host/x.csv"):
        with pytest.raises(DownloadRefused):
            http_get(url, 10)


def test_a_citation_of_a_downloaded_file_links_into_the_dossier_folder(tmp_path, online):
    store = _store()
    gather(store, tmp_path / "paper", tmp_path / "out")
    index = CitationIndex(store=store, paper_dir=tmp_path / "paper", out_dir=tmp_path / "out")
    span_id = "fetched/github.com_example-lab_app-trial/data/trial.csv#R1"
    view = index.views[index.add(Citation(span_id=span_id, quote="score=71"))]
    assert view.href == "fetched/github.com_example-lab_app-trial/data/trial.csv" and view.verified


def test_a_reanalysis_script_can_read_the_downloaded_files(tmp_path, online):
    paper = tmp_path / "paper"
    paper.mkdir()
    (paper / "README.md").write_text(NOTES, encoding="utf-8")
    gather(_store(), paper, tmp_path / "out")
    script = tmp_path / "claim.py"
    script.write_text("import sys, pathlib\n"
                      "p = pathlib.Path(sys.argv[1]) / 'fetched/github.com_example-lab_app-trial/data/trial.csv'\n"
                      "print(p.read_text().splitlines()[1])\n", encoding="utf-8")
    result = run_script(script, paper, fetched=tmp_path / "out" / "fetched")
    assert result.exit_code == 0 and result.stdout.strip() == "app,71"


def test_the_dossier_lists_every_cited_resource(tmp_path, online, monkeypatch):
    paper = tmp_path / "01_demo"
    paper.mkdir()
    monkeypatch.setattr(pipeline, "build_evidence", lambda paper_dir, work_dir: _store())
    dossier = pipeline.review_paper(paper, tmp_path / "out", FakeLLM())
    assert [r.name for r in dossier.resources if r.obtained] == ["github.com/example-lab/app-trial",
                                                                 "Zenodo record 424242"]
    markdown = (tmp_path / "out" / "01_demo" / "dossier.md").read_text(encoding="utf-8")
    assert "### Data and code cited by the paper" in markdown and "dbGaP phs000123" in markdown
    assert "controlled access" in markdown and "cited at [" in markdown
    html = (tmp_path / "out" / "01_demo" / "dossier.html").read_text(encoding="utf-8")
    assert "Data and code cited by the paper" in html and "Zenodo record 424242" in html


def test_the_command_line_can_switch_downloads_off(tmp_path, monkeypatch):
    paper = tmp_path / "p"
    paper.mkdir()
    (paper / "paper.pdf").write_bytes(b"%PDF-1.4\n")
    monkeypatch.setenv(ENV_FETCH, "1")
    assert cli.main(["run", str(paper), "--only-ingest", "--no-fetch", "--out", str(tmp_path / "o")]) == cli.EXIT_OK
    assert os.environ[ENV_FETCH] == "0"
    assert Path(tmp_path / "o" / "p" / "evidence.json").is_file()


def test_without_a_file_listing_the_archive_is_used_and_cannot_write_outside_its_folder(tmp_path, online, monkeypatch):
    archive = _zip({"app-trial-main/analysis.R": FILES["analysis.R"], "app-trial-main/data/trial.csv": FILES["data/trial.csv"],
                    "app-trial-main/../../escape.csv": b"x\n1\n", "app-trial-main/plot.png": b"not kept"})
    answers = {k: v for k, v in ANSWERS.items() if k != TREE} | {ARCHIVE: archive}
    monkeypatch.setattr(sys.modules[__name__], "ANSWERS", answers)
    listed = {r.name: r for r in gather(_store(), tmp_path / "paper", tmp_path / "out")}
    repository = listed["github.com/example-lab/app-trial"]
    assert ARCHIVE in online and repository.obtained
    assert sorted(Path(f).name for f in repository.files) == ["analysis.R", "trial.csv"]
    assert not list(tmp_path.rglob("escape.csv"))


# ------------------------------------------------------------------ what is not the paper's own material
def _found(text: str, section: str | None = "Discussion") -> dict:
    store = EvidenceStore(paper_id="demo", spans=[_span("paper.pdf#p1:L1-L9", text, section=section)])
    return {r.name: r for r in identify(store)}


def test_a_reference_list_that_starts_inside_a_block_is_not_searched():
    text = ("Our findings agree with earlier work.\nReferences\n1. Doe J (2022). https://doi.org/10.5281/zenodo.999999\n"
            "2. Roe K (2021). GSE88888.")
    assert _found(text, section="Discussion / References") == {}
    assert _found(text.replace("References", "Works Cited"), section="Discussion") == {}
    assert _found("12. Roe K. Data: https://doi.org/10.5281/zenodo.999999", section="Discussion / References") == {}


def test_what_is_cited_as_an_assessment_of_the_paper_is_listed_and_never_downloaded(tmp_path, online):
    text = ("A replication by another team is at https://example.org/replication.csv. "
            "The correction is at 10.5281/zenodo.12345. Our data were deposited at 10.5281/zenodo.424242.")
    store = EvidenceStore(paper_id="demo", spans=[_span("paper.pdf#p1:L1-L9", text, section="Discussion")])
    listed = {r.name: r for r in gather(store, tmp_path / "paper", tmp_path / "out")}
    assert not listed["https://example.org/replication.csv"].obtained
    assert REASON_ASSESSMENT in listed["https://example.org/replication.csv"].detail
    assert not listed["Zenodo record 12345"].obtained and REASON_ASSESSMENT in listed["Zenodo record 12345"].detail
    assert listed["Zenodo record 424242"].obtained
    assert not any("replication" in url or "12345" in url for url in online)     # never requested
    # what the link is can be said in the sentence before it
    text = ("An independent replication was carried out by another laboratory. Their data are available at "
            "https://example.org/results.csv. Our own data are available at https://example.org/trial.csv.")
    store = EvidenceStore(paper_id="demo", spans=[_span("paper.pdf#p1:L1-L9", text, section="Discussion")])
    listed = {r.name: r for r in gather(store, tmp_path / "paper", tmp_path / "out2")}
    assert REASON_ASSESSMENT in listed["https://example.org/results.csv"].detail
    assert "https://example.org/results.csv" not in online and "https://example.org/trial.csv" in online
    text = "An independent replication assessed this paper. Replication data are available at https://example.org/r.csv."
    store = EvidenceStore(paper_id="demo", spans=[_span("paper.pdf#p1:L1-L9", text, section="Discussion")])
    (only,) = gather(store, tmp_path / "paper", tmp_path / "out3")
    assert not only.obtained and REASON_ASSESSMENT in only.detail and "https://example.org/r.csv" not in online


def test_a_package_that_is_merely_available_is_a_tool_not_the_papers_code():
    assert _found("We used the available package github.com/lab/tool for alignment.") == {}
    assert "github.com/lab/study" in _found("Our analysis code is available at github.com/lab/study.")


def test_a_link_broken_at_a_line_end_is_still_found():
    found = _found("All data and code are deposited at https://doi.org/10.5281/zenodo.\n123456 and "
                   "https://github.com/example-lab/\nmy-repo.")
    assert set(found) == {"Zenodo record 123456", "github.com/example-lab/my-repo"}


def test_a_data_link_keeps_its_query_and_is_not_cut_inside_another_file_name():
    found = _found("Tables are at https://example.org/a.csv?version=2 and the page https://example.org/data.csv.html.")
    assert list(found) == ["https://example.org/a.csv?version=2"]


def test_files_that_are_assessments_or_housekeeping_are_not_kept():
    kept = obtain_module._kept
    assert kept("analysis.R") and kept("data/trial.csv") and kept("README") and kept("batch_correction.py")
    assert not any(kept(name) for name in ("LICENSE", "peer_review.txt", "correction.md", "CHANGELOG.md", "erratum.txt"))


# ------------------------------------------------------------------ where a download may go and come from
def test_a_file_name_cannot_leave_the_folder_on_windows_either():
    safe = obtain_module._safe_relative
    assert safe("data/trial.csv") is not None
    for name in ("../x.csv", "/etc/x.csv", "C:\\x.csv", "dir/C:outside.csv", "x/CON.csv", "x/nul", "a/b./c.csv"):
        assert safe(name) is None, name


def test_a_name_that_resolves_to_a_private_address_is_refused(monkeypatch):
    def resolves_to(address):
        return lambda host, port, *args, **kwargs: [(2, 1, 6, "", (address, 0))]

    monkeypatch.setattr(obtain_module.socket, "getaddrinfo", resolves_to("127.0.0.1"))
    for url in ("http://127.0.0.1.nip.io/secret.csv", "http://localhost./x.csv", "http://127.1/x.csv"):
        with pytest.raises(DownloadRefused):
            obtain_module._public_http(url)
    monkeypatch.setattr(obtain_module.socket, "getaddrinfo", resolves_to("140.82.112.3"))
    obtain_module._public_http("https://github.com/a/b")          # a public address passes


def test_a_redirection_to_a_private_address_is_refused():
    handler = obtain_module._CheckedRedirects()
    with pytest.raises(DownloadRefused):
        handler.redirect_request(None, None, 302, "Found", {}, "http://localhost:8000/secret.csv")


def test_a_link_that_answers_with_a_web_page_is_not_kept_as_data(tmp_path, online, monkeypatch):
    url = "https://example.org/table.csv"
    monkeypatch.setattr(sys.modules[__name__], "ANSWERS", {url: b"<!DOCTYPE html><html><body>Article</body></html>"})
    store = EvidenceStore(paper_id="demo", spans=[_span("paper.pdf#p1:L1-L5", f"The table is at {url} for readers.")])
    listed = gather(store, tmp_path / "paper", tmp_path / "out")
    assert not listed[0].obtained and "web page" in listed[0].detail
    assert not (tmp_path / "out" / "fetched").exists()


def test_what_an_earlier_run_downloaded_is_not_evidence_of_this_run(tmp_path):
    stale = tmp_path / "out" / "fetched" / "old" / "data.csv"
    stale.parent.mkdir(parents=True)
    stale.write_text("a,b\n1,2\n", encoding="utf-8")
    store = _store()
    gather(store, tmp_path / "paper", tmp_path / "out")           # downloads are off in the test suite
    assert not stale.exists() and not any(s.file.startswith("fetched/") for s in store.spans)


def test_resources_past_the_limit_are_listed_not_dropped(tmp_path, online):
    text = " ".join(f"Data set {i} was deposited at 10.5281/zenodo.{700000 + i}." for i in range(MAX_RESOURCES + 2))
    store = EvidenceStore(paper_id="demo", spans=[_span("paper.pdf#p1:L1-L40", text)])
    listed = gather(store, tmp_path / "paper", tmp_path / "out")
    assert len(listed) == MAX_RESOURCES + 2
    assert [r.detail for r in listed[-2:]] == [REASON_TOO_MANY] * 2


def test_a_downloaded_file_is_never_a_correction_notice():
    store = EvidenceStore(paper_id="demo", spans=[
        _span("paper.pdf#p1:L1-L5", "Body of the paper."),
        _span("fetched/github.com_a_b/errata.txt#L1-L2", "Erratum: Figure 1 was replotted.", kind=SpanKind.README,
              file="fetched/github.com_a_b/errata.txt"),
        _span("supplements/correction.txt#L1-L2", "Correction: the axis of Figure 1 was mislabelled.",
              kind=SpanKind.README, file="supplements/correction.txt")])
    assert correction_files(store) == ["supplements/correction.txt"]
