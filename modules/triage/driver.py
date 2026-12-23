"""Driver: what should a person check next, and why? It reads observations, never the evidence itself, and takes no action."""
from __future__ import annotations

from typing import Optional

from modules.triage import policy
from modules.triage.models import CaseContext, Observation, Recommendation, RecheckRequest
from modules.triage.observer import DOUBTFUL, Case, independent_files
from modules.triage.scoring import score


class _LinkIndex:
    """Per-case inverted index built fresh from the current observation list (no global state)."""

    __slots__ = ("by_event", "by_evidence", "file_changed_by_evidence", "by_id", "order")

    def __init__(self, observations: list[Observation]) -> None:
        self.by_event: dict[str, set[str]] = {}
        self.by_evidence: dict[str, set[str]] = {}
        self.file_changed_by_evidence: dict[str, set[str]] = {}
        self.by_id: dict[str, Observation] = {}
        self.order: dict[str, int] = {}
        for pos, obs in enumerate(observations):
            oid = obs.observation_id
            if oid not in self.by_id:
                self.by_id[oid] = obs
                self.order[oid] = pos
            for ref in obs.evidence_refs:
                if ref.event_id:
                    self.by_event.setdefault(ref.event_id, set()).add(oid)
                self.by_evidence.setdefault(ref.evidence_id, set()).add(oid)
            if obs.rule == "file_changed" and obs.evidence_refs:
                self.file_changed_by_evidence.setdefault(obs.evidence_refs[0].evidence_id, set()).add(oid)


def build_link_index(observations: list[Observation]) -> _LinkIndex:
    """Build an immutable per-call inverted index for fast relationship lookup."""
    return _LinkIndex(observations)


class Driver:
    def request_recheck(self, o: Observation, case: Case) -> Optional[RecheckRequest]:
        """The most useful single extra look, or None. A doubtful time or word matters more than another source."""
        events = [case.events[r.event_id] for r in o.evidence_refs if r.event_id]
        if len(events) > 1 and any(e.time_status in DOUBTFUL for e in events):
            return RecheckRequest(observation_id=o.observation_id, check="verify_timestamp", reason="The finding depends on the order of records, and a time is not certain.")
        if any(e.unsure_speech or e.kind in ("audio", "video") for e in events):
            return RecheckRequest(observation_id=o.observation_id, check="verify_source", reason="Part of the finding was heard by speech recognition.")
        if len(events) > 1 and independent_files(case, o.evidence_refs) < 3 and any(e.upi_ids or e.amount for e in events):
            return RecheckRequest(observation_id=o.observation_id, check="check_corroboration", reason="Fewer than three separate files support the finding.")
        return None

    def provisional(
        self,
        o: Observation,
        observations: list[Observation],
        case: Case,
        index: Optional[_LinkIndex] = None,
    ) -> float:
        return score(self._values(o, observations, case, index))[0]

    def prioritise(self, observations: list[Observation], case: Case) -> list[Recommendation]:
        index = build_link_index(observations)
        out = []
        for o in observations:
            linked = self._linked(o, observations, index)
            total, priority, raised, lines = score(self._values(o, observations, case, index, linked))
            action = policy.RULES.get(o.rule, policy.UNKNOWN).action
            if o.recheck and o.recheck.check == "verify_source":
                action = "Listen to the recording first. " + action
            if o.recheck and o.recheck.check == "verify_timestamp":
                action = "Confirm the uncertain time first. " + action
            override_reason = (
                f"Raised to P1 because impact ({o.impact}) >= {policy.RAISE_IMPACT} "
                f"and urgency ({o.urgency}) >= {policy.RAISE_URGENCY} "
                "(does not imply factual certainty)."
                if raised
                else None
            )
            out.append((-total, -o.impact, o.key, dict(
                observation_id=o.observation_id, key=o.key, priority=priority, priority_score=total, raised=raised,
                urgency_override_reason=override_reason, score=lines,
                reason=self._reason(o, priority, raised, lines), recommended_action=action,
                check_together=tuple(p.observation_id for p in linked), evidence_refs=o.evidence_refs)))
        return [Recommendation(recommendation_id=f"REC-{n:03d}", **fields) for n, (*_, fields) in enumerate(sorted(out, key=lambda r: r[:3]), start=1)]

    @staticmethod
    def _linked(
        o: Observation,
        observations: list[Observation],
        index: Optional[_LinkIndex] = None,
    ) -> list[Observation]:
        mine = {r.event_id for r in o.evidence_refs if r.event_id}
        files = {r.evidence_id for r in o.evidence_refs}
        if index is None:
            return [p for p in observations if p is not o and p.observation_id != o.observation_id and (
                mine & {r.event_id for r in p.evidence_refs if r.event_id}
                or (p.rule == "file_changed" and p.evidence_refs[0].evidence_id in files)
                or (o.rule == "file_changed" and o.evidence_refs[0].evidence_id in {r.evidence_id for r in p.evidence_refs}))]
        candidates: set[str] = set()
        for eid in mine:
            matched = index.by_event.get(eid)
            if matched:
                candidates.update(matched)
        for ev_id in files:
            fc = index.file_changed_by_evidence.get(ev_id)
            if fc:
                candidates.update(fc)
        if o.rule == "file_changed" and o.evidence_refs:
            by_ev = index.by_evidence.get(o.evidence_refs[0].evidence_id)
            if by_ev:
                candidates.update(by_ev)
        candidates.discard(o.observation_id)
        if not candidates:
            return []
        return [index.by_id[oid] for oid in sorted(candidates, key=index.order.__getitem__)]

    def _values(
        self,
        o: Observation,
        observations: list[Observation],
        case: Case,
        index: Optional[_LinkIndex] = None,
        linked: Optional[list[Observation]] = None,
    ) -> dict[str, tuple[int, str]]:
        files = independent_files(case, o.evidence_refs)
        if linked is None:
            linked = self._linked(o, observations, index)
        return {  # file findings (origin "rule") are read off the file itself; flags rest on what records say
            "impact": (o.impact, o.impact_why),
            "urgency": (o.urgency, "fixed for this kind of finding"),
            "evidence_strength": (o.evidence_strength, "the finding's own score, not a probability" if o.origin == "existing_flag" else "checked directly on the stored file"),
            "corroboration": (100, "a direct check of the file, which needs no second source") if o.origin == "rule" else (policy.CORROBORATION[min(files, 3)], f"{files} separate file{'s' if files != 1 else ''} with these facts"),
            "dependency": (policy.DEPENDENCY[min(len(linked), 2)], f"{len(linked)} other finding{'s' if len(linked) != 1 else ''} about the same records"),
        }

    @staticmethod
    def _reason(o: Observation, priority, raised: bool, lines) -> str:
        said = {line.factor: line.why for line in lines}
        text = f"{priority.value} because {o.impact_why}. {"Found in" if o.origin == "existing_flag" else "This is"} {said['corroboration']}, with {said['dependency']}."
        return text + (" Placed first because impact and urgency are both very high; the evidence itself still has to be verified." if raised else "")
