"""Runs Observer and Driver once, lets the Driver ask for a bounded number of extra looks, and checks everything that comes back."""
from __future__ import annotations

from typing import Optional

from modules.triage import policy
from modules.triage.driver import Driver
from modules.triage.models import CaseContext, Observation, TriageResult
from modules.triage.observer import Case, Observer


class TriageOrchestrator:
    def __init__(self, observer: Optional[Observer] = None, driver: Optional[Driver] = None) -> None:
        self.observer, self.driver = observer or Observer(), driver or Driver()

    def run(self, context: CaseContext) -> TriageResult:
        case = Case(context)
        observations, warnings = self.observer.observe(case)
        kept = [o for o in observations if self._traceable(o, case, warnings)]
        # The limited extra looks go to what looks most pressing.
        order = sorted(kept, key=lambda o: (-self.driver.provisional(o, kept, case), o.key))
        done: dict[str, Observation] = {}
        used = skipped = 0
        for o in order:
            request = self.driver.request_recheck(o, case)
            if request is None:
                continue
            if used >= policy.RECHECKS_PER_CASE:
                skipped += 1
                continue
            used += 1
            done[o.observation_id] = self._recheck(request, case, o, warnings)
        if skipped:
            warnings.append(f"{skipped} finding(s) were not looked at a second time: the limit is {policy.RECHECKS_PER_CASE} for a case. They are still in the queue.")
        final = [done.get(o.observation_id, o) for o in kept]
        return TriageResult(case_id=context.case_id, ruleset=policy.RULESET, observations=tuple(final),
                            recommendations=tuple(self.driver.prioritise(final, case)), rechecks=used, warnings=tuple(warnings))

    def _recheck(self, request, case: Case, o: Observation, warnings: list[str]) -> Observation:
        """An extra look can add sources and limits. If it fails, or changes what the finding is, the first version stands."""
        try:
            new = Observation.model_validate(self.observer.recheck(request, case, o).model_dump())
        except Exception as err:
            warnings.append(f"{o.observation_id}: the second look did not finish ({err.__class__.__name__}: {err}). The finding is kept as it was.")
            return o
        same = ("observation_id", "key", "rule", "description", "impact", "urgency", "evidence_strength")
        if any(getattr(new, f) != getattr(o, f) for f in same) or not set(map(str, o.evidence_refs)) <= set(map(str, new.evidence_refs)):
            warnings.append(f"{o.observation_id}: the second look tried to change the finding itself. It was ignored.")
            return o
        return new if self._traceable(new, case, warnings) else o

    @staticmethod
    def _traceable(o: Observation, case: Case, warnings: list[str]) -> bool:
        lost = [r for r in o.evidence_refs if not case.knows(r)]
        if lost:
            warnings.append(f"{o.observation_id} was refused: it points at {lost[0].event_id or lost[0].evidence_id}, which is not in this case.")
        return not lost


def run_triage(context: CaseContext) -> TriageResult:
    return TriageOrchestrator().run(context)
