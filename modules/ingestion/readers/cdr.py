"""Pure CSV / Excel / telecom operator CDR normalization helpers.

Intentionally has NO imports from modules.flags or modules.timeline so both
modules.ingestion and ui.ingestion can import it in any order without circular imports.
"""
from __future__ import annotations

import csv
import io
import re
from pathlib import Path
from typing import Iterable, Optional

EXCEL_EXTENSIONS = {".xlsx", ".xls"}

# Telecom operator CDR exports (Airtel, Jio, Vi, BSNL ...): a title block above the real header,
# a footer line below the data, and their own column names. They are mapped onto the call log columns.
CDR_DIRECTIONS = {
    "OUT": "outgoing",
    "CALL-OUT": "outgoing",
    "MO": "outgoing",
    "IN": "incoming",
    "CALL-IN": "incoming",
    "MT": "incoming",
    "SMT": "SMS received",
    "SMS-IN": "SMS received",
    "SMO": "SMS sent",
    "SMS-OUT": "SMS sent",
    "VDO-OUT": "outgoing video",
    "VDO-IN": "incoming video",
    "CALL-FORWARDING": "call forwarding",
    "CF": "call forwarding",
}
CDR_NUMBER = ("b party no", "b party number", "b_party_no", "other party no", "called/calling no", "calledb", "called b")
CDR_TYPE = ("call type", "call_type", "calltype", "type")
CDR_DATE = ("date", "call date", "call_date", "calldate")
CDR_TIME = ("time", "call time", "call_time", "calltime")
CDR_DURATION = ("durs", "duration", "dur(s)", "duration(s)", "call duration", "callduration")

_PLACEHOLDERS = {"", "-", "--", "---", "na", "n/a", "none", "null", "nan"}
_LAT_LON = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*[,/\s]\s*(-?\d+(?:\.\d+)?)\s*$")
_FLOAT_INT = re.compile(r"^(\d+)\.0+$")


def clean_cdr_value(val: str) -> str:
    s = (val or "").strip()
    if s.lower() in _PLACEHOLDERS:
        return ""
    m = _FLOAT_INT.match(s)
    return m.group(1) if m else s


def canonical_phone(raw: str) -> str:
    """Canonical phone key for matching across +91 / 91 / 0 / spaced variants.

    Leaves short codes and alphanumeric sender IDs untouched.
    """
    cleaned = clean_cdr_value(raw)
    if not cleaned:
        return ""
    digits = re.sub(r"\D", "", cleaned)
    if not digits or len(digits) < len(re.sub(r"[\s+\-()]", "", cleaned)):
        return cleaned.lower()
    if len(digits) == 12 and digits.startswith("91"):
        return digits[2:]
    if len(digits) == 11 and digits.startswith("0"):
        return digits[1:]
    return digits


def parse_lat_lon(raw: str) -> Optional[tuple[float, float]]:
    s = clean_cdr_value(raw)
    if not s:
        return None
    m = _LAT_LON.match(s)
    if not m:
        return None
    lat, lon = float(m.group(1)), float(m.group(2))
    if (lat == 0.0 and lon == 0.0) or not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    return lat, lon


def _format_lat_lon(raw_pair: str, lat_raw: str = "", lon_raw: str = "") -> str:
    coords = parse_lat_lon(raw_pair)
    if coords is None and lat_raw and lon_raw:
        coords = parse_lat_lon(f"{lat_raw},{lon_raw}")
    if coords is None:
        return ""
    return f"{coords[0]:.6f}, {coords[1]:.6f}"


def extract_cdr_meta(row: dict[str, str]) -> dict[str, str]:
    """Pull optional telecom CDR metadata columns without adding empty keys for plain call logs."""
    def first(*names: str) -> str:
        for n in names:
            v = clean_cdr_value(row.get(n, ""))
            if v:
                return v
        return ""

    out: dict[str, str] = {}
    fields = {
        "target_number": first("target no", "target_no", "callinga", "calling a", "mobile"),
        "call_type": first("call type", "call_type", "calltype"),
        "service_type": first("service type", "service_type"),
        "imei": first("imei", "imeia"),
        "imsi": first("imsi", "imsia"),
        "first_cgi": first("first cgi", "firstcellida", "first_cgi"),
        "last_cgi": first("last cgi", "lastcellida", "lastcellid", "last_cgi"),
        "call_forwarding": first("call fow no", "call forwarding", "call_forwarding", "forwarded_to"),
        "roaming_network": first("roam nw", "roaming network", "roam_nw"),
        "vowifi_ip": first("vowifi first ue ip", "vowifi_first_ue_ip"),
    }
    if fields["call_forwarding"] == "0":
        fields["call_forwarding"] = ""
    first_ll = _format_lat_lon(
        row.get("first cgi lat/long", ""),
        row.get("latitude", ""),
        row.get("langitude", "") or row.get("longitude", ""),
    )
    last_ll = _format_lat_lon(row.get("last cgi lat/long", ""))
    if first_ll:
        fields["first_lat_lon"] = first_ll
    if last_ll:
        fields["last_lat_lon"] = last_ll
    for k, v in fields.items():
        if v:
            out[k] = v
    return out


def _norm(h: str) -> str:
    return " ".join(str(h or "").split()).lower()


def _pick(cols: list[str], names: tuple[str, ...]) -> Optional[int]:
    return next((cols.index(n) for n in names if n in cols), None)


def cdr_header_row(rows: list[list[str]]) -> Optional[int]:
    for i, r in enumerate(rows[:40]):
        cols = [_norm(c) for c in r]
        if (_pick(cols, CDR_NUMBER) is not None and _pick(cols, CDR_DATE) is not None
                and _pick(cols, CDR_DURATION) is not None):
            return i
    return None


def _cdr_datetime(date: str, time: str) -> str:
    date = date.strip()
    if " " in date and date.endswith("00:00:00"):  # Excel date cell read as a timestamp
        date = date.split(" ")[0]
    time = time.strip()
    if " " in time:  # Excel time cell read as "1900-01-01 09:33:39"
        time = time.split(" ")[-1]
    return f"{date} {time}".strip()


def normalize_cdr(text: str) -> str:
    """If the text is an operator CDR, return a clean call log CSV; otherwise return it unchanged.

    The output keeps every original column and adds datetime, direction, number and duration_s in front."""
    try:
        rows = list(csv.reader(io.StringIO(text)))
    except csv.Error:
        return text
    first = {_norm(c) for c in rows[0]} if rows else set()
    if {"datetime", "number", "direction", "duration_s"} <= first:
        return text
    at = cdr_header_row(rows)
    if at is None:
        return text
    header = [" ".join(str(h).split()) for h in rows[at]]
    cols = [h.lower() for h in header]
    i_num, i_date, i_dur = _pick(cols, CDR_NUMBER), _pick(cols, CDR_DATE), _pick(cols, CDR_DURATION)
    i_type, i_time = _pick(cols, CDR_TYPE), _pick(cols, CDR_TIME)
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["datetime", "direction", "number", "duration_s", *header])
    for r in rows[at + 1:]:
        r = (r + [""] * len(header))[: len(header)]
        raw_num = clean_cdr_value(r[i_num])
        if not raw_num or not r[i_date].strip():  # blank lines and the report footer
            continue
        kind = r[i_type].strip() if i_type is not None else ""
        dur = clean_cdr_value(r[i_dur])
        w.writerow([
            _cdr_datetime(r[i_date], r[i_time] if i_time is not None else ""),
            CDR_DIRECTIONS.get(kind.upper(), kind),
            raw_num,
            dur,
            *r,
        ])
    return out.getvalue()


def header_cells(lines: Iterable[str]) -> list[str]:
    return [(h or "").strip() for h in next(csv.reader(lines), [])]


def _known_table_header(csv_text: str) -> bool:
    cols = {h.lower() for h in header_cells(io.StringIO(csv_text))}
    return ("body" in cols or {"number", "direction", "duration_s"} <= cols
            or {"file_name", "created", "modified"} <= cols)


def excel_to_csv(data: bytes, extension: str) -> str:
    """Convert an .xlsx or .xls workbook into CSV text (operator CDRs are normalized).

    Checks the first sheet first; if it is not a recognised table/CDR and other sheets exist,
    scans remaining sheets for the first recognisable export.
    """
    import pandas as pd

    engine = "openpyxl" if extension == ".xlsx" else "xlrd"
    xf = pd.ExcelFile(io.BytesIO(data), engine=engine)
    first_csv = ""
    for i, sheet in enumerate(xf.sheet_names):
        df = xf.parse(sheet_name=sheet, dtype=str, keep_default_na=False, header=None)
        candidate = normalize_cdr(df.to_csv(index=False, header=False))
        if i == 0:
            first_csv = candidate
        if _known_table_header(candidate):
            return candidate
    return first_csv


def read_header_for_path(path: Path) -> list[str]:
    """Read the normalised header row of a CSV or Excel export."""
    if path.suffix.lower() in EXCEL_EXTENSIONS:
        return header_cells(io.StringIO(excel_to_csv(path.read_bytes(), path.suffix.lower())))
    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as f:
        head = [line for _, line in zip(range(45), f)]
    return header_cells(io.StringIO(normalize_cdr("".join(head))))
