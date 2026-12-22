"""Merge every source into one ordered timeline.

Events with a time are ordered by UTC. Events with no readable time are kept in a separate
"undated" lane, never dropped and never given an invented time. A date-sanity check marks a
source whose dates sit far from all the others (typically a month-first export read
day-first) as "ambiguous" and sends its events to review.

No record is lost in the merge. The same record delivered twice is kept once; two different
records under one ID are both kept, the later one renamed and sent to review. Both are noted.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from itertools import combinations

from modules.timeline.time_normalizer import instant
from modules.timeline.models import Event

SANITY_DAYS = 30


@dataclass
class Timeline:
    timed: list[Event] = field(default_factory=list)
    undated: list[Event] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)  # date problems only
    notes: list[str] = field(default_factory=list)     # repeated IDs and overlapping exports

    @property
    def all(self) -> list[Event]:
        return self.timed + self.undated


def date_sanity(events: list[Event]) -> dict[str, str]:
    by_file: dict[str, list[datetime]] = defaultdict(list)
    for e in events:
        if e.time_utc:
            by_file[e.source.evidence_id].append(instant(e.time_utc))
    if len(by_file) < 3:
        return {}
    mids = {f: sorted(ts)[len(ts) // 2] for f, ts in by_file.items()}
    ordered = sorted(mids.values())
    ref = ordered[(len(ordered) - 1) // 2]
    out = {}
    for f, mid in mids.items():
        gap = abs((mid - ref).days)
        if gap > SANITY_DAYS:
            out[f] = (f"dates centre on {mid:%d %b %Y}, {gap} days from the other sources. "
                      f"Check the day/month order for this source.")
    return out


def unique_ids(events: list[Event], notes: list[str]) -> list[Event]:
    """Event IDs are how flags, decisions and the source viewer find a record, so each must name exactly one."""
    seen: dict[str, Event] = {}
    out = []
    for e in events:
        first = seen.get(e.event_id)
        if first is not None and first == e:
            notes.append(f"{e.event_id}: the same record was delivered more than once and is kept once.")
            continue
        if first is not None:
            n = 2
            while f"{e.event_id}~{n}" in seen:
                n += 1
            new_id = f"{e.event_id}~{n}"
            notes.append(f"{e.event_id}: two different records share this ID. Both are kept; "
                         f"{e.source.label()} is now {new_id} and needs review.")
            e = e.model_copy(update={"event_id": new_id, "needs_review": True})
        seen[e.event_id] = e
        out.append(e)
    return out


def overlapping_exports(events: list[Event]) -> list[str]:
    """Two exports of the same chat or mailbox repeat every message they share. One note per pair of files."""
    copies: dict[tuple, dict[str, str]] = defaultdict(dict)
    for e in events:
        if e.time_utc and e.text.strip():
            copies[(e.source_kind, e.sender, instant(e.time_utc), e.text)][e.source.evidence_id] = e.source.file
    pairs = Counter(pair for files in copies.values() for pair in combinations(sorted(files.items()), 2))
    return [f"{a} and {b}: {n} identical record(s) (same sender, time and text). All are kept; "
            f"a finding may appear once per copy." for ((_, a), (_, b)), n in sorted(pairs.items())]


def build_timeline(events: list[Event]) -> Timeline:
    tl = Timeline()
    events = unique_ids(events, tl.notes)
    tl.notes += overlapping_exports(events)
    suspicious = date_sanity(events)
    names = {e.source.evidence_id: e.source.file for e in events}
    for evidence_id, why in suspicious.items():
        tl.warnings.append(f"{names[evidence_id]}: {why}")
    for e in events:
        if e.source.evidence_id in suspicious and e.time_utc:
            e.time_status = "ambiguous"
            e.needs_review = True
    tl.timed = sorted((e for e in events if e.time_utc), key=lambda e: (instant(e.time_utc), e.event_id))
    tl.undated = sorted((e for e in events if not e.time_utc), key=lambda e: e.event_id)
    return tl
