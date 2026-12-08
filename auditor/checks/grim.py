"""
Check grim: GRIM (granularity of means) and GRIMMER (granularity of SDs).

For integer-valued data (counts, item scores, Likert ratings) a mean over n < GRIM_MAX_N cases
can only take values k/n. Applied only when the text shows an integer scale ("score", "Likert",
"items", "count"...) and no sign of continuous or averaged measures (age, mg, per item...), n is
known (parse_plus_minus) and the printed precision makes the test informative (n < 10^decimals).
GRIMMER needs an explicit "SD" / "standard deviation" in the context.

@author Cristian Encarnacion
"""
from __future__ import annotations

import logging
import math
import re
from typing import Optional

from auditor.checks.base import cite, make_finding, text_spans
from auditor.checks.constants import GRIM_MAX_N, SEVERITY_MAJOR
from auditor.checks.parse import Number, PlusMinus, parse_plus_minus
from auditor.models import Claim, EvidenceStore, Finding, Verdict

logger = logging.getLogger(__name__)
NAME = "grim"

# --------------------------------------------------------------------------- constants
SOFT_HYPHEN = "\ufffe"
CONTEXT_BEFORE = 120
CONTEXT_AFTER = 40
INTEGER_SCALE_WORDS = re.compile(
    r"\bscores?\b|\blikert\b|\bitems?\b|\bcounts?\b|\bnumber of\b|\bno\. of\b|\brating|\bsymptoms?\b"
    r"|\bepisodes?\b|\bpoints?\b|\bscale\b|\bquestionnaire\b|\bseverity\b", re.I)
CONTINUOUS_WORDS = re.compile(
    r"\bage\b|\byears?\b|\bmonths?\b|\bweeks?\b|\bdays?\b|\bmg\b|\bkg\b|\bcm\b|\bmmhg\b|\bmmol\b|\bng\b|\bbmi\b|"
    r"\bweight\b|\bheight\b|concentration|\blevels?\b|\bper item\b|\bitem[- ]mean|\bmean item\b|average of|"
    r"\bsubscale\b|\bz[- ]?score|\bt[- ]?score|\bpercent|%|\bseconds?\b|\bminutes?\b|\bhours?\b", re.I)
SD_WORDS = re.compile(r"\bSD\b|\bS\.D\.|standard deviation", re.I)
SE_WORDS = re.compile(r"\bSEM?\b|standard error|95\s*%|\bCI\b", re.I)
# "5.19 +- 1.2 (n = 28 patients)"
AFTER_N = re.compile(r"^\s*(?:SD|SE|SEM)?\s*[,;]?\s*\(\s*n\s*=\s*(\d[\d,]*)(?!\d)", re.I)
N_WINDOW = 70                     # chars before the mean searched for its sample size
SUBJECT_WORDS = (r"patients|participants|subjects|controls|cases|people|persons|individuals|women|men|children|"
                 r"students|respondents|mice|samples|donors|families")
# Own sample-size regex: parse.N_BEFORE would read "2.7 among subjects" as n=7.
N_STRICT = re.compile(r"(?:\bn\s*=\s*(\d[\d,]*)|(?<![\d.,])(\d[\d,]*)\s+(?:[a-z-]+\s+){0,3}?(?:"
                      + SUBJECT_WORDS + r")\b)", re.I)
FLOAT_EPS = 1e-9
MIN_N = 2
Q_PARITY = 2                      # sum of squares of integers has the parity of their sum


def _context(text: str, item: PlusMinus) -> str:
    return text[max(0, item.start - CONTEXT_BEFORE): item.end + CONTEXT_AFTER]


def grim_consistent(mean: Number, n: int) -> bool:
    """True if some integer sum S makes S/n round to the printed mean."""
    lo, hi = mean.bounds()
    k = math.ceil(lo * n - FLOAT_EPS * n)
    return k <= math.floor(hi * n + FLOAT_EPS * n)


def grim_informative(mean: Number, n: int) -> bool:
    return n < 10 ** mean.decimals


def _sums(mean: Number, n: int) -> list[int]:
    lo, hi = mean.bounds()
    return list(range(math.ceil(lo * n - FLOAT_EPS * n), math.floor(hi * n + FLOAT_EPS * n) + 1))


def _q_range(s: int, n: int, sd: Number, ddof: int) -> tuple[float, float]:
    lo_sd, hi_sd = sd.bounds()
    base = s * s / n
    return (base + (n - ddof) * max(lo_sd, 0.0) ** 2, base + (n - ddof) * hi_sd ** 2)


def _has_q(s: int, q_lo: float, q_hi: float) -> bool:
    """An integer Q with the parity of s in [q_lo, q_hi]."""
    q = math.ceil(q_lo - FLOAT_EPS)
    if (q - s) % Q_PARITY:
        q += 1
    return q <= q_hi + FLOAT_EPS


def grimmer_consistent(mean: Number, sd: Number, n: int) -> Optional[bool]:
    """None if the test is not informative; otherwise whether some integer data set fits."""
    sums = _sums(mean, n)
    if not sums or n < MIN_N:
        return None
    for ddof in (1, 0):                       # sample SD (n-1) or population SD (n)
        for s in sums:
            q_lo, q_hi = _q_range(s, n, sd, ddof)
            if q_hi - q_lo >= Q_PARITY:       # every SD attainable: not informative
                return None
            if _has_q(s, q_lo, q_hi):
                return True
    return False


def _sample_size(text: str, item: PlusMinus) -> Optional[int]:
    """n announced right before the mean ("n = 28", "28 patients") or right after it ("(n = 28)")."""
    after = AFTER_N.match(text[item.end:])
    if after:
        return int(after.group(1).replace(",", ""))
    window = text[max(0, item.start - N_WINDOW):item.start]
    found = list(N_STRICT.finditer(window))
    if not found:
        return None
    m = found[-1]
    if "±" in window[m.end():]:           # another mean +- SD sits between: n belongs to that one
        return None
    return int((m.group(1) or m.group(2)).replace(",", ""))


def _check_item(span, text: str, item: PlusMinus) -> list[Finding]:
    n = _sample_size(text, item)
    if n is None or n < MIN_N or n >= GRIM_MAX_N:
        return []
    ctx = _context(text, item)
    if not INTEGER_SCALE_WORDS.search(ctx) or CONTINUOUS_WORDS.search(ctx):
        return []
    mean = item.mean
    out: list[Finding] = []
    citation = cite(span, item.start, item.end)
    printed = f"{mean.text} ± {item.pm.text} (n={n})"
    if grim_informative(mean, n):
        ok = grim_consistent(mean, n)
        out.append(make_finding(
            NAME, Verdict.VERIFIED if ok else Verdict.CONTRADICTED,
            (f"GRIM: a mean of {mean.text} is possible for integer data with n={n}." if ok else
             f"GRIM: no integer sum over n={n} gives a mean of {mean.text}; for integer data this "
             f"mean is impossible."),
            [citation], expected=f"mean {mean.text}", observed=("consistent" if ok else "impossible for integer data"),
            severity=SEVERITY_MAJOR))
        if not ok:
            return out
    if SD_WORDS.search(ctx) and not SE_WORDS.search(ctx):
        result = grimmer_consistent(mean, item.pm, n)
        if result is not None:
            out.append(make_finding(
                NAME, Verdict.VERIFIED if result else Verdict.CONTRADICTED,
                (f"GRIMMER: SD {item.pm.text} is possible for integer data with mean {mean.text}, n={n}." if result
                 else f"GRIMMER: no integer data set with n={n} and mean {mean.text} has SD {item.pm.text}."),
                [citation], expected=printed, observed=("consistent" if result else "impossible for integer data"),
                severity=SEVERITY_MAJOR))
    return out


def check(store: EvidenceStore, claims: list[Claim]) -> list[Finding]:
    findings: list[Finding] = []
    for span in text_spans(store):
        text = span.text.replace(SOFT_HYPHEN, " ")
        for item in parse_plus_minus(text):
            findings += _check_item(span, text, item)
    return findings
