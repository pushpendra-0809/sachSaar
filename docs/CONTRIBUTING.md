# Contributing to SachSaar

All team members must follow these repository conventions to keep modules easy to integrate and maintain.

## 1. Repository Structure

Follow the official shared folder structure documented in the root `README.md`:

- Place module code inside your assigned directory under `modules/` (`ingestion/`, `transcription/`, `extraction/`, `timeline/`, `flags/`).
- Place synthetic case fixtures in `data/synthetic_cases/` and tests in `tests/`.
- Place Streamlit review interface components in `ui/`.
- Do not delete, overwrite, rename, or move existing module files owned by another member without approval.
- Keep empty directories tracked with `.gitkeep` only when they have no other files yet.

## 2. Branching & Pull Request Workflow

- Always work on your own feature branch created from an up-to-date `main` branch (for example: `feat/transcription-whisper`, `feat/timeline-engine`).
- **Do not push module development commits directly to `main`.**
- Keep each branch focused on your assigned module or task.
- Open a pull request into `main` for review and integration coordination with Pushpendra.
- Do not merge changes that break other modules or alter shared interfaces unexpectedly.

## 3. Shared JSON Contracts & Schema Changes

Modules communicate through three shared JSON contracts:

- `transcripts.json` (`schemas/transcripts.schema.json`)
- `events.json` (`schemas/events.schema.json`)
- `flags.json` (`schemas/flags.schema.json`)

Rules for contracts:

- Currently, the files in `schemas/` are **initial placeholders** and are not yet finalized.
- Do not invent, rename, remove, or modify contract fields unilaterally.
- **Coordinate with Pushpendra and all affected module owners before proposing or changing any schema.**
- Preserve backward compatibility whenever possible, and update dependent modules/tests in lockstep after a schema change is approved.

## 4. Mandatory Project Rules

Every contribution must strictly comply with all six project rules:

1. **Synthetic evidence only.** Never commit or process real case evidence.
2. **Never send real personal information, credentials, or case records to external AI services.**
3. **Preserve original evidence and SHA-256 provenance.** Original files must remain unmodified, and provenance hashes must be maintained end-to-end.
4. **Every event and flag must have a verifiable source pointer.**
5. **All AI-generated findings require human review.** Do not present automated flags or extractions as verified facts without review controls.
6. **Never fabricate metrics or test results.** Only report measured outputs from actual runs.

## 5. Secrets & Environment Hygiene

- Never commit API keys, tokens, credentials, or local `.env` files to the repository.
- Confirm any new dependencies with the team before adding them to `requirements.txt`.
