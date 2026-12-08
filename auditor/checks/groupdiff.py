"""
Difference between two groups reported as "x1 ± e1" and "x2 ± e2" together with a Z (or p):
recompute Z = (x1 − x2) / √(e1² + e2²) and compare with the reported value.

The "±" is read as a standard error; when both group sizes are known it is also tried as a
standard deviation (SE = SD/√n). A contradiction is reported only if EVERY reading disagrees.
For allele frequencies the "±" is also compared with the binomial SE √(p(1−p)/2n).

Real case: Strittmatter 1993 reports 0.50 ± 0.06 (n = 30) vs 0.16 ± 0.03 (n = 91) with
Z = 2.44, P = 0.014, but those numbers give Z ≈ 5.1.

@author Cristian Encarnacion
"""
from __future__ import annotations

import itertools
import logging
import math
from typing import Optional

from scipy import stats as st

from auditor.checks.base import cite, fmt, make_finding, text_spans
from auditor.checks.constants import (
    ALLELE_WORDS,
    CI_P_FACTOR,
    LINK_CHARS,
    LOOKBACK_CHARS,
    PAIRED_WORDS,
    SE_RELATIVE_TOLERANCE,
    SENTENCE_END,
    SEVERITY_MAJOR,
    SEVERITY_MINOR,
    Z_RELATIVE_TOLERANCE,
)
from auditor.checks.parse import PlusMinus, TestStat, parse_plus_minus, parse_pvalues, parse_stats
from auditor.models import Citation, Claim, EvidenceStore, Finding, Span, Verdict

logger = logging.getLogger(__name__)

NAME = "groupdiff"
NAME_SE = "binomial_se"
MAX_PAIR_GAP = 250            # chars between the two "±" values
ALLELES_PER_PERSON = 2


def _z_range(a: PlusMinus, b: PlusMinus, se_a: tuple[float, float], se_b: tuple[float, float]) -> tuple[float, float]:
    (a_lo, a_hi), (b_lo, b_hi) = a.mean.bounds(), b.mean.bounds()
    diff_max = max(abs(a_hi - b_lo), abs(b_hi - a_lo))
    diff_min = 0.0 if a_lo <= b_hi and b_lo <= a_hi else min(abs(a_lo - b_hi), abs(b_lo - a_hi))
    denoms = [math.sqrt(s1 * s1 + s2 * s2) for s1, s2 in itertools.product(se_a, se_b)]
    denoms = [d for d in denoms if d > 0]
    if not denoms:
        return float("nan"), float("nan")
    return diff_min / max(denoms), diff_max / min(denoms)


def _nominal_z(a: PlusMinus, b: PlusMinus) -> float:
    return abs(a.mean.value - b.mean.value) / math.sqrt(a.pm.value ** 2 + b.pm.value ** 2)


def _readings(a: PlusMinus, b: PlusMinus) -> list[tuple[str, tuple[float, float], tuple[float, float]]]:
    se_a, se_b = a.pm.bounds(), b.pm.bounds()
    readings = [("± read as standard errors", se_a, se_b)]
    if a.n and b.n:
        readings.append(("± read as standard deviations (SE = SD/√n)",
                         tuple(x / math.sqrt(a.n) for x in se_a), tuple(x / math.sqrt(b.n) for x in se_b)))
    return readings


def _following_test(span: Span, b: PlusMinus, stats: list[TestStat]) -> tuple[Optional[TestStat], Optional[object]]:
    z = next((s for s in stats if s.kind == "z" and b.end <= s.start <= b.end + LINK_CHARS), None)
    if z:
        return z, z.p
    p = next((p for p in parse_pvalues(span.text) if b.end <= p.start <= b.end + LINK_CHARS
              and not SENTENCE_END.search(span.text, b.end, p.start)), None)
    return None, p


def _binomial(span: Span, item: PlusMinus) -> Optional[Finding]:
    context = span.text[max(0, item.start - LOOKBACK_CHARS):item.end]
    if not item.n or not ALLELE_WORDS.search(context) or not 0 < item.mean.value < 1:
        return None
    p = item.mean.value
    alleles = ALLELES_PER_PERSON * item.n
    expected = {f"√(p(1−p)/2n), 2n = {alleles} alleles": math.sqrt(p * (1 - p) / alleles),
                f"√(p(1−p)/n), n = {item.n}": math.sqrt(p * (1 - p) / item.n)}
    lo, hi = item.pm.bounds()
    for label, se in expected.items():
        if lo * (1 - SE_RELATIVE_TOLERANCE) <= se <= hi * (1 + SE_RELATIVE_TOLERANCE):
            return make_finding(NAME_SE, Verdict.VERIFIED,
                                f"The reported ± {item.pm.text} matches the binomial standard error of an allele "
                                f"frequency of {item.mean.text} with n = {item.n}.",
                                [cite(span, item.start, item.end)], f"{item.mean.text} ± {item.pm.text} (n = {item.n})",
                                f"binomial SE {label} = {fmt(se, 3)}", severity=SEVERITY_MINOR)
    # A mismatch is not reported: the "±" may be an SD, a CI half-width or use another n.
    logger.debug("± %s does not match a binomial SE for %s (n=%s)", item.pm.text, item.mean.text, item.n)
    return None


def check(store: EvidenceStore, claims: list[Claim]) -> list[Finding]:
    merged: dict[tuple, Finding] = {}
    findings: list[Finding] = []
    for span in text_spans(store):
        items = parse_plus_minus(span.text)
        stats = parse_stats(span.text)
        for item in items:
            f = _binomial(span, item)
            if f:
                findings.append(f)
        for a, b in zip(items, items[1:], strict=False):   # consecutive pairs
            if b.start - a.end > MAX_PAIR_GAP:
                continue
            z_stat, p_val = _following_test(span, b, stats)
            if z_stat is None and p_val is None:
                continue
            if z_stat is None and not (a.n and b.n):
                continue  # p only and unknown n: the ± may be SDs of large groups; nothing to judge
            if PAIRED_WORDS.search(span.text[max(0, a.start - LOOKBACK_CHARS):b.end + LINK_CHARS]):
                continue  # paired design: the covariance is missing, Z cannot be rebuilt
            readings = [(label, _z_range(a, b, sa, sb)) for label, sa, sb in _readings(a, b)]
            readings = [(label, r) for label, r in readings if not math.isnan(r[0])]
            if not readings:
                continue
            if z_stat is not None:
                rep = z_stat.value.bounds()
                agrees = [abs(rep[0]) <= r[1] * (1 + Z_RELATIVE_TOLERANCE)
                          and r[0] * (1 - Z_RELATIVE_TOLERANCE) <= abs(rep[1]) for _, r in readings]
                reported = f"Z = {z_stat.value.text}"
                end = z_stat.end
            else:
                rep_p = p_val.interval()
                agrees = []
                for _, r in readings:
                    p_hi, p_lo = 2 * st.norm.sf(r[0]), 2 * st.norm.sf(r[1])
                    agrees.append(rep_p[0] <= p_hi * CI_P_FACTOR and p_lo / CI_P_FACTOR <= rep_p[1])
                reported = f"P {p_val.op} {p_val.value.text}"
                end = p_val.end
            label, z_range = readings[0]
            nominal = _nominal_z(a, b)
            observed = "; ".join(f"{lab}: Z ≈ {fmt(r[0], 3)}–{fmt(r[1], 3)}" for lab, r in readings)
            expected = f"{a.mean.text} ± {a.pm.text} vs {b.mean.text} ± {b.pm.text}, {reported}"
            key = (a.mean.text, a.pm.text, b.mean.text, b.pm.text, reported, any(agrees))
            citation: Citation = cite(span, a.start, end)
            if key in merged:
                if all(c.span_id != citation.span_id for c in merged[key].citations):
                    merged[key].citations.append(citation)
                continue
            if any(agrees):
                f = make_finding(NAME, Verdict.VERIFIED,
                                 f"The reported {reported} is consistent with the two group values and their ±.",
                                 [citation], expected, observed, severity=SEVERITY_MINOR)
            else:
                f = make_finding(NAME, Verdict.CONTRADICTED,
                                 f"The reported {reported} does not follow from {a.mean.text} ± {a.pm.text} vs "
                                 f"{b.mean.text} ± {b.pm.text}: (x1 − x2)/√(e1² + e2²) gives Z ≈ {fmt(nominal, 3)} "
                                 f"({fmt(z_range[0], 3)}–{fmt(z_range[1], 3)} allowing for rounding).",
                                 [citation], expected, observed, severity=SEVERITY_MAJOR)
            merged[key] = f
            findings.append(f)
    return findings
