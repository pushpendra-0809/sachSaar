"""The shared JSON contracts in schemas/ accept the real files and refuse a record with a missing field."""
import json
from pathlib import Path

import jsonschema
import pytest

from modules.flags import run_case
from modules.flags.schema import flags_schema

ROOT = Path(__file__).resolve().parent.parent
CASES = sorted(p.parent for p in (ROOT / "data" / "synthetic_cases").glob("*/case_notes.json"))


def load(name: str) -> dict:
    return json.loads((ROOT / "schemas" / name).read_text(encoding="utf-8"))


def test_the_committed_flags_schema_is_up_to_date():
    assert load("flags.schema.json") == flags_schema(), "run: python -m modules.flags.schema"


@pytest.mark.parametrize("case", CASES, ids=lambda p: p.name)
def test_every_case_writes_flags_that_fit_the_schema(case, tmp_path):
    run_case(case).write(tmp_path)
    data = json.loads((tmp_path / "flags.json").read_text(encoding="utf-8"))
    assert data["flags"]
    jsonschema.validate(data, load("flags.schema.json"))


def test_a_flag_without_its_second_record_key_is_refused(tmp_path):
    run_case(CASES[0]).write(tmp_path)
    data = json.loads((tmp_path / "flags.json").read_text(encoding="utf-8"))
    del data["flags"][0]["record_b"]  # an empty value must be written as null, not left out
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, load("flags.schema.json"))


def test_a_sample_in_himanis_event_format_fits_her_schema():
    sample = {"schema_version": "1.0", "events": [{
        "event_id": "EVT-1", "event_type": "statement", "description": "Speaker says Rs 15,000 was sent",
        "actors": [], "location": None, "event_date": None, "date_precision": "unknown", "confidence": 0.8,
        "review_status": "pending",
        "source": {"evidence_id": "EV-1", "transcript_id": "T1", "segment_id": "S1", "quote": "sir 15,000 bhej diye",
                   "start_time": 1.0, "end_time": 2.0}}]}
    jsonschema.validate(sample, load("events.schema.json"))
