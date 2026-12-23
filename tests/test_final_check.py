"""One test per defect found in the final check of 23 Dec 2026."""
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parent.parent
APP = str(ROOT / "app.py")


@pytest.fixture
def empty_home(tmp_path, monkeypatch):
    """A brand-new data folder: no cases and no audit entries."""
    from ui.config import reset_settings_cache
    from ui.db.session import reset_engines

    monkeypatch.setenv("SACHSAAR_HOME", str(tmp_path))
    reset_settings_cache()
    reset_engines()
    yield tmp_path
    monkeypatch.undo()
    reset_settings_cache()
    reset_engines()


def _open(page: str) -> AppTest:
    at = AppTest.from_file(APP, default_timeout=60)
    at.session_state["nav"] = page
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def test_settings_opens_on_an_empty_database(empty_home):
    """First run: the audit log is empty, and Settings is where the demo cases are loaded from."""
    assert any(b.label == "Load demo cases" for b in _open("Settings").button)
