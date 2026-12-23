"""Session state helpers shared by the pages."""
from __future__ import annotations

from typing import Callable, Optional

import streamlit as st

from ui.config import get_settings
from ui.db import repo
from ui.demo import is_demo
from ui.services.demo_service import DEMO_CASES


def reviewer() -> str:
    if "reviewer" not in st.session_state:
        st.session_state["reviewer"] = get_settings().default_reviewer
    return st.session_state["reviewer"]


def is_sample(case_id: str) -> bool:
    """One of the bundled demo cases, not a case someone made here."""
    return case_id in DEMO_CASES.values()


def visible_cases(include_archived: bool = True) -> list:
    """The cases to list. Once someone has made a case of their own, the bundled demo cases show only when asked for."""
    cases = repo.list_cases(include_archived=include_archived)
    own = [c for c in cases if not is_sample(c.case_id)]
    return cases if is_demo() or not own or st.session_state.get("show_samples") else own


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
