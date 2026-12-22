"""Large live cases: same events and flags as the small path, and nothing lost or doubled when a run is stopped."""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
import wave
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

import modules.flags  # noqa: F401
from modules.flags import run_case
from modules.ingestion import large_case as lc
from modules.ingestion.case_store import CaseStore
from modules.ingestion.inputs import TRANSCRIPTS
from modules.ingestion.readers import image_file, media, ocr, pdf_file
from modules.ingestion.readers.common import ParseContext, iter_lines, read_text
from modules.ingestion.readers.written_time import single_time, written_times
from modules.timeline.models import CaseSettings, SourceMeta

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "data" / "synthetic_cases"


class SavedSpeech:
    """Stands in for Whisper: gives back the saved transcript of a bundled recording, or one line per piece."""
    model_name, device, compute, settings, fell_back = "small", "cpu", "int8", "test", ""

    def __init__(self, stop_after=None):
        self.calls, self.stop_after = 0, stop_after

    def transcribe(self, audio, stretches):
        self.calls += 1
        if self.stop_after is not None and self.calls > self.stop_after:
            raise KeyboardInterrupt  # what a killed worker looks like from inside
        for p in TRANSCRIPTS.glob("*.json"):
            t = json.loads(p.read_text())
            if abs(t["audio_seconds"] - len(audio) / 16000) < .06:
                return {"language": "hi", "segments": [{k: s[k] for k in ("start", "end", "text", "avg_logprob", "no_speech_prob", "compression_ratio")} for s in t["segments"]]}
        return {"language": "hi", "segments": [{"start": 1.0, "end": 2.0, "text": f"piece {len(audio)}", "avg_logprob": -.2, "no_speech_prob": .1, "compression_ratio": 1.0}]}


@pytest.fixture
def large(tmp_path, monkeypatch):
    monkeypatch.setenv("SACHSAAR_LARGE_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(ocr, "available", lambda: False)  # tests must not depend on macOS's own reader
    folder = tmp_path / "evidence"
    folder.mkdir()

    def run(case_id="C1", speech=None):
        lc.create(case_id, folder).close()
        store = CaseStore(case_id)
        lc.Worker(store, transcriber=speech or SavedSpeech(), say=lambda s: None).run()
        return store
    run.folder = folder
    return run


def everything(store):
    return [(r["event_id"], r["ts"], r["payload"]) for r in store.db.execute("SELECT * FROM events ORDER BY event_id")]


def chat(path, n, start=datetime(2026, 1, 1)):
    path.write_text("".join(f"{start + timedelta(minutes=i):%d/%m/%y, %H:%M} - {'Asha' if i % 2 else 'Ravi'}: message {i}\n" for i in range(n)), encoding="utf-8")


def tone(path, seconds, rate=16000, speechlike=True):
    t = np.arange(int(seconds * rate)) / rate
    x = (np.sin(2 * np.pi * 180 * t) * (np.sin(2 * np.pi * 3 * t) > 0) * 8000 if speechlike else 0 * t).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(x.tobytes())


# ---- same answers as the small path

@pytest.mark.parametrize("text", ["a\nb\r\nc\rd\x0be\x85f\u2028g", "\n\nx\n", "", "one", "é\u200eक" * 50 + "\n" + "y" * 90])
@pytest.mark.parametrize("piece", [1, 3, 1 << 20])
@pytest.mark.parametrize("enc", ["utf-8", "utf-8-sig", "utf-16"])
def test_lines_are_the_same_as_reading_the_whole_file(tmp_path, monkeypatch, text, piece, enc):
    p = tmp_path / "t.txt"
    p.write_bytes(text.encode(enc))
    monkeypatch.setattr("modules.ingestion.readers.common.PIECE", piece)
    assert list(iter_lines(p)) == read_text(p).splitlines()


@pytest.mark.parametrize("name", ["case_a", "case_b", "case_c", "case_d"])
def test_bundled_cases_give_the_same_timeline_and_flags(large, name):
    for p in (CASES / name).iterdir():
        if p.is_file():
            shutil.copy(p, large.folder)
    old, store = run_case(large.folder), large()
    new = json.loads((store.dir / "timeline.json").read_text())
    flags = json.loads((store.dir / "flags.json").read_text())["flags"]
    known = {f["name"]: f["evidence_id"] for f in map(dict, store.files())}
    ids = {e.event_id: f"{known[e.source.file]}-{e.event_id.split('-', 1)[1]}" for e in old.events}
    plain = lambda e: (e["time_utc"], e["time_status"], e["raw_time"], e["type"], e["sender"], e["text"], e["claims"], e["source"]["line"], e["source"]["row"], e["source"]["audio_start"])
    was = old.timeline_json()
    assert sorted(map(plain, new["events"] + new["undated"]), key=str) == sorted(map(plain, was["events"] + was["undated"]), key=str)
    assert new["warnings"] == was["warnings"]
    key = lambda f, m: (f["subtype"], f["reason"], f["not_shown"], f["confidence"], [m.get(i, i) for i in f["event_ids"]])
    assert sorted(key(f, {}) for f in flags) == sorted(key(f.model_dump(mode="json"), ids) for f in old.flags)


def test_every_exported_event_says_what_its_time_is_and_how_sure_the_reading_is(large):
    shutil.copy(CASES / "case_b" / "SYNTHETIC_caseB_call1.wav", large.folder)
    chat(large.folder / "chat.txt", 3)
    data = json.loads((large().dir / "timeline.json").read_text())
    assert len(data["events"]) == 3 and data["undated"]  # no recording start: no clock time is made up
    for e in data["events"] + data["undated"]:
        assert e["source"]["file"] and 0 <= e["meta"]["extraction_confidence"] <= 1
        assert (e["meta"]["time_kind"] is None) == (e["time_utc"] is None)


# ---- stopping and going on

@pytest.mark.skipif(sys.platform == "win32", reason="no SIGKILL")
def test_a_killed_worker_goes_on_without_losing_or_doubling_anything(large, tmp_path):
    chat(large.folder / "chat.txt", 60_000)
    full = everything(large("FULL"))
    lc.create("KILLED", large.folder).close()
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    p = subprocess.Popen([sys.executable, "-m", "modules.ingestion.large_case", "work", "KILLED"], cwd=ROOT, env=env, stdout=subprocess.DEVNULL)
    store, end = CaseStore("KILLED"), time.time() + 60
    while store.count() < 6000 and time.time() < end:
        time.sleep(.02)
    os.kill(p.pid, signal.SIGKILL)
    p.wait()
    part = store.count()
    assert 0 < part < 60_000 and part % lc.BATCH == 0
    assert lc.status("KILLED")["state"] == "interrupted"
    assert lc.work("KILLED", say=lambda s: None) == "finished"
    assert everything(store) == full and store.files()[0]["events"] == 60_000


def test_a_recording_goes_on_from_its_last_finished_piece(large, monkeypatch):
    monkeypatch.setattr(media, "PIECE_S", 20)
    monkeypatch.setattr(media, "LOOK_BACK_S", 2)
    monkeypatch.setattr(media, "speech", lambda audio: ([(0, len(audio))], []))
    tone(large.folder / "call.wav", 90)
    first = SavedSpeech(stop_after=2)
    with pytest.raises(KeyboardInterrupt):
        large("STOPPED", first)
    assert CaseStore("STOPPED").count() == 2
    second = SavedSpeech()
    store = large("STOPPED", second)
    assert second.calls == 3  # five pieces in all, two were kept
    third = SavedSpeech()
    assert everything(large("AGAIN", third)) == everything(store) and third.calls == 0  # another case, same recording: from the cache


def test_pause_stops_after_the_current_part_and_resume_finishes(large):
    chat(large.folder / "a.txt", 5000)
    lc.create("P", large.folder).close()
    store = CaseStore("P")
    worker = lc.Worker(store, SavedSpeech(), say=lambda s: None)
    add = store.add_part
    store.add_part = lambda *a, **k: (add(*a, **k), store.put(ask="pause"))[0]
    assert worker.run() == "paused" and store.count() == lc.BATCH
    store.add_part = add
    assert worker.run() == "finished" and store.count() == 5000


# ---- taking files in

def test_duplicates_are_recorded_and_originals_are_kept_read_only(large):
    chat(large.folder / "a.txt", 5)
    (large.folder / "sub").mkdir()
    shutil.copy(large.folder / "a.txt", large.folder / "sub" / "copy.txt")
    (large.folder / "notes.xyz").write_text("?")
    (large.folder / "ground_truth.json").write_text("{}")
    (large.folder / "empty.csv").write_text("")
    store = large()
    by = {f["name"]: f for f in store.files()}
    assert by["sub/copy.txt"]["state"] == "duplicate" and by["sub/copy.txt"]["duplicate_of"] == by["a.txt"]["evidence_id"]
    assert by["notes.xyz"]["state"] == by["empty.csv"]["state"] == "unsupported" and "ground_truth.json" not in by
    assert store.count() == 5 and not Path(by["a.txt"]["stored"]).stat().st_mode & 0o222
    assert {p["file"] for p in lc.problems(store)} == {"sub/copy.txt", "notes.xyz", "empty.csv"}


def test_files_added_later_are_picked_up_and_a_broken_file_does_not_stop_the_case(large):
    (large.folder / "broken.wav").write_bytes(b"RIFF not a recording")
    (large.folder / "broken.pdf").write_bytes(b"%PDF nothing")
    (large.folder / "broken.jpg").write_bytes(b"\xff\xd8 nothing")
    chat(large.folder / "a.txt", 5)
    store = large()
    assert {f["state"] for f in store.files() if f["name"].startswith("broken")} == {"failed"} and store.count() == 5
    chat(large.folder / "b.txt", 7, datetime(2026, 2, 1))
    assert large().count() == 12


def test_a_folder_that_holds_our_own_files_is_refused(large, tmp_path):
    with pytest.raises(ValueError):
        lc.create("X", tmp_path)


# ---- times are read, never made up

META = SourceMeta(kind="image")


@pytest.mark.parametrize("text, utc, state", [
    ("Paid 18 Mar 2026, 10:37 am", "2026-03-18T05:07:00+00:00", "assumed"),
    ("18-03-2026 10:36:10 UPI", "2026-03-18T05:06:10+00:00", "assumed"),
    ("2026-03-18T10:36:10Z", "2026-03-18T10:36:10+00:00", "exact"),
    ("18 March 2026 at 10:36 am GMT", "2026-03-18T10:36:00+00:00", "exact"),
])
def test_a_full_written_time_is_read(text, utc, state):
    t = single_time(text, META)
    assert (t.utc, t.status) == (utc, state)


@pytest.mark.parametrize("text", ["10:37 am", "18/03/26 10:37", "18 Mar 2026", "yesterday 10:37", "32/01/2026 10:37", "1 Apr 2026 10:00, 2 Apr 2026 11:00"])
def test_an_incomplete_or_unclear_time_is_left_undated(text):
    assert single_time(text, META) is None


def test_month_first_pages_are_not_guessed():
    assert written_times("03/12/2026 10:37", SourceMeta(kind="pdf", date_order="MDY")) == []


def photo_event(tmp_path, name="p.jpg", taken=None, offset=None, zone=None, lines=()):
    im, exif = Image.new("RGB", (60, 40)), Image.Exif()
    if taken:
        exif.get_ifd(0x8769)[36867] = taken
    if offset:
        exif.get_ifd(0x8769)[36881] = offset
    exif[306] = "2020:01:01 00:00:00"  # the time a program saved the file: not when the photo was taken
    im.save(tmp_path / name, exif=exif)
    ctx = ParseContext("C", "EV01", name, tmp_path / name, SourceMeta(kind="image", timezone_confirmed=bool(zone)), CaseSettings())
    return image_file.to_event(ctx, {**image_file.look(tmp_path / name), "lines": list(lines)})


def test_photo_times(tmp_path, monkeypatch):
    monkeypatch.setattr(ocr, "available", lambda: False)
    e = photo_event(tmp_path, taken="2026:03:18 10:36:10")
    assert (e.time_utc, e.time_status, e.meta["time_from"]) == ("2026-03-18T05:06:10+00:00", "assumed", "EXIF, the camera's clock")
    assert photo_event(tmp_path, taken="2026:03:18 10:36:10", offset="+04:00").time_utc == "2026-03-18T06:36:10+00:00"
    assert photo_event(tmp_path, taken="2026:03:18 10:36:10", zone=True).time_status == "exact"
    bare = photo_event(tmp_path, name="IMG-20260318-WA0001.jpg")
    assert bare.time_utc is None and bare.meta["date_in_file_name"] == "2026-03-18"
    assert photo_event(tmp_path, taken="0000:00:00 00:00:00").time_utc is None
    line = {"text": "Paid 18 Mar 2026, 10:37 am", "confidence": 1.0, "box": [1, 2, 3, 4]}
    seen = photo_event(tmp_path, lines=[line])
    assert (seen.time_status, seen.source.segment) == ("assumed", "image 60x40, text at x=1 y=2 w=3 h=4 px")
    assert photo_event(tmp_path, lines=[{**line, "confidence": .3}]).time_utc is None


def test_pdf_pages_and_dated_lines(tmp_path, large):
    from fpdf import FPDF
    pdf = FPDF()
    pdf.set_font("Helvetica", size=12)
    for n in range(1, 13):
        pdf.add_page()
        pdf.cell(text=f"Statement page {n}", new_x="LMARGIN", new_y="NEXT")
        if n == 12:
            pdf.cell(text="18-03-2026 10:36:10 UPI Rs 1,50,000.00 debited")
    pdf.output(large.folder / "s.pdf")
    store = large()
    got = {e.event_id: e for e in store.events("1")}
    line = got["EV01-P12L2"]
    assert line.source.label() == "s.pdf segment page 12 line 2" and line.amount == 150000 and line.time_status == "assumed"
    assert sum(e.type == "document_page" and e.time_utc is None for e in got.values()) == 12
    assert store.db.execute("SELECT COUNT(*) FROM flags").fetchone()[0] == 0  # an undated page is listed, not flagged


# ---- sound and pictures

def test_silence_is_left_out_and_listed():
    keep, left_out = media.speech(np.zeros(16000 * 30, np.float32))
    assert keep == [] and left_out == [(0, 480000, "silence", -120.0)]


def video(path, seconds=40):
    """One screen for 10 s, then another; key frame every second."""
    import av
    with av.open(str(path), "w") as c:
        s = c.add_stream("libx264", rate=5)
        s.width, s.height, s.pix_fmt, s.gop_size = 320, 180, "yuv420p", 5
        for i in range(seconds * 5):
            a = np.full((180, 320, 3), 40 + 60 * (i // 50), np.uint8)
            c.mux(s.encode(av.VideoFrame.from_ndarray(a, format="rgb24")))
        c.mux(s.encode(None))


def test_video_text_is_read_only_when_the_scene_changes(large, monkeypatch):
    video(large.folder / "v.mp4")
    seen = []

    def read(image, w, h):
        seen.append(1)
        shade = image.resize((1, 1)).getpixel((0, 0))[0]
        return [{"text": "SBI account summary", "confidence": .9, "box": [0, 0, 9, 9]}, {"text": f"Paid Rs {round(shade / 20) * 1000} now", "confidence": .9, "box": [5, 9, 9, 9]}]
    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(ocr, "read", read)
    store = large()
    got = list(store.events("1", order="seq"))
    assert len(seen) == 4 and [round(e.source.audio_start) for e in got] == [0, 10, 20, 30]
    assert "summary" in got[0].text and all("summary" not in e.text for e in got[1:])  # a line that stays on screen is one event
    assert all(e.time_utc is None and e.source.segment.startswith("on screen") for e in got)


# ---- the page

def test_the_page_shows_a_large_case_and_opens_its_sources(large, isolated_home):
    from streamlit.testing.v1 import AppTest
    from modules.ingestion.source_view import open_source

    for name in ("SYNTHETIC_caseB_chat_caller.txt", "SYNTHETIC_caseB_bank_sms.csv", "SYNTHETIC_caseB_call1.wav", "case_notes.json"):
        shutil.copy(CASES / "case_b" / name, large.folder)
    Image.new("RGB", (60, 40)).save(large.folder / "p.png")
    store = large()
    kinds = {}
    for e in store.events("1", order="seq"):
        s = open_source(store, e)
        kinds[e.source_kind] = s["kind"]
        if s["kind"] == "lines":
            assert e.text.split("\n")[0] in dict(s["lines"])[e.source.line]
        if s["kind"] == "rows":
            assert e.text in dict(s["rows"])[e.source.row]
    assert kinds == {"chat": "lines", "sms": "rows", "audio": "sound", "image": "picture"}
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=60)
    at.session_state["nav"] = "Large case"
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    html_texts = [getattr(h, "body", None) or getattr(h, "value", "") for h in at.get("html")]
    assert any("Finished" in text for text in html_texts) or at.selectbox(key="large_pick").value == "C1"
    first = next(store.events("ts IS NOT NULL"))
    at.selectbox(key="lt_open").set_value(first.event_id).run()
    assert not at.exception


def test_long_speech_is_cut_into_windows_without_a_gap():
    from modules.transcription.long_audio import RATE, repetition, windows
    audio = np.random.default_rng(0).normal(0, .1, RATE * 100).astype(np.float32)
    got = windows(audio, [(0, RATE * 70), (RATE * 80, RATE * 90)])
    assert got[0][0] == 0 and got[-1] == (RATE * 80, RATE * 90) and all(0 < e - s <= 28 * RATE for s, e in got)
    assert all(a[1] == b[0] for a, b in zip(got[:-2], got[1:-1])) and got[-2][1] == RATE * 70
    assert repetition("आपका बैंक अकाउंट आज ब्लॉक हो जाएगा।") < 2.4 < repetition("आप " * 60)


def test_a_piece_the_gpu_fails_on_is_done_again_and_said_so(monkeypatch):
    from types import SimpleNamespace as Seg
    from modules.transcription.long_audio import Transcriber
    tr, tried = Transcriber("small"), []
    tr._model, tr._spare, tr.device = "gpu", "cpu", "mps"

    def listen(model, batch, audio, stretches):
        tried.append((model, batch))
        if model == "gpu":
            raise IndexError("vector")
        return [Seg(text="haan", start=0, end=1, avg_logprob=-.1, no_speech_prob=0)], "hi"
    monkeypatch.setattr(tr, "_listen", listen)
    assert tr.transcribe(np.zeros(32000, np.float32), [(0, 32000)])["segments"][0]["text"] == "haan"
    assert tried == [("gpu", 8), ("gpu", 1), ("cpu", 8)] and "done again" in tr.fell_back


def test_a_new_chat_bubble_counts_as_a_change():
    before = np.full((90, 160), 238, np.int16)
    after = before.copy()
    after[40:46, 5:60] = 253
    assert media.scene_changed(before, after) and not media.scene_changed(before, before + 3)


def test_of_two_copies_the_one_in_the_case_notes_is_kept(large):
    chat(large.folder / "z.txt", 3)
    shutil.copy(large.folder / "z.txt", large.folder / "a copy.txt")
    (large.folder / "case_notes.json").write_text(json.dumps({"case_id": "N", "sources": {"z.txt": {"kind": "chat", "timezone": "Asia/Dubai"}}}))
    store = large()
    assert {f["name"]: f["state"] for f in store.files()} == {"z.txt": "done", "a copy.txt": "duplicate"}
    assert next(store.events("1")).time_status == "exact"


BREAKS = """
import os, pickle, sys
mark = sys.argv[1]
if not os.path.exists(mark):
    open(mark, "w").write(str(os.getpid()))
while True:
    try:
        pickle.load(sys.stdin.buffer)
    except EOFError:
        break
    broken = open(mark).read() == str(os.getpid())
    pickle.dump((not broken, "failed" if broken else [{"text": "read"}]), sys.stdout.buffer)
    sys.stdout.flush()
"""


def test_text_recognition_that_breaks_is_started_afresh(tmp_path, monkeypatch):
    """The stand-in fails for good in its first process, as Apple's reader did after an hour."""
    ocr.close()
    monkeypatch.setattr(ocr, "HELPER", [sys.executable, "-c", BREAKS, str(tmp_path / "first")])
    try:
        assert ocr.read(tmp_path / "x.jpg", 1, 1)[0]["text"] == "read"
    finally:
        ocr.close()


def test_speech_that_got_no_words_is_listened_to_again_and_then_listed(monkeypatch):
    from modules.transcription.long_audio import RATE, Transcriber
    monkeypatch.setattr(media, "speech", lambda audio: ([(0, len(audio))], []))
    tr, asked = Transcriber("small"), []

    def words(audio, stretches):
        asked.append([(s / RATE, e / RATE) for s, e in stretches])
        found = {1: [(0, 4), (15, 20)], 2: [(5, 9)]}[len(asked)]
        return {"language": "hi", "segments": [{"start": s, "end": e, "text": "x"} for s, e in found]}
    monkeypatch.setattr(tr, "_words", words)
    got = tr.transcribe(np.zeros(RATE * 20, np.float32), [(0, RATE * 20)])
    assert asked == [[(0, 20)], [(4, 15)]]
    assert [s["start"] for s in got["segments"]] == [0, 5, 15] and got["unheard"] == [(9 * RATE, 15 * RATE)]


def test_when_nothing_can_be_read_the_case_goes_on_and_comes_back(large, monkeypatch):
    """macOS stopped reading pictures: found out once, everything else is done, and the photos are tried again at the end."""
    for n in range(5):
        Image.new("RGB", (60 + n, 40)).save(large.folder / f"p{n}.png")
    chat(large.folder / "a.txt", 5)
    asked = []

    def ask(given, w, h):
        asked.append(given)
        if len(asked) <= 3:
            raise RuntimeError("e5rt 13")
        return [{"text": "read", "confidence": 1.0, "box": [0, 0, 1, 1]}]
    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(ocr, "_ask", ask)
    ocr.try_again()
    store = large()
    assert len(asked) == 3 + 5  # two tries and the test picture, not two tries for each photo; then all five
    assert {f["state"] for f in store.files()} == {"done"} and store.count("kind='image'") == 5

    monkeypatch.setattr(ocr, "_ask", lambda *a: (_ for _ in ()).throw(RuntimeError("e5rt 13")))
    exif = Image.Exif()
    exif.get_ifd(0x8769)[36867] = "2026:03:18 10:36:10"
    exif[271] = "Phone"  # Pillow saves nothing when only the inner block is filled
    Image.new("RGB", (99, 40)).save(large.folder / "later.png", exif=exif)
    store = large()
    late = store.files("name='later.png'")[0]
    assert late["state"] == "failed" and "restart the Mac" in late["error"] and lc.status("C1")["state"] == "finished"
    early = list(store.events("file_id=?", (late["file_id"],)))  # its date is known, so it is on the timeline already
    assert [(e.time_utc, e.text) for e in early] == [("2026-03-18T05:06:10+00:00", "")] and "not read yet" in early[0].meta["text_status"]

    monkeypatch.setattr(ocr, "_ask", lambda *a: [{"text": "Paid Rs 500", "confidence": 1.0, "box": [0, 0, 1, 1]}])
    lc.retry_failed(store)
    ocr.try_again()
    store = large()
    now = list(store.events("file_id=?", (late["file_id"],)))
    assert [(e.event_id, e.time_utc, e.text) for e in now] == [(early[0].event_id, "2026-03-18T05:06:10+00:00", "Paid Rs 500")]  # one event, not two
    row = store.file(late["file_id"])
    assert (row["state"], row["events"], row["error"]) == ("done", 1, None)


WINDOWS = """
import sys, types
import streamlit, sqlalchemy, pandas, av  # these ask for the same modules, and would take this for a real Windows
class NotHere:
    def find_spec(self, name, path=None, target=None):
        if name in ("fcntl", "resource"):
            raise ImportError(name)
sys.meta_path.insert(0, NotHere())
for name in ("fcntl", "resource"):
    sys.modules.pop(name, None)
held = set()
def locking(fd, mode, n):
    import os
    key = os.fstat(fd).st_ino
    if key in held:
        raise OSError("locked")
    held.add(key)
sys.modules["msvcrt"] = types.SimpleNamespace(LK_NBLCK=2, locking=locking)
import ui.main
from pathlib import Path
from modules.ingestion import large_case as lc
assert lc.fcntl is None
lc.create("W", Path(sys.argv[1])).close()
print(lc.work("W", say=lambda s: None), lc.CaseStore("W").count(), lc.is_running("W"))
"""


def test_the_app_opens_and_a_case_runs_without_the_unix_only_modules(large, tmp_path):
    """Windows has no fcntl and no resource. Importing the page must not stop the whole app there."""
    chat(large.folder / "a.txt", 7)
    got = subprocess.run([sys.executable, "-c", WINDOWS, str(large.folder)], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert got.returncode == 0, got.stderr[-1500:]
    assert got.stdout.split()[:2] == ["finished", "7"]
