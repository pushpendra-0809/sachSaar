"""Read-only evidence storage with SHA-256 integrity checks.

Originals are written once under data/processed/app/cases/<case_id>/original/ with a generated
name (never the uploaded name, so a crafted name cannot escape the folder) and made
read-only. All processing reads these files and never writes to them.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import stat
from datetime import datetime, timezone
from pathlib import Path

from ui.config import get_settings


class IntegrityError(RuntimeError):
    pass


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def case_root(case_id: str) -> Path:
    root = get_settings().cases_dir / case_id
    return root


def original_dir(case_id: str) -> Path:
    return case_root(case_id) / "original"


def exports_dir(case_id: str) -> Path:
    d = case_root(case_id) / "exports"
    d.mkdir(parents=True, exist_ok=True)
    return d


def store_original(case_id: str, evidence_id: str, extension: str, data: bytes) -> tuple[Path, dict]:
    """Write the upload once, read-only, and return (path, provenance)."""
    received_hash = sha256_bytes(data)
    folder = original_dir(case_id)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{evidence_id}{extension}"
    if path.exists():
        raise IntegrityError(f"{path.name} already exists; originals are never overwritten.")
    with open(path, "xb") as f:
        f.write(data)
    os.chmod(path, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    stored_hash = sha256_file(path)
    if stored_hash != received_hash:
        raise IntegrityError("The stored copy does not match the uploaded bytes.")
    provenance = {
        "received_sha256": received_hash,
        "stored_sha256": stored_hash,
        "copy_matches_upload": True,
        "stored_read_only": not (path.stat().st_mode & 0o222),
        "stored_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "stored_as": path.name,
    }
    return path, provenance


def verify(path: Path, expected_sha256: str) -> bool:
    return path.exists() and sha256_file(path) == expected_sha256


def remove_case_files(case_id: str) -> None:
    root = case_root(case_id)
    if not root.exists():
        return
    for p in root.rglob("*"):
        if p.is_file():
            os.chmod(p, stat.S_IRUSR | stat.S_IWUSR)
    shutil.rmtree(root)
