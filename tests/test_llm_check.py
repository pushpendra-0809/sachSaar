"""The model may only point at what is already in the records. Fake answers; no model is called."""
import json

import pytest

from modules.flags import llm_check
from modules.ingestion.inputs import Loaded
from modules.flags.pipeline import run
from helpers import CASE, chat

GOOD = {"event_a": "chat-1", "value_a": "akela tha", "event_b": "chat-2", "value_b": "Ravi bhi saath tha",
        "reason": "One record says he was alone and the other says Ravi was with him."}


def loaded(**kw):
    return Loaded("T", [chat(1, "2026-03-12T10:00:00+05:30", "main akela tha"), chat(2, "2026-03-12T11:00:00+05:30", "Ravi bhi saath tha, 500 diye")], CASE, **kw)


def result(*items, raw=None):
    return run(loaded(), use_llm=True, ask=lambda system, user: raw if raw is not None else json.dumps({"contradictions": list(items)}))


def test_valid_suggestion_becomes_a_low_scored_llm_flag():
    (f,) = result(GOOD).flags
    assert (f.detected_by, f.confidence, f.event_ids, f.rule_id) == ("LLM", 0.40, ["chat-1", "chat-2"], None)
    assert (f.record_a.value, f.record_b.value, f.time_gap.seconds) == ("akela tha", "Ravi bhi saath tha", 3600)


@pytest.mark.parametrize("change, why", [
    ({"event_b": "chat-99"}, "does not exist"), ({"event_b": "chat-1", "value_b": "main"}, "same event"),
    ({"value_b": "Mohan saath tha"}, "is not in chat-2"), ({"reason": "One says 700 was paid."}, "uses 700"),
    ({"reason": "One says he was in Mumbai."}, "uses Mumbai"), ({"reason": "One names x.y@okaxis."}, "x.y@okaxis"),
    ({"reason": "This proves he lied."}, "blame"), ({"reason": ""}, "missing"), ({"value_a": 5}, "missing")])
def test_invented_or_blaming_output_is_rejected_and_listed(change, why):
    r = result({**GOOD, **change})
    assert r.flags == [] and any("rejected" in n and why in n for n in r.notes), r.notes


def test_same_pair_is_flagged_once():
    r = result(GOOD, GOOD)
    assert len(r.flags) == 1 and any("already flagged" in n for n in r.notes)


@pytest.mark.parametrize("raw", ["not json", "{}", '{"contradictions": 5}', "[]"])
def test_a_bad_answer_does_not_stop_the_engine(raw):
    r = result(raw=raw)
    assert r.flags == [] and len(r.events) == 2 and any("LLM check failed" in n for n in r.notes)


def test_off_by_default_and_optional(monkeypatch):
    monkeypatch.setattr(llm_check, "configured_model", lambda *_: pytest.fail("the model was used"))
    assert run(loaded()).flags == []
    monkeypatch.undo()
    monkeypatch.delenv("TFE_LLM_BASE_URL", raising=False)
    assert any("LLM check skipped" in n for n in run(loaded(), use_llm=True).notes)


def test_nothing_goes_to_an_outside_server_unless_the_case_is_synthetic(monkeypatch):
    monkeypatch.setenv("TFE_LLM_BASE_URL", "https://example.com/v1")
    monkeypatch.setenv("TFE_LLM_MODEL", "m")
    with pytest.raises(llm_check.LlmUnavailable, match="synthetic"):
        llm_check.configured_model(synthetic=False)
    assert callable(llm_check.configured_model(synthetic=True))
