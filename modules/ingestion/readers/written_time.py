"""A full date and clock time written inside a page or a picture. Anything less is not a time.

"18 Mar 2026, 10:37 am" is read. "10:37", "yesterday" and "18/03/26" are not: the first two are incomplete, and
the last could be read more than one way. A zone is hardly ever written, so most results are "assumed". One that is
written right after the time (UTC, GMT, IST, Z, +05:30) is used.
"""
from __future__ import annotations

import re
from typing import Optional

from modules.timeline.models import SourceMeta
from modules.timeline.time_normalizer import TABLE_FORMATS, NormalizedTime, parse_local

CLOCK = r"(\d{1,2}:\d{2}(?::\d{2})?(?:\s?[ap]\.?m\b\.?)?)"
JOIN = r"(?:\s*[,|•·T-]\s*|\s+(?:at\s+)?)"
NAMED = re.compile(r"(?<!\d)(\d{1,2})[\s-]([A-Za-z]{3})[a-z]*\.?,?[\s-](20\d{2})" + JOIN + CLOCK, re.I)
NUMERIC = re.compile(r"(?<!\d)(\d{1,2})([/.-])(\d{1,2})\2(20\d{2})" + JOIN + CLOCK, re.I)
ISO = re.compile(r"(?<!\d)(20\d{2}-\d{2}-\d{2})[T ](\d{2}:\d{2}(?::\d{2})?)")


ZONE_AFTER = re.compile(r"\s*(?:(Z|UTC|GMT)\b|(IST)\b|([+-]\d{2}):?(\d{2})(?!\d))")


def _clock(text: str) -> str:
    return re.sub(r"\s*([ap])\.?m\.?$", r" \1m", text.strip(), flags=re.I)


def written_times(text: str, meta: SourceMeta) -> list[NormalizedTime]:
    found = [(m, f"{m.group(1)} {m.group(2)} {m.group(3)} {_clock(m.group(4))}") for m in NAMED.finditer(text)]
    found += [(m, f"{m.group(1)} {m.group(2)}:00"[:19]) for m in ISO.finditer(text)]
    if meta.date_order == "DMY":  # a month-first page would be misread, so its numeric dates are left alone
        found += [(m, f"{m.group(1)}/{m.group(3)}/{m.group(4)} {_clock(m.group(5))}") for m in NUMERIC.finditer(text)]
    out = []
    for m, plain in sorted(found, key=lambda f: f[0].start()):
        words, zone, sure = m.group(0), meta.timezone, meta.timezone_confirmed
        after = ZONE_AFTER.match(text, m.end())
        if after:
            words += after.group(0)
            sure = True
            zone = "UTC" if after.group(1) else "Asia/Kolkata"
        if after and after.group(3):
            naive = parse_local(plain, TABLE_FORMATS, "UTC")
            t = parse_local(f"{naive.utc[:19]}{after.group(3)}:{after.group(4)}", [], "UTC") if naive.utc else naive
        else:
            t = parse_local(plain, TABLE_FORMATS, zone, sure)
        if t.utc is not None:
            out.append(NormalizedTime(raw=words, utc=t.utc, ist=t.ist, status=t.status))
    return out


def single_time(text: str, meta: SourceMeta) -> Optional[NormalizedTime]:
    """The time, when the text states exactly one. With two there is no telling which one is meant."""
    times = written_times(text, meta)
    return times[0] if len({t.utc for t in times}) == 1 else None
