"""
Ingestion tests on the real starter papers (skipped when the papers are not present).

@author Cristian Encarnacion
"""
import re
from pathlib import Path

import pypdfium2 as pdfium
import pytest

from auditor.ingest import build_evidence
from auditor.models import SpanKind

ROOT = Path(__file__).resolve().parents[2] / "papers" / "AI_Robotix_Hackathon_Papers"
PAPERS = sorted(p for p in ROOT.glob("0*") if p.is_dir()) if ROOT.exists() else []
ID_FORMAT = re.compile(r"^[^#]+#(p\d+:(L\d+-L\d+|T\d+|CAP\d+|IMG)|ALL|R\d+|L\d+-L\d+|[^!]+(!.+)?)$")
needs_papers = pytest.mark.skipif(not PAPERS, reason="starter papers not available")


@pytest.fixture(scope="module")
def stores(tmp_path_factory):
    work = tmp_path_factory.mktemp("work")
    return {p.name: (p, build_evidence(p, work / p.name)) for p in PAPERS}


@needs_papers
def test_every_paper_has_unique_well_formed_ids(stores):
    for name, (_, store) in stores.items():
        ids = [s.id for s in store.spans]
        assert ids and len(ids) == len(set(ids)), name
        assert all(ID_FORMAT.match(i) for i in ids), [i for i in ids if not ID_FORMAT.match(i)][:3]
        assert not store.files_unreadable, store.notes


@needs_papers
def test_text_spans_are_verbatim_page_text(stores):
    for paper_dir, store in stores.values():
        doc = pdfium.PdfDocument(str(paper_dir / "paper.pdf"))
        pages = {i + 1: doc[i].get_textpage().get_text_range().replace("\r", "") for i in range(len(doc))}
        texts = [s for s in store.spans if s.kind == SpanKind.TEXT and s.file == "paper.pdf"]
        for span in texts[:: max(1, len(texts) // 7)]:
            first_line = span.text.split("\n")[0].replace("­", "")
            assert first_line.strip()[:40] in pages[span.page].replace("­", ""), span.id


@needs_papers
def test_meigs_data_cell_and_captions(stores):
    _, store = stores["01_Meigs_2008_Type_2_Diabetes"]
    cells = [s for s in store.spans if s.kind == SpanKind.DATA_CELL and "table_3" in s.file]
    assert any("0.534" in s.text for s in cells)
    labels = {s.label for s in store.spans if s.kind == SpanKind.FIGURE_CAPTION}
    assert {"Figure 1", "Table 3"} <= labels
    assert store.doi == "10.1056/NEJMoa0804742"


@needs_papers
def test_excel_xls_and_r_data_are_read(stores):
    _, mathys = stores["05_Mathys_2019_Alzheimers_Single_Cell"]
    assert any(s.file.endswith(".xls") and s.kind == SpanKind.DATA_TABLE for s in mathys.spans)
    assert any(s.file.endswith(".xlsx") and s.kind == SpanKind.DATA_TABLE for s in mathys.spans)
    _, parsons = stores["04_Parsons_2008_Glioblastoma"]
    rda = [s for s in parsons.spans if s.file.endswith(".rda")]
    assert any("GeneAlterGBM" in s.id for s in rda)


@needs_papers
def test_bibliography_is_excluded(stores):
    _, store = stores["01_Meigs_2008_Type_2_Diabetes"]
    assert not any("Diabetes Care 1998;21:1414" in s.text for s in store.spans if s.kind == SpanKind.TEXT)


def test_bad_file_does_not_stop_ingestion(tmp_path):
    paper = tmp_path / "p"
    (paper / "data").mkdir(parents=True)
    (paper / "data" / "broken.xlsx").write_bytes(b"not an excel file")
    (paper / "README.md").write_text("# Title\nDOI 10.1234/abc.5\n")
    store = build_evidence(paper, tmp_path / "w")
    assert store.files_unreadable == ["data/broken.xlsx"]
    assert store.title == "Title" and store.doi == "10.1234/abc.5"


def test_table_captions_in_other_languages_are_recognised():
    from auditor.ingest.pdf import _caption_label
    assert _caption_label("Tabla 1. Ventas por trimestre") == "Table 1"
    assert _caption_label("Tableau 2: Résultats") == "Table 2"
    assert _caption_label("Figura 3. Curvas de supervivencia") == "Figure 3"
    assert _caption_label("Table 1 shows the baseline characteristics") is None      # a sentence, not a caption
