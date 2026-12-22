"""Time normalisation. Store UTC, show IST, keep the raw text, never guess silently.

Every parser sends its raw time string here with the source's time zone. The result
says whether the time is exact, missing, or rests on an unconfirmed zone. A UTC and an
IST record of the same moment end up with the same time_utc, so time-zone differences
can never turn into flags.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

UTC = ZoneInfo("UTC")
IST = ZoneInfo("Asia/Kolkata")

CHAT_FORMATS = [
    "%d/%m/%y, %I:%M %p",
    "%d/%m/%Y, %I:%M %p",
    "%d/%m/%y, %H:%M",
    "%d/%m/%Y, %H:%M",
    "%d/%m/%Y, %H:%M:%S",
    "%d/%m/%y, %H:%M:%S",
    "%d/%m/%Y, %I:%M:%S %p",
    "%d/%m/%y, %I:%M:%S %p",
]
CHAT_FORMATS_MDY = [f.replace("%d/%m", "%m/%d") for f in CHAT_FORMATS]
TABLE_FORMATS = [
    "%d-%m-%Y %H:%M:%S",
    "%d-%m-%Y %H:%M",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%d-%m-%Y %I:%M:%S %p",
    "%d-%m-%Y %I:%M %p",
    "%d/%m/%Y %I:%M:%S %p",
    "%d/%m/%Y %I:%M %p",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
    "%d.%m.%Y %H:%M:%S",
    "%d.%m.%Y %H:%M",
] + [f"%d{sep}%b{sep}{year} {clock}" for sep in "- " for year in ("%Y", "%y")  # 12-Mar-2026, 12 Mar 26
     for clock in ("%H:%M:%S", "%H:%M", "%I:%M:%S %p", "%I:%M %p")]
# A numeric date with a two-digit year is left out on purpose: in "26-03-12" the year could be either end.
EPOCH_S = range(946_684_800, 4_102_444_800)  # 2000 to 2100: Indian mobile numbers (6 to 9 billion) fall outside


@dataclass(frozen=True)
class NormalizedTime:
    raw: str
    utc: Optional[str]
    ist: Optional[str]
    status: str

    @property
    def dt_utc(self) -> Optional[datetime]:
        return datetime.fromisoformat(self.utc) if self.utc else None


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as err:
        raise ValueError(f"unknown time zone {name!r}") from err


def _clean(raw: str) -> str:
    return (raw.strip().replace("\u202f", " ").replace("\u200e", "").replace("\xa0", " ")
            .replace("a.m.", "am").replace("p.m.", "pm"))


def from_aware(dt: Optional[datetime], raw: str, zone_confirmed: bool = True) -> NormalizedTime:
    if dt is None:
        return NormalizedTime(raw=raw, utc=None, ist=None, status="missing")
    u = dt.astimezone(UTC)
    return NormalizedTime(raw=raw, utc=u.isoformat(), ist=u.astimezone(IST).isoformat(),
                          status="exact" if zone_confirmed else "assumed")


def parse_local(raw: str, formats: list[str], tz_name: str, zone_confirmed: bool = True) -> NormalizedTime:
    """Parse a time written in a device's local zone."""
    cleaned = _clean(raw or "")
    if not cleaned:
        return from_aware(None, raw or "")
    if len(cleaned) == 10 and cleaned.isdecimal() and int(cleaned) in EPOCH_S:
        return from_aware(datetime.fromtimestamp(int(cleaned), tz=UTC), raw)
    iso = _try_iso(cleaned)
    if iso is not None:
        if iso.tzinfo is None:
            iso = iso.replace(tzinfo=zone(tz_name))
            return from_aware(iso, raw, zone_confirmed)
        return from_aware(iso, raw, True)
    for fmt in formats:
        try:
            naive = datetime.strptime(cleaned.upper() if "%p" in fmt else cleaned, fmt)
        except ValueError:
            continue
        return from_aware(naive.replace(tzinfo=zone(tz_name)), raw, zone_confirmed)
    return from_aware(None, raw)


def _try_iso(text: str) -> Optional[datetime]:
    if len(text) < 16 or text[4] != "-" or text[10] not in "T ":
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def instant(iso: str) -> datetime:
    """The moment an ISO time stands for, in UTC. Compare these, never the strings: "10:42+05:30" is before
    "06:00+00:00". A time without an offset is read as UTC, the zone the contract names for time_utc."""
    dt = datetime.fromisoformat(iso)
    return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).astimezone(UTC)


def parse_epoch_ms(raw: str) -> NormalizedTime:
    try:
        return from_aware(datetime.fromtimestamp(int(raw.strip()) / 1000, tz=UTC), raw)
    except (ValueError, OverflowError, OSError):
        return from_aware(None, raw)


def parse_email_date(raw: str) -> NormalizedTime:
    """RFC 2822 Date header: it carries its own offset, so no zone is assumed."""
    try:
        dt = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        return from_aware(None, raw or "")
    if dt is None:
        return from_aware(None, raw or "")
    if dt.tzinfo is None:
        return from_aware(dt.replace(tzinfo=UTC), raw, zone_confirmed=False)
    return from_aware(dt, raw)


def is_epoch_ms(raw: str) -> bool:
    s = (raw or "").strip()
    return s.isdigit() and len(s) >= 12


def ist_label(iso: Optional[str]) -> str:
    if not iso:
        return "no time"
    return datetime.fromisoformat(iso).astimezone(IST).strftime("%d %b %Y %H:%M:%S IST")


def ist_short(iso: Optional[str]) -> str:
    if not iso:
        return "no time"
    return datetime.fromisoformat(iso).astimezone(IST).strftime("%d %b %H:%M IST")
