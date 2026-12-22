"""Public demo mode: synthetic cases only. No uploads, no new or deleted cases, no live speech recognition or LLM.

On, when SACHSAAR_DEMO is 1/true/yes, or when the app runs from Streamlit Community Cloud's checkout folder and
SACHSAAR_DEMO does not say otherwise. Live cases run only on the investigator's own computer.
"""
from __future__ import annotations

import os
from pathlib import Path

CLOUD_CHECKOUT = Path("/mount/src")  # where Streamlit Community Cloud places the repository
BANNER = ("Demo with synthetic data. Every case here is invented; uploads are turned off. "
          "Live cases run only on the investigator's own computer.")


def is_demo() -> bool:
    flag = os.getenv("SACHSAAR_DEMO", "").strip().lower()
    if flag in ("1", "true", "yes"):
        return True
    if flag in ("0", "false", "no"):
        return False
    return Path(__file__).resolve().is_relative_to(CLOUD_CHECKOUT)


def lock_down_settings() -> None:
    """Before settings are read: enforce offline mode, disable live ASR, and clear all LLM/Gemini env vars."""
    os.environ["SACHSAAR_OFFLINE"] = "true"
    os.environ["SACHSAAR_ASR_LIVE"] = "false"
    for key in (
        "GEMINI_API_KEY",
        "GEMINI_MODEL",
        "SACHSAAR_LLM_API_KEY",
        "SACHSAAR_LLM_BASE_URL",
        "SACHSAAR_LLM_MODEL",
        "SACHSAAR_LLM_PROVIDER",
        "SACHSAAR_OLLAMA_URL",
        "SACHSAAR_OLLAMA_MODEL",
    ):
        os.environ.pop(key, None)
