"""Run one case and write timeline.json and flags.json.

    python -m modules.flags.run data/synthetic_cases/case_a --out data/processed/case_a
    python -m modules.flags.run events.json --notes case_notes.json --out data/processed/my_case

Exit code: 0 everything was used; 1 files were written, but something could not be read or checked (it is listed);
2 the input cannot be used, nothing was written.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from modules.flags import run_case
from modules.ingestion.inputs import InputError


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Merge a case into one timeline and flag records that disagree.")
    ap.add_argument("case", type=Path, help="a folder of evidence files, or an events.json file")
    ap.add_argument("--notes", type=Path, help="case_notes.json, when the input is an events.json file")
    ap.add_argument("--out", type=Path, required=True, help="folder for timeline.json and flags.json")
    ap.add_argument("--default-tz", help="zone for sources that state none (they are marked assumed), e.g. Asia/Kolkata")
    ap.add_argument("--llm", action="store_true", help="also ask the configured language model (off by default)")
    args = ap.parse_args(argv)
    try:
        inside = args.case.resolve() if args.case.is_dir() else None
        if inside and (args.out.resolve() == inside or inside in args.out.resolve().parents):
            raise InputError("--out is inside the evidence folder; choose another folder")
        if any((args.out / n).resolve() in {p.resolve() for p in (args.case, args.notes) if p} for n in ("timeline.json", "flags.json")):
            raise InputError("--out would overwrite an input file; choose another folder")
        r = run_case(args.case, args.notes, args.default_tz, args.llm)
        r.write(args.out)
    except (InputError, OSError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    print(f"{r.case_id}: {len(r.timeline.timed)} events on the timeline, {len(r.timeline.undated)} undated, {len(r.flags)} flags. "
          f"Written to {args.out}")
    for f in r.flags:
        print(f"  {f.flag_id}  {f.confidence:.2f}  {f.reason}")
    for line in r.timeline.warnings + r.notes:
        print(f"  note: {line}")
    for p in r.problems:
        print(f"  PROBLEM {p['file']}: {p['error']}")
    return 1 if r.problems else 0


if __name__ == "__main__":
    sys.exit(main())
