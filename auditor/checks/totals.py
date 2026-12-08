"""
Check totals: components must add up.

(1) A data table with a Total / All / Overall row (constants.TOTAL_LABELS): per additive numeric
    column the component rows must sum to the total (tolerance: printed rounding of the parts).
(2) A numeric data column whose sum equals a sample size stated in the text ("2434 participants")
    -> Verified, with citations to both. Percentages stated right after that N are recomputed
    as column value / N; a clear mismatch is Contradicted.

Mean/rate/percent/score columns are never treated as additive. When unsure: no finding.

@author Cristian Encarnacion
"""
from __future__ import annotations

import logging
import re
from typing import Optional

from auditor.checks.base import cite, fmt, make_finding, text_spans
from auditor.checks.constants import PERCENT_SLACK_PP, SEVERITY_MAJOR, SEVERITY_MINOR, TOTAL_LABELS
from auditor.checks.parse import Number, to_number
from auditor.checks.text_data import DataRow, DataTable, cell_number, read_tables
from auditor.models import Claim, EvidenceStore, Finding, Span, Verdict

logger = logging.getLogger(__name__)
NAME = "totals"

# --------------------------------------------------------------------------- constants
SOFT_HYPHEN = "\ufffe"
NON_ADDITIVE_COLUMN = re.compile(
    r"mean|avg|average|median|rate|ratio|pct|percent|freq|prob|\bsd\b|\bse\b|p_?val|score|ci\d*|"
    r"lower|upper|min|max|odds|hazard|auc|stat|age|year|id", re.I)
COUNT_COLUMN = re.compile(r"count|\bn\b|^n_|_n$|number|cases|participants|patients|subjects|total", re.I)
MIN_COMPONENT_ROWS = 2
MIN_COLUMN_ROWS = 3               # a column of fewer rows summing to N is too easy a coincidence
MIN_STATED_N = 20                 # ignore tiny numbers when matching a column sum to a text N
MAX_STATED_N_WORDS = 2
SUBJECT_WORDS = (r"participants|patients|subjects|individuals|people|persons|samples|cases|controls|women|men|"
                 r"children|families|tumou?rs|donors|cohort")
STATED_N = re.compile(r"(?<![\d.,])(?P<n>\d{1,3}(?:,\d{3})+|\d{2,})\s+(?:[A-Za-z-]+\s+){0,"
                      + str(MAX_STATED_N_WORDS) + r"}?(?:" + SUBJECT_WORDS + r")\b", re.I)
PCT_AFTER = re.compile(r"(?<![\w.])(?P<pct>\d+(?:\.\d+)?)\s*%")
PCT_WINDOW = 400                  # chars after the stated N searched for its breakdown
MIN_BREAKDOWN = 2                 # at least this many rows to compare percentages
MIN_BREAKDOWN_CONTRADICT = 3      # a mismatch is reported only for breakdowns of >= this many parts


def _is_additive(col: str, values: list[Number]) -> bool:
    if NON_ADDITIVE_COLUMN.search(col) and not COUNT_COLUMN.search(col):
        return False
    return all(v.decimals == 0 for v in values) or bool(COUNT_COLUMN.search(col))


def _column_numbers(rows: list[DataRow], col: str) -> Optional[list[Number]]:
    out = []
    for row in rows:
        ref = row.cells.get(col)
        num = cell_number(ref.value) if ref else None
        if num is None:
            return None
        out.append(num)
    return out


# --------------------------------------------------------------------------- (1) total rows
def _total_findings(table: DataTable) -> list[Finding]:
    totals = [r for r in table.rows if any(TOTAL_LABELS.match(ref.value or "") for ref in r.cells.values()
                                           if cell_number(ref.value) is None)]
    if len(totals) != 1:
        return []
    total_row = totals[0]
    parts = [r for r in table.rows if r is not total_row]
    if len(parts) < MIN_COMPONENT_ROWS:
        return []
    out: list[Finding] = []
    checked: list[str] = []
    for col in table.columns:
        total = cell_number(total_row.cells[col].value) if col in total_row.cells else None
        comps = _column_numbers(parts, col)
        if total is None or comps is None or not _is_additive(col, comps + [total]):
            continue
        s = sum(c.value for c in comps)
        tol = 0.0 if all(v.decimals == 0 for v in comps + [total]) else (
            sum(0.5 * 10 ** (-c.decimals) for c in comps) + 0.5 * 10 ** (-total.decimals))
        checked.append(col)
        if abs(s - total.value) > tol + 1e-9:
            out.append(make_finding(
                NAME, Verdict.CONTRADICTED,
                f"Column '{col}': the {len(comps)} component rows add up to {fmt(s)}, but the total row says "
                f"{total.text}.", [total_row.cite(col)] + [parts[0].cite(col)], expected=total.text,
                observed=fmt(s), severity=SEVERITY_MAJOR))
    bad_cols = {f.summary.split("'")[1] for f in out}
    ok_cols = [c for c in checked if c not in bad_cols]
    if ok_cols and not out:
        out.append(make_finding(
            NAME, Verdict.VERIFIED,
            f"In {table.key[0]}, component rows add up to the total row in column(s): {', '.join(ok_cols)}.",
            [total_row.cite(c) for c in ok_cols[:2]], expected="components = total",
            observed="sums match", severity=SEVERITY_MINOR))
    return out


# --------------------------------------------------------------------------- (2) column sum = stated N
def _stated_ns(store: EvidenceStore) -> list[tuple[int, Span, str, int, int]]:
    found = []
    for span in text_spans(store):
        text = span.text.replace(SOFT_HYPHEN, " ")
        for m in STATED_N.finditer(text):
            n = int(m.group("n").replace(",", ""))
            if n >= MIN_STATED_N:
                found.append((n, span, text, m.start(), m.end()))
    return found


def _breakdown(text: str, end: int, k: int) -> list[tuple[Number, int, int]]:
    window = text[end:end + PCT_WINDOW]
    out = []
    for m in PCT_AFTER.finditer(window):
        out.append((to_number(m.group("pct")), end + m.start(), end + m.end()))
        if len(out) == k:
            break
    return out


def _binary(nums: list[Number]) -> bool:
    return all(x.value in (0, 1) for x in nums)


def _additive_columns(table: DataTable) -> dict[int, list[tuple[str, list[Number]]]]:
    """Integer count columns of the table indexed by their sum (computed once per table)."""
    out: dict[int, list[tuple[str, list[Number]]]] = {}
    label_col = table.label_column()
    if len(table.rows) < MIN_COLUMN_ROWS:
        return out
    for col in table.columns:
        if col == label_col:
            continue
        nums = _column_numbers(table.rows, col)
        if nums is None or any(x.decimals for x in nums) or _binary(nums):
            continue
        if NON_ADDITIVE_COLUMN.search(col) and not COUNT_COLUMN.search(col):
            continue
        out.setdefault(int(sum(x.value for x in nums)), []).append((col, nums))
    return out


def _column_vs_text(table: DataTable, sums: dict[int, list[tuple[str, list[Number]]]], stated) -> list[Finding]:
    n, span, text, n_start, n_end = stated
    out: list[Finding] = []
    for col, nums in sums.get(n, []):
        out.append(make_finding(
            NAME, Verdict.VERIFIED,
            f"Column '{col}' of {table.key[0]} adds up to {n}, the sample size stated in the text.",
            [cite(span, n_start, n_end), table.rows[0].cite(col), table.rows[-1].cite(col)],
            expected=str(n), observed=f"sum of {len(nums)} rows = {n}", severity=SEVERITY_MINOR))
        out += _breakdown_finding(table, col, nums, stated)
    return out


def _breakdown_finding(table: DataTable, col: str, nums: list[Number], stated) -> list[Finding]:
    n, span, text, _, n_end = stated
    k = len(nums)
    shown = _breakdown(text, n_end, k)
    if len(shown) < max(k, MIN_BREAKDOWN):
        return []
    mismatches = []
    for (pct, start, end), num, row in zip(shown, nums, table.rows, strict=False):
        true_pct = 100.0 * num.value / n
        half = 0.5 * 10 ** (-pct.decimals) + PERCENT_SLACK_PP
        if abs(true_pct - pct.value) > half + 1e-9:
            mismatches.append((pct, start, end, true_pct, row))
    if not mismatches:
        cites = [cite(span, shown[0][1], shown[-1][2]), table.rows[0].cite(col)]
        return [make_finding(
            NAME, Verdict.VERIFIED,
            f"The {k} percentages stated after N={n} equal column '{col}' / {n}, in order.",
            cites, expected=", ".join(p.text + "%" for p, _, _ in shown),
            observed=", ".join(f"{100.0 * x.value / n:.1f}%" for x in nums), severity=SEVERITY_MINOR)]
    if k >= MIN_BREAKDOWN_CONTRADICT and len(mismatches) <= max(1, k // 3):
        return [make_finding(
            NAME, Verdict.CONTRADICTED,
            f"Text says {pct.text}% but the data give {true_pct:.1f}% ({row.cells[col].value}/{n}).",
            [cite(span, start, end), row.cite(col)], expected=f"{pct.text}%", observed=f"{true_pct:.1f}%",
            severity=SEVERITY_MAJOR) for pct, start, end, true_pct, row in mismatches]
    return []


# --------------------------------------------------------------------------- entry point
def check(store: EvidenceStore, claims: list[Claim]) -> list[Finding]:
    tables = read_tables(store)
    if not tables:
        return []
    findings: list[Finding] = []
    for table in tables:
        findings += _total_findings(table)
    stated = _stated_ns(store)
    for table in tables:
        if any(TOTAL_LABELS.match(r.label() or "") for r in table.rows):
            continue
        sums = _additive_columns(table)
        reported: set[tuple[str, int]] = set()
        for item in stated:
            if item[0] not in sums:
                continue
            fresh = _column_vs_text(table, sums, item)
            key = (table.key[0], item[0])
            if key in reported:                 # same N repeated in the text: report it once per table
                fresh = [f for f in fresh if "percentages" in f.summary or "Text says" in f.summary]
            reported.add(key)
            findings += fresh
    return findings
