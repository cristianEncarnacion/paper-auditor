"""
Finds the figures of a paper folder and decides which ones are worth a visual reading.

  * figure legends ("Figure 1.", "FIG. 2.") in the PDFs give the page where each figure is;
  * mentions ("Fig. 2", "Figure 1A", "Fig 3b", "Figure 1, Panel A") link claims to figures;
  * correction notices in the folder that mention a figure force that figure into the selection;
  * selection keeps at most MAX_FIGURE_CHECKS figures, grouping every claim of one figure.

No model calls here: pure text processing over the EvidenceStore.

@author Cristian Encarnacion
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from auditor.constants import PDF_SUFFIX
from auditor.evidence import correction_files, main_pdf
from auditor.models import Claim, EvidenceStore, Span, SpanKind

MAX_FIGURE_CHECKS = 6
MAX_CLAIMS_PER_FIGURE = 8
LEGEND_QUOTE_CHARS = 200          # quote of the legend used as a citation
LEGEND_PROMPT_CHARS = 1800        # legend text sent to the model
CORRECTION_PROMPT_CHARS = 3000
CORRECTION_QUOTE_CHARS = 300
DEFAULT_IMPORTANCE = 9
QUOTE_ANCHOR_CHARS = 60           # prefix of the claim quote used to find it inside its span
QUOTE_WINDOW_BEFORE = 80          # figure mentions this close to the quote belong to the claim
QUOTE_WINDOW_AFTER = 160
LEGEND_KINDS = (SpanKind.FIGURE_CAPTION, SpanKind.TEXT, SpanKind.PAGE_IMAGE)
TEXT_KINDS = (SpanKind.TEXT, SpanKind.FIGURE_CAPTION, SpanKind.README, SpanKind.TABLE)

# Characters that PDF extraction leaves inside hyphenated words (U+FFFE, soft hyphen, zero-width space).
_INVISIBLE = dict.fromkeys((0xFFFE, 0x00AD, 0x200B), None)
# "Fig. 2", "Figure 1A", "Fig 3b", "Figs. 4", "FIG. 1", "Figure 1, Panel A", "Supplementary Fig. S2"
FIG_MENTION = re.compile(
    r"\b(?:Fig(?:ure)?s?|FIG(?:URE)?S?)\.?\s*(S?\d{1,2})(?:([A-Ha-h])\b|,?\s+[Pp]anels?\s+([A-H])\b)?")
# Legend start: a line that begins with "Figure 1." / "FIG. 2:" / "Fig. 3 |"
FIG_LEGEND = re.compile(r"^[ \t]*(?:Fig(?:ure)?|FIG(?:URE)?)\.?[ \t]*(S?\d{1,2})[ \t]*[.:|\u2014]", re.M)
_SENTENCE_STOP = re.compile(r"[.;]\s")
_HYPHEN_BREAK = re.compile(r"[￾­]\r?\n")


def clean(text: str) -> str:
    return (text or "").translate(_INVISIBLE)


@dataclass
class Figure:
    file: str
    number: str                    # "1", "S2"
    page: int
    legend_span_id: str
    legend_quote: str              # verbatim substring of the legend span
    legend_text: str               # longer legend excerpt for the prompt

    @property
    def key(self) -> tuple[str, str]:
        return self.file, self.number

    @property
    def label(self) -> str:
        return f"Figure {self.number}"


@dataclass
class CorrectionMention:
    span_id: str
    quote: str                     # verbatim sentence of the correction that names the figure
    panel: Optional[str] = None


@dataclass
class FigureGroup:
    figure: Figure
    claims: list[Claim] = field(default_factory=list)
    panels: set[str] = field(default_factory=set)
    corrections: list[CorrectionMention] = field(default_factory=list)
    correction_text: str = ""

    def sort_key(self) -> tuple[int, int, int, int]:
        importance = min((c.importance for c in self.claims), default=DEFAULT_IMPORTANCE)
        return (0 if self.corrections else 1, importance, -len(self.claims), self.figure.page)


def mentions(text: str) -> list[tuple[str, Optional[str], int, int]]:
    """[(number, panel, start, end)] of every figure mention in `text`."""
    found = []
    for m in FIG_MENTION.finditer(clean(text)):
        panel = m.group(2) or m.group(3)
        found.append((m.group(1).upper(), panel.upper() if panel else None, m.start(), m.end()))
    return found


def _flat(text: str) -> str:
    """Searchable text: hyphenated line breaks joined, whitespace collapsed."""
    text = _HYPHEN_BREAK.sub("", text or "")
    return " ".join(clean(text).split())


def near_quote(text: str, quote: str) -> str:
    """The part of a span around the claim's quote ('' if the quote is not in the span)."""
    flat, anchor = _flat(text), _flat(quote)[:QUOTE_ANCHOR_CHARS].lower()
    if not anchor:
        return ""
    pos = flat.lower().find(anchor)
    if pos < 0:
        return ""
    return flat[max(0, pos - QUOTE_WINDOW_BEFORE): pos + len(_flat(quote)) + QUOTE_WINDOW_AFTER]


def _is_pdf(span: Span) -> bool:
    return span.file.lower().endswith(PDF_SUFFIX)


def find_legends(store: EvidenceStore) -> dict[tuple[str, str], Figure]:
    """(file, number) -> Figure, using the page of the legend. Caption spans win over text spans."""
    legends: dict[tuple[str, str], Figure] = {}
    spans = [s for s in store.spans if _is_pdf(s) and s.page and s.kind in LEGEND_KINDS]
    spans.sort(key=lambda s: LEGEND_KINDS.index(s.kind))
    for span in spans:
        for m in FIG_LEGEND.finditer(span.text):
            key = (span.file, m.group(1).upper())
            if key in legends:
                continue
            line_end = span.text.find("\n", m.start() + LEGEND_QUOTE_CHARS // 2)
            end = min(len(span.text), m.start() + LEGEND_QUOTE_CHARS,
                      line_end if line_end > 0 else len(span.text))
            quote = span.text[m.start():end].strip()
            following = [s.text for s in store.spans
                         if s.file == span.file and s.page == span.page and s.kind == SpanKind.TEXT
                         and s.line_start and span.line_end and s.line_start > span.line_end]
            legend = clean(" ".join([span.text[m.start():]] + following))
            legends[key] = Figure(file=span.file, number=key[1], page=int(span.page), legend_span_id=span.id,
                                  legend_quote=quote, legend_text=" ".join(legend.split())[:LEGEND_PROMPT_CHARS])
    return legends


def resolve(number: str, file: str, legends: dict[tuple[str, str], Figure], paper: str) -> Optional[Figure]:
    """A mention refers to its own file's figure, else the main paper's, else a unique match."""
    for key in ((file, number), (paper, number)):
        if key in legends:
            return legends[key]
    candidates = [f for (_, n), f in legends.items() if n == number]
    return candidates[0] if len(candidates) == 1 else None


def _sentence(text: str, start: int, end: int) -> str:
    """Verbatim sentence of `text` around [start, end)."""
    stops = [m.end() for m in _SENTENCE_STOP.finditer(text, 0, start)]
    lo = stops[-1] if stops else 0
    nxt = _SENTENCE_STOP.search(text, end)
    hi = nxt.start() + 1 if nxt else len(text)
    return text[lo:hi].strip()[:CORRECTION_QUOTE_CHARS]


def _raw_offsets(raw: str) -> list[int]:
    """Map each index of clean(raw) back to its index in raw."""
    return [i for i, ch in enumerate(raw) if ord(ch) not in _INVISIBLE]


def build_groups(store: EvidenceStore, claims: list[Claim]) -> list[FigureGroup]:
    legends = find_legends(store)
    if not legends:
        return []
    paper = main_pdf(store)
    groups: dict[tuple[str, str], FigureGroup] = {}

    def group(fig: Figure) -> FigureGroup:
        return groups.setdefault(fig.key, FigureGroup(figure=fig))

    for name in correction_files(store):
        spans = [s for s in store.spans if s.file == name]
        text = " ".join(clean(s.text) for s in spans)
        for span in spans:
            offsets = _raw_offsets(span.text)
            for number, panel, start, end in mentions(span.text):
                fig = resolve(number, paper, legends, paper)
                if not fig:
                    continue
                g = group(fig)
                quote = _sentence(span.text, offsets[start], offsets[end - 1] + 1)
                g.corrections.append(CorrectionMention(span_id=span.id, quote=quote, panel=panel))
                g.correction_text = " ".join(text.split())[:CORRECTION_PROMPT_CHARS]
                if panel:
                    g.panels.add(panel)

    by_id = {s.id: s for s in store.spans}
    for claim in claims:
        sources = [(claim.quote, None), (claim.text, None)]
        # a span may discuss several figures: only mentions next to the quote count
        sources += [(near_quote(by_id[sid].text, claim.quote), by_id[sid].file) for sid in claim.span_ids
                    if sid in by_id and by_id[sid].kind in TEXT_KINDS]
        for text, file in sources:
            for number, panel, _, _ in mentions(text):
                fig = resolve(number, file or paper, legends, paper)
                if not fig:
                    continue
                g = group(fig)
                if claim not in g.claims:
                    g.claims.append(claim)
                if panel:
                    g.panels.add(panel)
    return list(groups.values())


def select(groups: list[FigureGroup], limit: int = MAX_FIGURE_CHECKS) -> list[FigureGroup]:
    """Corrections first, then headline claims; at most `limit` figures and MAX_CLAIMS_PER_FIGURE claims each."""
    chosen = sorted((g for g in groups if g.claims or g.corrections), key=FigureGroup.sort_key)[:limit]
    for g in chosen:
        g.claims = sorted(g.claims, key=lambda c: c.importance)[:MAX_CLAIMS_PER_FIGURE]
    return chosen
