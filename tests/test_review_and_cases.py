import json

import pytest
import sqlalchemy

from ui.db import repo
from ui.db.session import session_scope
from ui.review import audit
from ui.review.decisions import DecisionError, decide, decisions_for_case, review_states
from ui.review.report import build_report, write_json, write_pdf
from ui.services import case_service


def test_decisions_are_append_only_and_keep_history(demo):
    cid = demo["case_a"]
    flag = repo.load_flags(cid)[2]
    original = flag.model_dump()
    decide(cid, flag, "R1", "accepted", "looks right")
    decide(cid, flag, "R2", "edited", "", edited_reason="Corrected text")
    st = review_states(cid, [flag])[flag.flag_key]
    assert st.status == "edited" and st.edited_reason == "Corrected text"
    assert [(d.previous_status, d.new_status) for d in st.history] == [("open", "accepted"), ("accepted", "edited")]
    assert repo.load_flags(cid)[2].model_dump() == original
    with pytest.raises(sqlalchemy.exc.DatabaseError):
        with session_scope() as s:
            s.execute(sqlalchemy.text("UPDATE decisions SET new_status='rejected'"))
    with pytest.raises(sqlalchemy.exc.DatabaseError):
        with session_scope() as s:
            s.execute(sqlalchemy.text("DELETE FROM audit_log"))


def test_decision_validation(demo):
    cid = demo["case_a"]
    flag = repo.load_flags(cid)[3]
    with pytest.raises(DecisionError, match="note"):
        decide(cid, flag, "R1", "rejected", "")
    with pytest.raises(DecisionError, match="corrected"):
        decide(cid, flag, "R1", "edited", "x", edited_reason=" ")
    with pytest.raises(DecisionError, match="reviewer"):
        decide(cid, flag, " ", "accepted")
    with pytest.raises(DecisionError, match="different case"):
        decide(demo["case_b"], flag, "R1", "accepted")


def test_decisions_survive_reprocessing(demo):
    from ui.services.processing_service import process_case

    cid = demo["case_b"]
    flag = repo.load_flags(cid)[0]
    decide(cid, flag, "R1", "accepted", "ok")
    process_case(cid, "pytest")
    again = repo.load_flags(cid)
    assert review_states(cid, again)[flag.flag_key].status == "accepted"


def test_audit_log_records_actions(demo):
    actions = {a["action"] for a in audit.history(demo["case_a"])}
    assert {"case_created", "evidence_uploaded", "case_notes_applied", "processing_finished"} <= actions


def test_case_isolation(demo):
    a, b = demo["case_a"], demo["case_b"]
    assert {e.case_id for e in repo.load_events(a)} == {a}
    ids_b = {ev.evidence_id for ev in repo.list_evidence(b)}
    assert not ids_b & {ev.evidence_id for ev in repo.list_evidence(a)}
    with pytest.raises(repo.NotFound):
        repo.get_evidence(a, next(iter(ids_b)))


def test_archive_blocks_upload_and_delete_needs_confirmation(new_case):
    cid = new_case()
    case_service.set_status(cid, "archived", "pytest")
    assert not case_service.upload(cid, "c.txt", b"12/03/2026, 10:42 am - A: hi\n", "pytest").ok
    with pytest.raises(case_service.CaseError):
        case_service.delete_case(cid, "pytest", "WRONG", "test")
    with pytest.raises(case_service.CaseError):
        case_service.delete_case(cid, "pytest", cid, " ")


def test_delete_removes_files_and_rows_but_keeps_records(new_case):
    from ui.ingestion.store import case_root
    from ui.services.processing_service import process_case

    cid = new_case()
    case_service.upload(cid, "c.txt", b"12/03/2026, 10:42 am - A: hi\n12/03/2026, 99:99 - A: x\n", "pytest")
    process_case(cid, "pytest")
    decide(cid, repo.load_flags(cid)[0], "R1", "accepted", "x")
    case_service.delete_case(cid, "pytest", cid, "test cleanup")
    assert not case_root(cid).exists()
    assert not any(c.case_id == cid for c in repo.list_cases())
    assert repo.list_decisions(cid) == []
    assert any(a["action"] == "case_deleted" for a in audit.history(cid))
    assert repo.next_case_id() != cid


def test_reports(demo):
    cid = demo["case_a"]
    r = build_report(cid, "pytest")
    assert r["synthetic"] and "not replace forensic acquisition" in r["disclaimer"]
    assert all(len(e["sha256"]) == 64 and e["integrity_ok_at_export"] for e in r["evidence"])
    assert r["summary"]["flags"] == len(r["flags"]) == 7
    assert all(src["source"] for f in r["flags"] for src in f["sources"])
    assert r["decisions"]
    j = write_json(cid, "pytest")
    assert json.loads(j.read_text(encoding="utf-8"))["case"]["case_id"] == cid
    p = write_pdf(cid, "pytest")
    assert p.read_bytes()[:4] == b"%PDF" and p.stat().st_size > 2000


def test_dashboard_counts_are_from_data(demo):
    c = repo.dashboard_counts()
    assert c["cases"] >= 3 and c["events"] >= 81 + 36 + 30
    assert c["open_flags"] + c["reviewed_flags"] == c["flags"]
