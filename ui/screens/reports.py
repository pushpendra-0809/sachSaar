"""Choose, preview and export the reviewed summary as PDF and JSON."""
from __future__ import annotations

from pathlib import Path

import streamlit as st

from ui.contracts.schemas import FINDING_NAMES
from ui.ingestion import store
from ui.review import report
from ui.screens.components import STATUS, badge, empty, esc, info, page_header, show, table
from ui.screens.state import require_case, reviewer

GROUPS = [("Reviewed by an investigator", ("accepted", "edited")), ("Not yet reviewed", ("open",)),
          ("Rejected by an investigator", ("rejected",))]


def render() -> None:
    case = require_case("Reports")
    page_header("Reports", case)
    if case.processing_status not in ("ok", "partial"):
        st.warning(report.STALE_NOTE)
    data = report.build_report(case.case_id, reviewer())
    if data["processing"] is None:
        empty("Nothing to report yet", "Process the case on the Evidence page first.")
        return
    left, right = st.columns([2, 5], gap="large")
    with left:
        _export(case.case_id, data["summary"])
    with right:
        _preview(data)
    _exports(case.case_id)


def _export(case_id: str, s: dict) -> None:
    st.subheader("PDF summary")
    info("For reading and printing. Findings no one has reviewed are kept in their own section and labelled.")
    timeline = st.checkbox("Include the full timeline", value=True)
    only = st.checkbox("Reviewed findings only", value=False,
                       help="The PDF states how many findings were left out.")
    if s["unresolved"]:
        info(f"{s['unresolved']} of {s['flags']} findings are not reviewed yet.")
    if st.button("Generate PDF report", type="primary"):
        try:
            with st.spinner("Re-checking hashes and writing the PDF..."):
                path = report.write_pdf(case_id, reviewer(), include_timeline=timeline, reviewed_only=only)
        except Exception as err:
            st.error(f"PDF could not be generated ({err.__class__.__name__}). The JSON report still works.")
        else:
            st.success(f"Ready: {path.name}")
            st.download_button("Download this PDF", path.read_bytes(), file_name=path.name, mime="application/pdf", key="new_pdf")
    st.subheader("JSON record")
    info("The complete record for archiving or other tools: every event, finding, decision and hash, always in full.")
    if st.button("Generate JSON report"):
        try:
            path = report.write_json(case_id, reviewer())
            data = path.read_bytes()
        except Exception as err:  # disk full, folder not writable: say so, never "Ready"
            st.error(f"The JSON report could not be written ({err.__class__.__name__}: {err}). Nothing was saved.")
        else:
            st.success(f"Ready: {path.name}")
            st.download_button("Download this JSON", data, file_name=path.name, mime="application/json", key="new_json")


def _preview(data: dict) -> None:
    st.subheader("What the report will say")
    for title, statuses in GROUPS:
        items = [f for f in data["flags"] if f["status"] in statuses]
        if not items:
            continue
        show(f"<div class='ss-layer {'interp' if statuses == ('open',) else 'human'} tight'>{esc(title)} ({len(items)})"
             + (" <i>(labelled as unconfirmed system findings)</i>" if statuses == ("open",) else "") + "</div>")
        table(["Finding", "Text", "Sources"], [[
            f"<span class='nw'>{esc(f['flag_id'])}</span><br>{badge(STATUS[f['status']], f['status'])}",
            f"<b>{esc(FINDING_NAMES.get(f['subtype'], f['subtype']))}</b><br>{esc(f['edited_finding'] or f['reason']['inferred'])}",
            "<br>".join(f"<span class='ss-path'>{esc(x['label']).replace('_', '_<wbr>')}</span>" for x in f["sources"])] for f in items])
    if not data["flags"]:
        empty("No findings", "The report will say that no rule fired.")
    bad = [e for e in data["evidence"] if not e["integrity_ok_at_export"]]
    info(f"Also included: hashes of {len(data['evidence'])} files ("
         + (f"{len(bad)} FAILED the check" if bad else "all verified just now") + f"), {len(data['decisions'])} decisions, "
         f"{len(data['timeline'])} events, the method and its limits.")


def _exports(case_id: str) -> None:
    exports = sorted(store.exports_dir(case_id).glob("*"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not exports:
        return
    st.subheader("Earlier exports")
    for p in exports[:20]:
        mime = "application/pdf" if p.suffix == ".pdf" else "application/json"
        st.download_button(f"Download {p.name}", Path(p).read_bytes(), file_name=p.name, mime=mime, key=f"dl_{p.name}",
                           type="tertiary")
