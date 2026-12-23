"""Comprehensive synthetic tests for all 9 newly supported forensic evidence formats:
XML, SQL dumps, SQLite DBs, ZIP archives, LOG files, Plain TXT, JSON, PDF, and DOCX.

Covers individual uploads, folder/CLI ingestion, mixed-format ZIP archives with chain of
custody, security controls (XXE, ZIP bombs, path traversal, non-executing SQL, read-only
SQLite), corrupted/encrypted/empty/large/duplicate handling, PII log redaction, reports,
and Streamlit UI screens.
"""
from __future__ import annotations

import io
import json
import sqlite3
import struct
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest
from docx import Document
from fpdf import FPDF
from pypdf import PdfReader, PdfWriter
from streamlit.testing.v1 import AppTest

from modules.flags import run_case
from modules.ingestion.readers.docx_file import docx_preview
from modules.ingestion.readers.json_file import json_preview
from modules.ingestion.readers.pdf_file import pdf_preview
from modules.ingestion.readers.redaction import redact_pii
from modules.ingestion.readers.sql_file import sql_preview
from modules.ingestion.readers.sqlite_file import sqlite_preview
from modules.ingestion.readers.xml_file import xml_preview
from modules.ingestion.readers.zip_file import zip_preview
from ui.db import repo
from ui.ingestion import store
from ui.ingestion.validator import ValidationFailed, validate_upload
from ui.review.report import build_report, write_json, write_pdf
from ui.services import case_service, processing_service

MB = 1024 * 1024
APP = str(Path(__file__).resolve().parent.parent / "app.py")


# ------------------------------------------------------------------ synthetic builders
def make_xml() -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<audit_export>\n'
        '  <record id="1" timestamp="2026-03-12 10:42:00" actor="Asha">\n'
        '    <action>Transfer Rs 5,000 to VPA shop@okaxis</action>\n'
        '    <status>completed</status>\n'
        '  </record>\n'
        '  <record id="2" timestamp="2026-03-12 10:45:00" actor="System">\n'
        '    <action>Login alert from Mumbai</action>\n'
        '  </record>\n'
        '</audit_export>\n'
    ).encode("utf-8")


def make_sql() -> bytes:
    return (
        "-- Synthetic SQLite dump (must never be executed)\n"
        "CREATE TABLE transactions (\n"
        "  id INTEGER PRIMARY KEY,\n"
        "  created_at TEXT,\n"
        "  sender TEXT,\n"
        "  note TEXT\n"
        ");\n"
        "INSERT INTO transactions (id, created_at, sender, note) VALUES\n"
        "  (1, '2026-03-12 10:42:00', 'Asha', 'Paid Rs 15,000'),\n"
        "  (2, '2026-03-12 10:46:00', 'Vendor', 'Receipt issued');\n"
        "DROP TABLE IF EXISTS sensitive_table;\n"
    ).encode("utf-8")


def make_sqlite(tmp_path: Path, row_count: int = 3) -> bytes:
    db_path = tmp_path / "synthetic.sqlite"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, timestamp TEXT, sender TEXT, body TEXT)")
    for i in range(1, row_count + 1):
        conn.execute(
            "INSERT INTO messages VALUES (?, ?, ?, ?)",
            (i, f"2026-03-12 10:{i % 60:02d}:00", "Asha", f"Synthetic record {i} Rs {i * 100}"),
        )
    conn.commit()
    conn.close()
    return db_path.read_bytes()


def make_log() -> bytes:
    return (
        "2026-03-12 10:40:00,120 [INFO] auth.service: User Asha signed in\n"
        "2026-03-12 10:41:15,500 [WARNING] payment.api: Retry requested for Rs 5,000\n"
        "2026-03-12 10:42:05,000 [ERROR] ledger.worker: Transaction timeout\n"
        '10.0.0.1 - asha [12/Mar/2026:10:43:00 +0530] "POST /api/pay HTTP/1.1" 401 256\n'
        '{"timestamp": "2026-03-12T10:44:00+05:30", "level": "INFO", "service": "notifier", "message": "Alert sent"}\n'
    ).encode("utf-8")


def make_plain_txt() -> bytes:
    return (
        "Investigation Case Memo (Synthetic)\n"
        "12 Mar 2026, 10:42 am - Statement: main Delhi mein hoon and paid Rs 5,000 to demo@okaxis\n"
        "Follow-up note without a timestamp.\n"
    ).encode("utf-8")


def make_json() -> bytes:
    payload = {
        "export_source": "synthetic_app",
        "device": {"os": "Android", "model": "DemoPhone"},
        "records": [
            {"timestamp": "2026-03-12T10:42:00+05:30", "sender": "Asha", "message": "Paid Rs 2,500", "nested": {"city": "Delhi"}},
            {"timestamp": "2026-03-12T10:45:00+05:30", "sender": "System", "message": "Session refreshed"},
        ],
    }
    return json.dumps(payload, indent=2).encode("utf-8")


def make_pdf(*, backdated_mod: bool = False, encrypted: bool = False) -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.cell(0, 10, "Synthetic Forensic Statement - Page 1", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 10, "12 Mar 2026, 10:42 am - Paid Rs 15,000 at Mumbai", new_x="LMARGIN", new_y="NEXT")
    pdf.add_page()
    pdf.cell(0, 10, "Page 2 appendix without date", new_x="LMARGIN", new_y="NEXT")
    raw = bytes(pdf.output())

    reader = PdfReader(io.BytesIO(raw))
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    meta = {
        "/Title": "Synthetic Report",
        "/Author": "Test Analyst",
        "/CreationDate": "D:20260312100000+05'30'",
        "/ModDate": "D:20260311100000+05'30'" if backdated_mod else "D:20260312110000+05'30'",
    }
    writer.add_metadata(meta)
    if encrypted:
        writer.encrypt("secret123")
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def make_docx(*, backdated_mod: bool = False) -> bytes:
    doc = Document()
    doc.core_properties.title = "Synthetic Witness Note"
    doc.core_properties.author = "Asha"
    doc.core_properties.created = datetime(2026, 3, 12, 5, 0, 0, tzinfo=timezone.utc)
    doc.core_properties.modified = (
        datetime(2026, 3, 11, 5, 0, 0, tzinfo=timezone.utc)
        if backdated_mod
        else datetime(2026, 3, 12, 6, 0, 0, tzinfo=timezone.utc)
    )
    doc.add_heading("Case Chronology", level=1)
    doc.add_paragraph("12 Mar 2026, 10:42 am - main Delhi mein hoon")
    tbl = doc.add_table(rows=2, cols=3)
    for c, h in enumerate(["Date", "Amount", "Note"]):
        tbl.cell(0, c).text = h
    for c, v in enumerate(["12-03-2026 10:45:00", "Rs 5,000", "UPI transfer"]):
        tbl.cell(1, c).text = v
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def make_zip(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


def make_zip_with_encrypted_flag(entries: dict[str, bytes], enc_name: str) -> bytes:
    """Create a ZIP containing normal files plus one entry with the encryption bit set."""
    raw = make_zip({**entries, enc_name: b"secret payload"})
    # Flip general purpose bit 0 (encrypted) in both local header and central directory for enc_name
    b = bytearray(raw)
    enc_bytes = enc_name.encode("utf-8")
    # Local file header signature PK\x03\x04
    idx = b.find(b"PK\x03\x04")
    while idx != -1:
        name_len = struct.unpack_from("<H", b, idx + 26)[0]
        fname = bytes(b[idx + 30 : idx + 30 + name_len])
        if fname == enc_bytes:
            flags = struct.unpack_from("<H", b, idx + 6)[0]
            struct.pack_into("<H", b, idx + 6, flags | 0x1)
        idx = b.find(b"PK\x03\x04", idx + 4)
    # Central directory signature PK\x01\x02
    idx = b.find(b"PK\x01\x02")
    while idx != -1:
        name_len = struct.unpack_from("<H", b, idx + 28)[0]
        fname = bytes(b[idx + 46 : idx + 46 + name_len])
        if fname == enc_bytes:
            flags = struct.unpack_from("<H", b, idx + 8)[0]
            struct.pack_into("<H", b, idx + 8, flags | 0x1)
        idx = b.find(b"PK\x01\x02", idx + 4)
    return bytes(b)


# ------------------------------------------------------------------ 1. Individual format uploads & parsing
def test_all_nine_new_formats_upload_process_and_preview(new_case, tmp_path):
    cid = new_case("All Formats")
    files = [
        ("records.xml", make_xml(), "xml"),
        ("dump.sql", make_sql(), "sql"),
        ("app.sqlite", make_sqlite(tmp_path), "sqlite"),
        ("events.log", make_log(), "log"),
        ("memo.txt", make_plain_txt(), "text"),
        ("payload.json", make_json(), "json"),
        ("statement.pdf", make_pdf(), "pdf"),
        ("chronology.docx", make_docx(), "docx"),
    ]

    stored_ids = {}
    for fname, data, expected_kind in files:
        checked = validate_upload(fname, data, 10 * MB)
        assert checked.source_kind == expected_kind, fname
        res = case_service.upload(cid, fname, data, "pytest")
        assert res.ok, f"{fname}: {res.message}"
        stored_ids[expected_kind] = res.evidence_id

    # Verify original SQLite file is untouched before & after processing
    sq_ev = repo.get_evidence(cid, stored_ids["sqlite"])
    sq_path = Path(sq_ev.stored_path)
    sq_before = sq_path.read_bytes()

    run = processing_service.process_case(cid, "pytest")
    assert run.status == "ok", run.failures
    assert run.failures == []
    assert sq_path.read_bytes() == sq_before

    kinds_present = {e.source_kind for e in run.events}
    assert {"xml", "sql", "sqlite", "log", "text", "json", "pdf", "docx"} <= kinds_present

    # Check source references & format-specific metadata
    assert any(e.source_kind == "xml" and "/audit_export/record" in (e.source.segment or "") for e in run.events)
    assert any(e.source_kind == "sql" and e.type == "sql_schema" and e.meta.get("table") == "transactions" for e in run.events)
    assert any(e.source_kind == "sql" and e.type == "sql_record" and e.source.line is not None for e in run.events)
    assert any(e.source_kind == "sqlite" and e.type == "db_record" and e.meta.get("table") == "messages" for e in run.events)
    assert any(e.source_kind == "log" and e.type == "log_error" and e.meta.get("level") == "ERROR" for e in run.events)
    assert any(e.source_kind == "text" and e.vpa == "demo@okaxis" for e in run.events)
    assert any(e.source_kind == "json" and (e.source.segment or "").startswith("$.records[") for e in run.events)
    assert any(e.source_kind == "pdf" and e.source.segment == "page 1" for e in run.events)
    assert any(e.source_kind == "docx" and e.type == "document_heading" for e in run.events)
    assert any(e.source_kind == "docx" and e.type == "document_table_row" for e in run.events)

    # Verify preview helpers on stored files
    assert xml_preview(Path(repo.get_evidence(cid, stored_ids["xml"]).stored_path))["root_tag"] == "audit_export"
    assert "transactions" in sql_preview(Path(repo.get_evidence(cid, stored_ids["sql"]).stored_path))["tables"]
    assert sqlite_preview(sq_path)["selected_table"] == "messages"
    assert json_preview(Path(repo.get_evidence(cid, stored_ids["json"]).stored_path))["top_type"] == "dict"
    assert pdf_preview(Path(repo.get_evidence(cid, stored_ids["pdf"]).stored_path))["total_pages"] == 2
    assert docx_preview(Path(repo.get_evidence(cid, stored_ids["docx"]).stored_path))["total_tables"] == 1

    # Verify SHA-256 integrity across every stored file
    assert all(r["intact"] for r in case_service.verify_integrity(cid, "pytest"))

    # Verify JSON & PDF report generation includes all evidence
    report = build_report(cid, "pytest")
    assert len(report["evidence"]) == len(files)
    json_out = write_json(cid, "pytest")
    pdf_out = write_pdf(cid, "pytest")
    assert json_out.is_file() and pdf_out.read_bytes()[:4] == b"%PDF"


# ------------------------------------------------------------------ 2. Mixed-format ZIP + chain of custody
def test_mixed_zip_extracts_supported_members_with_chain_of_custody(new_case, tmp_path):
    cid = new_case("Mixed ZIP")
    nested_zip = make_zip({"inner.txt": b"nested content"})
    archive = make_zip_with_encrypted_flag(
        {
            "docs/note.docx": make_docx(),
            "data/records.xml": make_xml(),
            "db/app.db": make_sqlite(tmp_path),
            "logs/app.log": make_log(),
            "nested/sub.zip": nested_zip,
            "bad/malware.exe": b"MZ\x90\x00",
        },
        enc_name="secret/locked.txt",
    )

    res = case_service.upload(cid, "bundle.zip", archive, "pytest")
    assert res.ok, res.message
    parent_id = res.evidence_id

    evidence = repo.list_evidence(cid)
    # 1 parent ZIP + 4 supported extracted members (docx, xml, db, log)
    assert len(evidence) == 5
    parent_ev = repo.get_evidence(cid, parent_id)
    assert len(parent_ev.provenance["archive_members"]) == 4
    # Encrypted member, nested zip, and unsupported .exe are gracefully skipped & logged
    assert len(parent_ev.provenance["archive_skipped"]) == 3

    children = [e for e in evidence if e.evidence_id != parent_id]
    for child in children:
        assert child.provenance["archive_parent_evidence_id"] == parent_id
        assert child.provenance["archive_parent_sha256"] == parent_ev.sha256
        assert child.provenance["archive_member_path"]

    run = processing_service.process_case(cid, "pytest")
    assert run.status == "ok", run.failures
    assert {"zip", "docx", "xml", "sqlite", "log"} <= {e.source_kind for e in run.events}
    # Events from extracted members carry archive parent linkage
    assert any(e.meta.get("archive_parent_evidence_id") == parent_id for e in run.events if e.source_kind == "xml")
    assert zip_preview(Path(parent_ev.stored_path))["encrypted_count"] == 1

    report = build_report(cid, "pytest")
    child_entries = [e for e in report["evidence"] if e["archive_parent_evidence_id"] == parent_id]
    assert len(child_entries) == 4


# ------------------------------------------------------------------ 3. Security controls & failure handling
def test_security_xxe_zip_bomb_path_traversal_encrypted_and_corrupted():
    # XXE / DTD attack blocked
    xxe = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><root>&xxe;</root>'
    with pytest.raises(ValidationFailed, match="Unsafe XML"):
        validate_upload("xxe.xml", xxe, 10 * MB)

    # Billion laughs entity expansion blocked
    laughs = b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;">]><r>&lol2;</r>'
    with pytest.raises(ValidationFailed, match="Unsafe XML"):
        validate_upload("laughs.xml", laughs, 10 * MB)

    # Path traversal inside ZIP blocked
    traversal_zip = make_zip({"../../evil.txt": b"escape"})
    with pytest.raises(ValidationFailed, match="path traversal"):
        validate_upload("evil.zip", traversal_zip, 10 * MB)

    # ZIP bomb (compression ratio > 100:1) blocked
    bomb_zip = make_zip({"bomb.txt": b"A" * (5 * 1024 * 1024)})
    with pytest.raises(ValidationFailed, match="compression ratio"):
        validate_upload("bomb.zip", bomb_zip, 10 * MB)

    # Password-encrypted PDF rejected gracefully
    with pytest.raises(ValidationFailed, match="password-encrypted"):
        validate_upload("locked.pdf", make_pdf(encrypted=True), 10 * MB)

    # Fake/corrupted files rejected by actual content, not extension
    with pytest.raises(ValidationFailed, match="SQLite 3"):
        validate_upload("fake.sqlite3", b"not a database", 10 * MB)
    with pytest.raises(ValidationFailed, match="%PDF-"):
        validate_upload("fake.pdf", b"not a pdf", 10 * MB)
    with pytest.raises(ValidationFailed, match="Word document"):
        validate_upload("fake.docx", make_zip({"hello.txt": b"hi"}), 10 * MB)
    with pytest.raises(ValidationFailed, match="not a valid ZIP"):
        validate_upload("corrupt.zip", b"not a zip", 10 * MB)
    with pytest.raises(ValidationFailed, match="empty"):
        validate_upload("empty.log", b"", 10 * MB)
    with pytest.raises(ValidationFailed, match="valid JSON"):
        validate_upload("corrupt.json", b"{bad json", 10 * MB)


def test_duplicate_evidence_and_document_date_conflict_flag(new_case):
    cid = new_case("Metadata Flag & Dupes")
    docx_backdated = make_docx(backdated_mod=True)
    pdf_backdated = make_pdf(backdated_mod=True)

    r1 = case_service.upload(cid, "backdated.docx", docx_backdated, "pytest")
    r2 = case_service.upload(cid, "copy.docx", docx_backdated, "pytest")
    r3 = case_service.upload(cid, "backdated.pdf", pdf_backdated, "pytest")
    assert r1.ok and not r2.ok and "Identical" in r2.message and r3.ok

    run = processing_service.process_case(cid, "pytest")
    assert run.status == "ok", run.failures
    # R10_file_dates detects modified < created on both DOCX and PDF document metadata
    meta_flags = [f for f in run.flags if f.subtype == "metadata_mismatch"]
    assert len(meta_flags) == 2


# ------------------------------------------------------------------ 4. Folder / CLI ingestion & large streaming file
def test_cli_folder_ingestion_and_large_streaming_log(tmp_path):
    case_dir = tmp_path / "cli_case"
    case_dir.mkdir()
    (case_dir / "records.xml").write_bytes(make_xml())
    (case_dir / "dump.sql").write_bytes(make_sql())
    (case_dir / "app.sqlite3").write_bytes(make_sqlite(tmp_path, row_count=5))
    (case_dir / "doc.docx").write_bytes(make_docx())
    (case_dir / "doc.pdf").write_bytes(make_pdf())
    (case_dir / "data.json").write_bytes(make_json())
    (case_dir / "note.txt").write_bytes(make_plain_txt())
    (case_dir / "bundle.zip").write_bytes(make_zip({"inside.log": make_log()}))
    # Large streaming log (>5000 lines) must stay bounded without exhausting memory
    big_log = "\n".join(f"2026-03-12 10:00:{i % 60:02d} [INFO] worker: line {i}" for i in range(6000))
    (case_dir / "large.log").write_text(big_log, encoding="utf-8")

    res = run_case(case_dir)
    assert res.problems == []
    kinds = {e.source_kind for e in res.events}
    assert {"xml", "sql", "sqlite", "docx", "pdf", "json", "text", "zip", "log"} <= kinds
    large_log_events = [e for e in res.events if e.source.file == "large.log"]
    assert len(large_log_events) == 5000
    assert any("log line cap" in n for n in res.notes)


# ------------------------------------------------------------------ 5. PII redaction & Streamlit UI smoke test
def test_pii_redaction_helper():
    raw = "Failed for user@example.com phone +91 98765-43210 upi demo@okaxis ip 192.168.1.55"
    redacted = redact_pii(raw)
    assert "user@example.com" not in redacted
    assert "98765" not in redacted
    assert "demo@okaxis" not in redacted
    assert "192.168.1.55" not in redacted


def test_ui_screens_render_cleanly_for_extended_formats(new_case, tmp_path):
    cid = new_case("UI Multi-Format")
    assert case_service.upload(cid, "records.xml", make_xml(), "pytest").ok
    assert case_service.upload(cid, "app.sqlite", make_sqlite(tmp_path), "pytest").ok
    assert case_service.upload(cid, "doc.docx", make_docx(backdated_mod=True), "pytest").ok
    assert case_service.upload(cid, "doc.pdf", make_pdf(), "pytest").ok
    assert case_service.upload(cid, "bundle.zip", make_zip({"inside.json": make_json()}), "pytest").ok
    assert processing_service.process_case(cid, "pytest").status == "ok"

    for nav in ("Dashboard", "Evidence", "Investigation", "Review center", "Source viewer", "Reports"):
        at = AppTest.from_file(APP, default_timeout=60)
        at.session_state["nav"] = nav
        at.session_state["case_id"] = cid
        at.run()
        assert not at.exception, f"{nav} raised: {[str(e.value) for e in at.exception]}"
