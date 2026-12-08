"""
statcheck: recompute the p value from a reported test statistic and its degrees of freedom
(t, F, χ², z, r) and compare it with the reported p, respecting rounding of both numbers.

A mismatch that changes significance at ALPHA is a decision error (severity 1).

@author Cristian Encarnacion
"""
from __future__ import annotations

import logging
import math
import re

from scipy import stats as st

from auditor.checks.base import cite, fmt, make_finding, text_spans
from auditor.checks.constants import (
    ADJUSTED_P,
    ALPHA,
    LINK_CHARS,
    P_RELATIVE_SLACK,
    SEVERITY_CONCLUSION,
    SEVERITY_MAJOR,
)
from auditor.checks.parse import TestStat, parse_stats
from auditor.models import Claim, EvidenceStore, Finding, Verdict

logger = logging.getLogger(__name__)

NAME = "statcheck"
ONE_TAILED = re.compile(r"one[- ](?:tailed|sided)", re.I)
STAT_LABELS = {"t": "t", "F": "F", "chi2": "χ²", "z": "z", "r": "r"}


def p_from(kind: str, value: float, df1: float | None, df2: float | None) -> float:
    """Two-sided p for t, z, r; upper tail for F and χ²."""
    x = abs(value)
    if kind == "z":
        return float(2 * st.norm.sf(x))
    if kind == "t":
        return float(2 * st.t.sf(x, df1))
    if kind == "F":
        return float(st.f.sf(x, df1, df2))
    if kind == "chi2":
        return float(st.chi2.sf(x, df1))
    if kind == "r":
        if x >= 1:
            return 0.0
        return float(2 * st.t.sf(x * math.sqrt(df1 / (1 - x * x)), df1))
    raise ValueError(kind)


def p_range(stat: TestStat) -> tuple[float, float]:
    """p values compatible with the printed statistic (rounding of the statistic)."""
    lo, hi = stat.value.bounds()
    candidates = [abs(lo), abs(hi)]
    if lo < 0 < hi:
        candidates.append(0.0)
    ps = [p_from(stat.kind, c, stat.df1, stat.df2) for c in candidates]
    return min(ps), max(ps)


def _overlap(a: tuple[float, float], b: tuple[float, float], slack: float = P_RELATIVE_SLACK) -> bool:
    return a[0] <= b[1] * (1 + slack) and b[0] * (1 - slack) <= a[1]


def reported_significance(op: str, value: float) -> bool | None:
    """Significance at ALPHA implied by a reported p; None when the report does not decide it
    ("P < .10" says nothing about .05)."""
    if op in ("<", "<="):
        return True if value <= ALPHA else None
    if op in (">", ">="):
        return False if value >= ALPHA else None
    return value < ALPHA


def _label(stat: TestStat) -> str:
    dfs = ", ".join(f"{d:g}" for d in (stat.df1, stat.df2) if d is not None)
    return f"{STAT_LABELS[stat.kind]}{f'({dfs})' if dfs else ''} = {stat.value.text}"


def check(store: EvidenceStore, claims: list[Claim]) -> list[Finding]:
    findings: list[Finding] = []
    for span in text_spans(store):
        for stat in parse_stats(span.text):
            if stat.p is None or (stat.kind != "z" and stat.df1 is None):
                continue
            try:
                computed = p_range(stat)
            except (ValueError, ZeroDivisionError):
                continue
            reported = stat.p.interval()
            window = span.text[max(0, stat.start - LINK_CHARS):stat.end + LINK_CHARS]
            if ADJUSTED_P.search(window):
                continue   # Bonferroni, Holm, FDR...: the printed p is not the raw p of this statistic
            one_tailed = bool(ONE_TAILED.search(window)) and stat.kind in ("t", "z", "r")
            halved = (computed[0] / 2, computed[1] / 2)
            other_tail = (1 - halved[1], 1 - halved[0])   # one-sided test in the opposite direction
            consistent = _overlap(computed, reported) or (
                one_tailed and (_overlap(halved, reported) or _overlap(other_tail, reported)))
            expected = f"{_label(stat)}, p {stat.p.op} {stat.p.value.text}"
            observed = (f"p recomputed from the statistic = {fmt(computed[0])}"
                        + (f"–{fmt(computed[1])}" if computed[1] > computed[0] * 1.0001 else ""))
            citation = cite(span, stat.start, stat.end)
            if consistent:
                findings.append(make_finding(NAME, Verdict.VERIFIED,
                                             f"The reported p value matches {_label(stat)}.",
                                             [citation], expected, observed, severity=3))
                continue
            reported_sig = reported_significance(stat.p.op, stat.p.value.value)
            computed_sig = computed[1] < ALPHA
            flip = reported_sig is not None and reported_sig != computed_sig
            summary = (f"The reported p ({stat.p.op} {stat.p.value.text}) does not match {_label(stat)}, "
                       f"which gives p ≈ {fmt(computed[0])}"
                       + (" — the significance decision at α = 0.05 changes." if flip else "."))
            findings.append(make_finding(NAME, Verdict.CONTRADICTED, summary, [citation], expected, observed,
                                         severity=SEVERITY_CONCLUSION if flip else SEVERITY_MAJOR))
    return findings
