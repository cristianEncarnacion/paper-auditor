"""
Check percent: printed percentages must agree with their counts.

(a) text proportions "41 of 605 (6.8%)" via parse.parse_proportions;
(b) PDF table rows of "n (pct)" cells: the denominator of every column is inferred by consensus
    across rows and cells that disagree are flagged (typos such as "17 (80.0)" for ~0.8%);
(c) data rows holding "37/105" next to a percent column.

Rounding is respected: a pct passes if the true value falls in the printed rounding interval
widened by PERCENT_SLACK_PP. When the denominator cannot be agreed upon, nothing is emitted.

@author Cristian Encarnacion
"""
from __future__ import annotations

import logging
import math
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Optional

from auditor.checks.base import cite, make_finding, text_spans
from auditor.checks.constants import PERCENT_SLACK_PP, SEVERITY_MAJOR, SEVERITY_MINOR
from auditor.checks.parse import Number, parse_proportions, to_number
from auditor.checks.text_data import DataTable, cell_number, read_tables, tokens
from auditor.models import Citation, Claim, EvidenceStore, Finding, Span, Verdict

logger = logging.getLogger(__name__)
NAME = "percent"

# --------------------------------------------------------------------------- constants
SOFT_HYPHEN = "\ufffe"
CELL_PATTERN = re.compile(r"(?<![\d.,])(?P<n>\d[\d,]*)\s+\(\s*(?P<pct>\d+(?:\.\d+)?)\s*%?\s*\)")
MIN_CELLS_PER_ROW = 3            # a table row needs this many "n (pct)" cells
MIN_CONSENSUS_ROWS = 3           # rows that must agree on a column denominator
CONSENSUS_FRACTION = 0.7         # share of the column's cells that must agree
DENOM_REL_TOL = 0.05             # genuine row-to-row drift of a column denominator (missing data)
RATIO_VALUE = re.compile(r"^\s*(?P<n>\d+)\s*/\s*(?P<N>\d+)\s*$")
PCT_COLUMN_WORDS = frozenset({"pct", "percent", "percentage", "perc"})
RATIO_COLUMN_WORDS = frozenset({"count", "counts", "tumor", "n", "number", "no", "tumour", "cases"})
FRACTION_SCALE = 100.0
PCT_MAX = 100.0
DECIMALS_FORMAT = "{:.1f}"


def _half(number: Number) -> float:
    return 0.5 * 10 ** (-number.decimals) + PERCENT_SLACK_PP


def _pct_matches(n: int, total: int, pct: Number) -> bool:
    true_pct = 100.0 * n / total
    lo, hi = pct.value - _half(pct), pct.value + _half(pct)
    return lo - 1e-9 <= true_pct <= hi + 1e-9


# --------------------------------------------------------------------------- (a) text proportions
def _text_findings(store: EvidenceStore) -> list[Finding]:
    out: list[Finding] = []
    for span in text_spans(store):
        text = span.text.replace(SOFT_HYPHEN, " ")
        for prop in parse_proportions(text):
            if prop.pct is None or prop.approx:
                continue
            true_pct = 100.0 * prop.n / prop.total
            ok = _pct_matches(prop.n, prop.total, prop.pct)
            quote = cite(span, prop.start, prop.end)
            out.append(make_finding(
                NAME, Verdict.VERIFIED if ok else Verdict.CONTRADICTED,
                (f"{prop.n}/{prop.total} = {true_pct:.2f}%, matches the printed {prop.pct.text}%." if ok else
                 f"{prop.n}/{prop.total} = {true_pct:.2f}%, but the text prints {prop.pct.text}%."),
                [quote], expected=f"{prop.pct.text}%", observed=f"{true_pct:.2f}%", severity=SEVERITY_MAJOR))
    return out


# --------------------------------------------------------------------------- (b) PDF table cells
@dataclass
class _Cell:
    n: int
    pct: Number
    span: Span
    start: int
    end: int
    index: int

    def interval(self) -> tuple[float, float]:
        """Denominators N for which n/N prints as pct."""
        half = _half(self.pct)
        lo = 100.0 * self.n / (self.pct.value + half)
        low_pct = self.pct.value - half
        hi = 100.0 * self.n / low_pct if low_pct > 0 else math.inf
        return lo, hi


def _table_cells(store: EvidenceStore) -> dict[tuple, list[_Cell]]:
    """Cells grouped by (file, page, cells-per-row, column index); only rows with enough cells."""
    groups: dict[tuple, list[_Cell]] = defaultdict(list)
    for span in text_spans(store):
        text = span.text.replace(SOFT_HYPHEN, " ")
        for line in re.finditer(r"[^\r\n]+", text):
            found = list(CELL_PATTERN.finditer(line.group()))
            if len(found) < MIN_CELLS_PER_ROW:
                continue
            for idx, m in enumerate(found):
                try:
                    n, pct = int(m.group("n").replace(",", "")), to_number(m.group("pct"))
                except ValueError:
                    continue
                if pct.value > PCT_MAX:
                    continue
                base = line.start()
                groups[(span.file, span.page, len(found), idx)].append(
                    _Cell(n, pct, span, base + m.start(), base + m.end(), idx))
    return groups


def _mid(cell: _Cell) -> float:
    lo, hi = cell.interval()
    return lo if math.isinf(hi) else (lo + hi) / 2


def _near(cell: _Cell, n_star: float) -> bool:
    """Interval of the cell reaches the +-DENOM_REL_TOL window around n_star."""
    lo, hi = cell.interval()
    return lo <= n_star * (1 + DENOM_REL_TOL) and hi >= n_star * (1 - DENOM_REL_TOL)


def _consensus(cells: list[_Cell]) -> Optional[tuple[float, list[_Cell]]]:
    """Denominator shared (within DENOM_REL_TOL) by most cells of a column: (n_star, supporters).

    Tolerance is relative because rows of a genotype table lose a few samples to missing calls,
    so the true denominator drifts a little from row to row; only gross disagreement is a typo.
    """
    usable = [c for c in cells if c.n > 0]
    if len(usable) < MIN_CONSENSUS_ROWS:
        return None
    best: list[_Cell] = []
    for cand in usable:
        support = [c for c in usable if _near(c, _mid(cand))]
        if len(support) > len(best):
            best = support
    if len(best) < MIN_CONSENSUS_ROWS or len(best) < CONSENSUS_FRACTION * len(usable):
        return None
    mids = sorted(_mid(c) for c in best)
    return mids[len(mids) // 2], best


def _strictly_constant(cells: list[_Cell]) -> bool:
    """True if one integer denominator explains every cell exactly (printed rounding only)."""
    usable = [c for c in cells if c.n > 0]
    if len(usable) < MIN_CONSENSUS_ROWS:
        return False
    lo, hi = max(c.interval()[0] for c in usable), min(c.interval()[1] for c in usable)
    zeros_ok = all(c.n > 0 or c.pct.value - _half(c.pct) <= 0 for c in cells)
    return zeros_ok and math.ceil(lo - 1e-9) <= math.floor(hi + 1e-9)


def _table_findings(store: EvidenceStore) -> list[Finding]:
    out: list[Finding] = []
    blocks: dict[tuple, list[tuple[tuple, list[_Cell]]]] = defaultdict(list)
    for key, cells in _table_cells(store).items():
        blocks[key[:3]].append((key, cells))
    for block in blocks.values():
        verified: list[tuple[_Cell, int]] = []
        bad: list[Finding] = []
        for _, cells in sorted(block, key=lambda kc: kc[0][3]):
            cons = _consensus(cells)
            if cons is None:
                continue
            n_star, supporters = cons
            n_int = round(n_star)
            flagged = 0
            for cell in cells:
                wrong = cell.pct.value - _half(cell.pct) > 0 if cell.n == 0 else not _near(cell, n_star)
                if not wrong:
                    continue
                flagged += 1
                true_pct = 100.0 * cell.n / n_int
                bad.append(make_finding(
                    NAME, Verdict.CONTRADICTED,
                    f"Table cell {cell.n} ({cell.pct.text}) is inconsistent: the other cells of its column "
                    f"imply a denominator of about {n_int}, so {cell.n} would be about "
                    f"{DECIMALS_FORMAT.format(true_pct)}%.",
                    [cite(cell.span, cell.start, cell.end)], expected=f"{cell.pct.text}%",
                    observed=f"~{DECIMALS_FORMAT.format(true_pct)}% ({cell.n}/{n_int})",
                    severity=SEVERITY_MINOR))
            if not flagged and _strictly_constant(cells):
                verified.append((supporters[0], n_int))
        out += bad
        if verified and not bad:
            first = min((v[0] for v in verified), key=lambda c: (c.span.id, c.start))
            denominators = ", ".join(str(v[1]) for v in verified)
            out.append(make_finding(
                NAME, Verdict.VERIFIED,
                f"All 'n (%)' cells of {len(verified)} table column(s) are consistent with fixed "
                f"denominators ({denominators}).",
                [cite(first.span, first.start, first.end)], expected="percentages = n / column total",
                observed=f"denominators {denominators}", severity=SEVERITY_MINOR))
    return out


# --------------------------------------------------------------------------- (c) data rows
def _pct_column_for(ratio_col: str, pct_cols: list[str]) -> Optional[str]:
    base = tokens(ratio_col) - RATIO_COLUMN_WORDS
    scored = sorted(((len(base & (tokens(c) - PCT_COLUMN_WORDS)), c) for c in pct_cols), reverse=True)
    if not scored or scored[0][0] == 0:
        return None
    if len(scored) > 1 and scored[1][0] == scored[0][0]:
        return None
    return scored[0][1]


def _data_findings(tables: list[DataTable]) -> list[Finding]:
    out: list[Finding] = []
    for table in tables:
        pct_cols = [c for c in table.columns if tokens(c) & PCT_COLUMN_WORDS]
        ratio_cols = [c for c in table.columns if any(
            r.cells.get(c) and RATIO_VALUE.match(r.cells[c].value) for r in table.rows)]
        pairs = [(rc, _pct_column_for(rc, pct_cols)) for rc in ratio_cols]
        pairs = [(rc, pc) for rc, pc in pairs if pc]
        checked, bad = 0, []
        first_ref: Optional[Citation] = None
        for row in table.rows:
            for rc, pc in pairs:
                ratio = RATIO_VALUE.match(row.cells[rc].value) if rc in row.cells else None
                pct = cell_number(row.cells[pc].value) if pc in row.cells else None
                if not ratio or pct is None:
                    continue
                n, total = int(ratio.group("n")), int(ratio.group("N"))
                if total == 0 or n > total:
                    continue
                checked += 1
                fraction = Number(value=pct.value * FRACTION_SCALE, text=pct.text, decimals=max(pct.decimals - 2, 0))
                ok = _pct_matches(n, total, pct) or (pct.value <= 1 and _pct_matches(n, total, fraction))
                if first_ref is None:
                    first_ref = row.cite(pc)
                if not ok:
                    true_pct = 100.0 * n / total
                    bad.append(make_finding(
                        NAME, Verdict.CONTRADICTED,
                        f"Row '{row.label() or row.key}': {n}/{total} = {true_pct:.1f}% but column '{pc}' "
                        f"says {pct.text}.",
                        [row.cite(rc), row.cite(pc)], expected=pct.text, observed=f"{true_pct:.1f}%",
                        severity=SEVERITY_MAJOR))
        out += bad
        if checked and not bad and first_ref:
            file = table.key[0]
            out.append(make_finding(
                NAME, Verdict.VERIFIED,
                f"{checked} count/total fields in {file} agree with their percent columns (rounded).",
                [first_ref], expected="percent = n / total", observed=f"{checked} of {checked} consistent",
                severity=SEVERITY_MINOR))
    return out


# --------------------------------------------------------------------------- entry point
def check(store: EvidenceStore, claims: list[Claim]) -> list[Finding]:
    findings = _text_findings(store) + _table_findings(store) + _data_findings(read_tables(store))
    logger.debug("percent: %d finding(s)", len(findings))
    return findings
