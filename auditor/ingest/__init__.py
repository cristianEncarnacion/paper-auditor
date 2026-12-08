"""
Evidence ingestion: turns every file of a paper folder into citable spans.

    build_evidence(paper_dir, work_dir) -> EvidenceStore

Nothing here raises for a bad file: unreadable files are listed in `files_unreadable`
with the reason in `notes`, and the review continues with the rest.

@author Cristian Encarnacion
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from auditor.constants import MAIN_PDF, PDF_SUFFIX
from auditor.ingest.data import (
    DATA_EXTENSIONS,
    UNSAFE_EXTENSIONS,
    UNSAFE_REASON,
    data_suffix,
    ingest_data,
    ingest_delimited_text,
)
from auditor.ingest.pdf import ingest_pdf
from auditor.models import EvidenceStore, Span, SpanKind

logger = logging.getLogger(__name__)

README_NAME = "readme.md"
CODE_EXTENSIONS = {".py", ".r", ".ipynb", ".m", ".jl", ".sh", ".sql", ".do", ".sas", ".stan", ".rmd", ".qmd"}
DOC_EXTENSIONS = {".md", ".txt", ".rd", ".rst", ".tex", ".yml", ".yaml", ".toml", ".cfg", ".ini", ""}
TEXT_TABLE_EXTENSIONS = {".txt", ".dat"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".tif", ".tiff", ".svg", ".eps", ".bmp"}
CODE_LINES_PER_SPAN = 20
CODE_LINE_OVERLAP = 2
DOC_LINES_PER_SPAN = 6
MAX_TEXT_FILE_BYTES = 2_000_000
LARGE_TEXT_REASON = f"text file larger than {MAX_TEXT_FILE_BYTES // 1_000_000} MB that is not a table, not analysed"
SKIP_PARTS = {"__pycache__", ".git", ".ipynb_checkpoints"}
DOI_PATTERN = re.compile(r"\b10\.\d{4,9}/[^\s\)\]>\"']+")
TITLE_PATTERN = re.compile(r"^#\s+(.+)$", re.M)

__all__ = ["add_folder", "build_evidence"]


def _line_spans(rel: str, lines: list[str], kind: SpanKind, size: int, overlap: int) -> list[Span]:
    spans: list[Span] = []
    step = max(size - overlap, 1)
    for start in range(0, len(lines), step):
        chunk = lines[start:start + size]
        text = "\n".join(chunk).strip()
        if text:
            spans.append(Span(id=f"{rel}#L{start + 1}-L{start + len(chunk)}", kind=kind, file=rel,
                              line_start=start + 1, line_end=start + len(chunk), text=text))
        if start + size >= len(lines):
            break
    return spans


def _notebook_lines(path: Path) -> list[str]:
    nb = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    lines: list[str] = []
    for i, cell in enumerate(nb.get("cells", [])):
        if cell.get("cell_type") == "code":
            lines.append(f"# --- cell {i + 1} ---")
            src = cell.get("source", "")
            lines += (src if isinstance(src, list) else src.splitlines(True))
    return [line.rstrip("\n") for line in lines]


def _text_lines(path: Path) -> list[str]:
    if path.suffix.lower() == ".ipynb":
        return _notebook_lines(path)
    return path.read_text(encoding="utf-8", errors="replace").splitlines()


def pick_main_document(paper_dir: Path) -> str:
    """`paper.pdf` when present; otherwise the largest top-level PDF, then the largest PDF anywhere."""
    top = [p for p in paper_dir.glob("*") if p.is_file() and p.suffix.lower() == PDF_SUFFIX]
    named = next((p for p in sorted(top) if p.name.lower() == MAIN_PDF), None)   # "Paper.pdf" counts on Linux too
    if named:
        return named.name
    pool = top or [p for p in paper_dir.rglob("*") if p.is_file() and p.suffix.lower() == PDF_SUFFIX]
    if not pool:
        return MAIN_PDF
    return max(pool, key=lambda p: p.stat().st_size).relative_to(paper_dir).as_posix()


def _ingest_file(path: Path, rel: str, paper_dir: Path, work_dir: Path, store: EvidenceStore) -> None:
    suffix = data_suffix(path)
    if suffix == PDF_SUFFIX:
        spans, notes = ingest_pdf(path, rel, work_dir)
        store.spans += spans
        store.notes += notes
    elif suffix in UNSAFE_EXTENSIONS:
        store.files_skipped.append(f"{rel}: {UNSAFE_REASON}")
    elif suffix in DATA_EXTENSIONS:
        store.spans += ingest_data(path, rel)
    elif suffix in CODE_EXTENSIONS:
        store.spans += _line_spans(rel, _text_lines(path), SpanKind.CODE, CODE_LINES_PER_SPAN, CODE_LINE_OVERLAP)
    elif suffix in DOC_EXTENSIONS | TEXT_TABLE_EXTENSIONS:
        table = ingest_delimited_text(path, rel) if suffix in TEXT_TABLE_EXTENSIONS else []
        if not table and path.stat().st_size > MAX_TEXT_FILE_BYTES:   # a large table is read, large prose is not
            store.files_skipped.append(f"{rel}: {LARGE_TEXT_REASON}")
            return
        store.spans += table or _line_spans(rel, _text_lines(path), SpanKind.README, DOC_LINES_PER_SPAN, 0)
        if path.name.lower() == README_NAME and path.parent == paper_dir:
            text = path.read_text(encoding="utf-8", errors="replace")
            title = TITLE_PATTERN.search(text)
            doi = DOI_PATTERN.search(text)
            store.title = title.group(1).strip() if title else store.title
            store.doi = doi.group(0).rstrip(".,;") if doi else store.doi
    elif suffix in IMAGE_EXTENSIONS:
        store.files_skipped.append(f"{rel}: image file, not analysed (figures are read from the PDF pages)")
    else:
        store.files_skipped.append(f"{rel}: file type {suffix or '(no extension)'} is not analysed")


def _ingest_tree(root: Path, prefix: str, paper_dir: Path, work_dir: Path, store: EvidenceStore) -> None:
    """Every file under `root` becomes evidence, named `prefix` + its path below `root`."""
    # links are skipped (they may point outside the folder); the order is the same on Windows and Linux
    files = sorted((p for p in root.rglob("*") if p.is_file() and not p.is_symlink()),
                   key=lambda p: p.relative_to(root).as_posix())
    for path in files:
        rel = prefix + path.relative_to(root).as_posix()
        if SKIP_PARTS & set(path.parts) or path.name.startswith("."):
            continue
        store.files_seen.append(rel)
        try:
            _ingest_file(path, rel, paper_dir, work_dir, store)
        except Exception as exc:  # one bad file must not stop the review
            logger.warning("Could not read %s: %s", rel, exc)
            store.files_unreadable.append(rel)
            store.notes.append(f"{rel}: unreadable ({exc.__class__.__name__}: {exc}).")


def build_evidence(paper_dir: Path, work_dir: Path) -> EvidenceStore:
    paper_dir = Path(paper_dir)
    store = EvidenceStore(paper_id=paper_dir.name, main_document=pick_main_document(paper_dir))
    _ingest_tree(paper_dir, "", paper_dir, Path(work_dir), store)
    _dedupe(store)
    logger.info("Ingested %s: %d spans from %d files (%d skipped, %d unreadable)", store.paper_id,
                len(store.spans), len(store.files_seen), len(store.files_skipped), len(store.files_unreadable))
    return store


def add_folder(store: EvidenceStore, folder: Path, prefix: str, paper_dir: Path, work_dir: Path) -> int:
    """Adds the files of another folder (material downloaded for this paper) to the evidence, with
    `prefix` in front of their names. Returns how many spans were added."""
    before = len(store.spans)
    _ingest_tree(Path(folder), prefix, Path(paper_dir), Path(work_dir), store)
    _dedupe(store)
    return len(store.spans) - before


def _dedupe(store: EvidenceStore) -> None:
    seen: set[str] = set()
    unique: list[Span] = []
    for span in store.spans:
        if span.id in seen:
            continue
        seen.add(span.id)
        unique.append(span)
    store.spans = unique
