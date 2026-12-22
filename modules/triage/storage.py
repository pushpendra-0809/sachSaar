"""Writes the derived files. The pipeline's own files and the evidence are never opened for writing."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from modules.triage import policy
from modules.triage.models import CaseContext, TriageResult

FILES = ("observations.json", "triage_queue.json", "triage_audit.json")


def fingerprint(context: CaseContext) -> str:
    """Which input gave this queue? The same input always has the same fingerprint."""
    return hashlib.sha256(context.model_dump_json().encode()).hexdigest()


def save(result: TriageResult, context: CaseContext, out: Path) -> list[Path]:
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    data = result.model_dump(mode="json")
    head = {"schema_version": data["schema_version"], "case_id": data["case_id"], "ruleset": data["ruleset"]}
    parts = {
        "observations.json": {**head, "observations": data["observations"]},
        "triage_queue.json": {**head, "recommendations": data["recommendations"]},
        "triage_audit.json": {**head, "made_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "input_sha256": fingerprint(context),
                              "evidence": {f.evidence_id: {"file": f.file, "sha256": f.sha256, "intact": f.intact} for f in context.files},
                              "policy": policy.as_dict(), "language_model": None, "rechecks": data["rechecks"], "warnings": data["warnings"]}}
    written = []
    for name in FILES:
        tmp = out / f"{name}.part"
        tmp.write_text(json.dumps(parts[name], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, out / name)
        written.append(out / name)
    return written
