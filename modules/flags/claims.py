"""Offline claim extractor for Hinglish, Hindi and English messages.

Predictable and instant: patterns only, no LLM.
It handles Roman-script and Devanagari place names, typos (fuzzy match), amounts in
digits or words ("5k", "pachaas hazaar", "dedh lakh") and simple negation
("Mumbai mein nahi hoon"). Every claim quotes the exact words it came from.
"""
from __future__ import annotations

import re
from typing import Optional

from modules.timeline.models import Claim, Event
from modules.flags.places import find_places
from modules.flags.spoken import spoken_otp, spoken_upi_ids

PRESENCE = re.compile(
    r"\b(hoon|hun|hu|hoo|tha|thi|pahunch\w*|pohoch\w*|reached|i am in|i'm in|im in|am in|yahan|abhi|"
    r"currently in|right now in)\b|हूँ|हूं|था|थी|पहुँच|पहुंच", re.I)
NEGATION = re.compile(r"\b(nahi|nahin|nhi|nai|not|never)\b|नहीं|नही", re.I)
SEND_VERB = re.compile(
    r"\b(bhej\w*|sent|send kiya|send kar diye|transfer\w*|pay kiya|pay kar\s*di\w*|payment kar\s*di\w*|paid|de diye|kar diye|daal diye)\b|भेज", re.I)
DIGIT_AMOUNT = re.compile(r"(?:rs\.?|₹|inr)?\s?(\d[\d,]*(?:\.\d+)?)\s?(k|hazaar|hazar|hajar|thousand|lakh|lac|sau)?\b",
                          re.I)
UPI = re.compile(r"\b[\w.\-]{2,}@(?:ok)?[a-z]{2,}\b(?!\.\w)", re.I)
OTP = re.compile(r"\bo\.?t\.?p\b\D{0,12}(\d(?:[ ,]?\d){3,7})|(\d(?:[ ,]?\d){3,7})\D{0,12}\botp\b", re.I)
ASLEEP = re.compile(
    r"\b(so (?:raha|rahi) tha|so (?:raha|rahi) thi|so gay[ai] tha|so gayi thi|soy[ai] hu[ai] tha|"
    r"phone (?:band|off|switch off|switched off) tha|was asleep|i was sleeping)\b|सो रहा था|सो रही थी", re.I)
CALL_TIME = re.compile(r"(\d{1,2})\s*baje\b.{0,25}?\bcall|\bcall\b.{0,25}?(\d{1,2})\s*baje", re.I)

MULT = {"k": 1_000, "hazaar": 1_000, "hazar": 1_000, "hajar": 1_000, "thousand": 1_000,
        "lakh": 100_000, "lac": 100_000, "sau": 100}
NUMBER_WORDS = {
    "ek": 1, "do": 2, "teen": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5, "chhe": 6, "chhah": 6,
    "saat": 7, "aath": 8, "nau": 9, "das": 10, "bees": 20, "pachees": 25, "pachchis": 25, "tees": 30,
    "chalees": 40, "chalis": 40, "pachaas": 50, "pachas": 50, "pachaa": 50, "sattar": 70, "assi": 80,
    "nabbe": 90, "dedh": 1.5, "dhai": 2.5, "dhaai": 2.5, "sava": 1.25, "saade": None,
}
WORD_AMOUNT = re.compile(
    r"\b(" + "|".join(sorted((w for w in NUMBER_WORDS if NUMBER_WORDS[w] is not None), key=len, reverse=True))
    + r")\s+(hazaar|hazar|hajar|lakh|lac|sau)\b", re.I)


def amount_in(text: str) -> Optional[tuple[float, str]]:
    m = WORD_AMOUNT.search(text)
    if m:
        return NUMBER_WORDS[m.group(1).lower()] * MULT[m.group(2).lower()], m.group(0)
    for m in DIGIT_AMOUNT.finditer(text):
        num = float(m.group(1).replace(",", ""))
        unit = (m.group(2) or "").lower()
        if unit:
            num *= MULT[unit]
        if num >= 1:
            return num, m.group(0).strip()
    return None


def _clause(text: str, start: int, end: int) -> tuple[int, int]:
    left = max(text.rfind(c, 0, start) for c in ",.;!?\n|") + 1
    rights = [i for i in (text.find(c, end) for c in ",.;!?\n|") if i != -1]
    return left, (min(rights) if rights else len(text))


def location_claims(text: str) -> list[Claim]:
    out: list[Claim] = []
    for hit in find_places(text):
        c_start, c_end = _clause(text, hit.start, hit.end)
        clause = text[c_start:c_end]
        if NEGATION.search(clause):
            continue
        explicit = bool(PRESENCE.search(clause)) and not hit.fuzzy
        out.append(Claim(kind="location", value=hit.place, quote=hit.words, explicit=explicit))
    return out


def regex_claims(ev: Event) -> list[Claim]:
    text = ev.text
    out: list[Claim] = location_claims(text)
    otp = OTP.search(text)
    if otp:
        code = re.sub(r"\D", "", otp.group(1) or otp.group(2))
        out.append(Claim(kind="otp_shared", value=code, quote=otp.group(0)))
    else:
        otp = spoken_otp(text)
        if otp:
            out.append(Claim(kind="otp_shared", value=otp[0], quote=otp[1], spoken=True))
    verb = SEND_VERB.search(text)
    verb_negated = bool(verb) and bool(NEGATION.search(text[slice(*_clause(text, verb.start(), verb.end()))]))
    if verb and not otp and not verb_negated:
        amt = amount_in(text)
        if amt:
            out.append(Claim(kind="amount_sent", value=str(int(round(amt[0]))), quote=amt[1]))
    for m in UPI.finditer(text):
        out.append(Claim(kind="upi_id", value=m.group(0).lower(), quote=m.group(0)))
    for heard, words in spoken_upi_ids(text):
        out.append(Claim(kind="upi_id", value=heard, quote=words, spoken=True))
    m = ASLEEP.search(text)
    if m:
        out.append(Claim(kind="asleep_or_away", value="asleep/away", quote=m.group(0)))
    m = CALL_TIME.search(text)
    if m:
        out.append(Claim(kind="call_time", value=m.group(1) or m.group(2), quote=m.group(0)))
    return out


def add_claims(events: list[Event]) -> None:
    """Fill in claims for everything people say: chat messages, call segments, and text/document lines."""
    for e in events:
        if ((e.source_kind == "chat" and e.type == "message")
                or e.source_kind == "audio"
                or (e.source_kind in ("text", "docx", "pdf") and e.type in ("text_line", "document_paragraph", "document_line"))):
            e.claims = regex_claims(e)
