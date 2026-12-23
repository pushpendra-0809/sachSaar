# HITE Relationship-Indexing Performance Report

- **Branch:** `performance/triage-indexing` (base `3bfa535`; `origin/main` moved only by unrelated `tests/test_provenance_e2e.py` in `2362fb5`)
- **Environment:** i5-12450H (12 logical cores), 16.4 GB RAM (~2.5 GB free at test time), Python `3.14.5`, seed `42`

## 1. Confirmed Profiling Bottleneck (`cProfile`, 50,000 events / 1,000 flags)
- **Before:** `run_triage()` took **`2.274s`** (`Driver._linked()` called `3,000` times, **`1.618s` / `71.8%`** of runtime).
- **After:** `run_triage()` took **`0.526s`** (**`4.3×` faster**); `Driver._linked()` no longer appears in the top 10.

## 2. Change Summary
- Added immutable, per-call `_LinkIndex` and `build_link_index()` in `modules/triage/driver.py` (no global mutable caches):
  - `event_id -> set[observation_id]`
  - `evidence_id -> set[observation_id]`
  - `file_changed_by_evidence: evidence_id -> set[observation_id]`
  - `observation_id -> Observation` and original positional order map
- Built once in `TriageOrchestrator.run()` for provisional sorting and rebuilt fresh in `Driver.prioritise()` after reassessment so newly added `evidence_refs` are never stale.
- Passed `linked` directly from `prioritise()` into `_values()` to remove duplicate lookup work.
- Scoring weights, priority rules, urgency overrides, `run_id` semantics, and backward-compatible `Driver._linked(o, observations, index=None)` are unchanged.

## 3. Controlled Before / After Results (`tracemalloc`, `seed=42`)

| Level | Events | Flags | Before (`run_triage`) | After median (`range`, 3 reps) | Peak Heap (after) | Speedup |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| L1 | 100 | 2 | 0.0114 s | 0.0112 s (0.0107–0.0117 s) | 0.17 MB | 1.0× |
| L2 | 1,000 | 20 | 0.0637 s | 0.0581 s (0.0542–0.0796 s) | 1.70 MB | 1.1× |
| L3 | 10,000 | 200 | 0.9057 s | 0.4752 s (0.4614–0.5956 s) | 17.09 MB | 1.9× |
| L4 | 50,000 | 1,000 | 12.8402 s | 3.1930 s (2.7857–3.5861 s) | 86.53 MB | 4.0× |

*(Before column shows single-run `L3`/`L4` and 3-rep median `L1`/`L2` from `3bfa535`; note peak heap above is triage-only `tracemalloc`, not whole-pipeline memory.)*

## 4. Equivalence, Integrity & Test Results
- Bundled synthetic cases (`case_a`–`case_d`): **all `sha256_ok=True`, all `eq=True`** (identical linked observation IDs and ordering between `index=None` and `build_link_index()`).
- Focused tests (`tests/test_triage_indexing.py` + `tests/test_triage_llm_reconciliation.py`): **`12 passed, 0 failed, 1 warning (7.44s)`**.
- Full regression suite (`pytest -q`): **`515 passed, 1 failed, 4 skipped, 1 warning, 62 subtests passed (38.33s)`** — only failure is the pre-existing Streamlit 1.57 `AppTest` quirk in `tests/test_triage.py::test_a_reviewer_can_change_accept_and_reopen_on_the_page`.

## 5. Known Limitations & Remaining Bottlenecks
- **Dense relationship graphs:** When many observations share the same `event_id` or `evidence_id`, output relationship lists can still grow quadratically.
- **Remaining #1 hotspot:** `json.encoder.iterencode` (`0.192s`) + `pydantic SchemaSerializer.to_python` (`0.100s`) serializing the full `CaseContext` for deterministic `run_id` hashing (`55%` of remaining `0.526s` at 50k events). Intentionally not modified here.
- **Untested workloads above 50,000 events:** `L5–L7` (`100k–500k` events) were not run due to ~2.5 GB free system RAM headroom.
