"""
Read-only questions about an EvidenceStore that several stages ask:
which file is the paper, which files are correction notices, which datasets and cohorts are named.

@author Cristian Encarnacion
"""
from __future__ import annotations

import re
import threading
from collections.abc import Iterable

from auditor.constants import FETCHED_SUBDIR, MAIN_PDF, PDF_SUFFIX
from auditor.models import EvidenceStore, Span, SpanKind

CORRECTION_FILE = re.compile(r"(?<![a-z])(?:corrections?|errat(?:um|a)|corrigend(?:um|a)|retraction)(?![a-z])", re.I)
CORRECTION_TEXT = re.compile(r"\b(?:correction|erratum|corrigendum)\b", re.I)
# "Bonferroni correction", "batch correction", "correction for multiple testing": methods, not notices.
METHOD_BEFORE = re.compile(r"(?:bonferroni|holm|šidák|sidak|multiple[- ](?:testing|comparisons?)|batch|bias|baseline|"
                           r"continuity|yates|background|attenuation|motion|error|fdr|welch|greenhouse[- ]geisser|"
                           r"small[- ]sample|drift|scatter|gamma|colou?r)\W+(?:\w+\W+)?$", re.I)
METHOD_AFTER = re.compile(r"\s+(?:for|of|factors?|methods?|procedures?|was applied|were applied)\b", re.I)
METHOD_LOOKBACK_CHARS = 40
CORRECTION_HEAD_SPANS = 3
# A notice is a document. A data file or a script named "batch_corrected.csv" is not one.
NOTICE_KINDS = frozenset({SpanKind.TEXT, SpanKind.TABLE, SpanKind.FIGURE_CAPTION, SpanKind.README})
FOLDER_README = "readme"
DATASET_PATTERNS: dict[str, re.Pattern[str]] = {
    "dbGaP": re.compile(r"\bphs\d{6}(?:\.v\d+\.p\d+)?", re.I),
    "GEO": re.compile(r"\bGS[EM]\d{3,}\b"),
    "SRA/ENA": re.compile(r"\b(?:SRP|PRJNA|PRJEB|ERP)\d{4,}\b"),
    "Synapse": re.compile(r"\bsyn\d{6,}\b"),
    "ArrayExpress": re.compile(r"\bE-[A-Z]{4}-\d+\b"),
    "Cohort": re.compile(r"\b(?:Framingham(?: Offspring)?|ROSMAP|Religious Orders Study|"
                         r"Rush Memory and Aging Project|TCGA|UK Biobank|ADNI|NHANES|Rotterdam Study|"
                         r"Nurses' Health Study|Women's Health Initiative)\b", re.I),
}


_SPANS_LOCK = threading.Lock()


def put_spans(store: EvidenceStore, spans: Iterable[Span]) -> None:
    """Adds evidence an analysis stage produced (a script output, a figure reading), replacing any
    earlier span with the same id. The stages run side by side on one store, so they add through here:
    two unguarded read-then-replace steps could lose each other's spans."""
    new = list(spans)
    ids = {s.id for s in new}
    with _SPANS_LOCK:
        store.spans = [s for s in store.spans if s.id not in ids] + new


def main_pdf(store: EvidenceStore) -> str:
    """The paper itself: `paper.pdf` when present, else what ingestion picked as the main document."""
    files = {s.file for s in store.spans if s.file.lower().endswith(PDF_SUFFIX)}
    if MAIN_PDF in files or not files:
        return MAIN_PDF
    if store.main_document in files:
        return store.main_document
    top_level = sorted(f for f in files if "/" not in f)
    return (top_level or sorted(files))[0]


def spans_by_file(store: EvidenceStore) -> dict[str, list[Span]]:
    by_file: dict[str, list[Span]] = {}
    for span in store.spans:
        by_file.setdefault(span.file, []).append(span)
    return by_file


def announces_correction(text: str) -> bool:
    """True when the text names a correction notice, not a statistical or image correction method."""
    for m in CORRECTION_TEXT.finditer(text):
        before = text[max(0, m.start() - METHOD_LOOKBACK_CHARS):m.start()]
        if not METHOD_BEFORE.search(before) and not METHOD_AFTER.match(text, m.end()):
            return True
    return False


def correction_files(store: EvidenceStore) -> list[str]:
    """Documents of the folder that are correction notices (by file name or by their opening text).
    The folder README only points to a notice, so it never counts as one; nor do data files, code
    or script outputs. Downloaded material never counts: only a notice supplied in the folder is used."""
    paper = main_pdf(store)
    found = []
    for name, spans in spans_by_file(store).items():
        base = name.rsplit("/", 1)[-1]
        document = [s for s in spans if s.kind in NOTICE_KINDS]
        downloaded = name.startswith(FETCHED_SUBDIR + "/")
        if name == paper or downloaded or base.lower().startswith(FOLDER_README) or not document:
            continue
        head = " ".join(s.text for s in document[:CORRECTION_HEAD_SPANS])
        if CORRECTION_FILE.search(base) or announces_correction(head):
            found.append(name)
    return found


def detect_datasets(store: EvidenceStore) -> list[str]:
    """Public datasets, accessions and named cohorts mentioned anywhere in the folder."""
    text = "\n".join(s.text for s in store.spans)
    found: set[str] = set()
    for source, pattern in DATASET_PATTERNS.items():
        found.update(f"{source}: {m.group(0)}" for m in pattern.finditer(text))
    return sorted(found)
