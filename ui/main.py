"""SachSaar Streamlit entry point.   streamlit run app/main.py"""
from __future__ import annotations

import threading

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import streamlit as st  # noqa: E402
from sqlalchemy.exc import SQLAlchemyError  # noqa: E402

from ui.demo import BANNER, is_demo
from ui.config import get_settings  # noqa: E402
from ui.db import repo  # noqa: E402
from ui.db.session import check_database, database_location  # noqa: E402
from ui.screens import cases, dashboard, evidence, large_case, reports, review_center, settings_page, source_page, transcription_page, triage, workspace  # noqa: E402
from ui.screens.components import access_label, LOGO, PROCESSING, esc, load_css, page_header, show, tab_icon  # noqa: E402
from ui.screens.state import choice, current_case_id, is_sample, reviewer, set_case, visible_cases  # noqa: E402

PAGES = {
    "Dashboard": dashboard.render,
    "Cases": cases.render,
    "Evidence": evidence.render,
    "Large case": large_case.render,
    "Transcription": transcription_page.render,
    "Triage": triage.render,
    "Investigation": workspace.render,
    "Source viewer": source_page.render,
    "Review center": review_center.render,
    "Reports": reports.render,
    "Settings": settings_page.render,
}


def _samples_toggled() -> None:
    """Hiding the demo cases also closes one that is open, so every page goes back to the user's own case."""
    if not st.session_state["show_samples"] and is_sample(current_case_id() or ""):
        set_case(None)


def _system_status() -> None:
    s = get_settings()
    # (label, value, state): state draws a dot, so the panel reads at a glance; the word always carries the meaning.
    rows = [("Reviewer", reviewer(), "")]
    cid = current_case_id()
    if cid:
        status = repo.get_case(cid).processing_status
        rows.append(("This case", PROCESSING.get(status, (status, ""))[0], ""))
    access, access_state = access_label(st.get_option("server.address") or "", st.context.headers.get("Host") or "")
    rows += [("Access", access, access_state),
             ("Transcription", "Live, on device" if s.asr_live else "Saved transcripts", "on"),
             ("LLM", (s.llm_model or "") if s.llm_configured else "Off", "on" if s.llm_configured else "off")]
    show("<div class='ss-side'>" + "".join(
        f"<div><span>{esc(k)}</span><b class='{state}'>{esc(v)}</b></div>" for k, v, state in rows) + "</div>")


def _database_unavailable(err: Exception) -> None:
    """Every page reads the database, so stop here with one clear message instead of a stack trace per page."""
    cause = getattr(err, "orig", None) or err
    page_header("Database unavailable", sub="No case can be shown or changed until SachSaar can open its database.")
    st.error(f"SachSaar could not open its database at {database_location()}: {cause.__class__.__name__}: {cause}")
    st.markdown("Check that the folder exists and this user can write to it, that the disk is not full, and that no "
                "other program holds the file. Stored evidence files are not touched. Reload this page once it is fixed.")


_DEMO_LOCK = threading.Lock()


def _demo_cases() -> None:
    """Load the bundled synthetic cases into an empty demo database, once, even with several visitors at a time."""
    from ui.services import demo_service
    if repo.list_cases(include_archived=True):
        return
    with _DEMO_LOCK, st.spinner("Loading the synthetic demo cases…"):
        if not repo.list_cases(include_archived=True):
            for folder in demo_service.bundled_cases():
                demo_service.load_case(folder, "Demo")


def _sidebar_case_counts(case_id: str | None) -> tuple[int, int, int]:
    if not case_id:
        return 0, 0, 0
    ev_files = len(repo.list_evidence(case_id, role="evidence"))
    events = len(repo.load_events(case_id))
    flags = len(repo.load_flags(case_id))
    return ev_files, events, flags


def _top_toolbar(page: str, case_id: str | None, counts: tuple[int, int, int]) -> None:
    case_txt = "No case selected"
    if case_id:
        c = repo.get_case(case_id)
        case_txt = f"{c.case_id} — {c.title}"
    ev_n, e_n, f_n = counts
    show(
        "<div class='ss-toolbar'>"
        "<div class='ss-toolbar-left'>"
        f"<span class='tb-logo'>{LOGO}</span>"
        "<span class='tb-brand'>SachSaar</span>"
        "<span class='tb-sep'>|</span>"
        f"<span class='tb-page'>{esc(page)}</span>"
        "<span class='tb-sep'>|</span>"
        f"<span class='tb-case'>{esc(case_txt)}</span>"
        "</div>"
        "<div class='ss-toolbar-right'>"
        f"<span class='tb-stat'>FILES {ev_n}</span>"
        f"<span class='tb-stat'>EVENTS {e_n}</span>"
        f"<span class='tb-stat'>FLAGS {f_n}</span>"
        "</div>"
        "</div>"
    )


def main() -> None:
    # A local image: Streamlit fetches emoji and material icons for the tab from the internet.
    st.set_page_config(page_title="SachSaar", page_icon=tab_icon(), layout="wide")
    load_css()
    demo = is_demo()
    with st.sidebar:
        show(f"<div class='ss-brand'>{LOGO}<div><div class='n'>SachSaar</div>"
             "<div class='t'>Forensic Evidence Workspace</div></div></div>")
    try:
        check_database()
    except (SQLAlchemyError, OSError) as err:
        _database_unavailable(err)
        return
    if demo:
        _demo_cases()
    with st.sidebar:
        cases_ = visible_cases(include_archived=False)
        cur = current_case_id()
        if not cur:  # a new or reloaded page opens the newest case made here, else the first demo case
            own = [c.case_id for c in cases_ if not is_sample(c.case_id)]
            cur = own[-1] if own else None
            if cur:
                set_case(cur)
        if cur and all(c.case_id != cur for c in cases_):
            cases_ = cases_ + [repo.get_case(cur)]
        ids = [c.case_id for c in cases_]
        if ids:
            labels = {c.case_id: f"{c.case_id} · {c.title[:28]}" + (" (archived)" if c.status == "archived" else "")
                      for c in cases_}
            pick = st.selectbox("Current case", ids, **choice("pick_case", ids, cur, set_case),
                                format_func=labels.get)
            if pick != cur:
                set_case(pick)
        stored = [is_sample(c.case_id) for c in repo.list_cases(include_archived=False)]
        if not demo and any(stored) and not all(stored):
            st.toggle("Show demo cases", key="show_samples", on_change=_samples_toggled)
        cur = current_case_id()
        counts = _sidebar_case_counts(cur)
        if cur:
            show(
                "<div class='ss-side-counts'>"
                "<div class='sc-title'>Case Datasets</div>"
                f"<div class='sc-row'><span>Evidence files</span><b>{counts[0]}</b></div>"
                f"<div class='sc-row'><span>Events</span><b>{counts[1]}</b></div>"
                f"<div class='sc-row'><span>Flags</span><b>{counts[2]}</b></div>"
                "</div>"
            )
        if "_goto" in st.session_state:
            st.session_state["nav"] = st.session_state.pop("_goto")
        page = st.radio("Go to", list(PAGES), key="nav", label_visibility="collapsed", width="stretch")
        _system_status()
    _top_toolbar(page, current_case_id(), counts)
    if demo:
        st.info(BANNER)
    PAGES[page]()


if __name__ == "__main__":
    main()
