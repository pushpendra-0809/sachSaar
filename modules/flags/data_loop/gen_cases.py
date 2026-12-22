"""Build 100 synthetic cases based on open data: a chat and a bank SMS export each, with an answer key.

    python -m modules.flags.data_loop.gen_cases

10 scam templates x 10 cases: 7 with planted conflicts, 3 clean (with near-misses that must not be flagged).
Scam lines come from the masked open-data texts of the matching template; people, banks, numbers and IDs are
invented here. Writes data/processed/data_loop/cases/<split>/<case>/ (not in git; the seed makes it repeatable).
"""
from __future__ import annotations

import json
import random
import shutil
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from modules.flags.data_loop.label import OPEN, label, mask
from modules.flags.data_loop.splits import CASE_SPLIT

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "data" / "processed" / "data_loop" / "cases"
SEED = 7_100

HOLDERS = ["Ankit Verma", "Priya Nair", "Rohit Gupta", "Sana Khan", "Vikram Rao", "Neha Joshi", "Arjun Mehta",
           "Kavya Iyer", "Imran Shaikh", "Pooja Das", "Rahul Bansal", "Meera Pillai", "Karan Malhotra", "Divya Menon"]
CALLER = {"police_digital_arrest": "Officer Desk", "police_blackmail": "Cyber Cell", "bank_kyc": "Bank Helpdesk",
          "amazon_parcel": "Courier Support", "relative_emergency": "Unknown Number", "upi_refund": "Refund Team",
          "aadhaar": "UIDAI Helpline", "job_offer": "HR Recruiter", "lottery": "Prize Department",
          "olx_marketplace": "OLX Buyer"}
SOURCE_TEMPLATE = {"police_digital_arrest": "police_digital_arrest", "police_blackmail": "police_blackmail",
                   "bank_kyc": "bank_kyc", "amazon_parcel": "amazon", "relative_emergency": "relative",
                   "aadhaar": "aadhaar", "lottery": "lottery"}
OWN_LINES = {  # templates with no matching open-data category: short generic lines in the same style
    "upi_refund": ["Aapka refund pending hai, verify karna hoga.", "Refund ke liye ek chhota payment karna padega.",
                   "Sir process 5 minute ka hai, line pe rahiye."],
    "job_offer": ["Aapka profile select ho gaya hai, joining confirm kijiye.", "Registration fee refundable hai.",
                  "Offer letter aaj hi mail ho jayega."],
    "olx_marketplace": ["Main aapka sofa khareedna chahta hoon, army mein hoon.", "Payment receive karne ke liye QR scan karo.",
                        "Advance bhej raha hoon, pehle confirm karo."],
}
BANKS = [("HDFC", ["AX-HDFCBK", "VM-HDFCBK"], "HDFC Bank"), ("SBI", ["AX-SBIINB", "VM-SBIINB"], "SBI"),
         ("ICICI", ["VM-ICICIB", "AX-ICICIB"], "ICICI Bank"), ("Axis", ["AX-AXISBK", "VK-AXISBK"], "Axis Bank"),
         ("Kotak", ["VK-KOTAKB", "AX-KOTAKB"], "Kotak Bank")]
CITIES = ["DELHI", "MUMBAI", "PUNE", "JAIPUR", "LUCKNOW", "CHENNAI", "KOLKATA", "HYDERABAD", "NOIDA", "INDORE"]
MERCHANTS = ["CROMA RETAIL", "RELIANCE DIGITAL", "BIG BAZAAR", "SHOPPERS STOP", "LIFESTYLE STORES", "PANTALOONS"]
FILLER = ["haan", "ok", "theek hai", "ek minute", "acha", "samajh gaya", "ji", "haan sir", "bataiye", "kya hua?"]
HUNDREDS = {5: "paanch", 10: "das", 20: "bees", 25: "pachees", 50: "pachaas"}


def amount_phrase(rng: random.Random, n: int) -> str:
    """Ways people say an amount in chat. Some are hard on purpose."""
    k = n // 1000
    ways = [f"{n:,} bhej diye", f"Rs {n} transfer kar diya", f"₹{n:,} bhej diya", f"maine {n}/- pay kar diya",
            f"I sent Rs {n:,}"]
    if n % 1000 == 0:
        ways.append(f"{k}k bhej diye")
        if k in HUNDREDS:
            ways.append(f"{HUNDREDS[k]} hazaar bhej diye")
    if n % 100_000 == 0:
        ways.append(f"{n // 100_000} lakh bhej diye")
    return rng.choice(ways)


def upi_phrase(rng: random.Random, vpa: str) -> str:
    return rng.choice([f"UPI ID: {vpa}", f"is UPI pe bhejo {vpa}", f"{vpa} pe pay karo", f"upi id hai {vpa}"])


def place_phrase(rng: random.Random, city: str) -> str:
    c = city.title()
    return rng.choice([f"main abhi {c} mein hoon", f"I am in {c} right now", f"abhi {c} mein hi hoon"])


def scam_lines() -> dict[str, list[str]]:
    d = pd.read_csv(OPEN / "ysangam" / "data.csv").drop_duplicates("text")
    out: dict[str, list[str]] = {}
    for tpl, cat in SOURCE_TEMPLATE.items():
        texts = [mask(str(t)) for t in d[d.scam_category == cat]["text"]]
        # A line that already names a UPI ID would plant a conflict the answer key does not know about
        out[tpl] = [t for t in texts if not label(t)["upi_ids"] and "[" not in t]
    out.update(OWN_LINES)
    return out


class Case:
    def __init__(self, rng: random.Random, case_id: str, template: str, clean: bool, lines: list[str]):
        self.rng, self.case_id, self.template, self.clean = rng, case_id, template, clean
        self.holder = rng.choice(HOLDERS)
        self.caller = CALLER[template]
        self.bank, self.headers, self.bank_name = rng.choice(BANKS)
        self.last4 = f"{rng.randint(1000, 9999)}"
        self.t = datetime(2026, rng.randint(3, 11), rng.randint(1, 28), rng.randint(9, 18), rng.randint(0, 59), rng.randint(0, 59))
        self.chat: list[tuple[datetime | None, str, str, str | None]] = []  # time, who, text, tag
        self.sms: list[tuple[datetime, str, str, str | None]] = []
        self.planted: list[dict] = []
        self.traps: list[dict] = []
        self.lines = lines

    def tick(self, lo: int = 20, hi: int = 150) -> datetime:
        self.t += timedelta(seconds=self.rng.randint(lo, hi))
        return self.t

    def talk(self, n: int) -> None:
        for _ in range(n):
            if self.rng.random() < 0.5 and self.lines:
                self.chat.append((self.tick(), self.caller, self.rng.choice(self.lines), None))
            else:
                self.chat.append((self.tick(), self.holder, self.rng.choice(FILLER), None))

    def debit_text(self, n: int, vpa: str) -> str:
        return (f"Rs {n:,}.00 debited from A/c XX{self.last4} to VPA {vpa} on {self.t:%d-%m-%y}. "
                f"UPI Ref {self.rng.randint(10**11, 10**12 - 1)}. Not you? Call 1800-000-0000 -{self.bank_name}")

    def card_text(self, n: int, city: str) -> str:
        return (f"Rs {n:,}.00 spent on {self.bank_name} Card XX{self.last4} at {self.rng.choice(MERCHANTS)} {city} "
                f"on {self.t:%d-%m-%y}. Not you? Call 1800-000-0000")

    # ---- the situations a case can contain. tag names the record for the answer key --------------------------
    def amount(self, conflict: bool, k: int) -> None:
        said = self.rng.choice([1500, 5000, 10000, 15000, 20000, 25000, 50000, 100000, 150000, 200000])
        paid = said if not conflict else self.rng.choice([said * 10, said // 10 if said >= 10000 else said * 3, said + 5000])
        vpa = f"pay{self.rng.randint(10, 99)}@ybl"
        sms_at = self.tick(30, 200)
        self.talk(1)
        self.chat.append((self.tick(30, 120), self.holder, amount_phrase(self.rng, said), f"a{k}"))
        self.sms.append((sms_at, self.headers[0], self.debit_text(paid, vpa), f"a{k}"))
        entry = {"id": f"A{k}", "sources": [f"chat:a{k}", f"sms:a{k}"]}
        (self.planted if conflict else self.traps).append(
            {**entry, "type": "amount_mismatch", "note": f"says {said}, debit {paid}"} if conflict else
            {**entry, "must_not_flag": "amount_mismatch", "note": f"says {said}, debit {paid}: same amount"})

    def upi(self, conflict: bool, k: int) -> None:
        given = f"{self.rng.choice(['refund', 'verify', 'help', 'secure', 'safe'])}.{self.rng.choice(['desk', 'cell', 'team'])}{self.rng.randint(1, 99)}@{self.rng.choice(['okaxis', 'ybl', 'oksbi', 'paytm'])}"
        paid = given if not conflict else f"{self.rng.choice(['quick', 'fast', 'cash'])}pay{self.rng.randint(10, 99)}@ybl"
        self.chat.append((self.tick(), self.caller, upi_phrase(self.rng, given), f"u{k}"))
        self.talk(2)
        self.sms.append((self.tick(60, 900), self.headers[0], self.debit_text(self.rng.choice([2000, 9999, 25000]), paid), f"u{k}"))
        entry = {"id": f"U{k}", "sources": [f"chat:u{k}", f"sms:u{k}"]}
        (self.planted if conflict else self.traps).append(
            {**entry, "type": "identifier_mismatch", "note": f"UPI given {given}, paid {paid}"} if conflict else
            {**entry, "must_not_flag": "identifier_mismatch", "note": "same UPI ID given and paid"})

    def location(self, conflict: bool, k: int) -> None:
        here = self.rng.choice(CITIES)
        card_city = here if not conflict else self.rng.choice([c for c in CITIES if c != here])
        self.chat.append((self.tick(), self.holder, place_phrase(self.rng, here), f"l{k}"))
        self.sms.append((self.tick(60, 900), self.headers[1], self.card_text(self.rng.choice([799, 1250, 4999, 18999]), card_city), f"l{k}"))
        entry = {"id": f"L{k}", "sources": [f"chat:l{k}", f"sms:l{k}"]}
        (self.planted if conflict else self.traps).append(
            {**entry, "type": "claim_vs_evidence_location", "note": f"says {here}, card used in {card_city}"} if conflict else
            {**entry, "must_not_flag": "claim_vs_evidence_location", "note": "same city"})

    def otp(self, k: int) -> None:
        code = f"{self.rng.randint(100000, 999999)}"
        n = self.rng.choice([10000, 25000, 49999])
        self.sms.append((self.tick(), self.headers[0], f"{code} is your OTP for txn of Rs {n:,}.00 on {self.bank_name} "
                         f"A/c XX{self.last4}. Do not share OTP with anyone.", f"os{k}"))
        self.chat.append((self.tick(30, 90), self.holder, self.rng.choice([f"OTP {code} hai", f"otp hai {code}", f"ye lo OTP: {code}"]), f"o{k}"))
        self.sms.append((self.tick(60, 400), self.headers[0], self.debit_text(n, f"pay{self.rng.randint(10, 99)}@ybl"), f"o{k}"))
        self.planted.append({"id": f"O{k}", "type": "otp_then_debit", "note": "OTP shared, then a debit",
                             "sources": [f"chat:o{k}", f"sms:o{k}"]})

    def missing_time(self, k: int) -> None:
        self.chat.append((None, self.holder, self.rng.choice(["paise wapas karo", "mujhe call karo", "ye kya hai"]), f"m{k}"))
        self.planted.append({"id": f"M{k}", "type": "missing_timestamp", "note": "chat line with an impossible time",
                             "sources": [f"chat:m{k}"]})

    def duplicate(self, k: int) -> None:
        at, text = self.tick(), self.debit_text(self.rng.choice([3000, 7500]), f"shop{self.rng.randint(10, 99)}@ybl")
        self.sms.append((at, self.headers[0], text, f"d{k}a"))
        self.sms.append((at + timedelta(seconds=self.rng.randint(0, 40)), self.headers[0], text, f"d{k}b"))
        self.planted.append({"id": f"D{k}", "type": "possible_duplicate", "note": "same SMS exported twice",
                             "sources": [f"sms:d{k}a", f"sms:d{k}b"]})

    def sender(self, k: int) -> None:
        self.sms.append((self.tick(), f"+9190000{self.rng.randint(10000, 99999)}",
                         f"Dear {self.bank_name} customer, your KYC is pending. Update now or your account will be blocked.", f"s{k}"))
        self.planted.append({"id": f"S{k}", "type": "sender_header_mismatch", "note": "bank message from a phone number",
                             "sources": [f"sms:s{k}"]})

    # ---- write ----------------------------------------------------------------------------------------------------
    def build(self) -> None:
        r = self.rng
        self.talk(r.randint(4, 8))
        kinds = ["amount", "upi", "location", "otp", "missing_time", "duplicate", "sender"]
        if self.clean:
            for k, kind in enumerate(r.sample(["amount", "upi", "location"], r.randint(1, 3)), 1):
                getattr(self, kind)(False, k)
                self.talk(r.randint(1, 4))
        else:
            for k, kind in enumerate(r.sample(kinds, r.randint(1, 3)), 1):
                (getattr(self, kind)(True, k) if kind in ("amount", "upi", "location") else getattr(self, kind)(k))
                self.talk(r.randint(1, 4))
        self.talk(r.randint(2, 5))

    def write(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        chat_name, sms_name = f"SYNTHETIC_{self.case_id}_chat.txt", f"SYNTHETIC_{self.case_id}_bank_sms.csv"
        where: dict[str, dict] = {}
        chat = ["SYNTHETIC DATA based on open scam datasets. All people, numbers and IDs are invented."]
        for at, who, text, tag in self.chat:
            stamp = f"[{at:%d/%m/%Y, %H:%M:%S}]" if at else f"[{self.t:%d/%m/%Y}, 25:61:00]"
            chat.append(f"{stamp} {who}: {text}")
            if tag:
                where[f"chat:{tag}"] = {"file": chat_name, "line": len(chat)}
        (folder / chat_name).write_text("\n".join(chat) + "\n", encoding="utf-8")
        rows = ["datetime,sender,body"]
        for at, who, text, tag in sorted(self.sms, key=lambda s: s[0]):
            rows.append(f'{at:%d-%m-%Y %H:%M:%S},{who},"{text}"')
            if tag:
                where[f"sms:{tag}"] = {"file": sms_name, "row": len(rows) - 1}
        (folder / sms_name).write_text("\n".join(rows) + "\n", encoding="utf-8")
        fix = lambda e: {**{k: v for k, v in e.items() if k != "sources"}, "sources": [where[s] for s in e["sources"]]}
        truth = {"case_id": self.case_id, "template": self.template, "clean": self.clean,
                 "planted": [fix(p) for p in self.planted], "traps": [fix(t) for t in self.traps]}
        (folder / "ground_truth.json").write_text(json.dumps(truth, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        notes = {"case_id": self.case_id, "title": f"SYNTHETIC case based on open data ({self.template})", "synthetic": True,
                 "account_holder": self.holder, "account_last4": self.last4, "known_bank_sender_headers": self.headers,
                 "bank_keywords": [self.bank.lower(), "bank", "a/c", "kyc"],
                 "sources": {chat_name: {"kind": "chat", "timezone": "Asia/Kolkata"},
                             sms_name: {"kind": "sms", "timezone": "Asia/Kolkata"}}}
        (folder / "case_notes.json").write_text(json.dumps(notes, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main() -> None:
    rng = random.Random(SEED)
    lines = scam_lines()
    shutil.rmtree(OUT, ignore_errors=True)
    counts: dict[str, int] = {}
    n = 0
    for template, split in CASE_SPLIT.items():
        for i in range(10):
            n += 1
            case = Case(random.Random(rng.random()), f"OD{n:03d}", template, clean=i >= 7, lines=lines[template])
            case.build()
            case.write(OUT / split / case.case_id)
            counts[split] = counts.get(split, 0) + 1
    print(f"wrote {n} cases to {OUT.relative_to(ROOT)}: {counts}")


if __name__ == "__main__":
    main()
