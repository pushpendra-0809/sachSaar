"""Place gazetteer with Hinglish, Hindi and common misspellings.

Extend PLACES for new synthetic cases. Fuzzy matching (RapidFuzz) catches typos such as
"Dehli" or "Mumbay"; a fuzzy hit is marked as such so it is never treated as exact.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from rapidfuzz import fuzz

PLACES: dict[str, list[str]] = {
    "Delhi": ["delhi", "dilli", "new delhi", "dehli", "दिल्ली"],
    "Mumbai": ["mumbai", "bombay", "bambai", "मुंबई", "मुम्बई"],
    "Noida": ["noida", "नोएडा"],
    "Gurugram": ["gurugram", "gurgaon", "गुड़गांव", "गुरुग्राम"],
    "Pune": ["pune", "poona", "पुणे"],
    "Bengaluru": ["bengaluru", "bangalore", "बेंगलुरु"],
    "Kolkata": ["kolkata", "calcutta", "कोलकाता"],
    "Chennai": ["chennai", "madras", "चेन्नई"],
    "Hyderabad": ["hyderabad", "हैदराबाद"],
    "Jaipur": ["jaipur", "जयपुर"],
    "Lucknow": ["lucknow", "लखनऊ"],
    "Ghaziabad": ["ghaziabad", "गाज़ियाबाद", "गाजियाबाद"],
}
_ALIAS = {alias: canon for canon, aliases in PLACES.items() for alias in aliases}
_TOKEN = re.compile(r"[\wऀ-ॿ]+")
_EDGE = r"[\wऀ-ॿ]"


@dataclass(frozen=True)
class PlaceHit:
    place: str
    words: str
    start: int
    end: int
    fuzzy: bool


def find_places(text: str, fuzzy_threshold: int = 88) -> list[PlaceHit]:
    hits: list[PlaceHit] = []
    taken: list[tuple[int, int]] = []
    for alias, canon in sorted(_ALIAS.items(), key=lambda kv: -len(kv[0])):
        for m in re.finditer(rf"(?<!{_EDGE}){re.escape(alias)}(?!{_EDGE})", text, re.I):
            if any(m.start() < e and s < m.end() for s, e in taken):
                continue
            taken.append((m.start(), m.end()))
            hits.append(PlaceHit(canon, m.group(0), m.start(), m.end(), False))
    for m in _TOKEN.finditer(text):
        tok = m.group(0).lower()
        if len(tok) < 4 or any(m.start() < e and s < m.end() for s, e in taken):
            continue
        best: Optional[tuple[str, float]] = None
        for alias, canon in _ALIAS.items():
            score = fuzz.ratio(tok, alias)
            if score >= fuzzy_threshold and (best is None or score > best[1]):
                best = (canon, score)
        if best:
            taken.append((m.start(), m.end()))
            hits.append(PlaceHit(best[0], m.group(0), m.start(), m.end(), True))
    return sorted(hits, key=lambda h: h.start)


def find_place(text: str) -> Optional[PlaceHit]:
    hits = find_places(text)
    return hits[0] if hits else None


def canonical(name: str) -> Optional[str]:
    hit = find_place(name)
    return hit.place if hit else None
