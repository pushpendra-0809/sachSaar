"""Reproducible performance benchmarking suite for SachSaar – Forensic Evidence Workspace.

Generates deterministic SYNTHETIC datasets (no real personal data), executes SachSaar's
actual ingestion, SHA-256 verification, format parsers, claim extraction, timeline merge,
15-rule contradiction/anomaly engine, and deterministic HITE triage pipeline across:
  1. Scalability sizes: 100, 500, 1,000, 5,000, and 10,000 records (5 repetitions each).
  2. Individual verified evidence formats across Document, Communication, Audio
     (cached transcript), Structured Data, and Archive categories (5 repetitions each).

Outputs:
  - artifacts/impact_metrics/benchmark_results.csv
  - artifacts/impact_metrics/benchmark_raw_runs.json
"""
from __future__ import annotations

import csv
import gc
import io
import json
import os
import platform
import random
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc
import wave
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import openpyxl
import psutil
from docx import Document
from fpdf import FPDF
from pypdf import PdfReader, PdfWriter

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

OUT_DIR = Path(__file__).resolve().parent

from modules.flags.claims import add_claims
from modules.flags.pipeline import Result
from modules.flags.rules import detect
from modules.ingestion.hashing import compute_sha256
from modules.ingestion.ingest import ingest_evidence
from modules.ingestion.inputs import Loaded, _read_zip_members_cli
from modules.ingestion.readers.chat import parse_chat
from modules.ingestion.readers.common import ParseContext
from modules.ingestion.readers.docx_file import parse_docx
from modules.ingestion.readers.email_file import parse_email
from modules.ingestion.readers.json_file import parse_json_evidence
from modules.ingestion.readers.log_file import parse_log
from modules.ingestion.readers.pdf_file import parse_pdf
from modules.ingestion.readers.sql_file import parse_sql
from modules.ingestion.readers.sqlite_file import parse_sqlite
from modules.ingestion.readers.tables import parse_call_log, parse_file_meta, parse_sms
from modules.ingestion.readers.text_file import parse_text
from modules.ingestion.readers.xml_file import parse_xml
from modules.ingestion.readers.zip_file import parse_zip
from modules.timeline.models import CaseSettings, SourceMeta, Transcript, TranscriptSegment
from modules.timeline.timeline import build_timeline
from modules.timeline.transcript_events import transcript_to_events
from modules.triage import run_triage
from modules.triage.adapter import from_result
from modules.triage.models import SourceFile
from ui.ingestion.validator import validate_upload

SEED = 20261223
REPETITIONS = 5
SCALE_SIZES = [100, 500, 1000, 5000, 10000]
MAX_UPLOAD_BYTES = 100 * 1024 * 1024

CITIES = ["Delhi", "Mumbai", "Noida", "Gurugram", "Pune", "Bengaluru", "Jaipur", "Lucknow", "Kolkata", "Chennai"]
TOWERS = {
    "Delhi": (28.6139, 77.2090),
    "Mumbai": (19.0760, 72.8777),
    "Noida": (28.5355, 77.3910),
    "Pune": (18.5204, 73.8567),
    "Jaipur": (26.9124, 75.7873),
    "Bengaluru": (12.9716, 77.5946),
}
MERCHANTS = ["CROMA RETAIL", "RELIANCE DIGITAL", "METRO MART", "LIFESTYLE STORES", "CENTRAL MALL"]
FILLER_CHAT = [
    "haan theek hai",
    "ek minute ruk jao",
    "confirm kar diya hai",
    "ok noted, thank you",
    "abhi check kar raha hoon",
    "ji bilkul samajh gaya",
    "receipt mil gayi kya?",
    "call pe baat karte hain",
]


def collect_environment_specs() -> dict[str, Any]:
    cpu_name = platform.processor() or "Unknown CPU"
    cpu_mhz = None
    try:
        import winreg

        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
        cpu_name = str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
        cpu_mhz = int(winreg.QueryValueEx(key, "~MHz")[0])
    except Exception:
        pass

    git_commit = "unknown"
    try:
        git_commit = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=REPO_ROOT, text=True, stderr=subprocess.DEVNULL
        ).strip()
    except Exception:
        pass

    vm = psutil.virtual_memory()
    pkgs = {}
    for mod_name in ("pandas", "numpy", "pydantic", "rapidfuzz", "openpyxl", "pypdf", "pypdfium2", "docx", "defusedxml", "pytest"):
        try:
            m = __import__(mod_name)
            pkgs[mod_name] = getattr(m, "__version__", "installed")
        except Exception:
            pkgs[mod_name] = "unavailable"

    return {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "git_commit": git_commit,
        "cpu_name": cpu_name,
        "cpu_base_mhz": cpu_mhz,
        "physical_cores": psutil.cpu_count(logical=False),
        "logical_cores": psutil.cpu_count(logical=True),
        "ram_total_gb": round(vm.total / (1024**3), 2),
        "ram_available_gb_at_start": round(vm.available / (1024**3), 2),
        "os": platform.platform(),
        "machine": platform.machine(),
        "python_version": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "seed": SEED,
        "repetitions": REPETITIONS,
        "packages": pkgs,
    }


def _stats(values: list[float]) -> dict[str, float]:
    s = sorted(values)
    q = statistics.quantiles(s, n=4) if len(s) >= 4 else [s[0], statistics.median(s), s[-1]]
    return {
        "median": round(statistics.median(s), 6),
        "mean": round(statistics.mean(s), 6),
        "min": round(s[0], 6),
        "max": round(s[-1], 6),
        "iqr": round(q[2] - q[0], 6),
    }


# ---------------------------------------------------------------------------
# Synthetic multi-source dataset builder for Scalability Benchmarks
# ---------------------------------------------------------------------------

def build_scalability_case(folder: Path, total_records: int, seed: int) -> dict[str, Any]:
    """Generate a synthetic multi-source forensic case with exact `total_records` events."""
    rng = random.Random(seed + total_records)
    folder.mkdir(parents=True, exist_ok=True)

    n_chat = int(round(total_records * 0.45))
    n_sms = int(round(total_records * 0.30))
    n_cdr = int(round(total_records * 0.20))
    n_meta = total_records - n_chat - n_sms - n_cdr

    holder = "Aarav Sharma"
    counterparty = "Support Desk"
    base_t = datetime(2026, 3, 1, 9, 0, 0)

    chat_lines: list[str] = []
    sms_rows: list[list[str]] = [["datetime", "sender", "body"]]
    cdr_rows: list[list[str]] = [
        ["SYNTHETIC OPERATOR CDR EXPORT - BENCHMARK ONLY"],
        ["Target No", "Call Type", "B Party No", "Date", "Time", "Durs", "IMEI", "IMSI", "First CGI Lat/Long"],
    ]
    meta_rows: list[list[str]] = [["file_name", "created", "modified", "origin"]]

    # Plant proportional conflicts (~1% across rules) so detection + triage do genuine work
    conflict_stride = max(25, total_records // 40)

    # 1. Chat messages (exact n_chat lines)
    t_chat = base_t
    for i in range(n_chat):
        t_chat += timedelta(seconds=rng.randint(15, 75))
        if i % conflict_stride == 3:
            text = "main abhi Delhi mein hoon, card ghar pe hai"
            sender = holder
        elif i % conflict_stride == 7:
            text = "Maine Rs 5,000 bhej diye hain"
            sender = holder
        elif i % conflict_stride == 11:
            text = "Is UPI ID pe bhejo verify.desk12@okaxis"
            sender = counterparty
        elif i % conflict_stride == 15:
            text = "OTP 482913 hai, jaldi verify karo"
            sender = holder
        else:
            sender = holder if i % 2 == 0 else counterparty
            text = rng.choice(FILLER_CHAT)
        chat_lines.append(f"[{t_chat:%d/%m/%Y, %H:%M:%S}] {sender}: {text}")

    # 2. Bank SMS (exact n_sms rows)
    t_sms = base_t
    for i in range(n_sms):
        t_sms += timedelta(seconds=rng.randint(20, 90))
        ref_no = 100000000000 + i
        if i % conflict_stride == 4:
            # Card swipe in Mumbai while holder claims Delhi nearby
            body = f"Rs 4,500.00 spent on HDFC Bank Card XX4821 at {rng.choice(MERCHANTS)} MUMBAI on {t_sms:%d-%m-%y}."
            sender = "AX-HDFCBK"
        elif i % conflict_stride == 8:
            # Debit mismatch amount (Rs 50,000 vs Rs 5,000)
            body = f"Rs 50,000.00 debited from A/c XX4821 to VPA fastpay99@ybl on {t_sms:%d-%m-%y}. UPI Ref {ref_no}."
            sender = "AX-HDFCBK"
        elif i % conflict_stride == 14:
            # Unauthorized sender mentioning bank
            body = "Dear HDFC Bank customer, your KYC is pending. Update immediately."
            sender = "+919000012345"
        elif i % conflict_stride == 18 and i > 0:
            # Duplicate SMS within 15s
            t_dup = t_sms
            body = f"Rs 2,100.00 debited from A/c XX4821 to VPA store11@okaxis on {t_dup:%d-%m-%y}. UPI Ref {ref_no - 1}."
            sender = "AX-HDFCBK"
        else:
            amt = rng.choice([250, 499, 1200, 2450, 3800])
            body = f"Rs {amt:,}.00 debited from A/c XX4821 to VPA merchant{i % 25}@oksbi on {t_sms:%d-%m-%y}. UPI Ref {ref_no}."
            sender = "AX-HDFCBK"
        sms_rows.append([t_sms.strftime("%d-%m-%Y %H:%M:%S"), sender, body])

    # 3. Operator CDR rows (exact n_cdr rows)
    t_cdr = base_t
    imei_base = "356938035643809"
    imsi_base = "404450987654321"
    for i in range(n_cdr):
        t_cdr += timedelta(seconds=rng.randint(45, 180))
        imei = imei_base if (i < n_cdr // 2) else "356938035643899"
        imsi = imsi_base
        lat, lon = TOWERS["Delhi"]
        dur = rng.randint(15, 180)
        if i % (conflict_stride * 2) == 20:
            lat, lon = TOWERS["Mumbai"]  # impossible travel spike
        b_party = f"98100{10000 + (i % 9000):05d}"
        cdr_rows.append([
            "9810000001",
            "OUT" if i % 2 == 0 else "IN",
            b_party,
            t_cdr.strftime("%d-%m-%Y"),
            t_cdr.strftime("%H:%M:%S"),
            str(dur),
            imei,
            imsi,
            f"{lat:.6f},{lon:.6f}",
        ])

    # 4. File Metadata rows (exact n_meta rows)
    t_meta = base_t
    for i in range(n_meta):
        t_meta += timedelta(minutes=rng.randint(2, 10))
        if i % max(10, conflict_stride // 2) == 5:
            mod_t = t_meta - timedelta(hours=3)  # backdated modified < created
        else:
            mod_t = t_meta + timedelta(minutes=15)
        meta_rows.append([
            f"SYNTHETIC_doc_{i:05d}.pdf",
            t_meta.strftime("%d-%m-%Y %H:%M:%S"),
            mod_t.strftime("%d-%m-%Y %H:%M:%S"),
            "device_export",
        ])

    chat_path = folder / "SYNTHETIC_scale_chat.txt"
    sms_path = folder / "SYNTHETIC_scale_sms.csv"
    cdr_path = folder / "SYNTHETIC_scale_cdr.csv"
    meta_path = folder / "SYNTHETIC_scale_meta.csv"

    chat_path.write_text("\n".join(chat_lines) + "\n", encoding="utf-8")
    with sms_path.open("w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows(sms_rows)
    with cdr_path.open("w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows(cdr_rows)
    with meta_path.open("w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows(meta_rows)

    notes = {
        "case_id": f"BENCH_{total_records}",
        "title": f"Synthetic Scalability Case ({total_records} records)",
        "synthetic": True,
        "account_holder": holder,
        "account_last4": "4821",
        "known_bank_sender_headers": ["AX-HDFCBK", "VM-HDFCBK"],
        "bank_keywords": ["hdfc", "bank", "a/c", "kyc"],
        "contacts": {counterparty: "+919810010005"},
        "sources": {
            chat_path.name: {"kind": "chat", "timezone": "Asia/Kolkata"},
            sms_path.name: {"kind": "sms", "timezone": "Asia/Kolkata"},
            cdr_path.name: {"kind": "call_log", "timezone": "Asia/Kolkata"},
            meta_path.name: {"kind": "file_meta", "timezone": "Asia/Kolkata"},
        },
    }
    (folder / "case_notes.json").write_text(json.dumps(notes, indent=2), encoding="utf-8")

    total_bytes = sum(p.stat().st_size for p in (chat_path, sms_path, cdr_path, meta_path))
    return {
        "files": [
            (chat_path, "chat", parse_chat),
            (sms_path, "sms", parse_sms),
            (cdr_path, "call_log", parse_call_log),
            (meta_path, "file_meta", parse_file_meta),
        ],
        "notes": notes,
        "total_bytes": total_bytes,
        "counts": {"chat": n_chat, "sms": n_sms, "cdr": n_cdr, "file_meta": n_meta},
    }


def run_scalability_repetition(case_info: dict[str, Any], total_records: int) -> dict[str, Any]:
    """Run one clean timed end-to-end repetition of SachSaar on a synthetic case."""
    case_id = case_info["notes"]["case_id"]
    settings = CaseSettings.model_validate(
        {k: case_info["notes"][k] for k in CaseSettings.model_fields if k in case_info["notes"]}
    )
    proc = psutil.Process(os.getpid())

    with tempfile.TemporaryDirectory(prefix="sachsaar_bench_") as tmp:
        tmp_path = Path(tmp)
        orig_dir = tmp_path / "originals"
        proc_dir = tmp_path / "processed"
        meta_dir = tmp_path / "metadata"

        gc.collect()
        tracemalloc.start()

        # Stage 1: Ingestion + SHA-256 verification + metadata persistence
        t0 = time.perf_counter()
        ingested: list[tuple[Any, str, Any]] = []
        for idx, (src_path, kind, parser_fn) in enumerate(case_info["files"], start=1):
            ev_meta = ingest_evidence(
                src_path,
                originals_dir=orig_dir,
                processed_dir=proc_dir,
                metadata_dir=meta_dir,
                evidence_id=f"EV{idx:02d}",
                repo_root=tmp_path,
            )
            ingested.append((ev_meta, kind, parser_fn))
        t_ingest = time.perf_counter() - t0

        # Stage 2: Parsing all stored read-only originals
        t0 = time.perf_counter()
        events = []
        notes_log: list[str] = []
        for ev_meta, kind, parser_fn in ingested:
            stored_path = orig_dir / ev_meta.original_filename
            s_meta = SourceMeta(kind=kind, timezone="Asia/Kolkata", timezone_confirmed=True)
            ctx = ParseContext(case_id, ev_meta.evidence_id, ev_meta.original_filename, stored_path, s_meta, settings, notes_log)
            events.extend(parser_fn(ctx))
        t_parse = time.perf_counter() - t0

        assert len(events) == total_records, f"Expected {total_records} events, parsed {len(events)}"

        # Stage 3: Claim extraction (multilingual regex)
        t0 = time.perf_counter()
        add_claims(events)
        t_claims = time.perf_counter() - t0

        # Stage 4: Timeline normalization, dedup & chronological merge
        t0 = time.perf_counter()
        timeline = build_timeline(events)
        t_timeline = time.perf_counter() - t0

        # Stage 5: 15-rule Contradiction & Anomaly Detection
        t0 = time.perf_counter()
        flags, problems = detect(case_id, timeline.all, settings)
        t_rules = time.perf_counter() - t0

        # Stage 6: Deterministic HITE Triage Prioritization
        t0 = time.perf_counter()
        res_obj = Result(case_id, timeline, flags, problems, notes_log + timeline.notes, settings)
        source_files = [
            SourceFile(evidence_id=m.evidence_id, file=m.original_filename, sha256=m.sha256)
            for m, _, _ in ingested
        ]
        triage_ctx = from_result(res_obj, source_files)
        triage_out = run_triage(triage_ctx)
        t_triage = time.perf_counter() - t0

        _, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        rss_mb = proc.memory_info().rss / (1024 * 1024)

    t_total = t_ingest + t_parse + t_claims + t_timeline + t_rules + t_triage
    return {
        "records": total_records,
        "ingestion_integrity_s": t_ingest,
        "parsing_s": t_parse,
        "claim_extraction_s": t_claims,
        "timeline_build_s": t_timeline,
        "rule_detection_s": t_rules,
        "triage_s": t_triage,
        "total_processing_s": t_total,
        "throughput_rec_per_s": total_records / t_total,
        "parse_throughput_rec_per_s": total_records / t_parse,
        "peak_heap_mb": peak_bytes / (1024 * 1024),
        "rss_mb": rss_mb,
        "flags_detected": len(flags),
        "triage_items": len(triage_out.recommendations),
        "problems": len(problems),
    }


# ---------------------------------------------------------------------------
# Individual Evidence Format Synthetic Artifact Builders & Benchmarks
# ---------------------------------------------------------------------------

def _make_wav_bytes(duration_s: float = 10.0, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(b"\x00\x00" * int(duration_s * rate))
    return buf.getvalue()


def _build_format_fixtures(root: Path) -> list[dict[str, Any]]:
    """Pre-build synthetic input artifacts for every supported evidence format."""
    root.mkdir(parents=True, exist_ok=True)
    rng = random.Random(SEED + 99)
    base_t = datetime(2026, 3, 12, 9, 0, 0)
    fixtures: list[dict[str, Any]] = []

    # 1. Chat (.txt) — 1,000 messages
    p_chat = root / "fmt_chat.txt"
    p_chat.write_text(
        "\n".join(
            f"[{(base_t + timedelta(seconds=i * 30)):%d/%m/%Y, %H:%M:%S}] "
            f"{'Aarav' if i % 2 == 0 else 'Support'}: Synthetic chat message {i} Rs {(i % 50 + 1) * 100}"
            for i in range(1000)
        ) + "\n",
        encoding="utf-8",
    )
    fixtures.append({"name": "WhatsApp Chat (.txt)", "ext": ".txt", "category": "Communication", "kind": "chat", "paths": [p_chat], "parser": parse_chat, "expected_records": 1000})

    # 2. Bank SMS (.csv) — 1,000 rows
    p_sms = root / "fmt_sms.csv"
    with p_sms.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["datetime", "sender", "body"])
        for i in range(1000):
            t = base_t + timedelta(seconds=i * 45)
            w.writerow([t.strftime("%d-%m-%Y %H:%M:%S"), "AX-HDFCBK", f"Rs {(i % 90 + 10) * 100}.00 debited from A/c XX4821 to VPA shop{i % 20}@ybl on {t:%d-%m-%y}."])
    fixtures.append({"name": "Bank SMS (.csv)", "ext": ".csv", "category": "Communication", "kind": "sms", "paths": [p_sms], "parser": parse_sms, "expected_records": 1000})

    # 3. Telecom CDR (.csv) — 1,000 rows
    p_cdr = root / "fmt_cdr.csv"
    with p_cdr.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["SYNTHETIC OPERATOR CDR REPORT"])
        w.writerow(["Target No", "Call Type", "B Party No", "Date", "Time", "Durs", "IMEI", "IMSI", "First CGI Lat/Long"])
        for i in range(1000):
            t = base_t + timedelta(seconds=i * 60)
            w.writerow(["9810000001", "OUT" if i % 2 == 0 else "IN", f"98100{10000 + i:05d}", t.strftime("%d-%m-%Y"), t.strftime("%H:%M:%S"), str(30 + i % 120), "356938035643809", "404450987654321", "28.613900,77.209000"])
    fixtures.append({"name": "Telecom CDR (.csv)", "ext": ".csv", "category": "Communication", "kind": "call_log", "paths": [p_cdr], "parser": parse_call_log, "expected_records": 1000})

    # 4. File Metadata (.csv) — 1,000 rows
    p_meta = root / "fmt_file_meta.csv"
    with p_meta.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["file_name", "created", "modified", "origin"])
        for i in range(1000):
            t = base_t + timedelta(minutes=i)
            w.writerow([f"file_{i:04d}.pdf", t.strftime("%d-%m-%Y %H:%M:%S"), (t + timedelta(minutes=5)).strftime("%d-%m-%Y %H:%M:%S"), "export"])
    fixtures.append({"name": "File Metadata (.csv)", "ext": ".csv", "category": "Structured Data", "kind": "file_meta", "paths": [p_meta], "parser": parse_file_meta, "expected_records": 1000})

    # 5. Excel CDR (.xlsx) — 500 rows
    p_xlsx = root / "fmt_cdr.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "CDR"
    ws.append(["Target No", "Call Type", "B Party No", "Date", "Time", "Durs", "IMEI", "IMSI", "First CGI Lat/Long"])
    for i in range(500):
        t = base_t + timedelta(seconds=i * 60)
        ws.append(["9810000001", "OUT", f"98100{20000 + i:05d}", t.strftime("%d-%m-%Y"), t.strftime("%H:%M:%S"), str(45 + i % 90), "356938035643809", "404450987654321", "28.613900,77.209000"])
    wb.save(p_xlsx)
    fixtures.append({"name": "Excel CDR (.xlsx)", "ext": ".xlsx", "category": "Structured Data", "kind": "call_log", "paths": [p_xlsx], "parser": parse_call_log, "expected_records": 500})

    # 6. Email (.eml) — 50 individual RFC 2822 files (1 message/file)
    eml_dir = root / "eml_batch"
    eml_dir.mkdir(exist_ok=True)
    eml_paths: list[Path] = []
    for i in range(50):
        t = base_t + timedelta(minutes=i * 3)
        p_e = eml_dir / f"msg_{i:03d}.eml"
        p_e.write_text(
            f"From: alerts@synthetic-bank.example\n"
            f"To: holder@synthetic.example\n"
            f"Date: {t.strftime('%a, %d %b %Y %H:%M:%S +0530')}\n"
            f"Subject: Synthetic Alert #{i} - Rs {(i + 1) * 500}\n"
            f"Message-ID: <synth-{i}@example.test>\n\n"
            f"Transaction confirmation #{i} for Rs {(i + 1) * 500} at Delhi.\n",
            encoding="utf-8",
        )
        eml_paths.append(p_e)
    fixtures.append({"name": "Email (.eml, 50 files)", "ext": ".eml", "category": "Communication", "kind": "email", "paths": eml_paths, "parser": parse_email, "expected_records": 50})

    # 7. Plain Text (.txt) — 1,000 lines
    p_txt = root / "fmt_plain.txt"
    p_txt.write_text(
        "\n".join(
            f"{(base_t + timedelta(minutes=i)):%d %b %Y, %I:%M %p} - Memo entry {i}: paid Rs {(i % 40 + 1) * 250} to pay{i % 10}@okaxis"
            for i in range(1000)
        ) + "\n",
        encoding="utf-8",
    )
    fixtures.append({"name": "Plain Text (.txt)", "ext": ".txt", "category": "Document", "kind": "text", "paths": [p_txt], "parser": parse_text, "expected_records": 1000})

    # 8. JSON (.json) — 1,000 records
    p_json = root / "fmt_records.json"
    p_json.write_text(
        json.dumps(
            {
                "export_source": "synthetic_benchmark",
                "records": [
                    {
                        "id": i + 1,
                        "timestamp": (base_t + timedelta(seconds=i * 30)).strftime("%Y-%m-%dT%H:%M:%S+05:30"),
                        "sender": f"user_{i % 10}",
                        "message": f"Synthetic JSON event {i + 1} Rs {(i % 30 + 1) * 100}",
                        "meta": {"city": CITIES[i % len(CITIES)]},
                    }
                    for i in range(1000)
                ],
            }
        ),
        encoding="utf-8",
    )
    fixtures.append({"name": "JSON Export (.json)", "ext": ".json", "category": "Structured Data", "kind": "json", "paths": [p_json], "parser": parse_json_evidence, "expected_records": 1000})

    # 9. XML (.xml) — 1,000 elements
    p_xml = root / "fmt_audit.xml"
    xml_parts = ['<?xml version="1.0" encoding="UTF-8"?>\n<audit_export>\n']
    for i in range(1000):
        t = base_t + timedelta(seconds=i * 30)
        xml_parts.append(
            f'  <record id="{i + 1}" timestamp="{t:%Y-%m-%d %H:%M:%S}" actor="user_{i % 8}">'
            f"<action>Transfer Rs {(i % 20 + 1) * 500} verified</action></record>\n"
        )
    xml_parts.append("</audit_export>\n")
    p_xml.write_text("".join(xml_parts), encoding="utf-8")
    fixtures.append({"name": "XML Export (.xml)", "ext": ".xml", "category": "Structured Data", "kind": "xml", "paths": [p_xml], "parser": parse_xml, "expected_records": 1000})

    # 10. SQL Dump (.sql) — 1,000 INSERT rows (static non-executing)
    p_sql = root / "fmt_dump.sql"
    sql_lines = [
        "-- Synthetic SQL dump (parsed statically without execution)",
        "CREATE TABLE audit_tx (id INTEGER PRIMARY KEY, created_at TEXT, sender TEXT, note TEXT);",
    ]
    for i in range(1000):
        t = base_t + timedelta(seconds=i * 30)
        sql_lines.append(
            f"INSERT INTO audit_tx (id, created_at, sender, note) VALUES ({i + 1}, '{t:%Y-%m-%d %H:%M:%S}', 'user_{i % 6}', 'Payment Rs {(i % 25 + 1) * 200}');"
        )
    p_sql.write_text("\n".join(sql_lines) + "\n", encoding="utf-8")
    fixtures.append({"name": "SQL Dump (.sql)", "ext": ".sql", "category": "Structured Data", "kind": "sql", "paths": [p_sql], "parser": parse_sql, "expected_records": 1000})

    # 11. SQLite (.sqlite) — 1,000 rows across 2 tables (500/table, stays within MAX_ROWS_PER_TABLE=500)
    p_sqlite = root / "fmt_app.sqlite"
    conn = sqlite3.connect(p_sqlite)
    for tbl_idx in (1, 2):
        conn.execute(f"CREATE TABLE logs_{tbl_idx} (id INTEGER PRIMARY KEY, timestamp TEXT, sender TEXT, body TEXT)")
        rows = [
            (
                i + 1,
                (base_t + timedelta(seconds=(tbl_idx * 500 + i) * 30)).strftime("%Y-%m-%d %H:%M:%S"),
                f"user_{i % 10}",
                f"SQLite synthetic row {i + 1} Rs {(i % 40 + 1) * 100}",
            )
            for i in range(500)
        ]
        conn.executemany(f"INSERT INTO logs_{tbl_idx} VALUES (?, ?, ?, ?)", rows)
    conn.commit()
    conn.close()
    fixtures.append({"name": "SQLite DB (.sqlite)", "ext": ".sqlite", "category": "Structured Data", "kind": "sqlite", "paths": [p_sqlite], "parser": parse_sqlite, "expected_records": 1000})

    # 12. System Log (.log) — 1,000 lines (mixed ISO, Apache, JSONL)
    p_log = root / "fmt_server.log"
    log_lines = []
    for i in range(1000):
        t = base_t + timedelta(seconds=i * 10)
        if i % 3 == 0:
            lvl = "ERROR" if i % 15 == 0 else ("WARNING" if i % 6 == 0 else "INFO")
            log_lines.append(f"{t:%Y-%m-%d %H:%M:%S},120 [{lvl}] pay.worker: Processed synthetic tx #{i} Rs {(i % 20 + 1) * 100}")
        elif i % 3 == 1:
            code = 500 if i % 25 == 1 else (401 if i % 10 == 1 else 200)
            log_lines.append(f'10.0.0.{(i % 250) + 1} - user{i % 9} [{t:%d/%b/%Y:%H:%M:%S} +0530] "POST /api/tx/{i} HTTP/1.1" {code} 512')
        else:
            log_lines.append(json.dumps({"timestamp": t.strftime("%Y-%m-%dT%H:%M:%S+05:30"), "level": "INFO", "service": "audit", "message": f"Synthetic JSONL event {i}"}))
    p_log.write_text("\n".join(log_lines) + "\n", encoding="utf-8")
    fixtures.append({"name": "System Log (.log)", "ext": ".log", "category": "Structured Data", "kind": "log", "paths": [p_log], "parser": parse_log, "expected_records": 1000})

    # 13. PDF Document (.pdf) — 10 pages x 40 dated lines = 400 dated lines (+ 10 page + 1 metadata events)
    p_pdf = root / "fmt_statement.pdf"
    pdf = FPDF()
    pdf.set_auto_page_break(auto=False)
    for pg in range(10):
        pdf.add_page()
        pdf.set_font("Helvetica", size=9)
        for ln in range(40):
            idx = pg * 40 + ln
            t = base_t + timedelta(minutes=idx)
            pdf.cell(0, 6.2, f"{t:%d-%m-%Y %H:%M:%S} - Entry #{idx + 1}: Synthetic transfer Rs {(idx % 50 + 1) * 100} Delhi", new_x="LMARGIN", new_y="NEXT")
    raw_pdf = bytes(pdf.output())
    reader = PdfReader(io.BytesIO(raw_pdf))
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    writer.add_metadata({
        "/Title": "Synthetic Forensic PDF Benchmark",
        "/Author": "Synthetic Generator",
        "/CreationDate": "D:20260312100000+05'30'",
        "/ModDate": "D:20260312110000+05'30'",
    })
    with p_pdf.open("wb") as f:
        writer.write(f)
    fixtures.append({"name": "PDF Document (.pdf)", "ext": ".pdf", "category": "Document", "kind": "pdf", "paths": [p_pdf], "parser": parse_pdf, "expected_records": 400})

    # 14. Word Document (.docx) — 250 paragraphs + 50 table rows = 300 elements
    p_docx = root / "fmt_witness.docx"
    doc = Document()
    doc.core_properties.title = "Synthetic DOCX Benchmark"
    doc.core_properties.author = "Synthetic Analyst"
    doc.core_properties.created = datetime(2026, 3, 12, 5, 0, 0, tzinfo=timezone.utc)
    doc.core_properties.modified = datetime(2026, 3, 12, 6, 0, 0, tzinfo=timezone.utc)
    doc.add_heading("Synthetic Witness Chronology", level=1)
    for i in range(249):
        t = base_t + timedelta(minutes=i)
        doc.add_paragraph(f"{t:%d-%m-%Y %H:%M:%S} - Paragraph {i + 1}: Paid Rs {(i % 30 + 1) * 200} at Delhi.")
    tbl = doc.add_table(rows=50, cols=3)
    tbl.cell(0, 0).text, tbl.cell(0, 1).text, tbl.cell(0, 2).text = "Timestamp", "Amount", "Note"
    for r in range(1, 50):
        t = base_t + timedelta(minutes=250 + r)
        tbl.cell(r, 0).text = t.strftime("%d-%m-%Y %H:%M:%S")
        tbl.cell(r, 1).text = f"Rs {r * 100}"
        tbl.cell(r, 2).text = f"Table entry {r}"
    doc.save(p_docx)
    fixtures.append({"name": "Word Document (.docx)", "ext": ".docx", "category": "Document", "kind": "docx", "paths": [p_docx], "parser": parse_docx, "expected_records": 300})

    # 15. ZIP Archive (.zip) — Mixed multi-format bundle totaling 1,000 member records (250 each: chat, sms, xml, log)
    p_zip = root / "fmt_bundle.zip"
    chat_250 = "\n".join(
        f"[{(base_t + timedelta(seconds=i * 30)):%d/%m/%Y, %H:%M:%S}] Aarav: Zip chat {i}" for i in range(250)
    ).encode("utf-8")
    sms_buf = io.StringIO()
    sw = csv.writer(sms_buf)
    sw.writerow(["datetime", "sender", "body"])
    for i in range(250):
        t = base_t + timedelta(seconds=i * 45)
        sw.writerow([t.strftime("%d-%m-%Y %H:%M:%S"), "AX-HDFCBK", f"Rs 1,500.00 debited from A/c XX4821 on {t:%d-%m-%y}."])
    xml_250 = (
        '<?xml version="1.0" encoding="UTF-8"?><audit>'
        + "".join(f'<rec id="{i}" timestamp="{(base_t + timedelta(seconds=i * 30)):%Y-%m-%d %H:%M:%S}">Item {i}</rec>' for i in range(250))
        + "</audit>"
    ).encode("utf-8")
    log_250 = "\n".join(
        f"{(base_t + timedelta(seconds=i * 15)):%Y-%m-%d %H:%M:%S} [INFO] svc: Zip log entry {i}" for i in range(250)
    ).encode("utf-8")
    with zipfile.ZipFile(p_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("chats/chat.txt", chat_250)
        zf.writestr("bank/sms.csv", sms_buf.getvalue().encode("utf-8"))
        zf.writestr("exports/audit.xml", xml_250)
        zf.writestr("logs/app.log", log_250)
    fixtures.append({"name": "ZIP Archive (.zip)", "ext": ".zip", "category": "Archive", "kind": "zip", "paths": [p_zip], "parser": "zip_full", "expected_records": 1000})

    # 16. Audio (.wav) + cached transcript (100 segments)
    p_wav = root / "fmt_call.wav"
    p_wav.write_bytes(_make_wav_bytes(duration_s=10.0))
    wav_sha = compute_sha256(p_wav)
    synth_transcript = Transcript(
        audio_file=p_wav.name,
        audio_sha256=wav_sha,
        kind="asr",
        engine="synthetic_cached_transcript",
        model="benchmark_fixture",
        cached=True,
        segments=[
            TranscriptSegment(
                index=i + 1,
                start=round(i * 0.1, 2),
                end=round((i + 1) * 0.1, 2),
                text=f"Synthetic call segment {i + 1}: maine Rs {(i % 20 + 1) * 500} bhej diye.",
                avg_logprob=-0.25,
                no_speech_prob=0.05,
                compression_ratio=1.2,
            )
            for i in range(100)
        ],
    )
    fixtures.append({
        "name": "Audio (.wav, cached transcript)",
        "ext": ".wav",
        "category": "Audio",
        "kind": "audio",
        "paths": [p_wav],
        "parser": "audio_cached",
        "transcript": synth_transcript,
        "expected_records": 100,
    })

    return fixtures


def run_format_repetition(fixture: dict[str, Any]) -> dict[str, Any]:
    """Run one timed repetition of upload validation + SHA-256 ingestion + parsing for a format."""
    settings = CaseSettings(account_holder="Aarav Sharma")
    proc = psutil.Process(os.getpid())
    paths: list[Path] = fixture["paths"]
    total_bytes = sum(p.stat().st_size for p in paths)

    with tempfile.TemporaryDirectory(prefix="sachsaar_fmt_") as tmp:
        tmp_path = Path(tmp)
        orig_dir = tmp_path / "originals"
        proc_dir = tmp_path / "processed"
        meta_dir = tmp_path / "metadata"

        gc.collect()
        tracemalloc.start()

        # Stage 1: Content/magic-byte validation + SHA-256 preservation + verification
        t0 = time.perf_counter()
        stored_files: list[tuple[str, Path]] = []
        for idx, src in enumerate(paths, start=1):
            raw = src.read_bytes()
            validate_upload(src.name, raw, MAX_UPLOAD_BYTES)
            ev_meta = ingest_evidence(
                src,
                originals_dir=orig_dir,
                processed_dir=proc_dir,
                metadata_dir=meta_dir,
                reject_duplicate_content=False,
                evidence_id=f"EV{idx:03d}",
                repo_root=tmp_path,
            )
            stored_files.append((ev_meta.evidence_id, orig_dir / ev_meta.original_filename))
        t_ingest = time.perf_counter() - t0

        # Stage 2: Parsing via actual SachSaar reader
        t0 = time.perf_counter()
        events = []
        notes_log: list[str] = []
        kind = fixture["kind"]
        parser = fixture["parser"]

        for ev_id, stored_path in stored_files:
            s_meta = SourceMeta(
                kind=kind,
                timezone="Asia/Kolkata",
                timezone_confirmed=True,
                recording_start="12-03-2026 09:00:00" if kind == "audio" else None,
            )
            ctx = ParseContext("FMT_BENCH", ev_id, stored_path.name, stored_path, s_meta, settings, notes_log)
            if parser == "zip_full":
                loaded_stub = Loaded("FMT_BENCH", [], settings, True)
                events.extend(parse_zip(ctx))
                events.extend(_read_zip_members_cli(stored_path, loaded_stub, 1, {}, "Asia/Kolkata"))
            elif parser == "audio_cached":
                events.extend(transcript_to_events(ctx, fixture["transcript"]))
            else:
                events.extend(parser(ctx))
        t_parse = time.perf_counter() - t0

        _, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        rss_mb = proc.memory_info().rss / (1024 * 1024)

    t_total = t_ingest + t_parse
    n_events = len(events)
    return {
        "events_parsed": n_events,
        "ingestion_integrity_s": t_ingest,
        "parsing_s": t_parse,
        "total_s": t_total,
        "throughput_rec_per_s": n_events / t_total if t_total > 0 else 0.0,
        "parse_throughput_rec_per_s": n_events / t_parse if t_parse > 0 else 0.0,
        "file_size_kb": total_bytes / 1024.0,
        "throughput_mb_per_s": (total_bytes / (1024 * 1024)) / t_total if t_total > 0 else 0.0,
        "peak_heap_mb": peak_bytes / (1024 * 1024),
        "rss_mb": rss_mb,
    }


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    env_specs = collect_environment_specs()
    print("=== SachSaar Performance Benchmark Suite (Synthetic Data Only) ===")
    print(f"CPU: {env_specs['cpu_name']} ({env_specs['physical_cores']}C/{env_specs['logical_cores']}T)")
    print(f"RAM: {env_specs['ram_total_gb']} GB | OS: {env_specs['os']} | Python: {env_specs['python_version']}")

    csv_rows: list[dict[str, Any]] = []
    raw_output: dict[str, Any] = {
        "environment": env_specs,
        "scalability": [],
        "formats": [],
    }

    with tempfile.TemporaryDirectory(prefix="sachsaar_fixtures_") as fixture_root_str:
        fixture_root = Path(fixture_root_str)

        # Warm-up run (unmeasured) to stabilize regex/module caches
        warmup_info = build_scalability_case(fixture_root / "warmup_100", 100, SEED)
        _ = run_scalability_repetition(warmup_info, 100)

        # ---- 1. Scalability Benchmark ----
        print("\n--- Part 1: Scalability Benchmark (100 to 10,000 records, 5 reps each) ---")
        for n in SCALE_SIZES:
            case_info = build_scalability_case(fixture_root / f"scale_{n}", n, SEED)
            runs = [run_scalability_repetition(case_info, n) for _ in range(REPETITIONS)]
            tot = _stats([r["total_processing_s"] for r in runs])
            ing = _stats([r["ingestion_integrity_s"] for r in runs])
            prs = _stats([r["parsing_s"] for r in runs])
            clm = _stats([r["claim_extraction_s"] for r in runs])
            tml = _stats([r["timeline_build_s"] for r in runs])
            rul = _stats([r["rule_detection_s"] for r in runs])
            trg = _stats([r["triage_s"] for r in runs])
            mem = _stats([r["peak_heap_mb"] for r in runs])
            rss = _stats([r["rss_mb"] for r in runs])
            tput = round(n / tot["median"], 2)
            parse_tput = round(n / prs["median"], 2)
            size_kb = round(case_info["total_bytes"] / 1024.0, 2)

            summary = {
                "benchmark_type": "scalability",
                "label": f"Multi-Source Case ({n:,} records)",
                "category": "End-to-End Pipeline",
                "extension": "multi",
                "record_count": n,
                "repetitions": REPETITIONS,
                "file_size_kb": size_kb,
                "median_ingestion_s": ing["median"],
                "median_parsing_s": prs["median"],
                "median_claims_s": clm["median"],
                "median_timeline_s": tml["median"],
                "median_rules_s": rul["median"],
                "median_triage_s": trg["median"],
                "median_total_s": tot["median"],
                "min_total_s": tot["min"],
                "max_total_s": tot["max"],
                "iqr_total_s": tot["iqr"],
                "median_throughput_rec_s": tput,
                "median_parse_throughput_rec_s": parse_tput,
                "median_throughput_mb_s": round((case_info["total_bytes"] / (1024 * 1024)) / tot["median"], 3),
                "median_peak_heap_mb": round(mem["median"], 3),
                "median_rss_mb": round(rss["median"], 2),
                "flags_detected": runs[0]["flags_detected"],
                "triage_items": runs[0]["triage_items"],
            }
            csv_rows.append(summary)
            raw_output["scalability"].append({"summary": summary, "counts": case_info["counts"], "runs": runs})
            print(
                f"  N={n:6,d} | Total median={tot['median']:.4f}s (min={tot['min']:.4f}s, max={tot['max']:.4f}s) | "
                f"Ingest={ing['median']:.4f}s Parse={prs['median']:.4f}s Claims={clm['median']:.4f}s "
                f"TL={tml['median']:.4f}s Rules={rul['median']:.4f}s Triage={trg['median']:.4f}s | "
                f"{tput:,.0f} rec/s | Peak Heap={mem['median']:.2f} MB | Flags={runs[0]['flags_detected']}"
            )

        # ---- 2. Individual Evidence Format Benchmarks ----
        print("\n--- Part 2: Per-Format Ingestion & Parsing Benchmarks (5 reps each) ---", flush=True)
        fixtures = _build_format_fixtures(fixture_root / "formats")
        for fx in fixtures:
            runs = [run_format_repetition(fx) for _ in range(REPETITIONS)]
            tot = _stats([r["total_s"] for r in runs])
            ing = _stats([r["ingestion_integrity_s"] for r in runs])
            prs = _stats([r["parsing_s"] for r in runs])
            mem = _stats([r["peak_heap_mb"] for r in runs])
            rss = _stats([r["rss_mb"] for r in runs])
            n_ev = runs[0]["events_parsed"]
            size_kb = round(runs[0]["file_size_kb"], 2)
            tput = round(n_ev / tot["median"], 2)
            parse_tput = round(n_ev / prs["median"], 2)
            mb_s = round((size_kb / 1024.0) / tot["median"], 3)

            summary = {
                "benchmark_type": "format",
                "label": fx["name"],
                "category": fx["category"],
                "extension": fx["ext"],
                "record_count": n_ev,
                "repetitions": REPETITIONS,
                "file_size_kb": size_kb,
                "median_ingestion_s": ing["median"],
                "median_parsing_s": prs["median"],
                "median_claims_s": "",
                "median_timeline_s": "",
                "median_rules_s": "",
                "median_triage_s": "",
                "median_total_s": tot["median"],
                "min_total_s": tot["min"],
                "max_total_s": tot["max"],
                "iqr_total_s": tot["iqr"],
                "median_throughput_rec_s": tput,
                "median_parse_throughput_rec_s": parse_tput,
                "median_throughput_mb_s": mb_s,
                "median_peak_heap_mb": round(mem["median"], 3),
                "median_rss_mb": round(rss["median"], 2),
                "flags_detected": "",
                "triage_items": "",
            }
            csv_rows.append(summary)
            raw_output["formats"].append({"summary": summary, "runs": runs})
            print(
                f"  {fx['name']:32s} | {n_ev:5d} ev | Total={tot['median']*1000:7.2f} ms "
                f"(Ingest={ing['median']*1000:6.2f} ms, Parse={prs['median']*1000:6.2f} ms) | "
                f"{tput:10,.1f} rec/s | Peak Heap={mem['median']:6.2f} MB"
            )

    csv_path = OUT_DIR / "benchmark_results.csv"
    fieldnames = list(csv_rows[0].keys())
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(csv_rows)

    raw_path = OUT_DIR / "benchmark_raw_runs.json"
    raw_path.write_text(json.dumps(raw_output, indent=2), encoding="utf-8")
    print(f"\nSaved: {csv_path}")
    print(f"Saved: {raw_path}")


if __name__ == "__main__":
    main()
