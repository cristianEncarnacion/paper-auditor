"""
Ingestion of the file formats a paper folder can carry, on small files built in the test.
No network, no starter papers needed.

@author Cristian Encarnacion
"""
import gzip
import json
import pickle
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from auditor.constants import MAIN_PDF
from auditor.ingest import build_evidence, pick_main_document
from auditor.ingest.data import UNSAFE_REASON, data_suffix
from auditor.models import SpanKind

ROWS = "id,group,score\n1,app,71.5\n2,control,66.0\n3,app,80.25\n"


@pytest.fixture()
def folder(tmp_path: Path) -> Path:
    paper = tmp_path / "paper_folder"
    (paper / "data").mkdir(parents=True)
    (paper / "README.md").write_text("# A study of things\n\nDOI: 10.1234/abc.5678.\n", encoding="utf-8")
    return paper


def _ids(store, file: str) -> list[str]:
    return [s.id for s in store.spans if s.file == file]


def test_csv_rows_become_citable_cells(folder, tmp_path):
    (folder / "data" / "scores.csv").write_text(ROWS, encoding="utf-8")
    store = build_evidence(folder, tmp_path / "work")
    assert "data/scores.csv#R1" in _ids(store, "data/scores.csv")
    row = store.get("data/scores.csv#R3")
    assert row is not None and "80.25" in row.text and row.kind == SpanKind.DATA_CELL
    assert store.title == "A study of things" and store.doi == "10.1234/abc.5678"


def test_gzipped_and_tab_separated_tables_are_read(folder, tmp_path):
    with gzip.open(folder / "data" / "scores.csv.gz", "wt", encoding="utf-8") as handle:
        handle.write(ROWS)
    (folder / "data" / "scores.tsv").write_text(ROWS.replace(",", "\t"), encoding="utf-8")
    store = build_evidence(folder, tmp_path / "work")
    assert data_suffix(folder / "data" / "scores.csv.gz") == ".csv"
    assert any("66.0" in s.text for s in store.spans if s.file == "data/scores.csv.gz")
    assert any("66.0" in s.text for s in store.spans if s.file == "data/scores.tsv")
    assert not store.files_unreadable


def test_excel_stata_json_and_numpy_are_read(folder, tmp_path):
    frame = pd.DataFrame({"id": [1, 2, 3], "group": ["app", "control", "app"], "score": [71.5, 66.0, 80.25]})
    frame.to_excel(folder / "data" / "scores.xlsx", index=False)
    frame.to_stata(folder / "data" / "scores.dta", write_index=False)
    (folder / "data" / "scores.json").write_text(frame.to_json(orient="records"), encoding="utf-8")
    np.save(folder / "data" / "matrix.npy", np.array([[1.5, 2.5], [3.5, 4.5]]))
    store = build_evidence(folder, tmp_path / "work")
    assert not store.files_unreadable, store.notes
    for name in ("scores.xlsx", "scores.dta", "scores.json", "matrix.npy"):
        assert _ids(store, f"data/{name}"), name
    assert any("80.25" in s.text for s in store.spans if s.file == "data/scores.xlsx")
    assert any("4.5" in s.text for s in store.spans if s.file == "data/matrix.npy")


def test_pickles_are_never_opened_and_are_reported(folder, tmp_path):
    marker = tmp_path / "executed.txt"

    class Payload:
        def __reduce__(self):
            return (Path.write_text, (marker, "the pickle ran code"))

    (folder / "data" / "results.pickle").write_bytes(pickle.dumps(Payload()))
    store = build_evidence(folder, tmp_path / "work")
    assert not marker.exists()
    assert store.files_skipped == [f"data/results.pickle: {UNSAFE_REASON}"]
    assert not _ids(store, "data/results.pickle")


def test_numpy_object_arrays_are_refused_not_unpickled(folder, tmp_path):
    np.save(folder / "data" / "objects.npy", np.array([{"a": 1}], dtype=object), allow_pickle=True)
    store = build_evidence(folder, tmp_path / "work")
    assert "data/objects.npy" in store.files_unreadable
    assert any("objects.npy" in note for note in store.notes)


def test_zip_members_are_listed_but_not_extracted(folder, tmp_path):
    with zipfile.ZipFile(folder / "data" / "bundle.zip", "w") as archive:
        archive.writestr("inner/table.csv", ROWS)
    store = build_evidence(folder, tmp_path / "work")
    listing = " ".join(s.text for s in store.spans if s.file == "data/bundle.zip")
    assert "inner/table.csv" in listing
    assert not (tmp_path / "work" / "inner").exists()


def test_images_and_unknown_types_are_reported_as_skipped(folder, tmp_path):
    (folder / "figure1.png").write_bytes(b"\x89PNG\r\n")
    (folder / "data" / "model.h5").write_bytes(b"\x00\x01")
    store = build_evidence(folder, tmp_path / "work")
    skipped = " | ".join(store.files_skipped)
    assert "figure1.png" in skipped and "data/model.h5" in skipped
    assert sorted(store.files_seen) == ["README.md", "data/model.h5", "figure1.png"]


def test_a_corrupt_file_does_not_stop_the_review(folder, tmp_path):
    (folder / "data" / "broken.xlsx").write_bytes(b"this is not a spreadsheet")
    (folder / "data" / "scores.csv").write_text(ROWS, encoding="utf-8")
    store = build_evidence(folder, tmp_path / "work")
    assert store.files_unreadable == ["data/broken.xlsx"]
    assert _ids(store, "data/scores.csv")


def test_code_and_notebooks_become_line_spans(folder, tmp_path):
    (folder / "analysis.R").write_text("x <- read.csv('data/scores.csv')\nt.test(score ~ group, data = x)\n", encoding="utf-8")
    notebook = {"cells": [{"cell_type": "code", "source": ["import pandas as pd\n", "df = pd.read_csv('scores.csv')"]}]}
    (folder / "analysis.ipynb").write_text(json.dumps(notebook), encoding="utf-8")
    store = build_evidence(folder, tmp_path / "work")
    code = [s for s in store.spans if s.kind == SpanKind.CODE]
    assert {s.file for s in code} == {"analysis.R", "analysis.ipynb"}
    assert any("t.test" in s.text for s in code) and any("pd.read_csv" in s.text for s in code)


def test_main_document_falls_back_to_the_largest_top_level_pdf(tmp_path):
    folder = tmp_path / "no_paper_pdf"
    (folder / "supplements").mkdir(parents=True)
    (folder / "article.pdf").write_bytes(b"x" * 300)
    (folder / "cover_letter.pdf").write_bytes(b"x" * 20)
    (folder / "supplements" / "huge.pdf").write_bytes(b"x" * 900)
    assert pick_main_document(folder) == "article.pdf"
    (folder / MAIN_PDF).write_bytes(b"x")
    assert pick_main_document(folder) == MAIN_PDF
    assert pick_main_document(tmp_path / "missing") == MAIN_PDF
