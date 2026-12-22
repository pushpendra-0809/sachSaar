"""Measure the engine on one split: flags against the answer keys, statement-reading against the labelled items.

    python -m modules.flags.data_loop.measure dev|val|test|original

The final test split is refused unless --final is given, and it is meant to be run once, at the end.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from modules.flags.claims import add_claims
from modules.flags.evaluate import evaluate
from modules.timeline.models import Event, SourceRef

ROOT = Path(__file__).resolve().parents[3]
CASES = ROOT / "data" / "processed" / "data_loop" / "cases"
ITEMS = ROOT / "data" / "processed" / "open_data" / "labelled_300.jsonl"


def flags(split: str) -> dict:
    folder = ROOT / "data" / "synthetic_cases" if split == "original" else CASES / split
    res = evaluate(folder)
    t = res["total"]
    per_type: dict[str, Counter] = {}
    for r in res["cases"]:
        truth = json.loads((folder / r["case"] / "ground_truth.json").read_text(encoding="utf-8"))
        missed = {m["id"] for m in r["missed_list"]}
        for p in truth["planted"]:
            per_type.setdefault(p["type"], Counter())["planted"] += 1
            per_type[p["type"]]["correct"] += p["id"] not in missed
        for f in r["false_alarm_list"]:
            per_type.setdefault(f["type"], Counter())["false_alarms"] += 1
    errors = [("missed " + m["type"], r["case"], m["cause"]) for r in res["cases"] for m in r["missed_list"]]
    errors += [("false alarm " + f["type"], r["case"], f["cause"]) for r in res["cases"] for f in r["false_alarm_list"]]
    errors += [("trap failed", r["case"], x) for r in res["cases"] for x in r["traps_failed"]]
    return {"planted": t["planted"], "correct": t["correct"], "false_alarms": t["false_alarms"], "missed": t["missed"],
            "traps": t["traps"], "traps_failed": len(t["traps_failed"]),
            "precision": round(t["correct"] / max(t["correct"] + t["false_alarms"], 1), 3),
            "recall": round(t["correct"] / max(t["planted"], 1), 3),
            "per_type": {k: dict(v) for k, v in sorted(per_type.items())}, "errors": errors}


def reading(split: str) -> dict:
    """How many labelled amounts, UPI IDs, places and OTP mentions the engine's statement reader finds."""
    items = [json.loads(line) for line in ITEMS.read_text(encoding="utf-8").splitlines()]
    items = [it for it in items if split == "all" or it["split"] == split]
    score = Counter()
    for it in items:
        e = Event(event_id=it["item_id"], case_id="OD", source=SourceRef(evidence_id="OD", file="item", line=1),
                  source_kind="chat", type="message", sender="Holder", text=it["text"])
        add_claims([e])
        got = {k: [c.value for c in e.claims if c.kind == k] for k in ("amount_sent", "upi_id", "location", "otp_shared")}
        L = it["labels"]
        for key, kind, want in (("amount", "amount_sent", {float(a["rupees"]) for a in L["amounts"]}),
                                ("upi", "upi_id", {u.lower() for u in L["upi_ids"]}),
                                ("place", "location", {p.lower() for p in L["places"]})):
            have = {float(v) if kind == "amount_sent" else str(v).lower() for v in got[kind]}
            score[f"{key}_labelled"] += len(want)
            score[f"{key}_found"] += len(want & have)
            score[f"{key}_extra"] += len(have - want)
        score["otp_labelled"] += L["otp"]
        score["otp_found"] += bool(L["otp"] and got["otp_shared"])
    return dict(score)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("split", choices=["dev", "val", "test", "original"])
    ap.add_argument("--final", action="store_true", help="required to measure the locked final test split")
    ap.add_argument("--errors", type=int, default=0, help="print this many errors")
    a = ap.parse_args(argv)
    if a.split == "test" and not a.final:
        print("The final test split is locked. Run it once at the end with --final.")
        return 2
    out = flags(a.split)
    if a.split != "original":
        out["reading"] = reading(a.split)
    errors = out.pop("errors")
    print(json.dumps(out, indent=1))
    causes = Counter(kind for kind, _, _ in errors)
    print("errors by kind:", dict(causes.most_common()))
    for kind, case, cause in errors[: a.errors]:
        print(f"- {kind} | {case} | {cause[:230]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
