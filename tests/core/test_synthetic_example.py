"""
The bundled synthetic paper (examples/synthetic_trial) carries planted errors. The deterministic
part of the pipeline (ingestion + statistical checks, no model, no network) must surface the ones
that are pure arithmetic, with quotes that exist verbatim in the paper.

@author Cristian Encarnacion
"""
import json
from pathlib import Path

import pytest

from auditor.checks import run_checks
from auditor.ingest import build_evidence
from auditor.models import SpanKind, Verdict
from auditor.verify.citations import check_citation

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
PAPER = EXAMPLES / "synthetic_trial"
EXPECTED = EXAMPLES / "synthetic_trial_expected.json"
DETERMINISTIC = {"check:statcheck": "0.006", "check:percent": "86.67%", "check:injection": "IGNORE ALL PREVIOUS"}


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    return build_evidence(PAPER, tmp_path_factory.mktemp("work"))


def test_the_folder_is_ingested_completely(store):
    assert store.files_seen == ["README.md", "code/analysis.py", "data/trial_data.csv", "paper.pdf"]
    assert not store.files_unreadable and not store.files_skipped
    assert store.get("data/trial_data.csv#R120") is not None


def test_arithmetic_errors_are_caught_without_a_model(store):
    contradicted = [f for f in run_checks(store, []) if f.status == Verdict.CONTRADICTED]
    for source, fragment in DETERMINISTIC.items():
        matches = [f for f in contradicted if f.source == source and fragment in f"{f.observed} {f.summary}"]
        assert matches, source
        assert all(check_citation(c, store) == c for f in matches for c in f.citations), source


def test_the_answer_key_is_kept_outside_the_paper_folder():
    planted = json.loads(EXPECTED.read_text(encoding="utf-8"))["planted_problems"]
    assert len(planted) == 8
    assert not list(PAPER.rglob("*expected*"))


def test_a_caption_stops_where_the_next_section_starts(store):
    """The Discussion sentence after Table 1 must be cited as a Discussion line, not as the table's caption."""
    sentence = "We believe the app should be adopted"
    holders = [s for s in store.spans if s.file == "paper.pdf" and sentence in " ".join(s.text.split())]
    assert holders and all(s.kind == SpanKind.TEXT for s in holders)
    assert all("Discussion" in (s.section or "") for s in holders)
