"""Once someone has a case of their own, every page shows it, and the demo cases only when asked for."""
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from ui.db import repo
from ui.services import case_service, processing_service

APP = str(Path(__file__).resolve().parent.parent / "app.py")
PAGES = ["Evidence", "Triage", "Investigation", "Source viewer", "Review center", "Reports"]


def body(at):
    return "\n".join(str(e.proto.body) for e in at.get("html"))


def picker(at):
    return next(s for s in at.sidebar.selectbox if s.label == "Current case")


@pytest.fixture
def mine(demo, new_case):
    cid = new_case(title="My own case")
    assert case_service.upload(cid, "c.txt", b"12/03/26, 10:42 am - A: main Delhi mein hoon\n12/03/26, 99:99 - A: no time\n", "pytest").ok
    processing_service.process_case(cid, "pytest")
    return cid


def test_a_new_page_opens_the_newest_own_case(mine):
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception
    assert picker(at).value == mine
    assert not any("DEMO_" in o for o in picker(at).options)
    assert "DEMO_" not in body(at)  # the dashboard, its counts and its recent activity


@pytest.mark.parametrize("page", PAGES)
def test_every_page_shows_the_own_case(mine, page):
    at = AppTest.from_file(APP, default_timeout=60)
    at.session_state["nav"] = page
    at.run()
    assert not at.exception
    assert mine in body(at) and "DEMO_A" not in body(at)


def test_the_demo_cases_come_back_when_asked_for_and_go_again(mine):
    at = AppTest.from_file(APP, default_timeout=60).run()
    at.sidebar.toggle(key="show_samples").set_value(True).run()
    assert sum("DEMO_" in o for o in picker(at).options) == 4
    picker(at).set_value("DEMO_A").run()
    assert picker(at).value == "DEMO_A"
    at.sidebar.toggle(key="show_samples").set_value(False).run()
    assert picker(at).value == mine and not at.exception


def test_counts_can_be_limited_to_some_cases(mine):
    everything, own = repo.dashboard_counts(), repo.dashboard_counts({mine})
    assert own["flags"] == 1 and own["events"] == 2
    assert everything["flags"] > own["flags"]
