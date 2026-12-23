"""Triage: a fixed order, a source for everything, bounded second looks, and a person who decides."""
from __future__ import annotations

import json
import random
from pathlib import Path

import pytest
from pydantic import ValidationError
from streamlit.testing.v1 import AppTest

from modules.flags import run_case
from modules.flags.rules import RULES as FLAG_RULES
from modules.triage import policy, run_triage
from modules.triage.adapter import from_result
from modules.triage.driver import Driver
from modules.triage.models import CaseContext, CaseEvent, CaseFlag, EvidenceRef, Observation, SourceFile
from modules.triage.observer import Case, Observer, independent_files
from modules.triage.orchestrator import TriageOrchestrator
from modules.triage.run import main
from modules.triage.scoring import score

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "data" / "synthetic_cases"
APP = str(ROOT / "app.py")


def event(i, file="chat.txt", **kw):
    kw = {"time_utc": "2026-03-18T05:00:00+00:00", "kind": "chat", "text": f"record {i}", **kw}
    return CaseEvent(event_id=f"E{i}", evidence_id=file, pointer={"file": file, "line": i}, **kw)


def flag(n, rule, *events, support=70):
    return CaseFlag(flag_id=f"FLAG_{n:03d}", rule=rule, reason=f"reason {n}", not_shown="unknown", event_ids=events, support=support)


def context(events, flags=(), files=()):
    known = {f.evidence_id for f in files}
    files = [*files, *(SourceFile(evidence_id=i, file=i, sha256=i * 3) for i in dict.fromkeys(e.evidence_id for e in events) if i not in known)]
    return CaseContext(case_id="C", files=tuple(files), events=tuple(events), flags=tuple(flags))


def order(result):
    seen = {o.observation_id: o for o in result.observations}
    return [seen[r.observation_id].rule for r in result.recommendations]


# ---- the order

# (earlier, later): what we think an investigator would want to see first. Not a blind test: we had seen the queue when we wrote it.
EXPECTED = {
    "case_a": [("otp_then_debit", "amount"), ("upi_id", "sender_id"), ("location", "missing_timestamp"), ("sender_id", "repeated_sms")],
    "case_b": [("upi_id", "call_time"), ("amount", "asleep_but_active"), ("amount", "file_dates")],
    "case_c": [("location", "missing_timestamp")],
    "case_d": [("upi_id", "asleep_but_active"), ("location", "sender_id"), ("amount", "asleep_but_active")],
}


@pytest.mark.parametrize("name", EXPECTED)
def test_bundled_cases_come_out_in_the_expected_order(name):
    result = run_triage(from_result(run_case(CASES / name)))
    rules = order(result)
    for first, later in EXPECTED[name]:
        assert rules.index(first) < rules.index(later), rules
    scores = [r.priority_score for r in result.recommendations]
    assert scores == sorted(scores, reverse=True)
    assert len(result.recommendations) == len(result.observations) and not result.warnings


def test_every_rule_of_the_flag_engine_has_its_place_in_the_table():
    from test_rules import CASES as RULE_CASES
    made = {f.subtype for c in EXPECTED for f in run_case(CASES / c).flags} | set(RULE_CASES)
    assert len(FLAG_RULES) == len(RULE_CASES) and made == set(policy.RULES) - {"llm_contradiction", "file_changed", "file_not_read"}


def test_the_same_case_gives_the_same_queue_whatever_the_order_it_arrives_in():
    c = from_result(run_case(CASES / "case_a"))
    first = run_triage(c)
    assert run_triage(c) == first
    mixed = list(c.flags)
    random.Random(3).shuffle(mixed)
    again = run_triage(c.model_copy(update={"flags": tuple(mixed)}))
    assert [(r.key, r.priority_score) for r in again.recommendations] == [(r.key, r.priority_score) for r in first.recommendations]


# ---- the arithmetic

def test_the_weights_add_up_and_the_score_is_their_sum():
    assert abs(sum(policy.WEIGHTS.values()) - 1) < 1e-9
    total, priority, raised, lines = score({k: (50, "") for k in policy.WEIGHTS})
    assert (total, priority.value, raised) == (50, "P2", False) and sum(line.points for line in lines) == total


@pytest.mark.parametrize("impact, urgency, expect", [(90, 80, ("P1", True)), (89, 80, ("P2", False)), (90, 79, ("P2", False)), (100, 100, ("P2", False))])
def test_thin_evidence_does_not_push_down_what_is_severe_and_urgent(impact, urgency, expect):
    values = {"impact": (impact, ""), "urgency": (urgency, ""), "evidence_strength": (5, ""), "corroboration": (20, ""), "dependency": (0, "")}
    if impact == 100:
        values["urgency"] = (79, "")
    _, priority, raised, _ = score(values)
    assert (priority.value, raised) == expect


def test_a_missing_or_impossible_factor_is_refused():
    with pytest.raises(ValueError):
        score({"impact": (1, "")})
    with pytest.raises(ValidationError):
        score({k: (101, "") for k in policy.WEIGHTS})


def test_the_sum_of_money_moves_the_impact():
    def impact(rupees):
        c = context([event(1), event(2, "sms.csv", kind="sms", amount=rupees)], [flag(1, "amount", "E1", "E2")])
        return run_triage(c).observations[0].impact
    base = policy.RULES["amount"].impact
    assert (impact(150_000), impact(5_000), impact(500)) == (base + 10, base, base - 15)


# ---- sources

def test_every_item_leads_to_a_record_in_the_case():
    for name in EXPECTED:
        c = from_result(run_case(CASES / name))
        case, result = Case(c), run_triage(c)
        by = {o.observation_id for o in result.observations}
        for r in result.recommendations:
            assert r.observation_id in by and r.evidence_refs and all(case.knows(ref) for ref in r.evidence_refs)
            assert r.requires_human_approval and r.status == "pending_review"


def test_a_flag_that_points_nowhere_is_reported_and_left_out():
    result = run_triage(context([event(1)], [flag(1, "amount", "E1", "NOT-HERE"), flag(2, "missing_timestamp", "E1")]))
    assert order(result) == ["missing_timestamp"] and "NOT-HERE" in result.warnings[0]
    with pytest.raises(ValidationError):
        Observation(**{**result.observations[0].model_dump(), "evidence_refs": ()})


def test_the_same_source_twice_is_one_source():
    a, b, c = event(1, "a.txt", text="paid", sender="X"), event(2, "b.txt", text="paid", sender="X"), event(3, "c.txt", text="other")
    case = Case(context([a, b, c]))
    refs = lambda *es: tuple(case.ref(e) for e in es)
    assert independent_files(case, refs(a, c)) == 2
    assert independent_files(case, refs(a, b)) == 1      # one message, exported twice
    assert independent_files(case, refs(a, b, c)) == 2
    same = Case(context([a, c], files=[SourceFile(evidence_id="a.txt", file="a.txt", sha256="s"), SourceFile(evidence_id="c.txt", file="c.txt", sha256="s")]))
    assert independent_files(same, tuple(same.ref(e) for e in (a, c))) == 1  # the same bytes under two names


def test_a_changed_file_comes_first_and_is_named_on_what_rests_on_it():
    files = [SourceFile(evidence_id="sms.csv", file="sms.csv", sha256="x", intact=False)]
    result = run_triage(context([event(1), event(2, "sms.csv")], [flag(1, "otp_then_debit", "E1", "E2", support=90)], files))
    assert order(result) == ["file_changed", "otp_then_debit"] and result.recommendations[0].priority.value == "P1"
    assert "changed after it was stored" in " ".join(result.observations[1].limitations)
    assert result.recommendations[0].check_together == (result.observations[1].observation_id,)


def test_a_file_that_was_not_read_is_in_the_queue():
    result = run_triage(context([event(1)], files=[SourceFile(evidence_id="c.wav", file="c.wav", problem="not transcribed")]))
    assert order(result) == ["file_not_read"] and "not transcribed" in result.observations[0].description


# ---- the second look

def test_the_second_look_finds_the_same_upi_id_in_another_file():
    events = [event(1, upi_ids=("a@demoupi",)), event(2, "sms.csv", kind="sms", amount=5000, upi_ids=("b@demoupi",)),
              event(3, "mail.eml", kind="email", text="please pay B@demoupi", upi_ids=("B@demoupi",)),
              event(4, "old.eml", kind="email", upi_ids=("b@demoupi",), time_utc="2026-01-01T00:00:00+00:00")]
    result = run_triage(context(events, [flag(1, "upi_id", "E1", "E2")]))
    o = result.observations[0]
    assert o.recheck.new_evidence == ("E3",) and [r.event_id for r in o.evidence_refs] == ["E1", "E2", "E3"] and result.rechecks == 1
    assert next(s for s in result.recommendations[0].score if s.factor == "corroboration").value == 100


@pytest.mark.parametrize("change, check, words", [({"time_status": "assumed_zone"}, "verify_timestamp", "Confirm the uncertain time first."),
                                                  ({"kind": "audio", "unsure_speech": True}, "verify_source", "Listen to the recording first.")])
def test_a_doubtful_time_or_word_is_checked_before_anything_else(change, check, words):
    result = run_triage(context([event(1, **change), event(2, "sms.csv", amount=5000)], [flag(1, "amount", "E1", "E2")]))
    assert result.observations[0].recheck.check == check and result.recommendations[0].recommended_action.startswith(words)


def test_second_looks_are_limited_and_nothing_is_dropped():
    events = [event(i, f"f{i}.txt", amount=5000 + i) for i in range(1, 41)]
    flags = [flag(n, "amount", f"E{2 * n - 1}", f"E{2 * n}") for n in range(1, 20)] + [flag(20, "otp_then_debit", "E39", "E40")]
    result = run_triage(context(events, flags))
    assert result.rechecks == policy.RECHECKS_PER_CASE == 10 and len(result.recommendations) == 20
    assert "10 finding(s) were not looked at a second time" in result.warnings[0]
    assert next(o for o in result.observations if o.rule == "otp_then_debit").recheck  # the most pressing gets one


class Broken(Observer):
    def __init__(self, how):
        self.how = how

    def recheck(self, request, case, o):
        if self.how == "stops":
            raise RuntimeError("no")
        if self.how == "changes the finding":
            return o.model_copy(update={"impact": 100})
        if self.how == "drops a source":
            return o.model_copy(update={"evidence_refs": o.evidence_refs[:1]})
        return o.model_copy(update={"evidence_refs": (*o.evidence_refs, EvidenceRef(evidence_id="nowhere", event_id="X", source_pointer={"file": "x"}))})


@pytest.mark.parametrize("how", ["stops", "changes the finding", "drops a source", "invents a source"])
def test_a_second_look_can_only_add(how):
    c = context([event(1), event(2, "sms.csv", amount=5000)], [flag(1, "amount", "E1", "E2")])
    plain = Observer().observe(Case(c))[0]
    result = TriageOrchestrator(observer=Broken(how)).run(c)
    assert list(result.observations) == plain and len(result.warnings) == 1 and len(result.recommendations) == 1


def test_the_driver_never_blames_or_acts():
    words = " ".join(r.action + r.why + r.title for r in policy.RULES.values()).lower()
    assert not [w for w in ("guilty", "criminal", "fraudster", "arrest", "liar", "block the", "freeze") if w in words]


# ---- files

def test_the_command_writes_three_files_and_leaves_the_evidence_alone(tmp_path, capsys):
    before = {p: p.read_bytes() for p in (CASES / "case_a").iterdir() if p.is_file()}
    assert main([str(CASES / "case_a"), "--out", str(tmp_path)]) == 0
    assert "P1" in capsys.readouterr().out
    queue, seen, audit = (json.loads((tmp_path / n).read_text()) for n in ("triage_queue.json", "observations.json", "triage_audit.json"))
    ids = {o["observation_id"] for o in seen["observations"]}
    assert all(r["observation_id"] in ids for r in queue["recommendations"])
    assert all(ref["sha256"] for o in seen["observations"] for ref in o["evidence_refs"])
    assert audit["language_model"] is None and audit["policy"]["weights"] == policy.WEIGHTS and len(audit["input_sha256"]) == 64
    assert before == {p: p.read_bytes() for p in before}
    assert main([str(CASES / "case_a"), "--out", str(CASES / "case_a" / "x")]) == 2 and not (CASES / "case_a" / "x").exists()


# ---- in the app

def test_the_app_and_the_command_agree(demo):
    from ui.services import triage_service
    for name in EXPECTED:
        context_, result = triage_service.triage(demo[name], {})
        assert order(result) == order(run_triage(from_result(run_case(CASES / name))))


def test_decisions_are_kept_next_to_the_proposal_and_cannot_be_changed(demo):
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    from ui.db.session import session_scope
    from ui.review.decisions import DecisionError
    from ui.review.triage_decisions import decide, states
    from ui.services import triage_service

    cid = demo["case_d"]
    _, result = triage_service.triage(cid)
    r = result.recommendations[-1]
    do = lambda *a, **k: decide(cid, r, "title", result.ruleset, *a, **k)
    for bad in (("", "accepted"), ("R", "rejected"), ("R", "changed", "why", "P9"), ("R", "changed", "", "P1"), ("R", "changed", "why", r.priority.value), ("R", "done")):
        with pytest.raises(DecisionError):
            do(*bad)
    assert r.key not in states(cid)
    do("R", "changed", "seen before", "P1")
    do("R", "accepted")
    s = states(cid)[r.key]
    assert (s.status, s.priority, len(s.history), s.history[0].system_priority) == ("accepted", "P1", 2, r.priority.value)
    do("R", "pending_review")
    assert (states(cid)[r.key].status, states(cid)[r.key].priority) == ("pending_review", None)
    _, again = triage_service.triage(cid)
    assert again.recommendations[-1].key == r.key and again.recommendations[-1].priority == r.priority  # the proposal itself never moves
    for sql in ("UPDATE triage_decisions SET note='x'", "DELETE FROM triage_decisions"):
        with pytest.raises(DBAPIError), session_scope() as db:
            db.execute(text(sql))


def test_a_changed_file_is_seen_and_deleting_a_case_removes_its_triage(new_case):
    from ui.db import repo
    from ui.review.triage_decisions import decide
    from ui.services import case_service, processing_service, triage_service

    cid = new_case("Triage")
    case_service.upload(cid, "a.txt", "12/03/26, 25:61 pm - A: hello\n12/03/26, 10:42 am - A: hi\n".encode(), "t")
    processing_service.process_case(cid, "t")
    ev = repo.list_evidence(cid)[0]
    _, result = triage_service.triage(cid, {ev.evidence_id: ("failed", "now")})
    assert order(result)[0] == "file_changed"
    decide(cid, result.recommendations[0], "t", result.ruleset, "R", "accepted")
    case_service.delete_case(cid, "t", cid, "test")
    assert repo.list_triage_decisions(cid) == []


def page(cid):
    at = AppTest.from_file(APP, default_timeout=60)
    at.session_state["nav"], at.session_state["case_id"] = "Triage", cid
    return at.run()


@pytest.mark.parametrize("name", EXPECTED)
def test_the_page_shows_the_queue(demo, name):
    at = page(demo[name])
    assert not at.exception, [e.value for e in at.exception]
    queue = next(r for r in at.radio if r.label == "Queue")
    assert queue.options == sorted(queue.options, key=lambda o: o[:2])
    from ui.ingestion import store
    assert (store.case_root(demo[name]) / "processed" / "triage_queue.json").exists()


def test_a_reviewer_can_change_accept_and_reopen_on_the_page(demo):
    from ui.review.triage_decisions import states
    at = page(demo["case_c"])
    click = lambda label: next(b for b in at.button if b.label == label).click().run()
    key = next(r for r in at.radio if r.label == "Queue").value
    click("Reject")
    assert at.error and key not in states(demo["case_c"])  # a reason is needed
    at.text_input(key=f"tnote_{key}").set_value("look at this first").run()
    at.selectbox(key=f"tpri_{key}").set_value("P1").run()
    click("Change priority")
    assert not at.exception and states(demo["case_c"])[key].priority == "P1"
    assert next(r for r in at.radio if r.label == "Queue").options[0].startswith("P1")
    click("Accept")
    click("Reopen")
    assert not at.exception and [d.new_status for d in states(demo["case_c"])[key].history] == ["changed", "accepted", "pending_review"]


def test_a_case_that_was_not_processed_says_so(new_case):
    at = page(new_case("Empty"))
    assert not at.exception and not [r for r in at.radio if r.label == "Queue"]
