"""One test per defect found in the final check of 23 Dec 2026."""
import json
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


def test_large_case_folder_can_be_chosen_instead_of_typed(empty_home, monkeypatch):
    from types import SimpleNamespace as Done

    from ui.screens import large_case

    answers = [Done(returncode=0, stdout="/Users/x/My evidence/\n", stderr=""),
               Done(returncode=1, stdout="", stderr="execution error: User canceled. (-128)"),
               Done(returncode=1, stdout="", stderr="execution error: no window server")]
    monkeypatch.setattr(large_case, "_can_browse", lambda: True)
    monkeypatch.setattr(large_case.subprocess, "run", lambda *a, **k: answers.pop(0))
    at = _open("Large case")
    beside = next(i for i, c in enumerate(at.columns) if any(x.key == "large_folder" for x in c.text_input)) + 1
    assert [b.key for b in at.columns[beside].button] == ["large_browse"]  # right next to the path it fills in
    at.button(key="large_browse").click().run()
    assert at.text_input(key="large_folder").value == "/Users/x/My evidence" and not at.error
    at.button(key="large_browse").click().run()  # Cancel keeps the earlier choice, without an error
    assert at.text_input(key="large_folder").value == "/Users/x/My evidence" and not at.error
    at.button(key="large_browse").click().run()
    assert not at.exception and "Paste the folder path" in at.error[0].value


def test_browse_shows_on_any_system_without_a_start_option_but_only_on_this_computer(empty_home, monkeypatch):
    from types import SimpleNamespace as Page

    from ui.screens import large_case

    def shown(host, ip=None):
        monkeypatch.setattr(large_case.st, "context", Page(headers={"Host": host}, ip_address=ip))
        return large_case._can_browse()

    monkeypatch.setattr(large_case.st, "get_option", lambda name: None)  # started with a plain "streamlit run app.py"
    for system in ("darwin", "win32", "linux"):
        monkeypatch.setattr(large_case.sys, "platform", system)
        assert shown("localhost:8501") and shown("127.0.0.1:8501")
        assert shown("127.0.0.1:8501", "::ffff:127.0.0.1")       # what a plain start reports for this computer
        assert not shown("localhost:8501", "::ffff:192.168.1.9")
        assert not shown("192.168.1.5:8501", "192.168.1.9")      # another computer on the network
        assert not shown("localhost:8501", "192.168.1.9")        # the same, claiming to be this one
        assert not shown("evidence.example.app")                 # a public link


def test_browse_window_on_windows_and_linux_returns_the_chosen_folder(tmp_path):
    """The real command, with a stand-in for tkinter: the path must survive Hindi letters and spaces."""
    import os
    import subprocess

    from ui.screens import large_case

    (tmp_path / "tkinter").mkdir()
    (tmp_path / "tkinter" / "__init__.py").write_text("class Tk:\n    def withdraw(s): pass\n    def attributes(s, *a): pass\n")
    (tmp_path / "tkinter" / "filedialog.py").write_text("def askdirectory(**k): return 'C:/Cases/\\u0938\\u092c\\u0942\\u0924 1'\n")
    done = subprocess.run(large_case._pick_folder("win32"), capture_output=True, encoding="utf-8", env={**os.environ, "PYTHONPATH": str(tmp_path)})
    assert done.returncode == 0 and done.stdout.strip() == "C:/Cases/\u0938\u092c\u0942\u0924 1", done.stderr


def test_new_large_case_is_open_when_other_cases_exist(empty_home, monkeypatch):
    from ui.screens import large_case

    seen = {}
    monkeypatch.setattr(large_case, "list_cases", lambda: ["OLD"])
    monkeypatch.setattr(large_case.st, "expander", lambda label, expanded=False: seen.update({label: expanded}) or (_ for _ in ()).throw(KeyError))
    with pytest.raises(KeyError):
        large_case.render()
    assert seen == {"Start a new large case": True}


def test_large_case_says_which_files_it_could_not_read(empty_home, monkeypatch, tmp_path):
    """A CSV with other columns adds nothing; the page must say so and not promise that events are on their way."""
    from modules.ingestion import large_case as engine
    from modules.ingestion.case_store import CaseStore

    monkeypatch.setenv("SACHSAAR_LARGE_HOME", str(tmp_path / "large"))
    folder = tmp_path / "in"
    folder.mkdir()
    (folder / "interview.csv").write_text("message_id,speaker,message\n1,A,hello\n")
    engine.create("X", folder).close()
    store = CaseStore("X")
    assert engine.Worker(store, None, say=lambda s: None).run() == "finished"
    store.close()
    at = _open("Large case")
    said = " ".join(w.value for w in at.warning)
    assert "interview.csv" in said and "datetime, sender, body" in said
    page = " ".join(str(m.value) for m in at.markdown) + " ".join(str(h.proto.body) for h in at.get("html"))
    assert "within seconds" not in page and "No dated events in this case" in page


def test_large_case_lists_refresh_after_a_quick_import(empty_home, monkeypatch, tmp_path):
    """A small folder can finish before the page ever sees it running. The lists must still be drawn again at the end."""
    from modules.ingestion import large_case as engine

    monkeypatch.setenv("SACHSAAR_LARGE_HOME", str(tmp_path / "large"))
    (tmp_path / "in").mkdir()
    engine.create("X", tmp_path / "in").close()
    real = engine.status
    monkeypatch.setattr(engine, "status", lambda c: {**real(c), "state": "starting", "running": False})
    at = _open("Large case")
    assert at.session_state["was_X"]  # so the end of the import redraws the whole page
    page = " ".join(str(m.value) for m in at.markdown) + " ".join(str(h.proto.body) for h in at.get("html"))
    assert "No dated events yet" in page and "No dated events in this case" not in page


def test_dashboard_list_marks_words_heard_by_speech_recognition(empty_home, monkeypatch):
    """Case B's UPI ID comes from a transcript, which may be wrong; the list must not show it as a written record."""
    from ui.config import reset_settings_cache
    from ui.services import demo_service

    monkeypatch.delenv("SACHSAAR_CACHE_DIR")  # use the saved speech recognition output that ships with the project
    reset_settings_cache()
    demo_service.load_case(next(f for f in demo_service.bundled_cases() if f.name == "case_b"), "pytest", case_id="FC_B")
    row = next(h.proto.body for h in _open("Dashboard").get("html") if "ss-mrow" in h.proto.body and "OKI SISI" in h.proto.body)
    assert "Heard on the call" in row


def test_unreadable_recording_does_not_blame_a_setting_that_is_on(empty_home, monkeypatch):
    from ui.config import reset_settings_cache
    from ui.services import case_service, processing_service
    from ui.transcription import engine

    def cannot_decode(*args):
        raise ValueError("Invalid data found when processing input")

    monkeypatch.setenv("SACHSAAR_ASR_LIVE", "true")
    reset_settings_cache()
    monkeypatch.setattr(engine, "transcribe_live", cannot_decode)
    cid = case_service.create_case("Broken audio", "", "pytest", synthetic=True).case_id
    assert case_service.upload(cid, "broken.wav", b"RIFF\x00\x10\x00\x00WAVE" + b"\x07" * 500, "pytest").ok
    result = processing_service.process_case(cid, "pytest")
    message = result.failures[0]["error"]
    assert "off" not in message and "run log" in message
    assert any("Invalid data found" in line for line in result.log)


def test_dashboard_says_when_it_lists_only_some_findings(empty_home):
    from ui.services import demo_service

    folders = demo_service.bundled_cases()
    for n, folder in enumerate([*folders, folders[0]]):
        demo_service.load_case(folder, "pytest", case_id=f"FC_{n}")
    at = _open("Dashboard")
    rows = sum(b.label == "Review" for b in at.button)
    heading = next(s.value for s in at.subheader if s.value.startswith("More findings"))
    assert f"{rows} of " in heading, (heading, rows)


def test_conflicting_values_and_timeline_text_are_not_cut_on_narrow_windows():
    css = (ROOT / "ui" / "screens" / "theme.css").read_text(encoding="utf-8")
    values = next(line for line in css.splitlines() if line.startswith(".ss-mrow .vals {"))
    assert "nowrap" not in values and "ellipsis" not in values
    beside_sidebar = css.split("@media (max-width: 1100px)")[-1].split("@media")[0]  # the sidebar takes 280px of these
    assert ".ss-mrow .vals { grid-column: 1 / -1; grid-row: 2; }" in beside_sidebar
    phone = css.split("@media (max-width: 760px)")[-1].split("@media")[0]
    assert ".ss-tl .txt { grid-column: 1 / -1; }" in phone


def test_opened_timeline_record_keeps_its_line_breaks():
    """A multi-line message or e-mail is evidence: show it as it was written."""
    css = (ROOT / "ui" / "screens" / "theme.css").read_text(encoding="utf-8")
    assert ".ss-tl .rec { white-space: pre-wrap; }" in css


def test_transcription_upload_says_the_file_was_stored(empty_home):
    """The page refreshes after an upload to list the new file; the confirmation must survive that refresh."""
    wav = (ROOT / "data" / "synthetic_cases" / "case_b" / "SYNTHETIC_caseB_call2.wav").read_bytes()
    at = _open("Transcription")
    at.file_uploader(key="ml_audio_upload").upload("new_call.wav", wav, "audio/wav").run()
    at.button(key="ml_ingest_btn").click().run()
    assert not at.exception
    assert any("Stored read-only as" in s.value for s in at.success), [s.value for s in at.success]
    at.run()
    assert not any("Stored read-only as" in s.value for s in at.success)  # said once, not on every later action


def test_review_box_shows_the_new_text_after_transcribing_again(empty_home, monkeypatch):
    """The box kept the words of the run before, so 'Save reviewed text' stored words that belong to other speech."""
    from ui.screens import transcription_page as page

    def transcript(text: str) -> dict:
        return {"evidence_id": "EV-X", "audio_file": "a.wav", "audio_sha256": "0" * 64, "language_detected": "hi", "language_probability": 1.0,
                "duration_seconds": 4.0, "model": "m", "device": "cpu", "compute_type": "int8", "beam_size": 1, "processing_time_seconds": 1.0,
                "segments": [{"segment_id": "SEG_001", "start": 0.0, "end": 2.0, "raw_text": text, "display_text": None, "language": None,
                              "avg_logprob": None, "no_speech_prob": None, "review_status": "pending"}]}
    texts = iter(["पहला", "दूसरा"])
    monkeypatch.setattr(page, "transcribe_audio", lambda *a, **k: transcript(next(texts)))
    at = _open("Transcription")
    for text in ("पहला", "दूसरा"):
        at.button(key="ml_run_transcribe").click().run()
        assert not at.exception
        box, = [t for t in at.text_area if t.label.startswith("Reviewed original")]
        assert box.value == text


def test_indicconformer_listens_in_short_parts():
    """It loses words in long parts: on one synthetic Hindi clip 29% of words were wrong at 20 s and 4% at 7 s."""
    import numpy as np

    from modules.transcription.indic_conformer import SAMPLE_RATE, split_windows

    parts = split_windows(np.random.default_rng(1).normal(0, .1, SAMPLE_RATE * 40).astype(np.float32))
    assert parts[0][0] == 0 and parts[-1][1] == SAMPLE_RATE * 40 and all(a[1] == b[0] for a, b in zip(parts, parts[1:]))  # nothing is left out
    assert max(e - s for s, e in parts) <= 7 * SAMPLE_RATE


def test_word_list_suggests_listed_words_and_nothing_else():
    from modules.transcription.word_list import read_list, suggest

    words = read_list("झुमरी तिलैया, देवेंद्र चतुर्वेदी\nकूरियर\n\nकूरियर")
    assert words == ["झुमरी तिलैया", "देवेंद्र चतुर्वेदी", "कूरियर"]
    text, changes = suggest("वह झूमरी तिलिया से कूुरियर लाया", words)
    assert text == "वह झुमरी तिलैया से कूरियर लाया"
    assert changes == [("झूमरी तिलिया", "झुमरी तिलैया"), ("कूुरियर", "कूरियर")]
    for same in ("वह झुमरी तिलैया से कूरियर लाया", "मैं कल घर पर था और कुछ नहीं हुआ", ""):  # already right, or not about these words
        assert suggest(same, words) == (same, [])
    assert suggest("मैं घर पर हूँ", ["है", "पर"]) == ("मैं घर पर हूँ", [])  # short words are never suggested


def test_word_list_changes_nothing_until_a_person_uses_it(empty_home, monkeypatch):
    from ui.screens import transcription_page as page

    heard = "वह झूमरी तिलिया से बोला"
    monkeypatch.setattr(page, "transcribe_audio", lambda *a, **k: {
        "evidence_id": "EV-X", "audio_file": "a.wav", "audio_sha256": "0" * 64, "language_detected": "hi", "language_probability": 1.0,
        "duration_seconds": 4.0, "model": "m", "device": "cpu", "compute_type": "int8", "beam_size": 1, "processing_time_seconds": 1.0,
        "segments": [{"segment_id": "SEG_001", "start": 0.0, "end": 2.0, "raw_text": heard, "display_text": None, "language": None,
                      "avg_logprob": None, "no_speech_prob": None, "review_status": "pending"}]})
    box = lambda at: next(t for t in at.text_area if t.label.startswith("Reviewed original")).value
    saved = lambda at: json.loads(Path(at.session_state["ml_active_transcript_path"]).read_text(encoding="utf-8"))["segments"][0]
    use = lambda at: [b for b in at.button if b.label == "Use suggestion"]
    at = _open("Transcription")
    at.button(key="ml_run_transcribe").click().run()
    assert not at.exception and not use(at)
    next(t for t in at.text_area if t.label.startswith("Case word list")).set_value("झुमरी तिलैया").run()
    assert not at.exception and box(at) == heard and saved(at)["display_text"] is None  # only suggested
    use(at)[0].click().run()
    assert not at.exception and box(at) == "वह झुमरी तिलैया से बोला" and not use(at)
    assert saved(at)["raw_text"] == heard and saved(at)["display_text"] == "वह झुमरी तिलैया से बोला"
    again = _open("Transcription")
    assert next(t for t in again.text_area if t.label.startswith("Case word list")).value == "झुमरी तिलैया"  # kept for next time
