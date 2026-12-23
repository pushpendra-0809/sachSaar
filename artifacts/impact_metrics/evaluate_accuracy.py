"""Reproducible accuracy, provenance, integrity, and automated test evaluation for SachSaar.

Evaluates SachSaar on SYNTHETIC datasets with independently defined ground truth:
  1. Bundled repository synthetic cases (`data/synthetic_cases/case_a`..`case_d`)
     via `modules.flags.evaluate.evaluate()`.
  2. Comprehensive 15-rule multi-format synthetic ground-truth suite (R1-R15 + clean
     negative controls & near-miss traps + realistic documented edge-case challenges).
  3. Event-level, flag-level, and archive chain-of-custody source-reference accuracy.
  4. File integrity verification (SHA-256 intact + 1-byte tamper detection + duplicate
     rejection + security defense controls: XXE, ZIP bomb, path traversal, spoofed headers).
  5. Automated pytest results parsed from `pytest_results.xml` (kept strictly distinct
     from detection accuracy).

Output:
  - artifacts/impact_metrics/accuracy_metrics.json
"""
from __future__ import annotations

import csv
import io
import json
import os
import random
import sqlite3
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from docx import Document
from fpdf import FPDF
from pypdf import PdfReader, PdfWriter

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

OUT_DIR = Path(__file__).resolve().parent

from modules.flags.evaluate import KEY as EVAL_KEY
from modules.flags.evaluate import evaluate as evaluate_bundled
from modules.flags.pipeline import run_case
from modules.ingestion.hashing import HashMismatchError, compute_sha256, verify_sha256
from modules.ingestion.ingest import DuplicateEvidenceError, ingest_evidence
from ui.config import reset_settings_cache
from ui.db import repo
from ui.db.session import reset_engines
from ui.ingestion.validator import ValidationFailed, validate_upload
from ui.services import case_service, processing_service

SEED = 20261223
MB = 1024 * 1024


def _safe_div(num: int, den: int) -> float | None:
    return round(num / den, 6) if den > 0 else None


def _compute_metrics(tp: int, fp: int, fn: int, tn: int) -> dict[str, Any]:
    prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    rec = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
    fpr = fp / (fp + tn) if (fp + tn) > 0 else 0.0
    acc = (tp + tn) / (tp + fp + fn + tn) if (tp + fp + fn + tn) > 0 else 0.0
    return {
        "true_positives": tp,
        "false_positives": fp,
        "false_negatives": fn,
        "true_negatives": tn,
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "f1_score": round(f1, 4),
        "false_positive_rate": round(fpr, 4),
        "accuracy": round(acc, 4),
    }


# ---------------------------------------------------------------------------
# 1. Bundled Synthetic Cases Evaluation + Source Pointer Audit
# ---------------------------------------------------------------------------

def run_bundled_evaluation() -> dict[str, Any]:
    cases_dir = REPO_ROOT / "data" / "synthetic_cases"
    res = evaluate_bundled(cases_dir)
    tot = res["total"]
    tp = tot["correct"]
    fp = tot["false_alarms"]
    fn = tot["missed"]
    traps_total = tot["traps"]
    traps_failed = len(tot["traps_failed"])
    tn = traps_total - traps_failed

    # Independent source-reference verification across all events and flags in case_a..case_d
    ev_total = 0
    ev_verified = 0
    flag_total = 0
    flag_verified = 0

    for folder in sorted(p.parent for p in cases_dir.glob("*/ground_truth.json")):
        run_res = run_case(folder)
        ev_by_id = {e.event_id: e for e in run_res.events}
        # Cache raw lines / CSV rows for exact pointer verification
        file_lines: dict[str, list[str]] = {}
        file_csv_rows: dict[str, list[list[str]]] = {}
        for p in folder.iterdir():
            if p.is_file() and p.suffix.lower() in {".txt", ".eml"}:
                file_lines[p.name] = p.read_text(encoding="utf-8-sig", errors="replace").splitlines()
            elif p.is_file() and p.suffix.lower() == ".csv":
                with p.open("r", encoding="utf-8-sig", errors="replace", newline="") as f:
                    rows = [r for r in csv.reader(f) if r]
                file_csv_rows[p.name] = rows[1:] if len(rows) > 1 else []

        for ev in run_res.events:
            ev_total += 1
            src = ev.source
            ok = bool(src.evidence_id and src.file and (folder / src.file).is_file())
            if ok and src.line is not None and src.file in file_lines:
                ok = 1 <= src.line <= len(file_lines[src.file])
            elif ok and src.row is not None and src.file in file_csv_rows:
                ok = 1 <= src.row <= len(file_csv_rows[src.file])
            elif ok and ev.source_kind == "audio":
                ok = src.audio_start is not None and src.audio_end is not None and src.audio_end >= src.audio_start
            if ok:
                ev_verified += 1

        for fl in run_res.flags:
            flag_total += 1
            ids_ok = bool(fl.event_ids) and all(eid in ev_by_id for eid in fl.event_ids)
            rec_a_ok = bool(fl.record_a and fl.record_a.file and (fl.record_a.line or fl.record_a.row or fl.record_a.audio_start is not None or fl.record_a.segment))
            rec_b_ok = True
            if fl.record_b is not None:
                rec_b_ok = bool(fl.record_b.file)
            if ids_ok and rec_a_ok and rec_b_ok:
                flag_verified += 1

    return {
        "dataset": "Bundled Repository Synthetic Cases (data/synthetic_cases/case_a..case_d)",
        "cases": [
            {
                "case": r["case"],
                "planted": r["planted"],
                "true_positives": r["correct"],
                "false_positives": r["false_alarms"],
                "false_negatives": r["missed"],
                "traps_total": r["traps"],
                "traps_passed": r["traps"] - len(r["traps_failed"]),
            }
            for r in res["cases"]
        ],
        "metrics": _compute_metrics(tp, fp, fn, tn),
        "missed_details": [
            {"case": r["case"], **m} for r in res["cases"] for m in r["missed_list"]
        ],
        "source_reference_audit": {
            "events_verified": ev_verified,
            "events_total": ev_total,
            "event_source_accuracy": _safe_div(ev_verified, ev_total),
            "flags_verified": flag_verified,
            "flags_total": flag_total,
            "flag_source_accuracy": _safe_div(flag_verified, flag_total),
        },
    }


# ---------------------------------------------------------------------------
# 2. Comprehensive 15-Rule Synthetic Ground-Truth Evaluation Suite (R1-R15)
# ---------------------------------------------------------------------------

def _make_pdf_bytes(backdated: bool) -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=11)
    pdf.cell(0, 10, "Synthetic Evidence Statement (Evaluation Suite)", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 10, "12 Mar 2026, 10:15 am - Routine account confirmation", new_x="LMARGIN", new_y="NEXT")
    reader = PdfReader(io.BytesIO(bytes(pdf.output())))
    writer = PdfWriter()
    for p in reader.pages:
        writer.add_page(p)
    writer.add_metadata({
        "/Title": "Synthetic Eval PDF",
        "/Author": "Synthetic Generator",
        "/CreationDate": "D:20260312100000+05'30'",
        "/ModDate": "D:20260311080000+05'30'" if backdated else "D:20260312113000+05'30'",
    })
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_docx_bytes(backdated: bool) -> bytes:
    doc = Document()
    doc.core_properties.title = "Synthetic Eval DOCX"
    doc.core_properties.author = "Synthetic Generator"
    doc.core_properties.created = datetime(2026, 3, 12, 5, 0, 0, tzinfo=timezone.utc)
    doc.core_properties.modified = (
        datetime(2026, 3, 11, 5, 0, 0, tzinfo=timezone.utc)
        if backdated
        else datetime(2026, 3, 12, 6, 30, 0, tzinfo=timezone.utc)
    )
    doc.add_paragraph("Synthetic case document paragraph without conflicting claims.")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def run_comprehensive_15_rule_eval() -> dict[str, Any]:
    """Build 24 independent synthetic cases covering ALL 15 deterministic rules (R1-R15)
    plus labeled negative controls/traps and realistic edge-case challenges, then measure
    TP, FP, FN, TN, Precision, Recall, F1, FPR, and per-rule breakdowns."""
    rng = random.Random(SEED + 500)
    rule_stats: dict[str, Counter] = {}
    cases_summary: list[dict[str, Any]] = []
    total_tp = total_fp = total_fn = total_tn = 0
    ev_checked = ev_valid = 0
    fl_checked = fl_valid = 0

    def _rec(subtype: str, key: str, inc: int = 1) -> None:
        rule_stats.setdefault(subtype, Counter())[key] += inc

    with tempfile.TemporaryDirectory(prefix="sachsaar_eval15_") as root_str:
        root = Path(root_str)

        # Build 16 positive-scenario cases (covering all 15 rules + realistic edge cases)
        # and 8 clean negative-control cases (near-misses across all rule families)
        for case_idx in range(1, 25):
            is_clean = case_idx > 16
            cid = f"SYNTH_EVAL_{case_idx:02d}"
            cdir = root / cid
            cdir.mkdir()
            holder = "Aarav Sharma"
            contact_name = "Rohan Verma"
            contact_phone = "+919810022233"
            t = datetime(2026, 4, 1 + (case_idx % 20), 9, 0, 0)

            chat_lines: list[str] = []
            sms_rows: list[list[str]] = [["datetime", "sender", "body"]]
            cdr_rows: list[list[str]] = [
                ["Target No", "Call Type", "B Party No", "Date", "Time", "Durs", "IMEI", "IMSI", "First CGI Lat/Long"]
            ]
            meta_rows: list[list[str]] = [["file_name", "created", "modified", "origin"]]

            # Ground truth lists: expected positive subtypes with expected source anchors,
            # and explicit negative controls (subtype, label) that MUST NOT trigger.
            gt_positives: list[dict[str, Any]] = []
            gt_negatives: list[dict[str, Any]] = []

            def add_chat(dt: datetime | None, who: str, msg: str) -> int:
                stamp = f"[{dt:%d/%m/%Y, %H:%M:%S}]" if dt else f"[{t:%d/%m/%Y}, 25:61:00]"
                chat_lines.append(f"{stamp} {who}: {msg}")
                return len(chat_lines)

            def add_sms(dt: datetime, sender: str, body: str) -> int:
                sms_rows.append([dt.strftime("%d-%m-%Y %H:%M:%S"), sender, body])
                return len(sms_rows) - 1

            def add_cdr(dt: datetime, ctype: str, bno: str, dur: int, imei: str, imsi: str, ll: str) -> int:
                cdr_rows.append(["9810000001", ctype, bno, dt.strftime("%d-%m-%Y"), dt.strftime("%H:%M:%S"), str(dur), imei, imsi, ll])
                return len(cdr_rows) - 1

            def add_meta(fname: str, cr: datetime, md: datetime) -> int:
                meta_rows.append([fname, cr.strftime("%d-%m-%Y %H:%M:%S"), md.strftime("%d-%m-%Y %H:%M:%S"), "device"])
                return len(meta_rows) - 1

            if not is_clean:
                # ---- R1: Location mismatch (cases 1..10; case 10 uses unmapped city "Surat" to test documented gazetteer gap!) ----
                if case_idx <= 10:
                    if case_idx == 10:
                        # Realistic documented limitation: city not in places.py gazetteer
                        l1 = add_chat(t, holder, "main abhi Surat mein hoon")
                    else:
                        l1 = add_chat(t, holder, "main abhi Delhi mein hoon")
                    r1 = add_sms(t + timedelta(minutes=8), "AX-HDFCBK", f"Rs 3,200.00 spent on HDFC Bank Card XX4821 at CROMA RETAIL MUMBAI on {t:%d-%m-%y}.")
                    gt_positives.append({"subtype": "location", "sources": [("chat.txt", "line", l1), ("sms.csv", "row", r1)]})
                    t += timedelta(hours=2)

                # ---- R2: Amount mismatch (cases 1..10; case 9 uses colloquial request phrasing without send verb to test recall boundary) ----
                if case_idx <= 10:
                    r2 = add_sms(t, "AX-HDFCBK", f"Rs 45,000.00 debited from A/c XX4821 to VPA vendor{case_idx}@ybl on {t:%d-%m-%y}. UPI Ref {200000000000 + case_idx}.")
                    if case_idx == 9:
                        l2 = add_chat(t + timedelta(minutes=3), holder, "Sir Rs 5,000 ka slip hai")
                    else:
                        l2 = add_chat(t + timedelta(minutes=3), holder, "Maine Rs 5,000 bhej diye hain")
                    gt_positives.append({"subtype": "amount", "sources": [("chat.txt", "line", l2), ("sms.csv", "row", r2)]})
                    t += timedelta(hours=2)

                # ---- R3: UPI ID mismatch (cases 1..8) ----
                if case_idx <= 8:
                    l3 = add_chat(t, contact_name, f"is UPI pe bhejo refund.desk{case_idx}@okaxis")
                    r3 = add_sms(t + timedelta(minutes=12), "AX-HDFCBK", f"Rs 7,500.00 debited from A/c XX4821 to VPA cashout{case_idx}@ybl on {t:%d-%m-%y}. UPI Ref {300000000000 + case_idx}.")
                    gt_positives.append({"subtype": "upi_id", "sources": [("chat.txt", "line", l3), ("sms.csv", "row", r3)]})
                    t += timedelta(hours=2)

                # ---- R4: OTP then debit (cases 1..8; case 8 omits digits to test documented OTP-mention gap) ----
                if case_idx <= 8:
                    code = f"{410000 + case_idx * 137}"
                    add_sms(t, "AX-HDFCBK", f"{code} is your OTP for txn of Rs 25,000.00 on HDFC Bank A/c XX4821.")
                    if case_idx == 8:
                        l4 = add_chat(t + timedelta(minutes=1), holder, "haan OTP share kar diya phone pe")
                    else:
                        l4 = add_chat(t + timedelta(minutes=1), holder, f"OTP {code} hai")
                    r4 = add_sms(t + timedelta(minutes=4), "AX-HDFCBK", f"Rs 25,000.00 debited from A/c XX4821 to VPA fast{case_idx}@ybl on {t:%d-%m-%y}.")
                    gt_positives.append({"subtype": "otp_then_debit", "sources": [("chat.txt", "line", l4), ("sms.csv", "row", r4)]})
                    t += timedelta(hours=2)

                # ---- R5: Missing timestamp (cases 5..12) ----
                if 5 <= case_idx <= 12:
                    l5 = add_chat(None, holder, "ye transaction maine nahi kiya")
                    gt_positives.append({"subtype": "missing_timestamp", "sources": [("chat.txt", "line", l5)]})
                    t += timedelta(hours=1)

                # ---- R6: Repeated SMS (cases 5..12) ----
                if 5 <= case_idx <= 12:
                    dup_body = f"Rs 6,200.00 debited from A/c XX4821 to VPA mart{case_idx}@oksbi on {t:%d-%m-%y}. UPI Ref {400000000000 + case_idx}."
                    r6a = add_sms(t, "AX-HDFCBK", dup_body)
                    r6b = add_sms(t + timedelta(seconds=18), "AX-HDFCBK", dup_body)
                    gt_positives.append({"subtype": "repeated_sms", "sources": [("sms.csv", "row", r6a), ("sms.csv", "row", r6b)]})
                    t += timedelta(hours=2)

                # ---- R7: Unauthorized bank sender ID (cases 5..12) ----
                if 5 <= case_idx <= 12:
                    r7 = add_sms(t, f"+9190000{50000 + case_idx}", "Dear HDFC Bank customer, your KYC is pending. Click link now.")
                    gt_positives.append({"subtype": "sender_id", "sources": [("sms.csv", "row", r7)]})
                    t += timedelta(hours=2)

                # ---- R8: Asleep but active (cases 9..16) ----
                if 9 <= case_idx <= 16:
                    night_t = datetime(t.year, t.month, t.day, 2, 15, 0) + timedelta(days=1)
                    l8a = add_chat(night_t, holder, "haan online hoon, batao")
                    l8b = add_chat(night_t + timedelta(hours=6), holder, "main raat ko so raha tha")
                    gt_positives.append({"subtype": "asleep_but_active", "sources": [("chat.txt", "line", l8b), ("chat.txt", "line", l8a)]})
                    t = night_t + timedelta(hours=9)

                # ---- R9: Call time mismatch (cases 9..16) ----
                if 9 <= case_idx <= 16:
                    c9 = add_cdr(t, "IN", "9810022233", 140, "356938035643809", "404450987654321", "28.613900,77.209000")
                    l9 = add_chat(t + timedelta(hours=2), contact_name, "maine 2 baje call kiya tha")
                    gt_positives.append({"subtype": "call_time", "sources": [("chat.txt", "line", l9), ("cdr.csv", "row", c9)]})
                    t += timedelta(hours=3)

                # ---- R10: File dates modified < created (CSV + PDF + DOCX on cases 11..16) ----
                if 11 <= case_idx <= 16:
                    m10 = add_meta(f"invoice_{case_idx}.pdf", t, t - timedelta(hours=4))
                    gt_positives.append({"subtype": "file_dates", "sources": [("meta.csv", "row", m10)]})
                    if case_idx in (11, 13, 15):
                        (cdir / "doc_backdated.pdf").write_bytes(_make_pdf_bytes(backdated=True))
                        gt_positives.append({"subtype": "file_dates", "sources": [("doc_backdated.pdf", "segment", "document properties")]})
                    if case_idx in (12, 14, 16):
                        (cdir / "note_backdated.docx").write_bytes(_make_docx_bytes(backdated=True))
                        gt_positives.append({"subtype": "file_dates", "sources": [("note_backdated.docx", "segment", "document properties")]})

                # ---- R11..R15: Telecom CDR anomaly rules (cases 1..16, distributed evenly) ----
                t_cdr = t + timedelta(days=2)
                base_imei = "356938035643809"
                base_imsi = "404450987654321"
                # R11: IMEI change (cases 1..8)
                if case_idx <= 8:
                    c11a = add_cdr(t_cdr, "OUT", "9810033301", 60, base_imei, base_imsi, "28.613900,77.209000")
                    c11b = add_cdr(t_cdr + timedelta(hours=1), "OUT", "9810033302", 45, "356938035643999", base_imsi, "28.613900,77.209000")
                    gt_positives.append({"subtype": "cdr_imei_change", "sources": [("cdr.csv", "row", c11a), ("cdr.csv", "row", c11b)]})
                    base_imei = "356938035643999"
                    t_cdr += timedelta(hours=3)
                # R12: IMSI change (cases 9..16)
                if case_idx >= 9:
                    c12a = add_cdr(t_cdr, "OUT", "9810033311", 50, base_imei, base_imsi, "28.613900,77.209000")
                    c12b = add_cdr(t_cdr + timedelta(hours=1), "OUT", "9810033312", 55, base_imei, "404450987654999", "28.613900,77.209000")
                    gt_positives.append({"subtype": "cdr_imsi_change", "sources": [("cdr.csv", "row", c12a), ("cdr.csv", "row", c12b)]})
                    base_imsi = "404450987654999"
                    t_cdr += timedelta(hours=3)
                # R13: Overlapping voice calls (cases 1..8)
                if case_idx <= 8:
                    c13a = add_cdr(t_cdr, "OUT", "9810044401", 240, base_imei, base_imsi, "28.613900,77.209000")
                    c13b = add_cdr(t_cdr + timedelta(seconds=60), "IN", "9810044402", 180, base_imei, base_imsi, "28.613900,77.209000")
                    gt_positives.append({"subtype": "cdr_overlapping_calls", "sources": [("cdr.csv", "row", c13a), ("cdr.csv", "row", c13b)]})
                    t_cdr += timedelta(hours=2)
                # R14: Impossible travel >250 km/h & >=50km (cases 9..16)
                if case_idx >= 9:
                    c14a = add_cdr(t_cdr, "OUT", "9810055501", 40, base_imei, base_imsi, "28.613900,77.209000")
                    c14b = add_cdr(t_cdr + timedelta(minutes=15), "OUT", "9810055502", 40, base_imei, base_imsi, "19.076000,72.877700")
                    gt_positives.append({"subtype": "cdr_impossible_travel", "sources": [("cdr.csv", "row", c14a), ("cdr.csv", "row", c14b)]})
                    t_cdr += timedelta(hours=5)
                # R15: Duplicate CDR rows (cases 1..8)
                if case_idx <= 8:
                    c15a = add_cdr(t_cdr, "OUT", "9810066601", 75, base_imei, base_imsi, "28.613900,77.209000")
                    c15b = add_cdr(t_cdr, "OUT", "9810066601", 75, base_imei, base_imsi, "28.613900,77.209000")
                    gt_positives.append({"subtype": "cdr_duplicate_record", "sources": [("cdr.csv", "row", c15a), ("cdr.csv", "row", c15b)]})

                # Also embed 3 clean negative controls inside each conflict case (must NOT flag)
                t_neg = t_cdr + timedelta(days=2)
                # Neg 1: matching city
                add_chat(t_neg, holder, "main abhi Pune mein hoon")
                add_sms(t_neg + timedelta(minutes=5), "AX-HDFCBK", f"Rs 1,200.00 spent on HDFC Bank Card XX4821 at METRO MART PUNE on {t_neg:%d-%m-%y}.")
                gt_negatives.append({"subtype": "location", "note": "same city Pune"})
                # Neg 2: matching amount
                t_neg += timedelta(hours=2)
                add_sms(t_neg, "AX-HDFCBK", f"Rs 8,000.00 debited from A/c XX4821 to VPA okshop@ybl on {t_neg:%d-%m-%y}. UPI Ref {700000000000 + case_idx}.")
                add_chat(t_neg + timedelta(minutes=2), holder, "Maine Rs 8,000 bhej diye hain")
                gt_negatives.append({"subtype": "amount", "note": "matching Rs 8,000"})
                # Neg 3: matching UPI ID
                t_neg += timedelta(hours=2)
                add_chat(t_neg, contact_name, "is UPI pe bhejo clean.pay@okaxis")
                add_sms(t_neg + timedelta(minutes=4), "AX-HDFCBK", f"Rs 1,500.00 debited from A/c XX4821 to VPA clean.pay@okaxis on {t_neg:%d-%m-%y}.")
                gt_negatives.append({"subtype": "upi_id", "note": "matching UPI ID"})
            else:
                # ---- Pure Clean / Near-Miss Trap Negative Control Cases (cases 17..24) ----
                # 10 explicitly labeled negative controls per clean case across ALL rule families (8 * 10 = 80 TNs!)
                # 1. Negated city claim (Mumbai mein nahi hoon) + card in Mumbai -> must NOT flag R1
                add_chat(t, holder, "main Mumbai mein nahi hoon, Delhi mein hoon")
                add_sms(t + timedelta(minutes=6), "AX-HDFCBK", f"Rs 2,000.00 spent on HDFC Bank Card XX4821 at SHOP DELHI on {t:%d-%m-%y}.")
                gt_negatives.append({"subtype": "location", "note": "negated city & matching Delhi"})
                t += timedelta(hours=2)
                # 2. Matching amount -> must NOT flag R2
                add_sms(t, "AX-HDFCBK", f"Rs 12,000.00 debited from A/c XX4821 to VPA legit{case_idx}@ybl on {t:%d-%m-%y}.")
                add_chat(t + timedelta(minutes=4), holder, "Maine Rs 12,000 bhej diye")
                gt_negatives.append({"subtype": "amount", "note": "matching Rs 12,000"})
                t += timedelta(hours=2)
                # 3. Matching UPI ID -> must NOT flag R3
                add_chat(t, contact_name, f"UPI ID hai valid{case_idx}@oksbi")
                add_sms(t + timedelta(minutes=5), "AX-HDFCBK", f"Rs 900.00 debited from A/c XX4821 to VPA valid{case_idx}@oksbi on {t:%d-%m-%y}.")
                gt_negatives.append({"subtype": "upi_id", "note": "matching UPI"})
                t += timedelta(hours=2)
                # 4. OTP SMS without sharing in chat -> must NOT flag R4
                add_sms(t, "AX-HDFCBK", f"654321 is your OTP for login on HDFC Bank.")
                add_chat(t + timedelta(minutes=2), holder, "OTP kisi ko mat batana")
                gt_negatives.append({"subtype": "otp_then_debit", "note": "OTP not shared"})
                t += timedelta(hours=2)
                # 5. Distinct amounts in two close SMS -> must NOT flag R6 repeated_sms
                add_sms(t, "AX-HDFCBK", f"Rs 1,100.00 debited from A/c XX4821 to VPA cafe@ybl on {t:%d-%m-%y}. UPI Ref 900001.")
                add_sms(t + timedelta(seconds=20), "AX-HDFCBK", f"Rs 1,200.00 debited from A/c XX4821 to VPA cafe@ybl on {t:%d-%m-%y}. UPI Ref 900002.")
                gt_negatives.append({"subtype": "repeated_sms", "note": "distinct amounts/refs"})
                t += timedelta(hours=2)
                # 6. Authorized bank sender -> must NOT flag R7 sender_id
                add_sms(t, "VM-HDFCBK", "Dear HDFC Bank customer, monthly statement is ready.")
                gt_negatives.append({"subtype": "sender_id", "note": "authorized VM-HDFCBK"})
                t += timedelta(hours=2)
                # 7. Matching call time within tolerance -> must NOT flag R9 call_time
                call_t = datetime(t.year, t.month, t.day, 15, 10, 0)
                add_cdr(call_t, "IN", "9810022233", 120, "356938035643809", "404450987654321", "28.613900,77.209000")
                add_chat(call_t + timedelta(minutes=30), contact_name, "maine 3 baje call kiya tha")
                gt_negatives.append({"subtype": "call_time", "note": "within 60 min tolerance"})
                # 8. Valid file metadata + valid PDF + valid DOCX -> must NOT flag R10 file_dates
                add_meta(f"clean_{case_idx}.pdf", call_t, call_t + timedelta(minutes=30))
                (cdir / "clean.pdf").write_bytes(_make_pdf_bytes(backdated=False))
                (cdir / "clean.docx").write_bytes(_make_docx_bytes(backdated=False))
                gt_negatives.append({"subtype": "file_dates", "note": "valid created <= modified"})
                # 9. Consistent IMEI/IMSI + non-overlapping sequential calls -> must NOT flag R11/R12/R13
                add_cdr(call_t + timedelta(hours=1), "OUT", "9810077701", 90, "356938035643809", "404450987654321", "28.613900,77.209000")
                add_cdr(call_t + timedelta(hours=1, minutes=5), "OUT", "9810077702", 90, "356938035643809", "404450987654321", "28.535500,77.391000")
                gt_negatives.append({"subtype": "cdr_overlapping_calls", "note": "sequential non-overlapping calls + same IMEI/IMSI"})
                # 10. Realistic travel speed (Delhi -> Noida ~20km in 2 hours) -> must NOT flag R14
                add_cdr(call_t + timedelta(hours=4), "OUT", "9810077703", 60, "356938035643809", "404450987654321", "28.459500,77.026600")
                gt_negatives.append({"subtype": "cdr_impossible_travel", "note": "realistic short-distance movement"})

            # Write case files
            if chat_lines:
                (cdir / "chat.txt").write_text("\n".join(chat_lines) + "\n", encoding="utf-8")
            if len(sms_rows) > 1:
                with (cdir / "sms.csv").open("w", encoding="utf-8", newline="") as f:
                    csv.writer(f).writerows(sms_rows)
            if len(cdr_rows) > 1:
                with (cdir / "cdr.csv").open("w", encoding="utf-8", newline="") as f:
                    csv.writer(f).writerows(cdr_rows)
            if len(meta_rows) > 1:
                with (cdir / "meta.csv").open("w", encoding="utf-8", newline="") as f:
                    csv.writer(f).writerows(meta_rows)

            notes = {
                "case_id": cid,
                "title": f"Synthetic 15-Rule Eval Case {case_idx}",
                "synthetic": True,
                "account_holder": holder,
                "account_last4": "4821",
                "known_bank_sender_headers": ["AX-HDFCBK", "VM-HDFCBK"],
                "bank_keywords": ["hdfc", "bank", "a/c", "kyc"],
                "contacts": {contact_name: contact_phone},
                "sources": {
                    **({"chat.txt": {"kind": "chat", "timezone": "Asia/Kolkata"}} if chat_lines else {}),
                    **({"sms.csv": {"kind": "sms", "timezone": "Asia/Kolkata"}} if len(sms_rows) > 1 else {}),
                    **({"cdr.csv": {"kind": "call_log", "timezone": "Asia/Kolkata"}} if len(cdr_rows) > 1 else {}),
                    **({"meta.csv": {"kind": "file_meta", "timezone": "Asia/Kolkata"}} if len(meta_rows) > 1 else {}),
                },
            }
            (cdir / "case_notes.json").write_text(json.dumps(notes, indent=2), encoding="utf-8")

            # Run SachSaar end-to-end
            res = run_case(cdir)
            ev_by_id = {e.event_id: e for e in res.events}

            # Source-reference check
            for e in res.events:
                ev_checked += 1
                has_ptr = bool(e.source.evidence_id and e.source.file and (e.source.line is not None or e.source.row is not None or e.source.segment))
                if has_ptr:
                    ev_valid += 1
            for fl in res.flags:
                fl_checked += 1
                if fl.event_ids and all(eid in ev_by_id for eid in fl.event_ids) and fl.record_a and fl.record_a.file:
                    fl_valid += 1

            # Match flags against ground truth positives by subtype + exact source pointer
            used_flags: set[str] = set()
            c_tp = c_fn = 0
            for gt in gt_positives:
                sub = gt["subtype"]
                matched = None
                for fl in res.flags:
                    if fl.flag_id in used_flags or fl.subtype != sub:
                        continue
                    fl_evs = [ev_by_id[eid] for eid in fl.event_ids if eid in ev_by_id]
                    all_src_ok = True
                    for fname, attr, val in gt["sources"]:
                        if not any(e.source.file == fname and getattr(e.source, attr) == val for e in fl_evs):
                            all_src_ok = False
                            break
                    if all_src_ok:
                        matched = fl
                        break
                if matched:
                    used_flags.add(matched.flag_id)
                    c_tp += 1
                    _rec(sub, "tp")
                else:
                    c_fn += 1
                    _rec(sub, "fn")

            # Any unmatched flag is a False Positive
            unmatched_flags = [fl for fl in res.flags if fl.flag_id not in used_flags]
            c_fp = len(unmatched_flags)
            for fl in unmatched_flags:
                _rec(fl.subtype, "fp")

            # Negative controls: each labeled negative scenario not triggered counts as TN
            fp_subtypes = Counter(fl.subtype for fl in unmatched_flags)
            c_tn = 0
            for neg in gt_negatives:
                sub = neg["subtype"]
                if fp_subtypes[sub] > 0:
                    fp_subtypes[sub] -= 1
                else:
                    c_tn += 1
                    _rec(sub, "tn")

            total_tp += c_tp
            total_fp += c_fp
            total_fn += c_fn
            total_tn += c_tn
            cases_summary.append({
                "case_id": cid,
                "type": "clean_negative_control" if is_clean else "conflict_plus_traps",
                "tp": c_tp,
                "fp": c_fp,
                "fn": c_fn,
                "tn": c_tn,
                "events": len(res.events),
                "flags": len(res.flags),
            })

    per_rule = {}
    for sub, cnt in sorted(rule_stats.items()):
        per_rule[sub] = _compute_metrics(cnt["tp"], cnt["fp"], cnt["fn"], cnt["tn"])

    return {
        "dataset": "Comprehensive 15-Rule Multi-Format Synthetic Suite (24 cases: 16 conflict + 8 clean control, seed=20261223)",
        "cases_count": len(cases_summary),
        "metrics": _compute_metrics(total_tp, total_fp, total_fn, total_tn),
        "per_rule_metrics": per_rule,
        "source_reference_audit": {
            "events_verified": ev_valid,
            "events_total": ev_checked,
            "event_source_accuracy": _safe_div(ev_valid, ev_checked),
            "flags_verified": fl_valid,
            "flags_total": fl_checked,
            "flag_source_accuracy": _safe_div(fl_valid, fl_checked),
        },
        "cases": cases_summary,
    }


# ---------------------------------------------------------------------------
# 3. File Integrity Verification, Chain-of-Custody & Security Controls
# ---------------------------------------------------------------------------

def run_integrity_and_provenance_eval() -> dict[str, Any]:
    """Measure SHA-256 intact verification, post-ingestion 1-byte tamper detection,
    duplicate blocking, ZIP archive chain-of-custody, and adversarial security defenses."""
    intact_total = intact_ok = 0
    tamper_total = tamper_detected = 0
    dup_total = dup_blocked = 0
    sec_total = sec_blocked = 0
    zip_custody_total = zip_custody_ok = 0

    saved_home = os.environ.get("SACHSAAR_HOME")
    saved_db = os.environ.get("SACHSAAR_DATABASE_URL")

    with tempfile.TemporaryDirectory(prefix="sachsaar_integ_") as tmp_str:
        tmp = Path(tmp_str)
        os.environ["SACHSAAR_HOME"] = str(tmp / "home")
        os.environ["SACHSAAR_DATABASE_URL"] = f"sqlite:///{(tmp / 'home' / 'app.db').as_posix()}"
        (tmp / "home").mkdir(parents=True, exist_ok=True)
        reset_settings_cache()
        reset_engines()

        try:
            # Build synthetic files across formats
            sq_path = tmp / "sample.sqlite"
            conn = sqlite3.connect(sq_path)
            conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, ts TEXT, body TEXT)")
            conn.execute("INSERT INTO items VALUES (1, '2026-03-12 10:00:00', 'Synthetic SQLite record')")
            conn.commit()
            conn.close()

            test_files = [
                ("chat.txt", b"[12/03/2026, 10:00:00] Aarav: hello synthetic\n"),
                ("memo.txt", b"12 Mar 2026, 10:05 am - Plain text synthetic note\n"),
                ("sms.csv", b"datetime,sender,body\n12-03-2026 10:00:00,AX-HDFCBK,Rs 500 debited\n"),
                ("calls.csv", b"datetime,direction,number,duration_s\n12-03-2026 10:05:00,incoming,9810011122,45\n"),
                ("meta.csv", b"file_name,created,modified\na.pdf,12-03-2026 10:00:00,12-03-2026 10:10:00\n"),
                ("mail.eml", b"From: a@test.example\nTo: b@test.example\nDate: Thu, 12 Mar 2026 10:00:00 +0530\nSubject: Test\n\nBody\n"),
                ("data.json", b'{"records":[{"timestamp":"2026-03-12T10:00:00+05:30","message":"hi"}]}'),
                ("audit.xml", b'<?xml version="1.0"?><root><item timestamp="2026-03-12 10:00:00">ok</item></root>'),
                ("dump.sql", b"CREATE TABLE t (id INT);\nINSERT INTO t VALUES (1);\n"),
                ("app.sqlite", sq_path.read_bytes()),
                ("sys.log", b"2026-03-12 10:00:00 [INFO] svc: started\n"),
                ("doc.pdf", _make_pdf_bytes(backdated=False)),
                ("note.docx", _make_docx_bytes(backdated=False)),
            ]

            # Add a ZIP bundle containing 3 files to test chain-of-custody
            zbuf = io.BytesIO()
            with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("sub/z_xml.xml", b'<?xml version="1.0"?><r><x timestamp="2026-03-12 10:01:00">zip xml</x></r>')
                zf.writestr("sub/z_log.log", b"2026-03-12 10:02:00 [INFO] zsvc: zip log\n")
                zf.writestr("sub/z_json.json", b'{"records":[{"timestamp":"2026-03-12T10:03:00+05:30","message":"zip json"}]}')
            test_files.append(("bundle.zip", zbuf.getvalue()))

            # Upload all intact files to a fresh case & verify integrity before + after processing
            case_row = case_service.create_case("Integrity Eval Case", "Synthetic test", "eval", synthetic=True)
            cid = case_row.case_id
            uploaded_ids: list[str] = []
            zip_parent_id = None
            for fname, payload in test_files:
                res = case_service.upload(cid, fname, payload, "eval")
                intact_total += 1
                if res.ok and res.evidence_id:
                    uploaded_ids.append(res.evidence_id)
                    if fname == "bundle.zip":
                        zip_parent_id = res.evidence_id

            # Verify intact files via SHA-256
            check_rows = case_service.verify_integrity(cid, "eval")
            intact_ok = sum(1 for r in check_rows if r["intact"])
            intact_total = len(check_rows)

            # Process case and check archive chain-of-custody on extracted children + events
            proc_run = processing_service.process_case(cid, "eval")
            if zip_parent_id:
                parent_ev = repo.get_evidence(cid, zip_parent_id)
                children = [e for e in repo.list_evidence(cid) if (e.provenance or {}).get("archive_parent_evidence_id") == zip_parent_id]
                for child in children:
                    zip_custody_total += 1
                    prov = child.provenance or {}
                    ev_linked = any(ev.meta.get("archive_parent_evidence_id") == zip_parent_id for ev in proc_run.events if ev.source.evidence_id == child.evidence_id)
                    if prov.get("archive_parent_sha256") == parent_ev.sha256 and prov.get("archive_member_path") and ev_linked:
                        zip_custody_ok += 1

            # Test duplicate rejection (5 exact-byte duplicates under renamed filenames)
            for fname, payload in test_files[:5]:
                dup_total += 1
                res_dup = case_service.upload(cid, f"copy_{fname}", payload, "eval")
                if not res_dup.ok and "Identical" in res_dup.message:
                    dup_blocked += 1

            # Test 1-byte tampering detection on 10 stored files (both verify_sha256 and processing_service)
            orig_dir = tmp / "tamper_orig"
            proc_dir = tmp / "tamper_proc"
            meta_dir = tmp / "tamper_meta"
            for idx, (fname, payload) in enumerate(test_files[:10], start=1):
                src = tmp / f"src_{idx}_{fname}"
                src.write_bytes(payload)
                meta = ingest_evidence(src, originals_dir=orig_dir, processed_dir=proc_dir, metadata_dir=meta_dir, evidence_id=f"TM{idx:02d}", repo_root=tmp)
                stored = orig_dir / meta.original_filename
                # Flip 1 byte in stored copy
                raw_b = bytearray(stored.read_bytes())
                raw_b[-1] ^= 0xFF
                stored.write_bytes(bytes(raw_b))
                tamper_total += 1
                try:
                    verify_sha256(stored, meta.sha256)
                except HashMismatchError:
                    tamper_detected += 1

            # Test 10 adversarial security & spoofed-format payloads
            z_trav = io.BytesIO()
            with zipfile.ZipFile(z_trav, "w") as zf:
                zf.writestr("../../evil.txt", b"escape")
            z_bomb = io.BytesIO()
            with zipfile.ZipFile(z_bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("bomb.txt", b"A" * (5 * MB))
            z_fake_docx = io.BytesIO()
            with zipfile.ZipFile(z_fake_docx, "w") as zf:
                zf.writestr("hello.txt", b"not docx")
            # Encrypted PDF
            pdf_raw = _make_pdf_bytes(backdated=False)
            pr = PdfReader(io.BytesIO(pdf_raw))
            pw = PdfWriter()
            for p in pr.pages:
                pw.add_page(p)
            pw.encrypt("locked123")
            enc_pdf_buf = io.BytesIO()
            pw.write(enc_pdf_buf)

            adversarial = [
                ("xxe.xml", b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><r>&xxe;</r>'),
                ("billion_laughs.xml", b'<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY a "aaa"><!ENTITY b "&a;&a;">]><r>&b;</r>'),
                ("traversal.zip", z_trav.getvalue()),
                ("bomb.zip", z_bomb.getvalue()),
                ("locked.pdf", enc_pdf_buf.getvalue()),
                ("fake.pdf", b"NOT_A_PDF_FILE"),
                ("fake.sqlite", b"NOT_A_SQLITE_DB"),
                ("fake.docx", z_fake_docx.getvalue()),
                ("corrupt.json", b"{malformed json"),
                ("ground_truth.json", b'{"planted": [], "traps": []}'),
            ]
            for fname, payload in adversarial:
                sec_total += 1
                try:
                    validate_upload(fname, payload, 10 * MB)
                except ValidationFailed:
                    sec_blocked += 1
        finally:
            if saved_home is None:
                os.environ.pop("SACHSAAR_HOME", None)
            else:
                os.environ["SACHSAAR_HOME"] = saved_home
            if saved_db is None:
                os.environ.pop("SACHSAAR_DATABASE_URL", None)
            else:
                os.environ["SACHSAAR_DATABASE_URL"] = saved_db
            reset_settings_cache()
            reset_engines()

    total_integrity_checks = intact_total + tamper_total
    total_integrity_passed = intact_ok + tamper_detected
    return {
        "intact_files_verified": intact_ok,
        "intact_files_total": intact_total,
        "intact_verification_rate": _safe_div(intact_ok, intact_total),
        "tampered_files_detected": tamper_detected,
        "tampered_files_total": tamper_total,
        "tamper_detection_rate": _safe_div(tamper_detected, tamper_total),
        "overall_integrity_success_rate": _safe_div(total_integrity_passed, total_integrity_checks),
        "duplicate_uploads_blocked": dup_blocked,
        "duplicate_uploads_total": dup_total,
        "security_payloads_blocked": sec_blocked,
        "security_payloads_total": sec_total,
        "security_block_rate": _safe_div(sec_blocked, sec_total),
        "archive_chain_of_custody_verified": zip_custody_ok,
        "archive_chain_of_custody_total": zip_custody_total,
        "archive_chain_of_custody_rate": _safe_div(zip_custody_ok, zip_custody_total),
    }


# ---------------------------------------------------------------------------
# 4. Parse Automated Pytest Results (Strictly Separate from Detection Accuracy)
# ---------------------------------------------------------------------------

def parse_pytest_junit(xml_path: Path) -> dict[str, Any]:
    if not xml_path.exists():
        return {"available": False, "note": "pytest_results.xml not found"}
    tree = ET.parse(xml_path)
    root = tree.getroot()
    suite = root.find("testsuite") if root.tag == "testsuites" else root

    passed = failed = skipped = xfailed = errors = 0
    by_module: dict[str, dict[str, int]] = {}
    failed_tests: list[dict[str, str]] = []

    for tc in suite.findall("testcase"):
        cls = tc.attrib.get("classname", "unknown")
        mod = cls.split(".")[1] if cls.startswith("tests.") and len(cls.split(".")) > 1 else cls.split(".")[0]
        by_module.setdefault(mod, {"passed": 0, "failed": 0, "skipped": 0, "xfailed": 0})
        name = tc.attrib.get("name", "")
        fail_el = tc.find("failure")
        err_el = tc.find("error")
        skip_el = tc.find("skipped")
        if fail_el is not None:
            failed += 1
            by_module[mod]["failed"] += 1
            failed_tests.append({"module": mod, "name": name, "message": (fail_el.attrib.get("message") or "")[:180]})
        elif err_el is not None:
            errors += 1
            by_module[mod]["failed"] += 1
            failed_tests.append({"module": mod, "name": name, "message": (err_el.attrib.get("message") or "")[:180]})
        elif skip_el is not None:
            stype = skip_el.attrib.get("type", "")
            if stype == "pytest.xfail":
                xfailed += 1
                by_module[mod]["xfailed"] += 1
            else:
                skipped += 1
                by_module[mod]["skipped"] += 1
        else:
            passed += 1
            by_module[mod]["passed"] += 1

    total = passed + failed + errors + skipped + xfailed
    executed = passed + failed + errors
    return {
        "available": True,
        "note": "Automated software verification suite (pytest) — strictly distinct from forensic detection accuracy.",
        "total_collected": total,
        "passed": passed,
        "failed": failed + errors,
        "skipped": skipped,
        "xfailed": xfailed,
        "pass_rate_of_executed": _safe_div(passed, executed),
        "pass_rate_of_collected": _safe_div(passed, total),
        "duration_s": round(float(suite.attrib.get("time", 0.0)), 2),
        "by_module": by_module,
        "failed_tests": failed_tests,
    }


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print("=== SachSaar Accuracy, Provenance, Integrity & Reliability Evaluation ===")
    bundled = run_bundled_evaluation()
    print(f"1. Bundled 4 cases: {bundled['metrics']}")
    print(f"   Source ref audit: {bundled['source_reference_audit']}")

    comp15 = run_comprehensive_15_rule_eval()
    print(f"2. 15-Rule Synthetic Suite (24 cases): {comp15['metrics']}")
    print(f"   Source ref audit: {comp15['source_reference_audit']}")

    integ = run_integrity_and_provenance_eval()
    print(f"3. Integrity & Security: intact={integ['intact_files_verified']}/{integ['intact_files_total']}, "
          f"tamper={integ['tampered_files_detected']}/{integ['tampered_files_total']}, "
          f"security={integ['security_payloads_blocked']}/{integ['security_payloads_total']}, "
          f"zip_custody={integ['archive_chain_of_custody_verified']}/{integ['archive_chain_of_custody_total']}")

    pytest_summary = parse_pytest_junit(OUT_DIR / "pytest_results.xml")
    print(f"4. Automated Tests (pytest): passed={pytest_summary.get('passed')}, failed={pytest_summary.get('failed')}, "
          f"skipped={pytest_summary.get('skipped')}, xfailed={pytest_summary.get('xfailed')} ({pytest_summary.get('duration_s')}s)")

    output = {
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "data_provenance_notice": "All measurements are from SYNTHETIC benchmark datasets. Not a blind evaluation on real casework.",
        "bundled_synthetic_evaluation": bundled,
        "comprehensive_15_rule_evaluation": comp15,
        "integrity_and_security_evaluation": integ,
        "automated_test_suite_reliability": pytest_summary,
        "unmeasured_functionality_excluded": [
            {
                "component": "LLM Semantic Contradiction Check (modules/flags/llm_check.py, modules/triage/llm.py)",
                "reason": "Requires live model inference and blind labeled corpus; rule-only deterministic mode evaluated here.",
            },
            {
                "component": "Live Speech Recognition (Faster-Whisper / AI4Bharat IndicConformer on real audio)",
                "reason": "Audio ingestion benchmarked with cached synthetic transcript; real field audio WER requires consented recorded speech.",
            },
            {
                "component": "Manual Investigator Review Baseline",
                "reason": "No reproducible controlled human-review timing study exists in this repository; replaced with processing time vs dataset size.",
            },
        ],
    }

    out_path = OUT_DIR / "accuracy_metrics.json"
    out_path.write_text(json.dumps(output, indent=2), encoding="utf-8")
    print(f"\nSaved: {out_path}")


if __name__ == "__main__":
    main()
