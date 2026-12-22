"""Every page renders without an exception on every demo case."""
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parent.parent / "app.py")
PAGES = ["Dashboard", "Cases", "Evidence", "Investigation", "Source viewer", "Review center", "Triage", "Reports", "Settings"]


@pytest.mark.parametrize("page", PAGES)
@pytest.mark.parametrize("folder", ["case_a", "case_b", "case_c", "case_d"])
def test_page_renders(demo, folder, page):
    at = AppTest.from_file(APP, default_timeout=60)
    at.session_state["nav"] = page
    at.session_state["case_id"] = demo[folder]
    at.run()
    assert not at.exception, [e.value for e in at.exception]


def test_review_buttons_record_a_decision(demo):
    from ui.db import repo
    from ui.review.decisions import review_states

    cid = demo["case_c"]
    at = AppTest.from_file(APP, default_timeout=60)
    at.session_state["nav"] = "Investigation"
    at.session_state["case_id"] = cid
    at.run()
    flag = repo.load_flags(cid)[0]
    before = len(review_states(cid, [flag])[flag.flag_key].history)
    next(b for b in at.button if b.label == "Accept").click().run()
    assert not at.exception
    assert len(review_states(cid, [flag])[flag.flag_key].history) == before + 1
    next(b for b in at.button if b.label == "Reject").click().run()
    assert not at.exception and at.error
    at.text_input(key=f"note_{flag.flag_key}").set_value("Confirmed false positive in test").run()
    next(b for b in at.button if b.label == "Reject").click().run()
    assert not at.exception
    assert review_states(cid, [flag])[flag.flag_key].status == "rejected"
    at.text_area(key=f"edit_{flag.flag_key}").set_value("Edited finding for verification").run()
    next(b for b in at.button if b.label == "Save edit").click().run()
    assert not at.exception
    assert review_states(cid, [flag])[flag.flag_key].status == "edited"


def test_evidence_verify_and_reports_generation_in_ui(demo):
    ev_at = AppTest.from_file(APP, default_timeout=60)
    ev_at.session_state["nav"] = "Evidence"
    ev_at.session_state["case_id"] = demo["case_a"]
    ev_at.run()
    next(b for b in ev_at.button if b.label == "Verify all hashes now").click().run()
    assert not ev_at.exception and ev_at.success

    rep_at = AppTest.from_file(APP, default_timeout=60)
    rep_at.session_state["nav"] = "Reports"
    rep_at.session_state["case_id"] = demo["case_a"]
    rep_at.run()
    next(b for b in rep_at.button if b.label == "Generate JSON report").click().run()
    assert not rep_at.exception and rep_at.success
    next(b for b in rep_at.button if b.label == "Generate PDF report").click().run()
    assert not rep_at.exception and rep_at.success
