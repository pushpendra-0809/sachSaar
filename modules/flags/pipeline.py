"""Load, normalise, merge, check, write. The same input always gives the same files."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from modules.flags import llm_check
from modules.flags.flags import Flag
from modules.ingestion.inputs import Loaded, from_events, read_case_folder, read_events_file
from modules.timeline.models import CaseSettings, Event
from modules.flags.rules import detect
from modules.timeline.timeline import Timeline, build_timeline


@dataclass
class Result:
    case_id: str
    timeline: Timeline
    flags: list[Flag]
    problems: list[dict]  # files, records or checks that could not be used or completed
    notes: list[str]
    settings: CaseSettings

    @property
    def events(self) -> list[Event]:
        return self.timeline.all

    def timeline_json(self) -> dict:
        dump = lambda events: [e.model_dump(mode="json") for e in events]
        return {"case_id": self.case_id, "stored_in": "UTC", "display_time_zone": "Asia/Kolkata",
                "events": dump(self.timeline.timed), "undated": dump(self.timeline.undated),
                "warnings": self.timeline.warnings, "notes": self.notes, "problems": self.problems}

    def flags_json(self) -> dict:
        return {"case_id": self.case_id, "flags": [f.model_dump(mode="json") for f in self.flags]}

    def write(self, out: Path) -> None:
        out.mkdir(parents=True, exist_ok=True)
        for name, data in (("timeline.json", self.timeline_json()), ("flags.json", self.flags_json())):
            (out / name).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def run(loaded: Loaded, use_llm: bool = False, ask: Optional[Callable[[str, str], str]] = None) -> Result:
    timeline = build_timeline(loaded.events)
    flags, problems = detect(loaded.case_id, timeline.all, loaded.settings)
    notes = loaded.notes + timeline.notes
    if use_llm:
        try:
            more, log = llm_check.check(loaded.case_id, timeline.all, flags, ask or llm_check.configured_model(loaded.synthetic))
            flags, notes = flags + more, notes + log
        except llm_check.LlmUnavailable as err:
            notes.append(f"LLM check skipped, rule results are unaffected: {err}")
    return Result(loaded.case_id, timeline, flags, loaded.problems + problems, notes, loaded.settings)


def run_case(path: str | Path, notes: str | Path | None = None, default_zone: Optional[str] = None,
             use_llm: bool = False) -> Result:
    """path: a folder of evidence files, or an events.json file (then notes is its case_notes.json)."""
    path = Path(path)
    loaded = read_case_folder(path, default_zone) if path.is_dir() else read_events_file(path, Path(notes) if notes else None, default_zone)
    return run(loaded, use_llm)


def run_events(events: Any, notes: Optional[dict] = None, default_zone: Optional[str] = None, use_llm: bool = False) -> Result:
    """The same, from Python objects: the parsed events.json and case_notes.json."""
    return run(from_events(events, notes, default_zone), use_llm)
