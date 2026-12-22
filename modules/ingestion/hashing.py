"""Streaming SHA-256 hashing and verification utilities for evidence files."""

from __future__ import annotations

import hashlib
import hmac
from pathlib import Path

DEFAULT_CHUNK_SIZE = 65536


class HashMismatchError(ValueError):
    """Raised when a file's SHA-256 digest does not match the expected value."""


def compute_sha256(
    file_path: str | Path,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> str:
    """Compute the lowercase hex SHA-256 digest of a file using streaming reads."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be a positive integer.")

    path = Path(file_path)
    digest = hashlib.sha256()

    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)

    return digest.hexdigest()


def verify_sha256(
    file_path: str | Path,
    expected_sha256: str,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> str:
    """Recompute and verify a file's SHA-256 digest against an expected value.

    Returns the verified lowercase hex digest.
    Raises ``HashMismatchError`` if the digests do not match.
    """
    normalized_expected = expected_sha256.strip().lower()
    actual = compute_sha256(file_path, chunk_size=chunk_size)

    if not hmac.compare_digest(actual, normalized_expected):
        raise HashMismatchError(
            f"SHA-256 mismatch for {file_path}: "
            f"expected {normalized_expected}, got {actual}"
        )

    return actual
