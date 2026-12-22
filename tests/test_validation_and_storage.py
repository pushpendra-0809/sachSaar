import os
import stat
from pathlib import Path

import pytest

from ui.ingestion.store import sha256_bytes, sha256_file
from ui.ingestion.validator import ValidationFailed, safe_filename, validate_upload

MB = 1024 * 1024
CHAT = b"12/03/2026, 10:42 am - Ankit: main Delhi mein hoon\n"


def test_accepts_each_supported_type():
    assert validate_upload("chat.txt", CHAT, MB).source_kind == "chat"
    assert validate_upload("s.csv", b"datetime,sender,body\n1,2,3\n", MB).source_kind == "sms"
    assert validate_upload("c.csv", b"datetime,direction,number,duration_s\n", MB).source_kind == "call_log"
    assert validate_upload("m.eml", b"From: a@b.c\nSubject: x\n\nbody", MB).source_kind == "email"
    assert validate_upload("a.wav", b"RIFF" + b"\0" * 4 + b"WAVE" + b"\0" * 40, MB).detected_type == "wav"
    assert validate_upload("a.mp3", b"ID3" + b"\0" * 20, MB).detected_type == "mp3"
    assert validate_upload("case_notes.json", b'{"sources": {}}', MB).role == "case_notes"


@pytest.mark.parametrize("name,data,msg", [
    ("x.exe", b"MZ", "not supported"),
    ("fake.wav", b"MZ\x90\x00" * 20, "not a WAV"),
    ("fake.mp3", b"hello world", "not an MP3"),
    ("bin.txt", b"\x00\x01\x02", "binary"),
    ("notes.txt", b"just some notes\nno dates", "chat export"),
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
