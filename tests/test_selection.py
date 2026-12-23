"""Choosing one item after another must work every time, not every second time."""
from ui.db import repo
from test_product_ui import page


def box(items, label):
    return next(w for w in items if w.label == label)


def test_findings_can_be_opened_one_after_another(demo):
    cid = demo["case_b"]
    keys = [f.flag_key for f in repo.load_flags(cid)]
    at = page("Investigation", cid)
    opened = []
    for key in keys[1:] + keys[:1]:
        box(at.radio, "Findings").set_value(key).run()
        opened.append(at.session_state["flag_key"])
    assert not at.exception and opened == keys[1:] + keys[:1]


def test_cases_can_be_switched_one_after_another(demo):
    order = [demo["case_b"], demo["case_c"], demo["case_d"], demo["case_a"]]
    at = page("Dashboard", demo["case_a"], show_samples=True)
    opened = []
    for cid in order:
        box(at.selectbox, "Current case").set_value(cid).run()
        opened.append(at.session_state["case_id"])
    assert not at.exception and opened == order


def test_events_can_be_opened_one_after_another(demo):
    cid = demo["case_b"]
    at = page("Source viewer", cid)
    wanted = [e.event_id for e in repo.load_events(cid)][2:6]
    opened = []
    for eid in wanted:
        box(at.selectbox, "Event").set_value(eid).run()
        opened.append(at.session_state["event_id"])
    assert not at.exception and opened == wanted
