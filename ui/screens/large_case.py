"""Large live case: give a folder path, watch each file being read, and use the timeline while the rest still runs.

The work is done by a separate process (modules/ingestion/large_case.py). This page only starts it, asks it to pause and
shows what it has saved, a page at a time, so closing the page does not stop anything.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import streamlit as st

import modules.flags  # noqa: F401
from modules.ingestion import large_case as lc
from modules.ingestion.case_store import CaseStore, home, list_cases
from modules.ingestion.source_view import open_source
from modules.timeline.time_normalizer import IST, ist_label
from ui.demo import is_demo
from ui.review import audit
from ui.screens.components import access_label, badge, empty, esc, info, page_header, show, strip, table
from ui.screens.state import reviewer

PER_PAGE = 50
STATES = {"working": ("… Processing", "review"), "starting": ("… Starting", "review"), "waiting for another case": ("… Waiting for another case", "review"),
          "paused": ("‖ Paused", "neutral"), "interrupted": ("! Stopped unexpectedly", "failed"), "stopped": ("✕ Stopped", "failed"),
          "finished": ("✓ Finished", "accepted"), "waiting": ("○ Not started", "neutral")}
FILE_STATES = {"waiting": ("○ Waiting", "neutral"), "working": ("… Reading", "review"), "done": ("✓ Done", "accepted"), "failed": ("✕ Failed", "failed"),
               "duplicate": ("= Duplicate", "neutral"), "unsupported": ("– Not read", "review")}
KINDS = {"chat": "Chat", "sms": "SMS", "call_log": "Call log", "file_meta": "File metadata", "email": "E-mail", "pdf": "PDF", "image": "Photo", "audio": "Audio", "video": "Video"}
TIME = {"exact": "exact", "assumed": "zone assumed", "ambiguous": "date unclear", "missing": "no time"}
KIND_OF_TIME = {"recorded": "recorded", "file_created": "file created", None: ""}


def size(n: float) -> str:
    return f"{n / 1e9:.2f} GB" if n >= 1e9 else f"{n / 1e6:.1f} MB" if n >= 1e6 else f"{n / 1e3:.1f} kB"


def lasted(s: float) -> str:
    return f"{int(s // 3600)} h {int(s % 3600 // 60)} min" if s >= 3600 else f"{int(s // 60)} min {int(s % 60)} s" if s >= 60 else f"{s:.0f} s"


def render() -> None:
    page_header("Large case", sub="A folder of several GB, read in the background from this computer")
    if is_demo():  # a visitor of a hosted copy must never be able to name folders on the server, or see its cases
        info("Turned off in the public demo. Large cases run only on the investigator's own computer.")
        return
    cases = list_cases()
    with st.expander("Start a new large case", expanded=True):
        _new(cases)
    if not cases:
        return
    if st.session_state.get("large_pick") not in cases:
        st.session_state["large_pick"] = st.session_state.pop("large_new", None) or max(cases, key=_imported)
    case_id = st.selectbox("Large case", cases, key="large_pick")
    info("A large case is shown on this page only. For a few files, use Cases, then Create a new case: Triage, Investigation, "
         "Source viewer, Review center and Reports then show it.")
    _progress(case_id)
    store = CaseStore(case_id)
    try:
        _not_read(store)
        tabs = st.tabs(["Timeline", "Undated", "Findings", "Files", "Sound without text"])
        for tab, part in zip(tabs, (_timeline, _undated, _findings, _files, _skipped)):
            with tab:
                part(store)
    finally:
        store.close()


def _imported(case_id: str) -> float:
    """When files were last added to a large case, so the page opens on the newest one."""
    try:
        return (home() / case_id / "metadata").stat().st_mtime
    except OSError:
        return 0.0


PICK_ON_MAC = ["osascript", "-e", "activate", "-e", 'POSIX path of (choose folder with prompt "Choose the evidence folder")']
PICK_ELSEWHERE = """import sys, tkinter
from tkinter import filedialog
root = tkinter.Tk()
root.withdraw()
root.attributes("-topmost", True)
sys.stdout.buffer.write((filedialog.askdirectory(title="Choose the evidence folder") or "").encode("utf-8"))"""


def _pick_folder(system: str) -> list[str]:
    return PICK_ON_MAC if system == "darwin" else [sys.executable, "-c", PICK_ELSEWHERE]


def _can_browse() -> bool:
    """The window opens on the computer that runs SachSaar, so only offer it to someone sitting at that computer.
    For this computer Streamlit gives no IP address, or "::ffff:127.0.0.1" when started without --server.address."""
    return st.context.ip_address in (None, "::ffff:127.0.0.1") and access_label("localhost", st.context.headers.get("Host") or "")[1] == "on"


def _browse() -> None:
    try:
        done = subprocess.run(_pick_folder(sys.platform), capture_output=True, encoding="utf-8", timeout=300)
    except (OSError, subprocess.TimeoutExpired) as err:
        st.error(f"The folder window did not work ({err.__class__.__name__}). Paste the folder path instead.")
        return
    if done.returncode == 0:
        folder = done.stdout.strip()
        if folder:  # empty: the person pressed Cancel (Windows, Linux)
            st.session_state["large_folder"] = folder.rstrip("/") if len(folder) > 3 else folder  # keep "/" and "C:/" whole
    elif "-128" not in done.stderr:  # -128: the person pressed Cancel
        st.error("The folder window could not be opened. Paste the folder path instead.")


def _new(cases: list[str]) -> None:
    info("Nothing is uploaded. The files stay on this computer and each original is kept read-only. Synthetic evidence only.")
    with st.container(border=True):  # not a form: there, Enter in a text box presses the first button, which is Browse
        c1, c2, c3 = st.columns([4, 10, 2], vertical_alignment="bottom") if _can_browse() else (*st.columns([1, 3]), None)
        if c3 and c3.button("Browse…", key="large_browse", width="stretch", help="Opens a folder window on this computer and fills in the path."):
            with st.spinner("Choose a folder in the window that opened…"):
                _browse()  # before the path box is drawn, so that it can fill it in
        case_id = c1.text_input("Case ID", f"LARGE_{len(cases) + 1:02d}")
        folder = c2.text_input("Folder path", placeholder="/Users/you/Cases/evidence", key="large_folder")
        model = st.selectbox("Speech model", ["large-v3-turbo", "small"], help="Both run on this computer. large-v3-turbo made far fewer mistakes in Hindi ; small needs half the memory.")
        synthetic = st.checkbox("This folder holds synthetic evidence only")
        go = st.button("Import and process", type="primary", key="large_import")
    if not go:
        return
    if not synthetic:
        st.error("SachSaar is a prototype and must not be used on real case records. Confirm that the evidence is synthetic.")
        return
    try:
        store = lc.create(case_id.strip(), folder.strip() or "/no folder given")
        store.put(asr_model=model)
        store.close()
        lc.start_in_background(case_id.strip())
    except (ValueError, OSError) as err:
        st.error(f"Not started: {err}")
        return
    audit.log("large_case_started", reviewer(), None, large_case=case_id.strip(), folder=folder.strip(), model=model)
    st.session_state["large_new"] = case_id.strip()
    st.session_state.pop("large_pick", None)
    st.rerun()


def _progress(case_id: str) -> None:
    @st.fragment(run_every=2 if lc.is_running(case_id) or lc.status(case_id)["state"] == "starting" else None)
    def live() -> None:
        s = lc.status(case_id)
        word, tone = STATES.get(s["state"], (s["state"], "neutral"))
        if s["asked"] == "pause" and s["running"]:
            word, tone = "‖ Pausing after this part", "review"
        total = sum(s["files"].values())
        ready = sum(s["files"].get(k, 0) for k in ("done", "duplicate", "unsupported", "failed"))
        show(f"{badge(word, tone)} <span class='ss-info'>{esc(s['folder'])}</span>")
        strip([("events on the timeline", f"{s['events']:,}", ""), ("undated", f"{s['undated']:,}", ""), ("findings", f"{s['flags']:,}", ""),
               ("files", f"{ready} of {total}", ""), ("in all", size(s["bytes"]), ""), ("working time", lasted(s["work_s"]), "")]
              + ([("most memory used", size(s["peak"]), "")] if s["peak"] else []))
        st.progress(min(1.0, s["progress"]), text=f"{100 * s['progress']:.0f}% of the data" + (f" · now: {s['now']}" if s["now"] and s["running"] else ""))
        if s["error"]:
            st.error(s["error"])
        with st.container(horizontal=True):
            if s["running"]:
                if st.button("Pause", disabled=s["asked"] == "pause", key=f"pause_{case_id}"):
                    lc.pause(case_id)
                    st.rerun()
            elif s["state"] != "starting" and st.button("Look for new files and retry failed ones" if s["state"] == "finished" else "Resume", type="primary", key=f"resume_{case_id}"):
                lc.start_in_background(case_id, retry=True)
                st.rerun()
            if st.button("Refresh the lists below", key=f"refresh_{case_id}"):
                st.rerun()
        busy = s["running"] or s["state"] == "starting"  # a small folder can finish without ever being seen running
        if st.session_state.get(f"was_{case_id}") and not busy:
            st.session_state[f"was_{case_id}"] = False
            st.rerun()
        st.session_state[f"was_{case_id}"] = busy
    live()


def _pager(name: str, count: int) -> int:
    pages = max(1, -(-count // PER_PAGE))
    page = st.number_input(f"Page (1 to {pages:,})", 1, pages, 1, key=name) if pages > 1 else 1
    return (int(page) - 1) * PER_PAGE


def _event_table(store: CaseStore, events: list, key: str) -> None:
    rows = []
    for e in map(lc.with_facts, events):
        sure = e.meta["extraction_confidence"]
        rows.append([
            f"<span class='nw'>{esc(ist_label(e.time_ist))}</span><div class='ss-info'>{esc(', '.join(filter(None, (KIND_OF_TIME.get(e.meta['time_kind'], e.meta['time_kind']), TIME[e.time_status]))))}</div>",
            f"{esc(KINDS.get(e.source_kind, e.source_kind))}<div class='ss-info'>{esc(e.source.label())}</div>",
            (f"<b>{esc(e.sender)}</b> " if e.sender and not e.sender.startswith("speaker") else "") + esc(e.text[:300] or f"({e.meta.get('text_status', 'no text')})"),
            f"{'–' if sure is None else f'{sure:.2f}'}<div class='ss-info'>{'check' if e.needs_review else ''}</div>", f"<span class='nw'>{esc(e.event_id)}</span>"])
    table(["Time (IST)", "Source and position", "Record", "Reading confidence", "ID"], rows)
    by = {e.event_id: e for e in events}
    pick = st.selectbox("Open the original at an event", [None, *by], format_func=lambda i: "Choose an event" if i is None else f"{i}  {by[i].text[:70]}", key=key)
    if pick:
        _source(store, by[pick])


def _source(store: CaseStore, e) -> None:
    try:
        s = open_source(store, e)
    except Exception as err:
        st.error(f"The original could not be opened: {err}")
        return
    st.caption(f"{e.source.label()}")
    if s["kind"] == "lines":
        table(["Line", "Text"], [[f"<b>{n}</b>" if n == s["at"] else str(n), f"<b>{esc(t)}</b>" if n == s["at"] else esc(t)] for n, t in s["lines"]])
    elif s["kind"] == "rows":
        table(["Row", *map(esc, s["header"])], [[str(n), *(f"<b>{esc(c)}</b>" if n == s["at"] else esc(c) for c in cells)] for n, cells in s["rows"]])
    elif s["kind"] == "sound":
        st.audio(s["wav"], format="audio/wav")
        info(f"From 3 seconds before {s['start']:.1f} s to 3 seconds after {s['end']:.1f} s of the recording. Speech recognition can be wrong; listen before relying on it.")
    elif s["picture"] is not None:
        st.image(str(s["picture"]) if not hasattr(s["picture"], "size") else s["picture"], width=480)


def _not_read(store: CaseStore) -> None:
    """Say it above the tabs: a file that adds nothing must not look like a case with nothing in it."""
    files = store.files("state IN ('unsupported','failed')")
    if not files:
        return
    names = ", ".join(f"`{f['name']}`" for f in files[:3]) + (f" and {len(files) - 3} more" if len(files) > 3 else "")
    text = f"{len(files)} file{'s' if len(files) > 1 else ''} could not be read, so nothing from {'them' if len(files) > 1 else 'it'} is in this case: {names}. The Files tab gives the reason."
    if any(f["state"] == "unsupported" and f["size"] and f["name"].lower().endswith(".csv") for f in files):
        text += (" A CSV file needs one of these first rows: `datetime, sender, body` (messages), "
                 "`datetime, direction, number, duration_s` (calls) or `file_name, created, modified` (file details).")
    st.warning(text)


def _timeline(store: CaseStore) -> None:
    c1, c2, c3 = st.columns([1, 1, 2])
    kinds = c1.multiselect("Kinds", list(KINDS), format_func=KINDS.get, key="lt_kinds")
    first = store.db.execute("SELECT MIN(ts), MAX(ts) FROM events WHERE ts IS NOT NULL").fetchone()
    if first[0] is None:
        if lc.status(store.case_id)["state"] != "finished":
            empty("No dated events yet", "Chats and tables appear first, usually within seconds.")
        else:
            empty("No dated events in this case", "No record with a readable date and time was found. Look under Undated and Files.")
        return
    lo, hi = (datetime.fromtimestamp(t, timezone.utc).astimezone(IST).date() for t in first)
    day = c2.date_input("Only this day", None, min_value=lo, max_value=hi, key="lt_day")
    words = c3.text_input("Containing", key="lt_words")
    where, args = ["ts IS NOT NULL"], []
    if kinds:
        where.append(f"kind IN ({','.join('?' * len(kinds))})")
        args += kinds
    if day:
        start = datetime(day.year, day.month, day.day, tzinfo=IST)
        where.append("ts>=? AND ts<?")
        args += [start.timestamp(), (start + timedelta(days=1)).timestamp()]
    if words.strip():
        where.append("payload LIKE ? ESCAPE '\\'")
        args.append("%" + re.sub(r"([%_\\])", r"\\\1", words.strip()) + "%")
    clause = " AND ".join(where)
    count = store.count(clause, tuple(args))
    st.caption(f"{count:,} events, oldest first")
    for w in store.get("doubtful", {}).values():
        st.warning(f"Date check: {w}")
    _event_table(store, list(store.events(clause, tuple(args), limit=PER_PAGE, offset=_pager("lt_page", count))), "lt_open")


def _undated(store: CaseStore) -> None:
    count = store.count("ts IS NULL")
    info("These records carry no reliable time. They are kept here and never placed on the timeline by guesswork.")
    if count:
        _event_table(store, list(store.events("ts IS NULL", order="event_id", limit=PER_PAGE, offset=_pager("lu_page", count))), "lu_open")


def _findings(store: CaseStore) -> None:
    kinds = store.db.execute("SELECT subtype, COUNT(*) FROM flags GROUP BY 1 ORDER BY 2 DESC").fetchall()
    if not kinds:
        info("No findings yet.")
        return
    names = {k: n for k, n in kinds}
    pick = st.selectbox("Type", [None, *names], format_func=lambda k: f"All ({sum(names.values()):,})" if k is None else f"{k.replace('_', ' ')} ({names[k]:,})", key="lf_type")
    where, args = ("subtype=?", (pick,)) if pick else ("1", ())
    at = _pager("lf_page", names[pick] if pick else sum(names.values()))
    info("Each finding is a question for a reviewer. None of them says who is right.")
    rows = []
    for (raw,) in store.db.execute(f"SELECT payload FROM flags WHERE {where} ORDER BY confidence DESC, n LIMIT ? OFFSET ?", (*args, PER_PAGE, at)):
        f = json.loads(raw)
        rows.append([f"<span class='nw'>{esc(f['flag_id'])}</span>", esc(f["subtype"].replace("_", " ")), f"{esc(f['reason'])}<div class='ss-info'>{esc(f['not_shown'])}</div>",
                     f"{f['confidence']:.2f}", esc(", ".join(f["event_ids"][:4]))])
    table(["ID", "Type", "What the records say, and what they do not show", "Score, not a probability", "Events"], rows)


def _files(store: CaseStore) -> None:
    files = store.files()
    order = {"working": 0, "failed": 1, "waiting": 2, "unsupported": 3, "duplicate": 4, "done": 5}
    files.sort(key=lambda f: (order.get(f["state"], 9), f["priority"], f["file_id"]))
    at = _pager("lx_page", len(files))
    rows = []
    for f in files[at:at + PER_PAGE]:
        word, tone = FILE_STATES.get(f["state"], (f["state"], "neutral"))
        done = 1.0 if f["state"] == "done" else min(1.0, f["done"] / f["total"]) if f["total"] else 0.0
        notes = [n for n in [f["error"], *json.loads(f["notes"])] if n]
        rows.append([badge(word, tone) + f"<div class='ss-info'>{100 * done:.0f}%{' ' + esc(f['stage']) if f['stage'] else ''}</div>",
                     f"{esc(f['name'])}<div class='ss-mono'>{esc(f['sha256'] or 'not hashed yet')}</div>",
                     f"{esc(KINDS.get(f['kind'], 'Other'))}<div class='ss-info'>{size(f['size'])}{', ' + lasted(f['media_s']) + ' long' if f['media_s'] else ''}</div>",
                     f"{f['events']:,}", lasted(f["seconds"]), "".join(f"<div class='ss-info'>{esc(n)}</div>" for n in notes[:4]), esc(f["evidence_id"])])
    table(["Progress", "File and SHA-256", "Type", "Events", "Time taken", "Notes", "ID"], rows)


def _skipped(store: CaseStore) -> None:
    info("Stretches of recordings with no text. \"Speech, but no words recognised\" means someone is talking and it must be listened to. "
         "\"Sound, but no speech found\" can hide very quiet speech.")
    n, total = store.db.execute('SELECT COUNT(*), COALESCE(SUM("end"-start),0) FROM skipped').fetchone()
    st.caption(f"{n:,} stretches, {lasted(total)} in all; what needs listening first, then the longest")
    if n:
        found = store.db.execute("SELECT f.name, s.* FROM skipped s JOIN files f USING(file_id) ORDER BY s.reason LIKE 'speech%' DESC, s.\"end\"-s.start DESC LIMIT ? OFFSET ?", (PER_PAGE, _pager("ls_page", n)))
        table(["File", "From", "To", "Why", "Level"], [[esc(r["name"]), f"{r['start']:.1f} s", f"{r['end']:.1f} s", esc(r["reason"]), f"{r['level_db']:.0f} dB"] for r in found])
