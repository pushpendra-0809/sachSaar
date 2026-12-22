# SachSaar Transcription Module (`modules/transcription/`)

Local Hindi/Hinglish audio transcription using Faster-Whisper (CPU `int8`), with mandatory SHA-256 evidence verification, read-only handling of `data/originals/`, mandatory human transcript review, and a validated adapter into `modules/extraction/`.

## Environment Setup

Use a project-local virtual environment (do not modify the global Python installation):

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt pytest
```

> **Important dependency compatibility note (`faster-whisper 1.2.1` + `av`):**
> `faster-whisper 1.2.1` does not upper-bound `av` and calls `av.open(..., metadata_errors="ignore")`, which was removed in PyAV `19.x`. If `pip` installs `av>=19`, pin a compatible PyAV version in the virtual environment:
> ```powershell
> .\.venv\Scripts\python.exe -m pip install "av<19"
> ```
> Coordinate with Pushpendra before pinning `av<19` in the shared `requirements.txt`.

Verified local environment:
- Python `3.12.10`
- `faster-whisper 1.2.1`
- `ctranslate2 4.9.4`
- `av 18.1.1`
- `pydantic 2.14.4`
- `streamlit 1.69.0`
- `pandas 3.1.2`
- `pytest 9.2.0`

## Pipeline & Provenance Flow

```text
Synthetic Audio
  -> modules/ingestion/ (copies to data/originals/, writes data/metadata/<evidence_id>.json)
  -> modules/transcription/transcribe.py (verifies SHA-256 before decoding, CPU int8 Faster-Whisper)
  -> modules/transcription/review_transcript.py (human writes Hinglish display_text; raw_text preserved)
  -> modules/transcription/adapter.py (rejects any pending/empty segments; emits extraction contract)
  -> modules/extraction/event_extraction.py (Pydantic EventsDocument + SourcePointer verification)
```

Original files in `data/originals/` are opened strictly read-only and never modified.

## 1. Running Transcription

CLI (writes atomically to `data/processed/transcript_<evidence_id>.json` by default and refuses to overwrite an existing transcript unless `--overwrite` is passed):

```powershell
.\.venv\Scripts\python.exe -m modules.transcription.transcribe --evidence-id EV-40192C504634
```

Optional flags:
- `--model small` (default: `small`; uses `device="cpu"`, `compute_type="int8"`)
- `--language hi` (default: `hi`; pass `--language auto` for Whisper auto-detection)
- `--vad-filter` (disabled by default: `vad_filter=False` so quiet speech in evidence recordings is not automatically filtered; pass `--vad-filter` to enable Silero VAD explicitly)
- `--chunk-seconds 300` (default: `300.0`s = 5 minutes; supports e.g. `300`–`600`s; pass `0` to disable chunking)
- `--no-resume` (ignore any existing checkpoint in `data/processed/checkpoints/`)
- `--output data/processed/custom_transcript.json`
- `--overwrite` (explicitly allow overwriting an existing output file)

Python API:

```python
from modules.transcription import transcribe_audio

# Default: vad_filter=False (preserves quiet speech in evidence audio)
transcript = transcribe_audio("EV-40192C504634", model_size="small")

# Optional: enable VAD explicitly
transcript_vad = transcribe_audio("EV-40192C504634", model_size="small", vad_filter=True)
```

## 2. Reviewing Transcripts (Mandatory Human Review)

Every generated segment starts with `"display_text": null` and `"review_status": "pending"`. `raw_text` is never overwritten.

Interactive CLI review:

```powershell
.\.venv\Scripts\python.exe -m modules.transcription.review_transcript --file data/processed/transcript_EV-40192C504634.json
```

Commands during review:
- Type corrected Hindi/Hinglish text + Enter: saves to `display_text` and marks `review_status = "reviewed"` (atomic write after each segment)
- `a` + Enter: accepts `raw_text` verbatim as `display_text` and marks `reviewed`
- Enter (blank): skips segment (remains `pending`)
- `q` + Enter: stops review while keeping all previously saved corrections

Programmatic review (for UI or tests):

```python
from modules.transcription import apply_segment_review, load_transcript, save_transcript

data = load_transcript("data/processed/transcript_EV-40192C504634.json")
apply_segment_review(data, "SEG_001", "तुम्हारी flight 26 December को है।")
save_transcript(data, "data/processed/transcript_EV-40192C504634.json")
```

## 3. Extraction Adapter (`modules/transcription/adapter.py`)

`to_extraction_format(transcript_data)` converts a fully reviewed transcript into the exact structure consumed by `modules/extraction/event_extraction.py` (`extract_segments` / `extract_events`):

```json
{
  "schema_version": "1.0",
  "transcripts": [
    {
      "transcript_id": "T_<evidence_id>",
      "evidence_id": "<evidence_id>",
      "segments": [
        {
          "segment_id": "SEG_001",
          "text": "<reviewed display_text>",
          "start_time": 1.5,
          "end_time": 4.2
        }
      ]
    }
  ]
}
```

Guarantees enforced by the adapter:
- Human-review gate: raises `TranscriptReviewError` if any segment has `review_status != "reviewed"` or missing/blank `display_text`.
- Validates that `evidence_id` and every `segment_id` are non-empty strings, rejects duplicate `segment_id` values, and rejects negative, non-finite, non-numeric, or reversed (`end < start`) timestamps matching `SourcePointer` in `modules/extraction/event_models.py`.
- Preserves original `evidence_id`, `segment_id`, and timestamps (`start_time`, `end_time`), and generates `transcript_id` as `T_<evidence_id>`.
- Passes only human-reviewed `display_text` as `text` (never `raw_text`) and never mutates the input transcript dictionary.
- SHA-256 provenance remains preserved in the transcription JSON (`audio_sha256`) and in `data/metadata/<evidence_id>.json` (linked by `evidence_id`).

## 4. Executing Tests

```powershell
.\.venv\Scripts\python.exe -m pytest tests/ -v
```

Test coverage includes:
- `tests/test_transcription_adapter.py`: adapter conversion, pending/empty/whitespace rejection, reviewed-text-only passthrough, missing/invalid `evidence_id` and `segment_id` rejection, duplicate `segment_id` rejection, invalid/reversed/non-finite timestamp rejection, input immutability, and direct integration with `extract_segments()` and `extract_events()`.
- `tests/test_transcription.py`: default `vad_filter=False` and explicit `vad_filter=True/False` forwarding (single-pass, chunked, and CLI), SHA-256 verification and mismatch rejection prior to model load, original evidence immutability, CWD-independent metadata lookup, review workflow (`raw_text` preservation + extraction gating), long-audio chunk timestamp continuity without duplicates/gaps, checkpoint recovery after chunk failure, and stale checkpoint invalidation on hash mismatch.

## 5. Actual Measured Performance (Synthetic Audio Only)

All measurements below were collected locally on CPU (`compute_type="int8"`, `model="small"`, `beam_size=5`) **during the earlier `vad_filter=True` runs** using the synthetic test recording `EV-40192C504634` (`data/originals/sample_2.m4a`, AAC 44.1 kHz stereo, `44.44s`, `719,595` bytes). No new benchmark has been measured yet with the updated `vad_filter=False` default:

| Run | Mode | Model Load Time | Processing Time | Real-Time Factor (RTF) | Segments | Timestamp Range |
|---|---|---:|---:|---:|---:|---|
| Current verification run | Single-pass (default, `<= 300s`) | `5.06s` | `76.43s` | `1.72x` | `13` | `2.03s – 42.03s` |
| Current verification run | Chunked (`20.0s` chunks, 3 chunks) | `3.59s` | `253.66s` | `5.71x` | `10` | `2.03s – 42.00s` |
| Prior recorded run (`transcript_sample_2_new.json`) | Single-pass | `1.99s` | `33.49s` | `0.75x` | `13` | `2.03s – 42.03s` |

> **Measured vs. Estimate Note:** All values in the table above are **actual measured results** from real Faster-Whisper executions. Processing times vary significantly with CPU load/thermals (as seen between `33.49s` and `76.43s` for the same single-pass file). No multi-hour or 60-minute audio benchmark has been run yet; based on the measured single-pass RTF range (`0.75x–1.72x`), an **unverified estimate** for a 10-minute recording on this CPU is roughly `7.5–17` minutes.

## 6. Long-Audio Support Status

- **Implemented (prototype / verified on synthetic fixtures):**
  - Audio longer than `chunk_duration_seconds` (default `300.0s`, configurable e.g. `300–600s`) is stream-decoded via PyAV (`av`) into sequential non-overlapping 16 kHz mono float32 chunks to keep audio buffer memory bounded.
  - Exact sample-offset timestamps are applied to every segment, clamped to chunk bounds, and assigned continuous `SEG_001..SEG_NNN` IDs without duplicate or overlapping segments.
  - Incremental atomic checkpoints are saved under `data/processed/checkpoints/<evidence_id>.checkpoint.json` (keyed by `evidence_id`, `audio_sha256`, `model`, `language`, `vad_filter`, and `chunk_duration_seconds`) with retry (`max_chunk_retries=1`) and `resume=True` recovery. SHA-256 integrity of `data/originals/` is always verified before any decoding or checkpoint reuse.
- **Not yet validated as production-ready for multi-hour recordings:**
  - Verified with deterministic unit tests on 25s synthetic WAV (10s chunks, including simulated chunk failure + checkpoint resume) and one real Faster-Whisper run on `44.44s` synthetic `.m4a` (20s chunks).
  - Has **not** yet been stress-tested on actual 30–120 minute Hindi/Hinglish recordings.

## 7. Current Limitations

1. **Hinglish script accuracy before review:** With `language="hi"`, Faster-Whisper often outputs phonetic Devanagari for English words (e.g., `"फलाई दीटेयल्स"` for `"flight details"`), making human review essential before extraction.
2. **Hard chunk boundaries:** Sequential non-overlapping chunking guarantees zero duplicated segments and bounded memory, but a word spoken directly across a chunk boundary (e.g., at exactly `300.0s`) can be split and lose brief cross-boundary context (as seen in the `20s` chunk test producing `10` segments vs `13` in single-pass).
3. **Sub-30s chunk overhead:** Very small chunk sizes (`< 30s`) incur extra 30-second Mel padding and VAD overhead per chunk; keep `chunk_duration_seconds` in the `300–600s` range for long audio.
4. **CPU-only speed:** Runs on CPU `int8` by design for portable fallback; long recordings will be slow on CPU.
5. **PyAV version sensitivity:** Requires `av<19` while `faster-whisper 1.2.1` calls `av.open(..., metadata_errors="ignore")`.
6. **Shared schema finalization pending:** `schemas/transcripts.schema.json` remains a placeholder pending team-wide contract finalization with Pushpendra.
