import io
import os
import stat
from pathlib import Path

import pandas as pd
import pytest

from ui.ingestion.store import sha256_bytes, sha256_file
from ui.ingestion.validator import ValidationFailed, safe_filename, validate_upload

MB = 1024 * 1024
CHAT = b"12/03/2026, 10:42 am - Ankit: main Delhi mein hoon\n"


def _make_xlsx(rows: list[dict]) -> bytes:
    buf = io.BytesIO()
    pd.DataFrame(rows).to_excel(buf, index=False, engine="openpyxl")
    return buf.getvalue()


def test_accepts_each_supported_type():
    assert validate_upload("chat.txt", CHAT, MB).source_kind == "chat"
    assert validate_upload("notes.txt", b"just some notes\nno dates", MB).source_kind == "text"
    assert validate_upload("s.csv", b"datetime,sender,body\n1,2,3\n", MB).source_kind == "sms"
    assert validate_upload("c.csv", b"datetime,direction,number,duration_s\n", MB).source_kind == "call_log"
    xlsx_sms = _make_xlsx([{"datetime": "12/03/2026 10:42", "sender": "HDFCBK", "body": "OTP 1234"}])
    xlsx_checked = validate_upload("s.xlsx", xlsx_sms, MB)
    assert xlsx_checked.detected_type == "xlsx" and xlsx_checked.source_kind == "sms"
    assert validate_upload("m.eml", b"From: a@b.c\nSubject: x\n\nbody", MB).source_kind == "email"
    assert validate_upload("a.wav", b"RIFF" + b"\0" * 4 + b"WAVE" + b"\0" * 40, MB).detected_type == "wav"
    assert validate_upload("a.mp3", b"ID3" + b"\0" * 20, MB).detected_type == "mp3"
    assert validate_upload("case_notes.json", b'{"sources": {}}', MB).role == "case_notes"


@pytest.mark.parametrize("name,data,msg", [
    ("x.exe", b"MZ", "not supported"),
    ("fake.wav", b"MZ\x90\x00" * 20, "not a WAV"),
    ("fake.mp3", b"hello world", "not an MP3"),
    ("fake.xlsx", b"not an excel file", "not an Excel"),
    ("fake.xls", b"not an excel file", "not an Excel"),
    ("bad.xlsx", _make_xlsx([{"a": "1", "b": "2"}]), "not a known export"),
    ("bin.txt", b"\x00\x01\x02", "binary"),
    ("bad.sql", b"just plain text without queries", "SQL statements"),
    ("bad.csv", b"a,b,c\n1,2,3\n", "not a known export"),
    ("empty.txt", b"", "empty"),
    ("ground_truth.json", b'{"sources": {}, "planted": []}', "answer key"),
])
def test_rejects_bad_uploads(name, data, msg):
    with pytest.raises(ValidationFailed, match=msg):
        validate_upload(name, data, MB)


def test_size_limit():
    with pytest.raises(ValidationFailed, match="limit"):
        validate_upload("chat.txt", CHAT + b"x" * 2048, 1024)


def test_path_traversal_name_is_neutralised():
    assert safe_filename("../../etc/passwd.txt") == "passwd.txt"
    assert "/" not in safe_filename("..\\..\\evil.csv")


def test_upload_is_hashed_read_only_and_deduplicated(new_case):
    from ui.db import repo
    from ui.services import case_service

    cid = new_case()
    res = case_service.upload(cid, "chat.txt", CHAT, "pytest")
    assert res.ok, res.message
    ev = repo.get_evidence(cid, res.evidence_id)
    path = Path(ev.stored_path)
    assert ev.sha256 == sha256_bytes(CHAT) == sha256_file(path)
    assert not path.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)
    assert path.name.startswith(res.evidence_id)
    again = case_service.upload(cid, "copy.txt", CHAT, "pytest")
    assert not again.ok and "Identical" in again.message


def test_tampered_original_is_detected_and_skipped(new_case):
    from ui.db import repo
    from ui.services import case_service, processing_service

    cid = new_case()
    res = case_service.upload(cid, "chat.txt", CHAT, "pytest")
    path = Path(repo.get_evidence(cid, res.evidence_id).stored_path)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    path.write_bytes(CHAT + b"12/03/2026, 10:43 am - X: edited\n")
    assert not case_service.verify_integrity(cid, "pytest")[0]["intact"]
    run = processing_service.process_case(cid, "pytest")
    assert run.failures and "integrity" in run.failures[0]["error"]
    assert run.events == []


def test_unknown_time_zone_is_marked_assumed(new_case):
    from ui.services import case_service, processing_service

    cid = new_case()
    case_service.upload(cid, "chat.txt", CHAT, "pytest")
    run = processing_service.process_case(cid, "pytest")
    assert run.events[0].time_status == "assumed_zone"
    assert run.events[0].needs_review


def _make_cdr_xlsx() -> bytes:
    header = ["Target No", "Call Type", "TOC", "B Party No", "Date", "Time", "Durs", "IMEI", "IMSI", "First CGI Lat/Long"]
    rows = [["TELECOM OPERATOR LIMITED"] + [f"Column{i}" for i in range(2, 11)], [""] * 10,
            ["Call Details of Mobile No 9000000001"] + [""] * 9, [""] * 10, header,
            ["9000000001", "OUT", "Pre", "9000000002", "06/09/2023", "09:33:39", "23", "111111111111111", "404540000000001", "28.6139, 77.2090"],
            ["9000000001", "SMT", "Pre", "AIRMCA", "06/09/2023", "09:35:37", "0", "111111111111111", "404540000000001", "28.6139, 77.2090"],
            [""] * 10, ["This is System generated report and needs no signature."] + [""] * 9]
    buf = io.BytesIO()
    pd.DataFrame(rows).to_excel(buf, index=False, header=False, engine="openpyxl")
    return buf.getvalue()


def test_operator_cdr_excel_is_read_as_call_log(new_case, tmp_path):
    from modules.flags import run_case
    from ui.services import case_service, processing_service

    cdr_bytes = _make_cdr_xlsx()
    assert validate_upload("cdr.xlsx", cdr_bytes, MB).source_kind == "call_log"
    cid = new_case()
    res = case_service.upload(cid, "cdr.xlsx", cdr_bytes, "pytest")
    assert res.ok, res.message
    run = processing_service.process_case(cid, "pytest")
    assert run.status == "ok", run.failures
    assert len(run.events) == 2
    assert {e.meta["direction"] for e in run.events} == {"outgoing", "SMS received"}
    assert run.events[0].meta["imei"] == "111111111111111"
    assert run.events[0].meta["imsi"] == "404540000000001"
    assert run.events[0].meta["target_number"] == "9000000001"
    assert all(e.time_utc for e in run.events)

    # Also verify modules.flags.run_case (CLI / folder pipeline) ingests .xlsx CDRs directly
    folder = tmp_path / "cdr_case"
    folder.mkdir()
    (folder / "cdr.xlsx").write_bytes(cdr_bytes)
    cli_res = run_case(folder)
    assert len(cli_res.events) == 2 and cli_res.problems == []


def test_operator_cdr_excel_raises_cdr_flags(new_case):
    from ui.services import case_service, processing_service

    header = ["Target No", "Call Type", "TOC", "B Party No", "Date", "Time", "Durs", "IMEI", "IMSI", "First CGI Lat/Long"]
    rows = [
        header,
        ["9000000001", "OUT", "Pre", "9000000002", "06/09/2023", "09:30:00", "120", "111111111111111", "404540000000001", "28.6139, 77.2090"],
        ["9000000001", "IN", "Pre", "9000000003", "06/09/2023", "09:31:00", "90", "222222222222222", "404540000000002", "19.0760, 72.8777"],
        ["9000000001", "IN", "Pre", "9000000003", "06/09/2023", "09:31:00", "90", "222222222222222", "404540000000002", "19.0760, 72.8777"],
    ]
    buf = io.BytesIO()
    pd.DataFrame(rows).to_excel(buf, index=False, header=False, engine="openpyxl")
    cid = new_case()
    assert case_service.upload(cid, "cdr_anomalies.xlsx", buf.getvalue(), "pytest").ok
    run = processing_service.process_case(cid, "pytest")
    assert run.status == "ok", run.failures
    subtypes = {f.subtype for f in run.flags}
    assert subtypes == {
        "cdr_imei_change",
        "cdr_imsi_change",
        "cdr_overlapping_calls",
        "cdr_impossible_travel",
        "cdr_duplicate_record",
    }


def test_excel_sms_upload_and_process(new_case):
    from ui.services import case_service, processing_service

    cid = new_case()
    xlsx = _make_xlsx([{"datetime": "12/03/2026 10:42", "sender": "HDFCBK", "body": "OTP 4321 for txn"}])
    res = case_service.upload(cid, "sms.xlsx", xlsx, "pytest")
    assert res.ok, res.message
    run = processing_service.process_case(cid, "pytest")
    assert run.status == "ok"
    assert len(run.events) == 1
    assert run.events[0].source_kind == "sms"
    assert "OTP 4321" in run.events[0].text
