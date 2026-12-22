"""The app's link to modules/triage. No rule and no number lives here.

The queue is made from the stored findings of the last run, so it can never disagree with the findings a reviewer sees.
"""
from __future__ import annotations

import re
from typing import Optional

from modules.triage import TriageResult, create_local_ollama_adapters, load_verified_artifacts, run_triage
from modules.triage.adapter import event
from modules.triage.models import CaseContext, CaseFlag, SourceFile
from modules.triage.storage import save
from ui.contracts.schemas import Flag
from ui.db import repo
from ui.ingestion import store
from ui.services.engine import SUBTYPE

RULE_OF = {theirs: ours for ours, theirs in SUBTYPE.items()}
SCORE = re.compile(r"^score (\d\.\d\d)")
BAND = {"high": 90, "medium": 70, "low": 40}  # only for findings stored without their score


def support(flag: Flag) -> int:
    found = next((m for line in flag.confidence.basis if (m := SCORE.match(line))), None)
    return round(float(found.group(1)) * 100) if found else BAND[flag.confidence.band]


def context_for(case_id: str, integrity: Optional[dict[str, tuple[str, str]]] = None) -> Optional[CaseContext]:
    """integrity: {evidence_id: ("verified" | "failed" | "unchecked", when)}, as ui.screens.components.integrity gives it."""
    run = repo.latest_run(case_id)
    if run is None:
        return None
    states = integrity or {}
    unread = {f["evidence_id"]: f["error"] for f in run.failures or [] if f.get("evidence_id")}
    files = tuple(SourceFile(evidence_id=e.evidence_id, file=e.original_filename, sha256=e.sha256, problem=unread.get(e.evidence_id),
                             intact={"verified": True, "failed": False}.get(states.get(e.evidence_id, ("", ""))[0]))
                  for e in repo.list_evidence(case_id, role="evidence"))
    flags = tuple(CaseFlag(flag_id=f.flag_id, rule=RULE_OF[f.subtype], reason=f.reason.inferred, not_shown=f.reason.unverified,
                           event_ids=tuple(f.event_ids), support=support(f)) for f in repo.load_flags(case_id))
    return CaseContext(case_id=case_id, files=files, events=tuple(event(e) for e in repo.load_events(case_id)), flags=flags)


def triage(
    case_id: str,
    integrity: Optional[dict[str, tuple[str, str]]] = None,
    *,
    hybrid: bool = False,
) -> Optional[tuple[CaseContext, TriageResult]]:
    """Run triage on the last stored run. Defaults to ``rule_only`` (no LLM calls)."""
    context = context_for(case_id, integrity)
    if context is None:
        return None
    if not hybrid:
        return context, run_triage(context)
    try:
        obs_llm, drv_llm, budget = create_local_ollama_adapters()
        return context, run_triage(context, observer_llm=obs_llm, driver_llm=drv_llm, llm_budget=budget)
    except Exception:
        return context, run_triage(context)


def write_files(context: CaseContext, result: TriageResult) -> None:
    """observations.json, triage_queue.json and triage_audit.json, beside the case's other exports."""
    save(result, context, store.case_root(context.case_id) / "processed")


def load_saved_artifacts(case_id: str) -> dict[str, dict]:
    """Load saved triage artifacts only if ``case_id`` and ``run_id`` match across all files."""
    return load_verified_artifacts(store.case_root(case_id) / "processed")
