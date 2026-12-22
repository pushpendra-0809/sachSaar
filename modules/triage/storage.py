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


def _assert_not_originals_dir(out: Path) -> None:
    parts = [p.lower() for p in out.resolve().parts]
    for i in range(len(parts) - 1):
        if parts[i] == "data" and parts[i + 1] == "originals":
            raise ValueError(f"refusing to write triage artifacts inside original evidence directory: {out}")


def save(result: TriageResult, context: CaseContext, out: Path) -> list[Path]:
    """Write ``observations.json``, ``triage_queue.json`` and ``triage_audit.json``.

    Note: sequential ``os.replace()`` calls across multiple files are NOT
    transactional; callers reading saved artifacts must use
    ``load_verified_artifacts()`` to reject mismatched or incomplete sets.
    """
    out = Path(out)
    _assert_not_originals_dir(out)
    if result.case_id != context.case_id:
        raise ValueError(f"mismatched case_id: result={result.case_id!r}, context={context.case_id!r}")
    out.mkdir(parents=True, exist_ok=True)
    data = result.model_dump(mode="json")
    head = {
        "schema_version": data["schema_version"],
        "ruleset_version": data["ruleset"],
        "run_id": data["run_id"],
        "case_id": data["case_id"],
        "ruleset": data["ruleset"],
        "execution_mode": data["execution_mode"],
    }
    llm_info = (
        {"provider": data["llm_provider"], "model": data["llm_model"], "calls_used": data["llm_calls_used"],
         "calls_limit": data["llm_calls_limit"], "fallback_used": data["llm_fallback_used"]}
        if data["execution_mode"] == "hybrid"
        else None
    )
    parts = {
        "observations.json": {**head, "observations": data["observations"]},
        "triage_queue.json": {**head, "recommendations": data["recommendations"]},
        "triage_audit.json": {
            **head,
            "made_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "input_sha256": fingerprint(context),
            "input_artifact_hashes": data["input_artifact_hashes"],
            "evidence": {f.evidence_id: {"file": f.file, "sha256": f.sha256, "intact": f.intact} for f in context.files},
            "policy": policy.as_dict(),
            "language_model": llm_info,
            "unavailable_metadata": data["unavailable_metadata"],
            "llm_notes": data["llm_notes"],
            "rechecks": data["rechecks"],
            "warnings": data["warnings"],
        },
    }
    staged: list[tuple[Path, Path]] = []
    try:
        for name in FILES:
            tmp = out / f"{name}.part"
            with tmp.open("w", encoding="utf-8") as handle:
                handle.write(json.dumps(parts[name], indent=2, ensure_ascii=False) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            staged.append((tmp, out / name))
        written: list[Path] = []
        for tmp, dest in staged:
            os.replace(tmp, dest)
            written.append(dest)
        return written
    except Exception:
        for tmp, _ in staged:
            if tmp.exists():
                tmp.unlink()
        raise


def load_verified_artifacts(out: Path) -> dict[str, dict]:
    """Load and verify ``case_id``, ``run_id`` and ``execution_mode`` across all three triage files."""
    out = Path(out)
    loaded: dict[str, dict] = {}
    for name in FILES:
        path = out / name
        if not path.is_file():
            raise ValueError(f"incomplete triage artifacts: missing {name}")
        loaded[name] = json.loads(path.read_text(encoding="utf-8"))
    case_ids = {d.get("case_id") for d in loaded.values()}
    run_ids = {d.get("run_id") for d in loaded.values()}
    modes = {d.get("execution_mode") for d in loaded.values()}
    if len(case_ids) != 1 or None in case_ids:
        raise ValueError(f"mismatched case_id across triage artifacts: {case_ids}")
    if len(run_ids) != 1 or None in run_ids:
        raise ValueError(f"mismatched run_id across triage artifacts: {run_ids}")
    if len(modes) != 1 or None in modes:
        raise ValueError(f"mismatched execution_mode across triage artifacts: {modes}")
    return loaded
