# SachSaar Ollama Verification Report

- **Branch:** `feature/multi-model-extraction` (no commits, pushes, or merges performed; `main` untouched)
- **Date:** 2026-12-22
- **Data used:** Synthetic prompt and 1-segment synthetic Hinglish fixture only (no real evidence, no Gemini API calls)

---

## 1. Ollama Installation Status

- **Installed:** Yes — `ollama version is 0.40.25`
- **Executable path:** `%LOCALAPPDATA%\Programs\Ollama\ollama.exe`
- **PATH note:** `ollama` was **not** found on the default shell `PATH`; invoked via full path.

## 2. Model Availability

| Model | ID / Digest (prefix) | Size | Quantization | Status |
|---|---|---|---|---|
| `llama3.2:3b` | `a80c4f17acd5` | 2.0 GB (`2,019,393,189` bytes) | `Q4_K_M` (3.2B) | **Available** |
| `qwen2.5:3b` | — | — | — | Not installed (optional: `ollama pull qwen2.5:3b`) |

## 3. API Connectivity

- **Endpoint:** `http://localhost:11434/api/tags`
- **Status:** **Responding** (`is_ollama_available("http://localhost:11434", "llama3.2:3b")` returned `True`).

## 4. Measured Model Response Times (No Whisper Running)

| Test | Elapsed Time | Result |
|---|---:|---|
| Short JSON prompt (`{"status": "ok"}`, cold load) | **12.184 s** | Passed |
| 1-segment synthetic extraction (`extract_events_with_provider`) | **8.113 s** | Passed structurally (see semantic quality note below) |

## 5. Actual SachSaar Extraction Test Result

Input segment (`EV-SYNTH-001` / `T_SYNTH_001` / `SEG_001`):
> `"Maine 12 March 2026 ko Rahul ko 5000 rupees bhej diye."`

Checks verified:
- **Provider initialisation:** **PASS** (`OllamaProvider`, `llama3.2:3b`)
- **JSON response parsing:** **PASS**
- **Pydantic validation (`EventsDocument` / `ExtractedEvent`):** **PASS** (`VALID_EVENTS=1`, `DROPPED=0`)
- **Source-pointer validation:** **PASS** (exact `evidence_id`, `transcript_id`, `segment_id`, verbatim `quote`, `start_time=0.0`, `end_time=4.0`)
- **Provenance retention:** **PASS** (`provider=ollama`, `model=llama3.2:3b`, `review_status="pending"`, `needs_review=False`)
- **Error handling (unreachable port `127.0.0.1:19999`):** **PASS** (`ProviderError` raised)

Recorded output:
```json
{
  "event_id": "fabfec19-86b9-42bb-8956-cfdb48e3a16c",
  "event_type": "Transfer",
  "description": "transfer of money",
  "actors": ["Rahul", "Unknown"],
  "location": "Maine",
  "event_date": "2026-03-12T00:00:00",
  "date_precision": "exact",
  "confidence": 1.0,
  "source": {
    "evidence_id": "EV-SYNTH-001",
    "transcript_id": "T_SYNTH_001",
    "segment_id": "SEG_001",
    "quote": "Maine 12 March 2026 ko Rahul ko 5000 rupees bhej diye.",
    "start_time": 0.0,
    "end_time": 4.0
  },
  "review_status": "pending"
}
```

## 6. Integration & Quality Findings

- **No structural integration failures** — `OllamaProvider` and `extract_events_with_provider()` worked end-to-end on the first run.
- **Confirmed Hinglish extraction quality issue (`llama3.2:3b`):**
  - Misread Hindi pronoun **`"Maine"`** (*"I"*) as `"location": "Maine"`.
  - Omitted the amount (`5000 rupees`) from `"description": "transfer of money"`.
  - Reported `"confidence": 1.0` despite both errors.
  - This reinforces that **human review (`review_status="pending"`) and multi-model cross-checking are mandatory** before relying on any extracted event.
- **PATH convenience issue:** Add `%LOCALAPPDATA%\Programs\Ollama` to Windows `PATH` if team members invoke `ollama` directly from PowerShell.

## 7. Exact Commands Used

```powershell
& "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe" --version
& "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe" list
Invoke-RestMethod -Uri 'http://localhost:11434/api/tags' -TimeoutSec 3
python C:\Users\pv210\.gemini\antigravity\brain\2dc94176-4f3b-4e56-843f-77f4e112ada2\scratch\ollama_verify.py
```

## 8. Test Status Breakdown

- **Passed (executed):** Ollama version/list check, `/api/tags` connectivity, `is_ollama_available()`, short JSON prompt (`12.184s`), live 1-segment synthetic extraction (`8.113s`: JSON, Pydantic, source pointer, provenance), unreachable-port `ProviderError` handling.
- **Failed:** None (structural integration). *Note: semantic accuracy on the single Hinglish test segment had errors (`location="Maine"`, missing amount).*
- **Skipped:** None inside this verification script.
- **Not performed:** Multi-model live cross-check (no `qwen2.5:3b` or `GEMINI_API_KEY` configured), full `scripts/benchmark_extraction.py` run against live Ollama, live Whisper + Ollama sequential GPU test.

## 9. Demo Readiness Assessment

**Ready for local structural demo with human-review caveat.** Ollama + `llama3.2:3b` runs locally, responds in ~8–12s per call on this machine, preserves exact source pointers, and enforces `review_status="pending"`. Do **not** present `llama3.2:3b` outputs as accurate without human verification — consider pulling `qwen2.5:3b` (`ollama pull qwen2.5:3b`) for Hinglish comparison once ready.
