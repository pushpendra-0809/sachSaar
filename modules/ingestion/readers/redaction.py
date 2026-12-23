"""PII redaction helpers for diagnostic logs, run logs, and error messages.

Original evidence records kept for investigator review are NEVER altered; only
diagnostic/log strings pass through ``redact_pii`` so sensitive identifiers do
not leak into console logs or troubleshooting output.
"""
from __future__ import annotations

import re

_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
_UPI = re.compile(r"\b[\w.-]{2,}@(?:ok)?[a-z]{2,}\b(?!\.\w)", re.I)
_IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_LONG_DIGITS = re.compile(r"(?<!\w)(?:\+?\d[\d\s-]{8,18}\d)(?!\w)")
_AADHAAR = re.compile(r"\b\d{4}\s\d{4}\s\d{4}\b")
_PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")


def redact_pii(text: str) -> str:
    """Replace phone numbers, emails, UPI IDs, IPv4, PAN and long numeric IDs in log text."""
    if not text:
        return ""
    out = _EMAIL.sub("<REDACTED_EMAIL>", text)
    out = _UPI.sub("<REDACTED_UPI>", out)
    out = _AADHAAR.sub("<REDACTED_ID>", out)
    out = _PAN.sub("<REDACTED_PAN>", out)
    out = _IPV4.sub("<REDACTED_IP>", out)
    out = _LONG_DIGITS.sub("<REDACTED_NUM>", out)
    return out
