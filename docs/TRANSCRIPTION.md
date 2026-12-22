# SachSaar Multilingual Transcription & Translation Module (`modules/transcription/`)

Local offline multilingual audio transcription using Faster-Whisper (CPU `int8`), with mandatory SHA-256 evidence verification, read-only handling of original audio, long-audio chunking with checkpoint recovery, separate offline translation assistance, mandatory human review, and a validated adapter into `modules/extraction/`.

## 1. Environment & Dependencies

Use a project-local virtual environment with the shared `requirements.txt` (which pins `av>=11,<17` for `faster-whisper 1.2.1` compatibility):

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Verified local environment (`C:\Users\priya\sachSaar-main-ui\.venv`):
- Python `3.12.10`, `faster-whisper 1.2.1`, `ctranslate2 4.9.4`, `av 16.1.0`, `pydantic 2.14.4`, `streamlit 1.69.0`, `pandas 3.1.2`, `pytest 9.2.0`.
- **Offline operation:** Runs fully offline with `HF_HUB_OFFLINE=1` once Faster-Whisper model weights (e.g. `small`) are cached locally. External AI APIs and cloud translation services are never called.

## 2. Supported Languages & Measured Validation Status (Whisper `small`, CPU `int8`)

> **Important:** Whisper's `language_detected` is a **recording-level** prediction, not reliable per-segment language identification. Segment-level `"language"` remains `null` unless verified. Tokenizer support does **not** guarantee transcription accuracy.

| Language | Code | Region Group | Whisper Tokenizer | Measured Validation Status (`small`, CPU `int8`) |
|---|---|---|---|---|
| Hindi / Hinglish | `hi` | North Indian | Supported | **Usable with human review** (natural Hinglish `sample_2.m4a`: `hi` `0.9579`; spoken English numbers need review) |
| Tamil | `ta` | South Indian | Supported | **Usable with human review** (`Tamil.wav.aac`: `ta` `0.9312`; preserves `15,000` & OTP context) |
| Punjabi | `pa` | North Indian | Supported | **Experimental** (`punjabi.wav.ogg`: `auto` detects `hi` `0.5865` in phonetic Devanagari; manual `pa` collapses into gibberish) |
| Marathi | `mr` | West Indian | Supported | **Experimental** (`Marathi.wav.ogg`: `mr` `0.5481`; omitted first ~30s under background chatter) |
| Malayalam | `ml` | South Indian | Supported | **Experimental** (`Malyalam.wav.ogg`: `ml` `0.9900`; `auto` produces multi-script gibberish and manual `ml` drifts to English; offline English translation recovered narrative) |
| Telugu | `te` | South Indian | Supported | **Not audio-validated** (technically supported by tokenizer; no synthetic audio validated yet) |
| Kannada | `kn` | South Indian | Supported | **Not audio-validated** (mock-tested only) |
| Bengali | `bn` | East Indian | Supported | **Not audio-validated** (mock-tested only) |
| Urdu | `ur` | North Indian | Supported | **Not audio-validated** |
| Assamese | `as` | East Indian | Supported | **Not audio-validated** |
| Gujarati | `gu` | West Indian | Supported | **Not audio-validated** |
| English | `en` | Other | Supported | **Not audio-validated** (English-only audio not tested separately) |
| Odia | `or` | East Indian | **Unsupported** | **Unsupported** (not in Faster-Whisper's 100-language tokenizer; rejected with `UnsupportedLanguageError` before model load) |

Supported code-switching workflows (`hi+en`, `ta+en`, `te+en`, `ml+en`, `kn+en`): use `language="auto"` (recommended default) or primary-language override, followed by mandatory human review.

## 3. Audio Format Compatibility

- Transcription ingestion & PyAV decoding support: `.wav`, `.mp3`, `.m4a`, `.flac`, `.ogg`, and `.aac` (`TRANSCRIPTION_AUDIO_EXTENSIONS`).
- Verified real decoding on `pcm_s16le` (`.wav`), `aac` in `.m4a`, raw ADTS `.aac`, and `opus` in `.ogg`.
- Original audio files are opened strictly read-only and verified via SHA-256 before any decoding.

## 4. Configuration & Running Transcription

Defaults:
- `model_size="small"`, `device="cpu"`, `compute_type="int8"`
- `vad_filter=False` (disabled by default to preserve quiet speech in evidence audio; opt in via `vad_filter=True` or `--vad-filter`)
- `chunk_duration_seconds=300.0` (5-minute sequential PyAV streaming chunks for long audio with atomic checkpoints in `data/processed/checkpoints/<evidence_id>.checkpoint.json`, matched by `evidence_id`, `audio_sha256`, `model`, `language`, `vad_filter`, and `chunk_duration_seconds`)

CLI:
```powershell
# Recommended: automatic language detection (recording-level)
.\.venv\Scripts\python.exe -m modules.transcription.transcribe --evidence-id EV-40192C504634 --language auto

# Optional: explicit language override or VAD opt-in
.\.venv\Scripts\python.exe -m modules.transcription.transcribe --evidence-id EV-40192C504634 --language ta --vad-filter
```

Python API:
```python
from modules.transcription import transcribe_audio

transcript = transcribe_audio("EV-40192C504634", model_size="small", language="auto", vad_filter=False)
```

## 5. Offline Translation Assistance (`modules/transcription/translate.py`)

Translation is strictly **separate** from original transcription and is stored in its own JSON record linked by `evidence_id`, `transcript_id`, `segment_id`, `audio_sha256`, `start_time`, and `end_time`:

- **`faster-whisper-en` (offline, bundled via `faster-whisper`):** Direct verified audio-to-English (`task="translate"`), strictly restricted to `target_language == "en"`. Refuses non-English targets with `UnsupportedTranslationTargetError`. Quality varies by language and lacks reference-based validation for most samples; requires human review.
- **`argostranslate` (offline, optional, not installed by default):** Supports local text-to-text pairs (`en`, `hi`, `ta`, `te`, `kn`, `ml`, `bn`, `mr`, `pa`) only when offline language packs are installed locally. Raises `TranslationUnavailableError` when unavailable rather than fabricating translations or calling external APIs.

## 6. Human Review Workflow & Extraction Adapter Gate

1. **Original Transcript Review (`review_transcript.py` / Streamlit `Transcription` page):**
   - `raw_text` is immutable; human edits are saved atomically into `display_text` with `review_status="reviewed"` via `apply_segment_review()` + `save_transcript()`.
   - CLI: `.\.venv\Scripts\python.exe -m modules.transcription.review_transcript --file data/processed/transcript_<evidence_id>.json`
2. **Separate Translation Review (`translate.py` / Streamlit `Transcription` page):**
   - Every translation begins as `review_status="pending"` and is independently reviewed via `apply_translation_review()` (`accept` → `reviewed`, `edit` → `edited`, `reject` with required note → `rejected`). Machine `translated_text` is preserved.
3. **Extraction Adapter (`modules/transcription/adapter.py`):**
   - `to_extraction_format(transcript_data)` enforces the human-review gate (`TranscriptReviewError` on any pending or blank segment), validates `evidence_id`, unique `segment_id`, and finite non-negative timestamps (`end >= start`), never mutates input, generates `transcript_id = "T_<evidence_id>"`, and passes **only human-reviewed original-language `display_text`** (never translated text) to `modules/extraction/event_extraction.py`.

## 7. Measured Real-Audio Offline Benchmarks (`small`, CPU `int8`, `vad_filter=False`, `HF_HUB_OFFLINE=1`)

All timings below are actual measured runs on synthetic recordings (SHA-256 verified unchanged before and after):

| Synthetic Recording | Duration | Auto Detected (Prob) | Auto Proc (RTF) | Manual Proc (RTF) | Offline English Translate | Notes |
|---|---:|---|---:|---:|---:|---|
| `sample_2.m4a` (natural Hinglish) | `44.44s` | `hi` (`0.9579`) | `36.90s` (`0.83x`) | `34.27s` (`0.77x`) | `10.02s` (`11` segs) | Original usable with review; English translation preserved all dates/times/AI7284/18A/15KG. |
| `Tamil.wav.aac` (natural Tamil) | `21.39s` | `ta` (`0.9312`) | `80.00s` (`3.57x`) | `86.03s` (`3.84x`) | `14.50s` (`5` segs) | Original coherent (`15,000` & OTP); English translation highly accurate. |
| `punjabi.wav.ogg` (natural Punjabi) | `20.01s` | `hi` (`0.5865`) | `22.11s` (`1.11x`) | `66.55s` (`3.33x`) | `7.70s` (`10` segs) | Auto outputs phonetic Devanagari; manual `pa` collapses into gibberish; English translation accurate. |
| `Marathi.wav.ogg` (natural Marathi + bg Hindi) | `52.19s` | `mr` (`0.5481`) | `103.13s` (`1.98x`) | `119.63s` (`2.29x`) | `25.05s` (`13` segs) | Transcribe omitted first ~30s; English translation recovered full 52s. |
| `Malyalam.wav.ogg` (natural Malayalam) | `85.17s` | `ml` (`0.9900`) | `152.58s` (`1.79x`) | `76.26s` (`0.90x`) | `28.89s` (`13` segs) | Auto gibberish + 26s omitted; manual `ml` drifted to English; English translation recovered bank-fraud narrative. |
| `SYNTHETIC_caseB_call1.wav` (TTS Hinglish) | `42.92s` | `en` (`0.7579`) | `30.07s` (`0.70x`) | `69.04s` (`1.61x`) | `11.15s` (`10` segs) | Auto `WER=0.6438`, `CER=0.2159`; manual `hi` dropped first 31s (`WER=1.0000`). |
| `SYNTHETIC_caseB_call2.wav` (TTS Hinglish) | `17.27s` | `en` (`0.7905`) | `5.68s` (`0.33x`) | `99.17s` (`5.74x`) | `7.35s` (`3` segs) | Auto `WER=0.8519`, `CER=0.4224`; manual `hi` repetition collapse (`WER=2.4444`). |
| `SYNTHETIC_caseC_call_noisy.wav` (noisy TTS) | `13.91s` | `en` (`0.6792`) | `25.99s` (`1.87x`) | `70.98s` (`5.10x`) | `18.37s` (`4` segs) | Severe noise hallucinations (`auto` `WER=1.1200`; `hi` `WER=1.4000`). |

*(WER/CER marked N/A for `sample_2.m4a`, Tamil, Punjabi, Marathi, and Malayalam because no official reference transcripts exist for those recordings.)*

## 8. Running Tests

```powershell
# Transcription, adapter, extraction integration, and multilingual UI tests
.\.venv\Scripts\python.exe -m pytest tests/test_transcription.py tests/test_transcription_adapter.py tests/test_transcription_extraction_integration.py tests/test_multilingual_transcription.py -v

# Full repository test suite
.\.venv\Scripts\python.exe -m pytest tests/ -v
```

## 9. Known Limitations

1. **Whisper `small` regional quality limits:** Original-language transcription on `small` is experimental for Punjabi (`pa`), Marathi (`mr`), and Malayalam (`ml`); Odia (`or`) is unsupported; Telugu (`te`) and 6 other tokenizer-supported languages have not yet been audio-validated.
2. **Offline non-English text translation packs not bundled:** Non-English target translations raise `TranslationUnavailableError` unless local offline packs are installed.
3. **Long-audio stress testing:** Chunking (`300–600s`) and checkpoint recovery are verified by unit tests and a `44.44s` (`20s`-chunk) real run, not yet on 60+ minute recordings.
4. **UI batch pipeline separation:** The existing `Evidence` → `Investigation` batch flow still uses `ui/transcription/engine.py`; wiring `modules/transcription/` into `processing_service.py` and finalizing `schemas/transcripts.schema.json` remain coordinated post-PR tasks.
