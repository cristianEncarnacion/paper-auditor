"""
Compare recomputed values with the reported ones and decide the severity of a mismatch.

Tolerance = half a unit of the last reported decimal + a small relative margin (counts: exact).
The printed decimals come from the paper text when the number is found in its span
(0.534 -> 3 decimals), otherwise from the float itself. A reported bound ("P < 0.001") is
satisfied by any recomputed value on the right side of it.

Severity (the judge is overridden only by severity 1, so it is given only when it is clear):
  1  the conclusion changes: a p value crosses α, an effect ratio crosses 1, or an effect
     changes sign / vanishes — and the gap is large, not a convention (A−B vs B−A, 1/OR);
  2  the reported number is wrong but the conclusion holds;
  3  rounding-level difference.

@author Cristian Encarnacion
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from auditor.models import ReportedValue

RELATIVE_MARGIN = 0.005        # 0.5 % on top of the rounding half-unit (not for counts)
ROUNDING_FACTOR = 3.0          # within 3x the tolerance: a rounding/reporting slip (severity 3)
ALPHA = 0.05
RATIO_NULL = 1.0
VANISH_FRACTION = 0.1          # |recomputed| below 10 % of |reported| for an effect: it vanished
CONCLUSION_MIN_GAP = 0.20      # severity 1 also needs a relative gap above 20 %
PERCENT_SCALE = 100.0
MAX_DECIMALS = 8
PERCENT_UNITS = {"%", "percent", "pct", "percentage"}
# A value extracted without its unit is still a percentage when its name or the paper's sentence says so.
PERCENT_NAME = re.compile(r"percent|proportion|\brate\b|sensitivity|specificity|prevalence|incidence|"
                          r"frequency|accuracy|fraction|share", re.I)
COUNT_UNITS = {"count", "n", "cases", "patients", "participants", "subjects", "people"}
RATIO_UNITS = {"or", "hr", "rr", "irr", "aor", "ahr", "odds ratio", "hazard ratio", "relative risk", "risk ratio"}
P_NAME = re.compile(r"\bp[- _]?values?\b|\bpvalues?\b|\bp\s*\(|significance level", re.I)
P_UNITS = {"p", "p value", "p-value"}
RATIO_NAME = re.compile(r"\b(?:odds ratio|hazard ratio|relative risk|risk ratio|rate ratio)\b|\b(?:a?OR|a?HR|RR|IRR)\b")
EFFECT_NAME = re.compile(r"\b(?:mean difference|difference|effect size|beta|β|coefficient|slope|correlation|"
                         r"log[- ]?(?:odds|ratio|fold)|log2 fold change|fold change)\b", re.I)
BOUND = re.compile(r"^\s*([<>≤≥]=?)")
_NUM = re.compile(r"(?<![\w.])[-−]?\d+(?:[.·]\d+)?")
_NORMALIZE = re.compile(r"[^\w]+")

SEVERITY_CONCLUSION = 1
SEVERITY_WRONG_NUMBER = 2
SEVERITY_ROUNDING = 3


@dataclass
class Comparison:
    name: str
    reported: float
    recomputed: Optional[float]
    tolerance: float
    within: Optional[bool]
    severity: int
    note: str = ""


def printed_decimals(value: float, span_text: str = "") -> int:
    """Decimals as printed in the paper (fallback: shortest float representation)."""
    for m in _NUM.finditer(span_text or ""):
        token = m.group(0).replace("·", ".").replace("−", "-")
        try:
            if math.isclose(float(token), value, rel_tol=1e-9, abs_tol=1e-12):
                return len(token.split(".", 1)[1]) if "." in token else 0
        except ValueError:
            continue
    exponent = Decimal(repr(float(value))).normalize().as_tuple().exponent
    return min(max(0, -exponent), MAX_DECIMALS) if isinstance(exponent, int) else 0


def _unit(v: ReportedValue) -> str:
    return (v.unit or "").strip().lower()


def is_count(v: ReportedValue) -> bool:
    return _unit(v) in COUNT_UNITS and float(v.value).is_integer()


def tolerance(value: float, decimals: int, count: bool = False) -> float:
    half_unit = 0.5 * 10 ** (-decimals)
    return half_unit if count else half_unit + RELATIVE_MARGIN * abs(value)


def normalize(name: str) -> str:
    return _NORMALIZE.sub(" ", name.lower()).strip()


def match_key(name: str, recomputed: dict[str, float]) -> Optional[str]:
    """Recomputed key for a reported value name: exact or same after normalising case/punctuation.
    No fuzzy pairing: "sensitivity stage I" must never be compared with "sensitivity stage II"."""
    if name in recomputed:
        return name
    target = normalize(name)
    by_norm = {normalize(k): k for k in recomputed}
    return by_norm.get(target)


def is_p(v: ReportedValue) -> bool:
    return (bool(P_NAME.search(v.name)) or _unit(v) in P_UNITS) and 0 <= v.value <= 1


def _is_ratio(v: ReportedValue) -> bool:
    return _unit(v) in RATIO_UNITS or bool(RATIO_NAME.search(v.name))


def _is_percentage(v: ReportedValue, span_text: str) -> bool:
    """The reported value is a percentage: by its unit, or, when the unit is missing, by its name or
    by the paper printing it with a % sign. Never a ratio or a p value."""
    if _unit(v) in PERCENT_UNITS:
        return True
    if _unit(v) or _is_ratio(v) or is_p(v):
        return False
    printed = re.search(rf"(?<![\d.]){re.escape(f'{v.value:g}')}\s*%", span_text.replace("·", "."))
    return bool(PERCENT_NAME.search(v.name) or printed)


def _bound(v: ReportedValue) -> Optional[str]:
    """"<" or ">" when the paper reports the p value as a bound ("<0.001")."""
    if not is_p(v):
        return None
    m = BOUND.match(v.p_value or "")
    return m.group(1)[0].replace("≤", "<").replace("≥", ">") if m else None


def _large_gap(rep: float, rec: float) -> bool:
    return abs(rec - rep) > CONCLUSION_MIN_GAP * max(abs(rep), abs(rec))


def severity(v: ReportedValue, recomputed: float, tol: float) -> int:
    rep = v.value
    if abs(recomputed - rep) <= ROUNDING_FACTOR * tol:
        return SEVERITY_ROUNDING
    if is_p(v):
        rep_sig = rep < ALPHA if _bound(v) != ">" else False
        if rep_sig != (recomputed < ALPHA):
            return SEVERITY_CONCLUSION
    elif _is_ratio(v):
        reciprocal = rep > 0 and recomputed > 0 and math.isclose(rep * recomputed, 1.0, rel_tol=RELATIVE_MARGIN * 4)
        crosses = rep > 0 and recomputed > 0 and (rep - RATIO_NULL) * (recomputed - RATIO_NULL) < 0
        if crosses and not reciprocal and _large_gap(rep, recomputed):
            return SEVERITY_CONCLUSION
    elif EFFECT_NAME.search(v.name):
        mirrored = abs(abs(recomputed) - abs(rep)) <= ROUNDING_FACTOR * tol      # A−B vs B−A
        if rep * recomputed < 0 and not mirrored and _large_gap(rep, recomputed):
            return SEVERITY_CONCLUSION
        if rep != 0 and abs(recomputed) < VANISH_FRACTION * abs(rep):
            return SEVERITY_CONCLUSION
    return SEVERITY_WRONG_NUMBER


def compare(v: ReportedValue, recomputed: Optional[float], span_text: str = "") -> Comparison:
    tol = tolerance(v.value, printed_decimals(v.value, span_text), is_count(v))
    if recomputed is None or not math.isfinite(recomputed):
        return Comparison(v.name, v.value, None, tol, None, SEVERITY_ROUNDING, "not recomputed")
    note = ""
    bound = _bound(v)
    if bound == "<" and recomputed < v.value or bound == ">" and recomputed > v.value:
        return Comparison(v.name, v.value, recomputed, tol, True, SEVERITY_ROUNDING, f"reported as {v.p_value}")
    if (abs(recomputed - v.value) > tol and _is_percentage(v, span_text) and 0 <= recomputed <= 1 < v.value
            and abs(recomputed * PERCENT_SCALE - v.value) <= tol):
        recomputed, note = recomputed * PERCENT_SCALE, "script returned a fraction; converted to %"
    within = abs(recomputed - v.value) <= tol
    return Comparison(v.name, v.value, recomputed, tol, within,
                      SEVERITY_ROUNDING if within else severity(v, recomputed, tol), note)
