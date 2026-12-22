"""Sample open scam texts, mask personal details, and label what each text states.

    python -m modules.flags.data_loop.label

The labels come from the text alone, with patterns written here and independent of modules/flags, so they can
measure the engine instead of repeating it. Dataset text is treated as data: it is never run or followed.
Reads data/processed/open_data/ (not in git) and writes data/processed/open_data/labelled_300.jsonl.
"""
from __future__ import annotations

import json
import random
import re
from pathlib import Path

import pandas as pd

from modules.flags.data_loop.splits import ITEM_SPLIT

ROOT = Path(__file__).resolve().parents[3]
OPEN = ROOT / "data" / "processed" / "open_data"
SEED = 20261222

# ---- masking: applied before anything is saved or shown -------------------------------------------------
PHONE = re.compile(r"(?<![\w@])(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)|(?<![\w@])0\d{2,4}[\s-]?\d{6,8}(?!\d)|\b\d{5}[\s-]\d{5,6}\b")
ACCOUNT = re.compile(r"\b(?:a/?c|acct|account|khata)(?:\s*(?:no\.?|number|ending|xx+))?\s*[:#]?\s*[xX*]*\d{3,}\b", re.I)
LONGNUM = re.compile(r"(?<![\w.])\d{9,}(?![\w.])")
NAME_CUE = re.compile(r"\b(mera naam|my name is|this is|main|I am|Mr\.?|Mrs\.?|Ms\.?|Shri|Smt\.?|Dr\.?|Inspector|Officer|ACP|DCP|SHO|SP|SI|Constable|Havaldar|Agent|Sergeant|Captain)\s+([A-Z][a-z]{2,})(\s+[A-Z][a-z]{2,})?")
NOT_NAMES = {"Bank", "Police", "Amazon", "Customs", "Cyber", "Crime", "Officer", "Aadhaar", "Delhi", "Mumbai", "Your", "The",
             "Special", "Investigation", "Team", "Sir", "Madam", "Hello", "From", "Calling", "Speaking", "Sbi", "Hdfc",
             "Icici", "Axis", "Kotak", "Paytm", "Google", "Phone", "Customer", "Care", "Service", "Support", "Court", "CBI"}


def mask(text: str) -> str:
    text = ACCOUNT.sub(lambda m: re.sub(r"\d", "#", m.group(0)), text)
    text = PHONE.sub("[PHONE]", text)
    text = LONGNUM.sub("[NUMBER]", text)

    def name(m: re.Match) -> str:
        first, rest = m.group(2), m.group(3) or ""
        return m.group(0) if first in NOT_NAMES else f"{m.group(1)} [NAME]"
    return NAME_CUE.sub(name, text)


# ---- labels: what the text itself states --------------------------------------------------------------------
NUM_WORDS = {"ek": 1, "do": 2, "teen": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5, "das": 10, "bees": 20,
             "pachaas": 50, "pachas": 50, "sau": 100}
SCALE = {"hazaar": 1_000, "hazar": 1_000, "thousand": 1_000, "k": 1_000, "lakh": 100_000, "lac": 100_000,
         "lakhs": 100_000, "crore": 10_000_000}
AMOUNT = re.compile(r"(?:(?:₹|rs\.?|inr|rupees?)\s*(\d[\d,]*(?:\.\d+)?)\s*(lakh|lac|lakhs|crore|k|thousand|hazaar|hazar)?"
                    r"|(\d[\d,]*(?:\.\d+)?)\s*(lakh|lac|lakhs|crore|hazaar|hazar|thousand)?\s*(?:rs\b|rupees?|rupaye|rupaiye|₹)"
                    r"|\b(\d+(?:\.\d+)?|ek|do|teen|chaa?r|paa?nch|das|bees|pachaa?s)\s+(lakh|lac|crore|hazaa?r|thousand)\b)", re.I)
UPI = re.compile(r"\b[\w.\-]{2,}@(?:ok)?[a-z]{2,}\b", re.I)
EMAIL_DOMAIN = re.compile(r"\.(com|in|org|net|co)\b", re.I)
TIME = re.compile(r"\b(?:[01]?\d|2[0-3])[:.][0-5]\d\s*(?:am|pm)?\b|\b(?:1[0-2]|[1-9])\s*(?:am|pm|baje)\b|\b(?:ek|do|teen|chaar|paanch|chhe|saat|aath|nau|das|gyarah|barah)\s+baje\b", re.I)
FOREIGN_MONEY = re.compile(r"[£$€]\s*\d[\d,]*(?:\.\d+)?|\b\d[\d,]*(?:\.\d+)?\s*(?:p|pence|usd|dollars?|pounds?|euros?)\b", re.I)
SENT_AMOUNT = re.compile(r"\b(\d{1,3}(?:,\d{2,3})+|\d{3,})\s*(?:/-)?\s+(?:bhej|bheje|transfer|send|sent|pay|paid|de\s+d|dijiye|jama|chahiye)", re.I)
DATE = re.compile(r"\b(?:0?[1-9]|[12]\d|3[01])[/-](?:0?[1-9]|1[0-2])[/-](?:\d{4}|\d{2})\b|\b(?:0?[1-9]|[12]\d|3[01])\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b", re.I)
OTP = re.compile(r"\b(otp|one[\s-]time\s+password|verification code|pin)\b", re.I)
PLACES = ["delhi", "new delhi", "mumbai", "bombay", "kolkata", "chennai", "bengaluru", "bangalore", "hyderabad", "pune",
          "ahmedabad", "jaipur", "lucknow", "noida", "gurgaon", "gurugram", "patna", "bhopal", "indore", "chandigarh",
          "surat", "nagpur", "kanpur", "goa", "kerala", "punjab", "rajasthan", "bihar", "london", "dubai", "india",
          "दिल्ली", "मुंबई"]
PLACE = re.compile(r"\b(" + "|".join(sorted(map(re.escape, PLACES), key=len, reverse=True)) + r")\b", re.I)


def _rupees(num: str, scale: str | None) -> float | None:
    n = NUM_WORDS.get(num.lower()) if not num[0].isdigit() else float(num.replace(",", ""))
    return None if n is None else n * SCALE.get((scale or "").lower(), 1)


def label(text: str) -> dict:
    amounts = []
    for m in AMOUNT.finditer(text):
        num, scale = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4)) if m.group(3) else (m.group(5), m.group(6))
        value = _rupees(num, scale)
        if value is not None:
            amounts.append({"quote": m.group(0).strip(), "rupees": value})
    seen = {a["quote"] for a in amounts}
    for m in SENT_AMOUNT.finditer(text):  # "50,000 bhej dijiye": no currency sign, but a sending verb
        if not any(m.group(1) in q for q in seen):
            amounts.append({"quote": m.group(0).strip(), "rupees": float(m.group(1).replace(",", ""))})
    upis = [u for u in UPI.findall(text) if not EMAIL_DOMAIN.search(u)]
    no_money = FOREIGN_MONEY.sub(" ", AMOUNT.sub(" ", text))  # "£2.50" or "₹2.50" is money, never a clock time
    dates = DATE.findall(no_money)
    return {"amounts": amounts, "upi_ids": upis, "phones": text.count("[PHONE]"),
            "places": sorted({p.lower() for p in PLACE.findall(text)}), "times": [t.strip() for t in TIME.findall(DATE.sub(" ", no_money))], "dates": dates,
            "otp": bool(OTP.search(text))}


# ---- sample ---------------------------------------------------------------------------------------------------
def load() -> list[dict]:
    items = []
    d = pd.read_csv(OPEN / "ysangam" / "data.csv").drop_duplicates("text")
    for r in d.itertuples():
        items.append({"source": "ysangam", "template": f"ysangam:{r.scam_category}", "scam": int(r.label), "text": str(r.text)})
    rows = json.loads((OPEN / "bolewara" / "data.json").read_text(encoding="utf-8"))
    rows = rows["rows"] if isinstance(rows, dict) else rows
    for r in rows:
        hinglish = bool(re.search(r"\b(hai|aap|kar|ke|ka|ki|nahi|bhej|kijiye|karo)\b", r["text"], re.I))
        items.append({"source": "bolewara", "template": f"bolewara:{'hinglish' if hinglish else 'english'}-{'scam' if r['label'] else 'benign'}",
                      "scam": int(r["label"]), "text": r["text"]})
    return items


def sample(items: list[dict], n: int = 300) -> list[dict]:
    """Varied: every template is represented, and texts that state something checkable are preferred."""
    rng = random.Random(SEED)
    for it in items:
        it["text"] = mask(it["text"])
        it["labels"] = label(it["text"])
        it["rich"] = any(it["labels"][k] for k in ("amounts", "upi_ids", "phones", "places", "times", "dates", "otp"))
    groups: dict[str, list[dict]] = {}
    for it in items:
        groups.setdefault(it["template"], []).append(it)
    for g in groups.values():
        rng.shuffle(g)
        g.sort(key=lambda it: not it["rich"])  # stable: checkable texts first, shuffled within
    picked, i = [], 0
    while len(picked) < n and any(i < len(g) for g in groups.values()):
        for g in sorted(groups):
            if i < len(groups[g]) and len(picked) < n:
                picked.append(groups[g][i])
        i += 1
    for k, it in enumerate(picked, 1):
        it["item_id"] = f"OD{k:03d}"
        it["split"] = ITEM_SPLIT[it["template"]]
        it.pop("rich")
    return picked


def main() -> None:
    picked = sample(load())
    out = OPEN / "labelled_300.jsonl"
    out.write_text("".join(json.dumps(it, ensure_ascii=False) + "\n" for it in picked), encoding="utf-8")
    print(f"wrote {len(picked)} items to {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
