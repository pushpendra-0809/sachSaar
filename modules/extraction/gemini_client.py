# gemini_client.py

"""Google Gemini API client for SachSaar synthetic event extraction."""

import os
from typing import Any

try:
    from .event_models import EventsDocument
except ImportError:
    from event_models import EventsDocument


API_KEY_ENV_VAR = "GEMINI_API_KEY"
MODEL_ENV_VAR = "GEMINI_MODEL"


class GeminiAPIError(RuntimeError):
    """Raised when a Gemini API call fails."""


def _sanitize_error_message(message: str, api_key: str) -> str:
    """Remove any accidental API key occurrence from error messages."""
    if api_key and api_key in message:
        return message.replace(api_key, "[REDACTED]")
    return message


def get_gemini_api_key() -> str:
    """Read the Gemini API key from GEMINI_API_KEY without exposing it."""
    api_key = os.environ.get(API_KEY_ENV_VAR, "").strip()
    if not api_key:
        raise ValueError(
            f"{API_KEY_ENV_VAR} environment variable is not set."
        )
    return api_key


def get_gemini_model(model: str | None = None) -> str:
    """Resolve the Gemini model name from argument or GEMINI_MODEL."""
    raw_model = os.environ.get(MODEL_ENV_VAR, "") if model is None else model
    if not isinstance(raw_model, str):
        raise ValueError(f"{MODEL_ENV_VAR} must be a non-empty string.")

    resolved = raw_model.strip()
    if not resolved:
        raise ValueError(
            f"{MODEL_ENV_VAR} environment variable is not set. "
            "Configure a model name explicitly (no finalized default is set)."
        )

    if any(ch.isspace() for ch in resolved):
        raise ValueError(
            f"Invalid {MODEL_ENV_VAR} configuration: model name must not contain whitespace."
        )

    return resolved


def _import_genai() -> tuple[Any, Any]:
    """Import the official google-genai SDK lazily."""
    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        raise RuntimeError(
            "The 'google-genai' package is required for Gemini API calls. "
            "Install it with: pip install google-genai"
        ) from exc

    return genai, types


def _classify_api_error(exc: Exception, api_key: str, model_name: str) -> GeminiAPIError:
    """Convert SDK/network errors into safe, actionable GeminiAPIError instances."""
    safe_detail = _sanitize_error_message(str(exc), api_key)
    lowered = safe_detail.lower()
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)

    if isinstance(exc, (ConnectionError, TimeoutError, OSError)):
        return GeminiAPIError(
            f"Gemini network failure while calling model '{model_name}': {safe_detail}"
        )

    if code in (401, 403) or "api key" in lowered or "permission denied" in lowered or "unauthenticated" in lowered:
        return GeminiAPIError(
            f"Gemini authentication failed for model '{model_name}': {safe_detail}"
        )

    if code == 429 or "rate limit" in lowered or "quota" in lowered or "resource_exhausted" in lowered:
        return GeminiAPIError(
            f"Gemini rate limit or quota exceeded for model '{model_name}': {safe_detail}"
        )

    if code == 404 or ("model" in lowered and ("not found" in lowered or "invalid" in lowered)):
        return GeminiAPIError(
            f"Invalid Gemini model configuration '{model_name}': {safe_detail}"
        )

    return GeminiAPIError(
        f"Gemini API request failed for model '{model_name}': {safe_detail}"
    )


def gemini_generate(prompt: str, *, model: str | None = None) -> str:
    """
    Send a prompt containing synthetic transcript data to Gemini and return JSON text.

    Reads credentials from GEMINI_API_KEY and model name from GEMINI_MODEL
    (unless explicitly passed via ``model``). Never logs or exposes API keys.
    """
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("Prompt must be a non-empty string.")

    api_key = get_gemini_api_key()
    model_name = get_gemini_model(model)
    genai, types = _import_genai()

    client = genai.Client(api_key=api_key)
    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_json_schema=EventsDocument.model_json_schema(),
    )

    try:
        response = client.models.generate_content(
            model=model_name,
            contents=prompt,
            config=config,
        )
    except Exception as exc:
        raise _classify_api_error(exc, api_key, model_name) from None

    text = getattr(response, "text", None)
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Gemini returned an empty response.")

    return text.strip()
