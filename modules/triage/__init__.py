"""Triage: which finding should a person check first, and why. It adds to the pipeline and changes nothing in it.

    from modules.triage import run_triage
    result = run_triage(context)          # context comes from modules/triage/adapter.py

Observer: what do the records show? Driver: what should be checked next? A person decides. No AI is used.
"""
from modules.triage.llm import (
    DEFAULT_LLM_TIMEOUT_S,
    MAX_LLM_CALLS_PER_CASE,
    DriverLLMInterface,
    LLMBudget,
    LLMBudgetExhaustedError,
    ObserverLLMInterface,
    OllamaDriverAdapter,
    OllamaObserverAdapter,
    create_local_ollama_adapters,
    is_benign_remote_access_context,
)
from modules.triage.models import CaseContext, TriageResult
from modules.triage.orchestrator import run_triage
from modules.triage.storage import load_verified_artifacts

__all__ = [
    "DEFAULT_LLM_TIMEOUT_S",
    "MAX_LLM_CALLS_PER_CASE",
    "CaseContext",
    "DriverLLMInterface",
    "LLMBudget",
    "LLMBudgetExhaustedError",
    "ObserverLLMInterface",
    "OllamaDriverAdapter",
    "OllamaObserverAdapter",
    "TriageResult",
    "create_local_ollama_adapters",
    "is_benign_remote_access_context",
    "load_verified_artifacts",
    "run_triage",
]
