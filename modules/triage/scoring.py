"""From five numbers to a place in the queue. Plain arithmetic: the same case always gives the same order."""
from __future__ import annotations

from modules.triage import policy
from modules.triage.models import Priority, ScoreLine


def score(values: dict[str, tuple[int, str]]) -> tuple[float, Priority, bool, tuple[ScoreLine, ...]]:
    """values: {factor: (0 to 100, why)}. Returns (score, priority, was it raised to P1, one line per factor)."""
    if set(values) != set(policy.WEIGHTS):
        raise ValueError(f"exactly these factors are needed: {', '.join(policy.WEIGHTS)}")
    lines = tuple(ScoreLine(factor=k, value=values[k][0], weight=w, points=round(w * values[k][0], 2), why=values[k][1]) for k, w in policy.WEIGHTS.items())
    total = round(sum(line.points for line in lines), 2)
    raised = values["impact"][0] >= policy.RAISE_IMPACT and values["urgency"][0] >= policy.RAISE_URGENCY and total < policy.P1_FROM
    total = float(policy.P1_FROM) if raised else total
    return total, policy.priority_of(total), raised, lines
