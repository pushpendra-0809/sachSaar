"""Triage: which finding should a person check first, and why. It adds to the pipeline and changes nothing in it.

    from modules.triage import run_triage
    result = run_triage(context)          # context comes from modules/triage/adapter.py

Observer: what do the records show? Driver: what should be checked next? A person decides. No AI is used.
"""
from modules.triage.models import CaseContext, TriageResult
from modules.triage.orchestrator import run_triage

__all__ = ["CaseContext", "TriageResult", "run_triage"]
