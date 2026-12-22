"""Loads the bundled SYNTHETIC cases through the normal upload and processing path."""
from __future__ import annotations

import json
from pathlib import Path

from ui.config import get_settings
from ui.db import repo
from ui.services import case_service, processing_service

DEMO_CASES = {"case_a": "DEMO_A", "case_b": "DEMO_B", "case_c": "DEMO_C", "case_d": "DEMO_D"}
SKIP = {"ground_truth.json"}


def bundled_cases() -> list[Path]:
    root = get_settings().synthetic_dir
    return sorted(p for p in root.iterdir() if (p / "case_notes.json").exists()) if root.exists() else []


def load_case(folder: Path, actor: str, case_id: str | None = None, extractor: str = "regex"):
    notes = json.loads((folder / "case_notes.json").read_text(encoding="utf-8"))
    case_id = case_id or DEMO_CASES.get(folder.name)
    if case_id and any(c.case_id == case_id for c in repo.list_cases()):
        return case_id, None
    case = case_service.create_case(
        title=f"{notes.get('title', folder.name)}", actor=actor, synthetic=True, case_id=case_id,
        description=f"SYNTHETIC demonstration case loaded from data/synthetic_cases/{folder.name}. No real people or data.")
    results = [case_service.upload(case.case_id, "case_notes.json",
                                   (folder / "case_notes.json").read_bytes(), actor)]
    for f in sorted(folder.iterdir()):
        if f.is_file() and f.name not in SKIP and f.name != "case_notes.json":
            results.append(case_service.upload(case.case_id, f.name, f.read_bytes(), actor))
    run = processing_service.process_case(case.case_id, actor, extractor)
    return case.case_id, (results, run)


def load_all(actor: str, extractor: str = "regex") -> list[tuple[str, tuple | None]]:
    """[(case_id, outcome)] for every bundled case; outcome is None when the case was already loaded."""
    return [load_case(folder, actor, extractor=extractor) for folder in bundled_cases()]


def describe(case_id: str, outcome) -> tuple[str, str]:
    """('loaded' | 'present' | 'problems', one line) from what actually happened, never a blanket "ready"."""
    if outcome is None:
        return "present", f"{case_id}: already loaded, left unchanged."
    uploads, run = outcome
    refused = [f"{u.filename} ({u.message})" for u in uploads if not u.ok]
    failed = [f"{f['file']} ({f['error']})" for f in run.failures]
    line = (f"{case_id}: {len(uploads) - len(refused)} of {len(uploads)} files stored, run {run.run_id} {run.status}, "
            f"{len(run.events)} events, {len(run.flags)} findings.")
    if refused or failed or run.status != "ok":
        return "problems", line + "".join(f" Refused: {r}." for r in refused) + "".join(f" Failed: {f}." for f in failed)
    return "loaded", line
