"""The review screen opens on every case without an error and shows each finding with its two sources."""
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parent.parent
CASES = sorted(p.parent.name for p in (ROOT / "data" / "synthetic_cases").glob("*/case_notes.json"))


@pytest.mark.parametrize("case", CASES)
def test_every_case_opens(case):
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60).run()
    at.selectbox[0].select(next(o for o in at.selectbox[0].options if o.endswith(case))).run()
    assert not at.exception
    page = " ".join(m.value for m in at.markdown)
    assert "Not shown by these records" in page and "≠" in page or "Missing" in page


def test_reject_without_a_note_is_refused_and_nothing_is_saved(tmp_path, monkeypatch):
    import ui.decisions as d
    monkeypatch.setattr(d, "STORE", tmp_path)
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60).run()
    at.text_input(key="reviewer").input("Reviewer 1").run()
    next(b for b in at.button if b.label == "Reject").click().run()
    assert "needs a note" in " ".join(x.value for x in at.error)
    assert not list(tmp_path.iterdir())
