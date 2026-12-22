"""Compare a processed large case with its answer key (tests/make_large_case.py).

    python tests/check_large_case.py CASE_ID FOLDER/truth.json
"""
from __future__ import annotations

import json
import re
import sys
import unicodedata
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import modules.flags  # noqa: E402,F401
from make_large_case import AMOUNTS, CITIES  # noqa: E402
from modules.ingestion.case_store import CaseStore  # noqa: E402


def plain(text: str) -> str:
    """Spelling that does not change the word: marks, digits, punctuation, amounts in words or figures."""
    text = unicodedata.normalize("NFKC", text).lower().replace("ँ", "ं").replace("़", "").translate(str.maketrans("०१२३४५६७८९", "0123456789"))
    text = re.sub(r"(?<=\d),(?=\d)", "", text)
    for words, value in sorted(AMOUNTS.items(), key=lambda kv: -len(kv[0])):
        text = text.replace(words.replace("ँ", "ं"), str(value))
    text = re.sub(r"[^\w\u0900-\u097f ]", " ", text)
    return " ".join(re.sub(r"(?<=\b\d) (?=\d\b)", "", text).split())


def distance(a, b) -> int:
    from rapidfuzz.distance import Levenshtein
    return Levenshtein.distance(a, b)


def speech(said: list[dict], heard: list[tuple[float, float, str]]) -> dict:
    """Each spoken line against what was heard during it. Heard text is given to the line it overlaps most."""

    first: list[float | None] = [None] * len(said)
    extra = 0
    for s, e, text in heard:
        over = [max(0.0, min(e, r["end"]) - max(s, r["start"])) for r in said]
        if not over or max(over) <= 0:
            extra += 1
            continue
        k = next(j for j, o in enumerate(over) if o > 0)
        if first[k] is None:
            first[k] = s - said[k]["start"]
    out = Counter()
    ref_all, hyp_all = plain(" ".join(r["text"] for r in said)), plain(" ".join(t for _, _, t in heard))
    out |= Counter(words=len(ref_all.split()), chars=len(ref_all))
    out["word_errors"] = distance(ref_all.split(), hyp_all.split())
    out["char_errors"] = distance(ref_all, hyp_all)
    for i, r in enumerate(said):
        near = plain(" ".join(t for s, e, t in heard if e > r["start"] - 1 and s < r["end"] + 1))
        if r["amount"]:
            out["amounts"] += 1
            out["amounts_right"] += str(r["amount"]) in near
        if r["otp"]:
            out["otps"] += 1
            out["otps_right"] += r["otp"] in near.replace(" ", "")
        if r["city"]:
            hi = next(k for k, v in CITIES.items() if v == r["city"])
            out["cities"] += 1
            out["cities_right"] += plain(hi) in near or r["city"].lower() in near
    offs = sorted(abs(x) for x in first if x is not None)
    return {**out, "offsets": offs, "extra": extra, "lines": len(said)}


def total(parts: list[dict]) -> dict:
    t = Counter()
    offs: list[float] = []
    for p in parts:
        offs += p.pop("offsets")
        t.update(p)
    offs.sort()
    share = lambda a, b: f"{t[a]}/{t[b]} ({100 * t[a] / max(1, t[b]):.1f}%)"
    return {"spoken lines": t["lines"], "word errors": share("word_errors", "words"), "character errors": share("char_errors", "chars"),
            "amounts heard right": share("amounts_right", "amounts"), "OTPs heard right": share("otps_right", "otps"), "cities heard right": share("cities_right", "cities"),
            "start time off by, median / 95%": f"{offs[len(offs) // 2]:.2f} s / {offs[int(len(offs) * .95)]:.2f} s" if offs else "-",
            "heard where nothing was said": t["extra"]}


def main(case_id: str, truth_file: str) -> None:
    truth, store = json.loads(Path(truth_file).read_text()), CaseStore(case_id)
    files = {f["name"]: f for f in store.files()}
    q = lambda sql, *a: store.db.execute(sql, a).fetchone()[0]
    ids = lambda name: files[name]["file_id"]
    print("files", dict(Counter(f["state"] for f in files.values())), "| expected files", truth["files"], "| duplicates expected", truth["duplicates"])
    for name, key in (("chat_kavya.txt", "chat_messages"), ("bank_sms.csv", "sms"), ("call_log.csv", "calls")):
        print(name, "events", store.count("file_id=?", (ids(name),)), "expected", truth["text"][key])
    print("pdf pages", q("SELECT COUNT(*) FROM events WHERE kind='pdf' AND payload LIKE '%\"document_page\"%'"), "expected", truth["pdf"]["pages"], "| dated lines",
          q("SELECT COUNT(*) FROM events WHERE kind='pdf' AND payload LIKE '%\"document_line\"%'"), "expected", truth["pdf"]["dated_lines"])
    want = Counter(p["subtype"] for p in truth["text"]["planted"])
    got = Counter(json.loads(r[0])["subtype"] for r in store.db.execute("SELECT payload FROM flags"))
    print("flags", dict(got), "| planted", dict(want))
    c: dict[str, Counter] = {}
    for name, p in truth["photos"].items():
        if files[name]["state"] == "duplicate":
            continue
        e, k = next(store.events("file_id=?", (ids(name),))), c.setdefault(p["kind"], Counter())
        k["n"] += 1
        k["amount"] += f"{p['amount']:,}" in e.text or str(p["amount"]) in e.text.replace(",", "").replace(" ", "")
        k["reference"] += p["ref"] in e.text.replace(" ", "")
        same = lambda: abs((datetime.fromisoformat(e.time_utc) - datetime.fromisoformat(p["taken"])).total_seconds()) < (1 if p["seconds_known"] else 60)
        k["time right"] += (e.time_utc is None) if p["taken"] is None else bool(e.time_utc and same())
        k["time wrong"] += bool(e.time_utc) and (p["taken"] is None or not same())
    print("photos", {k: dict(v) for k, v in c.items()})
    seen = Counter()
    for name, shown in truth["screen"].items():
        ev = list(store.events("file_id=? AND payload LIKE '%\"screen_text\"%'", (ids(name),), order="seq"))
        flat = [(e.source.audio_start, re.sub(r"\W", "", e.text).lower()) for e in ev]
        for m in shown:
            hits = [t for t, x in flat if re.sub(r"\W", "", m["text"]).lower() in x]
            seen["shown"] += 1
            seen["read exactly"] += bool(hits)
            seen["within 1.5 s"] += bool(hits) and abs(min(hits) - m["t"]) <= 1.5
        seen["events"] += len(ev)
    print("text on screen", dict(seen))
    for group in ("calls/", "videos/"):
        parts = []
        for name, r in truth["speech"].items():
            if name.startswith(group):
                ev = list(store.events("file_id=? AND payload LIKE '%\"call_segment\"%'", (ids(name),), order="seq"))
                parts.append(speech(r["said"], [(e.source.audio_start, e.source.audio_end, e.text) for e in ev]))
                if r["started"]:
                    assert all(e.time_utc for e in ev)
                else:
                    assert not any(e.time_utc for e in ev), f"{name}: a time was made up"
        if parts:
            print(f"speech in {group}", json.dumps(total(parts), ensure_ascii=False))
    print("skipped", [tuple(r) for r in store.db.execute("SELECT reason, COUNT(*), ROUND(SUM(\"end\"-start)/60,1) FROM skipped GROUP BY 1")])


if __name__ == "__main__":
    main(*sys.argv[1:3])
