"""Dashboard: counts computed from the database, never hard-coded."""
from __future__ import annotations

import streamlit as st

from ui.db import repo
from ui.review import audit
from ui.review.decisions import review_states
from ui.screens.activity import activity_markup
from ui.screens.components import (CASE_STATUS, PROCESSING, STATUS, badge, empty, esc, face_facts, face_off, finding_name, integrity,
                               integrity_summary, page_header, show, strip)
from ui.screens.state import go, set_case, visible_cases


def render() -> None:
    cases = visible_cases()
    if not cases:
        page_header("Start with a case", sub="SachSaar compares the records in it and shows where they disagree.")
        _how_it_works()
        empty("No cases yet", "Create one on the Cases page, or load the synthetic demo cases from Settings.")
        if st.button("Open Settings to load the demo cases", type="primary"):
            go("Settings")
        return
    listed = {case.case_id for case in cases}
    c = repo.dashboard_counts(listed)
    n = c["open_flags"]
    page_header("Dashboard", sub="Evidence records that don't match. Every finding needs a person to check it.")
    checks = {}
    for case in cases:
        checks.update(integrity(case.case_id))
    state, detail = integrity_summary(checks)
    synthetic = sum(1 for case in cases if case.synthetic and case.status != "archived")
    strip([("findings to review", n, "", "amber" if n else ""),
           ("reviewed", f"{c['reviewed_flags']} of {c['flags']}", "", "green" if c["reviewed_flags"] else ""),
           ("files verified" if state == "Verified" else "files", detail.split(" files")[0] if state == "Verified" else state, "",
            "red" if "failed" in state else ""),
           ("events", c["events"], ""),
           ("synthetic cases", synthetic, "")])
    if c["processing_failures"]:
        st.warning(f"{c['processing_failures']} file(s) could not be processed in the latest runs. Open the case to see which.")

    rows, disagree = [], []
    for case in cases:
        flags = repo.load_flags(case.case_id)
        states = review_states(case.case_id, flags)
        events = repo.load_events(case.case_id)
        by_id = {e.event_id: e for e in events}
        found = [(case, f, face, by_id) for f in flags if states[f.flag_key].status == "open" and (face := face_off(f, by_id))]
        if case.status != "archived":
            disagree += found
        rows.append({"Case": case.case_id, "Title": case.title, "Status": CASE_STATUS.get(case.status, case.status),
                     "Processing": PROCESSING.get(case.processing_status, (case.processing_status, ""))[0],
                     "Synthetic": "Yes" if case.synthetic else "No",
                     "Evidence": len(repo.list_evidence(case.case_id, role="evidence")), "Events": len(events),
                     "Findings": len(flags), "Open": sum(s.status == "open" for s in states.values()),
                     "Reviewed": sum(s.status != "open" for s in states.values())})
    _disagreements(disagree)
    st.subheader("Cases")
    with st.container(key="case_rows"):
        for r in rows:
            with st.container(key=f"crow_{r['Case']}"):
                info_, act = st.columns([10, 2], vertical_alignment="center")
                info_.html(f"<div class='ss-crow'><span class='id'>{esc(r['Case'])}</span>"
                           f"<span class='ttl'><b>{esc(r['Title'])}</b><small>{esc(r['Status'])} · {esc(r['Processing'])}"
                           f"{' · synthetic' if r['Synthetic'] == 'Yes' else ''}</small></span>"
                           f"<span class='nums'><span><b>{r['Evidence']}</b>files</span><span><b>{r['Events']}</b>events</span>"
                           f"<span class='{'warn' if r['Open'] else ''}'><b>{r['Open']}</b>to review</span>"
                           f"<span class='{'ok' if r['Reviewed'] else ''}'><b>{r['Reviewed']}</b>reviewed</span></span></div>")
                if act.button("Open", key=f"case_open_{r['Case']}", width="stretch", help=f"Open {r['Case']} in Investigation"):
                    set_case(r["Case"])
                    go("Investigation")
    st.subheader("Recent activity")
    show(activity_markup([a for a in audit.history(limit=200) if a["case_id"] is None or a["case_id"] in listed][:12]))


STRENGTH = {"amount_mismatch": 0, "identifier_mismatch": 1, "claim_vs_evidence_location": 2, "time_conflict": 3, "claim_vs_activity": 4}
BAND = {"high": 0, "medium": 1, "low": 2}


def _disagreements(found: list) -> None:
    """The strongest open contradiction in full, then the rest as a list. All are system findings for a person to check."""
    if not found:
        return
    found = sorted(found, key=lambda x: (BAND.get(x[1].confidence.band, 3), STRENGTH.get(x[1].subtype, 9), x[0].case_id))
    case, flag, face, by_id = found[0]
    st.subheader("Strongest mismatch")
    with st.container(key="hero"):
        refs = [by_id[i] for i in flag.event_ids if i in by_id]
        show(f"<div class='ss-hero-k'><b>{esc(finding_name(flag))}</b>{esc(case.title)} · {esc(case.case_id)} {esc(flag.flag_id)}</div>"
             + face_facts(face)
             + f"<div class='ss-fc-src'>Sources: {' and '.join(esc(r.source.label()) for r in refs)}</div>"
             + f"<div class='ss-review-note'>{badge(STATUS['open'] + ', not reviewed', 'open')}"
               f"{badge(flag.confidence.band.capitalize() + ' confidence', flag.confidence.band)}"
               "A system finding. A person must check both originals before relying on it.</div>")
        if st.button("Open the sources and review", key=f"dash_{flag.flag_key}"):
            _open(case, flag)
    rest = found[1:12]
    if rest:
        total = len(found) - 1
        st.subheader(f"More findings ({total if len(rest) == total else f'{len(rest)} of {total}'})")
        with st.container(key="more_rows"):
            for case, flag, face, _ in rest:
                with st.container(key=f"mrow_{flag.flag_key}"):
                    text, act = st.columns([10, 2], vertical_alignment="center")
                    text.html(f"<div class='ss-mrow'><span class='kind'><b>{esc(finding_name(flag))}</b><small>{esc(case.case_id)} · "
                              f"{esc(flag.confidence.band)} confidence</small></span><span class='vals'>{'Heard on the call: ' if face.heard else ''}{esc(face.stated)}<i>≠</i>{esc(face.found)}</span>"
                              f"<span class='id'>{esc(face.gap)}</span></div>")
                    if act.button("Review", key=f"dash_{flag.flag_key}", width="stretch", help=f"Open {flag.flag_id} in {case.case_id}"):
                        _open(case, flag)


def _open(case, flag) -> None:
    set_case(case.case_id)
    st.session_state["flag_key"] = flag.flag_key
    go("Investigation")


def _how_it_works() -> None:
    show("<div class='ss-steps'>"
         "<div class='ss-step'><span class='num'>Step 1</span><b>Preserve</b><span>Originals are stored read-only and fingerprinted with SHA-256.</span></div>"
         "<div class='ss-step'><span class='num'>Step 2</span><b>Connect</b><span>Chats, SMS, e-mail, calls and files go on one timeline, in one time zone.</span></div>"
         "<div class='ss-step'><span class='num'>Step 3</span><b>Explain</b><span>Fixed rules point out records that contradict each other, with the exact line or second.</span></div>"
         "<div class='ss-step'><span class='num'>Step 4</span><b>Verify</b><span>An investigator opens the original and accepts, rejects or corrects each finding.</span></div></div>")
