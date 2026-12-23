"""Spreadsheet parsing (XLSX / XLS / CSV) with pandas + openpyxl/xlrd.

Every sheet becomes a cleaned DataFrame (header row auto-detected) and is rendered to text
"pages" of N rows so it can be searched, embedded and — when no column mapping is possible —
sent to the LLM.
"""

import csv
import io
import logging
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from app.core.config import settings
from app.pipeline.types import DocumentProcessingError, PageText

log = logging.getLogger(__name__)

MAX_ROWS_PER_SHEET = 200_000


@dataclass
class SheetTable:
    name: str
    df: pd.DataFrame  # header applied, empty rows/cols dropped, all cells as python objects
    header_row: int | None  # 0-based row index in the raw sheet (None = no header detected)
    raw: pd.DataFrame  # raw grid (for key/value "form"-style invoices)


def _read_csv(path: Path) -> dict[str, pd.DataFrame]:
    data = path.read_bytes()
    if not data.strip():
        raise DocumentProcessingError("CSV file is empty")
    text = None
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise DocumentProcessingError("CSV encoding could not be determined")
    sample = text[:20_000]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        sep = dialect.delimiter
    except csv.Error:
        sep = ","
    try:
        df = pd.read_csv(
            io.StringIO(text), sep=sep, header=None, dtype=str, keep_default_na=False,
            skip_blank_lines=False, on_bad_lines="warn", engine="python", nrows=MAX_ROWS_PER_SHEET,
        )
    except (pd.errors.ParserError, ValueError) as exc:
        raise DocumentProcessingError(f"Malformed CSV: {exc}") from exc
    df = df.replace({"": None})
    return {"CSV": df}


def _read_excel(path: Path, engine: str) -> dict[str, pd.DataFrame]:
    try:
        sheets = pd.read_excel(path, sheet_name=None, header=None, engine=engine, nrows=MAX_ROWS_PER_SHEET)
    except Exception as exc:  # zipfile.BadZipFile, xlrd.XLRDError, KeyError, ValueError...
        raise DocumentProcessingError(f"Corrupted or unreadable spreadsheet: {exc}") from exc
    if not sheets:
        raise DocumentProcessingError("Workbook contains no sheets")
    return sheets


def _clean(df: pd.DataFrame) -> pd.DataFrame:
    df = df.dropna(how="all").dropna(axis=1, how="all")
    return df.astype(object).where(pd.notna(df), None)


def _detect_header(df: pd.DataFrame) -> int | None:
    """Header = first row (in the top 25) that is mostly non-numeric text and nearly full."""
    if df.empty:
        return None
    max_filled = max(int(df.iloc[i].notna().sum()) for i in range(min(len(df), 25)))
    if max_filled < 2:
        return None
    for i in range(min(len(df), 25)):
        row = df.iloc[i]
        vals = [v for v in row.tolist() if v is not None and str(v).strip()]
        if len(vals) < max(2, int(0.6 * max_filled)):
            continue
        texty = sum(1 for v in vals if isinstance(v, str) and not _looks_numeric(v))
        if texty / len(vals) >= 0.75 and len(set(map(str, vals))) == len(vals):
            return i
    return None


def _looks_numeric(s: str) -> bool:
    try:
        float(str(s).replace(",", "").replace(" ", ""))
        return True
    except ValueError:
        return False


def _fmt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, pd.Timestamp):
        return v.date().isoformat() if v == v.normalize() else v.isoformat()
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).replace("\n", " ").strip()


def parse_spreadsheet(path: Path, kind: str) -> tuple[list[SheetTable], list[PageText]]:
    if kind == "csv":
        raw_sheets = _read_csv(path)
    elif kind == "xlsx":
        raw_sheets = _read_excel(path, "openpyxl")
    elif kind == "xls":
        raw_sheets = _read_excel(path, "xlrd")
    else:
        raise ValueError(kind)

    tables: list[SheetTable] = []
    pages: list[PageText] = []
    page_no = 0
    rows_per_page = settings.spreadsheet_rows_per_page
    for name, raw in raw_sheets.items():
        raw = _clean(raw).reset_index(drop=True)
        if raw.empty:
            continue
        header_idx = _detect_header(raw)
        if header_idx is not None:
            cols = []
            for j, c in enumerate(raw.iloc[header_idx].tolist()):
                c = _fmt(c) or f"column_{j + 1}"
                cols.append(c if c not in cols else f"{c}_{j + 1}")
            body = raw.iloc[header_idx + 1:].copy()
            body.columns = cols
            body = _clean(body).reset_index(drop=True)
            preamble = raw.iloc[:header_idx]
        else:
            cols = [f"column_{j + 1}" for j in range(raw.shape[1])]
            body = raw.copy()
            body.columns = cols
            preamble = raw.iloc[0:0]
        tables.append(SheetTable(name=str(name), df=body, header_row=header_idx, raw=raw))

        pre_lines = [" | ".join(_fmt(v) for v in r if v is not None) for r in preamble.itertuples(index=False)]
        header_line = " | ".join(cols)
        rows = [" | ".join(_fmt(v) for v in r) for r in body.itertuples(index=False)]
        if not rows:
            rows = [""]
        for start in range(0, len(rows), rows_per_page):
            page_no += 1
            chunk = rows[start:start + rows_per_page]
            head = [f"Sheet: {name} (rows {start + 1}-{start + len(chunk)} of {len(rows)})"]
            if start == 0 and pre_lines:
                head += [ln for ln in pre_lines if ln.strip()]
            text = "\n".join(head + [header_line] + chunk).strip()
            pages.append(PageText(page_no, text, "spreadsheet", sheet_name=str(name)))

    if not tables:
        raise DocumentProcessingError("Spreadsheet contains no data")
    return tables, pages
