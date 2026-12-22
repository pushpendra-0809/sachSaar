"""The review screen: one case, its timeline, and each flag's two records side by side for a person to decide."""
from __future__ import annotations

import html
from pathlib import Path

import streamlit as st

from modules.flags import run_case
from ui.decisions import flag_key, latest, record

ROOT = Path(__file__).resolve().parent.parent
CASES = ROOT / "data" / "synthetic_cases"
NAMES = {"location": "Location conflict", "amount": "Amount mismatch", "upi_id": "UPI ID mismatch",
         "otp_then_debit": "OTP shared, then a debit", "missing_timestamp": "Missing timestamp",
         "repeated_sms": "Possible duplicate SMS", "sender_id": "Unknown bank sender ID",
         "asleep_but_active": "Statement against activity", "call_time": "Call time conflict",
         "file_dates": "File date conflict"}
e = html.escape


def case_folders() -> list[Path]:
    return sorted(p.parent for p in CASES.glob("*/case_notes.json"))


@st.cache_data(show_spinner="Reading the case and checking the rules…")
def analyse(folder: str):
    return run_case(Path(folder))


def where(r) -> str:
    if r.line:
        return f"line {r.line}"
    if r.row:
        return f"row {r.row}"
    if r.audio_start is not None:
        return f"{r.audio_start:.1f} s to {(r.audio_end or r.audio_start):.1f} s"
    return r.segment or "position not given"


def when(r) -> str:
    if not r.time_ist:
        return '<span class="ss-warn">No readable time</span>' + (f" (written “{e(r.original_time)}”)" if r.original_time else "")
    text = f"{r.time_ist[:16].replace('T', ' ')} IST, written “{e(r.original_time)}”"
    if r.time_status and r.time_status != "exact":
        text += f' <span class="ss-warn">time {e(r.time_status)}</span>'
    return text


def record_html(r) -> str:
    return (f'<div class="ss-rec"><div class="what">{e(r.what)}</div><div class="val">{e(r.value)}</div>'
            f'<div class="src">{e(r.file)}, {e(where(r))}</div><div class="txt">“{e(r.source_text)}”</div>'
            f'<div class="time">{when(r)}</div></div>')


def show_flag(case_id: str, f, decided: dict, reviewer: str) -> None:
    key = flag_key(case_id, f.subtype, f.event_ids)
    d = decided.get(key)
    status = d["decision"] if d else "open"
    label = {"open": "Open, not reviewed", "accepted": "Accepted", "rejected": "Rejected"}[status]
    with st.container(border=True):
        st.markdown(f"**{e(NAMES.get(f.subtype, f.subtype))}** · {e(f.flag_id)} · "
                    f'<span class="ss-status {status}">{label}</span>', unsafe_allow_html=True)
        if f.record_b is not None:
            gap = f"<small>{e(f.time_gap.text)} apart</small>" if f.time_gap else ""
            sign, said = ("then", "followed by") if f.type == "pattern" else ("≠", "does not match")
            st.markdown(f'<div class="ss-versus">{record_html(f.record_a)}<div class="ss-ne" aria-label="{said}">{sign}{gap}</div>'
                        f"{record_html(f.record_b)}</div>", unsafe_allow_html=True)
        else:
            st.markdown(record_html(f.record_a), unsafe_allow_html=True)
        st.markdown(f"{e(f.reason)}")
        st.markdown(f'<div class="ss-note"><b>Not shown by these records:</b> {e(f.not_shown)}</div>', unsafe_allow_html=True)
        with st.expander(f"Confidence {f.confidence:.2f}: how it was scored (not a probability)"):
            for s in f.confidence_steps:
                st.markdown(f"- {e(s.why)}: {s.points:+.2f}")
            st.caption(f"Found by {f.detected_by}" + (f", rule {f.rule_id} with settings {f.rule_settings}" if f.rule_id else ""))
        if d:
            st.caption(f"{d['decision'].capitalize()} by {d['reviewer']} at {d['time_utc']}" + (f": {d['note']}" if d["note"] else ""))
        note = st.text_input("Note (needed to reject)", key=f"note_{key}")
        a, b, _ = st.columns([1, 1, 3])
        for col, choice, text in ((a, "accepted", "Accept"), (b, "rejected", "Reject")):
            if col.button(text, key=f"{choice}_{key}"):
                try:
                    record(case_id, key, choice, reviewer, note)
                    st.rerun()
                except ValueError as err:
                    st.error(str(err).capitalize() + ".")


def main() -> None:
    st.set_page_config(page_title="SachSaar", page_icon="≠", layout="wide")
    st.html(f"<style>{(Path(__file__).parent / 'theme.css').read_text(encoding='utf-8')}</style>")
    folders = case_folders()
    if not folders:
        st.error(f"No cases found in {CASES.relative_to(ROOT)}. Each case folder needs a case_notes.json.")
        return
    with st.sidebar:
        st.markdown("### SachSaar")
        st.caption("Finds evidence records that don't match.")
        folder = st.selectbox("Case", folders, format_func=lambda p: p.name)
        reviewer = st.text_input("Reviewer name", key="reviewer")
        st.caption("Synthetic demonstration data only. Every finding is a lead for a person to check, not a fact.")
    result = analyse(str(folder))
    decided = latest(result.case_id)
    done = sum(1 for f in result.flags if flag_key(result.case_id, f.subtype, f.event_ids) in decided)
    st.title(result.case_id)
    st.markdown(f'<p class="ss-sub">{e(folder.name)}: records that disagree, for a person to check.</p>', unsafe_allow_html=True)
    st.markdown(f'<div class="ss-strip"><span><b>{len(result.flags)}</b>findings</span><span><b>{done} of {len(result.flags)}</b>reviewed</span>'
                f'<span><b>{len(result.timeline.timed)}</b>events with a time</span><span><b>{len(result.timeline.undated)}</b>without a time</span>'
                f'<span><b>{len(result.problems)}</b>files not used</span></div>', unsafe_allow_html=True)
    findings, timeline, other = st.tabs([f"Findings ({len(result.flags)})", f"Timeline ({len(result.timeline.timed)})",
                                         f"Undated and problems ({len(result.timeline.undated) + len(result.problems)})"])
    with findings:
        if not result.flags:
            st.info("No rule found records that disagree in this case. That is not proof that none do.")
        for f in result.flags:
            show_flag(result.case_id, f, decided, reviewer)
    with timeline:
        st.dataframe([{"Time (IST)": (ev.time_ist or "")[:19].replace("T", " "), "Time as written": ev.raw_time,
                       "Status": ev.time_status, "Kind": ev.source_kind, "Sender": ev.sender, "Text": ev.text,
                       "Source": f"{ev.source.file}, {where_src(ev.source)}"} for ev in result.timeline.timed],
                     hide_index=True, use_container_width=True)
    with other:
        st.subheader("Events without a readable time")
        st.dataframe([{"Written as": ev.raw_time or "(no time)", "Kind": ev.source_kind, "Text": ev.text,
                       "Source": f"{ev.source.file}, {where_src(ev.source)}"} for ev in result.timeline.undated],
                     hide_index=True, use_container_width=True)
        st.subheader("Files or records not used")
        for p in result.problems:
            st.markdown(f"- {e(p.get('file', ''))}: {e(p.get('error', ''))}")
        if not result.problems:
            st.caption("None.")


def where_src(s) -> str:
    if s.line:
        return f"line {s.line}"
    if s.row:
        return f"row {s.row}"
    if s.audio_start is not None:
        return f"{s.audio_start:.1f} s"
    return s.segment or ""
