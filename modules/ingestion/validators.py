"""Input validation utilities for SachSaar evidence ingestion."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

DEFAULT_ALLOWED_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".wav",
        ".mp3",
        ".m4a",
        ".flac",
        ".ogg",
        ".txt",
        ".log",
        ".pdf",
        ".docx",
        ".xml",
        ".sql",
        ".sqlite",
        ".sqlite3",
        ".db",
        ".zip",
        ".json",
        ".csv",
        ".xlsx",
        ".xls",
        ".eml",
        ".png",
        ".jpg",
        ".jpeg",
    }
)


class IngestionValidationError(ValueError):
    """Raised when a candidate evidence file fails pre-ingestion validation."""


def _normalize_extensions(allowed_extensions: Iterable[str]) -> frozenset[str]:
    normalized: set[str] = set()
    for ext in allowed_extensions:
        cleaned = ext.strip().lower()
        if not cleaned:
            continue
        if not cleaned.startswith("."):
            cleaned = f".{cleaned}"
        normalized.add(cleaned)
    return frozenset(normalized)


def validate_evidence_file(
    file_path: str | Path,
    allowed_extensions: Iterable[str] = DEFAULT_ALLOWED_EXTENSIONS,
) -> Path:
    """Validate that a candidate evidence file exists, is readable, non-empty,
    and uses an allowed file extension.

    Returns the resolved ``Path`` when validation succeeds.
    Raises ``IngestionValidationError`` on any validation failure.
    """
    path = Path(file_path).expanduser()

    if not path.exists():
        raise IngestionValidationError(f"Evidence file does not exist: {path}")

    if not path.is_file():
        raise IngestionValidationError(f"Evidence path is not a regular file: {path}")

    allowed = _normalize_extensions(allowed_extensions)
    extension = path.suffix.lower()
    if extension not in allowed:
        raise IngestionValidationError(
            f"Unsupported file extension '{extension or '<none>'}' for {path.name}. "
            f"Allowed extensions: {', '.join(sorted(allowed))}"
        )

    try:
        file_size = path.stat().st_size
    except OSError as exc:
        raise IngestionValidationError(
            f"Unable to inspect evidence file '{path}': {exc}"
        ) from exc

    if file_size <= 0:
        raise IngestionValidationError(f"Evidence file is empty (0 bytes): {path}")

    try:
        with path.open("rb") as handle:
            handle.read(1)
    except OSError as exc:
        raise IngestionValidationError(
            f"Evidence file is not readable '{path}': {exc}"
        ) from exc

    return path.resolve()
