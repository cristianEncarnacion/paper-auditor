"""
CLI tests with a fake `review_paper`: no network, no API key.

@author Cristian Encarnacion
"""
import json
from pathlib import Path

import pytest

from auditor import cli, pipeline
from auditor.llm import FakeLLM
from auditor.models import Dossier


@pytest.fixture
def papers_root(tmp_path: Path) -> Path:
    root = tmp_path / "papers"
    for name in ("01_Good", "02_Broken"):
        (root / name).mkdir(parents=True)
        (root / name / "paper.pdf").write_bytes(b"%PDF-1.4\n")
    (root / "notes").mkdir()  # no pdf: not a paper
    return root


def test_find_papers(papers_root):
    assert [p.name for p in cli.find_papers(papers_root)] == ["01_Good", "02_Broken"]
    assert cli.find_papers(papers_root / "01_Good") == [papers_root / "01_Good"]


def test_run_continues_when_a_paper_fails(papers_root, tmp_path, monkeypatch, dossier):
    calls: list[str] = []

    def fake_review(paper_dir: Path, out_dir: Path, llm, paper_id=None) -> Dossier:
        calls.append(paper_dir.name)
        if paper_dir.name == "02_Broken":
            raise RuntimeError("pdf is corrupt")
        return dossier.model_copy(update={"paper_id": paper_dir.name})

    monkeypatch.setattr(cli, "build_llm", lambda no_cache: FakeLLM())
    monkeypatch.setattr(pipeline, "review_paper", fake_review)
    out = tmp_path / "outputs"
    assert cli.main(["run", str(papers_root), "--out", str(out), "--workers", "2"]) == 0

    assert sorted(calls) == ["01_Good", "02_Broken"]
    report = json.loads((out / "run_report.json").read_text(encoding="utf-8"))
    assert report["papers_ok"] == 1 and report["papers_failed"] == 1
    broken = next(p for p in report["papers"] if p["paper_id"] == "02_Broken")
    assert "pdf is corrupt" in broken["error"]
    for name in ("dossier.json", "dossier.md", "dossier.html"):
        assert (out / "02_Broken" / name).is_file()
    assert (out / "collection_summary.html").is_file()


def test_missing_api_key_message(papers_root, tmp_path, monkeypatch, capsys):
    def no_key(no_cache: bool):
        raise RuntimeError("Set ANTHROPIC_API_KEY (environment variable or a local .env file).")

    monkeypatch.setattr(cli, "build_llm", no_key)
    code = cli.main(["run", str(papers_root), "--out", str(tmp_path / "o")])
    assert code == cli.EXIT_NO_KEY
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_exit_code_tells_when_nothing_could_be_reviewed(papers_root, tmp_path, monkeypatch):
    def always_fails(paper_dir: Path, out_dir: Path, llm, paper_id=None) -> Dossier:
        raise pipeline.ModelUnavailableError("BadRequestError: credit balance is too low")

    monkeypatch.setattr(cli, "build_llm", lambda no_cache: FakeLLM())
    monkeypatch.setattr(pipeline, "review_paper", always_fails)
    out = tmp_path / "outputs"
    assert cli.main(["run", str(papers_root), "--out", str(out)]) == cli.EXIT_NOTHING_REVIEWED
    report = json.loads((out / "run_report.json").read_text(encoding="utf-8"))
    assert report["papers_ok"] == 0 and "credit balance" in report["papers"][0]["error"]
    assert "credit balance" in (out / "01_Good" / "dossier.md").read_text(encoding="utf-8")


def test_a_dossier_without_claims_is_reported_as_failed(papers_root, tmp_path, monkeypatch):
    def no_claims(paper_dir: Path, out_dir: Path, llm, paper_id=None) -> Dossier:
        return pipeline.failed_dossier(paper_dir, RuntimeError("placeholder")).model_copy(update={"summary": "s"})

    monkeypatch.setattr(cli, "build_llm", lambda no_cache: FakeLLM())
    monkeypatch.setattr(pipeline, "review_paper", no_claims)
    out = tmp_path / "outputs"
    assert cli.main(["run", str(papers_root), "--out", str(out)]) == cli.EXIT_NOTHING_REVIEWED
    report = json.loads((out / "run_report.json").read_text(encoding="utf-8"))
    assert {p["status"] for p in report["papers"]} == {"failed"} and "no claims" in report["papers"][0]["error"]


def test_papers_with_the_same_folder_name_keep_separate_results(tmp_path, monkeypatch, dossier):
    root = tmp_path / "papers"
    first, second = root / "lot_a" / "paper_01", root / "lot_b" / "paper_01"
    for folder in (first, second):
        folder.mkdir(parents=True)
        (folder / "paper.pdf").write_bytes(b"%PDF-1.4\n")
    assert cli.paper_ids([first, second], root) == {first: "lot_a__paper_01", second: "lot_b__paper_01"}
    assert cli.paper_ids([first], root) == {first: "paper_01"}

    def fake_review(paper_dir: Path, out_dir: Path, llm, paper_id=None):
        return dossier.model_copy(update={"paper_id": paper_id})

    monkeypatch.setattr(cli, "build_llm", lambda no_cache: FakeLLM())
    monkeypatch.setattr(pipeline, "review_paper", fake_review)
    out = tmp_path / "out"
    assert cli.main(["run", str(root), "--out", str(out)]) == cli.EXIT_OK
    report = json.loads((out / "run_report.json").read_text(encoding="utf-8"))
    assert [p["paper_id"] for p in report["papers"]] == ["lot_a__paper_01", "lot_b__paper_01"]
