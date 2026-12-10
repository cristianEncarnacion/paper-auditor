"""
Helpers shared by the Markdown, HTML and collection renderers.

Turns raw span ids into human-readable citations, builds links to the source files
(`paper.pdf#page=N`), locates the quote inside the span text for highlighting, truncates the
summary to the competition limit and counts verdicts.

@author Cristian Encarnacion
"""
from __future__ import annotations

import base64
import hashlib
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from urllib.parse import quote as url_quote

from auditor.constants import (
    FETCHED_SUBDIR,
    LABEL_TRANSCRIBED,
    PDF_SUFFIX,
    PIPELINE_STAGES,
    SCRIPT_LOG_SUFFIX,
    SCRIPT_OUTPUT,
    SCRIPT_SUFFIX,
)
from auditor.models import Citation, Dossier, EvidenceStore, Span, SpanKind, Verdict

logger = logging.getLogger(__name__)

# Section titles, in the exact order required by the competition.
SECTION_TITLES: list[str] = [
    "Summary",
    "Main claims",
    "Evidence check",
    "Data and code check",
    "Reporting gaps",
    "Questions for the authors",
    "Recommendation",
    "Run details",
]
SECTION_ANCHORS: list[str] = ["summary", "claims", "evidence", "data-code", "gaps", "questions",
                              "recommendation", "run"]
ALLOWED_VERDICTS: list[str] = [v.value for v in Verdict]
VERDICT_CSS = {Verdict.VERIFIED.value: "v-ok", Verdict.CONTRADICTED.value: "v-bad",
               Verdict.CANNOT_BE_ASSESSED.value: "v-na"}
MAX_SUMMARY_WORDS = 150
ELLIPSIS = "…"
EN_DASH = "–"
URL_SAFE_CHARS = "/:._-~"
MAX_PANEL_CHARS = 12000           # span text shown around the quote in the HTML panel
NO_ASSESSMENT_RATIONALE = "No assessment was produced for this claim."
NOTE_FIGURE_READING = "read from the figure image by the auditor"   # not a quote of the paper's text

_PDF_LINES = re.compile(r"^p(\d+):L(\d+)-L(\d+)$")
_PDF_TABLE = re.compile(r"^p(\d+):T(\d+)$")
_PDF_FIG = re.compile(r"^p(\d+):(?:FIG|CAP|IMG)\d*$")   # a figure reading, a caption, a page image
_ROW = re.compile(r"^R(\d+)(?::(.+))?$")
_SHEET = re.compile(r"^(.+)!([A-Z]+\d+)(?::([A-Z]+\d+))?$")
_LINES = re.compile(r"^L(\d+)(?:-L(\d+))?$")
_COMPUTED = "OUT"
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


# --------------------------------------------------------------------------- summary
def truncate_summary(text: str, limit: int = MAX_SUMMARY_WORDS) -> str:
    """Keep whole sentences up to `limit` words; hard-cut only if the first sentence is too long."""
    text = " ".join((text or "").split())
    if len(text.split()) <= limit:
        return text
    kept: list[str] = []
    count = 0
    for sentence in _SENTENCE_END.split(text):
        words = len(sentence.split())
        if count + words > limit:
            break
        kept.append(sentence)
        count += words
    result = " ".join(kept) if kept else " ".join(text.split()[:limit]) + ELLIPSIS
    logger.warning("Summary had %d words; truncated to %d (limit %d)",
                   len(text.split()), len(result.split()), limit)
    return result


# --------------------------------------------------------------------------- citations
def _lines(start: Optional[int], end: Optional[int]) -> Optional[str]:
    if start is None:
        return None
    if end is None or end == start:
        return f"line {start}"
    return f"lines {start}{EN_DASH}{end}"


def split_span_id(span_id: str) -> tuple[str, str]:
    file, _, fragment = span_id.partition("#")
    return file, fragment


def citation_label(span_id: str, span: Optional[Span]) -> str:
    """`paper.pdf#p3:L12-L15` -> `[paper.pdf, p. 3, Results, lines 12–15]`.

    Text that is not printed in the file is labelled as such: what the auditor read from a figure
    image, and the transcription of a scanned page."""
    file, fragment = split_span_id(span_id)
    file = span.file if span else file
    parts: list[str] = [file]
    page = span.page if span else None
    m_lines, m_table, m_fig = _PDF_LINES.match(fragment), _PDF_TABLE.match(fragment), _PDF_FIG.match(fragment)
    for match in (m_lines, m_table, m_fig):
        if match and page is None:
            page = int(match.group(1))
    if page is not None:
        parts.append(f"p. {page}")
    if span and span.section and file.lower().endswith(PDF_SUFFIX):
        parts.append(span.section)

    detail: Optional[str] = None
    if m_lines:
        detail = _lines(span.line_start if span and span.line_start else int(m_lines.group(2)),
                        span.line_end if span and span.line_end else int(m_lines.group(3)))
    elif m_table:
        detail = (span.label if span and span.label else f"table {m_table.group(2)}")
    elif m_fig:
        detail = (span.label if span and span.label else "figure captions")
    elif (m_row := _ROW.match(fragment)):
        detail = f"row {m_row.group(1)}" + (f", column {m_row.group(2)}" if m_row.group(2) else "")
    elif (m_sheet := _SHEET.match(fragment)):
        cell = (f"cells {m_sheet.group(2)}:{m_sheet.group(3)}" if m_sheet.group(3)
                else f"cell {m_sheet.group(2)}")
        detail = f"sheet {m_sheet.group(1)}, {cell}"
    elif (m_code := _LINES.match(fragment)):
        end = m_code.group(2)
        detail = _lines(int(m_code.group(1)), int(end) if end else None)
    elif fragment == _COMPUTED:
        detail = "reproduction output"
    elif fragment:
        detail = span.label if span and span.label else f"object {fragment}"
    if detail:
        parts.append(detail)
    if span and span.kind == SpanKind.PAGE_IMAGE:
        parts.append(NOTE_FIGURE_READING)
    elif span and span.label == LABEL_TRANSCRIBED and m_lines:
        parts.append(LABEL_TRANSCRIBED)
    return "[" + ", ".join(parts) + "]"


def file_href(file: str, page: Optional[int], paper_dir: Optional[Path], out_dir: Path,
              computed: bool = False) -> str:
    """Link from the dossier folder to the cited file, relative when possible."""
    if computed or paper_dir is None:
        rel = file.replace("\\", "/")
    else:
        target = (Path(paper_dir) / file)
        try:
            rel = os.path.relpath(target, out_dir).replace("\\", "/")
        except ValueError:  # different drive on Windows
            return target.resolve().as_uri() + (f"#page={page}" if page else "")
    href = url_quote(rel, safe=URL_SAFE_CHARS)
    if page and file.lower().endswith(PDF_SUFFIX):
        href += f"#page={page}"
    return href


_SCHEME = re.compile(r"^\s*[a-zA-Z][a-zA-Z0-9+.\-]*:")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
CSP_BASE = ("default-src 'none'; style-src 'unsafe-inline'; font-src data:; img-src data:; "
            "base-uri 'none'; form-action 'none'")


def safe_href(value: Optional[str]) -> str:
    """Only relative paths (or file: URIs built by us) may become links; anything else is dropped."""
    href = _CONTROL.sub("", str(value or "")).strip().replace("\\", "/")
    if not href or href.startswith("//"):
        return ""
    if _SCHEME.match(href) and not href.lower().startswith("file:"):
        return ""
    return href


def content_security_policy(script: Optional[str] = None) -> str:
    """CSP for a self-contained page: nothing is fetched and only our own inline script may run."""
    if script is None:
        return CSP_BASE + "; script-src 'none'"
    digest = base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode("ascii")
    return CSP_BASE + f"; script-src 'sha256-{digest}'"


def locate_quote(text: str, quote: str) -> Optional[tuple[int, int]]:
    """(start, end) of `quote` in `text`: exact, then case/whitespace/hyphen-break insensitive."""
    if not quote or not text:
        return None
    pos = text.find(quote)
    if pos >= 0:
        return pos, pos + len(quote)
    tokens = [re.escape(t) for t in re.split(r"\s+", quote.strip()) if t]
    if not tokens:
        return None
    gap = r"(?:\s+|-\s*\n\s*)"
    try:
        match = re.search(gap.join(tokens), text, flags=re.IGNORECASE)
    except re.error:
        return None
    return (match.start(), match.end()) if match else None


@dataclass
class CitationView:
    """Everything a renderer needs to show one citation."""

    span_id: str
    label: str
    quote: str
    href: str
    page: Optional[int]
    kind: str
    span_found: bool
    before: str = ""
    match: str = ""
    after: str = ""

    @property
    def verified(self) -> bool:
        return self.span_found and bool(self.match)


@dataclass
class CitationIndex:
    """Builds and remembers every citation rendered in one dossier."""

    store: EvidenceStore
    paper_dir: Optional[Path]
    out_dir: Path
    views: list[CitationView] = field(default_factory=list)

    def add(self, citation: Citation) -> int:
        span = self.store.get(citation.span_id)
        file, fragment = split_span_id(citation.span_id)
        # script outputs and downloaded resources live in the dossier folder, not in the paper folder
        computed = bool(span and span.kind == SpanKind.COMPUTED) or file.startswith(FETCHED_SUBDIR + "/")
        page = span.page if span else None
        if page is None:
            m = _PDF_LINES.match(fragment) or _PDF_TABLE.match(fragment) or _PDF_FIG.match(fragment)
            page = int(m.group(1)) if m else None
        target = span.file if span else file
        if fragment == SCRIPT_OUTPUT and target.endswith(SCRIPT_SUFFIX):
            # what a script printed is kept in its log: the link opens the file that holds the quoted text
            target = target[:-len(SCRIPT_SUFFIX)] + SCRIPT_LOG_SUFFIX
        view = CitationView(span_id=citation.span_id, label=citation_label(citation.span_id, span),
                            quote=citation.quote, page=page,
                            href=file_href(target, page, self.paper_dir, self.out_dir, computed),
                            kind=span.kind.value if span else "missing", span_found=span is not None)
        if span:
            where = locate_quote(span.text, citation.quote)
            if where:
                start, end = where
                lo = max(0, start - MAX_PANEL_CHARS // 2)
                hi = min(len(span.text), end + MAX_PANEL_CHARS // 2)
                view.before = (ELLIPSIS if lo > 0 else "") + span.text[lo:start]
                view.match = span.text[start:end]
                view.after = span.text[end:hi] + (ELLIPSIS if hi < len(span.text) else "")
            else:
                view.before = span.text[:MAX_PANEL_CHARS]
        self.views.append(view)
        return len(self.views) - 1

    @property
    def verified_count(self) -> int:
        return sum(1 for v in self.views if v.verified)


# --------------------------------------------------------------------------- verdicts
def assessment_by_claim(dossier: Dossier) -> dict[str, tuple[str, str, float, list[Citation], list[str]]]:
    """claim_id -> (verdict, rationale, confidence, citations, finding_ids); missing -> Cannot be assessed."""
    found = {a.claim_id: (a.verdict.value, a.rationale, a.confidence, a.citations, a.finding_ids)
             for a in dossier.assessments}
    for claim in dossier.claims:
        found.setdefault(claim.claim_id, (Verdict.CANNOT_BE_ASSESSED.value, NO_ASSESSMENT_RATIONALE,
                                          0.0, [], []))
    return found


def verdict_counts(dossier: Dossier) -> dict[str, int]:
    by_claim = assessment_by_claim(dossier)
    counts = dict.fromkeys(ALLOWED_VERDICTS, 0)
    for claim in dossier.claims:
        counts[by_claim[claim.claim_id][0]] += 1
    return counts


def counter_text(dossier: Dossier) -> str:
    c = verdict_counts(dossier)
    return (f"{len(dossier.claims)} claims · {c[Verdict.VERIFIED.value]} verified · "
            f"{c[Verdict.CONTRADICTED.value]} contradicted · "
            f"{c[Verdict.CANNOT_BE_ASSESSED.value]} cannot be assessed")


def integrity_text(verified: int, total: int) -> str:
    if total == 0:
        return "No citations to verify"
    pct = round(100 * verified / total)
    return f"{pct}% of citations verified against source ({verified}/{total})"


def fmt_seconds(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f} s"
    minutes, sec = divmod(int(round(seconds)), 60)  # round first: never "10 min 60 s"
    return f"{minutes} min {sec} s"


NO_VALUE = "—"
MIN_STAGE_SECONDS = 0.05


def fmt_usd(value: float) -> str:
    return f"${value:.2f}" if value >= 0.1 else f"${value:.4f}"


def stage_text(stage_seconds: dict[str, float], stage_cost_usd: Optional[dict[str, float]] = None) -> str:
    """'claims 12.4 s ($0.21); verdicts 8.6 s ($0.40); ...' for the stages that took measurable time."""
    costs = stage_cost_usd or {}
    parts = []
    for stage in PIPELINE_STAGES:
        if stage_seconds.get(stage, 0.0) < MIN_STAGE_SECONDS:
            continue
        cost = f" ({fmt_usd(costs[stage])})" if costs.get(stage) else ""
        parts.append(f"{stage} {fmt_seconds(stage_seconds[stage])}{cost}")
    return "; ".join(parts) or NO_VALUE
