"""Source viewer page: open any event's original by ID or search, or browse a stored file."""
from __future__ import annotations

from pathlib import Path

import streamlit as st

from ui.db import repo
from ui.ingestion import store
from ui.ingestion.common import read_text
from ui.ingestion.csv_parser import table_text
from ui.review.decisions import review_states
from ui.screens.components import (KIND_NAMES, STATUS, empty, esc, finding_name, info, page_header, show, source_viewer)
from ui.screens.state import choice, go, remember, require_case

CONTEXT = {"Nearby": 6, "Wider": 20, "Whole file": 100_000}


def render() -> None:
    case = require_case("Source viewer")
    page_header("Source viewer", case)
    events = repo.load_events(case.case_id)
    tab_event, tab_file = st.tabs(["Find a record", "Stored originals"])
    with tab_event:
        if events:
            _find(case.case_id, events)
        else:
            empty("No events yet", "Process the case on the Evidence page. Stored files are in the next tab.")
    with tab_file:
        _browse(case.case_id)


def _find(case_id: str, events) -> None:
    """Split screen: find and step through records on the left, the stored original on the right."""
    nav, view = st.columns([4, 7], gap="large")
    with nav, st.container(key="sv_nav"):
        query = st.text_input("Find an event by ID, text or sender", key="sv_query", placeholder="For example: otp, 5k, Mumbai")
        ctx = st.segmented_control("Show around it", list(CONTEXT), default="Nearby", key="sv_context") or "Nearby"
        hits = [e for e in events if not query or query.lower() in f"{e.event_id} {e.text} {e.sender}".lower()][:200]
        if not hits:
            empty("No event matches", "Search looks at the event ID, the text and the sender.")
            return
        labels = {e.event_id: f"{e.event_id} · {e.source.label()} · {e.text[:60]}" for e in hits}
        opts = list(labels)
        cur = st.session_state.get("event_id")
        eid = st.selectbox("Event", opts, **choice("pick_event", opts, cur, remember("event_id")), format_func=lambda k: labels.get(k, k))
        st.session_state["event_id"] = eid
        i = opts.index(eid)
        with st.container(horizontal=True, vertical_alignment="center"):
            if st.button("Previous", disabled=i == 0):
                st.session_state["event_id"] = opts[i - 1]
                st.rerun()
            if st.button("Next", disabled=i == len(opts) - 1):
                st.session_state["event_id"] = opts[i + 1]
                st.rerun()
            info(f"Match {i + 1} of {len(opts)}" if query else f"Event {i + 1} of {len(opts)}, in time order")
        _linked(case_id, eid)
    event = next(e for e in hits if e.event_id == eid)
    with view:
        source_viewer(case_id, event, key=f"sv_{eid}", events=events, context=CONTEXT[ctx])


def _linked(case_id: str, eid: str) -> None:
    flags = [f for f in repo.load_flags(case_id) if eid in f.event_ids]
    states = review_states(case_id, flags)
    for f in flags:
        st_ = states[f.flag_key]
        show(f"<div class='ss-interp' style='grid-template-columns:1fr'><div><div class='ss-layer interp'>Used in "
             f"{esc(f.flag_id)}, {esc(finding_name(f))} <i>({esc(STATUS[st_.status])})</i></div>"
             f"<p>{esc(st_.edited_reason or f.reason.inferred)}</p></div></div>")
        if st.button(f"Open {f.flag_id}", key=f"open_{f.flag_key}"):
            st.session_state["flag_key"] = f.flag_key
            go("Investigation")


def _browse(case_id: str) -> None:
    evidence = repo.list_evidence(case_id)
    if not evidence:
        empty("No stored files", "Add evidence on the Evidence page.")
        return
    names = {e.evidence_id: f"{e.evidence_id} · {e.original_filename}" for e in evidence}
    pick = st.selectbox("File", list(names), format_func=names.get)
    ev = next(e for e in evidence if e.evidence_id == pick)
    path = Path(ev.stored_path)
    ok = store.verify(path, ev.sha256)
    (st.success if ok else st.error)(f"SHA-256 {ev.sha256} " + ("matches the upload, checked now." if ok else "DOES NOT MATCH."))
    if not ok:
        return
    info(f"{KIND_NAMES.get(ev.source_meta.get('kind', ''), 'Case notes')}, {ev.size_bytes:,} bytes, shown exactly as stored.")
    if ev.detected_type in ("wav", "mp3"):
        st.audio(path.read_bytes(), format="audio/wav" if ev.detected_type == "wav" else "audio/mpeg")
    elif ev.detected_type in ("xlsx", "xls"):
        st.code(table_text(path)[:50_000], language=None, line_numbers=True)
    elif ev.detected_type == "pdf":
        from modules.ingestion.readers.pdf_file import pdf_preview

        prev = pdf_preview(path, start_page=1, max_pages=10)
        if prev["metadata"]:
            st.caption("PDF metadata: " + " | ".join(f"{k}: {v}" for k, v in prev["metadata"].items()))
        page_num = 1
        if prev["total_pages"] > 10:
            page_num = int(st.number_input("Start page", min_value=1, max_value=prev["total_pages"], value=1, step=1, key=f"pdf_pg_{ev.evidence_id}"))
            prev = pdf_preview(path, start_page=page_num, max_pages=10)
        for p in prev["pages"]:
            with st.expander(f"Page {p['page']} of {prev['total_pages']}", expanded=p["page"] == page_num):
                st.code(p["text"][:20_000], language=None)
    elif ev.detected_type == "docx":
        from modules.ingestion.readers.docx_file import docx_preview

        prev = docx_preview(path)
        if prev["metadata"]:
            st.caption("DOCX metadata: " + " | ".join(f"{k}: {v}" for k, v in prev["metadata"].items()))
        st.caption(f"{prev['total_paragraphs']} paragraph(s), {prev['total_tables']} table(s)")
        body = "\n\n".join(f"[{p['index']}] ({p['style']}) {p['text']}" if p["style"] else f"[{p['index']}] {p['text']}" for p in prev["paragraphs"])
        st.code(body[:30_000], language=None)
        for tbl in prev["tables"]:
            with st.expander(f"Table {tbl['table']} ({tbl['total_rows']} rows)"):
                st.dataframe(tbl["rows"], use_container_width=True)
    elif ev.detected_type in ("sqlite", "sqlite3", "db"):
        from modules.ingestion.readers.sqlite_file import sqlite_preview

        prev = sqlite_preview(path, limit=50)
        table_names = [t["table"] for t in prev["tables"]]
        if not table_names:
            info("No user tables found in this SQLite database.")
        else:
            st.caption("Tables (read-only): " + ", ".join(f"{t['table']} ({t['rows']:,} rows)" for t in prev["tables"]))
            chosen = st.selectbox("Inspect table", table_names, key=f"sq_tbl_{ev.evidence_id}")
            t_info = next(t for t in prev["tables"] if t["table"] == chosen)
            pages = max(1, (t_info["rows"] + 49) // 50)
            pg = int(st.number_input("Page (50 rows/page)", min_value=1, max_value=pages, value=1, step=1, key=f"sq_pg_{ev.evidence_id}")) if pages > 1 else 1
            view = sqlite_preview(path, table=chosen, limit=50, offset=(pg - 1) * 50)
            st.caption("Schema: " + ", ".join(t_info["columns"]))
            st.dataframe(
                [dict(zip(view["headers"], r)) for r in view["rows"]],
                use_container_width=True,
            )
    elif ev.detected_type == "zip":
        from modules.ingestion.readers.zip_file import zip_preview

        prev = zip_preview(path)
        st.caption(f"{prev['total_members']} member(s), {prev['total_uncompressed_bytes']:,} bytes uncompressed, {prev['encrypted_count']} encrypted")
        st.dataframe(prev["members"], use_container_width=True)
    elif ev.detected_type == "xml":
        from modules.ingestion.readers.xml_file import xml_preview

        prev = xml_preview(path)
        st.caption(f"Root <{prev['root_tag']}> · children: {prev['child_tag_counts']}" + (" (preview truncated)" if prev["truncated"] else ""))
        st.code(prev["text"], language="xml", line_numbers=True)
    elif ev.detected_type == "sql":
        from modules.ingestion.readers.sql_file import sql_preview

        prev = sql_preview(path)
        st.caption(f"Read-only static SQL preview · tables: {list(prev['tables'])} · INSERT rows: {prev['insert_counts']}")
        st.code(prev["text"], language="sql", line_numbers=True)
    elif ev.detected_type == "json":
        from modules.ingestion.readers.json_file import json_preview

        prev = json_preview(path)
        st.caption(f"JSON {prev['top_type']} ({prev['item_count']} top-level item(s))" + (" (preview truncated)" if prev["truncated"] else ""))
        st.code(prev["text"], language="json", line_numbers=True)
    else:
        txt = read_text(path)
        if len(txt) > 50_000:
            st.caption(f"Showing first 50,000 of {len(txt):,} characters.")
        st.code(txt[:50_000], language=None, line_numbers=True)
