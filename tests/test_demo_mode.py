"""The public demo: synthetic cases load by themselves, a banner says so, and nothing can be uploaded or deleted."""
from pathlib import Path

from streamlit.testing.v1 import AppTest

from ui.demo import is_demo

APP = str(Path(__file__).resolve().parent.parent / "app.py")


def test_demo_is_off_on_this_computer_unless_asked(monkeypatch):
    monkeypatch.delenv("SACHSAAR_DEMO", raising=False)
    assert not is_demo()
    monkeypatch.setenv("SACHSAAR_DEMO", "1")
    assert is_demo()


def _run(monkeypatch, tmp_path, page=None):
    from ui.config import reset_settings_cache
    from ui.db.session import reset_engines

    monkeypatch.setenv("SACHSAAR_DEMO", "1")
    monkeypatch.setenv("SACHSAAR_HOME", str(tmp_path))
    reset_settings_cache()
    reset_engines()
    at = AppTest.from_file(APP, default_timeout=180).run()
    if page:
        at.radio(key="nav").set_value(page).run()
    return at


def test_demo_loads_synthetic_cases_and_shows_the_banner(monkeypatch, tmp_path):
    at = _run(monkeypatch, tmp_path)
    assert not at.exception
    assert any("Demo with synthetic data" in i.value for i in at.info)
    assert len(at.selectbox(key="pick_case").options) == 4


def test_demo_has_no_upload_create_or_delete(monkeypatch, tmp_path):
    at = _run(monkeypatch, tmp_path, "Evidence")
    assert not at.exception and "Uploads are turned off" in " ".join(i.value for i in at.info)
    at = _run(monkeypatch, tmp_path, "Cases")
    labels = " ".join(e.label for e in at.expander)
    assert "Create a new case" not in labels and "Delete this case" not in labels
    assert at.selectbox(key=next(k for k in [s.key for s in at.selectbox] if k and k.startswith("status_"))).disabled


def test_demo_does_not_claim_to_be_local(monkeypatch):
    from ui.screens.components import access_label
    monkeypatch.setenv("SACHSAAR_DEMO", "1")
    assert access_label("localhost", "localhost:8501")[0] == "Public demo, synthetic only"
    monkeypatch.setenv("SACHSAAR_DEMO", "0")
    assert access_label("localhost", "localhost:8501")[0] == "This computer only"


def _html_texts(at: AppTest) -> list[str]:
    return [getattr(h, "body", None) or getattr(h, "value", "") for h in at.get("html")]


def test_demo_cannot_read_folders_on_the_server(monkeypatch, tmp_path):
    at = _run(monkeypatch, tmp_path, "Large case")
    rendered = " ".join(_html_texts(at)) + " " + " ".join(i.value for i in at.info) + " " + " ".join(m.value for m in at.markdown)
    assert not at.exception and "Turned off in the public demo" in rendered
    assert not at.text_input and not [b for b in at.button if "Import" in b.label]
