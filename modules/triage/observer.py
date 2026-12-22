"""Observer: what do the records show? It looks for no new contradictions: modules/flags has found them.

It turns each flag into an observation with its sources, adds files that changed or could not be read, and takes one
more look when the Driver asks. It never says how urgent something is compared with something else.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta

from modules.timeline.time_normalizer import instant
from modules.triage import policy
from modules.triage.models import CaseContext, CaseEvent, CaseFlag, EvidenceRef, Observation, Recheck, RecheckRequest, SourceFile

DOUBTFUL = {"assumed", "assumed_zone", "ambiguous"}


class Case:
    """The context with its look-ups."""

    def __init__(self, context: CaseContext) -> None:
        self.context = context
        self.files: dict[str, SourceFile] = {f.evidence_id: f for f in context.files}
        self.events: dict[str, CaseEvent] = {e.event_id: e for e in context.events}

    def ref(self, e: CaseEvent) -> EvidenceRef:
        f = self.files.get(e.evidence_id)
        return EvidenceRef(evidence_id=e.evidence_id, event_id=e.event_id, transcript_id=e.transcript_id, source_pointer=e.pointer,
                           sha256=f.sha256 if f else None)

    def knows(self, ref: EvidenceRef) -> bool:
        """The reference leads to a record, or a file, that really is in the case."""
        if ref.event_id is None:
            return ref.evidence_id in self.files
        e = self.events.get(ref.event_id)
        return e is not None and e.evidence_id == ref.evidence_id and e.pointer == ref.source_pointer


def where(e: CaseEvent) -> str:
    p = e.pointer
    if p.get("line") is not None:
        return f"{p['file']} line {p['line']}"
    if p.get("row") is not None:
        return f"{p['file']} row {p['row']}"
    if p.get("audio_start") is not None:
        return f"{p['file']} at {p['audio_start']:.1f} s"
    return f"{p['file']} {p.get('segment') or ''}".strip()


class Observer:
    def observe(self, case: Case) -> tuple[list[Observation], list[str]]:
        """(observations, warnings). A flag whose records are not all in the case is reported, not guessed at."""
        found, warnings = [], []
        for f in case.context.files:
            if f.intact is False:
                found.append(self._about_file(case, f, "file_changed", f"{f.file} no longer matches the SHA-256 taken when it was stored."))
            elif f.problem:
                found.append(self._about_file(case, f, "file_not_read", f"{f.file}: {f.problem}"))
        seen: set[str] = set()
        for flag in case.context.flags:
            missing = [i for i in flag.event_ids if i not in case.events]
            if missing:
                warnings.append(f"{flag.flag_id} was left out: its record {', '.join(missing)} is not in this case.")
                continue
            o = self._from_flag(case, flag)
            if o.key in seen:
                continue
            seen.add(o.key)
            found.append(o)
        return [o.model_copy(update={"observation_id": f"OBS-{n:03d}"}) for n, o in enumerate(found, start=1)], warnings

    def _from_flag(self, case: Case, flag: CaseFlag) -> Observation:
        rule = policy.RULES.get(flag.rule, policy.UNKNOWN)
        events = [case.events[i] for i in flag.event_ids]
        impact, why = rule.impact, rule.why
        sums = [e.amount for e in events if e.amount]
        if sums and flag.rule not in ("repeated_sms", "missing_timestamp"):
            if max(sums) >= policy.LARGE_SUM:
                impact, why = min(100, impact + policy.LARGE_SUM_ADDS), f"{why}; the sum is large (Rs {max(sums):,.0f})"
            elif max(sums) < policy.SMALL_SUM:
                impact, why = impact - policy.SMALL_SUM_TAKES, f"{why}; the sum is small (Rs {max(sums):,.0f})"
        limits = [flag.not_shown] if flag.not_shown else []
        changed = [case.files[e.evidence_id].file for e in events if e.evidence_id in case.files and case.files[e.evidence_id].intact is False]
        if changed:
            limits.append(f"{', '.join(dict.fromkeys(changed))} changed after it was stored. Settle that first.")
        return Observation(
            observation_id="OBS-000", key=_key(case.context.case_id, flag.rule, *sorted(flag.event_ids)), rule=flag.rule, origin="existing_flag",
            flag_id=flag.flag_id, domains=rule.domains, category=rule.category, title=rule.title, description=flag.reason, impact=impact,
            impact_why=why, urgency=rule.urgency, evidence_strength=flag.support, evidence_refs=tuple(case.ref(e) for e in events), limitations=tuple(limits))

    def _about_file(self, case: Case, f: SourceFile, name: str, text: str) -> Observation:
        rule = policy.RULES[name]
        return Observation(
            observation_id="OBS-000", key=_key(case.context.case_id, name, f.evidence_id), rule=name, origin="rule", domains=rule.domains,
            category=rule.category, title=rule.title, description=text, impact=rule.impact, impact_why=rule.why, urgency=rule.urgency,
            evidence_strength=100, evidence_refs=(EvidenceRef(evidence_id=f.evidence_id, source_pointer={"file": f.file}, sha256=f.sha256),))

    # ---- the one extra look
    def recheck(self, request: RecheckRequest, case: Case, o: Observation) -> Observation:
        events = [case.events[r.event_id] for r in o.evidence_refs if r.event_id]
        outcome, limits, extra = {"verify_timestamp": self._times, "verify_source": self._speech,
                                  "check_corroboration": self._same_facts_elsewhere}[request.check](case, events)
        return o.model_copy(update={
            "recheck": Recheck(check=request.check, asked_because=request.reason, outcome=outcome, new_evidence=tuple(e.event_id for e in extra)),
            "limitations": tuple(dict.fromkeys([*o.limitations, *limits])),
            "evidence_refs": (*o.evidence_refs, *(case.ref(e) for e in extra))})

    def _times(self, case: Case, events: list[CaseEvent]):
        said = {"ambiguous": "the day and month may be swapped"}
        doubtful = [e for e in events if e.time_status in DOUBTFUL]
        lines = [f"{where(e)}: {said.get(e.time_status, 'the time zone is assumed, not stated')}" for e in doubtful]
        times = sorted(instant(e.time_utc) for e in events if e.time_utc)
        gap = f" The records are {_span(times[-1] - times[0])} apart; a wrong time zone would move them by hours." if len(times) > 1 else ""
        return f"{'; '.join(lines)}.{gap}", ["Confirm the time of " + ", ".join(where(e) for e in doubtful) + " on the device before relying on the order."], []

    def _speech(self, case: Case, events: list[CaseEvent]):
        heard = [e for e in events if e.kind in ("audio", "video")]
        places = ", ".join(where(e) for e in heard)
        return f"The words come from speech recognition ({places}).", [f"Listen to {places}: names, codes and UPI IDs are often misheard."], []

    def _same_facts_elsewhere(self, case: Case, events: list[CaseEvent]):
        """The same UPI ID or the same sum in a file that is not part of the finding, within a day of it."""
        used = {e.evidence_id for e in events}
        ids = {i.lower() for e in events for i in e.upi_ids}
        sums = {round(e.amount) for e in events if e.amount and e.amount >= policy.SMALL_SUM}
        times = [instant(e.time_utc) for e in events if e.time_utc]
        extra, files = [], set()
        for e in case.context.events:
            if e.evidence_id in used or e.evidence_id in files or not e.time_utc or not times:
                continue
            if not min(times) - timedelta(hours=policy.NEAR_HOURS) <= instant(e.time_utc) <= max(times) + timedelta(hours=policy.NEAR_HOURS):
                continue
            if {i.lower() for i in e.upi_ids} & ids or (e.amount and round(e.amount) in sums) or _sums_in(e.text) & sums:
                extra.append(e)
                files.add(e.evidence_id)
        if not extra:
            return "No other file names the same UPI ID or sum within a day.", [], []
        return "The same UPI ID or sum is also in " + ", ".join(where(e) for e in extra) + ".", [], extra


MONEY = re.compile(r"(?:₹|rs\.?|inr)\s?([\d,]+)(?:\.\d+)?", re.I)


def _sums_in(text: str) -> set[int]:
    return {int(n) for m in MONEY.finditer(text) if (n := m.group(1).replace(",", ""))}


def _key(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def _span(gap: timedelta) -> str:
    s = int(gap.total_seconds())
    return f"{s} s" if s < 60 else f"{s // 60} min" if s < 3600 else f"{s // 3600} h {s % 3600 // 60} min" if s < 86400 else f"{s // 86400} days"


def independent_files(case: Case, refs: tuple[EvidenceRef, ...]) -> int:
    """How many separate sources stand behind this? The same bytes twice, or the same message in two exports, are one."""
    sources: list[set] = []
    by_file: dict[str, set] = {}
    for r in refs:
        marks = by_file.setdefault(r.evidence_id, {("file", r.sha256 or r.evidence_id)})
        e = case.events.get(r.event_id or "")
        if e is not None and e.text.strip():
            marks.add(("record", e.kind, e.sender, e.time_utc, e.text))
    for marks in by_file.values():
        same = [s for s in sources if s & marks]
        sources = [s for s in sources if s not in same] + [set().union(marks, *same)]
    return len(sources)
