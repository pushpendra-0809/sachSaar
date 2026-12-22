# SachSaar Verification & Safety Report

- **Branch:** `audit/verification-safety` (branched from `main` at `8b6beed`; no commits pushed, `main` untouched)
- **Date:** 2026-12-22
- **Scope:** Verification only — zero application code, schema, dataset, `requirements.txt`, or local DB changes.

---

## A. Git Checks (Executed)

| Check | Result |
|---|---|
| Starting branch & HEAD | `main` at `8b6beed` |
| Starting working tree | Clean |
| Task branch created | `audit/verification-safety` (local only, not pushed) |
| Remote / `main` modified | No |

## B. Test Suite & Gemini Smoke Test (Executed)

- **Command:** `python -m pytest -q`
- **Result:** **`318 passed, 3 skipped, 1 warning, 52 subtests passed in 23.61s`**
  - `0` failed, `0` errors
  - `3` skipped (missing local Unicode/rupee TTF fonts in `tests/test_product_ui.py`)
  - `1` warning (`anyio` `PytestRemovedIn10Warning` on `CallSpec2`)
- **Gemini live smoke test (`tests/smoke_gemini_live.py`):** **SKIPPED** — `GEMINI_API_KEY` is not set in the environment. No external API call was made.

## C. Secret Audit (Executed Locally — Zero Values Exposed)

Scanned **181 tracked files** at `HEAD` and **23 commits** across full Git history for `.env` files, `AIza...` keys, `sk-...`, GitHub tokens, AWS access keys, private key headers, and hardcoded credential assignments.

| Scope | Commit | Category | Path | Classification |
|---|---|---|---|---|
| `tracked_file` | `HEAD` | `google_api_key_aiza` | `tests/test_gemini.py` | 1 match (length 37, obvious placeholder marker = `True`; no value printed) |
| `tracked_file` | `HEAD` | `hardcoded_api_key_assignment` | `tests/test_gemini.py` | Same test fixture |
| `git_history` | `9612360` | `google_api_key_aiza` | `tests/test_gemini.py` | Introduced in `9612360` |
| `git_history` | `9612360` | `hardcoded_api_key_assignment` | `tests/test_gemini.py` | Introduced in `9612360` |

- Committed `.env` files: **0**
- Other token/key/private-key findings: **0**

## D. Demo Mode Verification — `DEMO_A` (Executed in Isolated Temp DB)

Verified via Streamlit `AppTest` against `app.py` with `SACHSAAR_DEMO=1`, `SACHSAAR_ASR_LIVE=false`, and an isolated temporary `SACHSAAR_HOME` (existing local SQLite database was not touched or reset):

| Check | Result |
|---|---|
| Demo banner & synthetic cases load | **PASS** (`BANNER_OK=True`, `CASE_COUNT=4`, `DEMO_A_PRESENT=True`) |
| Investigation & Timeline render | **PASS** (`Findings (7)`, `Timeline (80)`, `Untimed and needs review (1)`) |
| `FLAG_002` exact source pointers | **PASS** (`amount_mismatch`: `SYNTHETIC_caseA_chat_refund_desk.txt` line `7`, `SYNTHETIC_caseA_bank_sms.csv` row `4`) |
| Source viewer renders | **PASS** (zero exceptions) |
| Accept & Reject persist across reload | **PASS** (`FLAG_002=accepted`, `FLAG_001=rejected`, notes preserved, `DECISION_HISTORY_COUNT=2` after full `AppTest` reload on same temp DB) |
| No upload / create / delete UI exposed | **PASS** (`UPLOADS_DISABLED=True`, `HAS_UPLOADER=False`, `NO_CREATE=True`, `NO_DELETE=True`) |

## Confirmed vs. Unverified / Inferred

- **Confirmed (executed):** Pytest suite (318/318 runnable pass), local secret audit across 181 files / 23 commits, `DEMO_A` demo-mode UI lockdown and persistence via isolated `AppTest`.
- **Unverified (not executed):**
  - Live Gemini API call (`tests/smoke_gemini_live.py` skipped — `GEMINI_API_KEY` not set).
  - Live Faster-Whisper transcription on local audio files.
  - Devanagari and `₹` PDF rendering (3 tests skipped due to missing local fonts).
  - Full reproduction of the 100-case `modules/flags/data_loop` evaluation on this machine.
- **Confirmed by code inspection (not runtime-tested):**
  - `ui/demo.py:lock_down_settings()` clears `SACHSAAR_LLM_*` and sets `SACHSAAR_ASR_LIVE=false`, **but does not clear `GEMINI_API_KEY`**.
  - Launching `streamlit run ui/main.py` directly bypasses `app.py`'s `lock_down_settings()` call.
