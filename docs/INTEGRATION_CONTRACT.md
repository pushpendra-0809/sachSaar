# SachSaar Integration Contract

This document defines the working integration boundaries and provenance rules for SachSaar modules. It does **not** finalize the shared JSON schemas in `schemas/`.

## 1. Ingestion Output (Implemented — Phase 2A)

`modules/ingestion/` (`ingest_evidence()`) returns an immutable `EvidenceMetadata` record and persists it to `data/metadata/<evidence_id>.json` (separate from `data/originals/`). Metadata writing goes through a temporary file, uses atomic hard-link creation where supported, and falls back to exclusive-create (`O_EXCL`) where hard links are restricted.

| Field | Type | Description |
|---|---|---|
| `evidence_id` | `str` | Unique identifier generated at ingestion (`EV-<12 uppercase hexadecimal characters>` unless supplied by caller). Caller-supplied IDs are validated against `^[A-Za-z0-9_-]{1,64}$`. |
| `original_filename` | `str` | Original basename of the ingested file. |
| `file_type` | `str` | Lowercase file extension without leading dot (e.g. `wav`, `txt`). |
| `file_size_bytes` | `int` | Size of the preserved original file in bytes. |
| `sha256` | `str` | Lowercase 64-character SHA-256 hex digest computed from original file bytes. |
| `ingestion_timestamp` | `str` | UTC ISO-8601 timestamp recorded at ingestion. |
| `storage_path` | `str` | Repository-relative POSIX path to the preserved original (e.g. `data/originals/example.wav`). `to_canonical_storage_path()` guarantees repository-root containment (raises `ValueError` outside `repo_root`), not ongoing file existence or integrity. |

Downstream code can resolve persisted provenance via `load_evidence_metadata(evidence_id, metadata_dir=DEFAULT_METADATA_DIR)`.

## 2. Evidence Provenance Rules

1. Original files are preserved in `data/originals/`.
2. Original files must **never** be modified or overwritten by downstream modules; treat `data/originals/` as strictly read-only.
3. All source paths must resolve to actual original evidence inside the repository root (no fabricated fallback paths and no machine-specific absolute paths). Note that `to_canonical_storage_path()` enforces repository-root containment only, not ongoing file existence or integrity.
4. Every event and flag must have a verifiable source pointer linking back to its originating evidence.
5. `sha256` must identify the original evidence bytes and remain traceable through downstream outputs.

Working copies and intermediate artifacts belong in `data/processed/`, never in `data/originals/`.

## 3. Expected Pipeline Stages

| # | Stage | Module Path | Owner | Current Status |
|---|---|---|---|---|
| 1 | Evidence ingestion | `modules/ingestion/` | Pushpendra | Implemented (Phase 2A) |
| 2 | Transcription | `modules/transcription/` | Priyanshu | Placeholder |
| 3 | Event extraction | `modules/extraction/` | Himani | Placeholder |
| 4 | Timeline generation | `modules/timeline/` | Himanshu | Placeholder |
| 5 | Contradiction / flag generation | `modules/flags/` | Himanshu | Placeholder |
| 6 | Human review through Streamlit UI | `ui/`, `app.py` | Priyanshi (+ Pushpendra integration) | Placeholder |

Synthetic case datasets and integration tests live in `data/synthetic_cases/` and `tests/` (Prakshal). Schema coordination (`schemas/`) is Pushpendra's responsibility in collaboration with module owners.

## 4. Shared JSON Contracts

Modules integrate through three shared JSON contracts:

- `transcripts.json` — placeholder schema: `schemas/transcripts.schema.json`
- `events.json` — placeholder schema: `schemas/events.schema.json`
- `flags.json` — placeholder schema: `schemas/flags.schema.json`

> **Important:** The fields for `transcripts.json`, `events.json`, and `flags.json` are **not finalized**. Schema coordination is Pushpendra's responsibility in collaboration with module owners, pending confirmation from actual module implementations. Do not invent, assume, or hardcode unapproved contract fields.

## 5. Human Review

- AI-generated findings (extractions, timelines, contradictions, flags) must **never** be treated as confirmed facts.
- The Streamlit UI must allow human reviewers to inspect the underlying source pointer and explicitly accept or reject each finding.

## 6. Integration Rules

- Modules must communicate through documented function interfaces and the shared JSON contracts.
- No module may directly modify another module's output without an explicit, agreed interface.
- **Synthetic evidence only.** Never add or process real case evidence.
- **Never send real case records, personal information, or credentials to external AI services.**
- Never fabricate metrics or test results.

## Pending Decisions

1. **Final field definitions** for `transcripts.json`, `events.json`, and `flags.json` (with Pushpendra, Priyanshu, Himani, Himanshu, and Priyanshi).
2. **Source-pointer format** inside `transcripts.json`, `events.json`, and `flags.json` (e.g., how `evidence_id`, `sha256`, and segment/timestamp/line offsets are represented).
3. **Human review state storage** — where reviewer accept/reject decisions, reviewer notes, and timestamps are persisted (separate file vs. updated field via an explicit interface).
4. **Evidence enumeration interface** — whether `modules/ingestion/` should expose a helper to list all persisted metadata records in `data/metadata/` for batch pipeline runs.
5. **Runtime output directory convention** — where generated `transcripts.json`, `events.json`, and `flags.json` files will be written during pipeline execution (e.g. under `data/processed/`).
6. **Module entry-point signatures** for `transcription`, `extraction`, `timeline`, and `flags` (input paths/objects, return types, and error handling).
7. **Official synthetic case layout** in `data/synthetic_cases/` (pending Prakshal's dataset structure) and dependency version pins in `requirements.txt`.
8. **Additional `evidence_id` conventions** (character-set/length validation and `metadata_dir` containment are implemented via `validate_evidence_id()` and `metadata_path_for_id()`; confirm whether team modules require a stricter naming prefix).
9. **Processed-file naming convention and `evidence_id` association** for working copies and intermediate artifacts under `data/processed/`.
10. **Batch/pipeline error handling** (whether a failure on one evidence item halts the pipeline or records a partial failure).
11. **Original evidence read-only enforcement policy** (convention-only vs. OS-level read-only permissions on `data/originals/`).
12. **Responsibility and timing for SHA-256 re-verification** (which modules re-hash original evidence and when during downstream processing).
