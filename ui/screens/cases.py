"""Create, open, update, archive and delete cases."""
from __future__ import annotations

import json

import pandas as pd
import streamlit as st

from ui.demo import is_demo
from ui.contracts.schemas import CaseSettings
from ui.db import repo
from ui.services import case_service
from ui.screens.components import CASE_STATUS, PROCESSING, case_banner, empty, esc, info, page_header, table, when
from ui.screens.state import current_case_id, go, reviewer, set_case, visible_cases


def render() -> None:
    page_header("Cases", sub="Create, open, update and archive cases")
    if not is_demo():
        with st.expander("Create a new case", expanded=not repo.list_cases()):
            with st.form("new_case", clear_on_submit=True):
                c_id, c_title = st.columns([1, 2])
                custom_id = c_id.text_input("Case ID / name (optional)", placeholder="Auto-generated if blank")
                title = c_title.text_input("Case title")
                desc = st.text_area("Description", height=80)
                synthetic = st.checkbox("This case uses synthetic demonstration data", value=True)
                if st.form_submit_button("Create case", type="primary"):
                    try:
                        case_id_arg = custom_id.strip() or None
                        row = case_service.create_case(title, desc, reviewer(), synthetic, case_id=case_id_arg)
                    except case_service.CaseError as err:
                        st.error(str(err))
                    else:
                        set_case(row.case_id)
                        st.success(f"Created {row.case_id}. Add evidence next.")
                        go("Evidence")

    cases = visible_cases()
    if not cases:
        empty("No cases yet", "Create one above, or load the synthetic demo cases from Settings.")
        return
    frame = pd.DataFrame([{"Case": c.case_id, "Title": c.title, "Status": CASE_STATUS.get(c.status, c.status),
                           "Processing": PROCESSING.get(c.processing_status, (c.processing_status, ""))[0],
                           "Synthetic": "Yes" if c.synthetic else "No", "Created": when(c.created_at),
                           "By": c.created_by} for c in cases])
    table(list(frame.columns), [[esc(v) for v in row] for row in frame.itertuples(index=False)])
    st.subheader("Open or update a case")
    ids = [c.case_id for c in cases]
    current = current_case_id()
    c0, c3 = st.columns([2, 1])
    chosen = c0.selectbox("Case", ids, index=ids.index(current) if current in ids else 0)
    case = repo.get_case(chosen)
    with st.container(horizontal=True):
        if st.button("Open in Investigation", type="primary"):
            set_case(chosen)
            go("Investigation")
        if st.button("Manage evidence"):
            set_case(chosen)
            go("Evidence")
    case_banner(case)
    status = c3.selectbox("Status", case_service.CASE_STATUSES, format_func=CASE_STATUS.get,
                          index=case_service.CASE_STATUSES.index(case.status), key=f"status_{chosen}", disabled=is_demo())
    if status != case.status:
        case_service.set_status(chosen, status, reviewer())
        st.toast(f"{chosen} is now {CASE_STATUS[status].lower()}.")
        st.rerun()

    st.subheader("Case details used by the rules")
    info("Usually filled from an uploaded case_notes.json. Changes take effect at the next processing run.")
    s = case_service.case_settings(chosen)
    with st.form(f"settings_{chosen}"):
        holder = st.text_input("Account holder (whose claims are checked)", s.account_holder)
        c_last, c_home = st.columns(2)
        last4 = c_last.text_input("Account last 4 digits", s.account_last4)
        home_city = c_home.text_input("Home city (optional, resolves 'ghar pe hoon')", s.home_city)
        headers = st.text_input("Known bank SMS sender IDs (comma separated)", ", ".join(s.known_bank_sender_headers))
        words = st.text_input("Bank keywords (comma separated)", ", ".join(s.bank_keywords))
        contacts = st.text_area("Contacts (JSON: name to number)", json.dumps(s.contacts, ensure_ascii=False))
        if st.form_submit_button("Save case details", disabled=is_demo()):
            try:
                new = CaseSettings(account_holder=holder.strip(), account_last4=last4.strip(),
                                   home_city=home_city.strip(),
                                   known_bank_sender_headers=[h.strip() for h in headers.split(",") if h.strip()],
                                   bank_keywords=[w.strip() for w in words.split(",") if w.strip()],
                                   contacts=json.loads(contacts or "{}"))
            except (json.JSONDecodeError, ValueError) as err:
                st.error(f"Contacts must be JSON like {{\"Name\": \"+91...\"}} ({err.__class__.__name__}).")
            else:
                case_service.update_settings(chosen, new, reviewer())
                repo.update_case(chosen, processing_status="needs_processing")
                st.success("Saved. Re-process the case to apply.")

    if not is_demo():
        with st.expander("Delete this case permanently"):
            st.warning("Deleting removes the stored originals, events, flags and decisions for this case. It cannot be "
                       "undone. A deletion record with the evidence hashes and the audit log entries are kept. "
                       "Prefer archiving.")
            with st.form(f"delete_{chosen}"):
                confirm = st.text_input(f"Type {chosen} to confirm")
                reason = st.text_input("Reason")
                if st.form_submit_button("Delete permanently"):
                    try:
                        case_service.delete_case(chosen, reviewer(), confirm, reason)
                    except case_service.CaseError as err:
                        st.error(str(err))
                    else:
                        set_case(None)
                        st.success(f"{chosen} deleted.")
                        st.rerun()
