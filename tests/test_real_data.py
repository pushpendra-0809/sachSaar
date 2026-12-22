"""No success is shown for an operation that did not succeed, and a missing database is explained, not a crash."""
import os
import shutil
from pathlib import Path

from streamlit.testing.v1 import AppTest

from ui.config import reset_settings_cache
from ui.db.session import reset_engines
from ui.services import demo_service

ROOT = Path(__file__).resolve().parent.parent
MAIN = str(ROOT / "app.py")


def page(name, cid=None):
    at = AppTest.from_file(MAIN, default_timeout=120)
    at.session_state["nav"] = name
    if cid:
        at.session_state["case_id"] = cid
    return at.run()


def button(at, label):
    return next(b for b in at.button if b.label == label)


def test_unreachable_database_is_explained_not_a_crash(tmp_path):
    saved = os.environ.get("SACHSAAR_DATABASE_URL")
    os.environ["SACHSAAR_DATABASE_URL"] = f"sqlite:///{tmp_path}/no/such/folder/sachsaar.db"
    reset_settings_cache(); reset_engines()
    try:
        at = AppTest.from_file(MAIN, default_timeout=60).run()
        assert not at.exception
        assert any("database" in e.value.lower() for e in at.error)
        assert not at.radio  # no navigation into pages that would fail one by one
    finally:
        if saved is None:
            os.environ.pop("SACHSAAR_DATABASE_URL", None)
        else:
            os.environ["SACHSAAR_DATABASE_URL"] = saved
        reset_settings_cache(); reset_engines()


def test_failed_json_report_says_so(demo, monkeypatch):
    from ui.review import report

    cid = demo["case_a"]

    def broken(*_a, **_k):
        raise OSError("disk full")
    monkeypatch.setattr(report, "write_json", broken)
    at = page("Reports", cid)
    button(at, "Generate JSON report").click().run()
    assert not at.exception
    assert any("JSON report could not be written" in e.value for e in at.error)
    assert not any(s.value.startswith("Ready") for s in at.success)


def test_demo_loader_reports_refused_files_instead_of_ready(tmp_path, monkeypatch):
    folder = tmp_path / "case_x"
    shutil.copytree(ROOT / "data" / "synthetic_cases" / "case_a", folder)
    (folder / "notes.docx").write_bytes(b"not an allowed type")
    monkeypatch.setattr(demo_service, "bundled_cases", lambda: [folder])
    at = page("Settings")
    button(at, "Load demo cases").click().run()
    assert not at.exception
    assert not at.success
    assert any("notes.docx" in w.value for w in at.warning)


def test_demo_loader_with_no_bundled_cases_is_an_error(monkeypatch):
    monkeypatch.setattr(demo_service, "bundled_cases", lambda: [])
    at = page("Settings")
    button(at, "Load demo cases").click().run()
    assert not at.success
    assert any("No synthetic cases" in e.value for e in at.error)


def test_describe_matches_the_outcome(demo):
    state, text = demo_service.describe("DEMO_A", None)
    assert state == "present" and "already loaded" in text


def test_llm_fallback_is_not_reported_as_a_clean_run(new_case, monkeypatch):
    """Choosing the LLM and getting regex must be said on screen, not only in the run log."""
    import dataclasses

    from ui.config import get_settings
    from ui.services import case_service
    from ui.screens import evidence

    cid = new_case()
    chat = "12/03/26, 10:42 am - Ankit: main abhi Delhi office mein hoon\n12/03/26, 10:50 am - Rahul: ok\n"
    assert case_service.upload(cid, "chat.txt", chat.encode(), "pytest").ok
    llm_on = dataclasses.replace(get_settings(), llm_base_url="http://127.0.0.1:9/v1", llm_model="unreachable")
    monkeypatch.setattr(evidence, "get_settings", lambda: llm_on)  # offers "llm"; the extractor itself finds no LLM
    at = page("Evidence", cid)
    next(s for s in at.selectbox if s.label == "Claim extractor").select("llm").run()
    button(at, "Process case").click().run()
    assert not at.exception
    assert not at.success
    assert any("llm extractor was not used" in w.value for w in at.warning)
