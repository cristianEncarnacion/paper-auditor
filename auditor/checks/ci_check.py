"""
Confidence interval checks for reported estimates.

  * centre: a ratio (OR/HR/RR) must sit at the geometric centre of its CI (log scale); a linear
    estimate (difference, AUC, c-statistic, mean) at the arithmetic centre;
  * CI ↔ p (ratios): SE = (ln hi − ln lo) / (2·z_level), z = ln(est) / SE, p = 2·Φ(−|z|);
    significance must agree with whether the CI excludes 1, and p must be close to the reported p.

Table rows with an unlabelled number after the CI ("1.11 (0.90–1.36) 0.32") are only reported
when consistent (aggregated per span): an unlabelled column is never enough to accuse.

@author Cristian Encarnacion
"""
from __future__ import annotations

import itertools
import logging
import math

from scipy import stats as st

from auditor.checks.base import cite, fmt, make_finding, text_spans
from auditor.checks.constants import (
    ALPHA,
    ASYMMETRIC_CI_METHODS,
    CI_CENTER_SLACK_LINEAR,
    CI_CENTER_SLACK_LOG,
    CI_LEVEL_Z,
    CI_P_FACTOR,
    DEFAULT_CI_LEVEL,
    LINK_CHARS,
    LOOKBACK_CHARS,
    MULTIPLICITY_P,
    SEVERITY_CONCLUSION,
    SEVERITY_MAJOR,
    SEVERITY_MINOR,
)
from auditor.checks.parse import Estimate, parse_estimates
from auditor.checks.statcheck import reported_significance
from auditor.models import Citation, Claim, EvidenceStore, Finding, Verdict

logger = logging.getLogger(__name__)

NAME = "ci"
RATIO_NULL = 1.0
MIN_ROWS_TO_AGGREGATE = 2


def _corners(e: Estimate) -> list[tuple[float, float, float]]:
    return list(itertools.product(e.est.bounds(), e.lo.bounds(), e.hi.bounds()))


def centre_ok(e: Estimate, scale: str) -> bool:
    (elo, ehi), (llo, lhi), (hlo, hhi) = e.est.bounds(), e.lo.bounds(), e.hi.bounds()
    if scale == "ratio":
        if min(elo, llo, hlo) <= 0:
            return False
        mid = ((math.log(llo) + math.log(hlo)) / 2, (math.log(lhi) + math.log(hhi)) / 2)
        est = (math.log(elo), math.log(ehi))
        slack = CI_CENTER_SLACK_LOG
    else:
        mid = ((llo + hlo) / 2, (lhi + hhi) / 2)
        est = (elo, ehi)
        slack = CI_CENTER_SLACK_LINEAR * (e.hi.value - e.lo.value) / 2
    return est[0] <= mid[1] + slack and mid[0] - slack <= est[1]


def p_from_ratio_ci(e: Estimate) -> tuple[float, float]:
    z_level = CI_LEVEL_Z.get(e.level, CI_LEVEL_Z[DEFAULT_CI_LEVEL])
    ps = []
    for est, lo, hi in _corners(e):
        if min(est, lo, hi) <= 0 or hi <= lo:
            continue
        se = (math.log(hi) - math.log(lo)) / (2 * z_level)
        ps.append(float(2 * st.norm.sf(abs(math.log(est)) / se)))
    return (min(ps), max(ps)) if ps else (float("nan"), float("nan"))


def _excludes_null(e: Estimate) -> bool | None:
    """True/False when rounding cannot change the answer, None when it can."""
    (llo, lhi), (hlo, hhi) = e.lo.bounds(), e.hi.bounds()
    if llo > RATIO_NULL or hhi < RATIO_NULL:
        return True
    if lhi < RATIO_NULL < hlo:
        return False
    return None


def _p_ok(e: Estimate, computed: tuple[float, float]) -> tuple[bool, bool]:
    """(consistent, significance_flip)"""
    reported = e.p.interval()
    excludes = _excludes_null(e)
    rep_sig = reported_significance(e.p.op, e.p.value.value)
    comparable = excludes is not None and rep_sig is not None and e.level == DEFAULT_CI_LEVEL
    borderline = e.p.op == "=" and e.p.value.bounds()[0] <= ALPHA <= e.p.value.bounds()[1]
    if comparable and excludes != rep_sig and not borderline:
        return False, True
    lo, hi = computed[0] / CI_P_FACTOR, computed[1] * CI_P_FACTOR
    return reported[0] <= hi and lo <= reported[1], False


def _describe(e: Estimate) -> str:
    p = f", p {e.p.op} {e.p.value.text}" if e.p else ""
    return f"{e.est.text} ({e.level}% CI {e.lo.text}–{e.hi.text}){p}"


def check(store: EvidenceStore, claims: list[Claim]) -> list[Finding]:
    findings: list[Finding] = []
    for span in text_spans(store):
        consistent_rows: list[Citation] = []
        for e in parse_estimates(span.text):
            scales = [e.scale] if e.scale != "unknown" else ["ratio", "linear"]
            fits = [s for s in scales if centre_ok(e, s)]
            context = span.text[max(0, e.start - LOOKBACK_CHARS):e.end]
            if not fits and ASYMMETRIC_CI_METHODS.search(context):
                continue  # bootstrap / exact / profile CIs need not be centred
            citation = cite(span, e.start, e.end)
            if not fits:
                if e.scale != "unknown":  # unknown measure: no basis to accuse
                    centre = "geometric" if e.scale == "ratio" else "arithmetic"
                    middle = (math.sqrt(e.lo.value * e.hi.value) if e.scale == "ratio"
                              else (e.lo.value + e.hi.value) / 2)
                    findings.append(make_finding(
                        NAME, Verdict.CONTRADICTED,
                        f"The estimate {e.est.text} is not at the {centre} centre of its CI "
                        f"{e.lo.text}–{e.hi.text}.", [citation], _describe(e),
                        f"CI centre = {fmt(middle)}", severity=SEVERITY_MINOR))
                continue
            ratio = "ratio" in fits and e.lo.value > 0
            # a p corrected for multiple comparisons is not the p of this interval: only the centre is checked
            adjusted = bool(MULTIPLICITY_P.search(span.text[max(0, e.start - LOOKBACK_CHARS):e.end + LINK_CHARS]))
            if e.p is None or not ratio or adjusted:
                if e.p_labeled or e.ci_labeled or e.scale != "unknown":
                    findings.append(make_finding(
                        NAME, Verdict.VERIFIED, f"The estimate {e.est.text} is centred in its CI "
                        f"({'log' if fits[0] == 'ratio' else 'linear'} scale).", [citation], _describe(e),
                        "estimate consistent with CI centre", severity=SEVERITY_MINOR))
                continue
            computed = p_from_ratio_ci(e)
            if math.isnan(computed[0]):
                continue
            ok, flip = _p_ok(e, computed)
            observed = f"p recomputed from the CI ≈ {fmt(computed[0])}–{fmt(computed[1])}"
            if ok:
                if e.p_labeled:
                    findings.append(make_finding(NAME, Verdict.VERIFIED,
                                                 f"Estimate, CI and p agree for {_describe(e)}.",
                                                 [citation], _describe(e), observed, severity=SEVERITY_MINOR))
                else:
                    consistent_rows.append(citation)
            elif e.p_labeled:
                summary = (f"The reported p ({e.p.op} {e.p.value.text}) does not match the CI "
                           f"{e.lo.text}–{e.hi.text} of {e.est.text}, which implies p ≈ {fmt(computed[0])}"
                           + (" — the significance decision changes." if flip else "."))
                findings.append(make_finding(NAME, Verdict.CONTRADICTED, summary, [citation], _describe(e),
                                             observed, severity=SEVERITY_CONCLUSION if flip else SEVERITY_MAJOR))
            else:
                logger.debug("Unlabelled p after CI not consistent; ignored: %s", _describe(e))
        if len(consistent_rows) >= MIN_ROWS_TO_AGGREGATE:
            findings.append(make_finding(
                NAME, Verdict.VERIFIED,
                f"{len(consistent_rows)} table rows: estimate, 95% CI and p value are mutually consistent "
                f"(p recomputed from the CI on the log scale).", consistent_rows,
                f"{len(consistent_rows)} rows with ratio, CI and p", "all consistent", severity=SEVERITY_MINOR))
    return findings
