# SachSaar — Impact & Benefits Benchmarking Methodology

> **Data Provenance Notice:** All performance, scalability, accuracy, provenance, and integrity measurements reported in `artifacts/impact_metrics/` were generated locally from **reproducible synthetic datasets**. No real case data, personal information, hypothetical numbers, or fabricated baselines were used.

---

## 1. Hardware & Software Test Environment

| Parameter | Measured Specification |
|---|---|
| **CPU** | 12th Gen Intel(R) Core(TM) i5-12450H (8 physical cores / 12 logical threads, 2,496 MHz base) |
| **System Memory (RAM)** | 15.65 GB total (~2.58 GB available at benchmark start) |
| **Operating System** | Windows 11 (`Windows-11-10.0.26300-SP0`, AMD64) |
| **Python Runtime** | CPython `3.14.5` |
| **Key Libraries** | `pandas 3.0.2`, `numpy 2.4.4`, `pydantic 2.13.4`, `rapidfuzz 4.0.1`, `openpyxl 3.1.5`, `pypdf 6.21.2`, `pypdfium2 5.16.0`, `python-docx 1.2.0`, `defusedxml 0.7.1`, `pytest 9.2.0`, `matplotlib 3.11.2`, `seaborn 0.13.2` |
| **Deterministic Seed** | `20261223` |
| **Benchmark Repetitions** | `5` independent timed repetitions per dataset size and per evidence format (reporting **median**, min, max, and IQR) |

---

## 2. Performance Benchmarking Protocol (`benchmark_performance.py`)

### 2.1 End-to-End Scalability Suite (`100` to `10,000` records)
- **Dataset composition:** For each scale point $N \in \{100, 500, 1{,}000, 5{,}000, 10{,}000\}$, a deterministic multi-source synthetic forensic case was constructed with exact record counts split across:
  - WhatsApp chat messages (`.txt`): **45%**
  - Bank SMS alerts (`.csv`): **30%**
  - Telecom operator CDR / call logs (`.csv`): **20%**
  - File metadata records (`.csv`): **5%**
  - Plus `case_notes.json` (excluded from the $N$ evidence record count).
- **Proportional planted anomalies:** Realistic cross-source conflicts (location mismatch, amount mismatch, UPI ID mismatch, OTP-then-debit, duplicate SMS, unauthorized bank sender, CDR IMEI change, impossible cell-tower travel, backdated file timestamps) were planted proportionally so rule detection and triage performed realistic work (`18` to `562` detected flags).
- **Measured pipeline stages (per repetition, fresh temp directory, `gc.collect()` before start):**
  1. **Ingestion & SHA-256 Verification:** `modules.ingestion.ingest.ingest_evidence()` (pre-validation, streaming SHA-256 hash, exclusive read-only copy, post-copy SHA-256 verification, atomic metadata JSON write).
  2. **Multi-Format Parsing:** SachSaar's native readers (`parse_chat`, `parse_sms`, `parse_call_log`, `parse_file_meta`), asserting `len(events) == N`.
  3. **Claim Extraction:** `modules.flags.claims.add_claims()` (multilingual Hindi/Hinglish/English deterministic regex extractor).
  4. **Timeline Construction:** `modules.timeline.timeline.build_timeline()` (UTC/IST normalization, deduplication, date-sanity check, chronological sort).
  5. **Contradiction & Anomaly Detection:** `modules.flags.rules.detect()` across all 15 deterministic rules (`R1`–`R15`).
  6. **Deterministic HITE Triage:** `modules.triage.adapter.from_result()` + `modules.triage.run_triage()`.
- **Memory measurement:** Peak Python heap tracked per repetition with `tracemalloc.get_traced_memory()[1]`; process resident set size (RSS) recorded via `psutil.Process().memory_info().rss`.
- **Warm-up:** One unmeasured warm-up run on `N = 100` preceded timed measurements to stabilize module imports and compiled regex caches.

#### Measured Scalability Summary (Median of 5 Repetitions)

| Records | File Size (KB) | Median Total (s) | Min–Max (s) | Ingestion + SHA-256 (s) | Parsing (s) | Claims (s) | Timeline (s) | 15 Rules (s) | Triage (s) | Throughput (rec/s) | Peak Heap (MB) | Flags |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 100 | 9.9 | 0.2924 | 0.2463–0.3478 | 0.1701 | 0.0635 | 0.0227 | 0.0022 | 0.0082 | 0.0304 | 342 | 1.40 | 18 |
| 500 | 49.4 | 0.7823 | 0.6618–0.8809 | 0.2016 | 0.1787 | 0.1363 | 0.0113 | 0.0448 | 0.1682 | 639 | 4.25 | 73 |
| 1,000 | 98.7 | 1.3947 | 1.0212–1.5108 | 0.2128 | 0.4176 | 0.2730 | 0.0277 | 0.0906 | 0.3469 | 717 | 8.55 | 153 |
| 5,000 | 495.5 | 4.4706 | 4.1632–4.8831 | 0.2397 | 1.6550 | 1.1345 | 0.1048 | 0.2308 | 1.1971 | 1,118 | 33.16 | 303 |
| 10,000 | 991.4 | 7.6775 | 6.9037–8.3568 | 0.2348 | 2.7110 | 1.9839 | 0.1968 | 0.4277 | 1.8419 | 1,303 | 65.11 | 562 |

### 2.2 Individual Evidence Format Benchmarks (16 Formats)
- Each supported format was pre-generated synthetically (generation time excluded from measurements) and benchmarked across **5 repetitions** of:
  1. `ui.ingestion.validator.validate_upload()` (magic bytes, XXE/DTD checks, ZIP-bomb/traversal checks, SQLite header & schema validation, PDF encryption check, OOXML structure validation)
  2. `modules.ingestion.ingest.ingest_evidence()` (streaming SHA-256 hashing, read-only copy, post-copy SHA-256 verification, atomic metadata persistence)
  3. SachSaar's native format reader (`parse_chat`, `parse_sms`, `parse_call_log`, `parse_file_meta`, `parse_email`, `parse_text`, `parse_json_evidence`, `parse_xml`, `parse_sql`, `parse_sqlite`, `parse_log`, `parse_pdf`, `parse_docx`, `parse_zip` + safe member extraction, and `transcript_to_events` for `.wav`).
- **Format-specific notes:**
  - **Audio (`.wav`):** Benchmarked with a valid synthetic 10-second 16 kHz mono PCM WAV file (~320 KB) plus a synthetic 100-segment cached transcript (`transcript_to_events`). Live Faster-Whisper / AI4Bharat IndicConformer speech recognition inference is **not** included in this figure and is explicitly labeled as cached-transcript ingestion.
  - **Email (`.eml`):** Benchmarked as a batch of **50 individual `.eml` files** (1 event per file). Per-file filesystem ingestion + SHA-256 + atomic metadata JSON persistence dominates total latency (`59.5 ms/file` ingest vs `8.4 ms/file` parsing, `14.7 files/s` end-to-end).
  - **Legacy `.xls` & `.mp3`:** Verified in code (`ui/ingestion/validator.py`, `modules/ingestion/readers/cdr.py` with `xlrd 2.0.2`, ID3/MPEG magic check), while `.xlsx` and `.wav` were directly benchmarked because synthetic BIFF8 `.xls` generation requires `xlwt` (not installed).
  - **Built-in parser safety caps:** `parse_log`, `parse_text`, `parse_json_evidence`, `parse_xml`, `parse_sql`, and `parse_docx` intentionally cap single-file extraction at `5,000` events (`parse_sqlite`: `500` rows/table, `5,000` total; `parse_pdf`: `200` pages) to bound UI memory. All per-format benchmarks operated strictly below these caps so 100% of synthetic input records were parsed.

---

## 3. Accuracy, Source-Reference & Integrity Evaluation (`evaluate_accuracy.py`)

### 3.1 Detection Accuracy (Deterministic Rule Engine `R1`–`R15`, LLM Off)
Two independent synthetic ground-truth evaluations were executed:

1. **Bundled Repository Synthetic Cases (`data/synthetic_cases/case_a`–`case_d`, 4 cases):**
   - Executed via `modules.flags.evaluate.evaluate()`.
   - **Results:** `TP = 21`, `FP = 0`, `FN = 4`, `TN (traps passed) = 11` → **Precision = 100.0%**, **Recall = 84.0%**, **F1 = 91.3%**, **FPR = 0.0%**.
   - All 4 misses correspond to documented repository failure cases (phonetic ASR-corrupted OTP in `case_b`, US `MDY` date ambiguity without override in `case_c`, and implicit `"ghar pe hoon"` without `home_city` in `case_c`).

2. **Comprehensive 15-Rule Multi-Format Synthetic Suite (24 cases: 16 conflict + 8 clean control, `seed=20261223`):**
   - Covers all 15 deterministic rules (`R1_location` through `R15_cdr_duplicate_record`) across chat, SMS, telecom CDR, file metadata, PDF, and DOCX, plus **128 explicitly labeled negative controls / near-miss traps** (matching cities/amounts/UPIs, negated city claims, unshared OTPs, distinct close SMS, authorized bank headers, sequential non-overlapping calls, realistic highway travel speed, valid document timestamps) so **False Positive Rate = `FP / (FP + TN)`** is rigorously defined.
   - Deliberately includes 3 realistic boundary challenges reflecting known engine limits (unmapped city `"Surat"` outside `places.py`, colloquial amount phrasing without a sending verb, and an OTP mention without digits).
   - **Results:** `TP = 125`, `FP = 0`, `FN = 3`, `TN = 128` → **Precision = 100.0%**, **Recall = 97.7%**, **F1 = 98.8%**, **FPR = 0.0%**.

### 3.2 Source-Reference & Archive Chain-of-Custody Accuracy
- **Bundled 4 cases:** `171 / 171` events (`100.0%`) resolved to valid source files and exact line/row/audio-timestamp pointers; `21 / 21` flags (`100.0%`) resolved to valid timeline events and source records.
- **15-Rule 24-case suite:** `517 / 517` events (`100.0%`) and `125 / 125` flags (`100.0%`) carried valid, verifiable source pointers.
- **ZIP archive chain-of-custody:** `3 / 3` extracted archive members (`100.0%`) preserved `archive_parent_evidence_id`, `archive_parent_sha256`, and `archive_member_path` through both database provenance and downstream timeline events.

### 3.3 File Integrity Verification & Security Controls
- **Intact SHA-256 verification:** `17 / 17` (`100.0%`) uploaded evidence files (14 across formats + 3 extracted ZIP members) passed SHA-256 verification with read-only preservation.
- **1-Byte tamper detection:** `10 / 10` (`100.0%`) stored files modified by a single flipped byte raised `HashMismatchError` under `verify_sha256()`.
- **Duplicate evidence blocking:** `5 / 5` (`100.0%`) renamed exact-byte duplicate uploads were rejected by SHA-256 deduplication.
- **Adversarial security controls:** `10 / 10` (`100.0%`) hostile or malformed payloads blocked by `validate_upload()` (XXE DTD injection, Billion Laughs entity expansion, ZIP path traversal `../../evil.txt`, ZIP compression-ratio bomb, password-encrypted PDF, spoofed `.pdf`/`.sqlite`/`.docx` headers, corrupted JSON, and ground-truth answer-key upload block).

### 3.4 Automated Software Verification Suite (`pytest`) — Distinct from Detection Accuracy
- **Command:** `python -m pytest -v --tb=short --junitxml=artifacts/impact_metrics/pytest_results.xml`
- **Measured result:** **611 passed**, **8 failed**, **1 skipped**, **3 xfailed** (`623` collected; `98.7%` pass rate of executed tests; `55.08 s`).
- Automated test pass rate measures **software engineering regression health**, NOT forensic detection accuracy.
- **Exact causes of the 8 failures on this Windows 11 workspace:**
  - `2` macOS Vision OCR mock/worker tests in `tests/test_large_case.py` (macOS-only OCR path run on Windows).
  - `1` PDF missing-glyph font-fallback test in `tests/test_product_ui.py` (Windows font environment difference).
  - `1` unexpected pass (`xpass`) in `tests/test_provenance_e2e.py::test_ui_source_ref_round_trips_segment_gap` (marked `@expectedFailure` on an earlier baseline, now fixed).
  - `1` pre-existing Streamlit `1.57` `AppTest` widget-key quirk in `tests/test_triage.py::test_a_reviewer_can_change_accept_and_reopen_on_the_page` (documented in `docs/TRIAGE.md`).
  - `3` unified LLM extraction adapter segment-ID tests in `tests/test_unified_extraction.py`.

---

## 4. Absence of Manual Review Baseline

No genuine, reproducible manual investigator review timing experiment exists in this repository (`docs/TRIAGE.md` explicitly states: *"No time saving was measured"*). In accordance with strict scientific reporting standards, no manual review baseline was estimated or fabricated; instead, scalability is reported directly as **measured processing time, throughput, and peak memory versus dataset size (`100`–`10,000` records)**.

---

## 5. Limitations & Excluded Functionality

1. **Synthetic, non-blind data:** Both bundled and 15-rule synthetic benchmarks were generated programmatically; results are **not** a blind accuracy claim on real-world investigations.
2. **Excluded unmeasured components:**
   - **LLM semantic contradiction checking** (`modules/flags/llm_check.py`, `modules/triage/llm.py` hybrid mode) was not evaluated for detection accuracy due to lack of a blind labeled corpus and live model variance.
   - **Live speech recognition** (Faster-Whisper / AI4Bharat IndicConformer on real recorded speech) was not benchmarked for Word Error Rate (WER) here; only cached-transcript ingestion throughput was measured.
3. **Rule coverage boundaries:** Deterministic claim extraction depends on the city gazetteer (`modules/flags/places.py`), sending-verb phrasing for monetary claims, explicit digit/spoken patterns for OTPs, and `case_notes.json` configuration (`account_holder`, `known_bank_sender_headers`, `home_city`, `date_order`).
4. **Environment sensitivity:** Wall-clock latencies on Windows 11 reflect local NTFS file creation/atomic replace overhead (visible particularly in the 50-file `.eml` batch) and ~2.6 GB free RAM at test time.

---

## 6. Reproducibility

Re-run the entire benchmark, accuracy evaluation, and chart export pipeline locally:

```powershell
python artifacts/impact_metrics/run_all.py
```

Or run individual stages:
```powershell
python artifacts/impact_metrics/benchmark_performance.py
python artifacts/impact_metrics/evaluate_accuracy.py
python artifacts/impact_metrics/generate_charts.py
```
