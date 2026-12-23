"""Upload evidence, inspect hashes and provenance, set source details, process the case."""
from __future__ import annotations

import streamlit as st

from ui.demo import is_demo
from ui.config import get_settings
from ui.contracts.schemas import SourceMeta
from ui.db import repo
from ui.services import case_service, processing_service
from ui.screens.components import (INTEGRITY, KIND_NAMES, badge, empty, esc, info, integrity, page_header, table, when)
from ui.screens.state import go, require_case, reviewer

ZONES = ["Asia/Kolkata", "UTC", "Asia/Dubai", "Asia/Singapore", "Europe/London", "America/New_York"]
KINDS = [
    "chat", "sms", "email", "audio", "call_log", "file_meta",
    "pdf", "docx", "xml", "sql", "sqlite", "zip", "log", "text", "json",
]
STATE_STYLE = {"verified": "verified", "failed": "failed", "unchecked": "unchecked"}


def render() -> None:
    case = require_case("Evidence")
    page_header("Evidence", case)
    _add(case)
    evidence = repo.list_evidence(case.case_id)
    if not evidence:
        empty("No evidence yet", "Add files above. Each one is checked, stored read-only and fingerprinted with SHA-256.")
        return
    _ledger(case.case_id, evidence)
    items = [e for e in evidence if e.role == "evidence"]
    if not items:
        info("Case notes saved. Upload evidence files above to process this case.")
        return
    _process(case)
    _details(case.case_id, items)


def _add(case) -> None:
    if is_demo():
        st.info("Uploads are turned off in the public demo. It holds synthetic cases only.")
        return
    label = (
        "Add evidence (.txt, .log, .csv/.xlsx/.xls, .eml, .json, .xml, .sql, .sqlite/.sqlite3/.db, "
        f".zip, .pdf, .docx, .wav, .mp3) or case_notes.json. Up to {get_settings().max_upload_mb} MB each."
    )
    tab_files, tab_folder = st.tabs(["Upload files", "Upload folder"])
    with tab_files:
        files = st.file_uploader(label, accept_multiple_files=True, key=f"up_{case.case_id}")
        if files and st.button("Store and hash these files", type="primary", key=f"btn_files_{case.case_id}"):
            _store_uploaded(case, files)
    with tab_folder:
        folder_files = st.file_uploader(
            "Select an evidence folder to add all supported files inside it at once.",
            accept_multiple_files="directory",
            key=f"up_dir_{case.case_id}",
        )
        if folder_files and st.button("Store and hash this folder", type="primary", key=f"btn_dir_{case.case_id}"):
            _store_uploaded(case, folder_files, is_folder=True)


IGNORED_SUBDIRS = {"ground_truth", "supplemental"}
IGNORED_FILES = {"ground_truth.json", "sha256_manifest.json"}


def _is_non_evidence_path(name: str) -> bool:
    parts = [p.lower() for p in name.replace("\\", "/").split("/") if p]
    if any(p in IGNORED_SUBDIRS for p in parts[:-1]):
        return True
    return bool(parts and parts[-1] in IGNORED_FILES)


def _store_uploaded(case, files, is_folder: bool = False) -> None:
    skipped = []
    selected = []
    for f in files:
        if is_folder and _is_non_evidence_path(f.name):
            skipped.append(f.name)
        else:
            selected.append(f)
    if skipped:
        st.info(f"Skipped {len(skipped)} non-evidence file(s) from ground_truth/ or supplemental/.")
    if not selected:
        st.warning("No ingestible evidence files found in the selected folder.")
        return
    notes_first = sorted(selected, key=lambda f: 0 if f.name.lower().endswith(".json") else 1)
    with st.spinner("Checking, storing and hashing..."):
        results = [case_service.upload(case.case_id, f.name, f.getvalue(), reviewer()) for f in notes_first]
    good = [r for r in results if r.ok]
    if good:
        st.success(f"{len(good)} file(s) stored read-only and hashed: {', '.join(r.filename for r in good)}")
    for r in results:
        if not r.ok:
            st.error(f"{r.filename}: {r.message}")


def _ledger(case_id: str, evidence) -> None:
    st.subheader("Evidence ledger")
    info("Each original gets a SHA-256 fingerprint on arrival. If one byte of the stored file changes, the fingerprint no "
         "longer matches, the file is refused at processing, and its findings cannot be traced to it.")
    force = False
    if st.button("Verify all hashes now"):
        results = case_service.verify_integrity(case_id, reviewer())
        bad = [r for r in results if not r["intact"]]
        force = True
        (st.error(f"{len(bad)} file(s) changed or missing: {', '.join(r['file'] for r in bad)}") if bad
         else st.success(f"All {len(results)} stored originals match their SHA-256."))
    states = integrity(case_id, force=force)
    rows = []
    for e in evidence:
        state, checked = states[e.evidence_id]
        kind = KIND_NAMES.get(e.source_meta.get("kind", ""), "Case notes" if e.role == "case_notes" else "Unknown")
        zone = e.source_meta.get("timezone", "")
        confirmed = {True: "confirmed", False: "! assumed, not confirmed"}.get(e.source_meta.get("timezone_confirmed"), "")
        prov = e.provenance or {}
        parent_note = ""
        if prov.get("archive_parent_evidence_id"):
            parent_note = (
                f"<div class='ss-info'>From {esc(prov['archive_parent_evidence_id'])} "
                f"({esc(prov.get('archive_parent_filename', 'archive'))} :: {esc(prov.get('archive_member_path', ''))})</div>"
            )
        elif prov.get("archive_members"):
            parent_note = f"<div class='ss-info'>Archive container ({len(prov['archive_members'])} extracted)</div>"
        rows.append([
            badge(INTEGRITY[state], STATE_STYLE[state]) + (f"<div class='ss-info nw'>{esc(checked)}</div>" if checked else ""),
            f"{esc(e.original_filename)}{parent_note}<div class='ss-mono'>{esc(e.sha256)}</div>",
            f"{esc(kind)}<div class='ss-info'>.{esc(e.detected_type)}, {e.size_bytes:,} bytes</div>",
            f"{esc(zone) or '–'}<div class='ss-info'>{esc(confirmed)}</div>",
            f"<span class='nw'>{esc(when(e.uploaded_at))}</span><div class='ss-info'>by {esc(e.uploaded_by)}</div>",
            f"<span class='nw'>{esc(e.evidence_id)}</span>"])
    table(["Integrity", "Original file and SHA-256", "Type", "Device time zone", "Received", "ID"], rows)


def _process(case) -> None:
    st.subheader("Process")
    settings = get_settings()
    llm_allowed = settings.llm_configured and (case.synthetic or (settings.llm_is_local and settings.llm_on_device))
    c1, c2 = st.columns([1, 3], vertical_alignment="bottom")
    extractor = c1.selectbox("Claim extractor", ["regex"] + (["llm"] if llm_allowed else []),
                             help="regex works offline and scored higher in our evaluation. llm needs SACHSAAR_LLM_* in .env.")
    c2.caption("Audio: " + (f"live {settings.asr_engine} {settings.asr_model} on this computer." if settings.asr_live else
                            "saved transcripts, or the labelled reference transcript for bundled synthetic audio. "
                            "Set SACHSAAR_ASR_LIVE=true in .env to transcribe new recordings."))
    run = repo.latest_run(case.case_id, successful_only=False)
    with st.container(horizontal=True):  # the next step sits beside the action that enables it
        process = st.button("Process case", type="primary")
        if run and run.status in ("ok", "partial") and st.button("Open the investigation workspace"):
            go("Investigation")
    if process:
        with st.spinner("Checking hashes, reading files, finding claims and comparing records..."):
            result = processing_service.process_case(case.case_id, reviewer(), extractor)
        st.session_state[f"processed_{case.case_id}"] = (result, extractor)
        st.rerun()  # so the page header shows the new state
    done = st.session_state.pop(f"processed_{case.case_id}", None)
    if done is not None:
        result, asked = done
        fell_back = result.extractor != asked
        (st.success if result.status == "ok" and not fell_back else st.warning)(
            f"Run {result.run_id}: {result.status}. {len(result.events)} events, {len(result.flags)} flags, "
            f"claims found by {result.extractor}.")
        if fell_back:
            why = next((line for line in result.log if "fell back" in line), "")
            st.warning(f"The {asked} extractor was not used. {why}")
        for f in result.failures:
            st.error(f"{f['file']}: {f['error']}")
    if run:
        with st.expander(f"Last run log (run {run.run_id}, {run.status})"):
            st.code("\n".join(run.log or []), language=None)


def _details(case_id: str, items) -> None:
    st.subheader("Source details")
    info("SachSaar never assumes a time zone silently. Unconfirmed zones are marked as assumed and lower the confidence "
         "of any finding that uses them.")
    names = {e.evidence_id: f"{e.evidence_id}  {e.original_filename}" for e in items}
    pick = st.selectbox("File", list(names), format_func=names.get)
    ev = next(e for e in items if e.evidence_id == pick)
    meta = SourceMeta.model_validate(ev.source_meta or {"kind": "chat"})
    with st.form(f"meta_{pick}"):
        c1, c2, c3 = st.columns(3, vertical_alignment="bottom")
        kind = c1.selectbox("Kind", KINDS, index=KINDS.index(meta.kind), format_func=KIND_NAMES.get)
        zones = ZONES if meta.timezone in ZONES else [meta.timezone, *ZONES]
        tz = c2.selectbox("Device time zone", zones, index=zones.index(meta.timezone))
        confirmed = c3.checkbox("Time zone is confirmed", help="From the case notes or the device itself.", value=meta.timezone_confirmed)
        c4, c5, c6 = st.columns(3)
        order = c4.selectbox("Date order in this export", ["DMY", "MDY"], index=["DMY", "MDY"].index(meta.date_order),
                             help="Phones set to US format write the month first.")
        start = c5.text_input("Recording start (audio only, DD-MM-YYYY HH:MM:SS)", meta.recording_start or "")
        device = c6.text_input("Device", meta.device)
        if st.form_submit_button("Save source details"):
            case_service.set_source_meta(case_id, pick, SourceMeta(
                kind=kind, timezone=tz, timezone_confirmed=confirmed, date_order=order,
                recording_start=start.strip() or None, device=device, speakers=meta.speakers), reviewer())
            st.success("Saved. Re-process to apply.")
    with st.expander("Provenance record: how this file arrived and was stored"):
        p = ev.provenance or {}
        prov_rows = [
            ["Name as uploaded", esc(p.get("original_filename_as_uploaded", ""))],
            ["SHA-256 of the bytes received", f"<span class='mono'>{esc(p.get('received_sha256', ''))}</span>"],
            ["SHA-256 of the stored copy", f"<span class='mono'>{esc(p.get('stored_sha256', ''))}</span>"],
            ["Stored copy matched the upload", "Yes" if p.get("copy_matches_upload") else "Not recorded"],
            ["Stored read-only", "Yes" if p.get("stored_read_only") else "No"],
            ["Stored as", f"{esc(p.get('stored_as', ''))}, {esc(p.get('stored_at_utc', ''))}"],
        ]
        if p.get("archive_parent_evidence_id"):
            prov_rows.append(["Parent archive", f"{esc(p['archive_parent_evidence_id'])} ({esc(p.get('archive_parent_filename', ''))})"])
            prov_rows.append(["Parent archive SHA-256", f"<span class='mono'>{esc(p.get('archive_parent_sha256', ''))}</span>"])
            prov_rows.append(["Path inside archive", esc(p.get("archive_member_path", ""))])
        if p.get("archive_members"):
            prov_rows.append(["Extracted archive members", f"{len(p['archive_members'])} item(s)"])
        if p.get("archive_skipped"):
            prov_rows.append(["Skipped archive members", f"{len(p['archive_skipped'])} item(s)"])
        table(["Step", "Recorded value"], prov_rows)
