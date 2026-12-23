"""The case word list: names, places and special words that the speech model may write wrongly.

It only suggests. The transcript stays as it was heard, and a person decides."""

from __future__ import annotations

import re
import unicodedata

from rapidfuzz.distance import Levenshtein

ALIKE = 0.75      # how much of the letters must agree
SHORTEST = 4      # shorter words are too easily mistaken for other words
_SAME = str.maketrans({"ी": "ि", "ू": "ु", "ई": "इ", "ऊ": "उ", "ँ": "ं", "़": None, "\u200c": None, "\u200d": None})


def _sound(text: str) -> str:
    """Letters that sound nearly the same are written the same way, and spaces do not count."""
    text = unicodedata.normalize("NFD", text).translate(_SAME)
    return re.sub(r"[ङञणनम]्(?=[क-भ])", "ं", re.sub(r"[^\w\u0900-\u097F]", "", text)).lower()


def read_list(text: str) -> list[str]:
    """One word or name on each line, or separated by commas."""
    return list(dict.fromkeys(" ".join(w.split()) for w in re.split(r"[\n,;]", unicodedata.normalize("NFC", text)) if w.strip()))


def suggest(text: str, words: list[str]) -> tuple[str, list[tuple[str, str]]]:
    """The text with listed words put in, and each change as (heard, listed)."""
    heard, found = text.split(), []
    for word in words:
        want, size = _sound(word), len(word.split())
        if len(want) < SHORTEST:
            continue
        for n in {max(1, size - 1), size, size + 1}:
            for i in range(len(heard) - n + 1):
                part = " ".join(heard[i:i + n])
                got = _sound(part)
                alike = Levenshtein.normalized_similarity(got, want)
                if alike >= ALIKE and got[:1] == want[:1]:
                    found.append((unicodedata.normalize("NFC", part) == word, alike, -n, i, i + n, part, word))
    taken, changes = set(), []
    for same, _, _, i, j, part, word in sorted(found, reverse=True):  # exact words first, then the closest
        if taken.isdisjoint(range(i, j)):
            taken.update(range(i, j))
            if not same:
                changes.append((i, j, part, word))
    for i, j, _, word in sorted(changes, reverse=True):
        heard[i:j] = [word]
    return " ".join(heard), [(part, word) for _, _, part, word in sorted(changes)]
