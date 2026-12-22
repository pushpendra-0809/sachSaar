"""What should be checked first in this case?

    python -m modules.triage.run data/synthetic_cases/case_a --out data/processed/case_a
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from modules.flags import run_case
from modules.ingestion.hashing import compute_sha256
from modules.ingestion.inputs import InputError
from modules.triage import run_triage
from modules.triage.adapter import from_result
from modules.triage.models import SourceFile
from modules.triage.storage import save


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Put a case's findings in the order in which a person should check them.")
    ap.add_argument("case", type=Path, help="a folder of evidence files, or an events.json file")
    ap.add_argument("--notes", type=Path, help="case_notes.json, when the input is an events.json file")
    ap.add_argument("--out", type=Path, required=True, help="folder for observations.json, triage_queue.json and triage_audit.json")
    args = ap.parse_args(argv)
    try:
        if args.case.is_dir() and (args.out.resolve() == args.case.resolve() or args.case.resolve() in args.out.resolve().parents):
            raise InputError("--out is inside the evidence folder; choose another folder")
        done = run_case(args.case, args.notes)
        files = {}
        if args.case.is_dir():
            for e in done.events:
                p = args.case / e.source.file
                if e.source.evidence_id not in files and p.is_file():
                    files[e.source.evidence_id] = SourceFile(evidence_id=e.source.evidence_id, file=e.source.file, sha256=compute_sha256(p))
        context = from_result(done, files.values())
        result = run_triage(context)
        save(result, context, args.out)
    except (InputError, OSError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    seen = {o.observation_id: o for o in result.observations}
    print(f"{result.case_id}: {len(result.recommendations)} to check, {result.rechecks} looked at twice. Written to {args.out}")
    for r in result.recommendations:
        print(f"  {r.priority.value} {r.priority_score:5.1f}  {seen[r.observation_id].title}: {seen[r.observation_id].description}")
        print(f"            next: {r.recommended_action}")
    for w in result.warnings:
        print(f"  note: {w}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
