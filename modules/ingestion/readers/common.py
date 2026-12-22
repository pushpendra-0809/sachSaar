"""Helpers shared by the parsers."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from modules.timeline.models import CaseSettings, SourceMeta

AMOUNT = re.compile(r"(?:Rs\.?|INR|₹)\s?([\d,]+(?:\.\d+)?)", re.I)
HINGLISH_WORDS = {
    "hai", "hoon", "hu", "hun", "mein", "me", "kya", "nahi", "nahin", "bhej", "bhai", "yaar", "kar", "karo",
    "diye", "aap", "haan", "abhi", "kal", "kl", "acha", "accha", "theek", "mat", "ke", "ka", "ki", "bol",
    "raha", "rahi", "tha", "thi", "ji", "hain", "kuch", "bas", "paisa", "paise", "bhejo", "karna",
}


@dataclass
class ParseContext:
    case_id: str
    evidence_id: str
    display_name: str
    path: Path
    meta: SourceMeta
    settings: CaseSettings
    log: list[str] = field(default_factory=list)

    def event_id(self, suffix: str) -> str:
        return f"{self.evidence_id}-{suffix}"


def detect_language(text: str) -> str:
    deva = sum(1 for c in text if "\u0900" <= c <= "\u097f")
    letters = sum(1 for c in text if c.isalpha())
    if letters and deva / letters > 0.5:
        return "hi"
    words = set(re.findall(r"[a-z]+", text.lower()))
    if deva or words & HINGLISH_WORDS:
        return "hinglish"
    return "en" if letters else "unknown"


def parse_amount(text: str) -> float | None:
    m = AMOUNT.search(text)
    return float(m.group(1).replace(",", "")) if m else None


def read_text(path: Path) -> str:
    data = path.read_bytes()
    for enc in ("utf-8-sig", "utf-16"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")
