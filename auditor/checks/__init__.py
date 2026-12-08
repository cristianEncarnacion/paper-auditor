"""
Module B: deterministic statistical forensics (no LLM): free, instant and explainable.

    run_checks(store, claims) -> list[Finding]

Each check lives in its own file, exposes `NAME` and `check(store, claims)`, and is listed in
CHECK_MODULES. A check that crashes is logged and skipped; it never sinks the others.

@author Cristian Encarnacion
"""
from __future__ import annotations

import importlib
import logging
import re
import time

from auditor.checks.base import CheckFn
from auditor.checks.constants import LINK_COMMON_NUMBERS, LINK_MIN_NUMBER_DIGITS, LINK_MIN_SHARED_NUMBERS
from auditor.models import Claim, EvidenceStore, Finding, Verdict

logger = logging.getLogger(__name__)

# Order = priority. Modules that are not present yet are skipped with a log line.
CHECK_MODULES = ["statcheck", "ci_check", "groupdiff", "percent", "grim", "totals", "text_data", "corrections",
                 "injection"]
FINDING_ID_FORMAT = "B{index:02d}"
_NUMBER = re.compile(r"\d+(?:[.·]\d+)?")


def _load() -> list[tuple[str, CheckFn]]:
    checks = []
    for name in CHECK_MODULES:
        try:
            module = importlib.import_module(f"auditor.checks.{name}")
        except ImportError as exc:
            logger.info("Check module %s not available: %s", name, exc)
            continue
        checks.append((getattr(module, "NAME", name), module.check))
    return checks


CHECKS: list[tuple[str, CheckFn]] = _load()


def _distinctive_numbers(text: str) -> set[str]:
    """Numbers that identify a result: decimals, or integers with several digits ("2.44", "2434").
    Significance thresholds ("P < 0.001") are left out: every result in a paragraph carries one."""
    out = set()
    for m in _NUMBER.finditer(text or ""):
        token = m.group(0).replace("·", ".")
        if "." in token or len(token) > LINK_MIN_NUMBER_DIGITS:
            out.add(token.rstrip("0").rstrip(".") if "." in token else token)
    return out - LINK_COMMON_NUMBERS


def _link_claims(findings: list[Finding], claims: list[Claim]) -> None:
    """A finding concerns a claim made in a span it cites AND sharing a distinctive number with it
    (two for a contradiction that has two: one shared df or sample size links unrelated results).
    Sharing the span alone is not enough: a span often holds several results, and a check
    "Contradicted" overrides the judge's verdict for every linked claim."""
    for f in findings:
        cited = {c.span_id for c in f.citations}
        f_numbers = _distinctive_numbers(" ".join([f.expected or ""] + [c.quote for c in f.citations]))
        # a contradiction can override a verdict, so it needs the stronger tie
        strict = f.status == Verdict.CONTRADICTED
        needed = max(1, min(LINK_MIN_SHARED_NUMBERS, len(f_numbers))) if strict else 1
        linked = []
        for c in claims:
            if not cited & (set(c.span_ids) | {v.span_id for v in c.reported_values}):
                continue
            c_numbers = _distinctive_numbers(" ".join([c.quote, c.text] + [f"{v.value:g}" for v in c.reported_values]))
            if len(f_numbers & c_numbers) >= needed:
                linked.append(c.claim_id)
        f.claim_ids = sorted(set(f.claim_ids) | set(linked), key=lambda x: (len(x), x))


def _dedupe(findings: list[Finding]) -> list[Finding]:
    """Same result found in overlapping spans -> one finding with every distinct citation."""
    merged: dict[tuple, Finding] = {}
    out = []
    for f in findings:
        key = (f.source, f.status, f.summary, f.expected, f.observed)
        if key not in merged:
            merged[key] = f
            out.append(f)
            continue
        known = {(c.span_id, c.quote) for c in merged[key].citations}
        merged[key].citations += [c for c in f.citations if (c.span_id, c.quote) not in known]
    return out


def run_checks(store: EvidenceStore, claims: list[Claim]) -> list[Finding]:
    findings: list[Finding] = []
    for name, check in CHECKS:
        start = time.perf_counter()
        try:
            found = check(store, claims)
        except Exception:
            logger.exception("Check %s failed; skipped", name)
            continue
        logger.info("check:%s -> %d finding(s) in %.3f s", name, len(found), time.perf_counter() - start)
        findings += found
    findings = _dedupe(findings)
    _link_claims(findings, claims)
    for i, f in enumerate(findings, 1):
        f.finding_id = FINDING_ID_FORMAT.format(index=i)
    return findings
