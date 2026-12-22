"""Score the engine against the answer keys: correct flags, false alarms, missed flags, precision and recall.

    python -m modules.flags.evaluate                every case in data/synthetic_cases/
    python -m modules.flags.evaluate --cases my_cases another folder of cases, each with a ground_truth.json

Everything is counted from a fresh run on the raw files. The engine never reads ground_truth.json; only this
script does. Writes data/processed/evaluation/evaluation.md and evaluation.json (copy the .md to docs/evaluation.md).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional

from modules.flags import Result, run_case
from modules.flags.flags import Flag, span
from modules.timeline.models import Event
from modules.flags.rules import HOME, SETTINGS
from modules.timeline.time_normalizer import instant, ist_label

ROOT = Path(__file__).resolve().parents[2]
# Name in the answer key -> (this engine's subtype, the kind of statement the rule needs to find in the first record)
KEY = {"claim_vs_evidence_location": ("location", "location"), "amount_mismatch": ("amount", "amount_sent"),
       "identifier_mismatch": ("upi_id", "upi_id"), "otp_then_debit": ("otp_then_debit", "otp_shared"),
       "missing_timestamp": ("missing_timestamp", None), "possible_duplicate": ("repeated_sms", None),
       "sender_header_mismatch": ("sender_id", None), "claim_vs_activity": ("asleep_but_active", "asleep_or_away"),
       "time_conflict": ("call_time", "call_time"), "metadata_mismatch": ("file_dates", None)}
WINDOW_MIN = {"location": SETTINGS["R1_location"]["window_min"], "amount": SETTINGS["R2_amount"]["before_min"],
              "upi_id": SETTINGS["R3_upi_id"]["lookback_min"], "otp_then_debit": SETTINGS["R4_otp_then_debit"]["window_min"]}


def segment_times(folder: Path) -> dict[tuple[str, int], tuple[float, float]]:
    """The answer key names call segments by number in the hand-written transcript; speech recognition cuts elsewhere."""
    out = {}
    for p in sorted((folder / "reference").glob("*.json")):
        ref = json.loads(p.read_text(encoding="utf-8"))
        for i, s in enumerate(ref["segments"], start=1):
            out[(ref["audio_file"], i)] = (float(s["start"]), float(s["end"]))
    return out


def at_source(events: list[Event], src: dict, spans: dict) -> list[Event]:
    """The events that the answer key's pointer refers to."""
    here = [e for e in events if e.source.file == src["file"]]
    if "line" in src or "row" in src:
        return [e for e in here if ("line" in src and e.source.line == src["line"]) or ("row" in src and e.source.row == src["row"])]
    if "segment" in src:
        start, end = spans[(src["file"], src["segment"])]
        overlap = lambda e: min(e.source.audio_end, end) - max(e.source.audio_start, start)
        return [e for e in here if overlap(e) > 0 and overlap(e) >= 0.5 * min(e.source.audio_end - e.source.audio_start, end - start)]
    return here


def where(src: dict) -> str:
    return src["file"] + "".join(f" {k} {src[k]}" for k in ("line", "row", "segment") if k in src)


def why_missed(planted: dict, r: Result, spans: dict) -> str:
    """What the run itself shows about a miss."""
    subtype, needs = KEY[planted["type"]]
    sides = [(s, at_source(r.events, s, spans)) for s in planted["sources"]]
    causes = [f"nothing was read at {where(s)}" for s, found in sides if not found]
    for s, found in sides:
        for e in found:
            if not e.time_utc:
                causes.append(f"{where(s)} has no readable time")
            elif e.time_status == "ambiguous":
                causes.append(f"{where(s)}, written \"{e.raw_time}\", was read as {ist_label(e.time_utc)}, and the engine warned that "
                              f"this file's day/month order looks wrong")
    first = sides[0][1]
    if needs and first and not any(c.kind == needs for e in first for c in e.claims):
        text = " / ".join(e.text for e in first)
        if needs == "location" and HOME.search(text) and not r.settings.home_city:
            causes.append(f"\"{text}\" means at home, and the case notes give no home_city")
        else:
            causes.append(f"no {needs.replace('_', ' ')} was recognised in \"{text}\"")
    timed = [found[0] for _, found in sides if found and found[0].time_utc]
    if len(timed) == 2 and subtype in WINDOW_MIN:
        gap = int(abs((instant(timed[0].time_utc) - instant(timed[1].time_utc)).total_seconds()))
        if gap > WINDOW_MIN[subtype] * 60:
            causes.append(f"so the two records are {span(gap)} apart, outside the {WINDOW_MIN[subtype]} min window")
    return "; ".join(causes) or "not explained by the run; needs a person to look"


def score_case(folder: Path) -> dict:
    truth = json.loads((folder / "ground_truth.json").read_text(encoding="utf-8"))
    r, spans = run_case(folder), segment_times(folder)
    used: set[str] = set()
    missed = []
    for p in truth["planted"]:
        options = [{e.event_id for e in at_source(r.events, s, spans)} for s in p["sources"]]
        hit: Optional[Flag] = next((f for f in r.flags if f.flag_id not in used and f.subtype == KEY[p["type"]][0]
                                    and all(o & set(f.event_ids) for o in options)), None)
        if hit:
            used.add(hit.flag_id)
        else:
            missed.append({"id": p["id"], "type": p["type"], "what": p["note"], "cause": why_missed(p, r, spans)})
    false = [{"flag_id": f.flag_id, "type": f.subtype, "cause": "not in the answer key. " + f.reason} for f in r.flags if f.flag_id not in used]
    traps = []
    for t in truth.get("traps", []):
        if t["must_not_flag"] == "time_zone":
            got = [e.time_ist for e in at_source(r.events, t["source"], spans)]
            if t["expected_time_ist"] not in got:
                traps.append(f"{t['id']}: expected {t['expected_time_ist']}, got {got[:1]}")
            continue
        ids = {e.event_id for s in t["sources"] for e in at_source(r.events, s, spans)}
        traps += [f"{t['id']}: {f.flag_id}" for f in r.flags if f.subtype == KEY[t["must_not_flag"]][0] and ids & set(f.event_ids)]
    return {"case": folder.name, "planted": len(truth["planted"]), "correct": len(used), "false_alarms": len(false),
            "missed": len(missed), "traps": len(truth.get("traps", [])), "traps_failed": traps, "missed_list": missed,
            "false_alarm_list": false, "problems": r.problems}


def ratio(part: int, whole: int) -> str:
    return f"{part / whole:.2f} ({part}/{whole})" if whole else "n/a (0/0)"


def statement(total: dict) -> str:
    return f"Our results: {total['correct']} correct flags, {total['false_alarms']} false alarms, {total['missed']} missed."


def evaluate(cases: Path) -> dict:
    folders = sorted(p.parent for p in cases.glob("*/ground_truth.json"))
    if not folders:
        raise SystemExit(f"error: no case with a ground_truth.json in {cases}")
    rows = [score_case(f) for f in folders]
    total = {"case": "TOTAL", **{k: sum(r[k] for r in rows) for k in ("planted", "correct", "false_alarms", "missed", "traps")},
             "traps_failed": [f"{r['case']} {t}" for r in rows for t in r["traps_failed"]]}
    return {"cases": rows, "total": total, "statement": statement(total)}


def markdown(res: dict) -> str:
    lines = ["# Evaluation", "", "Written by `python -m modules.flags.evaluate`. LLM check off. All data is SYNTHETIC.", "", f"**{res['statement']}**", "",
             "| Case | Planted | Correct | False alarms | Missed | Precision | Recall | Traps wrongly flagged |", "|---|---|---|---|---|---|---|---|"]
    for r in [*res["cases"], res["total"]]:
        lines.append(f"| {r['case']} | {r['planted']} | {r['correct']} | {r['false_alarms']} | {r['missed']} | "
                     f"{ratio(r['correct'], r['correct'] + r['false_alarms'])} | {ratio(r['correct'], r['planted'])} | {len(r['traps_failed'])} of {r['traps']} |")
    for title, key in (("Missed", "missed_list"), ("False alarms", "false_alarm_list")):
        items = [(r["case"], i) for r in res["cases"] for i in r[key]]
        lines += ["", f"## {title}", ""] + ([f"- **{c} {i.get('id') or i['flag_id']}** ({i['type']}): {i.get('what', '')}\n  Cause: {i['cause']}" for c, i in items] or ["None."])
    if res["total"]["traps_failed"]:
        lines += ["", "## Traps wrongly flagged", ""] + [f"- {t}" for t in res["total"]["traps_failed"]]
    problems = [f"- {r['case']}: {p['file']}: {p['error']}" for r in res["cases"] for p in r["problems"]]
    lines += ["", "## Files that could not be used", ""] + (problems or ["None."])
    lines += ["", "## Read before quoting", "",
              "- These are a few small synthetic cases. The numbers are not a general accuracy claim.",
              "- The rules and the cases were made by the same team, so this is not a blind test.",
              "- Case C was built to fail in known ways. The rules were not changed to catch its misses."]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Score the engine against the answer keys.")
    ap.add_argument("--cases", type=Path, default=ROOT / "data" / "synthetic_cases")
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "processed" / "evaluation")
    args = ap.parse_args(argv)
    res = evaluate(args.cases)
    args.out.mkdir(parents=True, exist_ok=True)
    text = markdown(res)
    (args.out / "evaluation.md").write_text(text, encoding="utf-8")
    (args.out / "evaluation.json").write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
