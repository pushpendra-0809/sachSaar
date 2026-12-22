"""Session state helpers shared by the pages."""
from __future__ import annotations

from typing import Callable, Optional

import streamlit as st

from ui.config import get_settings
from ui.db import repo


def reviewer() -> str:
    if "reviewer" not in st.session_state:
        st.session_state["reviewer"] = get_settings().default_reviewer
    return st.session_state["reviewer"]


def current_case_id() -> Optional[str]:
    cid = st.session_state.get("case_id")
    if cid and not any(c.case_id == cid for c in repo.list_cases()):
        st.session_state.pop("case_id", None)
        return None
    return cid


def set_case(case_id: Optional[str]) -> None:
    st.session_state["case_id"] = case_id
    for k in ("flag_key", "event_id"):
        st.session_state.pop(k, None)


def choice(widget: str, options: list, current, choose: Callable) -> dict:
    """Arguments for a radio or selectbox that shows `current` and calls `choose` with a new pick.

    Not `index=`: an index that follows the last pick makes Streamlit build a new widget on the next click and drop
    that click, so every second choice was ignored.
    """
    st.session_state[widget] = current if current in options else options[0]
    return {"key": widget, "on_change": lambda: choose(st.session_state[widget])}


def remember(name: str) -> Callable:
    return lambda value: st.session_state.__setitem__(name, value)


def go(page: str) -> None:
    st.session_state["_goto"] = page
    st.rerun()


def require_case(module: str = ""):
    cid = current_case_id()
    if not cid:
        from ui.screens.components import empty, page_header

        page_header(module or "No case open")
        empty("No case is open", "Create one on the Cases page, or load the synthetic demo cases from Settings.")
        st.stop()
    return repo.get_case(cid)
