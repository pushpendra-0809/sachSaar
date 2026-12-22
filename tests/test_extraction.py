from ui.config import get_settings
from ui.extraction.llm_extractor import validate_claims
from ui.extraction.places import find_places
from ui.extraction.regex_extractor import regex_claims
from conftest import make_event


def kinds(text, **kw):
    return {c.kind: c.value for c in regex_claims(make_event(text, **kw))}


def test_places_hinglish_devanagari_typos():
    assert [h.place for h in find_places("main dilli me hu")] == ["Delhi"]
    assert [h.place for h in find_places("मैं मुंबई में हूँ")] == ["Mumbai"]
    hit = find_places("Dehli pahunch gaya")[0]
    assert hit.place == "Delhi"
    assert find_places("kuch nahi bas") == []


def test_amounts_digits_and_words():
    assert kinds("5k bhej diye")["amount_sent"] == "5000"
    assert kinds("2 hazaar bheja")["amount_sent"] == "2000"
    assert kinds("pachaas hazaar bhej diye")["amount_sent"] == "50000"
    assert kinds("dedh lakh transfer kar diye")["amount_sent"] == "150000"
    assert "amount_sent" not in kinds("ye kya hua?? 25000 kat gaye")
    assert "amount_sent" not in kinds("maine paise nahi bheje 5000")


def test_negated_location_is_not_a_claim():
    claims = regex_claims(make_event("Mumbai mein nahi hoon, Pune mein hoon"))
    assert [(c.kind, c.value) for c in claims] == [("location", "Pune")]


def test_location_without_presence_cue_is_implied():
    (c,) = [c for c in regex_claims(make_event("Delhi ka weather kaisa hai")) if c.kind == "location"]
    assert not c.explicit


def test_otp_upi_asleep_calltime():
    assert kinds("OTP 482913 hai") == {"otp_shared": "482913"}
    assert kinds("isme bhejo refund.hdfc@okaxis")["upi_id"] == "refund.hdfc@okaxis"
    assert "asleep_or_away" in kinds("main to so raha tha raat ko")
    assert kinds("maine 3 baje call kiya tha")["call_time"] == "3"


def test_llm_output_is_validated_against_source():
    ev = make_event("bhai main dilli me hu abhi, 5k bhej diye")
    raw = {"claims": [
        {"event_id": ev.event_id, "kind": "location", "value": "Dilli", "quote": "dilli me hu", "explicit": True},
        {"event_id": ev.event_id, "kind": "amount_sent", "value": "5,000", "quote": "5k bhej diye"},
        {"event_id": ev.event_id, "kind": "location", "value": "Pune", "quote": "pune mein hoon"},
        {"event_id": ev.event_id, "kind": "amount_sent", "value": "0", "quote": "5k bhej diye"},
        {"event_id": "nope", "kind": "location", "value": "Delhi", "quote": "dilli"},
        {"event_id": ev.event_id, "kind": "phone", "value": "1", "quote": "bhai"},
        "garbage",
    ]}
    log = []
    out = validate_claims(raw, {ev.event_id: ev}, cached=True, log=log)
    got = [(c.kind, c.value, c.extractor, c.cached) for c in out[ev.event_id]]
    assert got == [("location", "Delhi", "llm", True), ("amount_sent", "5000", "llm", True)]
    assert len(log) == 5


def test_llm_unconfigured_falls_back_to_regex():
    from ui.extraction.extract import extract_claims

    ev = make_event("main Delhi mein hoon")
    log = []
    used = extract_claims([ev], "llm", get_settings(), log)
    assert used == "regex" and ev.claims and "fell back" in " ".join(log)


def test_external_llm_blocked_for_non_synthetic_case(monkeypatch):
    from ui.config import reset_settings_cache
    from ui.services import case_service, processing_service

    monkeypatch.setenv("SACHSAAR_LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("SACHSAAR_LLM_MODEL", "gpt-test")
    reset_settings_cache()
    try:
        case = case_service.create_case("Real-like test", "non synthetic", "tester", synthetic=False)
        res = processing_service.process_case(case.case_id, "tester", extractor="llm")
        assert res.extractor == "regex"
        assert any("External LLM blocked for non-synthetic case" in line for line in res.log)
    finally:
        reset_settings_cache()
