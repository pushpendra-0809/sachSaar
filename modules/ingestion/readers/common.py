"""Helpers shared by the parsers."""
from __future__ import annotations

import codecs
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Optional, TextIO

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
    stream: Optional[TextIO] = None  # the open file, so a long read can report how far it has come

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


# ---- the same text, read a piece at a time ---------------------------------------------------------------------
PIECE = 1 << 20
LONGEST_LINE = 8 << 20  # characters; a text export has no such line, a binary file named .txt may


def text_encoding(path: Path) -> tuple[str, str]:
    """(encoding, error handling) that read_text would use, found without holding the file in memory."""
    for enc in ("utf-8-sig", "utf-16"):
        decoder = codecs.getincrementaldecoder(enc)()
        try:
            with open(path, "rb") as f:
                while piece := f.read(PIECE):
                    decoder.decode(piece)
            decoder.decode(b"", final=True)
            return enc, "strict"
        except UnicodeError:
            continue
    return "utf-8", "replace"


def open_text(path: Path) -> TextIO:
    """Lines end only at "\n" and nothing is translated, as csv.reader over io.StringIO sees them."""
    enc, errors = text_encoding(path)
    return open(path, encoding=enc, errors=errors, newline="\n")


def iter_lines(path: Path, ctx: Optional[ParseContext] = None) -> Iterator[str]:
    """The lines of read_text(path).splitlines(), one at a time, so line numbers stay the same."""
    with open_text(path) as f:
        if ctx is not None:
            ctx.stream = f
        rest = ""
        while piece := f.read(PIECE):
            lines = (rest + piece).splitlines(keepends=True)
            rest = lines.pop()  # may be cut short, or end in the first half of "\r\n"
            if len(rest) > LONGEST_LINE:
                raise ValueError(f"a line is longer than {LONGEST_LINE:,} characters; this is not a text export")
            for line in lines:
                yield line.splitlines()[0]
        yield from rest.splitlines()
