"""Read uploaded files whatever their extension says.

Clients often send Excel workbooks renamed to .csv (this happens a lot), so the format is detected from the
file's bytes. Text files may be UTF-8, UTF-16 (Excel's "Unicode text"), Windows-1252, and use any line ending.
"""
from __future__ import annotations

import csv
import io
from pathlib import Path

import pandas as pd

XLSX_MAGIC = b"PK\x03\x04"      # .xlsx / .xlsm are zip files
XLS_MAGIC = b"\xd0\xcf\x11\xe0"  # legacy .xls


def sniff_format(data: bytes) -> str:
    if data.startswith(XLSX_MAGIC):
        return "xlsx"
    if data.startswith(XLS_MAGIC):
        return "xls"
    return "csv"


def _decode(data: bytes) -> str:
    text = _decode_bytes(data)
    return text.replace("\r\n", "\n").replace("\r", "\n")      # Windows and old Mac line endings


def _decode_bytes(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    head = data[:2000]
    if head and head.count(b"\x00") > len(head) // 4:                 # UTF-16 without a byte-order mark
        even, odd = head[0::2].count(0), head[1::2].count(0)
        try:
            return data.decode("utf-16-le" if odd > even else "utf-16-be")
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _find_header_row(df: pd.DataFrame, max_scan: int = 15) -> int:
    """Return the row index that looks like the header (most non-empty text cells).

    Handles sheets that have a title or logo rows above the real header.
    """
    best_row, best_score = -1, -1
    for i in range(min(max_scan, len(df))):
        row = df.iloc[i]
        filled = row.dropna().astype(str).str.strip()
        filled = filled[filled != ""]
        text_like = sum(1 for v in filled if not v.replace(".", "").replace(",", "").isdigit())
        if text_like > best_score:
            best_row, best_score = i, text_like
    return best_row


def read_table(path: str | Path, data: bytes | None = None) -> pd.DataFrame:
    """Read a CSV/Excel file into a DataFrame of strings (no type guessing)."""
    path = Path(path)
    if data is None:
        data = path.read_bytes()
    fmt = sniff_format(data)

    if fmt in ("xlsx", "xls"):
        raw = pd.read_excel(io.BytesIO(data), header=None, dtype=object)
    else:
        text = _decode(data)
        try:
            dialect = csv.Sniffer().sniff(text[:5000], delimiters=",;\t|")
            sep = dialect.delimiter
        except csv.Error:
            sep = ","
        # Read with the csv module, not pandas' strict parser: exports often have title rows, a footer
        # line or a row with a stray extra cell, and rows of different widths must not stop the upload.
        rows = list(csv.reader(io.StringIO(text), delimiter=sep))
        width = max((len(r) for r in rows), default=0)
        raw = pd.DataFrame([r + [""] * (width - len(r)) for r in rows], dtype=object).replace("", pd.NA)

    raw = raw.dropna(how="all").dropna(axis=1, how="all").reset_index(drop=True)
    if raw.empty:
        return pd.DataFrame()

    h = _find_header_row(raw)
    headers = [str(c).strip() if pd.notna(c) else f"Unnamed_{j}" for j, c in enumerate(raw.iloc[h])]
    df = raw.iloc[h + 1:].copy()
    folded: list[int] = []
    if fmt not in ("xlsx", "xls"):
        # Cells to the right of the last header belong to no column. Keep them rather than lose them:
        # append them to the last column (normally Notes) and tell the caller which rows it happened on.
        hw = max((j for j, c in enumerate(raw.iloc[h]) if pd.notna(c)), default=len(headers) - 1) + 1
        if raw.shape[1] > hw:
            extra = df.iloc[:, hw:]
            for pos, (_, vals) in enumerate(extra.iterrows()):
                bits = [str(v).strip() for v in vals if pd.notna(v) and str(v).strip()]
                if bits:
                    last = df.iloc[pos, hw - 1]
                    df.iloc[pos, hw - 1] = " | ".join(([str(last)] if pd.notna(last) else []) + bits)
                    folded.append(pos)
            df = df.iloc[:, :hw]
            headers = headers[:hw]
    df.columns = headers
    df = df.reset_index(drop=True)

    # Normalise every cell to a clean string or None. Excel dates arrive as
    # Timestamps; keep them ISO so the date rule can read them unambiguously.
    def to_str(v):
        if v is None or v is pd.NA or (isinstance(v, float) and pd.isna(v)):
            return None
        if isinstance(v, pd.Timestamp):
            return v.strftime("%Y-%m-%d")
        if hasattr(v, "isoformat") and not isinstance(v, str):
            return v.isoformat()[:10]
        if isinstance(v, float) and v.is_integer():
            return str(int(v))
        s = str(v).strip()
        return s or None

    df = df.apply(lambda col: col.map(to_str))
    df.attrs["source_format"] = fmt
    df.attrs["header_row"] = h
    df.attrs["folded_rows"] = folded      # 0-based data rows that had cells beyond the last header
    return df
