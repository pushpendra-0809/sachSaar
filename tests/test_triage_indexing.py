"""Behavioural equivalence tests for Driver inverted-index relationship lookups."""
from __future__ import annotations

from modules.triage.driver import Driver, build_link_index
from modules.triage.models import (
    CaseContext,
    CaseEvent,
    Category,
    Domain,
    EvidenceRef,
    Observation,
    SourceFile,
)
from modules.triage.observer import Case


def _obs(
    oid: str,
    refs: list[tuple[str, str | None]],
    *,
    rule: str = "amount",
    origin: str = "existing_flag",
) -> Observation:
    return Observation(
        observation_id=oid,
        key=f"key_{oid}",
        rule=rule,
        origin=origin,  # type: ignore[arg-type]
        domains=(Domain.FORENSIC,),
        category=Category.INTEGRITY_WARNING if rule == "file_changed" else Category.CONTRADICTION,
        title=f"Title {oid}",
        description=f"Desc {oid}",
        impact=70,
        impact_why="test",
        urgency=65,
        evidence_strength=80,
        evidence_refs=tuple(
            EvidenceRef(
                evidence_id=ev_id,
                event_id=eid,
                source_pointer={"file": f"{ev_id}.csv", **({"row": 1} if eid else {})},
            )
            for ev_id, eid in refs
        ),
    )


def _assert_all_equivalent(observations: list[Observation]) -> None:
    index = build_link_index(observations)
    for o in observations:
        unindexed = Driver._linked(o, observations, None)
        indexed = Driver._linked(o, observations, index)
        assert [p.observation_id for p in indexed] == [p.observation_id for p in unindexed]


def test_empty_and_single_observation() -> None:
    _assert_all_equivalent([])
    _assert_all_equivalent([_obs("OBS-001", [("E1", "EV1")])])


def test_shared_events_evidence_and_file_changed_symmetry() -> None:
    obs = [
        _obs("OBS-001", [("E1", "EV1"), ("E2", "EV2")]),
        _obs("OBS-002", [("E2", "EV2"), ("E3", "EV3")]),
        _obs("OBS-003", [("E1", None)], rule="file_changed", origin="rule"),
        _obs("OBS-004", [("E4", "EV4")]),
        # Duplicate ref inside same observation must not duplicate link
        _obs("OBS-005", [("E1", "EV1"), ("E1", "EV1")]),
    ]
    _assert_all_equivalent(obs)
    idx = build_link_index(obs)
    assert [p.observation_id for p in Driver._linked(obs[0], obs, idx)] == ["OBS-002", "OBS-003", "OBS-005"]
    assert [p.observation_id for p in Driver._linked(obs[2], obs, idx)] == ["OBS-001", "OBS-005"]
    assert Driver._linked(obs[3], obs, idx) == []


def test_highly_interconnected_and_sparse_observations() -> None:
    dense = [_obs(f"OBS-D{i:03d}", [("E1", "EV_SHARED"), (f"E{i % 3}", f"EV_{i % 4}")]) for i in range(40)]
    sparse = [_obs(f"OBS-S{i:03d}", [(f"ES_{i}", f"EVS_{i}")]) for i in range(40)]
    _assert_all_equivalent(dense + sparse)


def test_reassessment_new_relationships_never_use_stale_index() -> None:
    obs_before = [
        _obs("OBS-001", [("E1", "EV1")]),
        _obs("OBS-002", [("E2", "EV2")]),
    ]
    case = Case(
        CaseContext(
            case_id="C_REASSESS",
            files=(SourceFile(evidence_id="E1", file="E1.csv"), SourceFile(evidence_id="E2", file="E2.csv")),
            events=(
                CaseEvent(event_id="EV1", evidence_id="E1", pointer={"file": "E1.csv", "row": 1}),
                CaseEvent(event_id="EV2", evidence_id="E2", pointer={"file": "E2.csv", "row": 1}),
            ),
        )
    )
    recs_before = Driver().prioritise(obs_before, case)
    assert all(r.check_together == () for r in recs_before)

    # Simulate reassessment adding EV2 ref onto OBS-001
    obs_after = [
        obs_before[0].model_copy(
            update={
                "evidence_refs": (
                    *obs_before[0].evidence_refs,
                    EvidenceRef(evidence_id="E2", event_id="EV2", source_pointer={"file": "E2.csv", "row": 1}),
                )
            }
        ),
        obs_before[1],
    ]
    recs_after = Driver().prioritise(obs_after, case)
    by_obs = {r.observation_id: r for r in recs_after}
    assert by_obs["OBS-001"].check_together == ("OBS-002",)
    assert by_obs["OBS-002"].check_together == ("OBS-001",)
