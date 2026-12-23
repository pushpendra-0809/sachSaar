# SachSaar

**Evidence Intelligence & Contradiction Detection System**

SachSaar is a prototype designed to organise synthetic digital evidence, extract key events, build a unified timeline, and identify potential contradictions for human review.

## Core Features

- Hindi/Hinglish audio transcription (local GPU AI4Bharat IndicConformer & Faster-Whisper)
- Multi-format forensic evidence ingestion (`.txt`, `.log`, `.csv`, `.xlsx`/`.xls`, `.eml`, `.json`, `.xml`, `.sql`, `.sqlite`/`.sqlite3`/`.db`, `.zip`, `.pdf`, `.docx`, `.wav`, `.mp3`) with real magic/content validation, XXE/ZIP-bomb/path-traversal protection, read-only SQLite access, and static (non-executing) SQL dump parsing
- Structured event extraction
- Unified evidence timeline
- Contradiction and anomaly detection (including telecom CDR anomaly rules)
- Source-linked findings with archive chain-of-custody
- Human review of AI-generated flags
- SHA-256 evidence integrity verification

## Technology Stack

- Python
- Streamlit
- Faster-Whisper
- Pandas
- Pydantic
- LLM-based structured extraction
- SHA-256

## Official Folder Structure

```text
sachSaar/
├── app.py
├── requirements.txt
├── README.md
├── modules/
│   ├── ingestion/
│   ├── transcription/
│   ├── extraction/
│   ├── timeline/
│   └── flags/
├── schemas/
│   ├── transcripts.schema.json
│   ├── events.schema.json
│   └── flags.schema.json
├── data/
│   ├── metadata/
│   ├── originals/
│   ├── processed/
│   └── synthetic_cases/
├── ui/
├── tests/
└── docs/
    └── CONTRIBUTING.md
```

Empty directories currently include `.gitkeep` files so Git tracks the structure. Downstream modules must treat `data/originals/` as strictly read-only.

## Team & Module Ownership

| Member | Overall Responsibility | Owned Path(s) |
|---|---|---|
| Pushpendra | Integration, repository, pipeline and pitch | `modules/ingestion/`, `schemas/` & integration coordination (with module owners) |
| Priyanshu | Hindi/Hinglish transcription | `modules/transcription/` |
| Himani | Event extraction and LLM prompts | `modules/extraction/` |
| Himanshu | Timeline and contradiction engine | `modules/timeline/`, `modules/flags/` |
| Prakshal | Synthetic data and testing | `data/synthetic_cases/`, `tests/` |
| Priyanshi | Review UI and source viewer | `ui/` |

## Shared JSON Contracts

Project modules are maintained independently and integrated through shared JSON contracts:

- `transcripts.json` — placeholder schema at `schemas/transcripts.schema.json`
- `events.json` — placeholder schema at `schemas/events.schema.json`
- `flags.json` — placeholder schema at `schemas/flags.schema.json`

> **Note:** All three files in `schemas/` are currently **initial placeholders (not finalized)**. Do not invent fields or change contracts without coordinating with Pushpendra and the affected module owners.

## Setup Instructions

Exact version pins, environment variables, and LLM provider configuration are not yet finalized. Known baseline setup for a Python & Streamlit workspace:

1. Create and activate a Python virtual environment.
2. Install dependencies listed in `requirements.txt` once module owners confirm final package versions and any additional LLM SDK requirements:
   ```bash
   pip install -r requirements.txt
   ```
3. Once `app.py` and the modules are integrated, run the Streamlit app with:
   ```bash
   streamlit run app.py --server.address localhost
   ```

> `app.py` is currently a placeholder with no application logic yet.

## Integration Workflow

See [docs/CONTRIBUTING.md](docs/CONTRIBUTING.md) for full guidelines. In summary:

1. Follow the official folder structure above.
2. Work on your own feature branch created from `main` — avoid pushing module development directly to `main`.
3. Preserve shared JSON interfaces (`transcripts.json`, `events.json`, `flags.json`).
4. Coordinate with Pushpendra and affected module owners before proposing any change to `schemas/`.
5. Submit pull requests for review and integration testing with synthetic cases in `data/synthetic_cases/`.

## Data & Integrity Policy

Mandatory project rules:

1. Synthetic evidence only.
2. Never send real personal information, credentials or case records to external AI services.
3. Preserve original evidence and SHA-256 provenance.
4. Every event and flag must have a verifiable source pointer.
5. All AI-generated findings require human review.
6. Never fabricate metrics or test results.

## Triage

The page **Triage** puts a case's findings in the order in which a person should check them (P1, P2, P3), with the reason, the next step, the
arithmetic and the original records. Fixed rules, no AI. A reviewer accepts, rejects or changes the priority. Or:

```bash
python -m modules.triage.run data/synthetic_cases/case_a --out data/processed/case_a
```

How it works, its numbers and its limits: [docs/TRIAGE.md](docs/TRIAGE.md).

## Large live cases

A folder of several GB (chats, tables, e-mails, PDFs, photos, audio, video) is read in the background on this computer. Chats and tables
appear first, recordings as they finish, and a run that is paused or killed goes on where it stopped. Open the page **Large case**, or:

```bash
python -m modules.ingestion.large_case start CASE_ID /path/to/folder
```

Synthetic evidence only. How it works, what was measured and its limits: [docs/LARGE_CASES.md](docs/LARGE_CASES.md).

## Timeline, flags and review screen

Owner: Himanshu. Code: `modules/timeline/`, `modules/flags/`; screens in `ui/`. It merges a case's records into one timeline and
flags records that disagree. A flag is a question for a reviewer; it never says who is right.

### Run it

Python 3.11 or newer.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
streamlit run app.py --server.address localhost              # dashboard, cases, evidence, investigation, review, reports
python -m modules.flags.run data/synthetic_cases/case_a --out data/processed/case_a   # timeline.json + flags.json
python -m modules.flags.evaluate                             # correct, false alarms, missed
python -m modules.timeline.validate_events events.json       # check an events.json before running it
python -m pytest -q
```

### Measured results

> Our results: 21 correct flags, 0 false alarms, 4 missed.

Measured by `python -m modules.flags.evaluate` on the four SYNTHETIC cases in `data/synthetic_cases/`, with 25
planted conflicts: precision 1.00 (21/21), recall 0.84 (21/25), 0 of 11 traps wrongly flagged. The same team made
the rules and the cases, so this is not a blind test and not a general accuracy claim. Each miss and its cause:
`docs/evaluation.md`. The LLM check is off for this result; its accuracy has not been measured.

On 100 SYNTHETIC cases based on open scam data (`docs/data_loop_results.md`), the locked final test set (20 cases,
run once) gave 27 of 29 planted conflicts found, 0 false alarms, 13 of 13 traps passed (precision 1.00, recall 0.93).
The same team wrote those cases, their answer keys and the rules, so this is not a blind test either.

### Public demo

`SACHSAAR_DEMO=1 streamlit run app.py` runs the public version: the four synthetic cases load by themselves, every
page says "Demo with synthetic data", and uploads, new cases, deleting, status changes, live speech recognition and
the language model are off. It switches on by itself on Streamlit Community Cloud. Live cases run only on the
investigator's own computer, without `SACHSAAR_DEMO`, started with `--server.address localhost` so no other
computer can reach them (the sidebar shows "! Open to the network" otherwise). Measured locally in demo mode: peak memory 191 MB.

To publish it on Streamlit Community Cloud (in the browser, by someone with access to this repository):
1. Sign in at https://share.streamlit.io with GitHub and choose "Create app" → "Deploy a public app from GitHub".
2. Repository `pushpendra-0809/sachSaar`, branch `main`, main file `app.py`.
3. Under "Advanced settings", choose Python 3.12. No secrets are needed.
4. Deploy, then open the link in a private window and check the demo banner.

### Limitations

- Statements are found by patterns for English, Hindi and Hinglish; unusual wording is missed. Cities come from
  the list in `modules/flags/places.py`.
- The amount rule compares with the nearest debit, which may be another purchase.
- Dates are read day first unless the case notes say `"date_order": "MDY"`; a wrong order is noticed only when at
  least three sources have dates (case C shows this).
- In a normal case, recordings need a saved transcript in `data/synthetic_cases/transcripts/`. Large cases are transcribed on this computer.
- Himani's `events.json` (schema 1.0) is accepted, but it has no file name, line or row, original time text,
  sender, amount or UPI ID, and covers transcripts only, so most rules have nothing to compare until it does.
  The fields needed are in `docs/EVENT_FORMAT.md`.
- Confidence is a fixed points table, not a probability (`docs/SCORING.md`).
- The app keeps its cases, decisions and audit log in a local SQLite database under `data/processed/app/` (set `SACHSAAR_HOME` to move it). Load the four demo cases from Settings.
- The app's screens use the flags through `ui/services/engine.py`, which only rewrites each flag in the screens' shape: the four-part reason, and a band over the score (0.85 and above high, 0.65 and above medium, below that low).

### Docs

`docs/EVENT_FORMAT.md` (events the engine needs), `docs/FLAG_FORMAT.md` (what it writes),
`docs/SCORING.md` (how confidence is scored), `docs/evaluation.md` (latest measured result).

### Reused code

The reading, time, merge and rule logic comes from the team's earlier SachSaar prototype (started 17 December
2026), as are the four synthetic cases. Written on 22 December 2026: the flag format,
the confidence score, the LLM check, reading the team's `events.json` format, the evaluation script, the events
checker and the flags schema. The screens in `ui/` (dashboard, cases, evidence, investigation, source viewer,
review center, reports, settings) are the earlier prototype's, now fed by this engine.

## Project Status

Prototype under development. Official shared repository structure established; module implementations, finalized JSON schemas, and UI integration are pending.
