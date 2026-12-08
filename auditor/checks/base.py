"""
Shared helpers for the deterministic checks: iterating spans, building verbatim citations and
Findings. Every check module exposes `NAME` and `check(store, claims) -> list[Finding]`.

Contract for check authors:
  * `source` is always "check:<NAME>" (use `make_finding`).
  * every citation quote is `span.text[start:end]` (use `cite`), never retyped text.
  * "Verified" only for what was actually recomputed; missing inputs -> no finding or
    "Cannot be assessed". Finding ids and claim links are assigned by `run_checks`.

@author Cristian Encarnacion
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Optional, Protocol

from auditor.checks.constants import DATA_KINDS, MAX_QUOTE_CHARS, MAX_WORD_EXPANSION, MIN_QUOTE_CHARS, TEXT_KINDS
from auditor.models import Citation, Claim, EvidenceStore, Finding, Span, Verdict

SOURCE_PREFIX = "check:"
PENDING_ID = "pending"
_WORD_STOP = " \n\t,;()[]"


class CheckFn(Protocol):
    def __call__(self, store: EvidenceStore, claims: list[Claim]) -> list[Finding]: ...


def text_spans(store: EvidenceStore) -> Iterable[Span]:
    return (s for s in store.spans if s.kind in TEXT_KINDS and s.text)


def data_spans(store: EvidenceStore) -> Iterable[Span]:
    return (s for s in store.spans if s.kind in DATA_KINDS and s.text)


def cite(span: Span, start: int, end: int) -> Citation:
    """Verbatim quote of span.text[start:end], widened to whole words and at least MIN_QUOTE_CHARS."""
    text = span.text
    start, end = max(0, start), min(len(text), end)
    while end - start < MIN_QUOTE_CHARS and (start > 0 or end < len(text)):
        start, end = max(0, start - 1), min(len(text), end + 1)
    floor, ceiling = max(0, start - MAX_WORD_EXPANSION), min(len(text), end + MAX_WORD_EXPANSION)
    while start > floor and text[start - 1] not in _WORD_STOP:
        start -= 1
    while end < ceiling and text[end] not in _WORD_STOP:
        end += 1
    quote = text[start:end][:MAX_QUOTE_CHARS].strip()
    return Citation(span_id=span.id, quote=quote)


def make_finding(name: str, status: Verdict, summary: str, citations: list[Citation],
                 expected: Optional[str] = None, observed: Optional[str] = None,
                 severity: int = 2, claim_ids: Optional[list[str]] = None) -> Finding:
    return Finding(finding_id=PENDING_ID, source=f"{SOURCE_PREFIX}{name}", status=status, summary=summary,
                   expected=expected, observed=observed, citations=citations, severity=severity,
                   claim_ids=list(claim_ids or []))


def fmt(x: float, digits: int = 4) -> str:
    """Compact number for summaries."""
    if x == 0:
        return "0"
    if abs(x) < 1e-3:
        return f"{x:.2e}"
    return f"{x:.{digits}g}"
