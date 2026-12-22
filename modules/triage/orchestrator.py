"""Runs Observer and Driver once, lets the Driver ask for a bounded number of extra looks, and checks everything that comes back."""
from __future__ import annotations

import hashlib
from typing import Literal, Mapping, Optional

from modules.triage import policy
from modules.triage.driver import Driver, build_link_index
from modules.triage.llm import MAX_LLM_CALLS_PER_CASE, DriverLLMInterface, LLMBudget, ObserverLLMInterface
from modules.triage.models import CaseContext, Observation, TriageResult
from modules.triage.observer import Case, Observer


def _provider_identity(hook: object | None) -> tuple[str | None, str | None]:
    if hook is None:
        return None, None
    provider = getattr(hook, "provider", None)
    if provider is None:
        return None, None
    p_name = getattr(provider, "provider_name", None)
    m_name = getattr(provider, "model_name", None)
    return (str(p_name) if p_name else None, str(m_name) if m_name else None)


class TriageOrchestrator:
    def __init__(
        self,
        observer: Optional[Observer] = None,
        driver: Optional[Driver] = None,
        *,
        observer_llm: Optional[ObserverLLMInterface] = None,
        driver_llm: Optional[DriverLLMInterface] = None,
        llm_budget: Optional[LLMBudget] = None,
    ) -> None:
        self.observer, self.driver = observer or Observer(), driver or Driver()
        self.observer_llm = observer_llm
        self.driver_llm = driver_llm
        self.llm_budget = llm_budget

    def run(
        self,
        context: CaseContext,
        *,
        input_artifact_hashes: Optional[Mapping[str, str]] = None,
        run_id: Optional[str] = None,
    ) -> TriageResult:
        execution_mode: Literal["rule_only", "hybrid"] = (
            "hybrid" if (self.observer_llm is not None or self.driver_llm is not None) else "rule_only"
        )
        case = Case(context)
        observations, warnings = self.observer.observe(case)
        if self.observer_llm is not None:
            try:
                suggested = self.observer_llm.suggest(case, observations)
                observations.extend(suggested)
            except Exception as err:
                warnings.append(f"Observer LLM fallback (deterministic findings preserved): {err.__class__.__name__}.")

        kept = [o for o in observations if self._traceable(o, case, warnings)]
        # The limited extra looks go to what looks most pressing.
        provisional_index = build_link_index(kept)
        order = sorted(kept, key=lambda o: (-self.driver.provisional(o, kept, case, provisional_index), o.key))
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
        recommendations = self.driver.prioritise(final, case)

        if self.driver_llm is not None and recommendations:
            try:
                explanations = self.driver_llm.explain(case, final, recommendations)
            except Exception as err:
                explanations = {}
                warnings.append(f"Driver LLM fallback (deterministic queue preserved): {err.__class__.__name__}.")
            if isinstance(explanations, dict):
                recommendations = [
                    r.model_copy(update={"llm_explanation": explanations[r.observation_id]})
                    if isinstance(explanations.get(r.observation_id), dict)
                    else r
                    for r in recommendations
                ]

        budget = self.llm_budget or getattr(self.observer_llm, "budget", None) or getattr(self.driver_llm, "budget", None)
        calls_used = budget.calls_used if isinstance(budget, LLMBudget) else 0
        calls_limit = budget.max_calls if isinstance(budget, LLMBudget) else MAX_LLM_CALLS_PER_CASE
        fallback_used = budget.fallback_triggered if isinstance(budget, LLMBudget) else False
        llm_notes = tuple(budget.events) if isinstance(budget, LLMBudget) else ()
        p_name, m_name = _provider_identity(self.observer_llm)
        if p_name is None and m_name is None:
            p_name, m_name = _provider_identity(self.driver_llm)

        art_hashes = {str(k): str(v).lower() for k, v in sorted((input_artifact_hashes or {}).items()) if v}
        unavailable: list[str] = []
        missing_file_hashes = sorted(f.evidence_id for f in context.files if not f.sha256)
        if missing_file_hashes:
            unavailable.append(f"evidence_sha256_missing_for: {', '.join(missing_file_hashes)}")
        if not art_hashes:
            unavailable.append("input_artifact_hashes: unavailable (not supplied by caller)")
        if execution_mode == "hybrid" and (p_name is None or m_name is None):
            unavailable.append("llm_provider_or_model: unavailable (custom hook did not expose provider metadata)")

        if run_id is not None:
            resolved_run_id = run_id.strip()
        else:
            import json
            identity_payload: dict[str, object] = {
                "context": context.model_dump(mode="json"),
                "ruleset": policy.RULESET,
                "execution_mode": execution_mode,
                "llm_provider": p_name,
                "llm_model": m_name,
                "input_artifact_hashes": art_hashes,
            }
            if execution_mode == "hybrid":
                # Include generated output digest so two hybrid runs with
                # identical inputs/config but different model outputs never
                # share the same run_id.
                identity_payload["output_digest"] = hashlib.sha256(
                    json.dumps(
                        {
                            "observations": [o.model_dump(mode="json") for o in final],
                            "recommendations": [r.model_dump(mode="json") for r in recommendations],
                            "llm_calls_used": calls_used,
                            "llm_fallback_used": fallback_used,
                        },
                        sort_keys=True,
                        ensure_ascii=False,
                    ).encode("utf-8")
                ).hexdigest()
            digest = hashlib.sha256(
                json.dumps(identity_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()[:12].upper()
            resolved_run_id = f"HITE-{digest}"

        return TriageResult(
            run_id=resolved_run_id,
            case_id=context.case_id,
            ruleset=policy.RULESET,
            execution_mode=execution_mode,
            llm_provider=p_name,
            llm_model=m_name,
            llm_calls_used=calls_used,
            llm_calls_limit=calls_limit,
            llm_fallback_used=fallback_used,
            input_artifact_hashes=art_hashes,
            unavailable_metadata=tuple(unavailable),
            llm_notes=llm_notes,
            observations=tuple(final),
            recommendations=tuple(recommendations),
            rechecks=used,
            warnings=tuple(warnings),
        )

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


def run_triage(
    context: CaseContext,
    *,
    observer_llm: Optional[ObserverLLMInterface] = None,
    driver_llm: Optional[DriverLLMInterface] = None,
    llm_budget: Optional[LLMBudget] = None,
    input_artifact_hashes: Optional[Mapping[str, str]] = None,
    run_id: Optional[str] = None,
) -> TriageResult:
    return TriageOrchestrator(
        observer_llm=observer_llm,
        driver_llm=driver_llm,
        llm_budget=llm_budget,
    ).run(context, input_artifact_hashes=input_artifact_hashes, run_id=run_id)
