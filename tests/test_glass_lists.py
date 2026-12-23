"""Lists that replaced spreadsheet grids: same data, same actions, evidence text escaped."""
from ui.db import repo
from ui.screens.activity import activity_markup
from test_product_ui import page, screen


def test_dashboard_case_rows_open_the_case(demo):
    at = page("Dashboard", demo["case_a"], show_samples=True)
    assert not at.exception and not at.dataframe or all(d.key != "dash_cases" for d in at.dataframe)
    next(b for b in at.button if b.key == f"case_open_{demo['case_c']}").click().run()
    assert (at.session_state["nav"], at.session_state["case_id"]) == ("Investigation", demo["case_c"])


def test_review_center_rows_open_each_finding(demo):
    cid = demo["case_d"]
    flags = repo.load_flags(cid)
    at = page("Review center", cid)
    assert not at.exception and not at.dataframe
    next(b for b in at.button if b.key == f"rc_open_{flags[2].flag_key}").click().run()
    assert (at.session_state["nav"], at.session_state["flag_key"]) == ("Investigation", flags[2].flag_key)


def test_activity_feed_escapes_and_keeps_every_row():
    rows = [{"time_utc": "2026-12-22T06:00:00+00:00", "case_id": "C1", "actor": "<b>x</b>", "action": "case_created",
             "detail": {"title": "<script>alert(1)</script>"}},
            {"time_utc": "2026-12-22T06:01:00+00:00", "case_id": None, "actor": "seed", "action": "flag_decision",
             "detail": {"flag_id": "FLAG_001", "previous_status": "open", "new_status": "accepted"}}]
    html = activity_markup(rows)
    assert "<script" not in html and "&lt;script&gt;" in html and "&lt;b&gt;" in html
    assert html.count("class='ss-act-row'") == 2 and "FLAG_001: open to accepted" in html


def test_no_spreadsheet_grids_left_on_the_main_pages(demo):
    for name in ("Dashboard", "Cases", "Review center", "Settings"):
        at = page(name, demo["case_b"])
        assert not at.exception and not at.dataframe, name
        assert "ss-act-row" in screen(at) or name not in ("Dashboard", "Settings")
