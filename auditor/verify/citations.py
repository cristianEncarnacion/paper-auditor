"""
Citation guard: the last line of defence against fabricated evidence.

A citation survives only if its span exists in the EvidenceStore and its quote is found
in that span's text: exact after normalisation, or a high-similarity alignment that keeps every
number and every negation of the quote and covers most of it. Either way the quote is replaced
by the exact substring of the source. A citation whose span id is wrong but whose quote is found
in another span of the same file is repaired. Prose must be quoted; only data rows and script
outputs can be cited whole.

@author Cristian Encarnacion
"""
from __future__ import annotations

import logging
import re
import unicodedata
from collections import Counter
from typing import Optional

from rapidfuzz import fuzz

from auditor.models import Citation, EvidenceStore, Span, SpanKind

logger = logging.getLogger(__name__)

MIN_QUOTE_CHARS = 8
FUZZY_MIN_QUOTE_CHARS = 25
FUZZY_THRESHOLD = 92.0
MAX_QUOTE_CHARS = 400
EDGE_MARGIN = 12             # characters a near match may grow to end on whole words and numbers
MIN_COVERAGE = 0.8           # share of a prose quote that must lie inside the block it cites
CROSS_FILE_MIN_CHARS = 25    # a quote this short is too generic to be looked up in other files
INVISIBLE = frozenset("\u200b\u200c\u200d\u2060\ufeff\u00ad")   # zero-width characters and the soft hyphen
DECIMAL_MARKS = ".,"
MINUS = "-"                  # every dash is normalised to this one
PERCENT = "%"
NEGATIONS = frozenset({"not", "no", "never", "neither", "nor", "without", "none", "cannot"})
COMBINING_MARK = "Mn"        # Unicode category of accents stored as separate characters
QUOTE_OPTIONAL_KINDS = frozenset({SpanKind.DATA_CELL, SpanKind.DATA_TABLE, SpanKind.COMPUTED})
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_WORD = re.compile(r"[a-z]+")
_DASHES = dict.fromkeys(map(ord, "‐‑‒–—―−"), "-")
_QUOTES = {ord("‘"): "'", ord("’"): "'", ord("“"): '"', ord("”"): '"'}


def _normalize_with_map(text: str) -> tuple[str, list[int]]:
    """Normalise `text` and return, for each output char, the index in the original."""
    out: list[str] = []
    index: list[int] = []
    for i, ch in enumerate(text):
        if ch in INVISIBLE:
            continue
        piece = unicodedata.normalize("NFKC", ch).translate(_DASHES).translate(_QUOTES)
        piece = piece.replace("\u00b7", ".").lower()
        # accents compare equal whether the PDF stores them composed ("ó") or as letter + mark
        piece = "".join(c for c in unicodedata.normalize("NFKD", piece) if unicodedata.category(c) != COMBINING_MARK)
        for raw_char in piece:
            if raw_char.isspace() and (not out or out[-1] == " "):
                continue
            out.append(" " if raw_char.isspace() else raw_char)
            index.append(i)
    # join words broken by a hyphen at a line end: "hyper- tension" -> "hypertension"
    joined: list[str] = []
    joined_idx: list[int] = []
    n = len(out)
    k = 0
    while k < n:
        if (out[k] == "-" and k + 2 < n and out[k + 1] == " " and k > 0
                and out[k - 1].isalpha() and out[k + 2].isalpha()):   # letters only: "10- 5" is not 105
            k += 2
            continue
        joined.append(out[k])
        joined_idx.append(index[k])
        k += 1
    while joined and joined[-1] == " ":
        joined.pop()
        joined_idx.pop()
    return "".join(joined), joined_idx


def normalize(text: str) -> str:
    return _normalize_with_map(text)[0].strip()


def _file_of(span_id: str) -> str:
    return span_id.split("#", 1)[0]


def _without_hyphens(text: str, index: list[int]) -> tuple[str, list[int]]:
    """Drops hyphens between two letters, keeping the map to the original: a PDF may print
    "dia-betes" for "diabetes", and a real "follow-up" broken at a line end reads "followup"."""
    kept = [k for k, ch in enumerate(text)
            if not (ch == "-" and 0 < k < len(text) - 1 and text[k - 1].isalpha() and text[k + 1].isalpha())]
    return "".join(text[k] for k in kept), [index[k] for k in kept]


def _grow_to_words(text: str, start: int, end: int) -> tuple[int, int]:
    """Widens [start, end) to whole words and numbers, a few characters at most on each side."""
    lo, hi = start, end
    while lo > 0 and start - lo < EDGE_MARGIN and not text[lo - 1].isspace():
        lo -= 1
    while hi < len(text) and hi - end < EDGE_MARGIN and not text[hi].isspace():
        hi += 1
    return lo, hi


def _same_meaning(quote: str, matched: str) -> bool:
    """A near match may differ in a letter or a space, never in a number or in a negation."""
    if Counter(_NUMBER.findall(quote)) - Counter(_NUMBER.findall(matched)):
        return False
    return NEGATIONS & set(_WORD.findall(quote)) == NEGATIONS & set(_WORD.findall(matched))


def _cuts_a_number(text: str, start: int, end: int) -> bool:
    """True when text[start:end] begins or ends inside a number: "2.50" taken from "-2.50", "12" from
    "12.4%". The words would be the paper's, the number would not."""
    if text[start].isdigit() and start > 0:
        before = text[start - 1]
        earlier = text[start - 2] if start > 1 else " "
        if before.isdigit() or (before in DECIMAL_MARKS and earlier.isdigit()):
            return True
        if before == MINUS and not earlier.isalnum():      # a sign, not the hyphen of "10-20" or "IL-6"
            return True
    if text[end - 1].isdigit() and end < len(text):
        after = text[end]
        later = text[end + 1] if end + 1 < len(text) else " "
        if after.isdigit() or after == PERCENT or (after in DECIMAL_MARKS and later.isdigit()):
            return True
    return False


def _find_whole(text: str, quote: str) -> int:
    """Where `quote` stands in `text` without cutting a number, or -1."""
    pos = text.find(quote)
    while pos >= 0 and _cuts_a_number(text, pos, pos + len(quote)):
        pos = text.find(quote, pos + 1)
    return pos


def _literal_match(nq: str, span: Span, ns: str, idx: list[int]) -> Optional[str]:
    """The quote as printed in the span, also when only hyphens inside words differ."""
    pos = _find_whole(ns, nq)
    if pos >= 0:
        return span.text[idx[pos]: idx[pos + len(nq) - 1] + 1]
    plain_q = _without_hyphens(nq, list(range(len(nq))))[0]
    plain_s, plain_idx = _without_hyphens(ns, idx)
    pos = _find_whole(plain_s, plain_q) if len(plain_q) >= MIN_QUOTE_CHARS else -1
    return span.text[plain_idx[pos]: plain_idx[pos + len(plain_q) - 1] + 1] if pos >= 0 else None


def _near_match(nq: str, span: Span, ns: str, idx: list[int]) -> Optional[str]:
    """The passage of the span that the quote copies with a slip or two (an extraction artefact, a
    dropped space), or None: too short to tell, too different, longer than the block, or not the
    same numbers and negations."""
    if len(nq) < FUZZY_MIN_QUOTE_CHARS:
        return None
    result = fuzz.partial_ratio_alignment(nq, ns)
    if result is None or result.score < FUZZY_THRESHOLD or result.dest_end <= result.dest_start:
        return None
    # prose longer than the block it cites was not copied from it; a data row or an output is cut to the row
    covered = (result.dest_end - result.dest_start) >= MIN_COVERAGE * len(nq)
    start, end = _grow_to_words(ns, result.dest_start, result.dest_end)
    if not (covered or span.kind in QUOTE_OPTIONAL_KINDS) or not _same_meaning(nq, ns[start:end]):
        return None
    return span.text[idx[start]: idx[end - 1] + 1].strip() or None


def _exact_substring(quote: str, span: Span) -> Optional[str]:
    """Return the verbatim text of `span` that matches `quote`, or None."""
    nq = normalize(quote)
    if len(nq) < MIN_QUOTE_CHARS:
        return None
    ns, idx = _normalize_with_map(span.text)
    return _literal_match(nq, span, ns, idx) or _near_match(nq, span, ns, idx)


def check_citation(citation: Citation, store: EvidenceStore) -> Optional[Citation]:
    """Return a verified (possibly repaired) citation, or None if it must be dropped."""
    quote = (citation.quote or "").strip()[:MAX_QUOTE_CHARS]
    span = store.get(citation.span_id)
    if span is not None:
        if not quote:
            # a data row or a script output can be cited whole; prose needs the words relied on
            whole = span.kind in QUOTE_OPTIONAL_KINDS
            return Citation(span_id=span.id, quote=span.text[:MAX_QUOTE_CHARS]) if whole else None
        exact = _exact_substring(quote, span)
        if exact:
            return Citation(span_id=span.id, quote=exact)
    if not quote:
        return None
    # the quote may sit in a neighbouring block of the same file; only an id that names no known
    # block is looked up in the other files, and the cited file is always searched first
    target_file = _file_of(citation.span_id)
    same_file = [s for s in store.spans if s.file == target_file]
    other_files = span is None and len(normalize(quote)) >= CROSS_FILE_MIN_CHARS
    elsewhere = [s for s in store.spans if s.file != target_file] if other_files else []
    for candidate in same_file + elsewhere:
        exact = _exact_substring(quote, candidate)
        if exact:
            logger.debug("Repaired citation %s -> %s", citation.span_id, candidate.id)
            return Citation(span_id=candidate.id, quote=exact)
    return None


def guard(citations: list[Citation], store: EvidenceStore) -> tuple[list[Citation], int]:
    """Filter a list of citations. Returns (valid_citations, number_removed)."""
    kept: list[Citation] = []
    seen: set[tuple[str, str]] = set()
    removed = 0
    for citation in citations:
        checked = check_citation(citation, store)
        if checked is None:
            removed += 1
            logger.info("Dropped unverifiable citation %s: %.60s", citation.span_id, citation.quote)
            continue
        key = (checked.span_id, checked.quote)
        if key not in seen:
            seen.add(key)
            kept.append(checked)
    return kept, removed
