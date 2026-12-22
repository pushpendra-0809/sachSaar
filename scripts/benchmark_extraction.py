"""Benchmark configured extraction providers sequentially on synthetic data.

Does not download models and never fabricates metrics. Unavailable live
providers are reported as ``skipped``.

Local Ollama setup (run manually only if you want local inference):
    ollama pull llama3.2:3b
    ollama pull qwen2.5:3b
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from modules.extraction.event_extraction import extract_segments, load_transcripts
from modules.extraction.multi_model import extract_events_with_provider
from modules.extraction.providers import (
    DEFAULT_OLLAMA_MODEL,
    DEFAULT_OLLAMA_URL,
    GeminiProvider,
    OllamaProvider,
    is_offline_mode,
    is_ollama_available,
)

SAMPLE_TRANSCRIPT = REPO_ROOT / "data" / "synthetic_cases" / "sample_transcript.json"


def _benchmark_provider(provider, transcript_data: dict, item_count: int) -> dict[str, str]:
    t0 = time.perf_counter()
    try:
        result = extract_events_with_provider(transcript_data, provider)
    except Exception as exc:
        return {
            "provider": provider.provider_name,
            "model": provider.model_name or "(unset)",
            "status": f"error: {exc.__class__.__name__}",
            "processed": "0",
            "accuracy": "n/a",
            "sec_per_item": "n/a",
        }
    elapsed = time.perf_counter() - t0
    sec_per_item = elapsed / item_count if item_count else 0.0
    return {
        "provider": provider.provider_name,
        "model": provider.model_name,
        "status": f"ok ({len(result.document.events)} events, {len(result.dropped)} dropped)",
        "processed": str(item_count),
        "accuracy": "n/a (no ground-truth labels for sample_transcript.json)",
        "sec_per_item": f"{sec_per_item:.3f}",
    }


def main() -> None:
    transcript_data = load_transcripts(SAMPLE_TRANSCRIPT)
    item_count = len(extract_segments(transcript_data))
    rows: list[dict[str, str]] = []

    ollama_model = os.environ.get("SACHSAAR_OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL).strip()
    ollama_url = os.environ.get("SACHSAAR_OLLAMA_URL", DEFAULT_OLLAMA_URL).strip()
    if is_ollama_available(ollama_url, ollama_model):
        rows.append(
            _benchmark_provider(
                OllamaProvider(model_name=ollama_model, base_url=ollama_url),
                transcript_data,
                item_count,
            )
        )
    else:
        rows.append(
            {
                "provider": "ollama",
                "model": ollama_model,
                "status": "skipped (Ollama server or model unavailable)",
                "processed": "0",
                "accuracy": "n/a",
                "sec_per_item": "n/a",
            }
        )

    gemini_key_set = bool(os.environ.get("GEMINI_API_KEY", "").strip())
    gemini_model = os.environ.get("GEMINI_MODEL", "").strip()
    if is_offline_mode():
        rows.append(
            {
                "provider": "gemini",
                "model": gemini_model or "(unset)",
                "status": "skipped (SACHSAAR_OFFLINE enabled)",
                "processed": "0",
                "accuracy": "n/a",
                "sec_per_item": "n/a",
            }
        )
    elif gemini_key_set and gemini_model:
        rows.append(
            _benchmark_provider(
                GeminiProvider(model_name=gemini_model, allow_external_synthetic=True),
                transcript_data,
                item_count,
            )
        )
    else:
        rows.append(
            {
                "provider": "gemini",
                "model": gemini_model or "(unset)",
                "status": "skipped (GEMINI_API_KEY or GEMINI_MODEL not set)",
                "processed": "0",
                "accuracy": "n/a",
                "sec_per_item": "n/a",
            }
        )

    print("| Provider | Model | Status | Processed | Accuracy | Seconds/Item |")
    print("|---|---|---|---:|---|---:|")
    for r in rows:
        print(
            f"| {r['provider']} | {r['model']} | {r['status']} | "
            f"{r['processed']} | {r['accuracy']} | {r['sec_per_item']} |"
        )


if __name__ == "__main__":
    main()
