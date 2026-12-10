"""
Module C orchestration: plan → write script → run isolated → repair once → compare.

    reproduce(store, claims, paper_dir, out_dir, llm) -> (list[ReproAttempt], list[Finding])

Only QUANTITATIVE claims with reported values are considered, and only when the folder holds
data files (otherwise no model is called). Claims run in parallel. Every Finding cites the span
where the paper reports the number and a COMPUTED span `repro/claim_<id>.py#OUT` holding the
script's JSON output, which is added to the store.

@author Cristian Encarnacion
"""
from __future__ import annotations

import json
import logging
import math
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Optional

from auditor.checks.base import cite
from auditor.checks.constants import NUM
from auditor.checks.parse import to_number
from auditor.constants import FETCHED_SUBDIR, SCRIPT_LOG_SUFFIX, SCRIPT_OUTPUT
from auditor.evidence import put_spans
from auditor.llm import TIER_CODE, TIER_PLAN, LLMProtocol
from auditor.models import Citation, Claim, ClaimType, EvidenceStore, Finding, ReproAttempt, Span, SpanKind, Verdict
from auditor.reproduce.compare import SEVERITY_ROUNDING, Comparison, compare, match_key
from auditor.reproduce.prompts import (
    PLAN_SYSTEM,
    REPAIR_SYSTEM,
    SCRIPT_SYSTEM,
    data_tables,
    has_relevant_table,
    header,
    method_spans,
    plan_prompt,
    repair_prompt,
    script_prompt,
)
from auditor.reproduce.sandbox import RunResult, run_script
from auditor.verify.retrieval import SpanIndex

logger = logging.getLogger(__name__)

MAX_WORKERS = 6
UNSAFE_CODE = re.compile(r"\b(?:pickle|cPickle|dill|joblib|marshal|shelve)\b|read_pickle|allow_pickle\s*=\s*True|"
                         r"\beval\s*\(|\bexec\s*\(|__import__|\bos\.system\b|\bsubprocess\b|\bctypes\b|"
                         r"\brunpy\b|\bimportlib\b")
MAX_CLAIMS = 8                    # cost/time cap per paper (headline claims first)
MAX_REPAIRS = 1
SCRIPT_MAX_TOKENS = 6000
PLAN_MAX_TOKENS = 1500
REPRO_DIR = "repro"
SCRIPT_NAME = "claim_{claim_id}.py"
LOG_SUFFIX = SCRIPT_LOG_SUFFIX
OUT_FRAGMENT = SCRIPT_OUTPUT
SOURCE = "repro"
ERROR_TAIL_CHARS = 3000
JSON_VALUE = r"\s*:\s*[^,}\]]+"   # the scalar after a JSON key
NO_JSON_LINE = "The script printed no final JSON line.\n"
STDOUT_TAIL_CHARS = 1500
QUOTE_CONTEXT = 30
NO_DATA_REASON = "not attempted: the folder holds no data files"
OVER_CAP_REASON = f"not attempted: limit of {MAX_CLAIMS} re-analyses per paper"
PRINTED_NUMBER = re.compile(NUM)   # "1,005", "0·61", ".61", "4.6×10−5"
MAX_QUOTE_CHARS = 300
MIN_QUOTE_CHARS = 12
_CODE_FENCE = re.compile(r"^```(?:python)?\s*|\s*```$")
_SAFE_ID = re.compile(r"[^A-Za-z0-9_-]+")
# Secrets a script might print (read from a file) never reach the dossier.
_SECRET = re.compile(r"sk-[A-Za-z0-9_-]{8,}|(?i:api[_-]?key|token|secret|password)\s*[=:]\s*\S+")
REDACTED = "[redacted]"
SCRIPT_MUST_USE = "sys.argv"      # a script that never reads the folder only echoes numbers


@dataclass
class ClaimResult:
    attempt: ReproAttempt
    finding: Optional[Finding] = None
    computed_span: Optional[Span] = None
    comparisons: list[Comparison] = field(default_factory=list)


# --------------------------------------------------------------------------- helpers
def candidate_claims(claims: list[Claim]) -> list[Claim]:
    """Every claim that reports a number can be recomputed in principle; headline and quantitative first."""
    chosen = [c for c in claims if c.reported_values]
    return sorted(chosen, key=lambda c: (c.importance, c.type != ClaimType.QUANTITATIVE))


def unsafe_reason(code: str) -> Optional[str]:
    """Generated scripts must never deserialize code-carrying formats or build code at run time."""
    match = UNSAFE_CODE.search(code)
    return f"the generated script used a forbidden construct ({match.group(0).strip()})" if match else None


def file_ids(claims: list[Claim]) -> dict[str, str]:
    """Safe, unique (also case-insensitively) file stem per claim id."""
    out: dict[str, str] = {}
    used: set[str] = set()
    for c in claims:
        base = _SAFE_ID.sub("_", c.claim_id) or "claim"
        cid, i = base, 2
        while cid.lower() in used:
            cid, i = f"{base}_{i}", i + 1
        used.add(cid.lower())
        out[c.claim_id] = cid
    return out


def scrub(text: str) -> str:
    return _SECRET.sub(REDACTED, text)


def unique_names(claim: Claim) -> Claim:
    """Two reported values with the same name ("frequency" for cases and controls) get numbered."""
    seen: dict[str, int] = {}
    values = []
    for v in claim.reported_values:
        key = v.name.strip().lower()
        seen[key] = seen.get(key, 0) + 1
        values.append(v if seen[key] == 1 else v.model_copy(update={"name": f"{v.name} ({seen[key]})"}))
    return claim.model_copy(update={"reported_values": values})


def parse_output(stdout: str) -> Optional[dict[str, Any]]:
    """The last stdout line that is a JSON object with a "recomputed" mapping."""
    for line in reversed([row.strip() for row in stdout.splitlines() if row.strip()]):
        if not line.startswith("{"):
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and isinstance(data.get("recomputed"), dict):
            values: dict[str, float] = {}
            for k, v in data["recomputed"].items():
                if isinstance(v, bool):      # "p value": true is an answer, not a number
                    continue
                try:
                    number = float(v)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(number):
                    values[str(k)] = number
            return {"recomputed": values, "exact": data.get("exact") is True,
                    "notes": scrub(str(data.get("notes", ""))), "line": scrub(line)}
    return None


def _code(raw: Any) -> str:
    code = raw.get("code") if isinstance(raw, dict) else None
    return _CODE_FENCE.sub("", code.strip()) if isinstance(code, str) and code.strip() else ""


def _cite_number(span: Span, value: float) -> Citation:
    """Quote the printed number inside the span where the paper reports it, with the words around it."""
    for m in PRINTED_NUMBER.finditer(span.text):
        try:
            printed = to_number(m.group(0)).value
        except (ValueError, OverflowError):
            continue
        if math.isclose(printed, value, rel_tol=1e-9, abs_tol=1e-12):
            return cite(span, m.start() - QUOTE_CONTEXT, m.end() + QUOTE_CONTEXT)
    return Citation(span_id=span.id, quote=span.text[:MAX_QUOTE_CHARS].strip())


def _shorten(text: str, limit: int = MAX_QUOTE_CHARS) -> str:
    """At most `limit` characters, cut between words."""
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0] + " …"


def _cite_output(span: Span, names: list[str]) -> Citation:
    """Quote `"name": value` from the script's output line, for the first of `names` found in it."""
    for name in names:
        for key in (json.dumps(name, ensure_ascii=False), json.dumps(name)):
            match = re.search(re.escape(key) + JSON_VALUE, span.text)
            if match:
                return Citation(span_id=span.id, quote=match.group(0)[:MAX_QUOTE_CHARS])
    return Citation(span_id=span.id, quote=span.text[:MAX_QUOTE_CHARS])


def _fmt(x: Optional[float]) -> str:
    return "—" if x is None else f"{x:.6g}"


# --------------------------------------------------------------------------- one claim
class Reproducer:
    def __init__(self, store: EvidenceStore, paper_dir: Path, out_dir: Path, llm: LLMProtocol):
        self.store, self.paper_dir, self.out_dir, self.llm = store, Path(paper_dir), Path(out_dir), llm
        self.index = SpanIndex(store)
        self.repro_dir = self.out_dir / REPRO_DIR
        self.today = date.today().isoformat()

    def _ask(self, system: str, user: str, tier: str, max_tokens: int) -> Any:
        try:
            return self.llm.complete_json(system, user, tier=tier, max_tokens=max_tokens)
        except Exception as exc:  # one failing claim must not sink the others
            logger.warning("Model call failed: %s", exc)
            return None

    def _run(self, script: Path, code: str, claim: Claim) -> RunResult:
        methods = method_spans(self.store, claim, self.index)
        downloaded = (self.out_dir / FETCHED_SUBDIR).is_dir()
        script.write_text(header(claim, methods, self.today, downloaded).replace("{script}", script.name) + code + "\n",
                          encoding="utf-8")
        return run_script(script, self.paper_dir, fetched=self.out_dir / FETCHED_SUBDIR)

    def _log(self, script: Path, results: list[RunResult]) -> None:
        parts = []
        for i, r in enumerate(results, 1):
            parts.append(f"=== attempt {i}: exit code {r.exit_code}, {r.seconds} s"
                         f"{' (timeout)' if r.timed_out else ''}\n--- stdout\n{r.stdout}\n--- stderr\n{r.stderr}")
        script.with_suffix(LOG_SUFFIX).write_text(scrub("\n\n".join(parts)), encoding="utf-8")

    def run(self, claim: Claim, cid: str) -> ClaimResult:
        claim = unique_names(claim)
        if not has_relevant_table(self.store, claim):
            return ClaimResult(ReproAttempt(claim_id=claim.claim_id, script_path="", ran=False,
                                            reported={v.name: v.value for v in claim.reported_values},
                                            error="no supplied data file relates to this claim"))
        rel_script = f"{REPRO_DIR}/{SCRIPT_NAME.format(claim_id=cid)}"
        reported = {v.name: v.value for v in claim.reported_values}

        plan = self._ask(PLAN_SYSTEM, plan_prompt(self.store, claim, self.index), TIER_PLAN, PLAN_MAX_TOKENS)
        if not isinstance(plan, dict) or not plan.get("reproducible"):
            reason = (plan or {}).get("reason") if isinstance(plan, dict) else None
            return ClaimResult(ReproAttempt(claim_id=claim.claim_id, script_path="", ran=False, reported=reported,
                                            error=f"not reproducible from the supplied files: "
                                                  f"{reason or 'no usable plan'}"))

        base = script_prompt(self.store, claim, self.index, plan)
        code = _code(self._ask(SCRIPT_SYSTEM, base, TIER_CODE, SCRIPT_MAX_TOKENS))
        if not code or SCRIPT_MUST_USE not in code:
            return ClaimResult(ReproAttempt(claim_id=claim.claim_id, script_path="", ran=False, reported=reported,
                                            error="the model did not return a script that reads the data folder"))
        if unsafe_reason(code):
            return ClaimResult(ReproAttempt(claim_id=claim.claim_id, script_path="", ran=False, reported=reported,
                                            error=unsafe_reason(code)))
        self.repro_dir.mkdir(parents=True, exist_ok=True)
        script = self.out_dir / rel_script
        results = [self._run(script, code, claim)]
        output = parse_output(results[-1].stdout) if results[-1].ok else None
        for _ in range(MAX_REPAIRS):
            if output is not None or results[-1].timed_out:
                break  # a timeout is not repaired: another 60 s would likely be wasted
            last = results[-1]
            error = scrub((last.stderr or "")[-ERROR_TAIL_CHARS:] or NO_JSON_LINE + last.stdout[-ERROR_TAIL_CHARS:])
            fixed = _code(self._ask(REPAIR_SYSTEM, repair_prompt(base, code, error), TIER_CODE, SCRIPT_MAX_TOKENS))
            if not fixed or SCRIPT_MUST_USE not in fixed or unsafe_reason(fixed):
                break
            code = fixed
            results.append(self._run(script, code, claim))
            output = parse_output(results[-1].stdout) if results[-1].ok else None
        self._log(script, results)
        last = results[-1]
        seconds = round(sum(r.seconds for r in results), 2)
        attempt = ReproAttempt(claim_id=claim.claim_id, script_path=rel_script, ran=output is not None,
                               exit_code=last.exit_code, stdout_tail=scrub(last.stdout[-STDOUT_TAIL_CHARS:]),
                               reported=reported, seconds=seconds)
        if output is None:
            attempt.error = scrub("timeout" if last.timed_out else
                                  (last.stderr.strip().splitlines() or ["no JSON output"])[-1])[:MAX_QUOTE_CHARS]
            finding = Finding(finding_id=f"R-{cid}", source=SOURCE, claim_ids=[claim.claim_id],
                              status=Verdict.CANNOT_BE_ASSESSED, artifact=rel_script, severity=SEVERITY_ROUNDING,
                              summary=f"The re-analysis script for {claim.claim_id} failed after "
                                      f"{len(results)} attempt(s): {attempt.error}",
                              expected=", ".join(f"{k} = {v:g}" for k, v in reported.items()))
            return ClaimResult(attempt, finding)
        return self._compare(claim, cid, rel_script, attempt, output)

    def _compare(self, claim: Claim, cid: str, rel_script: str, attempt: ReproAttempt,
                 output: dict[str, Any]) -> ClaimResult:
        recomputed: dict[str, float] = output["recomputed"]
        comparisons: list[Comparison] = []
        for v in claim.reported_values:
            key = match_key(v.name, recomputed)   # no match: not compared (a p value is not an accuracy)
            span = self.store.get(v.span_id)
            comparisons.append(compare(v, recomputed.get(key) if key else None, span.text if span else ""))
        attempt.recomputed = {c.name: c.recomputed for c in comparisons if c.recomputed is not None}
        checked = [c for c in comparisons if c.within is not None]
        computed = Span(id=f"{rel_script}#{OUT_FRAGMENT}", kind=SpanKind.COMPUTED, file=rel_script,
                        label=f"Re-analysis of {claim.claim_id}", text=output["line"])
        if not checked:
            attempt.within_tolerance = None
            finding = Finding(finding_id=f"R-{cid}", source=SOURCE, claim_ids=[claim.claim_id],
                              status=Verdict.CANNOT_BE_ASSESSED, artifact=rel_script, severity=SEVERITY_ROUNDING,
                              summary=f"The script ran but returned none of the reported values of {claim.claim_id}.",
                              observed=output["line"][:MAX_QUOTE_CHARS],
                              citations=[Citation(span_id=computed.id, quote=computed.text[:MAX_QUOTE_CHARS])])
            return ClaimResult(attempt, finding, computed, comparisons)
        wrong = [c for c in checked if not c.within]
        attempt.within_tolerance = not wrong
        status = Verdict.CONTRADICTED if wrong else Verdict.VERIFIED
        if wrong and not output["exact"]:
            # The script itself says the data or method only approximate the paper's analysis:
            # a different number is then expected and proves nothing.
            status = Verdict.CANNOT_BE_ASSESSED
        severity = min((c.severity for c in wrong), default=SEVERITY_ROUNDING)
        expected = "; ".join(f"{c.name} = {_fmt(c.reported)}" for c in checked)
        observed = "; ".join(f"{c.name} = {_fmt(c.recomputed)} (tolerance ±{c.tolerance:.2g}"
                             f"{', ' + c.note if c.note else ''})" for c in checked)
        if wrong and status == Verdict.CANNOT_BE_ASSESSED:
            summary = (f"An approximate re-analysis (the supplied data or method differ from the paper's, "
                       f"see the script notes) gives {', '.join(c.name for c in wrong)} = "
                       f"{', '.join(_fmt(c.recomputed) for c in wrong)} vs reported "
                       f"{', '.join(_fmt(c.reported) for c in wrong)}; this does not show an error.")
        elif wrong:
            summary = (f"Re-running the analysis on the supplied data does not reproduce "
                       f"{', '.join(c.name for c in wrong)}: reported {', '.join(_fmt(c.reported) for c in wrong)}, "
                       f"recomputed {', '.join(_fmt(c.recomputed) for c in wrong)}.")
        elif not output["exact"]:
            summary = (f"An approximate re-analysis (the supplied data or method differ from the paper's, "
                       f"see the script notes) gives {', '.join(c.name for c in checked)} within rounding of the "
                       f"reported values; it is consistent with the claim, not a reproduction of it.")
        else:
            summary = (f"Re-running the analysis on the supplied data reproduces "
                       f"{', '.join(c.name for c in checked)} within rounding.")
        missing = [c.name for c in comparisons if c.within is None]
        if missing:
            summary += f" Not recomputed: {', '.join(missing)}."
        if output["notes"]:
            observed += f". Script notes: {_shorten(output['notes'])}"
        citations: list[Citation] = []
        for v in claim.reported_values:
            span = self.store.get(v.span_id)
            if span and all(c.span_id != span.id for c in citations):
                citations.append(_cite_number(span, v.value))
        keys = {v.name: match_key(v.name, recomputed) or v.name for v in claim.reported_values}
        citations.append(_cite_output(computed, [keys.get(c.name, c.name) for c in wrong or checked]))
        finding = Finding(finding_id=f"R-{cid}", source=SOURCE, claim_ids=[claim.claim_id], status=status,
                          summary=summary, expected=expected, observed=observed, citations=citations,
                          artifact=rel_script, approximate=not output["exact"],
                          severity=severity if status == Verdict.CONTRADICTED else SEVERITY_ROUNDING)
        return ClaimResult(attempt, finding, computed, comparisons)


# --------------------------------------------------------------------------- entry point
def _not_attempted(claim: Claim, reason: str) -> ReproAttempt:
    """A candidate claim that was not recomputed, with the reason the dossier will print."""
    return ReproAttempt(claim_id=claim.claim_id, script_path="", ran=False,
                        reported={v.name: v.value for v in claim.reported_values}, error=reason)


def reproduce(store: EvidenceStore, claims: list[Claim], paper_dir: Path, out_dir: Path,
              llm: LLMProtocol) -> tuple[list[ReproAttempt], list[Finding]]:
    all_candidates = candidate_claims(claims)
    candidates, over_cap = all_candidates[:MAX_CLAIMS], all_candidates[MAX_CLAIMS:]
    if not candidates:
        logger.info("No quantitative claim with reported values: nothing to reproduce")
        return [], []
    if not data_tables(store):
        logger.info("No data files in the folder: reproduction skipped (no model calls)")
        return [_not_attempted(c, NO_DATA_REASON) for c in all_candidates], []
    worker = Reproducer(store, paper_dir, out_dir, llm)
    ids = file_ids(candidates)

    def safe(claim: Claim) -> ClaimResult:
        try:
            return worker.run(claim, ids[claim.claim_id])
        except Exception as exc:
            logger.exception("Reproduction of %s crashed", claim.claim_id)
            return ClaimResult(ReproAttempt(claim_id=claim.claim_id, script_path="", ran=False,
                                            error=f"{exc.__class__.__name__}: {exc}"))

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        results = list(pool.map(safe, candidates))
    attempts = [r.attempt for r in results] + [_not_attempted(c, OVER_CAP_REASON) for c in over_cap]
    findings = [r.finding for r in results if r.finding]
    new_spans = [r.computed_span for r in results if r.computed_span]
    put_spans(store, new_spans)
    logger.info("Reproduction: %d candidate claim(s), %d ran, %d finding(s)",
                len(candidates), sum(a.ran for a in attempts), len(findings))
    return attempts, findings
