"""Secure ZIP archive validation, safe member extraction, and manifest parsing.

Security controls:
  - Validates real ZIP structure (rejects corrupted/truncated archives).
  - Blocks path traversal (``..``, leading ``/`` or ``\\``, Windows drive letters, NUL bytes, symlinks).
  - Blocks ZIP bombs (max entries, max total uncompressed bytes, max per-entry compression ratio).
  - Handles password-encrypted members gracefully without crashing.
  - Preserves exact archive-to-member chain-of-custody metadata.
"""
from __future__ import annotations

import io
import posixpath
import stat
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from modules.ingestion.readers.common import ParseContext
from modules.timeline.models import Event, SourceRef
from modules.timeline.time_normalizer import from_aware, zone

MAX_ZIP_ENTRIES = 200
MAX_ZIP_UNCOMPRESSED_BYTES = 200 * 1024 * 1024  # 200 MB safety cap
MAX_COMPRESSION_RATIO = 100.0
MAX_SINGLE_MEMBER_BYTES = 50 * 1024 * 1024
READ_CHUNK = 64 * 1024


class UnsafeZipError(ValueError):
    """Raised when a ZIP archive fails integrity or security checks."""


@dataclass(frozen=True)
class ZipMember:
    member_path: str
    filename: str
    size_bytes: int
    compressed_bytes: int
    encrypted: bool
    modified_iso: str | None
    data: bytes | None = None
    skip_reason: str | None = None


@dataclass
class ZipInspection:
    total_entries: int
    total_uncompressed: int
    members: list[ZipMember] = field(default_factory=list)
    skipped: list[dict[str, Any]] = field(default_factory=list)


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    return stat.S_ISLNK(mode)


def sanitize_member_path(raw_name: str) -> str:
    """Validate an archive member path and reject any path traversal or unsafe path."""
    if "\x00" in raw_name:
        raise UnsafeZipError("Archive contains a member path with NUL bytes.")
    normalized = raw_name.replace("\\", "/")
    if normalized.startswith("/") or normalized.startswith("~"):
        raise UnsafeZipError(f"Archive contains an absolute member path: {raw_name!r}")
    if len(normalized) >= 2 and normalized[1] == ":" and normalized[0].isalpha():
        raise UnsafeZipError(f"Archive contains a drive-prefixed member path: {raw_name!r}")
    parts = [p for p in normalized.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise UnsafeZipError(f"Archive contains a path traversal entry: {raw_name!r}")
    clean = posixpath.normpath("/".join(parts))
    if clean in (".", "..") or clean.startswith("../"):
        raise UnsafeZipError(f"Archive contains an unsafe member path: {raw_name!r}")
    return clean


def _zip_datetime_iso(info: zipfile.ZipInfo) -> str | None:
    try:
        dt = datetime(*info.date_time)
        return dt.isoformat(sep=" ")
    except (TypeError, ValueError):
        return None


def inspect_zip_bytes(
    data: bytes,
    *,
    max_entries: int = MAX_ZIP_ENTRIES,
    max_total_bytes: int = MAX_ZIP_UNCOMPRESSED_BYTES,
    max_single_bytes: int = MAX_SINGLE_MEMBER_BYTES,
    max_ratio: float = MAX_COMPRESSION_RATIO,
    extract_data: bool = False,
) -> ZipInspection:
    """Inspect (and optionally safely extract) a ZIP archive from bytes."""
    try:
        zf_ctx = zipfile.ZipFile(io.BytesIO(data), "r")
    except zipfile.BadZipFile as exc:
        raise UnsafeZipError("The ZIP archive is corrupted or not a valid ZIP file.") from exc

    with zf_ctx as zf:
        infos = zf.infolist()
        if len(infos) > max_entries:
            raise UnsafeZipError(
                f"ZIP archive contains {len(infos)} entries, exceeding the safety limit of {max_entries}."
            )

        total_uncompressed = 0
        members: list[ZipMember] = []
        skipped: list[dict[str, Any]] = []

        for info in infos:
            if info.is_dir():
                continue
            clean_path = sanitize_member_path(info.filename)
            # Ignore macOS Finder resource forks quietly
            parts = PurePosixPath(clean_path).parts
            if any(p == "__MACOSX" or p.startswith("._") for p in parts):
                skipped.append({"member": clean_path, "reason": "macOS metadata entry skipped"})
                continue

            if _is_symlink(info):
                raise UnsafeZipError(f"Archive contains a symbolic link entry: {clean_path}")

            declared_size = int(info.file_size)
            comp_size = int(info.compress_size)
            if declared_size > max_single_bytes:
                raise UnsafeZipError(
                    f"Archive member '{clean_path}' declares {declared_size:,} uncompressed bytes "
                    f"(limit {max_single_bytes:,})."
                )
            if comp_size > 0 and declared_size > 1024 * 1024:
                ratio = declared_size / float(comp_size)
                if ratio > max_ratio:
                    raise UnsafeZipError(
                        f"Archive member '{clean_path}' exceeds safe compression ratio ({ratio:.1f}:1 > {max_ratio:.0f}:1)."
                    )
            total_uncompressed += declared_size
            if total_uncompressed > max_total_bytes:
                raise UnsafeZipError(
                    f"ZIP archive exceeds safe uncompressed size limit ({max_total_bytes // (1024 * 1024)} MB)."
                )

            encrypted = bool(info.flag_bits & 0x1)
            mod_iso = _zip_datetime_iso(info)
            if encrypted:
                skipped.append({"member": clean_path, "reason": "encrypted member (password required)"})
                members.append(
                    ZipMember(
                        member_path=clean_path,
                        filename=PurePosixPath(clean_path).name,
                        size_bytes=declared_size,
                        compressed_bytes=comp_size,
                        encrypted=True,
                        modified_iso=mod_iso,
                        data=None,
                        skip_reason="encrypted member (password required)",
                    )
                )
                continue

            raw_bytes: bytes | None = None
            if extract_data:
                try:
                    buf = bytearray()
                    with zf.open(info, "r") as stream:
                        while True:
                            chunk = stream.read(READ_CHUNK)
                            if not chunk:
                                break
                            buf.extend(chunk)
                            if len(buf) > max_single_bytes:
                                raise UnsafeZipError(
                                    f"Archive member '{clean_path}' exceeded uncompressed size limit while reading."
                                )
                            if comp_size > 0 and len(buf) > 1024 * 1024 and (len(buf) / float(comp_size)) > max_ratio:
                                raise UnsafeZipError(
                                    f"Archive member '{clean_path}' triggered ZIP-bomb ratio limit while reading."
                                )
                    raw_bytes = bytes(buf)
                except RuntimeError as exc:
                    if "encrypted" in str(exc).lower() or "password" in str(exc).lower():
                        skipped.append({"member": clean_path, "reason": "encrypted member (password required)"})
                        members.append(
                            ZipMember(
                                member_path=clean_path,
                                filename=PurePosixPath(clean_path).name,
                                size_bytes=declared_size,
                                compressed_bytes=comp_size,
                                encrypted=True,
                                modified_iso=mod_iso,
                                data=None,
                                skip_reason="encrypted member (password required)",
                            )
                        )
                        continue
                    raise UnsafeZipError(f"Could not read archive member '{clean_path}': {exc}") from exc
                except zipfile.BadZipFile as exc:
                    skipped.append({"member": clean_path, "reason": f"corrupted member ({exc})"})
                    continue

            members.append(
                ZipMember(
                    member_path=clean_path,
                    filename=PurePosixPath(clean_path).name,
                    size_bytes=len(raw_bytes) if raw_bytes is not None else declared_size,
                    compressed_bytes=comp_size,
                    encrypted=False,
                    modified_iso=mod_iso,
                    data=raw_bytes,
                )
            )

    return ZipInspection(
        total_entries=len(members),
        total_uncompressed=total_uncompressed,
        members=members,
        skipped=skipped,
    )


def zip_preview(path: Path) -> dict[str, Any]:
    """Return a safe manifest preview for the Source Viewer (never executes or dumps raw payloads)."""
    inspection = inspect_zip_bytes(path.read_bytes(), extract_data=False)
    return {
        "total_members": len(inspection.members),
        "total_uncompressed_bytes": inspection.total_uncompressed,
        "encrypted_count": sum(1 for m in inspection.members if m.encrypted),
        "members": [
            {
                "path": m.member_path,
                "size_bytes": m.size_bytes,
                "compressed_bytes": m.compressed_bytes,
                "modified": m.modified_iso or "",
                "status": m.skip_reason or "readable",
            }
            for m in inspection.members
        ],
        "skipped": inspection.skipped,
    }


def parse_zip(ctx: ParseContext) -> list[Event]:
    """Emit archive-level manifest events for a stored .zip evidence container."""
    inspection = inspect_zip_bytes(ctx.path.read_bytes(), extract_data=False)
    events: list[Event] = []
    tz = zone(ctx.meta.timezone)
    encrypted_cnt = sum(1 for m in inspection.members if m.encrypted)
    summary_text = (
        f"ZIP archive {ctx.display_name}: {len(inspection.members)} member file(s), "
        f"{inspection.total_uncompressed:,} bytes uncompressed"
        + (f", {encrypted_cnt} encrypted" if encrypted_cnt else "")
    )
    events.append(
        Event(
            event_id=ctx.event_id("Z0"),
            case_id=ctx.case_id,
            time_utc=None,
            time_ist=None,
            time_status="missing",
            raw_time="",
            source=SourceRef(evidence_id=ctx.evidence_id, file=ctx.display_name, segment="archive manifest"),
            source_kind="zip",
            type="archive_manifest",
            sender="",
            text=summary_text,
            language="en",
            meta={
                "member_count": len(inspection.members),
                "total_uncompressed_bytes": inspection.total_uncompressed,
                "encrypted_count": encrypted_cnt,
            },
            needs_review=bool(encrypted_cnt or inspection.skipped),
        )
    )
    for idx, m in enumerate(inspection.members, start=1):
        t = from_aware(None, "")
        if m.modified_iso:
            try:
                dt = datetime.fromisoformat(m.modified_iso).replace(tzinfo=tz)
                t = from_aware(dt, m.modified_iso, zone_confirmed=ctx.meta.timezone_confirmed)
            except ValueError:
                pass
        status_note = f" ({m.skip_reason})" if m.skip_reason else ""
        events.append(
            Event(
                event_id=ctx.event_id(f"Z{idx}"),
                case_id=ctx.case_id,
                time_utc=t.utc,
                time_ist=t.ist,
                time_status=t.status,
                raw_time=m.modified_iso or "",
                source=SourceRef(
                    evidence_id=ctx.evidence_id,
                    file=ctx.display_name,
                    segment=f"archive member {m.member_path}",
                ),
                source_kind="zip",
                type="archive_member",
                sender="",
                text=f"Archive member {m.member_path} ({m.size_bytes:,} bytes){status_note}",
                language="en",
                meta={
                    "archive_member_path": m.member_path,
                    "size_bytes": m.size_bytes,
                    "encrypted": m.encrypted,
                    **({"skip_reason": m.skip_reason} if m.skip_reason else {}),
                },
                needs_review=m.encrypted or t.status != "exact",
            )
        )
    return events
