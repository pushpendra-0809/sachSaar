"""Claim extraction entry point: regex always available, LLM optional with fallback."""
from __future__ import annotations

from ui.config import Settings
from ui.contracts.schemas import Event
from ui.extraction.llm_extractor import LlmUnavailable, llm_claims
from ui.extraction.regex_extractor import regex_claims
from ui.extraction.unified import should_use_unified_backend, unified_claims


def claim_sources(events: list[Event]) -> list[Event]:
    return [
        e for e in events
        if (e.source_kind == "chat" and e.type == "message")
        or e.source_kind == "audio"
        or (e.source_kind in ("text", "docx", "pdf") and e.type in ("text_line", "document_paragraph", "document_line"))
    ]


def extract_claims(events: list[Event], mode: str, settings: Settings, log: list[str]) -> str:
    """Fill ev.claims in place. Returns the extractor actually used ("regex", "llm", or "unified")."""
    targets = claim_sources(events)
    if should_use_unified_backend(mode):
        try:
            found, _ = unified_claims(targets, log=log)
        except Exception as err:
            log.append(f"Unified extraction unavailable ({err.__class__.__name__}: {err}); fell back to the regex extractor")
        else:
            for e in targets:
                claims = list(found.get(e.event_id, []))
                seen = {(c.kind, c.value) for c in claims}
                for rc in regex_claims(e):
                    if rc.kind in {"upi_id", "otp_shared"} and (rc.kind, rc.value) not in seen:
                        claims.append(rc)
                        seen.add((rc.kind, rc.value))
                e.claims = claims
            return "unified"
    if mode == "llm":
        try:
            found = llm_claims(targets, settings, log)
        except LlmUnavailable as err:
            log.append(f"LLM extraction unavailable ({err}); fell back to the regex extractor")
        else:
            for e in targets:
                claims = list(found.get(e.event_id, []))
                seen = {(c.kind, c.value) for c in claims}
                # Backstop exact structured tokens (UPI IDs, OTP codes) that small local LLMs often omit.
                for rc in regex_claims(e):
                    if rc.kind in {"upi_id", "otp_shared"} and (rc.kind, rc.value) not in seen:
                        claims.append(rc)
                        seen.add((rc.kind, rc.value))
                e.claims = claims
            return "llm"
    for e in targets:
        e.claims = regex_claims(e)
    return "regex"
