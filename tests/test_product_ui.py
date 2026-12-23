"""Product UI and report layout: what is shown must stay true to the evidence and to the review state."""
import html
import os
import re
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from ui.contracts.schemas import FINDING_NAMES, SUBTYPE_TO_TYPE
from ui.db import repo
from ui.review.decisions import decide
from ui.services import case_service, processing_service
from ui.screens.components import _highlight, _lines_view, underline
from ui.screens.workspace import timeline_figure

APP = str(Path(__file__).resolve().parent.parent / "app.py")
CHAT = b"12/03/26, 10:42 am - A: main Delhi mein hoon\n12/03/26, 99:99 - A: no time\n12/03/26, 10:44 am - A: \xf0\x9f\x98\x82 ok\n"


def plain(markup):
    return html.unescape(re.sub(r"<[^>]+>", "", markup))


def page(name, cid, **state):
    at = AppTest.from_file(APP, default_timeout=60)
    at.session_state["nav"] = name
    at.session_state["case_id"] = cid
    for k, v in state.items():
        at.session_state[k] = v
    return at.run()


def screen(at):
    return "\n".join(str(e.proto.body) for e in at.get("html"))


def case_with(new_case, data=CHAT):
    cid = new_case()
    assert case_service.upload(cid, "c.txt", data, "pytest").ok
    processing_service.process_case(cid, "pytest")
    return cid


@pytest.fixture
def pdf_text(monkeypatch):
    """Everything written to the PDF, in order."""
    from fpdf import FPDF

    written = []
    for name in ("multi_cell", "cell"):
        original = getattr(FPDF, name)

        def spy(self, w=None, h=None, text="", *a, _original=original, **k):
            written.append(str(text))
            return _original(self, w, h, text, *a, **k)
        monkeypatch.setattr(FPDF, name, spy)
    return written


# ------------------------------------------------------------------ evidence text is never altered
@pytest.mark.parametrize("text", ["<b>Rs 5,000</b> & more", "मैं दिल्ली में हूँ", "a  b\tc", "*not* _markdown_ `x`", "Delhi DELHI delhi"])
def test_highlighting_only_adds_markup(text):
    assert plain(underline(text, ["delhi", "दिल्ली", "Rs 5,000", "&"])) == text
    assert plain(_highlight(text, (0, len(text)), ["b", "delhi"])) == text
    assert "<b>" not in underline("<b>x</b>", ["x"])


def test_line_numbers_match_the_file():
    lines = [f"line {n}" for n in range(1, 31)]
    view = _lines_view(lines, 12, (0, 4), context=3)
    assert re.findall(r"class='no'>(\d+)</span><span>([^<]*(?:<mark>[^<]*</mark>)?[^<]*)", view)[0] == ("9", "line 9")
    assert view.count("ln hit") == 1 and "<mark>line</mark> 12" in view


# ------------------------------------------------------------------ integrity states
def test_verified_is_never_shown_for_a_changed_file(new_case):
    cid = case_with(new_case)
    assert "✓ Verified" in screen(page("Evidence", cid))
    path = Path(repo.list_evidence(cid)[0].stored_path)
    os.chmod(path, 0o600)
    path.write_bytes(CHAT + b"x")
    shown = screen(page("Evidence", cid))
    assert "✕ Verification failed" in shown and "✓ Verified" not in shown
    assert "1 failed" in screen(page("Investigation", cid))


def test_large_cases_are_unverified_until_the_check_is_run(new_case, monkeypatch):
    monkeypatch.setattr("ui.screens.components.AUTO_CHECK_BYTES", 0)
    cid = case_with(new_case)
    at = page("Evidence", cid)
    assert "○ Not yet verified" in screen(at) and "✓ Verified" not in screen(at)
    next(b for b in at.button if b.label == "Verify all hashes now").click().run()
    assert "✓ Verified" in screen(at)


# ------------------------------------------------------------------ findings and timeline
def test_every_finding_type_has_a_plain_name():
    assert set(FINDING_NAMES) == set(SUBTYPE_TO_TYPE)


def test_timeline_shows_every_event_once_and_links_only_real_findings(demo):
    for cid in demo.values():
        events = [e for e in repo.load_events(cid) if e.time_utc]
        flags = repo.load_flags(cid)
        fig = timeline_figure(events, flags, None)
        marks = [i for t in fig.data if t.mode == "markers" for i in t.customdata]
        assert sorted(marks) == sorted(e.event_id for e in events)
        timed = {e.event_id for e in events}
        expected = sum(len(ids) for f in flags if len(ids := [i for i in f.event_ids if i in timed]) > 1)
        assert sum(x is not None for x in fig.data[0].x) == expected


def test_open_findings_are_listed_before_decided_ones(new_case):
    cid = case_with(new_case, b"12/03/26, 99:99 - A: one\n12/03/26, 98:98 - A: two\n")
    first, second = repo.load_flags(cid)
    decide(cid, first, "R", "accepted")
    at = page("Investigation", cid)
    assert [o.split()[0] for o in next(r for r in at.radio if r.label == "Findings").options] == [second.flag_id, first.flag_id]


def test_next_open_finding_moves_on(new_case):
    cid = case_with(new_case, b"12/03/26, 99:99 - A: one\n12/03/26, 98:98 - A: two\n")
    at = page("Investigation", cid)
    next(b for b in at.button if b.label == "Accept").click().run()
    assert "✓ Accepted" in screen(at)
    next(b for b in at.button if b.label.startswith("Next open finding")).click().run()
    assert not at.exception and at.session_state["flag_key"] == repo.load_flags(cid)[1].flag_key


def test_source_viewer_steps_and_opens_the_linked_finding(new_case):
    cid = case_with(new_case)
    at = page("Source viewer", cid)
    box = lambda: next(s for s in at.selectbox if s.label == "Event").value
    first = box()
    next(b for b in at.button if b.label == "Next").click().run()
    assert not at.exception and box() != first
    next(b for b in at.button if b.label == "Previous").click().run()
    assert box() == first
    flag = repo.load_flags(cid)[0]
    at = page("Source viewer", cid, event_id=flag.event_ids[0])
    next(b for b in at.button if b.label == f"Open {flag.flag_id}").click().run()
    assert at.session_state["nav"] == "Investigation" and at.session_state["flag_key"] == flag.flag_key


# ------------------------------------------------------------------ reports
def test_pdf_separates_reviewed_from_unreviewed(new_case, pdf_text):
    from ui.review.report import UNREVIEWED_NOTE, write_pdf

    cid = case_with(new_case, b"12/03/26, 99:99 - A: one\n12/03/26, 98:98 - A: two\n12/03/26, 97:97 - A: three\n")
    a, b, c = repo.load_flags(cid)
    decide(cid, a, "R", "accepted")
    decide(cid, b, "R", "rejected", "wrong")
    write_pdf(cid, "pytest")
    at = {t: i for i, t in enumerate(pdf_text)}
    order = [at["Reviewed by an investigator (1)"], at["Not yet reviewed (1)"], at[UNREVIEWED_NOTE], at["Rejected by an investigator (1)"]]
    assert order == sorted(order)
    where = {f.flag_id: next(i for i, t in enumerate(pdf_text) if t.startswith(f.flag_id)) for f in (a, b, c)}
    assert order[0] < where[a.flag_id] < order[1] < where[c.flag_id] < order[3] < where[b.flag_id]


def test_pdf_says_what_was_left_out(new_case, pdf_text):
    from ui.review.report import write_pdf

    write_pdf(case_with(new_case), "pytest", include_timeline=False, reviewed_only=True)
    text = "\n".join(pdf_text)
    assert "1 finding not yet reviewed was left out" in text and "timeline was left out" in text
    assert "does not establish legal admissibility" in text


def test_pdf_marks_characters_it_cannot_print(new_case, pdf_text):
    from ui.review.report import _font, write_pdf

    if _font()[0] is None:
        pytest.skip("no Unicode font on this computer")
    write_pdf(case_with(new_case), "pytest")
    assert any("JSON report keeps every character" in t for t in pdf_text)


def test_report_page_previews_without_exporting(new_case):
    from ui.ingestion.store import exports_dir

    cid = case_with(new_case)
    at = page("Reports", cid)
    assert not at.exception and "Not yet reviewed" in screen(at)
    assert list(exports_dir(cid).glob("*")) == []


# ------------------------------------------------------------------ Hindi in the PDF
@pytest.mark.parametrize("text", ["पुलिस स्टेशन में शिकायत दर्ज की और बैंक को सूचित किया। " * 6, "क्षि" * 100, "word " * 80, "a" * 300])
def test_shortened_text_never_ends_inside_a_syllable(text):
    import unicodedata

    from ui.review.report import _shorten

    for pad in range(12):
        s = "x" * pad + text
        kept = _shorten(s).removesuffix(" [shortened]")
        assert s.startswith(kept) and 150 < len(kept) <= 220
        after = s[len(kept):]
        assert not unicodedata.category(after[0]).startswith("M") and not kept.endswith("\u094d")
        if " " in s[180:221]:
            assert after[0] == " "  # whole words when there is a space to cut at
    assert _shorten("छोटा संदेश") == "छोटा संदेश"


def test_rupee_sign_is_printed_not_boxed(new_case, pdf_text):
    from ui.review.report import _rupee_font, write_pdf

    if _rupee_font() is None:
        pytest.skip("no font with the rupee sign on this computer")
    write_pdf(case_with(new_case, "12/03/26, 10:42 am - A: ₹5,000 भेज दिए\n".encode()), "pytest")
    assert any("₹5,000 भेज दिए" in t for t in pdf_text) and not any("\u25a1" in t for t in pdf_text)


def test_a_font_that_cannot_be_embedded_never_stops_the_report(new_case, pdf_text, monkeypatch):
    from ui.review import report

    if report._font()[0] is None:
        pytest.skip("no Unicode font on this computer")
    monkeypatch.setattr(report, "RUPEE_FONTS", ["/System/Library/Fonts/Geneva.ttf", "/no/such/font.ttf"])
    assert report._rupee_font() is None
    out = report.write_pdf(case_with(new_case, "12/03/26, 10:42 am - A: ₹5,000 भेज दिए\n".encode()), "pytest")
    expected = "₹5,000 भेज दिए" if ord(report.RUPEE) in report._font()[1] else "\u25a15,000 भेज दिए"
    assert out.read_bytes()[:4] == b"%PDF" and any(expected in t for t in pdf_text)
