"""SachSaar evidence ingestion module (Phase 2A foundation).

Downstream modules must treat ``data/originals/`` as strictly read-only and
retrieve evidence provenance mappings from ``data/metadata/``.
"""

from .hashing import DEFAULT_CHUNK_SIZE, HashMismatchError, compute_sha256, verify_sha256
from .ingest import (
    DEFAULT_ORIGINALS_DIR,
    DEFAULT_PROCESSED_DIR,
    DuplicateEvidenceError,
    IngestionError,
    ingest_evidence,
)
from .metadata import (
    DEFAULT_METADATA_DIR,
    REPO_ROOT,
    EvidenceMetadata,
    build_evidence_metadata,
    generate_evidence_id,
    load_evidence_metadata,
    metadata_path_for_id,
    to_canonical_storage_path,
    validate_evidence_id,
    write_metadata_json,
)
from .validators import (
    DEFAULT_ALLOWED_EXTENSIONS,
    IngestionValidationError,
    validate_evidence_file,
)

__all__ = [
    "DEFAULT_ALLOWED_EXTENSIONS",
    "DEFAULT_CHUNK_SIZE",
    "DEFAULT_METADATA_DIR",
    "DEFAULT_ORIGINALS_DIR",
    "DEFAULT_PROCESSED_DIR",
    "REPO_ROOT",
    "DuplicateEvidenceError",
    "EvidenceMetadata",
    "HashMismatchError",
    "IngestionError",
    "IngestionValidationError",
    "build_evidence_metadata",
    "compute_sha256",
    "generate_evidence_id",
    "ingest_evidence",
    "load_evidence_metadata",
    "metadata_path_for_id",
    "to_canonical_storage_path",
    "validate_evidence_file",
    "validate_evidence_id",
    "verify_sha256",
    "write_metadata_json",
]
