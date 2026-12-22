"""Review center: status of every flag, the manual-review list and the full decision history."""
from __future__ import annotations

from collections import Counter

import streamlit as st

from ui.db import repo
from ui.review.decisions import decisions_for_case, review_states
from ui.screens.components import STATUS, badge, empty, esc, finding_name, info, page_header, show, strip, table
from ui.screens.state import go, require_case


def render() -> None:
    case = require_case("Review center")
    page_header("Review center", case)
    flags = repo.load_flags(case.case_id)
    states = review_states(case.case_id, flags)
    if flags:
        n = Counter(x.status for x in states.values())
        strip([("Findings", len(flags), "raised by fixed rules"), ("Open", n["open"], "waiting for a decision"),
               ("Accepted", n["accepted"], "by a person"), ("Edited", n["edited"], "corrected by a person"),
               ("Rejected", n["rejected"], "with a written reason")])
        st.subheader("All findings")
        ordered = sorted(flags, key=lambda f: states[f.flag_key].status != "open")
        with st.container(key="rc_rows"):
            for f in ordered:
                state = states[f.flag_key]
                with st.container(key=f"rcrow_{f.flag_key}"):
                    text, act = st.columns([10, 2], vertical_alignment="center")
                    who = f" by {esc(state.reviewer)}" if state.reviewer else ""
                    text.html(f"<div class='ss-frow'><span class='id'>{esc(f.flag_id)}</span><span class='body'>"
                              f"<b>{esc(finding_name(f))}</b><small>{esc(state.edited_reason or f.reason.inferred)}</small></span>"
                              f"<span class='chips'>{badge(STATUS[state.status] + who, state.status)}"
                              f"{badge(f.confidence.band.capitalize() + ' confidence', f.confidence.band)}</span></div>")
                    if act.button("Open", key=f"rc_open_{f.flag_key}", width="stretch", help=f"Open {f.flag_id} in Investigation"):
                        st.session_state["flag_key"] = f.flag_key
                        go("Investigation")
        low = [f for f in flags if f.needs_review and states[f.flag_key].status == "open"]
        st.subheader(f"Check the source first ({len(low)})")
        info("Open findings in the low confidence band. Do not rely on them without opening the original record."
             if low else "No open finding is in the low confidence band.")
        if low:
            show("<div class='ss-checklist'>" + "".join(
                f"<div><b>{esc(f.flag_id)} {esc(finding_name(f))}</b><span>{esc(f.reason.stated)}</span></div>" for f in low) + "</div>")
    else:
        empty("No findings to review", "Process the case on the Evidence page. If it is processed, no rule fired.")
    st.subheader("Decision history")
    info("Each decision is added to the log. Entries cannot be changed or removed.")
    hist = decisions_for_case(case.case_id)
    if hist:
        table(["No.", "Finding", "Reviewer", "Time (UTC)", "From", "To", "Note", "Corrected finding"],
              [[esc(d.decision_id), esc(d.flag_id), esc(d.reviewer), f"<span class='ss-mono'>{esc(d.time_utc)}</span>",
                badge(STATUS.get(d.previous_status, d.previous_status), d.previous_status),
                badge(STATUS.get(d.new_status, d.new_status), d.new_status), esc(d.note or ""), esc(d.edited_reason or "")]
               for d in hist])
    else:
        empty("No decisions yet", "Accept, reject or edit a finding in Investigation.")
