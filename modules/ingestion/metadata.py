"""Ingestion metadata generation, atomic persistence, and lookup utilities.

Note: This metadata structure tracks per-file ingestion provenance only.
It is separate from the shared transcripts.json, events.json, and flags.json
schemas, which remain unfinalized placeholders.

Downstream modules must treat original evidence files under ``data/originals/``
as strictly read-only and resolve them via the persisted metadata records in
``data/metadata/``.
"""

from __future__ import annotations

import errno
import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_METADATA_DIR = Path("data/metadata")
EVIDENCE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}\Z")


@dataclass(frozen=True)
class EvidenceMetadata:
    """Immutable metadata record for an ingested evidence file."""

    evidence_id: str
    original_filename: str
    file_type: str
    file_size_bytes: int
    sha256: str
    ingestion_timestamp: str
    storage_path: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize metadata to a JSON-compatible dictionary."""
        return asdict(self)


def validate_evidence_id(evidence_id: str) -> str:
    """Validate a caller-supplied or generated ``evidence_id``.

    Allowed characters are ASCII letters (A-Z, a-z), digits (0-9),
    underscores (``_``), and hyphens (``-``), with length between 1 and 64
    characters. Raises ``ValueError`` for invalid inputs.
    """
    if not isinstance(evidence_id, str):
        raise ValueError("evidence_id must be a string.")
    if not EVIDENCE_ID_PATTERN.fullmatch(evidence_id):
        raise ValueError(
            "Invalid evidence_id: must be 1-64 characters containing only "
            "letters (A-Z, a-z), digits (0-9), underscores (_), and hyphens (-)."
        )
    return evidence_id


def generate_evidence_id() -> str:
    """Generate a unique identifier for an ingested evidence item."""
    return f"EV-{uuid4().hex[:12].upper()}"


def to_canonical_storage_path(
    storage_path: str | Path,
    *,
    repo_root: str | Path = REPO_ROOT,
) -> str:
    """Convert an evidence storage path into a repository-relative POSIX path.

    Relative paths are anchored to ``repo_root`` (not the current working
    directory). Absolute paths are resolved directly. Raises ``ValueError``
    if the resulting path lies outside ``repo_root``.
    """
    path = Path(storage_path)
    root = Path(repo_root).resolve()
    resolved = path.resolve() if path.is_absolute() else (root / path).resolve()

    try:
        return resolved.relative_to(root).as_posix()
    except ValueError as exc:
        raise ValueError(
            f"Storage path '{storage_path}' resolves outside repository root '{root}'."
        ) from exc


def build_evidence_metadata(
    *,
    original_filename: str,
    storage_path: str | Path,
    file_size_bytes: int,
    sha256: str,
    evidence_id: str | None = None,
    ingestion_timestamp: str | None = None,
    repo_root: str | Path = REPO_ROOT,
) -> EvidenceMetadata:
    """Construct an ``EvidenceMetadata`` record for an ingested file."""
    file_type = Path(original_filename).suffix.lower().lstrip(".")
    timestamp = ingestion_timestamp or datetime.now(timezone.utc).isoformat()
    canonical_path = to_canonical_storage_path(storage_path, repo_root=repo_root)

    resolved_id = (
        validate_evidence_id(evidence_id)
        if evidence_id is not None
        else generate_evidence_id()
    )

    return EvidenceMetadata(
        evidence_id=resolved_id,
        original_filename=original_filename,
        file_type=file_type,
        file_size_bytes=file_size_bytes,
        sha256=sha256.lower(),
        ingestion_timestamp=timestamp,
        storage_path=canonical_path,
    )


def metadata_path_for_id(
    evidence_id: str,
    metadata_dir: str | Path = DEFAULT_METADATA_DIR,
) -> Path:
    """Return the canonical JSON metadata file path for ``evidence_id``.

    Validates ``evidence_id`` before constructing the path and verifies the
    resolved path remains inside ``metadata_dir``.
    """
    validated_id = validate_evidence_id(evidence_id)
    base_dir = Path(metadata_dir)
    candidate = base_dir / f"{validated_id}.json"

    try:
        candidate.resolve().relative_to(base_dir.resolve())
    except ValueError as exc:
        raise ValueError(
            f"Metadata path for evidence_id '{validated_id}' escapes metadata_dir '{base_dir}'."
        ) from exc

    return candidate


def _write_from_temp_exclusive(tmp_path: Path, destination: Path) -> None:
    """Fallback exclusive copy from a completed temp file when hard links are disallowed."""
    data = tmp_path.read_bytes()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(destination, flags, 0o644)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        if destination.exists():
            destination.unlink()
        raise


def write_metadata_json(
    metadata: EvidenceMetadata,
    output_path: str | Path,
    overwrite: bool = False,
) -> Path:
    """Atomically write an ``EvidenceMetadata`` record as formatted JSON.

    Data is written and synced to a temporary file in the target directory
    before being placed at ``output_path``:
    - When ``overwrite=False`` (default), an atomic hard-link creation is used
      so existing metadata files are never overwritten (raises ``FileExistsError``).
    - When ``overwrite=True``, ``os.replace`` atomically replaces the target.

    Temporary files are always cleaned up on failure.
    """
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)

    if not overwrite and destination.exists():
        raise FileExistsError(f"Metadata file already exists: {destination}")

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=destination.parent,
            prefix=f".{destination.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            json.dump(metadata.to_dict(), handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())

        if overwrite:
            os.replace(tmp_path, destination)
            tmp_path = None
        else:
            try:
                os.link(tmp_path, destination)
            except FileExistsError:
                raise
            except OSError as exc:
                if exc.errno not in {
                    errno.EACCES,
                    errno.EPERM,
                    errno.ENOTSUP,
                    errno.EXDEV,
                }:
                    raise
                _write_from_temp_exclusive(tmp_path, destination)
            tmp_path.unlink()
            tmp_path = None
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink()
        raise

    return destination


def load_evidence_metadata(
    evidence_id: str,
    metadata_dir: str | Path = DEFAULT_METADATA_DIR,
) -> EvidenceMetadata:
    """Load a persisted ``EvidenceMetadata`` record by ``evidence_id``."""
    path = metadata_path_for_id(evidence_id, metadata_dir=metadata_dir)
    if not path.exists():
        raise FileNotFoundError(
            f"No metadata record found for evidence_id '{evidence_id}' at {path}"
        )

    data = json.loads(path.read_text(encoding="utf-8"))
    return EvidenceMetadata(**data)
