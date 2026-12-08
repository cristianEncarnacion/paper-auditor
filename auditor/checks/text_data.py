"""
Check text_data: a value reported by a claim must match the same concept in the data files.

Also hosts the tolerant reader of data spans (`read_tables`) shared by the percent and totals
checks: DATA_CELL rows ("col_a=Sex, col_b=0.5"), single cells ("col=value" or id "...#R4:col") and
DATA_TABLE sheets in CSV / TSV / markdown form. Summary previews written by the ingest module
("N rows x M columns") are partial and therefore ignored.

Verified: a cell whose column name covers the value name, in a row whose label appears in the
claim, equals the value within printed rounding. Contradicted: only with a unique strong concept
match (column AND row label) that differs, while no cell in any table equals the value.

@author Cristian Encarnacion
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Optional

from auditor.checks.base import cite, data_spans, fmt, make_finding
from auditor.checks.constants import SEVERITY_MAJOR
from auditor.checks.parse import Number
from auditor.models import Citation, Claim, EvidenceStore, Finding, Span, SpanKind, Verdict

logger = logging.getLogger(__name__)
NAME = "text_data"

# --------------------------------------------------------------------------- constants
MAX_KEY_CHARS = 80                       # longest column name accepted in "key=value" rows
THOUSANDS_NUMBER = re.compile(r"[+-]?\d{1,3}(,\d{3})+(\.\d+)?")   # "80,660" is 80660, not 80.66
SUMMARY_PREVIEW = re.compile(r"\d+\s+rows\s+x\s+\d+\s+columns")
MARKDOWN_RULE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
DELIMITERS = ("\t", "|", ",", ";")
DELIM_PROBE_LINES = 6
CELL_ID_COLUMN = re.compile(r"#R\d+:(?P<col>.+)$")
ROW_ID_PREFIX = re.compile(r"^(?P<base>.*#R\d+)(?::.+)?$")
PLAIN_NUMBER = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
TOKEN_SPLIT = re.compile(r"[^a-z0-9]+")
STOPWORDS = frozenset({"the", "of", "a", "an", "and", "in", "for", "to", "by", "on", "at", "per", "is", "was"})
MIN_NAME_CHARS = 4                       # a value name needs >= 2 tokens or one token this long
NAME_COVERAGE_MIN = 0.75                 # fraction of the value-name tokens present in the column name
STRONG_COVERAGE = 1.0
FLOAT_EPS = 1e-9
PERCENT_UNITS = ("%", "percent", "pct")
PERCENT_SCALE = 100.0
VALUE_FORMATS = ("{:.4g}", "{:.3f}", "{:.2f}", "{:.1f}", "{:.0f}")


# --------------------------------------------------------------------------- data model
@dataclass
class CellRef:
    value: str
    span: Span
    start: int
    end: int


@dataclass
class DataRow:
    key: str
    span: Span
    cells: dict[str, CellRef] = field(default_factory=dict)

    def label(self) -> Optional[str]:
        """First non-numeric cell: the row label."""
        for ref in self.cells.values():
            if ref.value and cell_number(ref.value) is None:
                return ref.value
        return None

    def cite(self, column: str) -> Citation:
        ref = self.cells[column]
        return cite(ref.span, ref.start, ref.end)


@dataclass
class DataTable:
    key: tuple[str, str]
    columns: list[str] = field(default_factory=list)
    rows: list[DataRow] = field(default_factory=list)

    def label_column(self) -> Optional[str]:
        """First column whose values are all non-numeric (row labels), if any."""
        for col in self.columns:
            values = [r.cells[col].value for r in self.rows if col in r.cells and r.cells[col].value]
            if values and all(cell_number(v) is None for v in values):
                return col
        return None


def cell_number(text: str) -> Optional[Number]:
    """Plain numeric cell -> Number (None for text, ranges, '<0.01', empty)."""
    raw = text.strip()
    if THOUSANDS_NUMBER.fullmatch(raw):
        raw = raw.replace(",", "")
    if not PLAIN_NUMBER.match(raw):
        return None
    decimals = len(raw.split(".", 1)[1]) if "." in raw else 0
    return Number(value=float(raw), text=raw, decimals=decimals)


# --------------------------------------------------------------------------- readers
_KV_SPLIT = re.compile(r",\s+(?=[^=,\r\n]{1," + str(MAX_KEY_CHARS) + r"}=)")


def _parse_kv(span: Span) -> dict[str, CellRef]:
    text = span.text
    bounds, last = [], 0
    for m in _KV_SPLIT.finditer(text):
        bounds.append((last, m.start()))
        last = m.end()
    bounds.append((last, len(text.rstrip())))
    cells: dict[str, CellRef] = {}
    for start, end in bounds:
        seg = text[start:end]
        if "=" not in seg:
            return {}
        key, _, rest = seg.partition("=")
        key = key.strip()
        if not key:
            return {}
        v_start = start + seg.index("=") + 1
        value = rest.strip()
        lead = len(rest) - len(rest.lstrip())
        cells[key] = CellRef(value=value, span=span, start=v_start + lead, end=v_start + lead + len(value))
    return cells


def _split_line(line: str, base: int, delim: str) -> list[tuple[str, int, int]]:
    """Split one line on `delim` honouring double quotes; returns (value, abs_start, abs_end)."""
    pieces, in_quote, begin = [], False, 0
    for i, ch in enumerate(line):
        if ch == '"':
            in_quote = not in_quote
        elif ch == delim and not in_quote:
            pieces.append((begin, i))
            begin = i + 1
    pieces.append((begin, len(line)))
    out = []
    for a, b in pieces:
        seg = line[a:b]
        lead = len(seg) - len(seg.lstrip())
        value = seg.strip()
        s, e = a + lead, a + lead + len(value)
        if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
            value, s, e = value[1:-1], s + 1, e - 1
        out.append((value, base + s, base + e))
    if delim == "|":
        if out and not out[0][0]:
            out = out[1:]
        if out and not out[-1][0]:
            out = out[:-1]
    return out


def _parse_delimited(span: Span) -> Optional[tuple[list[str], list[dict[str, CellRef]]]]:
    lines = [(m.group(), m.start()) for m in re.finditer(r"[^\r\n]+", span.text)]
    lines = [(t, s) for t, s in lines if t.strip() and not MARKDOWN_RULE.match(t)]
    if len(lines) < 2:
        return None
    for delim in DELIMITERS:
        probe = [len(_split_line(t, s, delim)) for t, s in lines[:DELIM_PROBE_LINES]]
        if probe[0] >= 2 and len(set(probe)) == 1:
            break
    else:
        return None
    header = [v for v, _, _ in _split_line(lines[0][0], lines[0][1], delim)]
    rows = []
    for text, start in lines[1:]:
        parts = _split_line(text, start, delim)
        if len(parts) != len(header):
            continue
        rows.append({h: CellRef(v, span, s, e) for h, (v, s, e) in zip(header, parts, strict=True) if h})
    return header, rows


def _table_key(span: Span) -> tuple[str, str]:
    anchor = span.id.split("#", 1)[1] if "#" in span.id else ""
    sheet = anchor.split("!", 1)[0] if "!" in anchor else ""
    return span.file, sheet


def read_tables(store: EvidenceStore) -> list[DataTable]:
    """All tabular data of the store as DataTable objects (tolerant of the three span shapes)."""
    tables: dict[tuple[str, str], DataTable] = {}
    row_index: dict[tuple[tuple[str, str], str], DataRow] = {}
    delimited: list[Span] = []
    for span in data_spans(store):
        if span.kind == SpanKind.DATA_TABLE:
            if not SUMMARY_PREVIEW.search(span.text):
                delimited.append(span)
            continue
        cells = _parse_kv(span)
        if not cells:
            m = CELL_ID_COLUMN.search(span.id)
            if not m or not span.text.strip():
                continue
            cells = {m.group("col"): CellRef(span.text.strip(), span, 0, len(span.text.rstrip()))}
        tkey = _table_key(span)
        rid = ROW_ID_PREFIX.match(span.id)
        rkey = rid.group("base") if rid else span.id
        table = tables.setdefault(tkey, DataTable(key=tkey))
        row = row_index.get((tkey, rkey))
        if row is None:
            row = DataRow(key=rkey, span=span)
            row_index[(tkey, rkey)] = row
            table.rows.append(row)
        row.cells.update(cells)
        for col in cells:
            if col not in table.columns:
                table.columns.append(col)
    for span in delimited:
        tkey = _table_key(span)
        if tkey in tables:          # row-level spans of the same sheet already cover it
            continue
        parsed = _parse_delimited(span)
        if not parsed:
            continue
        header, rows = parsed
        table = DataTable(key=tkey, columns=[h for h in header if h])
        for i, cells in enumerate(rows, 1):
            table.rows.append(DataRow(key=f"{span.id}@{i}", span=span, cells=cells))
        tables[tkey] = table
    return list(tables.values())


# --------------------------------------------------------------------------- matching helpers
def tokens(text: str) -> set[str]:
    out = set()
    for tok in TOKEN_SPLIT.split(text.lower()):
        if not tok or tok in STOPWORDS:
            continue
        out.add(tok[:-1] if len(tok) > 3 and tok.endswith("s") else tok)
    return out


def _decimals(x: float) -> int:
    s = f"{x:.10g}"
    return len(s.split(".", 1)[1].rstrip("0")) if "." in s and "e" not in s else 0


def values_match(cell: Number, value: float, unit: Optional[str] = None) -> bool:
    """Equal within the coarser printed rounding of the two numbers (percent scale tolerated)."""
    candidates = [value]
    if unit and unit.strip().lower() in PERCENT_UNITS:
        candidates.append(value / PERCENT_SCALE)
    for v in candidates:
        d = min(cell.decimals, _decimals(v))
        if abs(cell.value - v) <= 0.5 * 10 ** (-d) + FLOAT_EPS:
            return True
    return False


def _name_ok(name_tokens: set[str]) -> bool:
    return len(name_tokens) >= 2 or any(len(t) >= MIN_NAME_CHARS for t in name_tokens)


def _claim_span_citation(store: EvidenceStore, span_id: str, value: float) -> Optional[Citation]:
    span = store.get(span_id)
    if span is None:
        return None
    for fmt_str in VALUE_FORMATS:
        shown = fmt_str.format(value)
        pos = span.text.find(shown)
        if pos >= 0:
            return cite(span, pos, pos + len(shown))
    return None


def _any_cell_equals(tables: list[DataTable], value: float, unit: Optional[str]) -> bool:
    for table in tables:
        for row in table.rows:
            for ref in row.cells.values():
                num = cell_number(ref.value)
                if num is not None and values_match(num, value, unit):
                    return True
    return False


# --------------------------------------------------------------------------- check
def check(store: EvidenceStore, claims: list[Claim]) -> list[Finding]:
    tables = read_tables(store)
    if not tables:
        return []
    findings: list[Finding] = []
    for claim in claims:
        for value in claim.reported_values:
            finding = _check_value(store, tables, claim, value)
            if finding:
                findings.append(finding)
    return findings


def _check_value(store: EvidenceStore, tables: list[DataTable], claim: Claim, value) -> Optional[Finding]:
    name_tokens = tokens(value.name)
    if not _name_ok(name_tokens):
        return None
    context = tokens(f"{value.name} {claim.text} {claim.quote}")
    strong: list[tuple[DataTable, DataRow, str]] = []
    for table in tables:
        label_col = table.label_column()
        if label_col is None:
            continue
        scored = []
        for col in table.columns:
            if col == label_col:
                continue
            col_tokens = tokens(col)
            coverage = len(name_tokens & col_tokens) / len(name_tokens)
            if coverage >= NAME_COVERAGE_MIN:
                scored.append(((coverage, len(name_tokens & col_tokens) / len(name_tokens | col_tokens)), col))
        if not scored:
            continue
        best_key = max(k for k, _ in scored)
        top = [col for k, col in scored if k == best_key]
        rows = []
        for row in table.rows:
            label = row.cells[label_col].value if label_col in row.cells else ""
            label_tokens = tokens(label)
            if label_tokens and label_tokens <= context:
                rows.append((len(label_tokens), row))
        if not rows:
            continue
        for _, row in rows:
            for col in top:
                ref = row.cells.get(col)
                num = cell_number(ref.value) if ref else None
                if num is not None and values_match(num, value.value, value.unit):
                    return _verified(store, claim, value, row, col, label_col)
        most = max(n for n, _ in rows)
        best_rows = [r for n, r in rows if n == most]
        if len(top) == 1 and best_key[0] >= STRONG_COVERAGE and len(best_rows) == 1 and top[0] in best_rows[0].cells:
            strong.append((table, best_rows[0], top[0]))
    if len(strong) == 1 and not _any_cell_equals(tables, value.value, value.unit):
        table, row, col = strong[0]
        return _contradicted(store, claim, value, row, col, table.label_column())
    return None


def _citations(store: EvidenceStore, value, row: DataRow, col: str, label_col: Optional[str]) -> list[Citation]:
    out = []
    text_cite = _claim_span_citation(store, value.span_id, value.value)
    if text_cite:
        out.append(text_cite)
    out.append(row.cite(col))
    return out


def _verified(store, claim, value, row, col, label_col) -> Finding:
    label = row.cells[label_col].value
    return make_finding(
        NAME, Verdict.VERIFIED,
        f"'{value.name}' = {fmt(value.value)} matches data column '{col}' for '{label}'.",
        _citations(store, value, row, col, label_col), expected=fmt(value.value),
        observed=row.cells[col].value, severity=SEVERITY_MAJOR, claim_ids=[claim.claim_id])


def _contradicted(store, claim, value, row, col, label_col) -> Finding:
    label = row.cells[label_col].value
    return make_finding(
        NAME, Verdict.CONTRADICTED,
        f"'{value.name}' = {fmt(value.value)} in the text, but data column '{col}' for '{label}' "
        f"is {row.cells[col].value} and no data cell equals the reported value.",
        _citations(store, value, row, col, label_col), expected=fmt(value.value),
        observed=row.cells[col].value, severity=SEVERITY_MAJOR, claim_ids=[claim.claim_id])
