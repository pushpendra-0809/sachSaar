"""Settings: reviewer identity, engine status, demo data and the audit log."""
from __future__ import annotations

from urllib.parse import urlparse

import streamlit as st

from ui.demo import is_demo
from ui.config import get_settings
from ui.review import audit
from ui.services import demo_service
from ui.transcription.engine import engine_available
from ui.screens.activity import activity_markup
from ui.screens.components import empty, esc, info, page_header, show, table
from ui.screens.state import reviewer


def render() -> None:
    page_header("Settings", sub="Reviewer, engines, demo data and the audit log")
    left, right = st.columns(2, gap="large")
    with left:
        st.subheader("Reviewer")
        st.session_state["reviewer"] = st.text_input("Reviewer name (recorded with every decision)", reviewer()).strip() \
            or reviewer()
    with right:
        st.subheader("Synthetic demo cases")
        info("Loads Cases A to D from data/synthetic_cases through the normal upload, hashing and processing path. Audio uses "
             "saved speech-recognition output where present, otherwise a hand-written transcript labelled as such.")
        if not is_demo() and st.button("Load demo cases", type="primary"):
            _load_demo()
    s = get_settings()
    st.subheader("Configuration (from .env)")
    host = urlparse(s.llm_base_url).netloc if s.llm_base_url else "not configured"
    table(["Setting", "Value"], [[esc(k), esc(v)] for k, v in [
        ("Data folder", str(s.home)),
        ("Upload limit", f"{s.max_upload_mb} MB per file"),
        ("Speech recognition", f"{s.asr_engine} {s.asr_model}, language {s.asr_language or 'auto'}; "
                               f"installed: {'yes' if engine_available(s.asr_engine) else 'no'}; "
                               f"live transcription {'on' if s.asr_live else 'off, saved transcripts only'}"),
        ("LLM extractor", f"{host}, model {s.llm_model or '-'}" if s.llm_configured else "not configured (regex only)"),
    ]])
    info("Secrets are never shown. Only synthetic data may be sent to an external LLM.")
    st.subheader("Audit log")
    info("The latest 150 entries, newest first, with the detail exactly as recorded. The JSON report holds the whole log.")
    history = audit.history(limit=150)
    if history:
        show(activity_markup(history, full=True))
    else:
        empty("No entries yet", "Actions are recorded here as soon as a case is created or loaded.")


def _load_demo() -> None:
    """Report each case as it really ended: loaded, already present, or loaded with refused files or failures."""
    if not demo_service.bundled_cases():
        st.error(f"No synthetic cases found in {get_settings().synthetic_dir}. Nothing was loaded.")
        return
    try:
        with st.spinner("Storing, hashing and processing the synthetic cases..."):
            results = demo_service.load_all(reviewer())
    except Exception as err:
        st.error(f"Loading stopped ({err.__class__.__name__}: {err}). Cases created before the error are listed on "
                 "the Cases page; check their processing status there.")
        return
    shown = {"loaded": st.success, "present": st.info, "problems": st.warning}
    for case_id, outcome in results:
        state, line = demo_service.describe(case_id, outcome)
        shown[state](line)
