"""Provenance-preserving evidence ingestion pipeline for SachSaar.

Downstream modules must treat files stored in ``data/originals/`` as strictly
read-only and use persisted metadata records in ``data/metadata/`` to resolve
``evidence_id``, ``sha256``, and canonical ``storage_path`` mappings.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

from .hashing import DEFAULT_CHUNK_SIZE, HashMismatchError, compute_sha256, verify_sha256
from .metadata import (
    DEFAULT_METADATA_DIR,
    REPO_ROOT,
    EvidenceMetadata,
    build_evidence_metadata,
    metadata_path_for_id,
    validate_evidence_id,
    write_metadata_json,
)
from .validators import DEFAULT_ALLOWED_EXTENSIONS, validate_evidence_file

DEFAULT_ORIGINALS_DIR = Path("data/originals")
DEFAULT_PROCESSED_DIR = Path("data/processed")


class IngestionError(RuntimeError):
    """Raised when ingestion configuration or storage invariants fail."""


class DuplicateEvidenceError(FileExistsError):
    """Raised when ingesting a file would overwrite or duplicate existing evidence."""


def _find_existing_by_hash(
    originals_dir: Path,
    target_sha256: str,
    chunk_size: int,
    size: int | None = None,
) -> Path | None:
    """Return an existing file in ``originals_dir`` matching ``target_sha256``.

    With ``size``, files of another size are not read: they cannot match.
    """
    for entry in sorted(originals_dir.iterdir()):
        if not entry.is_file() or entry.name == ".gitkeep":
            continue
        if size is not None and entry.stat().st_size != size:
            continue
        if compute_sha256(entry, chunk_size=chunk_size) == target_sha256:
            return entry
    return None


def _copy_file_exclusive(
    source_path: Path,
    destination_path: Path,
    chunk_size: int,
) -> None:
    """Copy ``source_path`` bytes to ``destination_path`` without overwriting."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(destination_path, flags, 0o644)
    except FileExistsError as exc:
        raise DuplicateEvidenceError(
            f"Refusing to overwrite existing evidence file: {destination_path}"
        ) from exc

    try:
        with os.fdopen(fd, "wb") as dst, source_path.open("rb") as src:
            for chunk in iter(lambda: src.read(chunk_size), b""):
                dst.write(chunk)
    except Exception:
        if destination_path.exists():
            destination_path.unlink()
        raise


def ingest_evidence(
    source_path: str | Path,
    originals_dir: str | Path = DEFAULT_ORIGINALS_DIR,
    processed_dir: str | Path | None = DEFAULT_PROCESSED_DIR,
    metadata_dir: str | Path = DEFAULT_METADATA_DIR,
    allowed_extensions: Iterable[str] = DEFAULT_ALLOWED_EXTENSIONS,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    reject_duplicate_content: bool = True,
    evidence_id: str | None = None,
    repo_root: str | Path = REPO_ROOT,
) -> EvidenceMetadata:
    """Validate, hash, preserve, verify, and record metadata for an evidence file.

    Original evidence is copied exclusively into ``originals_dir`` without
    modifying file contents. Downstream modules must treat ``originals_dir`` as
    read-only. ``processed_dir`` and ``metadata_dir`` are kept strictly
    separate from ``originals_dir``.

    Metadata is atomically persisted to ``<metadata_dir>/<evidence_id>.json``
    before returning. If verification or metadata persistence fails, the newly
    copied file is removed so no unindexed or corrupted artifact remains.
    """
    if evidence_id is not None:
        evidence_id = validate_evidence_id(evidence_id)

    source = validate_evidence_file(source_path, allowed_extensions=allowed_extensions)

    originals_path = Path(originals_dir)
    originals_path.mkdir(parents=True, exist_ok=True)
    originals_resolved = originals_path.resolve()

    if processed_dir is not None:
        processed_path = Path(processed_dir)
        processed_path.mkdir(parents=True, exist_ok=True)
        if originals_resolved == processed_path.resolve():
            raise IngestionError(
                "originals_dir and processed_dir must be separate directories."
            )

    metadata_path = Path(metadata_dir)
    metadata_path.mkdir(parents=True, exist_ok=True)
    if originals_resolved == metadata_path.resolve():
        raise IngestionError(
            "metadata_dir must be separate from originals_dir."
        )

    source_sha256 = compute_sha256(source, chunk_size=chunk_size)
    destination = originals_path / source.name

    if destination.exists():
        raise DuplicateEvidenceError(
            f"Refusing to overwrite existing evidence file: {destination}"
        )

    if reject_duplicate_content:
        existing_match = _find_existing_by_hash(
            originals_path,
            source_sha256,
            chunk_size=chunk_size,
            size=source.stat().st_size,
        )
        if existing_match is not None:
            raise DuplicateEvidenceError(
                f"Duplicate evidence content detected (SHA-256: {source_sha256}). "
                f"Already stored at: {existing_match}"
            )

    _copy_file_exclusive(source, destination, chunk_size=chunk_size)

    try:
        verified_sha256 = verify_sha256(
            destination,
            source_sha256,
            chunk_size=chunk_size,
        )
        metadata = build_evidence_metadata(
            original_filename=source.name,
            storage_path=destination,
            file_size_bytes=destination.stat().st_size,
            sha256=verified_sha256,
            evidence_id=evidence_id,
            repo_root=repo_root,
        )
        write_metadata_json(
            metadata,
            metadata_path_for_id(metadata.evidence_id, metadata_dir=metadata_path),
            overwrite=False,
        )
    except (HashMismatchError, Exception):
        if destination.exists():
            destination.unlink()
        raise

    return metadata
