# SachSaar

**Evidence Intelligence & Contradiction Detection System**

SachSaar is a prototype designed to organise synthetic digital evidence, extract key events, build a unified timeline, and identify potential contradictions for human review.

## Core Features

- Hindi/Hinglish audio transcription
- Structured event extraction
- Unified evidence timeline
- Contradiction and anomaly detection
- Source-linked findings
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

## Project Structure

Project modules are maintained independently and integrated through shared JSON contracts.

- `transcripts.json`
- `events.json`
- `flags.json`

## Team

| Member | Responsibility |
|---|---|
| Pushpendra | Integration, repository, pipeline and pitch |
| Priyanshu | Hindi/Hinglish transcription |
| Himanshu | Timeline and contradiction engine |
| Himani | Event extraction and LLM prompts |
| Prakshal | Synthetic data and testing |
| Priyanshi | Review UI and source viewer |

## Data & Integrity Policy

- Synthetic evidence only.
- Original evidence must remain unchanged.
- Preserve SHA-256 provenance.
- Every event and flag must have a verifiable source pointer.
- AI-generated findings require human review.

## Project Status

Prototype under development.
