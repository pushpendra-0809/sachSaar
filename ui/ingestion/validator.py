"""Checks an upload before anything is stored: extension, real content type, size and
encoding. Uploaded content is only ever read as data; nothing is executed."""
from __future__ import annotations

import csv
import io
import json
import re
import unicodedata
from dataclasses import dataclass
from email import policy
from email.parser import BytesParser
from pathlib import PurePath

from pydantic import ValidationError

from modules.ingestion.readers.docx_file import validate_docx_bytes
from modules.ingestion.readers.json_file import load_json_document
from modules.ingestion.readers.pdf_file import validate_pdf_bytes
from modules.ingestion.readers.sql_file import looks_like_sql
from modules.ingestion.readers.sqlite_file import validate_sqlite_bytes
from modules.ingestion.readers.text_file import detect_txt_structure
from modules.ingestion.readers.xml_file import UnsafeXmlError, validate_xml_bytes
from modules.ingestion.readers.zip_file import UnsafeZipError, inspect_zip_bytes
from modules.timeline.time_normalizer import zone
from ui.contracts.schemas import CaseSettings, SourceMeta
from ui.ingestion.csv_parser import EXCEL_EXTENSIONS, excel_to_csv, normalize_cdr

ALLOWED = {
    ".txt": "text",
    ".log": "log",
    ".csv": "csv",
    ".xlsx": "excel",
    ".xls": "excel",
    ".eml": "email",
    ".wav": "audio",
    ".mp3": "audio",
    ".json": "json",
    ".xml": "xml",
    ".sql": "sql",
    ".sqlite": "sqlite",
    ".sqlite3": "sqlite",
    ".db": "sqlite",
    ".zip": "zip",
    ".pdf": "pdf",
    ".docx": "docx",
}
SQLITE_EXTENSIONS = {".sqlite", ".sqlite3", ".db"}
CSV_KINDS = {
    "sms": {"body"},
    "call_log": {"number", "direction", "duration_s"},
    "file_meta": {"file_name", "created", "modified"},
}
CHAT_LINE = re.compile(r"^\[?\d{1,2}/\d{1,2}/\d{2,4}")


class ValidationFailed(ValueError):
    """Raised with a message that is safe to show to the user."""


@dataclass(frozen=True)
class ValidatedFile:
    safe_name: str
    extension: str
    detected_type: str
    source_kind: str | None
    role: str
    size_bytes: int


def safe_filename(name: str) -> str:
    base = PurePath(name.replace("\\", "/")).name
    base = unicodedata.normalize("NFKC", base)
    base = re.sub(r"[^\w.\-() ]", "_", base).strip(" .")
    if not base:
        raise ValidationFailed("The file name is empty after removing unsafe characters.")
    return base[:200]


def _decode_text(data: bytes) -> str:
    if b"\x00" in data:
        raise ValidationFailed("The file contains binary data or UTF-16 text. Text exports must be UTF-8.")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as err:
        raise ValidationFailed("The file is not UTF-8 text. Export it again as UTF-8.") from err


def _is_wav(data: bytes) -> bool:
    return len(data) > 44 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"


def _is_mp3(data: bytes) -> bool:
    if data[:3] == b"ID3":
        return True
    return len(data) > 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0


def _is_zip_magic(data: bytes) -> bool:
    return data[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")


def _is_xlsx(data: bytes) -> bool:
    return data[:4] == b"PK\x03\x04"


def _is_xls(data: bytes) -> bool:
    return data[:8] == b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"


def detect_csv_kind(text: str, file_label: str = "CSV") -> str:
    try:
        header = next(csv.reader(io.StringIO(text)))
    except (StopIteration, csv.Error) as err:
        raise ValidationFailed(f"The {file_label} file has no readable header row.") from err
    cols = {h.strip().lower() for h in header}
    for kind, needed in CSV_KINDS.items():
        if needed <= cols:
            return kind
    raise ValidationFailed(
        f"The {file_label} header is not a known export. Expected an SMS export (datetime, sender, body), "
        "a call log (datetime, direction, number, duration_s), an operator CDR (B Party No, Date, Time, Durs) "
        "or file metadata (file_name, created, modified).")


def _check_case_notes(notes: dict) -> None:
    """Refuse notes that would break processing later. 'kind' is optional: the file's own type is used."""
    try:
        CaseSettings.model_validate({k: v for k, v in notes.items() if k in CaseSettings.model_fields})
    except ValidationError as err:
        raise ValidationFailed(f"Case notes: '{err.errors()[0]['loc'][0]}' has the wrong type.") from err
    for name, meta in notes["sources"].items():
        try:
            tz = meta.get("timezone", "Asia/Kolkata")
            SourceMeta.model_validate({"kind": "chat", **meta, "timezone": tz})
            if tz != "from header":
                zone(tz)
        except ValidationError as err:
            field = err.errors()[0]["loc"][0]
            raise ValidationFailed(f"Case notes: '{field}' for {str(name)[:80]} is not valid.") from err
        except (AttributeError, TypeError, ValueError) as err:
            raise ValidationFailed(f"Case notes: the entry for {str(name)[:80]} is not valid "
                                   "(check the time zone, for example Asia/Kolkata).") from err


def validate_upload(filename: str, data: bytes, max_bytes: int) -> ValidatedFile:
    name = safe_filename(filename)
    ext = PurePath(name).suffix.lower()
    if ext not in ALLOWED:
        raise ValidationFailed(f"{ext or 'No extension'} is not supported. Allowed: {', '.join(sorted(ALLOWED))}.")
    size = len(data)
    if size == 0:
        raise ValidationFailed("The file is empty.")
    if size > max_bytes:
        raise ValidationFailed(f"The file is {size / 1_048_576:.1f} MB; the limit is {max_bytes / 1_048_576:.0f} MB.")

    # Binary formats validated strictly by real magic bytes & structure
    if ext == ".wav":
        if not _is_wav(data):
            raise ValidationFailed("The file is named .wav but is not a WAV recording.")
        return ValidatedFile(name, ext, "wav", "audio", "evidence", size)
    if ext == ".mp3":
        if not _is_mp3(data):
            raise ValidationFailed("The file is named .mp3 but is not an MP3 recording.")
        return ValidatedFile(name, ext, "mp3", "audio", "evidence", size)
    if ext in EXCEL_EXTENSIONS:
        if ext == ".xlsx" and not _is_xlsx(data):
            raise ValidationFailed("The file is named .xlsx but is not an Excel workbook.")
        if ext == ".xls" and not _is_xls(data):
            raise ValidationFailed("The file is named .xls but is not an Excel workbook.")
        try:
            csv_text = excel_to_csv(data, ext)
        except Exception as err:
            raise ValidationFailed(f"The Excel file could not be read: {err}") from err
        return ValidatedFile(name, ext, ext.lstrip("."), detect_csv_kind(csv_text, "Excel"), "evidence", size)
    if ext == ".pdf":
        try:
            validate_pdf_bytes(data)
        except ValueError as err:
            raise ValidationFailed(str(err)) from err
        return ValidatedFile(name, ext, "pdf", "pdf", "evidence", size)
    if ext == ".docx":
        if not _is_xlsx(data):
            raise ValidationFailed("The file is named .docx but is not a valid Word document.")
        try:
            validate_docx_bytes(data)
        except ValueError as err:
            raise ValidationFailed(str(err)) from err
        return ValidatedFile(name, ext, "docx", "docx", "evidence", size)
    if ext in SQLITE_EXTENSIONS:
        try:
            validate_sqlite_bytes(data)
        except ValueError as err:
            raise ValidationFailed(str(err)) from err
        return ValidatedFile(name, ext, ext.lstrip("."), "sqlite", "evidence", size)
    if ext == ".zip":
        if not _is_zip_magic(data):
            raise ValidationFailed("The file is named .zip but is not a valid ZIP archive.")
        try:
            inspect_zip_bytes(
                data,
                max_total_bytes=max(max_bytes * 4, 200 * 1024 * 1024),
                max_single_bytes=max_bytes,
                extract_data=False,
            )
        except UnsafeZipError as err:
            raise ValidationFailed(str(err)) from err
        return ValidatedFile(name, ext, "zip", "zip", "evidence", size)
    if ext == ".xml":
        _decode_text(data)
        try:
            validate_xml_bytes(data)
        except UnsafeXmlError as err:
            raise ValidationFailed(str(err)) from err
        return ValidatedFile(name, ext, "xml", "xml", "evidence", size)

    # UTF-8 text-based formats
    text = _decode_text(data)
    if not text.strip():
        raise ValidationFailed("The file contains only whitespace.")

    if ext == ".json":
        try:
            parsed = load_json_document(data)
        except json.JSONDecodeError as err:
            raise ValidationFailed("The JSON file is not valid JSON.") from err
        if isinstance(parsed, dict) and ("planted" in parsed or "traps" in parsed):
            raise ValidationFailed("This looks like a ground-truth answer key. It must never be uploaded as evidence.")
        if isinstance(parsed, dict) and isinstance(parsed.get("sources"), dict):
            _check_case_notes(parsed)
            return ValidatedFile(name, ext, "json", None, "case_notes", size)
        return ValidatedFile(name, ext, "json", "json", "evidence", size)
    if ext == ".csv":
        return ValidatedFile(name, ext, "csv", detect_csv_kind(normalize_cdr(text)), "evidence", size)
    if ext == ".eml":
        msg = BytesParser(policy=policy.default).parsebytes(data)
        if not (msg.get("From") or msg.get("Subject") or msg.get("Date")):
            raise ValidationFailed("The .eml file has no From, Subject or Date header.")
        return ValidatedFile(name, ext, "eml", "email", "evidence", size)
    if ext == ".sql":
        if not looks_like_sql(text):
            raise ValidationFailed("The .sql file does not contain recognizable SQL statements (CREATE, INSERT, etc.).")
        return ValidatedFile(name, ext, "sql", "sql", "evidence", size)
    if ext == ".log":
        return ValidatedFile(name, ext, "log", "log", "evidence", size)

    # .txt: recognize existing structured chat/email exports, otherwise accept as plain text evidence
    detected_kind = detect_txt_structure(text)
    return ValidatedFile(name, ext, "txt", detected_kind, "evidence", size)
