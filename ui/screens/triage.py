"""Triage: what to check first, why, and where it is written. The system proposes an order; a person decides."""
from __future__ import annotations

from collections import Counter

import streamlit as st

from modules.triage.models import Observation, Priority, Recommendation
from modules.triage.storage import fingerprint
from ui.db import repo
from ui.review.decisions import DecisionError, review_states
from ui.review.triage_decisions import PENDING, ItemState, decide, states
from ui.screens.components import badge, empty, esc, info, integrity, page_header, show, source_viewer, strip, table
from ui.screens.state import choice, go, remember, require_case, reviewer
from ui.services import triage_service

TONE = {"P1": "failed", "P2": "review", "P3": "neutral"}
WORDS = {"P1": "check first", "P2": "check next", "P3": "check later"}
STATUS = {PENDING: ("○ To check", "neutral"), "accepted": ("✓ Accepted", "accepted"), "rejected": ("✕ Rejected", "rejected"), "changed": ("✎ Priority changed", "edited")}
DOMAIN = {"forensic": "Evidence", "incident": "Security incident"}
FACTOR = {"impact": "Impact", "urgency": "Urgency", "evidence_strength": "Strength of the finding", "corroboration": "Separate sources", "dependency": "Linked findings"}
CHECK = {"verify_timestamp": "Time", "verify_source": "Speech", "check_corroboration": "Other files"}


def render() -> None:
    case = require_case("Triage")
    page_header("Triage", case)
    states_now = integrity(case.case_id)
    base = triage_service.triage(case.case_id, states_now, hybrid=False)
    if base is None:
        empty("This case has not been processed yet", "Open Evidence, add files, and press Process case. The order in which to check the findings appears here.")
        return
    base_context, base_result = base
    mark = fingerprint(base_context)
    hyb_key = f"triage_hybrid_{case.case_id}"
    cached = st.session_state.get(hyb_key)
    if cached is not None and cached[0] != mark:
        st.session_state.pop(hyb_key, None)
        cached = None

    with st.container(horizontal=True, vertical_alignment="bottom"):
        if st.button("Run Intelligent Triage (local Ollama)", key=f"triage_run_hybrid_{case.case_id}",
                     help="Optional local loopback Ollama run; never uses external APIs."):
            with st.spinner("Running Intelligent Triage via local Ollama..."):
                hyb = triage_service.triage(case.case_id, states_now, hybrid=True)
            if hyb is not None:
                st.session_state[hyb_key] = (mark, hyb[0], hyb[1])
                cached = st.session_state[hyb_key]
        if cached is not None:
            if st.button("Use Fast Triage (rule-only)", key=f"triage_use_fast_{case.case_id}"):
                st.session_state.pop(hyb_key, None)
                cached = None

    context, result = (cached[1], cached[2]) if cached is not None else (base_context, base_result)
    save_mark = f"{mark}:{result.run_id}"
    if st.session_state.get(f"triage_saved_{case.case_id}") != save_mark:
        triage_service.write_files(context, result)
        st.session_state[f"triage_saved_{case.case_id}"] = save_mark
    if case.processing_status == "needs_processing":
        st.warning("Evidence or case details changed since the last run. Process the case again to update this queue.")
    if not result.recommendations:
        empty("Nothing to put in order", "No rule fired for this case and every file was read. Review the timeline by hand.")
        return
    seen = {o.observation_id: o for o in result.observations}
    decided = states(case.case_id)
    now = {r.key: decided.get(r.key, ItemState()) for r in result.recommendations}
    level = {r.key: now[r.key].priority or r.priority.value for r in result.recommendations}
    waiting = [r for r in result.recommendations if now[r.key].status in (PENDING, "changed")]
    n = Counter(level[r.key] for r in waiting)
    strip([("To check", len(waiting), ""), *((f"{p.value}, {WORDS[p.value]}", n[p.value], "") for p in Priority), ("Decided", len(now) - len(waiting), "")])
    mode_label = "Intelligent Triage (local Ollama)" if result.execution_mode == "hybrid" else "Fast Triage (rule-only)"
    model_info = f" · Model: {result.llm_provider}/{result.llm_model}" if result.llm_model else ""
    fallback_note = " · Fallback used" if result.llm_fallback_used else ""
    st.caption(
        f"Mode: {mode_label}{model_info} · LLM calls: {result.llm_calls_used}/{result.llm_calls_limit}"
        f"{fallback_note} · Run ID: {result.run_id}"
    )
    info("The order comes from fixed rules and the same arithmetic for every case. Fast Triage is the default and uses no AI. "
         "Optional Intelligent Triage uses local loopback Ollama only and never changes deterministic priorities. "
         "A high place does not mean that anything is proven.")
    for w in result.warnings:
        st.warning(w)

    left, right = st.columns([3, 8], gap="medium")
    with left:
        only = st.segmented_control("Show", ["All", *DOMAIN.values()], default="All", key="triage_domain") or "All"
        shown = [r for r in result.recommendations if only == "All" or only in {DOMAIN[d.value] for d in seen[r.observation_id].domains}]
        shown.sort(key=lambda r: (now[r.key].status not in (PENDING, "changed"), level[r.key], r.recommendation_id))
        if not shown:
            empty("Nothing of this kind", "Choose All to see the whole queue.")
            return
        keys = [r.key for r in shown]
        with st.container(key="findings"):
            picked = st.radio("Queue", keys, **choice("pick_triage", keys, st.session_state.get("triage_key"), remember("triage_key")),
                              format_func={r.key: f"{level[r.key]}  {seen[r.observation_id].title}" for r in shown}.get,
                              captions=[f"{STATUS[now[r.key].status][0]} · score {r.priority_score:.0f}" for r in shown], label_visibility="collapsed", width="stretch")
        st.session_state["triage_key"] = picked
    item = next(r for r in shown if r.key == picked)
    with right:
        _item(case.case_id, item, seen, now[picked], level[picked], result)


def _item(case_id: str, r: Recommendation, seen: dict[str, Observation], state: ItemState, level: str, result) -> None:
    o = seen[r.observation_id]
    word, tone = STATUS[state.status]
    show(f"<div class='ss-title'><span>{esc(level)}</span>{esc(o.title)}</div>"
         + badge(f"{level}: {WORDS[level]}", TONE[level]) + badge(word + (f" by {state.reviewer}" if state.reviewer else ""), tone)
         + "".join(badge(DOMAIN[d.value], "neutral") for d in o.domains))
    if level != r.priority.value:
        info(f"The system proposed {r.priority.value}. {state.reviewer} chose {level}: {state.note}")
    show(f"<div class='ss-interp'><div><div class='ss-layer interp'>What to do next</div><p>{esc(r.recommended_action)}</p></div>"
         f"<div><div class='ss-layer interp'>Why it is here</div><p>{esc(r.reason)}</p></div></div>")
    show(f"<div class='ss-interp'><div><div class='ss-layer interp'>What the records show <i>(not a confirmed fact)</i></div><p>{esc(o.description)}</p></div>"
         f"<div><div class='ss-layer interp'>What is not known</div><p>{esc(' '.join(o.limitations) or 'Nothing was noted.')}</p></div></div>")
    with st.expander(f"How the score of {r.priority_score:.1f} was reached"):
        table(["Factor", "Value", "Weight", "Points", "Why"], [[esc(FACTOR[s.factor]), str(s.value), f"{s.weight:.0%}", f"{s.points:.2f}", esc(s.why)] for s in r.score])
        st.caption(f"P1 from 80, P2 from 50. {'Raised to 80 because impact and urgency are both very high. ' if r.raised else ''}Rules: {result.ruleset}.")
    if o.recheck:
        info(f"Second look ({CHECK[o.recheck.check]}): {o.recheck.asked_because} Result: {o.recheck.outcome}")
    if r.llm_explanation:
        exp = r.llm_explanation
        with st.expander(f"AI explanation (non-authoritative — {exp.get('model', 'local')}, requires human review)"):
            st.caption("Generated by a local language model. Not verified fact and does not alter priority or review status.")
            if exp.get("priority_explanation"):
                st.write(f"**Priority explanation:** {exp['priority_explanation']}")
            if exp.get("uncertainty_explanation"):
                st.write(f"**Uncertainty:** {exp['uncertainty_explanation']}")
            if exp.get("suggested_review_actions"):
                st.write("**Suggested review steps:** " + "; ".join(exp["suggested_review_actions"]))
    if r.check_together:
        info("These findings are about the same records, so check them together:")
        with st.container(horizontal=True):
            by = {x.observation_id: x for x in result.recommendations}
            for i in r.check_together[:4]:
                if st.button(seen[i].title, key=f"tg_{r.key}_{i}"):
                    st.session_state["triage_key"] = by[i].key
                    st.rerun()
    st.subheader("Evidence")
    events = repo.load_events(case_id)
    by_id = {e.event_id: e for e in events}
    cols = st.columns(min(2, len(r.evidence_refs)), gap="medium")
    for i, ref in enumerate(r.evidence_refs):
        with cols[i % len(cols)]:
            if o.recheck and ref.event_id in o.recheck.new_evidence:
                st.caption("Found by the second look")
            if ref.event_id:
                source_viewer(case_id, by_id.get(ref.event_id), key=f"tr_{r.key}_{ref.event_id}", events=events, context=3)
            else:
                show(f"<div class='ss-meta'><b>{esc(ref.source_pointer['file'])}</b><br>{esc(ref.evidence_id)}, SHA-256 when stored <code>{esc((ref.sha256 or 'none')[:16])}…</code></div>")
    if o.flag_id:
        flag = next((f for f in repo.load_flags(case_id) if f.flag_id == o.flag_id), None)
        if flag is not None:
            word = review_states(case_id, [flag])[flag.flag_key].status
            if word != "open":
                info(f"The finding itself, {flag.flag_id}, has already been {word} by a reviewer.")
            if st.button(f"Open {flag.flag_id} in Investigation", key=f"inv_{r.key}"):
                st.session_state["flag_key"] = flag.flag_key
                go("Investigation")
    _decision(case_id, r, o, state, level, result.ruleset)


def _decision(case_id: str, r: Recommendation, o: Observation, state: ItemState, level: str, ruleset: str) -> None:
    st.subheader("Your decision")
    with st.container(border=True, key="triage_decision"):
        show("<div class='ss-layer human'>Investigator <i>(nothing is accepted automatically)</i></div>")
        st.caption(f"Deciding as {reviewer()} (change in Settings). This is about the order of work. To accept or reject the finding itself, open it in Investigation. "
                   "Decisions are added to a log that cannot be edited.")
        note = st.text_input("Note (required to reject or to change the priority)", key=f"tnote_{r.key}")
        action = None
        with st.container(horizontal=True, vertical_alignment="bottom"):
            if state.status not in (PENDING, "changed"):
                if st.button("Reopen", key=f"tre_{r.key}"):
                    action = (PENDING, None)
            else:
                if st.button("Accept", key=f"tacc_{r.key}", type="primary", help="Yes, this should be checked"):
                    action = ("accepted", None)
                if st.button("Reject", key=f"trej_{r.key}", help="No, this does not need checking"):
                    action = ("rejected", None)
                other = [p.value for p in Priority if p.value != level]
                new = st.selectbox("New priority", other, key=f"tpri_{r.key}", width=130)
                if st.button("Change priority", key=f"tchg_{r.key}"):
                    action = ("changed", new)
        if action:
            try:
                decide(case_id, r, o.title, ruleset, reviewer(), action[0], note, action[1])
            except DecisionError as err:
                st.error(str(err))
            else:
                st.toast("Added to the decision log.")
                st.rerun()
    if state.history:
        table(["Time (UTC)", "Reviewer", "From", "To", "System said", "Person chose", "Note"], [
            [f"<span class='ss-mono'>{esc(d.time_utc.isoformat(timespec='seconds'))}</span>", esc(d.reviewer), esc(STATUS[d.previous_status][0]), esc(STATUS[d.new_status][0]),
             esc(d.system_priority), esc(d.chosen_priority or "–"), esc(d.note)] for d in state.history])
