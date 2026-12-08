"""
Data-file ingestion: csv/tsv (also gzip-compressed), delimited .txt, xlsx, xls, Stata .dta, JSON
records, NumPy .npy/.npz, R data (.rda/.RData/.rds) and a listing of .zip archives.

Formats that can execute code when opened (pickle, joblib) are never loaded: they are reported
as skipped so the dossier says so.

For every table: one DATA_TABLE span (shape, columns, first rows) and, for tables of at most
MAX_ROW_SPANS rows, one DATA_CELL span per row so a finding can cite the exact row.
Large tables are summarised only; the re-analysis module reads the file itself. Of a very large
delimited or JSON file only the first rows are read (the review must not run out of memory).

Span ids: data/x.csv#ALL, data/x.csv#R4 (1-based data row; header is R0),
          data/x.xlsx#<sheet>!A5:G5 (row range), data/x.xlsx#<sheet>, data/x.rda#<object>.

@author Cristian Encarnacion
"""
from __future__ import annotations

import bz2
import csv
import gzip
import itertools
import json
import logging
import lzma
import warnings
import zipfile
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import pandas as pd

from auditor.models import Span, SpanKind

logger = logging.getLogger(__name__)

PREVIEW_ROWS = 15
MAX_ROW_SPANS = 500
MAX_CELL_CHARS = 120
MAX_SUMMARY_CHARS = 6000
HEADER_SCAN_ROWS = 12
SNIFF_LINES = 30
HEADER_MIN_FILL = 0.5
CSV_EXTENSIONS = {".csv", ".tsv", ".tab"}
TAB_EXTENSIONS = {".tsv", ".tab"}
SNIFF_DELIMITERS = ",\t;|"
OPENERS = {".gz": gzip.open, ".bz2": bz2.open, ".xz": lzma.open}
COMPRESSED_SUFFIXES = set(OPENERS)
EXCEL_X_EXTENSIONS = {".xlsx", ".xlsm"}
EXCEL_EXTENSIONS = {".xls"}
R_EXTENSIONS = {".rda", ".rdata"}
RDS_EXTENSIONS = {".rds"}
STATA_EXTENSIONS = {".dta"}
JSON_EXTENSIONS = {".json"}
NUMPY_EXTENSIONS = {".npy", ".npz"}
ZIP_EXTENSIONS = {".zip"}
DATA_EXTENSIONS = (CSV_EXTENSIONS | EXCEL_X_EXTENSIONS | EXCEL_EXTENSIONS | R_EXTENSIONS | RDS_EXTENSIONS
                   | STATA_EXTENSIONS | JSON_EXTENSIONS | NUMPY_EXTENSIONS | ZIP_EXTENSIONS)
# Loading these runs arbitrary code from the file, so they are listed but never opened.
UNSAFE_EXTENSIONS = {".pickle", ".pkl", ".p", ".joblib", ".dill"}
UNSAFE_REASON = "not opened: this format can execute code when loaded"
MAX_ZIP_MEMBERS = 200
# Past this size a delimited file is not loaded whole: its first rows are read and its lines counted.
LARGE_FILE_BYTES = 100_000_000
LARGE_COMPRESSED_BYTES = 25_000_000
READ_CHUNK_BYTES = 1 << 20
COUNT_MAX_BYTES = 20 * LARGE_FILE_BYTES   # lines are not counted past this: a compressed file can unpack without end
LARGE_PREVIEW_ROWS = 2000
LARGE_FILE_NOTE = "large file: only the first {rows} rows were read by the auditor"
LARGE_JSON_REASON = "JSON file of {size:.0f} MB: too large to load, not analysed"
MIN_TXT_COLUMNS = 2


def _col_letter(index: int) -> str:
    letters = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def _fmt(value: Any) -> str:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    text = str(value).strip()
    return text[:MAX_CELL_CHARS]


def _summary(name: str, columns: list[str], n_rows: int, preview: Iterable[list[Any]],
             notes: list[str] | None = None) -> str:
    lines = [f"{name}: {n_rows} rows x {len(columns)} columns",
             "columns: " + " | ".join(columns)]
    lines += notes or []
    lines.append("first rows:")
    lines += [" | ".join(_fmt(v) for v in row) for row in preview]
    return "\n".join(lines)[:MAX_SUMMARY_CHARS]


def _row_text(columns: list[str], row: list[Any]) -> str:
    pairs = zip(columns, row, strict=False)   # ragged rows are common in hand-made spreadsheets
    return ", ".join(f"{c}={_fmt(v)}" for c, v in pairs if _fmt(v) != "")


def _frame_spans(rel: str, anchor: str, frame: pd.DataFrame, cell_id, total: int | None = None) -> list[Span]:
    """`total` is the real number of rows when `frame` holds only the first ones of a very large file."""
    columns = [str(c) for c in frame.columns]
    partial = total is not None and total > len(frame)
    total = total if partial else len(frame)
    used = frame if total <= MAX_ROW_SPANS else frame.head(PREVIEW_ROWS)   # large tables: preview only
    rows = used.astype(object).values.tolist()
    notes = [LARGE_FILE_NOTE.format(rows=len(frame))] if partial else None
    spans = [Span(id=f"{rel}#{anchor}", kind=SpanKind.DATA_TABLE, file=rel, label=anchor,
                  text=_summary(anchor, columns, total, rows[:PREVIEW_ROWS], notes))]
    if total <= MAX_ROW_SPANS:
        for i, row in enumerate(rows, start=1):
            text = _row_text(columns, row)
            if text:
                spans.append(Span(id=cell_id(i), kind=SpanKind.DATA_CELL, file=rel, label=anchor,
                                  line_start=i, line_end=i, text=text))
    return spans


def _first_lines(path: Path, count: int) -> str:
    """The first lines of a text file, plain or compressed (.gz, .bz2, .xz)."""
    opener = OPENERS.get(path.suffix.lower(), open)
    with opener(path, "rt", encoding="utf-8", errors="replace") as handle:
        return "".join(itertools.islice(handle, count))


def _is_large(path: Path) -> bool:
    """Too large to load whole. A compressed file is judged by what it unpacks to, measured without
    keeping it: a few megabytes on disk can be gigabytes of rows."""
    size = path.stat().st_size
    opener = OPENERS.get(path.suffix.lower())
    if opener is None:
        return size > LARGE_FILE_BYTES
    if size > LARGE_COMPRESSED_BYTES:
        return True
    unpacked = 0
    try:
        with opener(path, "rb") as handle:
            while chunk := handle.read(READ_CHUNK_BYTES):
                unpacked += len(chunk)
                if unpacked > LARGE_FILE_BYTES:
                    return True
    except (OSError, EOFError, lzma.LZMAError):
        return False    # a damaged file: the reader reports it
    return False


def _count_rows(path: Path) -> int:
    """Data rows of a delimited file (lines minus the header), counted without loading it; of a file
    that unpacks to more than COUNT_MAX_BYTES, the rows up to there."""
    opener = OPENERS.get(path.suffix.lower(), open)
    lines = read = 0
    with opener(path, "rb") as handle:
        while read < COUNT_MAX_BYTES and (chunk := handle.read(READ_CHUNK_BYTES)):
            lines += chunk.count(b"\n")
            read += len(chunk)
    return max(0, lines - 1)


def _read_csv(path: Path, rows: int | None = None) -> pd.DataFrame:
    """Delimiter is sniffed from the first lines; compression is inferred from the extension.
    `rows` limits how many data rows are loaded."""
    try:
        sep = csv.Sniffer().sniff(_first_lines(path, SNIFF_LINES), delimiters=SNIFF_DELIMITERS).delimiter
    except csv.Error:
        sep = "\t" if data_suffix(path) in TAB_EXTENSIONS else ","
    return pd.read_csv(path, sep=sep, encoding_errors="replace", low_memory=False, nrows=rows)


def _header_row(rows: list[list[Any]]) -> int:
    """Index of the real header row: first row mostly filled with text."""
    width = max((len(r) for r in rows), default=0)
    for i, row in enumerate(rows[:HEADER_SCAN_ROWS]):
        filled = [v for v in row if _fmt(v)]
        if width and len(filled) / width >= HEADER_MIN_FILL and \
                sum(isinstance(v, str) for v in filled) >= max(1, len(filled) // 2):
            return i
    return 0


def _excel_spans(rel: str, sheet: str, rows: list[list[Any]], total_rows: int) -> list[Span]:
    if not rows:
        return []
    h = _header_row(rows)
    columns = [_fmt(c) or _col_letter(j) for j, c in enumerate(rows[h])]
    body = rows[h + 1:]
    notes = [f"title/notes above header: {' / '.join(_fmt(v) for r in rows[:h] for v in r if _fmt(v))}"] if h else []
    spans = [Span(id=f"{rel}#{sheet}", kind=SpanKind.DATA_TABLE, file=rel, label=sheet,
                  text=_summary(f"sheet {sheet}", columns, total_rows - h - 1, body[:PREVIEW_ROWS], notes))]
    if total_rows - h - 1 <= MAX_ROW_SPANS:
        last = _col_letter(max(len(columns) - 1, 0))
        for i, row in enumerate(body):
            excel_row = h + 2 + i  # 1-based excel row number
            text = _row_text(columns, row)
            if text:
                spans.append(Span(id=f"{rel}#{sheet}!A{excel_row}:{last}{excel_row}", kind=SpanKind.DATA_CELL,
                                  file=rel, label=sheet, line_start=excel_row, line_end=excel_row, text=text))
    return spans


def _xlsx(path: Path, rel: str) -> list[Span]:
    import openpyxl
    spans: list[Span] = []
    with warnings.catch_warnings():   # a workbook without a default style is still read; the notice is noise
        warnings.simplefilter("ignore", UserWarning)
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        for ws in wb.worksheets:
            total = ws.max_row or 0
            limit = total if total <= MAX_ROW_SPANS + HEADER_SCAN_ROWS else PREVIEW_ROWS + HEADER_SCAN_ROWS
            rows = [list(r) for r in ws.iter_rows(max_row=limit, values_only=True)]
            spans += _excel_spans(rel, ws.title, rows, total)
    finally:
        wb.close()
    return spans


def _xls(path: Path, rel: str) -> list[Span]:
    import xlrd
    spans: list[Span] = []
    book = xlrd.open_workbook(str(path), on_demand=True)
    for sheet in book.sheets():
        limit = sheet.nrows if sheet.nrows <= MAX_ROW_SPANS + HEADER_SCAN_ROWS else PREVIEW_ROWS + HEADER_SCAN_ROWS
        rows = [sheet.row_values(i) for i in range(limit)]
        spans += _excel_spans(rel, sheet.name, rows, sheet.nrows)
    return spans


def _rda(path: Path, rel: str) -> list[Span]:
    import rdata
    spans: list[Span] = []
    for name, obj in rdata.read_rda(str(path)).items():
        frame = _frame(obj)
        spans += _frame_spans(rel, name, frame, lambda i, n=name: f"{rel}#{n}!R{i}")
    return spans


def _frame(obj: Any) -> pd.DataFrame:
    frame = obj if isinstance(obj, pd.DataFrame) else pd.DataFrame(obj)
    frame.columns = [str(c) for c in frame.columns]
    return frame


def _rds(path: Path, rel: str) -> list[Span]:
    import rdata
    return _frame_spans(rel, "ALL", _frame(rdata.read_rds(str(path))), lambda i: f"{rel}#R{i}")


def _json(path: Path, rel: str) -> list[Span]:
    if _is_large(path):
        raise ValueError(LARGE_JSON_REASON.format(size=path.stat().st_size / 1e6))
    data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    records = data if isinstance(data, list) else next(
        (v for v in data.values() if isinstance(v, list) and v and isinstance(v[0], dict)), [data]) \
        if isinstance(data, dict) else [{"value": data}]
    return _frame_spans(rel, "ALL", _frame(pd.json_normalize(records)), lambda i: f"{rel}#R{i}")


def _numpy(path: Path, rel: str) -> list[Span]:
    import numpy as np
    loaded = np.load(str(path), allow_pickle=False)   # allow_pickle=False: never run code from the file
    arrays = {"ALL": loaded} if isinstance(loaded, np.ndarray) else {name: loaded[name] for name in loaded.files}
    spans: list[Span] = []
    for name, array in arrays.items():
        if array.ndim == 2 and array.shape[0] and array.shape[1] <= 200:
            frame = _frame(pd.DataFrame(array, columns=[f"col{j}" for j in range(array.shape[1])]))
            spans += _frame_spans(rel, name, frame, lambda i, n=name: f"{rel}#{n}!R{i}")
            continue
        flat = array.ravel()[:PREVIEW_ROWS * 4]
        text = (f"{name}: NumPy array, shape {array.shape}, dtype {array.dtype}\nfirst values: "
                + ", ".join(_fmt(v) for v in flat.tolist()))
        spans.append(Span(id=f"{rel}#{name}", kind=SpanKind.DATA_TABLE, file=rel, label=name,
                          text=text[:MAX_SUMMARY_CHARS]))
    return spans


def _zip(path: Path, rel: str) -> list[Span]:
    """Archives are listed, not unpacked: a re-analysis script can open a member with `zipfile`."""
    with zipfile.ZipFile(path) as archive:
        members = [i for i in archive.infolist() if not i.is_dir()][:MAX_ZIP_MEMBERS]
    lines = [f"ZIP archive with {len(members)} file(s) (listed, not unpacked):"]
    lines += [f"{m.filename} | {m.file_size} bytes" for m in members]
    return [Span(id=f"{rel}#ALL", kind=SpanKind.DATA_TABLE, file=rel, label="archive listing",
                 text="\n".join(lines)[:MAX_SUMMARY_CHARS])]


def ingest_delimited_text(path: Path, rel: str) -> list[Span]:
    """A .txt file that is really a table (same number of delimited fields on most lines)."""
    large = _is_large(path)
    try:
        frame = _read_csv(path, LARGE_PREVIEW_ROWS if large else None)
    except Exception:  # not a table: the caller ingests it as plain text
        return []
    numeric = frame.select_dtypes("number").shape[1]
    if frame.shape[1] < MIN_TXT_COLUMNS or frame.empty or not numeric:
        return []   # prose that happens to contain commas is not a table
    return _frame_spans(rel, "ALL", frame, lambda i: f"{rel}#R{i}", _count_rows(path) if large else None)


def data_suffix(path: Path) -> str:
    """Extension that decides the reader: 'x.csv.gz' -> '.csv'."""
    suffixes = [s.lower() for s in path.suffixes]
    if len(suffixes) >= 2 and suffixes[-1] in COMPRESSED_SUFFIXES:
        return suffixes[-2]
    return suffixes[-1] if suffixes else ""


def _csv(path: Path, rel: str) -> list[Span]:
    if _is_large(path):   # first rows and a line count: the whole table is never held in memory
        return _frame_spans(rel, "ALL", _read_csv(path, LARGE_PREVIEW_ROWS), lambda i: f"{rel}#R{i}",
                            _count_rows(path))
    return _frame_spans(rel, "ALL", _read_csv(path), lambda i: f"{rel}#R{i}")


def _stata(path: Path, rel: str) -> list[Span]:
    return _frame_spans(rel, "ALL", _frame(pd.read_stata(path)), lambda i: f"{rel}#R{i}")


Reader = Callable[[Path, str], list[Span]]
READERS: tuple[tuple[frozenset[str], Reader], ...] = (
    (frozenset(CSV_EXTENSIONS), _csv), (frozenset(EXCEL_X_EXTENSIONS), _xlsx), (frozenset(EXCEL_EXTENSIONS), _xls),
    (frozenset(R_EXTENSIONS), _rda), (frozenset(RDS_EXTENSIONS), _rds), (frozenset(STATA_EXTENSIONS), _stata),
    (frozenset(JSON_EXTENSIONS), _json), (frozenset(NUMPY_EXTENSIONS), _numpy), (frozenset(ZIP_EXTENSIONS), _zip),
)


def ingest_data(path: Path, rel: str) -> list[Span]:
    """Citable spans for one data file; the reader is chosen by extension."""
    suffix = data_suffix(path)
    reader = next((read for extensions, read in READERS if suffix in extensions), None)
    return reader(path, rel) if reader else []
