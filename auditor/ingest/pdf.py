"""
PDF ingestion: text lines per page (pypdfium2), figure/table captions, tables (pdfplumber) and
rendered images of pages that carry almost no text (scans, image-only corrections).

Span ids: <file>#p<page>:L<a>-L<b> (text), <file>#p<page>:T<n> (table),
          <file>#p<page>:CAP<n> (caption), <file>#p<page>:IMG (rendered page).

@author Cristian Encarnacion
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Optional

import pypdfium2 as pdfium

from auditor.constants import SECTION_JOIN
from auditor.models import Span, SpanKind
from auditor.pdfium_lock import PDFIUM_LOCK

logger = logging.getLogger(__name__)

LINES_PER_SPAN = 5
LINE_OVERLAP = 1
MIN_PAGE_CHARS = 200
RENDER_DPI = 150
POINTS_PER_INCH = 72
CAPTION_MAX_LINES = 12
TABLE_MIN_ROWS = 2
MAX_TABLE_CHARS = 6000
MAX_HEADING_CHARS = 60
SECTION_REFERENCES = "References"
SECTION_LEGENDS = "Figure and table legends"
HEADINGS = [
    ("Abstract", r"abstract|summary"),
    ("Introduction", r"introduction|background"),
    ("Methods", r"(materials and |patients and |subjects and )?methods?|study design|online methods|"
                r"star\W*methods|experimental (procedures|section)|method details|"
                r"(quantification and )?statistical analys[ei]s"),
    ("Results", r"results?"),
    ("Discussion", r"discussion"),
    ("Conclusions", r"conclusions?"),
    (SECTION_REFERENCES, r"references( and notes)?|bibliography|literature cited|works cited"),
    ("Acknowledgments", r"acknowledge?ments?"),
    ("Data availability", r"data availability|code availability|data and materials availability"),
    ("Supplementary", r"supplementary (information|materials?)|supporting information"),
]
HEADING_NUMBER = r"(?:\d+\.?\s*|[IVX]+\.?\s+)?"      # "3. Results", "IV. RESULTS"
_HEADING_RES = [(name, re.compile(rf"^\s*{HEADING_NUMBER}(?:{rx})\s*[.:]?\s*$", re.I)) for name, rx in HEADINGS]
_INLINE_HEADING = re.compile(r"^\s*(Abstract|Background|Methods|Results|Conclusions?|Discussion)\s*[:.—-]\s+\S", re.I)
CAPTION_RE = re.compile(r"^\s*(Fig(?:ure)?\.?|FIG(?:URE)?\.?|Extended Data Fig\.?|Table|TABLE|"
                        r"Supplementary (?:Fig\.?|Figure|Table)|"
                        r"Figura|Abbildung|Abb\.|Tabla|Tableau|Tabela|Tabelle|Tabella)"
                        r"\s*(S?\d+)\s*[.|:\u2014-]")  # caption = label + separator ("Fig. 1 |", "Table 2.")
# Some journals print the table label alone on its line and the title on the next one.
TABLE_LABEL_LINE = re.compile(r"^\s*(Table|TABLE|Tabla|Tableau|Tabela|Tabelle|Tabella)\s+(S?\d+)\s*$")
REFERENCE_LINE = re.compile(r"^\s*\d{1,3}\.\s+(?:[A-Z]\.\s?)*[A-Z][\w'’-]+|\b(?:19|20)\d{2};\d+|\bet\s*al\.")
SOFT_HYPHEN = "­"
TEXT_REPLACEMENTS = {"\r": "", SOFT_HYPHEN: "", "￾": "-", "\u0002": "-"}


def _clean(text: str) -> str:
    for old, new in TEXT_REPLACEMENTS.items():
        text = text.replace(old, new)
    return text


def _heading(line: str) -> Optional[str]:
    if len(line.strip()) > MAX_HEADING_CHARS:
        inline = _INLINE_HEADING.match(line)
        return inline.group(1).capitalize() if inline else None
    for name, rx in _HEADING_RES:
        if rx.match(line):
            return name
    inline = _INLINE_HEADING.match(line)
    return inline.group(1).capitalize() if inline else None


def _caption_label(line: str) -> Optional[str]:
    m = CAPTION_RE.match(line) or TABLE_LABEL_LINE.match(line)
    if not m:
        return None
    kind = m.group(1).lower()
    number = m.group(2)
    if "tab" in kind:   # Table, Tabla, Tableau, Tabela, Tabelle, Tabella
        return f"{'Supplementary ' if 'supp' in kind else ''}Table {number}"
    return f"{'Extended Data ' if 'extended' in kind else 'Supplementary ' if 'supp' in kind else ''}Figure {number}"


def _render(doc: pdfium.PdfDocument, index: int, target: Path) -> Optional[Path]:
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        image = doc[index].render(scale=RENDER_DPI / POINTS_PER_INCH).to_pil()
        image.save(target)
        return target
    except Exception as exc:  # rendering must never stop ingestion
        logger.warning("Could not render %s page %d: %s", target.name, index + 1, exc)
        return None


def _tables(path: Path, rel: str, pages_with_tables: set[int]) -> list[Span]:
    if not pages_with_tables:
        return []
    spans: list[Span] = []
    try:
        import pdfplumber
        with pdfplumber.open(str(path)) as pdf:
            for page_no in sorted(pages_with_tables):
                page = pdf.pages[page_no - 1]
                for t_index, table in enumerate(page.extract_tables() or [], start=1):
                    rows = [r for r in table if r and any(c and str(c).strip() for c in r)]
                    if len(rows) < TABLE_MIN_ROWS:
                        continue
                    tsv = "\n".join("\t".join(" ".join(str(c or "").split()) for c in r) for r in rows)
                    spans.append(Span(id=f"{rel}#p{page_no}:T{t_index}", kind=SpanKind.TABLE, file=rel,
                                      page=page_no, text=tsv[:MAX_TABLE_CHARS]))
    except Exception as exc:
        logger.warning("Table extraction failed for %s: %s", rel, exc)
    return spans


def _add_title(titles: list[str], label: str) -> None:
    if label not in titles:
        titles.append(label)


def _label_tables(tables: list[Span], labels: dict[int, list[str]]) -> None:
    """Gives each extracted table the title printed for it. On a page with several titles they are
    matched in order, and only when there are as many tables as titles: a table is never given a
    title that may belong to another one (it is then cited by page and position)."""
    by_page: dict[int, list[Span]] = {}
    for table in tables:
        by_page.setdefault(table.page or 0, []).append(table)
    for page, found in by_page.items():
        titles = labels.get(page, [])
        if len(titles) == 1:
            for table in found:        # one title: a table the extractor split in pieces is still that table
                table.label = titles[0]
        elif len(titles) == len(found):
            for table, title in zip(found, titles, strict=True):
                table.label = title


def ingest_pdf(path: Path, rel: str, work_dir: Path) -> tuple[list[Span], list[str]]:
    """Returns (spans, notes). Holds the PDFium lock while reading (pdfium is not thread-safe)."""
    with PDFIUM_LOCK:
        spans, notes, pages_with_tables, table_labels = _read_pdfium(path, rel, work_dir)
    tables = _tables(path, rel, pages_with_tables)
    _label_tables(tables, table_labels)
    spans.extend(tables)
    if not any(s.kind == SpanKind.TEXT for s in spans):
        notes.append(f"{rel}: no extractable text (image-only PDF); rendered pages for visual reading.")
    return spans, notes


def _read_pdfium(path: Path, rel: str, work_dir: Path) -> tuple[list[Span], list[str], set[int], dict[int, list[str]]]:
    notes: list[str] = []
    spans: list[Span] = []
    doc = pdfium.PdfDocument(str(path))
    section: Optional[str] = None
    pages_with_tables: set[int] = set()
    table_labels: dict[int, list[str]] = {}
    try:
        for index in range(len(doc)):
            page_no = index + 1
            raw = _clean(doc[index].get_textpage().get_text_range())
            lines = raw.split("\n")
            if len(raw.strip()) < MIN_PAGE_CHARS:
                png = _render(doc, index, work_dir / "pages" / f"{rel.replace('/', '_')}_p{page_no}.png")
                if png:
                    spans.append(Span(id=f"{rel}#p{page_no}:IMG", kind=SpanKind.PAGE_IMAGE, file=rel,
                                      page=page_no, section=section, text=str(png)))
            # per-line section tracking
            line_sections: list[Optional[str]] = []
            for line in lines:
                found = _heading(line)
                if found:
                    section = found
                elif section == SECTION_REFERENCES and _caption_label(line):
                    section = SECTION_LEGENDS  # legends and tables printed after the bibliography
                line_sections.append(section)
            # captions
            cap_index = 0
            for i, line in enumerate(lines):
                label = _caption_label(line)
                if not label:
                    continue
                cap_index += 1
                block = [line]
                for nxt in lines[i + 1:i + CAPTION_MAX_LINES]:
                    if not nxt.strip() or _caption_label(nxt) or _heading(nxt):
                        break
                    block.append(nxt)
                spans.append(Span(id=f"{rel}#p{page_no}:CAP{cap_index}", kind=SpanKind.FIGURE_CAPTION,
                                  file=rel, page=page_no, section=line_sections[i], label=label,
                                  line_start=i + 1, line_end=i + len(block), text="\n".join(block).strip()))
                if label.startswith(("Table", "Supplementary Table")):
                    pages_with_tables.add(page_no)
                    _add_title(table_labels.setdefault(page_no, []), label)
            # text spans
            step = LINES_PER_SPAN - LINE_OVERLAP
            for start in range(0, max(len(lines), 1), step):
                chunk = lines[start:start + LINES_PER_SPAN]
                text = "\n".join(chunk).strip()
                if not text:
                    continue
                sec = next((s for s in line_sections[start:start + LINES_PER_SPAN] if s), None)
                if sec == SECTION_REFERENCES and any(REFERENCE_LINE.search(c) for c in chunk) \
                        and not any(_caption_label(c) for c in chunk):
                    continue  # bibliography entries are not evidence
                last = next((s for s in reversed(line_sections[start:start + LINES_PER_SPAN]) if s), None)
                label = sec if last in (None, sec) else f"{sec}{SECTION_JOIN}{last}"   # block across two sections
                spans.append(Span(id=f"{rel}#p{page_no}:L{start + 1}-L{start + len(chunk)}",
                                  kind=SpanKind.TEXT, file=rel, page=page_no, section=label,
                                  line_start=start + 1, line_end=start + len(chunk), text=text))
                if start + LINES_PER_SPAN >= len(lines):
                    break
    finally:
        doc.close()
    return spans, notes, pages_with_tables, table_labels
