"""Configurable extraction provider interface for SachSaar (Ollama and Gemini).

All settings are read exclusively from environment variables:
  - SACHSAAR_LLM_PROVIDER: "ollama" (default) or "gemini"
  - SACHSAAR_OLLAMA_MODEL: default "llama3.2:3b" (supports Qwen/Llama tags)
  - SACHSAAR_OLLAMA_URL:   default "http://localhost:11434"
  - SACHSAAR_LLM_MODE:     "single" (default) or "cross_check"
  - SACHSAAR_OFFLINE:      "1"/"true"/"yes" blocks external Gemini calls

No packages are added beyond the Python standard library for Ollama access.
Gemini stays optional and lazy-imported through ``gemini_client.py``.
"""

from __future__ import annotations

import ipaddress
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Protocol, runtime_checkable

try:
    from .gemini_client import gemini_generate, get_gemini_model
except ImportError:
    from gemini_client import gemini_generate, get_gemini_model

DEFAULT_PROVIDER = "ollama"
DEFAULT_OLLAMA_MODEL = "llama3.2:3b"
DEFAULT_OLLAMA_URL = "http://localhost:11434"
DEFAULT_MODE = "single"
DEFAULT_MAX_PROMPT_CHARS = 24000


class ProviderError(RuntimeError):
    """Raised when an extraction provider cannot complete a request."""


class OfflineModeError(ProviderError):
    """Raised when an external provider or non-loopback host is requested in offline mode."""


class ExternalEvidenceBlockedError(ProviderError):
    """Raised when Gemini is called without explicit synthetic-evidence authorization."""


def _validate_ollama_url(url: str, *, offline: bool) -> str:
    """Validate Ollama URL scheme and enforce loopback-only access in offline mode."""
    cleaned = url.strip().rstrip("/")
    if not cleaned:
        raise ValueError("SACHSAAR_OLLAMA_URL must be a non-empty URL.")

    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError(
            f"Invalid SACHSAAR_OLLAMA_URL '{cleaned}': expected http(s)://host[:port]."
        )

    if offline:
        host = parsed.hostname.strip().lower()
        is_loopback = host == "localhost"
        if not is_loopback:
            try:
                is_loopback = ipaddress.ip_address(host).is_loopback
            except ValueError:
                is_loopback = False
        if not is_loopback:
            raise OfflineModeError(
                f"Non-loopback Ollama host '{parsed.hostname}' is blocked while SACHSAAR_OFFLINE is enabled."
            )

    return cleaned


@runtime_checkable
class ExtractionProvider(Protocol):
    """Common interface implemented by local Ollama and Gemini extractors."""

    provider_name: str
    model_name: str

    def generate(self, prompt: str) -> str:
        """Send a bounded prompt and return raw JSON text."""
        ...


def is_offline_mode() -> bool:
    """Return True when SACHSAAR_OFFLINE disables external network calls."""
    return os.environ.get("SACHSAAR_OFFLINE", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def get_llm_mode(mode: str | None = None) -> str:
    """Resolve extraction mode: 'single' or 'cross_check'."""
    raw = os.environ.get("SACHSAAR_LLM_MODE", DEFAULT_MODE) if mode is None else mode
    resolved = raw.strip().lower()
    if resolved not in {"single", "cross_check"}:
        raise ValueError(
            f"Invalid SACHSAAR_LLM_MODE '{resolved}': expected 'single' or 'cross_check'."
        )
    return resolved


def is_ollama_available(
    base_url: str | None = None,
    model_name: str | None = None,
    timeout_s: float = 2.0,
) -> bool:
    """Check whether a local Ollama server (and optionally model) is reachable."""
    url = (base_url or os.environ.get("SACHSAAR_OLLAMA_URL", DEFAULT_OLLAMA_URL)).rstrip("/")
    req = urllib.request.Request(f"{url}/api/tags", method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
        return False

    if not model_name:
        return True
    models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(models, list):
        return False
    target = model_name.strip()
    return any(
        isinstance(m, dict) and str(m.get("name", "")).strip() in {target, f"{target}:latest"}
        for m in models
    )


class OllamaProvider:
    """Local Ollama extraction provider (supports Llama, Qwen, and other local models)."""

    provider_name = "ollama"

    def __init__(
        self,
        model_name: str | None = None,
        base_url: str | None = None,
        timeout_s: float = 120.0,
        max_prompt_chars: int = DEFAULT_MAX_PROMPT_CHARS,
    ) -> None:
        self.model_name = (
            os.environ.get("SACHSAAR_OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL)
            if model_name is None
            else model_name
        ).strip()
        if not self.model_name:
            raise ValueError("SACHSAAR_OLLAMA_MODEL must be a non-empty string.")
        raw_url = (
            os.environ.get("SACHSAAR_OLLAMA_URL", DEFAULT_OLLAMA_URL)
            if base_url is None
            else base_url
        )
        self.base_url = _validate_ollama_url(raw_url, offline=is_offline_mode())
        self.timeout_s = timeout_s
        self.max_prompt_chars = max_prompt_chars

    def generate(self, prompt: str) -> str:
        _validate_ollama_url(self.base_url, offline=is_offline_mode())
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("Prompt must be a non-empty string.")
        if len(prompt) > self.max_prompt_chars:
            raise ValueError(
                f"Prompt length ({len(prompt)}) exceeds bounded limit ({self.max_prompt_chars})."
            )

        body = json.dumps(
            {
                "model": self.model_name,
                "prompt": prompt,
                "stream": False,
                "format": "json",
                "options": {"temperature": 0},
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            f"{self.base_url}/api/generate",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                raw_body = response.read().decode("utf-8")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ProviderError(
                f"Ollama request failed for model '{self.model_name}' at {self.base_url}: {exc}"
            ) from exc

        try:
            parsed = json.loads(raw_body)
        except json.JSONDecodeError as exc:
            raise ProviderError("Ollama returned invalid JSON envelope.") from exc

        text = parsed.get("response") if isinstance(parsed, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise ProviderError("Ollama returned an empty response.")
        return text.strip()


class GeminiProvider:
    """Wrapper around existing Gemini extraction client (optional, external API).

    Callers must pass ``allow_external_synthetic=True`` explicitly to confirm
    the payload contains synthetic-only data before any external request is made.
    """

    provider_name = "gemini"

    def __init__(
        self,
        model_name: str | None = None,
        *,
        allow_external_synthetic: bool = False,
    ) -> None:
        self._explicit_model = model_name
        self.allow_external_synthetic = bool(allow_external_synthetic)
        self.model_name = (
            model_name.strip()
            if isinstance(model_name, str) and model_name.strip()
            else os.environ.get("GEMINI_MODEL", "").strip()
        )

    def generate(self, prompt: str) -> str:
        if is_offline_mode():
            raise OfflineModeError(
                "External Gemini provider is blocked while SACHSAAR_OFFLINE is enabled."
            )
        if not self.allow_external_synthetic:
            raise ExternalEvidenceBlockedError(
                "Gemini request blocked: explicit allow_external_synthetic=True "
                "authorization is required before transmitting evidence externally."
            )
        resolved_model = get_gemini_model(self._explicit_model)
        self.model_name = resolved_model
        return gemini_generate(prompt, model=resolved_model)


def get_extraction_provider(
    provider_name: str | None = None,
    *,
    model: str | None = None,
    ollama_url: str | None = None,
    allow_external_synthetic: bool = False,
) -> ExtractionProvider:
    """Instantiate an extraction provider from explicit args or env vars."""
    selected = (
        os.environ.get("SACHSAAR_LLM_PROVIDER", DEFAULT_PROVIDER)
        if provider_name is None
        else provider_name
    ).strip().lower()

    if selected == "ollama":
        return OllamaProvider(model_name=model, base_url=ollama_url)
    if selected == "gemini":
        return GeminiProvider(
            model_name=model,
            allow_external_synthetic=allow_external_synthetic,
        )
    raise ValueError(
        f"Unsupported SACHSAAR_LLM_PROVIDER '{selected}': expected 'ollama' or 'gemini'."
    )
