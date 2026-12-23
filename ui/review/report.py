"""Reviewed investigation summary as JSON and PDF, built from one snapshot of the case.

The JSON is the complete record (every event, flag, decision and hash, original script
preserved). The PDF is a readable summary of the same snapshot with source references on
every item. Both state that the material is an analysis aid and not certified evidence.
"""
from __future__ import annotations

import json
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from modules.timeline.time_normalizer import ist_label
from ui.contracts.schemas import FINDING_NAMES
from ui.db import repo
from ui.ingestion import store
from ui.review import audit
from ui.review.decisions import decisions_for_case, review_states

DISCLAIMER = ("SachSaar is an analysis aid. Its findings are leads for a human investigator to verify. "
              "This report does not establish legal admissibility and does not replace forensic acquisition "
              "or the certification of electronic records required by law.")
STALE_NOTE = ("These results are not current: the case has not been processed successfully since its evidence or "
              "details last changed. Re-process it before relying on this report.")
UNREVIEWED_NOTE = ("System findings that no person has confirmed. They are questions to check against the original "
                   "records, not conclusions.")
METHODOLOGY = [
    "Originals are stored read-only; SHA-256 is computed on upload and re-checked before every processing run.",
    "All times are converted to UTC and shown in IST before any comparison; the raw time text is kept. "
    "A time-zone difference alone never raises a flag.",
    "Flags come from fixed rules (listed with their parameters). An LLM, when enabled, only extracts claims, "
    "and a claim is kept only if its quote appears word for word in the source.",
    "Confidence is not a probability. Each flag lists rule type (deterministic or heuristic), evidence "
    "completeness, model involvement and review status; the band follows a fixed table (docs/confidence.md).",
    "Audio segments carry the ASR engine's raw signals; segments below fixed thresholds are marked uncertain.",
    "Reviewer decisions are append-only; the original AI output is never overwritten.",
]
LIMITATIONS = [
    "Rules were developed alongside the synthetic cases; performance on real evidence is not measured.",
    "Place matching uses a small gazetteer; a transaction city does not prove a person's location.",
    "Regex claim extraction misses paraphrases and complex negation; the LLM path is optional.",
    "Untimed items cannot be ordered and are listed separately.",
]


def build_report(case_id: str, actor: str) -> dict:
    case = repo.get_case(case_id)
    run = repo.latest_run(case_id)
    events = repo.load_events(case_id)
    flags = repo.load_flags(case_id)
    states = review_states(case_id, flags)
    evidence = repo.list_evidence(case_id)
    integrity = {e.evidence_id: store.verify(Path(e.stored_path), e.sha256) for e in evidence}
    by_id = {e.event_id: e for e in events}

    flag_items = []
    for f in flags:
        st = states[f.flag_key]
        flag_items.append({
            "flag_id": f.flag_id, "type": f.type, "subtype": f.subtype, "rule_id": f.rule_id,
            "rule_params": f.rule_params, "origin": "AI-generated (rule engine)",
            "verification": "human-verified" if st.status in ("accepted", "edited") else
                            ("human-rejected" if st.status == "rejected" else "not yet reviewed"),
            "status": st.status, "reason": f.reason.model_dump(), "edited_finding": st.edited_reason,
            "reviewer_note": st.note, "reviewer": st.reviewer, "decided_at_utc": st.decided_at,
            "confidence": f.confidence.model_dump(),
            "sources": [{"event_id": eid, "source": by_id[eid].source.model_dump(mode="json") if eid in by_id else None,
                         "label": by_id[eid].source.label() if eid in by_id else "original item could not be located",
                         "time_ist": by_id[eid].time_ist if eid in by_id else None,
                         "text": by_id[eid].text if eid in by_id else None} for eid in f.event_ids],
        })
    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "generated_by": actor,
        "synthetic": case.synthetic,
        "label": "SYNTHETIC DEMONSTRATION DATA" if case.synthetic else "CONTAINS CASE DATA: HANDLE AS RESTRICTED",
        "disclaimer": DISCLAIMER,
        "case": {"case_id": case.case_id, "title": case.title, "description": case.description,
                 "status": case.status, "created_at_utc": case.created_at.isoformat(timespec="seconds"),
                 "created_by": case.created_by},
        "results_current": case.processing_status in ("ok", "partial"),
        "evidence": [{"evidence_id": e.evidence_id, "file": e.original_filename, "role": e.role,
                      "type": e.detected_type, "bytes": e.size_bytes, "sha256": e.sha256,
                      "integrity_ok_at_export": integrity[e.evidence_id],
                      "uploaded_at_utc": e.uploaded_at.isoformat(timespec="seconds"), "uploaded_by": e.uploaded_by,
                      "source_details": e.source_meta,
                      "archive_parent_evidence_id": (e.provenance or {}).get("archive_parent_evidence_id"),
                      "archive_member_path": (e.provenance or {}).get("archive_member_path")} for e in evidence],
        "processing": None if run is None else {
            "run_id": run.run_id, "status": run.status, "started_at_utc": run.started_at.isoformat(timespec="seconds"),
            "extractor": (run.engine_info or {}).get("extractor"),
            "transcripts": (run.engine_info or {}).get("transcripts", []), "failures": run.failures, "log": run.log},
        "timeline": [{"event_id": e.event_id, "time_ist": e.time_ist, "time_utc": e.time_utc,
                      "time_status": e.time_status, "raw_time": e.raw_time, "source_kind": e.source_kind,
                      "source": e.source.model_dump(mode="json"), "sender": e.sender, "text": e.text,
                      "language": e.language, "needs_review": e.needs_review,
                      "claims": [c.model_dump() for c in e.claims],
                      "asr": e.asr.model_dump() if e.asr else None} for e in events],
        "flags": flag_items,
        "summary": {
            "events": len(events), "untimed_events": sum(1 for e in events if not e.time_utc),
            "flags": len(flags), "accepted": sum(1 for x in flag_items if x["status"] == "accepted"),
            "rejected": sum(1 for x in flag_items if x["status"] == "rejected"),
            "edited": sum(1 for x in flag_items if x["status"] == "edited"),
            "unresolved": sum(1 for x in flag_items if x["status"] == "open"),
        },
        "decisions": [d.model_dump() for d in decisions_for_case(case_id)],
        "methodology": METHODOLOGY,
        "limitations": LIMITATIONS,
    }
    return report


def write_json(case_id: str, actor: str) -> Path:
    report = build_report(case_id, actor)
    out = store.exports_dir(case_id) / f"{case_id}_report_{_stamp()}.json"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    audit.log("report_exported", actor, case_id, format="json", file=out.name)
    return out


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


FONT_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "C:/Windows/Fonts/Nirmala.ttf",
    "C:/Windows/Fonts/Nirmala.ttc",
]


def _font() -> tuple[Optional[str], set[int]]:
    from fontTools.ttLib import TTFont

    for path in FONT_CANDIDATES:
        if Path(path).exists():
            try:
                cmap = TTFont(path, fontNumber=0).getBestCmap() or {}
            except Exception:
                continue
            return path, set(cmap)
    return None, set()


RUPEE = "\u20b9"
RUPEE_FONTS = ["/System/Library/Fonts/Helvetica.ttc", *FONT_CANDIDATES]


def _rupee_font() -> Optional[str]:
    """Arial Unicode is older than the rupee sign, so that one character comes from another system font.

    Some system fonts contain it but cannot be embedded, which would stop the whole report. A font is
    used only if a one-character trial PDF works; otherwise the sign is boxed and the report says so.
    """
    from fontTools.ttLib import TTFont
    from fpdf import FPDF

    for path in RUPEE_FONTS:
        try:
            if not Path(path).exists():
                continue
            font = TTFont(path, fontNumber=0)
            if "glyf" in font and ord(RUPEE) in (font.getBestCmap() or {}):  # fpdf2 mislabels other outline types
                trial = FPDF()
                trial.add_page()
                trial.add_font("Rupee", "", path)
                trial.set_font("Rupee", "", 9)
                trial.cell(text=RUPEE)
                trial.output()
                return path
        except Exception:
            continue
    return None


def _shorten(text: str, limit: int = 220) -> str:
    """Cut at a space where possible, and never between a Hindi consonant and its vowel sign or conjunct."""
    if len(text) <= limit:
        return text
    cut = text.rfind(" ", limit - 40, limit + 1)
    if cut < 0:
        cut = limit
        while cut > 1 and (unicodedata.category(text[cut])[0] == "M" or text[cut - 1] in "\u094d\u200d\u200c"):
            cut -= 1
    return text[:cut] + " [shortened]"


NAVY, INK, GREY, RULE = (17, 34, 54), (25, 32, 40), (95, 107, 120), (205, 212, 220)
STATUS_LOOK = {"accepted": ("ACCEPTED BY REVIEWER", (28, 104, 64)), "edited": ("CORRECTED BY REVIEWER", (33, 84, 138)),
               "rejected": ("REJECTED BY REVIEWER", (150, 42, 35)), "open": ("NOT YET REVIEWED", (138, 88, 0))}


def write_pdf(case_id: str, actor: str, include_timeline: bool = True, reviewed_only: bool = False) -> Path:
    """Readable summary. Anything the options leave out is stated in the document itself."""
    from fpdf import FPDF
    from fpdf.enums import TableBordersLayout, XPos, YPos
    from fpdf.fonts import FontFace

    r = build_report(case_id, actor)
    font_path, glyphs = _font()
    unprintable = False

    def clean(text: object) -> str:
        nonlocal unprintable
        s = str(text if text is not None else "")
        if not font_path:
            out = s.encode("latin-1", "replace").decode("latin-1")
            unprintable |= out != s
            return out
        box, out = ("\u25a1" if 0x25A1 in glyphs else "?"), []
        for ch in s:
            if ord(ch) in glyphs or ch in "\n\t":
                out.append(ch)
            elif ch not in "\ufe0f\u200d\u200e\u200f":  # invisible joiners and marks
                out.append(box)
                unprintable = True
        return "".join(out)

    class Pdf(FPDF):
        def header(self):
            self.set_fill_color(*NAVY)
            self.rect(0, 0, self.w, 11, style="F")
            self.set_y(3)
            self.set_font(family, "", 8)
            self.set_text_color(255, 255, 255)
            self.cell(0, 5, clean(f"SachSaar case report   |   {r['case']['case_id']}   |   {r['label']}"),
                      new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            self.set_text_color(*INK)
            self.set_y(17)

        def footer(self):
            self.set_y(-12)
            self.set_font(family, "", 7)
            self.set_text_color(*GREY)
            self.cell(0, 5, clean(f"Analysis aid, not certified evidence. Page {self.page_no()}"), align="C")

    pdf = Pdf(format="A4")
    family = "Helvetica"
    if font_path:
        pdf.add_font("Uni", "", font_path)
        pdf.add_font("Uni", "B", font_path)
        family = "Uni"
        if ord(RUPEE) not in glyphs and (rupee := _rupee_font()):
            pdf.add_font("Rupee", "", rupee)
            pdf.set_fallback_fonts(["Rupee"], exact_match=False)
            glyphs.add(ord(RUPEE))  # clean() still replaces every other missing character
        try:
            # Explicit: otherwise the script is guessed from the first letter of each line, which is Latin here,
            # and Hindi vowel signs are printed in the wrong place.
            pdf.set_text_shaping(True, script="deva", direction="ltr")
        except Exception:
            pass
    pdf.set_title(f"SachSaar report {r['case']['case_id']}")
    pdf.set_margins(16, 17, 16)
    pdf.set_auto_page_break(True, margin=16)
    pdf.add_page()
    w = pdf.epw

    def write(text: str, size: float = 9, color=INK, gap: float = 0, indent: float = 0):
        pdf.set_font(family, "", size)
        pdf.set_text_color(*color)
        pdf.set_x(pdf.l_margin + indent)
        pdf.multi_cell(w - indent, size * 0.52, clean(text), align="L", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        if gap:
            pdf.ln(gap)

    def section(text: str):
        if pdf.will_page_break(28):
            pdf.add_page()
        pdf.ln(4)
        write(text, 13, NAVY, .8)
        pdf.set_draw_color(*RULE)
        pdf.line(pdf.l_margin, pdf.get_y(), pdf.l_margin + w, pdf.get_y())
        pdf.ln(2)

    def grid(headers: list[str], rows: list[list[str]], widths: tuple, size: float = 7.5):
        pdf.set_font(family, "", size)
        pdf.set_text_color(*INK)
        pdf.set_draw_color(*RULE)
        head = FontFace(color=GREY, fill_color=(241, 244, 247))
        with pdf.table(col_widths=widths, text_align="LEFT", line_height=size * 0.52, padding=1.1, headings_style=head,
                       borders_layout=TableBordersLayout.HORIZONTAL_LINES) as t:
            for row in [headers, *rows]:
                t.row([clean(c) for c in row])

    s = r["summary"]
    write(r["case"]["title"], 18, NAVY, 1)
    write(f"Case {r['case']['case_id']}, status {r['case']['status'].replace('_', ' ')}. "
          f"Generated {r['generated_at_utc']} by {r['generated_by']}.", 9, GREY, 2)
    write(r["disclaimer"], 9, INK, 1.5)
    if not r["results_current"]:
        write(STALE_NOTE, 9, STATUS_LOOK["rejected"][1], 1)

    section("Summary")
    grid(["Events", "No readable time", "Findings", "Accepted", "Corrected", "Rejected", "Not yet reviewed"],
         [[str(s[k]) for k in ("events", "untimed_events", "flags", "accepted", "edited", "rejected", "unresolved")]],
         (1, 1, 1, 1, 1, 1, 1), 9)

    def finding(f: dict):
        if pdf.will_page_break(52):
            pdf.add_page()
        label, color = STATUS_LOOK[f["status"]]
        write(f"{f['flag_id']}   {FINDING_NAMES.get(f['subtype'], f['subtype'])}", 11, INK, .3)
        c = f["confidence"]
        write(f"{label}   |   {c['band']} confidence band (not a probability)", 8, color, .8)
        if f["edited_finding"]:
            write(f"Corrected finding, by the reviewer: {f['edited_finding']}", 9.5, STATUS_LOOK["edited"][1], .5)
        for name, key in (("The record states", "stated"), ("Other records show", "observed"),
                          ("SachSaar's interpretation", "inferred"), ("Not verified", "unverified")):
            write(f"{name}: {f['reason'][key]}", 9, INK, .4)
        if f["reviewer_note"]:
            write(f"Reviewer note: {f['reviewer_note']} ({f['reviewer']}, {f['decided_at_utc']})", 9, INK, .4)
        for src in f["sources"]:
            write(f"Source: {src['label']}, {ist_label(src['time_ist'])}, event {src['event_id']}", 8, GREY, indent=3)
        write(f"Rule {f['rule_id']} {f['rule_params']}; rule {c['rule']}, evidence {c['completeness']}, "
              f"model {c['model'].replace('_', ' ')}.", 7.5, GREY, 3, indent=3)

    groups = [("Reviewed by an investigator", ("accepted", "edited"), ""), ("Not yet reviewed", ("open",), UNREVIEWED_NOTE),
              ("Rejected by an investigator", ("rejected",), "Kept for the record. The reviewer did not accept these.")]
    section("Findings")
    if not r["flags"]:
        write("No rule fired for this case.")
    for title, statuses, note in groups:
        items = [f for f in r["flags"] if f["status"] in statuses]
        if not items:
            continue
        if statuses == ("open",) and reviewed_only:
            n = len(items)
            write(f"{n} finding{'s' if n > 1 else ''} not yet reviewed {'were' if n > 1 else 'was'} left out of this PDF "
                  "by choice. The JSON report contains every finding.", 9, STATUS_LOOK["open"][1], 2)
            continue
        if pdf.will_page_break(60):
            pdf.add_page()
        write(f"{title} ({len(items)})", 11.5, NAVY, .5)
        if note:
            write(note, 8.5, GREY, 1.5)
        for f in items:
            finding(f)

    section("Decision history")
    if r["decisions"]:
        grid(["Time (UTC)", "Reviewer", "Finding", "Decision", "Note"],
             [[d["time_utc"], d["reviewer"], d["flag_id"], f"{d['previous_status']} to {d['new_status']}", d["note"] or ""]
              for d in r["decisions"]], (23, 18, 14, 20, 45))
    else:
        write("No reviewer decisions recorded.")

    section("Evidence and integrity")
    grid(["ID", "Original file, SHA-256", "Type", "At export"],
         [[e["evidence_id"], f"{e['file']}\n{e['sha256']}", f"{e['type']}, {e['bytes']:,} bytes",
           "Verified" if e["integrity_ok_at_export"] else "FAILED"] for e in r["evidence"]], (17, 78, 24, 15))
    if r["processing"]:
        pr = r["processing"]
        pdf.ln(2)
        write(f"Processing run {pr['run_id']} ({pr['status']}), started {pr['started_at_utc']} UTC, claims found by "
              f"{pr['extractor']}.", 8, GREY)
        for t in pr["transcripts"]:
            kind = "hand-written REFERENCE transcript, not speech recognition" if t["kind"] == "reference_transcript" else \
                f"speech recognition, {t['engine']} {t['model']}" + (" (saved earlier)" if t["cached"] else " (live)")
            write(f"{t['file']}: {kind}", 8, GREY)
        for f in pr["failures"]:
            write(f"Failure: {f['file']}: {f['error']}", 8, STATUS_LOOK["rejected"][1])

    section("Timeline")
    if include_timeline:
        rows = []
        for e in r["timeline"]:
            time_ = ist_label(e["time_ist"]).removesuffix(" IST") if e["time_ist"] else f"No time (written: {e['raw_time'] or 'none'})"
            text = _shorten(e["text"].replace("\n", " "))
            rows.append([time_ + ("\nneeds review" if e["needs_review"] else ""), e["sender"], f"{text}\n{_label(e['source'])}"])
        if rows:
            grid(["Time (IST)", "Sender", "Record and where it is"], rows, (27, 26, 97))
        else:
            write("No events.")
    else:
        write(f"The timeline was left out of this PDF by choice ({len(r['timeline'])} events). The JSON report contains it.",
              9, STATUS_LOOK["open"][1])

    section("Method and limits")
    for m in r["methodology"] + r["limitations"]:
        write(f"-  {m}", 8.5, INK, .5)
    if unprintable:
        write("Some characters, such as emoji, cannot be printed with this computer's PDF font and appear as a box or a "
              "question mark. The JSON report keeps every character exactly.", 8.5, GREY)

    out = store.exports_dir(case_id) / f"{case_id}_report_{_stamp()}.pdf"
    pdf.output(str(out))
    audit.log("report_exported", actor, case_id, format="pdf", file=out.name, include_timeline=include_timeline,
              reviewed_only=reviewed_only)
    return out


def _label(src: dict) -> str:
    if src.get("line") and src.get("segment"):
        return f"{src['file']} {src['segment']} (line {src['line']})"
    if src.get("line"):
        return f"{src['file']} line {src['line']}"
    if src.get("row") and src.get("segment"):
        return f"{src['file']} {src['segment']} (row {src['row']})"
    if src.get("row"):
        return f"{src['file']} row {src['row']}"
    if src.get("audio_start") is not None:
        return f"{src['file']} {src['audio_start']:.1f}s to {(src.get('audio_end') or src['audio_start']):.1f}s"
    if src.get("segment"):
        return f"{src['file']} {src['segment']}"
    return src.get("file", "")
