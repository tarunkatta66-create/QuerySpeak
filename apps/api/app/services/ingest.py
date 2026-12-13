"""File / text ingestion for QuerySpeak (tested with pandas 3.x, openpyxl, pdfplumber).

Pure functions, no database access. Pipeline:
  read_upload(filename, bytes) -> [TableCandidate]      (csv / xlsx / pdf)
  text_to_candidate(text)      -> TableCandidate | None  (pasted TSV/CSV; prose goes to the LLM)
  parse_llm_table(raw_json)    -> TableCandidate         (LLM extraction output)
  infer_schema(df)             -> [ColumnInfo]           (Postgres types)
  to_typed_frame(df, schema)   -> DataFrame              (ready for DataFrame.to_sql)
  build_preview(candidate)     -> dict                   (JSON for the import preview modal)
"""
from __future__ import annotations

import csv
import io
import json
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field

import pandas as pd

MAX_BYTES = 4 * 1024 * 1024
MAX_ROWS = 30_000
MAX_COLS = 60
MAX_PDF_PAGES = 20
MAX_TEXT_CHARS = 4000
NULL_TOKENS = {"", "na", "n/a", "nan", "null", "none", "-", "--", "nil", "#n/a"}
TEXT_HINT_COLS = ("phone", "mobile", "zip", "pin", "postal", "aadhaar", "aadhar", "pan", "account", "ifsc", "sku", "roll", "code")
RESERVED_WORDS = {
    "all", "analyse", "analyze", "and", "any", "array", "as", "asc", "both", "case", "cast", "check",
    "collate", "column", "constraint", "create", "current_date", "current_time", "current_timestamp",
    "current_user", "default", "desc", "distinct", "do", "else", "end", "except", "false", "fetch",
    "for", "foreign", "from", "grant", "group", "having", "in", "initially", "intersect", "into",
    "leading", "limit", "localtime", "localtimestamp", "not", "null", "offset", "on", "only", "or",
    "order", "placing", "primary", "references", "returning", "select", "session_user", "some",
    "symmetric", "table", "then", "to", "trailing", "true", "union", "unique", "user", "using",
    "variadic", "when", "where", "window", "with",
}


class IngestError(ValueError):
    """Friendly, user-facing error."""


@dataclass
class TableCandidate:
    name: str
    df: pd.DataFrame            # object dtype, cells are str or None
    source: str                 # csv | xlsx:<sheet> | pdf:<n> | text | llm
    warnings: list[str] = field(default_factory=list)


@dataclass
class ColumnInfo:
    name: str
    pg_type: str                # text|boolean|integer|bigint|numeric|date|timestamp
    nulls: int = 0
    sample: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# ----------------------------------------------------------------- identifiers
def sanitize_identifier(raw: object, taken: set[str], fallback: str) -> str:
    s = unicodedata.normalize("NFKD", str(raw if raw is not None else ""))
    s = s.encode("ascii", "ignore").decode("ascii").lower()
    s = re.sub(r"[^a-z0-9]+", "_", s).strip("_")
    if not s:
        s = fallback
    if s[0].isdigit():
        s = "c_" + s
    s = s[:48]
    if s.startswith(("pg_", "_qs", "_trash", "sql_")):
        s = "x_" + s.lstrip("_")
    elif s in RESERVED_WORDS:
        s = s + "_"
    base, i = s, 2
    while s in taken:
        s = f"{base}_{i}"
        i += 1
    taken.add(s)
    return s


def unique_identifiers(headers: list[object]) -> list[str]:
    taken: set[str] = set()
    return [sanitize_identifier(h, taken, f"col_{i + 1}") for i, h in enumerate(headers)]


def table_name_from(raw: str) -> str:
    base = re.sub(r"\.[A-Za-z0-9]{2,5}$", "", str(raw or ""))
    return sanitize_identifier(base, set(), "data")


# -------------------------------------------------------------------- cleaning
def _clean_cell(v: object) -> str | None:
    if v is None:
        return None
    if isinstance(v, float) and v != v:
        return None
    s = str(v).replace(" ", " ").strip()
    return None if s.lower() in NULL_TOKENS else s


_NUM_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")


def _looks_numeric(s: str | None) -> bool:
    if s is None:
        return False
    return bool(_NUM_RE.match(_strip_currency(s)))


def _strip_currency(s: str) -> str:
    t = re.sub(r"^[\s₹$€£]+|[\s₹$€£]+$", "", s)
    if re.fullmatch(r"[+-]?\d{1,3}(,\d{2,3})+(\.\d+)?", t):
        t = t.replace(",", "")
    return t


def _looks_like_header(first: list[str | None], rest: list[list[str | None]]) -> bool:
    cells = [c for c in first if c is not None]
    if len(cells) < max(1, len(first) // 2):
        return False
    numeric = sum(1 for c in cells if _looks_numeric(c))
    if numeric >= max(1, int(0.6 * len(cells))):
        return False
    if len({c.lower() for c in cells}) != len(cells):
        return False
    return True


def _frame_from_rows(rows: list[list[object]], source: str, name: str, header_hint: bool | None = None) -> TableCandidate:
    cleaned = [[_clean_cell(c) for c in r] for r in rows]
    cleaned = [r for r in cleaned if any(c is not None for c in r)]
    if not cleaned:
        raise IngestError("No data rows found.")
    width = max(len(r) for r in cleaned)
    cleaned = [r + [None] * (width - len(r)) for r in cleaned]
    keep = [j for j in range(width) if any(r[j] is not None for r in cleaned)]
    cleaned = [[r[j] for j in keep] for r in cleaned]
    warnings: list[str] = []
    is_header = _looks_like_header(cleaned[0], cleaned[1:]) if header_hint is None else header_hint
    if is_header:
        headers, body = cleaned[0], cleaned[1:]
    else:
        headers, body = [None] * len(cleaned[0]), cleaned
        warnings.append("No header row detected, columns were named col_1, col_2, ...")
    if len(headers) > MAX_COLS:
        raise IngestError(f"Too many columns ({len(headers)}). Max {MAX_COLS}.")
    if len(body) > MAX_ROWS:
        raise IngestError(f"Too many rows ({len(body)}). Max {MAX_ROWS} per upload, please split the file.")
    if not body:
        raise IngestError("The file has a header but no data rows.")
    cols = unique_identifiers(headers)
    df = pd.DataFrame(body, columns=cols, dtype=object)
    return TableCandidate(name=name, df=df, source=source, warnings=warnings)


# ---------------------------------------------------------------------- readers
def _decode(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise IngestError("Could not read the text encoding of this file.")


def _csv_rows(text: str) -> list[list[str]]:
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delim = dialect.delimiter
    except csv.Error:
        delim = "\t" if sample.count("\t") > sample.count(",") else ","
    rows = []
    for i, row in enumerate(csv.reader(io.StringIO(text), delimiter=delim)):
        rows.append(row)
        if i > MAX_ROWS + 2:
            raise IngestError(f"Too many rows. Max {MAX_ROWS} per upload, please split the file.")
    return rows


def _read_csv(data: bytes, name: str) -> list[TableCandidate]:
    return [_frame_from_rows(_csv_rows(_decode(data)), "csv", name)]


def _read_xlsx(data: bytes, name: str) -> list[TableCandidate]:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise IngestError("This is not a valid .xlsx file (legacy .xls is not supported, save as .xlsx).")
    infos = zf.infolist()
    if len(infos) > 400 or sum(i.file_size for i in infos) > 60 * 1024 * 1024:
        raise IngestError("This spreadsheet is too large when unpacked.")
    try:
        sheets = pd.read_excel(io.BytesIO(data), sheet_name=None, header=None, dtype=object, engine="openpyxl")
    except Exception:
        raise IngestError("Could not read this spreadsheet.")
    out: list[TableCandidate] = []
    for sheet, df in sheets.items():
        rows = df.astype(object).where(df.notna(), None).values.tolist()
        rows = [[_xl_cell(c) for c in r] for r in rows]
        try:
            cand = _frame_from_rows(rows, f"xlsx:{sheet}", table_name_from(f"{name}_{sheet}" if len(sheets) > 1 else name))
        except IngestError:
            continue
        out.append(cand)
    if not out:
        raise IngestError("No usable data found in this spreadsheet.")
    return out


def _xl_cell(v: object) -> object:
    if isinstance(v, float) and v == int(v) and abs(v) < 1e15:
        return str(int(v))
    if hasattr(v, "isoformat"):
        s = v.isoformat(sep=" ")
        return s[:-9] if s.endswith(" 00:00:00") else s
    return v


def _read_pdf(data: bytes, name: str) -> list[TableCandidate]:
    import pdfplumber

    try:
        pdf = pdfplumber.open(io.BytesIO(data))
    except Exception:
        raise IngestError("Could not open this PDF.")
    tables: list[list[list[object]]] = []
    with pdf:
        if len(pdf.pages) > MAX_PDF_PAGES:
            raise IngestError(f"PDF has too many pages (max {MAX_PDF_PAGES}).")
        for page in pdf.pages:
            for t in page.extract_tables() or []:
                if t and len(t) >= 2:
                    tables.append(t)
    if not tables:
        raise IngestError("No tables found in this PDF. Scanned PDFs are not supported; try pasting the text instead.")
    merged: list[list[list[object]]] = []
    for t in tables:
        if merged and len(merged[-1][0]) == len(t[0]):
            head = [_clean_cell(c) for c in merged[-1][0]]
            rows = t[1:] if [_clean_cell(c) for c in t[0]] == head else t
            merged[-1].extend(rows)
        else:
            merged.append(list(t))
    out = []
    for i, t in enumerate(merged, 1):
        try:
            out.append(_frame_from_rows(t, f"pdf:{i}", table_name_from(f"{name}_t{i}" if len(merged) > 1 else name)))
        except IngestError:
            continue
    if not out:
        raise IngestError("No usable tables found in this PDF.")
    return out


def read_upload(filename: str, data: bytes) -> list[TableCandidate]:
    if not data:
        raise IngestError("The file is empty.")
    if len(data) > MAX_BYTES:
        raise IngestError(f"File too large (max {MAX_BYTES // (1024 * 1024)} MB).")
    ext = (filename or "").lower().rsplit(".", 1)[-1] if "." in (filename or "") else ""
    name = table_name_from(filename)
    if data[:4] == b"%PDF" and ext in ("pdf", ""):
        return _read_pdf(data, name)
    if data[:2] == b"PK" and ext in ("xlsx", "xlsm", ""):
        return _read_xlsx(data, name)
    if ext in ("csv", "tsv", "txt"):
        if data[:4] == b"%PDF" or data[:2] == b"PK":
            raise IngestError("File content does not match its extension.")
        return _read_csv(data, name)
    raise IngestError("Unsupported file type. Upload .csv, .xlsx or .pdf, or paste text.")


# ------------------------------------------------------------------- text paths
def text_to_candidate(text: str, name: str = "pasted_data") -> TableCandidate | None:
    """Pasted spreadsheet cells (TSV) or CSV parse directly. Returns None for prose (use the LLM)."""
    text = (text or "").strip()
    if not text:
        raise IngestError("Nothing to import.")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) < 2:
        return None
    for delim in ("\t", ",", ";", "|"):
        counts = [ln.count(delim) for ln in lines[:20]]
        if counts[0] >= 1 and len(set(counts)) == 1:
            rows = list(csv.reader(io.StringIO("\n".join(lines)), delimiter=delim))
            cand = _frame_from_rows(rows, "text", name)
            return cand
    return None


TEXT_EXTRACT_PROMPT = """You convert messy text into ONE table.
Return ONLY a JSON object, no markdown, in exactly this shape:
{"table_name": "short_snake_case_name", "columns": ["col_a", "col_b"], "rows": [["v1", "v2"], ["v3", "v4"]]}
Rules:
- Every row has exactly as many values as there are columns.
- Use null for missing values. All values are strings or null.
- Keep numbers as digits only (no currency symbols). Keep dates exactly as written.
- Do not invent rows or values that are not in the text. Max 300 rows.
TEXT:
"""


def parse_llm_table(raw: str) -> TableCandidate:
    s = (raw or "").strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s, flags=re.I)
    start, end = s.find("{"), s.rfind("}")
    if start < 0 or end <= start:
        raise IngestError("The AI could not turn this text into a table. Try pasting rows separated by tabs or commas.")
    try:
        obj = json.loads(s[start:end + 1])
        cols, rows = obj["columns"], obj["rows"]
        assert isinstance(cols, list) and isinstance(rows, list) and cols
    except Exception:
        raise IngestError("The AI answer was not a valid table. Please try again or paste rows as CSV.")
    if len(cols) > 30 or len(rows) > 500:
        raise IngestError("Too much data for text import (max 30 columns, 500 rows). Upload a file instead.")
    fixed = []
    for r in rows:
        r = list(r) if isinstance(r, list) else [r]
        r = (r + [None] * len(cols))[: len(cols)]
        fixed.append([None if v is None else str(v) for v in r])
    cand = _frame_from_rows([cols] + fixed, "llm", table_name_from(obj.get("table_name") or "text_data"), header_hint=True)
    cand.warnings.append("Extracted by AI from text. Please review every value before importing.")
    return cand


# ---------------------------------------------------------------- type inference
_BOOL = {"true", "false", "yes", "no", "t", "f", "y", "n"}
_ISO_DT = re.compile(r"^\d{4}-\d{1,2}-\d{1,2}([ T]\d{1,2}:\d{2}(:\d{2}(\.\d+)?)?)?(Z|[+-]\d{2}:?\d{2})?$")
_SLASH_DT = re.compile(r"^(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2,4})( \d{1,2}:\d{2}(:\d{2})?)?$")
_NAME_DT = re.compile(r"^(\d{1,2}[ \-][A-Za-z]{3,9}[ \-,]+\d{2,4}|[A-Za-z]{3,9} \d{1,2},? \d{2,4})( \d{1,2}:\d{2}(:\d{2})?)?$")


def _infer_column(name: str, s: pd.Series) -> tuple[str, list[str]]:
    vals = [v for v in s.tolist() if v is not None]
    warns: list[str] = []
    if not vals:
        return "text", warns
    low = {v.lower() for v in vals}
    if low <= _BOOL:
        return "boolean", warns
    hinted_text = any(h in name for h in TEXT_HINT_COLS)
    stripped = [_strip_currency(v) for v in vals]
    if all(_NUM_RE.match(v) for v in stripped):
        if hinted_text or any(re.match(r"^[+-]?0\d", v) for v in stripped):
            return "text", ["Looks like an ID/phone/code, kept as text."] if not hinted_text else warns
        if any(len(re.sub(r"\D", "", v.split(".")[0])) > 15 for v in stripped):
            return "text", ["Very long numbers kept as text."]
        if all(re.fullmatch(r"[+-]?\d+", v) for v in stripped):
            big = any(abs(int(v)) > 2_147_483_647 for v in stripped)
            return ("bigint" if big else "integer"), warns
        return "numeric", warns
    if all(_ISO_DT.match(v) for v in vals):
        return _datetime_type(vals, False), warns
    slash = [_SLASH_DT.match(v) for v in vals]
    if all(slash):
        a = [int(m.group(1)) for m in slash]
        b = [int(m.group(2)) for m in slash]
        if max(a) > 12:
            dayfirst = True
        elif max(b) > 12:
            dayfirst = False
        else:
            dayfirst = True
            warns.append("Dates like 05/06/2026 were read as DD/MM/YYYY.")
        return _datetime_type(vals, dayfirst), warns
    if all(_NAME_DT.match(v) for v in vals):
        return _datetime_type(vals, False), warns
    return "text", warns


def _parse_dt(vals: list[str], dayfirst: bool) -> pd.Series:
    p = pd.to_datetime(pd.Series(vals, dtype=object), errors="coerce", dayfirst=dayfirst, format="mixed", utc=True)
    return p


def _datetime_type(vals: list[str], dayfirst: bool) -> str:
    p = _parse_dt(vals, dayfirst)
    if p.isna().any():
        return "text"
    return "date" if (p.dt.hour.eq(0) & p.dt.minute.eq(0) & p.dt.second.eq(0)).all() else "timestamp"


def infer_schema(df: pd.DataFrame) -> list[ColumnInfo]:
    out = []
    for col in df.columns:
        s = df[col]
        t, w = _infer_column(col, s)
        vals = [v for v in s.tolist() if v is not None]
        out.append(ColumnInfo(name=col, pg_type=t, nulls=len(s) - len(vals), sample=vals[:3], warnings=w))
    return out


ALLOWED_TYPES = {"text", "boolean", "integer", "bigint", "numeric", "date", "timestamp"}


def to_typed_frame(df: pd.DataFrame, schema: list[ColumnInfo]) -> pd.DataFrame:
    """Convert to real Python types. A value that cannot convert becomes NULL and is counted by the caller."""
    out = {}
    for ci in schema:
        s = df[ci.name]
        if ci.pg_type == "text":
            out[ci.name] = s.astype(object)
        elif ci.pg_type == "boolean":
            out[ci.name] = pd.Series([None if v is None else v.lower() in ("true", "yes", "t", "y") for v in s.tolist()], dtype=object)
        elif ci.pg_type in ("integer", "bigint"):
            out[ci.name] = pd.Series([None if v is None else int(_strip_currency(v)) for v in s.tolist()], dtype=object)
        elif ci.pg_type == "numeric":
            out[ci.name] = pd.Series([None if v is None else float(_strip_currency(v)) for v in s.tolist()], dtype=object)
        else:
            vals = s.tolist()
            idx = [i for i, v in enumerate(vals) if v is not None]
            sample = [vals[i] for i in idx]
            dayfirst = bool(sample) and bool(_SLASH_DT.match(sample[0])) and _infer_dayfirst(sample)
            parsed = _parse_dt(sample, dayfirst) if sample else pd.Series([], dtype="datetime64[ns, UTC]")
            res: list[object] = [None] * len(vals)
            for i, ts in zip(idx, parsed.tolist()):
                if pd.isna(ts):
                    continue
                py = ts.to_pydatetime().replace(tzinfo=None)
                res[i] = py.date() if ci.pg_type == "date" else py
            out[ci.name] = pd.Series(res, dtype=object)
    return pd.DataFrame(out, dtype=object)


def _infer_dayfirst(vals: list[str]) -> bool:
    m = [_SLASH_DT.match(v) for v in vals]
    m = [x for x in m if x]
    if not m:
        return False
    if max(int(x.group(1)) for x in m) > 12:
        return True
    if max(int(x.group(2)) for x in m) > 12:
        return False
    return True


# ------------------------------------------------------------------------ preview
def build_preview(c: TableCandidate) -> dict:
    schema = infer_schema(c.df)
    warnings = list(c.warnings)
    for ci in schema:
        warnings += [f"{ci.name}: {w}" for w in ci.warnings]
    return {
        "table_name": c.name,
        "source": c.source,
        "row_count": int(len(c.df)),
        "columns": [
            {"name": ci.name, "type": ci.pg_type, "nulls": ci.nulls, "sample": ci.sample}
            for ci in schema
        ],
        "sample_rows": [[v for v in row] for row in c.df.head(15).values.tolist()],
        "warnings": warnings,
    }
