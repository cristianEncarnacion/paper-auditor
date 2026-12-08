"""
Statistics parser: finds reported statistics in span text, with their exact character offsets
so every Finding can quote the source verbatim.

Recognised: t(df)=x, F(df1,df2)=x, χ²(df)=x / chi-square, z=x, r(df)=x, p =/</>, ratio or linear
estimates with 95% CI ("1.23 (95% CI 1.05–1.44)", "[1.05, 1.44]", "1.05 to 1.44", table cells
"1.11 (0.90–1.36) 0.32"), mean ± SD/SE with n, proportions with n/N ("41 of 605 (6.8%)",
"6.8% (41/605)"), thousands separators, unicode dashes and minus signs, the Lancet "·" decimal
point and scientific notation (1.2×10−5, 1.2e-5).

@author Cristian Encarnacion
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Optional

from auditor.checks.constants import (
    APPROX_WORDS,
    DASH,
    DASH_ALT,
    LINEAR_WORDS,
    LINK_CHARS,
    LOOKBACK_CHARS,
    MAX_NUMBER,
    N_AFTER,
    N_BEFORE,
    NUM,
    OCR_PLUS_MINUS,
    RATIO_WORDS,
    SENTENCE_END,
)

_SCI = re.compile(r"^(.*?)\s?(?:[×x]\s?10\s?\^?\s?([-−–]?)\s?(\d+)|[eE]([-−–]?)(\d+))$")
_P_TEN = r"10\s?[-−–]\s?\d+"     # "P < 10−47" (superscript lost)


# --------------------------------------------------------------------------- numbers
@dataclass(frozen=True)
class Number:
    value: float
    text: str
    decimals: int            # decimals of the mantissa as printed (for rounding intervals)
    exponent: int = 0        # power of ten in scientific notation

    def bounds(self) -> tuple[float, float]:
        """Interval of true values that print as `text`."""
        half = 0.5 * 10 ** (-self.decimals) * 10 ** self.exponent
        return self.value - half, self.value + half


def to_number(text: str) -> Number:
    raw = text.strip()
    s = raw.replace("−", "-").replace("–", "-").replace("·", ".").replace(" ", "")
    exponent = 0
    m = _SCI.match(s)
    if m:
        sign = m.group(2) if m.group(3) is not None else m.group(4)
        digits = m.group(3) if m.group(3) is not None else m.group(5)
        exponent = int(digits) * (-1 if sign else 1)
        s = m.group(1)
    s = s.replace(",", "")
    decimals = len(s.split(".", 1)[1]) if "." in s else 0
    try:
        value = float(s) * 10.0 ** exponent
    except OverflowError as exc:
        raise ValueError(f"number out of range: {raw}") from exc
    if not math.isfinite(value) or abs(value) > MAX_NUMBER:
        raise ValueError(f"number out of range: {raw}")
    return Number(value=value, text=raw, decimals=decimals, exponent=exponent)


def p_number(text: str) -> Number:
    """p values: also "10−47" meaning 10^-47."""
    m = re.fullmatch(r"10\s?[-−–]\s?(\d+)", text.strip())
    if m:
        exp = -int(m.group(1))
        return Number(value=10.0 ** exp, text=text.strip(), decimals=0, exponent=exp)
    return to_number(text)


# --------------------------------------------------------------------------- parsed items
@dataclass
class Item:
    start: int
    end: int


@dataclass
class PValue(Item):
    op: str                     # "=", "<", ">", "<=", ">="
    value: Number

    def interval(self) -> tuple[float, float]:
        lo, hi = self.value.bounds()
        if self.op in ("<", "<="):
            return 0.0, self.value.value
        if self.op in (">", ">="):
            return self.value.value, 1.0
        return max(lo, 0.0), min(hi, 1.0)


@dataclass
class TestStat(Item):
    kind: str                   # "t", "F", "chi2", "z", "r"
    value: Number
    df1: Optional[float] = None
    df2: Optional[float] = None
    p: Optional[PValue] = None


@dataclass
class Estimate(Item):
    est: Number
    lo: Number
    hi: Number
    level: int = 95
    scale: str = "unknown"      # "ratio" | "linear" | "unknown"
    p: Optional[PValue] = None
    p_labeled: bool = False     # True: "P = 0.03"; False: bare number after the CI in a table row
    ci_labeled: bool = False    # True: "(95% CI ...)"; False: bare "(lo-hi)" table cell


@dataclass
class PlusMinus(Item):
    mean: Number
    pm: Number
    n: Optional[int] = None
    ocr_alias: bool = False


@dataclass
class Proportion(Item):
    n: int
    total: int
    pct: Optional[Number] = None
    approx: bool = False        # "nearly 50% (9 of 19)": not checkable to the decimal


@dataclass
class Parsed:
    stats: list[TestStat] = field(default_factory=list)
    pvalues: list[PValue] = field(default_factory=list)
    estimates: list[Estimate] = field(default_factory=list)
    plus_minus: list[PlusMinus] = field(default_factory=list)
    proportions: list[Proportion] = field(default_factory=list)


# --------------------------------------------------------------------------- regexes
_P = re.compile(r"(?<![A-Za-z])[pP]\s*(?:value\s*)?(=|<|>|≤|≥|<=|>=)\s*(" + _P_TEN + "|" + NUM + ")")
_DF = r"(\d+(?:[.·]\d+)?)"
_STATS = [
    ("t", re.compile(r"(?<![A-Za-z])t\s*\(\s*" + _DF + r"\s*\)\s*=\s*(" + NUM + ")")),
    ("F", re.compile(r"(?<![A-Za-z])F\s*\(\s*" + _DF + r"\s*,\s*" + _DF + r"\s*\)\s*=\s*(" + NUM + ")")),
    ("chi2", re.compile(r"(?:χ\s*2|χ²|[Cc]hi[- ]?squared?|X2)\s*\(\s*" + _DF
                        + r"(?:\s*,\s*[Nn]\s*=\s*[\d,]+)?\s*\)\s*=\s*(" + NUM + ")")),
    ("r", re.compile(r"(?<![A-Za-z])r\s*\(\s*" + _DF + r"\s*\)\s*=\s*(" + NUM + ")")),
    ("z", re.compile(r"(?<![A-Za-z])[zZ]\s*=\s*(" + NUM + ")")),
]
_CI_LABELED = re.compile(
    r"(?P<est>" + NUM + r")(?P<gap>[^()\d]{0,40}?)\(\s*(?P<lvl>9[059])\s*%\s*"
    r"(?:CI|C\.I\.|confidence interval|credible interval)(?:\s*\[CI\])?\s*[,:]?\s*"
    r"(?P<lo>" + NUM + ")" + DASH + r"(?P<hi>" + NUM + r")\s*\)")
_CI_BARE = re.compile(r"(?P<est>" + NUM + r")\s*[(\[]\s*(?P<lo>" + NUM + r")\s*(?:" + DASH_ALT + r"|,)\s*"
                      r"(?P<hi>" + NUM + r")\s*[)\]]")
_AFTER_CI_P = re.compile(r"\s*(?:[,;]\s*)?(?:(?P<lab>[pP]\s*(?:value\s*)?(?P<op>=|<|>|≤|≥)\s*)|(?P<bop><)?)"
                         r"(?P<p>" + _P_TEN + "|" + NUM + r")(?!\s*[(\[%])")
_PM = re.compile(r"(?P<mean>" + NUM + r")\s*(?:±|\+/-|\+-|(?P<ocr>" + OCR_PLUS_MINUS + r"))\s*(?P<pm>" + NUM + ")")
_SUBJECT_GAP = r"(?:\s+[A-Za-z][A-Za-z-]*){0,3}"   # "52 of 60 app-group students (78%)"
_PROPS = [
    # 41 of 605 (6.8%)   |  41/605 (6.8%)   |  52 of 60 students (78%)
    re.compile(r"(?P<n>\d[\d,]*)\s*(?:of|/|out of)\s*(?P<N>\d[\d,]*)" + _SUBJECT_GAP
               + r"\s*\(\s*(?P<pct>" + NUM + r")\s*%\s*\)"),
    # 6.8% (41/605)  |  6.8% (41 of 605)
    re.compile(r"(?P<pct>" + NUM + r")\s*%\s*\(\s*(?:n\s*=\s*)?(?P<n>\d[\d,]*)\s*(?:of|/|out of)\s*"
               r"(?P<N>\d[\d,]*)\s*\)"),
    # (9 of 19) with no percentage
    re.compile(r"(?<![\d.])(?P<n>\d[\d,]*)\s+(?:of|out of)\s+(?P<N>\d[\d,]*)(?![\d.])"),
]


def _int(text: str) -> int:
    return int(text.replace(",", ""))


def _overlaps(a: Item, items: list[Item]) -> bool:
    return any(a.start < b.end and b.start < a.end for b in items)


def _scale(text: str, start: int) -> str:
    before = text[max(0, start - LOOKBACK_CHARS):start]
    ratio, linear = RATIO_WORDS.search(before), LINEAR_WORDS.search(before)
    if ratio and linear:
        return "unknown"   # "hazard ratio for weight change": both scales are tried and none is accused
    if ratio:
        return "ratio"
    if linear:
        return "linear"
    # a table whose header names the measure (same span)
    if RATIO_WORDS.search(text) and not LINEAR_WORDS.search(text):
        return "ratio"
    return "unknown"


def _n_before(text: str, start: int, floor: int = 0) -> Optional[int]:
    """Group size named shortly before `start`, never looking past `floor` (the previous value)."""
    window = text[max(floor, start - LOOKBACK_CHARS // 2):start]
    found = list(N_BEFORE.finditer(window))
    if not found:
        return None
    m = found[-1]
    return _int(m.group(1) or m.group(2))


# --------------------------------------------------------------------------- public API
def parse_pvalues(text: str) -> list[PValue]:
    out = []
    for m in _P.finditer(text):
        op = {"≤": "<=", "≥": ">="}.get(m.group(1), m.group(1))
        try:
            value = p_number(m.group(2))
        except ValueError:
            continue
        if 0 <= value.value <= 1:
            out.append(PValue(start=m.start(), end=m.end(), op=op, value=value))
    return out


def parse_stats(text: str, pvalues: Optional[list[PValue]] = None) -> list[TestStat]:
    pvalues = parse_pvalues(text) if pvalues is None else pvalues
    stats: list[TestStat] = []
    for kind, pattern in _STATS:
        for m in pattern.finditer(text):
            groups = m.groups()
            try:
                value = to_number(groups[-1])
            except ValueError:
                continue
            stat = TestStat(start=m.start(), end=m.end(), kind=kind, value=value)
            if kind == "F":
                stat.df1, stat.df2 = float(groups[0].replace("·", ".")), float(groups[1].replace("·", "."))
            elif kind != "z":
                stat.df1 = float(groups[0].replace("·", "."))
            if not _overlaps(stat, stats):
                stats.append(stat)
    stats.sort(key=lambda s: s.start)
    for i, stat in enumerate(stats):
        limit = stats[i + 1].start if i + 1 < len(stats) else len(text)
        stat.p = next((p for p in pvalues if stat.end <= p.start <= min(limit, stat.end + LINK_CHARS)
                       and not SENTENCE_END.search(text, stat.end, p.start)), None)
        if stat.p:
            stat.end = max(stat.end, stat.p.end)
    return stats


def parse_estimates(text: str) -> list[Estimate]:
    found: list[Estimate] = []
    for labeled, pattern in ((True, _CI_LABELED), (False, _CI_BARE)):
        for m in pattern.finditer(text):
            try:
                est, lo, hi = (to_number(m.group(g)) for g in ("est", "lo", "hi"))
            except ValueError:
                continue
            if not (lo.value <= est.value <= hi.value) or lo.value == hi.value:
                continue
            if not labeled and max(est.decimals, lo.decimals, hi.decimals) == 0:
                continue  # "(18-65)": a range of integers, not a CI
            item = Estimate(start=m.start(), end=m.end(), est=est, lo=lo, hi=hi,
                            level=int(m.group("lvl")) if labeled else 95, scale=_scale(text, m.start()),
                            ci_labeled=labeled)
            if _overlaps(item, found):
                continue
            after = _AFTER_CI_P.match(text, m.end())
            if after:
                try:
                    pv = p_number(after.group("p"))
                except ValueError:
                    pv = None
                if pv is not None and 0 <= pv.value <= 1:
                    op = after.group("op") or ("<" if after.group("bop") else "=")
                    op = {"≤": "<=", "≥": ">="}.get(op, op)
                    item.p = PValue(start=after.start("p"), end=after.end(), op=op, value=pv)
                    item.p_labeled = bool(after.group("lab"))
                    item.end = after.end()
            found.append(item)
    found.sort(key=lambda e: e.start)
    return found


def parse_plus_minus(text: str) -> list[PlusMinus]:
    out: list[PlusMinus] = []
    floor = 0
    for m in _PM.finditer(text):
        ocr = bool(m.group("ocr"))
        if ocr and ("." not in m.group("mean") or "." not in m.group("pm")):
            continue
        try:
            mean, pm = to_number(m.group("mean")), to_number(m.group("pm"))
        except ValueError:
            continue
        after = N_AFTER.match(text, m.end())
        n = _int(after.group(1)) if after else _n_before(text, m.start(), floor)
        out.append(PlusMinus(start=m.start(), end=m.end(), mean=mean, pm=pm, n=n, ocr_alias=ocr))
        floor = after.end() if after else m.end()
    return out


def parse_proportions(text: str) -> list[Proportion]:
    out: list[Proportion] = []
    for pattern in _PROPS:
        for m in pattern.finditer(text):
            n, total = _int(m.group("n")), _int(m.group("N"))
            if total <= 0 or n > total:
                continue
            pct = to_number(m.group("pct")) if "pct" in pattern.groupindex and m.group("pct") else None
            item = Proportion(start=m.start(), end=m.end(), n=n, total=total, pct=pct,
                              approx=bool(APPROX_WORDS.search(text[max(0, m.start() - 25):m.start()])))
            if not _overlaps(item, out):
                out.append(item)
    out.sort(key=lambda p: p.start)
    return out


def parse(text: str) -> Parsed:
    pvalues = parse_pvalues(text)
    return Parsed(stats=parse_stats(text, pvalues), pvalues=pvalues, estimates=parse_estimates(text),
                  plus_minus=parse_plus_minus(text), proportions=parse_proportions(text))


def decimals_half_unit(number: Number) -> float:
    return 0.5 * 10 ** (-number.decimals) * 10 ** number.exponent


def safe_log(x: float) -> float:
    return math.log(x) if x > 0 else float("-inf")
