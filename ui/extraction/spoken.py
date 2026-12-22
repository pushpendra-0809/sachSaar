"""UPI IDs and OTPs read aloud: "r b i dot safe, at the rate, ok icici", "OTP hai saat teen nau ek".

Words are written as symbols and digits, and nothing else. A misheard word is never corrected: an ID stays
as it was heard, and a code with a word that is not a digit word is not read at all.
"""
from __future__ import annotations

import re
from typing import Iterator, Optional

from rapidfuzz import fuzz

DIGITS = {
    "zero": "0", "shunya": "0", "ek": "1", "one": "1", "do": "2", "two": "2", "teen": "3", "three": "3",
    "char": "4", "chaar": "4", "four": "4", "paanch": "5", "panch": "5", "five": "5", "chhe": "6", "chhah": "6",
    "che": "6", "six": "6", "saat": "7", "seven": "7", "aath": "8", "eight": "8", "nau": "9", "nine": "9",
}
SYMBOLS = {"dot": ".", "underscore": "_", "dash": "-", "hyphen": "-"}
PROVIDERS = {"ybl", "ibl", "axl", "upi", "paytm", "apl", "yapl", "okicici", "okaxis", "oksbi", "okhdfcbank", "sbi",
             "icici", "axisbank", "hdfcbank", "ptyes", "ptsbi", "ptaxis", "pthdfc", "waicici", "wasbi", "waaxis", "wahdfcbank"}
EVERYDAY_NAMES = {"paytm", "upi", "sbi", "icici"}  # also ordinary words: "at the rate sbi loan"
# Words that end an ID on either side. "do" is here because next to an ID it nearly always means "give".
NOT_ID = {"hai", "hain", "is", "id", "upi", "upid", "ka", "ki", "ke", "ko", "pe", "par", "per", "mein", "me", "se", "to", "on",
          "my", "mera", "meri", "ye", "yeh", "wo", "woh", "isme", "ispe", "bhejo", "bhej", "karo", "kar", "do", "send",
          "note", "jaldi", "theek", "sir", "madam", "ji", "aur", "and", "the", "interest", "loan", "percent"}

TOKEN = re.compile(r"[a-z0-9]+", re.I)
AT = re.compile(r"\bat\s+the\s+rate\b(?:\s+of\b)?", re.I)
ID_CUE = re.compile(r"\bupi\s*i?d\b|\bu\s*p\s*i\b(?=\s*i\s*d\b)", re.I)
OTP_WORD = re.compile(r"\bo[.\s]?t[.\s]?p\b", re.I)
DIGIT_RUN = re.compile(r"\b(?:" + "|".join(sorted(DIGITS, key=len, reverse=True)) + r"|\d)\b"
                       r"(?:[\s,]+(?:" + "|".join(sorted(DIGITS, key=len, reverse=True)) + r"|\d)\b)*", re.I)
GAP = re.compile(r"[\s,:.]*(?:(?:hai|is)\b)?[\s,:.]*", re.I)
SAME_WHEN_HEARD = 80  # rapidfuzz ratio, 0 to 100


def spoken_upi_ids(text: str) -> Iterator[tuple[str, str]]:
    """(ID as heard, exact source words) for every UPI ID read aloud."""
    for anchor in AT.finditer(text):
        cued = bool(ID_CUE.search(text))
        left = _left(text[:anchor.start()])
        right = _right(text, anchor.end(), cued)
        if left and right:
            (start, name), (end, provider) = left, right
            if provider in EVERYDAY_NAMES and not cued and name.isalnum():
                continue
            yield f"{name}@{provider}", text[start:end]


def _left(before: str) -> Optional[tuple[int, str]]:
    parts: list[str] = []
    edge = len(before.rstrip(" ,"))
    start = edge
    for tok in reversed(list(TOKEN.finditer(before))):
        word = tok.group(0).lower()
        if before[tok.end():edge].strip() or word in NOT_ID:
            break
        parts.insert(0, SYMBOLS.get(word) or DIGITS.get(word) or word)
        start = edge = tok.start()
    name = "".join(parts)
    return (start, name) if len(name) >= 2 and name[0].isalnum() and name[-1].isalnum() else None


def _right(text: str, pos: int, cued: bool) -> Optional[tuple[int, str]]:
    toks: list[re.Match] = []
    edge = pos
    for tok in TOKEN.finditer(text, pos):
        gap = text[edge:tok.start()]
        if (gap.strip() if toks else gap.strip(" ,")) or len(toks) == 10:
            break
        toks.append(tok)
        edge = tok.end()
    words = ["ok" if t.group(0).lower() == "okay" else t.group(0).lower() for t in toks]
    if "dot" in words[:4]:  # "gmail dot com": an e-mail address
        return None
    for n in range(len(words), 0, -1):
        if "".join(words[:n]) in PROVIDERS:
            return toks[n - 1].end(), "".join(words[:n])
    # Not a provider we know, perhaps misheard: keep it only where the speaker said it is a UPI ID.
    heard = words[:next((i for i, w in enumerate(words) if w in NOT_ID), len(words))][:3]
    if not cued or not heard or any(w in DIGITS or not w.isalpha() for w in heard):
        return None
    return toks[len(heard) - 1].end(), "".join(heard)


def spoken_otp(text: str) -> Optional[tuple[str, str]]:
    """(digits, exact source words) for a 4 to 8 digit code next to the word OTP."""
    for otp in OTP_WORD.finditer(text):
        for run in DIGIT_RUN.finditer(text):
            code = "".join(DIGITS.get(w.lower(), w) for w in TOKEN.findall(run.group(0)))
            if not 4 <= len(code) <= 8:
                continue
            if run.start() >= otp.end() and GAP.fullmatch(text, otp.end(), run.start()):
                # "OTP do, ..." usually means "give the OTP". Read it as a 2 only in a full six-digit code.
                if re.fullmatch(r"\s*", text[otp.end():run.start()]) and run.group(0).lower().startswith("do") \
                        and len(code) != 6:
                    continue
                return code, text[otp.start():run.end()]
            if run.end() <= otp.start() and GAP.fullmatch(text, run.end(), otp.start()):
                return code, text[run.start():otp.end()]
    return None


def may_be_same_id(heard: str, written: str) -> bool:
    """Could the written ID be the one that was read aloud, allowing for mishearing?"""
    plain = [re.sub(r"[^a-z0-9]", "", s.lower()) for s in (heard, written)]
    return fuzz.ratio(*plain) >= SAME_WHEN_HEARD
