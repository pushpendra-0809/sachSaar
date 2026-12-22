"""The confidence score: how strongly the records support the flag, from a fixed points table.

It is NOT a probability. The points are a judgement made in advance, the same for every case, and were not
fitted to any result. Every step is written on the flag.
"""
from __future__ import annotations

from typing import Iterable

from modules.flags.flags import ScoreStep
from modules.timeline.models import Claim, Event

START = {"exact": 0.90,      # compares two written values, nothing to interpret
         "linked": 0.70,     # links two records by a time window or by what the words mean
         "llm": 0.40}        # suggested by a language model
MINUS = {"ambiguous": 0.25, "assumed": 0.15, "forwarded": 0.15, "implied": 0.15, "spoken": 0.10,
         "asr_uncertain": 0.20, "llm_claim": 0.10}
LOWEST = 0.05


def score(kind: str, events: Iterable[Event], claims: Iterable[Claim] = ()) -> tuple[float, list[ScoreStep]]:
    events, claims = list(events), list(claims)
    steps = [ScoreStep(why={"exact": "exact comparison of written values",
                            "linked": "records linked by time or meaning",
                            "llm": "suggested by a language model, values checked against the records"}[kind],
                       points=START[kind])]

    def minus(key: str, labels: list[str], why: str) -> None:
        if labels:  # once per reason, however many records it applies to
            steps.append(ScoreStep(why=f"{why}: {', '.join(dict.fromkeys(labels))}", points=-MINUS[key]))

    minus("ambiguous", [e.source.label() for e in events if e.time_status == "ambiguous"], "date may be misread")
    minus("assumed", [e.source.label() for e in events if e.time_status == "assumed"], "time zone is assumed")
    minus("forwarded", [e.source.label() for e in events if e.is_forwarded], "forwarded message")
    minus("asr_uncertain", [e.source.label() for e in events if e.asr and e.asr.uncertain], "speech recognition was unsure")
    minus("implied", [f'"{c.quote}"' for c in claims if not c.explicit], "implied, not stated outright")
    minus("spoken", [f'"{c.quote}"' for c in claims if c.spoken], "read aloud and written as heard")
    minus("llm_claim", [f'"{c.quote}"' for c in claims if c.extractor == "llm"], "value filled in by a language model")
    total = round(sum(s.points for s in steps), 2)
    if total < LOWEST:
        steps.append(ScoreStep(why=f"lowest score is {LOWEST}", points=round(LOWEST - total, 2)))
        total = LOWEST
    return total, steps
