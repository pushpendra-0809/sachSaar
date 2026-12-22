"""Tests for the selective HITE LLM & audit-metadata reconciliation."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

import pytest

from modules.triage import (
    MAX_LLM_CALLS_PER_CASE,
    CaseContext,
    DriverLLMInterface,
    LLMBudget,
    LLMBudgetExhaustedError,
    ObserverLLMInterface,
    OllamaDriverAdapter,
    OllamaObserverAdapter,
    is_benign_remote_access_context,
    load_verified_artifacts,
    run_triage,
)
from modules.triage.models import CaseEvent, CaseFlag, SourceFile
from modules.triage.storage import save


class _FakeProvider:
    provider_name = "ollama-mock"
    model_name = "llama3.2:3b-mock"

    def __init__(self, responses: list[str | Exception]) -> None:
        self._responses = list(responses)
        self.calls: list[str] = []

    def generate(self, prompt: str) -> str:
        self.calls.append(prompt)
        item = self._responses.pop(0) if self._responses else "{}"
        if isinstance(item, Exception):
            raise item
        return item


def _context() -> CaseContext:
    return CaseContext(
        case_id="SYNTH_RECON",
        files=(
            SourceFile(evidence_id="E1", file="sms.csv", sha256="a" * 64, intact=True),
            SourceFile(evidence_id="E2", file="chat.txt", sha256="b" * 64, intact=True),
        ),
        events=(
            CaseEvent(
                event_id="EV1",
                evidence_id="E1",
                pointer={"file": "sms.csv", "row": 2},
                kind="sms",
                text="OTP shared and Rs 50000 debited.",
                time_utc="2026-03-12T10:00:00Z",
                amount=50000.0,
            ),
            CaseEvent(
                event_id="EV2",
                evidence_id="E2",
                pointer={"file": "chat.txt", "line": 4},
                kind="chat",
                text="Internal IT support used AnyDesk on my office laptop for scheduled maintenance.",
                time_utc="2026-03-12T11:00:00Z",
            ),
        ),
        flags=(
            CaseFlag(
                flag_id="F1",
                rule="otp_then_debit",
                reason="OTP appeared before debit.",
                not_shown="Does not prove who authorized it.",
                event_ids=("EV1",),
                support=60,
            ),
        ),
    )


def test_rule_only_default_has_audit_metadata_and_disclaimer() -> None:
    ctx = _context()
    res = run_triage(ctx, input_artifact_hashes={"events.json": "1" * 64})
    assert res.run_id.startswith("HITE-")
    assert res.execution_mode == "rule_only"
    assert res.llm_provider is None and res.llm_model is None
    assert res.llm_calls_used == 0
    assert res.input_artifact_hashes == {"events.json": "1" * 64}
    assert res.unavailable_metadata == ()
    assert res.recommendations
    assert all("does not imply factual certainty" in r.certainty_disclaimer for r in res.recommendations)
    assert any(r.raised and r.urgency_override_reason is not None for r in res.recommendations)


def test_observer_and_driver_llm_valid_and_non_authoritative() -> None:
    ctx = _context()
    base = run_triage(ctx)
    top = base.recommendations[0]

    obs_json = json.dumps(
        {
            "suggestions": [
                {
                    "category": "evidence_gap",
                    "title": "Check device lock log",
                    "description": "SMS indicates possible OTP sharing; sender is confirmed guilty.",
                    "limitation": "Human review required.",
                    "event_ids": ["EV1"],
                    "evidence_ids": ["E1"],
                },
                {
                    "category": "evidence_gap",
                    "title": "Fabricated",
                    "description": "Bad ref.",
                    "event_ids": ["EV_FAKE"],
                    "evidence_ids": ["E1"],
                },
            ]
        }
    )
    drv_json = json.dumps(
        {
            "explanations": [
                {
                    "observation_id": top.observation_id,
                    "priority_explanation": "Elevated due to OTP-then-debit rule.",
                    "uncertainty_explanation": "Single source.",
                    "suggested_review_actions": ["Open sms.csv row 2", "execute command rm -rf /"],
                    "event_ids": ["EV1"],
                    "evidence_ids": ["E1"],
                },
                {
                    "observation_id": "OBS-999",
                    "priority_explanation": "Unknown id.",
                    "event_ids": [],
                    "evidence_ids": [],
                },
            ]
        }
    )
    budget = LLMBudget(max_calls=4)
    obs_llm = OllamaObserverAdapter(provider=_FakeProvider([obs_json]), budget=budget)
    drv_llm = OllamaDriverAdapter(provider=_FakeProvider([drv_json]), budget=budget)
    assert isinstance(obs_llm, ObserverLLMInterface)
    assert isinstance(drv_llm, DriverLLMInterface)

    res = run_triage(ctx, observer_llm=obs_llm, driver_llm=drv_llm, llm_budget=budget)
    assert res.execution_mode == "hybrid"
    assert res.llm_provider == "ollama-mock"
    assert res.llm_model == "llama3.2:3b-mock"
    assert res.llm_calls_used == 2
    assert obs_llm.rejected_count == 1
    assert drv_llm.rejected_count == 1

    llm_obs = [o for o in res.observations if o.origin == "llm_observer"]
    assert len(llm_obs) == 1
    assert "[unverified interpretation removed]" in llm_obs[0].description

    new_top = res.recommendations[0]
    assert new_top.priority == top.priority
    assert new_top.priority_score == top.priority_score
    assert new_top.raised == top.raised
    assert new_top.status == "pending_review"
    assert new_top.llm_explanation is not None
    assert new_top.llm_explanation["authoritative"] is False
    assert "[autonomous action blocked]" in new_top.llm_explanation["suggested_review_actions"][1]


def test_benign_remote_access_suggestion_is_downgraded() -> None:
    ctx = _context()
    assert is_benign_remote_access_context(ctx.events[1].text) is True
    obs_json = json.dumps(
        {
            "suggestions": [
                {
                    "category": "incident_indicator",
                    "title": "AnyDesk mentioned",
                    "description": "Remote-access tool appears in chat.",
                    "event_ids": ["EV2"],
                    "evidence_ids": ["E2"],
                }
            ]
        }
    )
    obs_llm = OllamaObserverAdapter(provider=_FakeProvider([obs_json]), budget=LLMBudget())
    res = run_triage(ctx, observer_llm=obs_llm)
    llm_obs = [o for o in res.observations if o.origin == "llm_observer"][0]
    assert llm_obs.category.value == "evidence_gap"
    assert llm_obs.impact <= 25
    assert "benign IT/support" in llm_obs.limitations[0]


def test_budget_cap_and_deterministic_fallback() -> None:
    ctx = _context()
    budget = LLMBudget(max_calls=MAX_LLM_CALLS_PER_CASE)
    provider = _FakeProvider([TimeoutError("t1"), "bad-json", TimeoutError("t3"), TimeoutError("t4"), "{}"])
    obs_llm = OllamaObserverAdapter(provider=provider, budget=budget, max_retries=2)
    drv_llm = OllamaDriverAdapter(provider=provider, budget=budget, max_retries=2)
    res = run_triage(ctx, observer_llm=obs_llm, driver_llm=drv_llm, llm_budget=budget)
    assert res.llm_calls_used == MAX_LLM_CALLS_PER_CASE
    assert res.llm_fallback_used is True
    assert res.observations  # deterministic observations preserved
    with pytest.raises(LLMBudgetExhaustedError):
        budget.consume("overflow")


def test_storage_second_replace_failure_detected_on_load(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _context()
    res1 = run_triage(ctx, run_id="HITE-RUN-1")
    res2 = run_triage(ctx, run_id="HITE-RUN-2")

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "processed"
        save(res1, ctx, out)
        loaded = load_verified_artifacts(out)
        assert loaded["observations.json"]["run_id"] == "HITE-RUN-1"

        # Refuse writing inside data/originals
        originals = Path(tmp) / "data" / "originals"
        originals.mkdir(parents=True)
        with pytest.raises(ValueError, match="original evidence directory"):
            save(res1, ctx, originals)

        # Simulate failure during the second os.replace() call:
        # leaves mixed run_ids across disk files (non-transactional),
        # which load_verified_artifacts() MUST reject.
        import modules.triage.storage as storage_mod

        real_replace = storage_mod.os.replace
        calls = {"n": 0}

        def _fail_second_replace(src: Any, dst: Any) -> None:
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("simulated replace failure")
            real_replace(src, dst)

        monkeypatch.setattr(storage_mod.os, "replace", _fail_second_replace)
        with pytest.raises(OSError, match="simulated replace failure"):
            save(res2, ctx, out)
        assert list(out.glob("*.part")) == []
        with pytest.raises(ValueError, match="mismatched run_id"):
            load_verified_artifacts(out)


def test_same_input_rule_only_vs_hybrid_produce_distinct_run_ids() -> None:
    ctx = _context()
    rule_res = run_triage(ctx)
    rule_res_repeat = run_triage(ctx)
    assert rule_res.run_id == rule_res_repeat.run_id  # reproducible

    drv = OllamaDriverAdapter(provider=_FakeProvider(['{"explanations": []}']), budget=LLMBudget())
    hyb_res = run_triage(ctx, driver_llm=drv)
    assert hyb_res.execution_mode == "hybrid"
    assert rule_res.execution_mode == "rule_only"
    assert hyb_res.run_id != rule_res.run_id  # distinct execution identity

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "processed"
        save(rule_res, ctx, out)
        # Overwrite only triage_queue.json with hybrid run -> MUST fail consistency check
        hyb_dir = Path(tmp) / "hyb"
        save(hyb_res, ctx, hyb_dir)
        (out / "triage_queue.json").write_text(
            (hyb_dir / "triage_queue.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="mismatched run_id"):
            load_verified_artifacts(out)


def test_same_input_hybrid_different_outputs_produce_distinct_run_ids() -> None:
    ctx = _context()
    base = run_triage(ctx)
    obs_id = base.recommendations[0].observation_id

    payload_a = json.dumps(
        {
            "explanations": [
                {
                    "observation_id": obs_id,
                    "priority_explanation": "Explanation A.",
                    "event_ids": ["EV1"],
                    "evidence_ids": ["E1"],
                }
            ]
        }
    )
    payload_b = json.dumps(
        {
            "explanations": [
                {
                    "observation_id": obs_id,
                    "priority_explanation": "Explanation B (different wording).",
                    "event_ids": ["EV1"],
                    "evidence_ids": ["E1"],
                }
            ]
        }
    )
    res_a = run_triage(ctx, driver_llm=OllamaDriverAdapter(provider=_FakeProvider([payload_a]), budget=LLMBudget()))
    res_b = run_triage(ctx, driver_llm=OllamaDriverAdapter(provider=_FakeProvider([payload_b]), budget=LLMBudget()))
    assert res_a.run_id != res_b.run_id
    # Deterministic recommendations & ordering are preserved.
    assert [(r.observation_id, r.priority, r.priority_score) for r in res_a.recommendations] == [
        (r.observation_id, r.priority, r.priority_score) for r in res_b.recommendations
    ]


def test_triage_ui_defaults_to_fast_triage_with_explicit_hybrid_button(demo: dict[str, str]) -> None:
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py"), default_timeout=60)
    at.session_state["case_id"] = demo["case_a"]
    at.session_state["nav"] = "Triage"
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    captions = " ".join(c.value for c in at.caption)
    assert "Fast Triage (rule-only)" in captions
    assert "LLM calls: 0/" in captions
    labels = [b.label for b in at.button]
    assert "Run Intelligent Triage (local Ollama)" in labels
