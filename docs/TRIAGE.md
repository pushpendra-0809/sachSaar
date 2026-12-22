# Triage: what to check first

Triage answers one question: **with many findings open, which should a person check first, and why?** It adds to the pipeline and changes nothing
in it: `modules/ingestion`, `transcription`, `extraction`, `timeline`, `flags` and `schemas/` are untouched.

- **Observer** (`observer.py`): what do the records show? It turns each finding of `modules/flags` into an observation with its sources, and adds
  files that changed after they were stored and files that could not be read. It looks for no contradictions of its own.
- **Driver** (`driver.py`): what should be checked next? It scores each observation, puts them in order and suggests the next step.
- **Second look:** the Driver may ask the Observer for one more look at a finding, at most 10 in a case: is a time uncertain, was something only heard
  by speech recognition, or does another file name the same UPI ID or sum within a day? A second look can add sources and warnings. It can never
  change the finding.
- **Person:** accepts, rejects (with a reason), changes the priority (with a reason) or reopens. Decisions are append-only and kept next to what the
  system proposed. Triage never says that anyone is guilty and never acts by itself.

No AI is used. The same case always gives the same queue.

## The score

`0.30 x impact + 0.25 x urgency + 0.20 x evidence_strength + 0.15 x corroboration + 0.10 x dependency`, each from 0 to 100. P1 from 80, P2 from 50, P3 below.

- **Impact and urgency** are fixed for each kind of finding (table below). A payment of Rs 1,00,000 or more adds 10 to the impact; one under Rs 1,000 takes 15 off.
- **Evidence strength** is the finding's own score (`docs/SCORING.md`), not a probability.
- **Corroboration:** 1, 2, or 3 and more separate files that hold the same facts give 20, 60, 100. The same bytes under two names, or the same message in two exports,
  count once. Another file with the same sum supports the payment, not the disagreement.
- **Dependency:** 0, 1, or 2 and more other findings about the same records give 0, 50, 100.
- With impact from 90 **and** urgency from 80 a finding is P1 even when the evidence is thin: it needs checking because it is uncertain.

| Finding | Impact | Urgency | About |
|---|---|---|---|
| OTP shared, then money left | 95 | 95 | security incident, evidence |
| Paid to a different UPI ID | 90 | 85 | evidence, security incident |
| Card used in another city | 80 | 80 | evidence, security incident |
| Amount said and amount paid differ | 75 | 70 | evidence |
| Bank message from an unknown sender | 70 | 75 | security incident |
| File changed before it was created | 60 | 40 | evidence |
| Said to be asleep, but active | 55 | 45 | evidence, security incident |
| Call time does not match the log | 50 | 40 | evidence |
| Possible contradiction suggested by a language model | 50 | 40 | evidence |
| Same SMS more than once | 35 | 30 | evidence |
| Record without a usable time | 30 | 25 | evidence |
| Stored file no longer matches its fingerprint | 100 | 100 | evidence |
| Evidence that was not read | 50 | 50 | evidence |

All numbers are in `modules/triage/policy.py`. **They are the team's judgement, not a validated risk model.**

## Files

`observations.json`, `triage_queue.json` and `triage_audit.json` (input fingerprint, evidence hashes, rule set, all numbers used, warnings) are written beside
the case's other exports. Each item leads from the recommendation to the observation, the event, the line, row or second, the file and its SHA-256.

## Limits

- Tested on the four bundled SYNTHETIC cases and on made-up inputs. The expected order in `tests/test_triage.py` was written by the same people who made the
  table, after seeing the queue. It shows that the order is stable and sensible to us, not that it is right for real cases. No time saving was measured.
- "Security incident" covers what the evidence holds today: shared codes, payments to another ID, look-alike senders. There is no reader for login or access logs yet.
- Two severe findings raised to P1 both get exactly 80. Between equal scores the one with the higher impact comes first.
- Large cases (`docs/LARGE_CASES.md`) have no triage page yet.

## Optional local LLM reconciliation (`modules/triage/llm.py`)

By default triage runs in **`rule_only`** mode (no AI, zero network calls). An optional **`hybrid`** mode (`triage_service.triage(case_id, hybrid=True)` or `run_triage(context, observer_llm=..., driver_llm=..., llm_budget=...)`) reuses `modules.extraction.providers.OllamaProvider` with:

- Shared hard budget of **4 LLM calls per case** (including retries) and configurable timeout (`30.0s`).
- Strict Pydantic v2 validation, concrete JSON prompt examples, untrusted-data framing, fabricated-ID rejection, guilt/action sanitization, and deterministic fallback.
- Deterministic `run_id` combining input context, ruleset, execution mode, provider/model, and input artifact hashes so `rule_only` and `hybrid` runs on identical input get distinct `run_id`s.
- Sequential `os.replace()` writes across `observations.json`, `triage_queue.json`, and `triage_audit.json` are **not transactional**; consumers must read saved files through `load_verified_artifacts()` / `triage_service.load_saved_artifacts()` to verify matching `case_id`, `run_id`, and `execution_mode`.

**Known limits:**
- The live local `llama3.2:3b` Observer returned valid JSON with **0 accepted / 1 rejected** semantic observations; semantic Observer detection is not claimed as validated on 3B models. Driver explanations succeeded with `authoritative: false` without altering scores or priorities.
- Optional hybrid mode is exposed in the existing Triage screen as explicit user-initiated **"Run Intelligent Triage (local Ollama)"** alongside the default **"Fast Triage (rule-only)"** mode; reruns never invoke an LLM automatically.
- Pre-existing Streamlit 1.57 `AppTest` quirk in `tests/test_triage.py::test_a_reviewer_can_change_accept_and_reopen_on_the_page` (`KeyError` on unmounted `tpri_*` widget after `Accept` → `Reopen`).
