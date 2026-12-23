"""Investigation workspace: timeline, flags, the original source and review controls on one page."""
from __future__ import annotations

from datetime import datetime

import plotly.graph_objects as go_
import streamlit as st

from modules.timeline.time_normalizer import IST, ist_label
from ui.contracts.schemas import Event, Flag
from ui.db import repo
from ui.review.decisions import DecisionError, decide, review_states
from ui.screens.components import (EVENT_NAMES, KIND_NAMES, PALETTE, STATUS, badge, confidence_block, empty, esc, face_off,
                               finding_name, flag_badges, info, integrity, integrity_summary, lane_name, page_header, reason_block, show,
                               source_viewer, strip, table)
from ui.screens.state import choice, remember, require_case, reviewer
from ui.screens.timeline_view import day_groups, timeline_markup

# Validated for colour-vision deficiency on the dark chart surface (dataviz dark slots). Each kind also has its own marker shape and lane.
KIND_COLORS = {
    "chat": "#4C718D", "sms": "#946020", "email": "#367451", "audio": "#7A5A1A",
    "call_log": "#A33D3D", "file_meta": "#4A5A67",
    "pdf": "#6B4E71", "docx": "#2E5A88", "xml": "#5B6F4A", "sql": "#7B4B2A",
    "sqlite": "#3B6E6C", "zip": "#6C5B7B", "log": "#8C564B", "text": "#52606D", "json": "#3D7068",
}
KIND_SYMBOLS = {
    "chat": "circle", "sms": "square", "email": "diamond", "audio": "triangle-up",
    "call_log": "pentagon", "file_meta": "hexagon",
    "pdf": "square", "docx": "diamond", "xml": "triangle-down", "sql": "hexagon",
    "sqlite": "hexagon2", "zip": "star", "log": "circle", "text": "square", "json": "diamond",
}
CHART = dict(paper_bgcolor="#FFFFFF", plot_bgcolor="#FFFFFF",
             font=dict(family="IBM Plex Sans, Segoe UI, sans-serif", color="#4A5A67", size=11),
             hoverlabel=dict(bgcolor="#FFFFFF", bordercolor="#D5DDE3", font=dict(color="#1A232B", size=12)))


def render() -> None:
    case = require_case("Investigation")
    page_header("Investigation", case)
    run = repo.latest_run(case.case_id)
    if run is None:
        empty("This case has not been processed yet",
              "Open Evidence, add files, and press Process case. Findings and the timeline appear here.")
        return
    events = repo.load_events(case.case_id)
    flags = repo.load_flags(case.case_id)
    states = review_states(case.case_id, flags)
    by_id = {e.event_id: e for e in events}
    _overview(case.case_id, events, flags, states)
    details = _run_notes(run, case.processing_status)

    tab_flags, tab_timeline, tab_untimed = st.tabs(
        [f"Findings ({len(flags)})", f"Timeline ({sum(1 for e in events if e.time_utc)})",
         f"Untimed and needs review ({sum(1 for e in events if e.needs_review)})"])
    with tab_flags:
        _flags_tab(case.case_id, flags, states, by_id, events)
    with tab_timeline:
        _timeline_tab(case.case_id, events, flags)
    with tab_untimed:
        _review_list(case.case_id, events)
    timed = [e for e in events if e.time_utc]
    if timed:
        active_key = st.session_state.get("flag_key")
        active_flag = next((f for f in flags if f.flag_key == active_key), None)
        label = (
            f"Chronological Timeline — highlighting {active_flag.flag_id}"
            if active_flag is not None
            else "Chronological Timeline"
        )
        st.subheader(label)
        with st.container(border=True, key="bottom_timeline"):
            st.plotly_chart(
                timeline_figure(timed, flags, active_flag),
                width="stretch",
                key=f"tl_bottom_{case.case_id}",
                config={"displayModeBar": False},
            )
    info(details)


def _overview(case_id: str, events: list[Event], flags: list[Flag], states: dict) -> None:
    untimed = sum(1 for e in events if not e.time_utc)
    open_ = [f for f in flags if states[f.flag_key].status == "open"]
    low = sum(1 for f in open_ if f.needs_review)
    state, detail = integrity_summary(integrity(case_id))
    strip([("Events", len(events), f"{untimed} without a readable time" if untimed else "all placed in time"),
           ("Open findings", len(open_), f"{low} low confidence" if low else "waiting for a decision"),
           ("Reviewed", len(flags) - len(open_), f"of {len(flags)}"),
           ("Evidence integrity", state, detail)], slim=True)


def _run_notes(run, processing_status: str) -> str:
    """Show warnings now; return the routine run details for the foot of the page."""
    info_ = run.engine_info or {}
    parts = [f"Run {run.run_id}", f"claims found by {info_.get('extractor', '?')}"]
    for t in info_.get("transcripts", []):
        if t["kind"] == "reference_transcript":
            parts.append(f"{t['file']}: REFERENCE transcript (hand-written, not speech recognition)")
        else:
            parts.append(f"{t['file']}: {t['engine']} {t['model']}" + (", saved transcript" if t["cached"] else ", live"))
    if processing_status == "needs_processing":
        st.warning("Evidence or case details changed since this run. Re-process the case to update the findings.")
    for line in run.log or []:
        if line.startswith("WARNING"):
            st.warning("Date check: " + line.removeprefix("WARNING ") + " Its events are marked ambiguous.")
    if run.failures:
        st.warning("Some files could not be processed: " + "; ".join(f"{f['file']}: {f['error']}" for f in run.failures))
    return "; ".join(parts) + "."


# ------------------------------------------------------------------ findings
def _flags_tab(case_id: str, flags: list[Flag], states: dict, by_id: dict[str, Event], events: list[Event]) -> None:
    if not flags:
        empty("No rule fired for this case", "That is a result too. Review the timeline by hand.")
        return
    left, right = st.columns([3, 8], gap="medium")
    with left:
        with st.popover("Filter findings", width="stretch"):
            status_f = st.multiselect("Status", list(STATUS), format_func=STATUS.get)
            band_f = st.multiselect("Confidence band", ["high", "medium", "low"])
            type_f = st.multiselect("Finding", sorted({finding_name(f) for f in flags}))
        shown = [f for f in flags if (not status_f or states[f.flag_key].status in status_f)
                 and (not band_f or f.confidence.band in band_f) and (not type_f or finding_name(f) in type_f)]
        shown.sort(key=lambda f: states[f.flag_key].status != "open")  # undecided first, otherwise in rule order
        if not shown:
            empty("No findings match these filters", "Clear a filter to see more.")
            return
        waiting = [f for f in flags if states[f.flag_key].status == "open"]
        info((f"{len(shown)} of {len(flags)} shown. " if len(shown) < len(flags) else "")
             + (f"{len(waiting)} waiting for your decision, listed first." if waiting else "All findings reviewed."))
        keys = [f.flag_key for f in shown]
        current = st.session_state.get("flag_key")
        with st.container(key="findings"):
            chosen = st.radio("Findings", keys, **choice("pick_finding", keys, current, remember("flag_key")),
                              format_func={f.flag_key: f"{f.flag_id}  {finding_name(f)}" for f in shown}.get,
                              captions=[STATUS[states[f.flag_key].status] + f", {f.confidence.band} band"
                                        + (", ! needs review" if f.needs_review and states[f.flag_key].status == "open" else "")
                                        for f in shown],
                              label_visibility="collapsed", width="stretch")
        st.session_state["flag_key"] = chosen
    flag = next(f for f in shown if f.flag_key == chosen)
    state = states[flag.flag_key]
    with right:
        show(f"<div class='ss-title'><span>{esc(flag.flag_id)}</span>{esc(finding_name(flag))}</div>"
             + flag_badges(flag, state.status))
        if state.edited_reason:
            show("<div class='ss-human'><div class='ss-layer human'>Investigator's corrected finding</div>"
                 f"{esc(state.edited_reason)}</div>")
        reason_block(flag, face_off(flag, by_id))
        confidence_block(flag)
        st.subheader("Evidence behind this finding")
        cols = st.columns(min(2, len(flag.event_ids)), gap="medium")
        for i, eid in enumerate(flag.event_ids):
            with cols[i % len(cols)]:
                source_viewer(case_id, by_id.get(eid), key=f"{flag.flag_key}_{eid}", events=events, context=3)
        _review_controls(case_id, flag, state, [f for f in waiting if f.flag_key != flag.flag_key])


def _review_controls(case_id: str, flag: Flag, state, waiting: list[Flag]) -> None:
    st.subheader("Your decision")
    with st.container(border=True, key="decision"):
        show("<div class='ss-layer human'>Investigator <i>(nothing is accepted automatically)</i></div>")
        st.caption(f"Deciding as {reviewer()} (change in Settings). Decisions are added to a log that cannot be edited; "
                   "the system finding above is never overwritten.")
        note = st.text_input("Note (required to reject)", key=f"note_{flag.flag_key}")
        edit = st.text_area("Corrected finding (for Save edit)", value=state.edited_reason or "",
                            key=f"edit_{flag.flag_key}", height=70)
        action = None
        with st.container(horizontal=True):
            if st.button("Accept", key=f"acc_{flag.flag_key}", type="primary"):
                action = ("accepted", None)
            if st.button("Reject", key=f"rej_{flag.flag_key}"):
                action = ("rejected", None)
            if st.button("Save edit", key=f"ed_{flag.flag_key}"):
                action = ("edited", edit)
            if state.status != "open" and waiting and st.button(f"Next open finding: {waiting[0].flag_id}", type="tertiary"):
                st.session_state["flag_key"] = waiting[0].flag_key
                st.rerun()
        if action:
            try:
                decide(case_id, flag, reviewer(), action[0], note, action[1])
            except DecisionError as err:
                st.error(str(err))
            else:
                st.session_state["flag_key"] = flag.flag_key
                st.toast(f"{flag.flag_id} {action[0]}. Added to the decision log.")
                st.rerun()
    if state.history:
        st.caption("History of this finding")
        table(["Time (UTC)", "Reviewer", "From", "To", "Note", "Corrected finding"],
              [[f"<span class='ss-mono'>{esc(d.time_utc)}</span>", esc(d.reviewer), badge(STATUS.get(d.previous_status, d.previous_status), d.previous_status),
                badge(STATUS.get(d.new_status, d.new_status), d.new_status), esc(d.note or ""), esc(d.edited_reason or "")] for d in state.history])


# ------------------------------------------------------------------ timeline
def newest_pick(state, slot: str, chart_id, table_id):
    """Chart and table selections both persist across reruns; return only the one that just changed."""
    old_chart, old_table = state.get(f"pick_{slot}", (None, None))
    state[f"pick_{slot}"] = (chart_id, table_id)
    if chart_id and chart_id != old_chart:
        return chart_id
    if table_id and table_id != old_table:
        return table_id
    return None


def _ist(e: Event) -> datetime:
    return datetime.fromisoformat(e.time_utc).astimezone(IST).replace(tzinfo=None)


def timeline_figure(shown: list[Event], flags: list[Flag], traced: Flag | None) -> go_.Figure:
    """One lane per file. A line joins the records that one finding connects."""
    by_id = {e.event_id: e for e in shown}
    in_flag: dict[str, list[str]] = {}
    for f in flags:
        for eid in f.event_ids:
            in_flag.setdefault(eid, []).append(f.flag_id)
    focus = set(traced.event_ids) if traced else None
    fig = go_.Figure()
    xs, ys = [], []
    for f in [traced] if traced else flags:
        pts = sorted((by_id[i] for i in f.event_ids if i in by_id), key=lambda e: e.time_utc)
        if len(pts) > 1:
            xs += [_ist(e) for e in pts] + [None]
            ys += [e.source.file for e in pts] + [None]
    fig.add_trace(go_.Scatter(x=xs, y=ys, mode="lines", name="Records one finding connects", hoverinfo="skip",
                              line=dict(color="#A33D3D", width=2.2 if traced else 1.4, dash="dot"), connectgaps=False))
    for kind in KIND_NAMES:
        pts = [e for e in shown if e.source_kind == kind]
        if not pts:
            continue
        linked = [e.event_id in (focus if focus is not None else in_flag) for e in pts]
        fig.add_trace(go_.Scatter(
            x=[_ist(e) for e in pts], y=[e.source.file for e in pts], mode="markers", name=KIND_NAMES[kind],
            marker=dict(size=[12 if k else 7 for k in linked], color=KIND_COLORS[kind],
                        symbol=[KIND_SYMBOLS[kind] + ("-open" if e.needs_review else "") for e in pts],
                        opacity=[1 if k else (.28 if focus else .78) for k in linked],
                        line=dict(width=[2 if e.needs_review else 1.2 for e in pts],
                                  color=[KIND_COLORS[kind] if e.needs_review else "#FFFFFF" for e in pts])),
            selected=dict(marker=dict(size=15, opacity=1)), unselected=dict(marker=dict(opacity=.55)),
            customdata=[e.event_id for e in pts],
            hovertext=[f"<b>{ist_label(e.time_ist)}</b><br>{EVENT_NAMES.get(e.type, e.type)}, {esc(e.sender)}<br>"
                       f"{esc(e.text[:90])}" + (f"<br>In {', '.join(in_flag[e.event_id])}" if e.event_id in in_flag else "")
                       + ("<br>Needs review" if e.needs_review else "") for e in pts], hoverinfo="text"))
    order = list(KIND_NAMES)
    lanes = sorted({(order.index(e.source_kind), e.source.file) for e in shown}, reverse=True)
    # Subtle alternating forensic lane bands for instant horizontal scanning
    shapes = [
        dict(type="rect", xref="paper", yref="y", x0=0, x1=1, y0=i - 0.45, y1=i + 0.45,
             fillcolor="#EEF2F5", opacity=0.45, line=dict(width=0), layer="below")
        for i in range(len(lanes)) if i % 2 == 0
    ]
    fig.update_layout(
        height=130 + 38 * len(lanes),
        margin=dict(l=12, r=16, t=46, b=28),
        clickmode="event+select",
        shapes=shapes,
        legend=dict(
            orientation="h", yref="container", y=0.98, yanchor="top", x=0,
            font=dict(size=11, color="#1A232B"),
            bgcolor="rgba(255,255,255,0.9)",
        ),
        paper_bgcolor="#FFFFFF",
        plot_bgcolor="#FFFFFF",
        font=dict(family="IBM Plex Sans, Segoe UI, sans-serif", color="#1A232B", size=11),
        hoverlabel=dict(bgcolor="#FFFFFF", bordercolor="#4C718D", font=dict(color="#1A232B", size=12)),
    )
    days = (max(map(_ist, shown)) - min(map(_ist, shown))).days
    fig.update_xaxes(
        title=None, showgrid=True, gridcolor="#DCE3E8", gridwidth=1,
        zeroline=False, showline=True, linecolor="#B9C6D0", ticks="outside", ticklen=4,
        tickfont=dict(family="IBM Plex Mono, Cascadia Mono, Consolas, monospace", size=10, color="#344553"),
        tickformat="%d %b %Y" if days > 7 else "%H:%M\n%d %b",
    )
    fig.update_yaxes(
        title=None, showgrid=True, gridcolor="#E5EBEF", gridwidth=1,
        showline=True, linecolor="#B9C6D0",
        tickfont=dict(family="IBM Plex Mono, Cascadia Mono, Consolas, monospace", size=10, color="#1A232B"),
        categoryorder="array", categoryarray=[f for _, f in lanes],
        tickvals=[f for _, f in lanes], ticktext=[lane_name(f) for _, f in lanes],
    )
    return fig


def _timeline_tab(case_id: str, events: list[Event], flags: list[Flag]) -> None:
    timed = [e for e in events if e.time_utc]
    if not timed:
        empty("No event has a readable time", "Items without a time are in the next tab.")
        return
    kinds = sorted({e.source_kind for e in timed})
    by_key = {f.flag_key: f for f in flags}
    c0, c1, c2, c3 = st.columns([3, 3, 3, 3])
    trace = c0.selectbox("Trace a finding", [None, *by_key], key=f"trace_{case_id}",
                         format_func=lambda k: f"{by_key[k].flag_id} {finding_name(by_key[k])}" if k else "All findings")
    kind_f = c1.multiselect("Source", kinds, placeholder="All sources", format_func=KIND_NAMES.get)
    query = c2.text_input("Search text or sender")
    days = sorted({_ist(e).date() for e in timed})
    day_range = c3.select_slider("Dates (IST)", options=days, value=(days[0], days[-1]),
                                 format_func=lambda d: d.strftime("%d %b")) if len(days) > 1 else (days[0], days[0])
    flagged: dict[str, list[str]] = {}
    for f in flags:
        for eid in f.event_ids:
            flagged.setdefault(eid, []).append(f.flag_id)
    c4, c5 = st.columns([3, 9], vertical_alignment="bottom")
    types = sorted({e.type for e in timed}, key=lambda t: EVENT_NAMES.get(t, t))
    type_f = c4.multiselect("Event type", types, placeholder="All types", format_func=lambda t: EVENT_NAMES.get(t, t))
    only_flagged = c5.checkbox("Only events in a finding")

    def keep(e: Event) -> bool:
        return ((not kind_f or e.source_kind in kind_f) and (not type_f or e.type in type_f) and day_range[0] <= _ist(e).date() <= day_range[1]
                and (not query or query.lower() in (e.text + " " + e.sender).lower())
                and (not only_flagged or e.event_id in flagged))

    shown = [e for e in timed if keep(e)]
    if not shown:
        empty("No timed events match the selected filters", "Widen the dates or clear the search.")
        return
    info(f"{len(shown)} of {len(timed)} timed events, in IST. Every mark is a record in the evidence. Lines are SachSaar's "
         "interpretation: they join the records one finding connects. Larger marks are in a finding; hollow marks need review.")
    sel = st.plotly_chart(timeline_figure(shown, flags, by_key.get(trace)), width="stretch", on_select="rerun",
                          selection_mode="points", key=f"tl_{case_id}", config={"displayModeBar": False})
    chart_id = None
    if sel and sel.selection and sel.selection.points:
        chart_id = sel.selection.points[0].get("customdata")
        chart_id = chart_id[0] if isinstance(chart_id, (list, tuple)) and chart_id else chart_id
    opened = st.container()
    st.subheader("Events by day")
    info("Open an event to see its source, the time as written, what was extracted and the records a finding connects "
         "it to. Click its mark on the chart to open the original record above.")
    states = review_states(case_id, flags)
    show(timeline_markup(day_groups(shown), flags, states, {e.event_id: e for e in events}))
    newest = newest_pick(st.session_state, case_id, chart_id, None)
    if newest:
        st.session_state["event_id"] = newest
    eid = st.session_state.get("event_id")
    by_id = {e.event_id: e for e in events}
    with opened:
        if eid in by_id:
            st.subheader("Selected event")
            source_viewer(case_id, by_id[eid], key=f"tl_{eid}", events=events)
        else:
            info("Click a mark on the chart to open its original record here.")


REVIEW_PAGE_SIZE = 25


def _paginate_review(items: list[Event], key: str) -> list[Event]:
    if len(items) <= REVIEW_PAGE_SIZE:
        return items
    pages = (len(items) + REVIEW_PAGE_SIZE - 1) // REVIEW_PAGE_SIZE
    page = st.number_input(f"Page (1–{pages}, {REVIEW_PAGE_SIZE} per page)", min_value=1, max_value=pages,
                           value=1, step=1, key=key)
    start = (int(page) - 1) * REVIEW_PAGE_SIZE
    end = min(len(items), start + REVIEW_PAGE_SIZE)
    info(f"Showing {start + 1}–{end} of {len(items)} items.")
    return items[start:end]


def _review_list(case_id: str, events: list[Event]) -> None:
    untimed = [e for e in events if not e.time_utc]
    other = [e for e in events if e.needs_review and e.time_utc]
    st.subheader(f"No readable time ({len(untimed)})")
    info("These items are never given a guessed time, so they are not on the timeline.")
    for e in _paginate_review(untimed, f"ut_page_{case_id}"):
        with st.expander(f"{e.source.label()}: {e.text[:80]}"):
            source_viewer(case_id, e, key=f"ut_{e.event_id}", events=events)
    st.subheader(f"Needs review ({len(other)})")
    info("Uncertain audio, or a time zone or date order that is assumed or ambiguous.")
    for e in _paginate_review(other, f"nr_page_{case_id}"):
        why = (e.asr.uncertain_reason if e.asr and e.asr.uncertain else
               e.meta.get("review_note") or f"time is {e.time_status.replace('_', ' ')}")
        with st.expander(f"{e.source.label()}: {why}"):
            source_viewer(case_id, e, key=f"nr_{e.event_id}", events=events)
