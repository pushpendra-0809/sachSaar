"""Case lifecycle and evidence intake. The UI calls only these functions."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from modules.ingestion.readers.redaction import redact_pii
from modules.ingestion.readers.zip_file import UnsafeZipError, inspect_zip_bytes
from ui.config import get_settings
from ui.contracts.schemas import CaseSettings, SourceMeta
from ui.db import repo
from ui.db.models import CaseRow, EvidenceRow
from ui.ingestion import store
from ui.ingestion.validator import ValidationFailed, validate_upload
from ui.review import audit

CASE_STATUSES = ["open", "under_review", "closed", "archived"]


class CaseError(ValueError):
    """Message is safe to show to the user."""


@dataclass(frozen=True)
class UploadResult:
    filename: str
    ok: bool
    message: str
    evidence_id: Optional[str] = None


def create_case(title: str, description: str, actor: str, synthetic: bool = False,
                settings: Optional[CaseSettings] = None, case_id: Optional[str] = None) -> CaseRow:
    title = title.strip()
    if not title:
        raise CaseError("A case needs a title.")
    if case_id is not None and any(c.case_id == case_id for c in repo.list_cases()):
        raise CaseError(f"{case_id} already exists.")
    row = repo.create_case(title, description.strip(), actor, synthetic,
                           (settings or CaseSettings()).model_dump(), case_id)
    store.original_dir(row.case_id).mkdir(parents=True, exist_ok=True)
    audit.log("case_created", actor, row.case_id, title=title, synthetic=synthetic)
    return row


def case_settings(case_id: str) -> CaseSettings:
    return CaseSettings.model_validate(repo.get_case(case_id).settings or {})


def update_settings(case_id: str, settings: CaseSettings, actor: str) -> None:
    repo.update_case(case_id, settings=settings.model_dump())
    audit.log("case_settings_changed", actor, case_id, settings=settings.model_dump())


def set_status(case_id: str, status: str, actor: str) -> None:
    if status not in CASE_STATUSES:
        raise CaseError(f"Unknown status {status}.")
    old = repo.get_case(case_id).status
    repo.update_case(case_id, status=status)
    audit.log("case_status_changed", actor, case_id, previous=old, new=status)


def delete_case(case_id: str, actor: str, confirm_case_id: str, reason: str) -> None:
    """Permanently delete a case's files and data. The audit log and a deletion record remain."""
    if confirm_case_id.strip() != case_id:
        raise CaseError("Type the exact case ID to confirm deletion.")
    if not reason.strip():
        raise CaseError("Give a reason for deleting the case.")
    hashes = [e.sha256 for e in repo.list_evidence(case_id)]
    repo.record_case_deletion(case_id, actor, reason.strip(), hashes)
    store.remove_case_files(case_id)
    repo.purge_case_rows(case_id)
    audit.log("case_deleted", actor, case_id, reason=reason.strip(), evidence_hashes=hashes)


def _default_meta(source_kind: str) -> dict:
    return SourceMeta(kind=source_kind, timezone="Asia/Kolkata", timezone_confirmed=False).model_dump()


def upload(case_id: str, filename: str, data: bytes, actor: str,
           source_meta: Optional[SourceMeta] = None,
           *,
           archive_parent: Optional[dict] = None,
           allow_zip_expand: bool = True) -> UploadResult:
    case = repo.get_case(case_id)
    if case.status == "archived":
        return UploadResult(filename, False, "The case is archived; reopen it before adding evidence.")
    max_bytes = get_settings().max_upload_bytes
    try:
        checked = validate_upload(filename, data, max_bytes)
    except ValidationFailed as err:
        audit.log("upload_rejected", actor, case_id, filename=filename, reason=redact_pii(str(err)))
        return UploadResult(filename, False, str(err))
    digest = store.sha256_bytes(data)
    existing = repo.find_evidence_by_hash(case_id, digest)
    if existing is not None:
        return UploadResult(filename, False, f"Identical file already in this case as {existing.evidence_id} "
                                             f"({existing.original_filename}).", existing.evidence_id)
    evidence_id = repo.next_evidence_id(case_id)
    try:
        path, provenance = store.store_original(case_id, evidence_id, checked.extension, data)
    except (store.IntegrityError, OSError) as err:
        audit.log("upload_failed", actor, case_id, filename=filename, error=redact_pii(str(err)))
        return UploadResult(filename, False, "The file could not be stored safely. Nothing was saved.")
    meta = source_meta.model_dump() if source_meta else (_default_meta(checked.source_kind)
                                                          if checked.source_kind else {})
    provenance["original_filename_as_uploaded"] = filename
    if archive_parent:
        provenance.update(archive_parent)

    extracted_summary = ""
    if checked.source_kind == "zip" and allow_zip_expand:
        # Store the container archive first so child records reference a persisted parent evidence_id.
        repo.add_evidence(EvidenceRow(
            evidence_id=evidence_id, case_id=case_id, original_filename=checked.safe_name, stored_path=str(path),
            sha256=digest, size_bytes=checked.size_bytes, detected_type=checked.detected_type, role=checked.role,
            source_meta=meta, uploaded_by=actor, provenance=provenance))
        audit.log("evidence_uploaded", actor, case_id, evidence_id=evidence_id, filename=checked.safe_name,
                  sha256=digest, bytes=checked.size_bytes, role=checked.role)
        extracted_ids, skipped = _extract_zip_members(
            case_id, evidence_id, checked.safe_name, digest, data, max_bytes, actor,
        )
        provenance["archive_members"] = extracted_ids
        provenance["archive_skipped"] = skipped
        _update_provenance(case_id, evidence_id, provenance)
        audit.log("archive_extracted", actor, case_id, parent_evidence_id=evidence_id,
                  extracted=len(extracted_ids), skipped=len(skipped))
        repo.update_case(case_id, processing_status="needs_processing")
        extracted_summary = f" Extracted {len(extracted_ids)} supported file(s)" + (
            f", skipped {len(skipped)}." if skipped else "."
        )
        return UploadResult(filename, True, f"Stored as {evidence_id}, SHA-256 {digest[:16]}...{extracted_summary}",
                            evidence_id)

    repo.add_evidence(EvidenceRow(
        evidence_id=evidence_id, case_id=case_id, original_filename=checked.safe_name, stored_path=str(path),
        sha256=digest, size_bytes=checked.size_bytes, detected_type=checked.detected_type, role=checked.role,
        source_meta=meta, uploaded_by=actor, provenance=provenance))
    audit.log("evidence_uploaded", actor, case_id, evidence_id=evidence_id, filename=checked.safe_name,
              sha256=digest, bytes=checked.size_bytes, role=checked.role)
    if checked.role == "case_notes":
        applied = apply_case_notes(case_id, json.loads(data.decode("utf-8-sig")), actor)
        if case.processing_status in ("ok", "partial", "failed"):
            repo.update_case(case_id, processing_status="needs_processing")
        return UploadResult(filename, True, f"Case notes stored as {evidence_id}; applied to {applied} file(s).",
                            evidence_id)
    repo.update_case(case_id, processing_status="needs_processing")
    note = ""
    if source_meta is None:
        from_notes = pending_notes_for(case_id).get("sources", {}).get(checked.safe_name)
        if from_notes is not None:
            repo.update_evidence_meta(case_id, evidence_id, meta_from_notes(from_notes, meta).model_dump())
            note = " Source details taken from the case notes."
    return UploadResult(filename, True, f"Stored as {evidence_id}, SHA-256 {digest[:16]}...{note}", evidence_id)


def _update_provenance(case_id: str, evidence_id: str, provenance: dict) -> None:
    from ui.db.session import session_scope

    with session_scope() as db:
        row = db.get(EvidenceRow, evidence_id)
        if row is not None and row.case_id == case_id:
            row.provenance = dict(provenance)


def _extract_zip_members(
    case_id: str,
    parent_evidence_id: str,
    parent_filename: str,
    parent_sha256: str,
    data: bytes,
    max_bytes: int,
    actor: str,
) -> tuple[list[dict], list[dict]]:
    extracted: list[dict] = []
    skipped: list[dict] = []
    try:
        inspection = inspect_zip_bytes(
            data,
            max_total_bytes=max(max_bytes * 4, 200 * 1024 * 1024),
            max_single_bytes=max_bytes,
            extract_data=True,
        )
    except UnsafeZipError as err:
        return [], [{"member": parent_filename, "reason": str(err)}]

    skipped.extend(inspection.skipped)
    for member in inspection.members:
        if member.encrypted or member.data is None:
            continue
        if member.filename.lower().endswith(".zip"):
            skipped.append({"member": member.member_path, "reason": "nested ZIP archive not auto-extracted"})
            continue
        parent_link = {
            "archive_parent_evidence_id": parent_evidence_id,
            "archive_parent_filename": parent_filename,
            "archive_parent_sha256": parent_sha256,
            "archive_member_path": member.member_path,
        }
        res = upload(
            case_id,
            member.filename,
            member.data,
            actor,
            archive_parent=parent_link,
            allow_zip_expand=False,
        )
        if res.ok and res.evidence_id:
            extracted.append({
                "evidence_id": res.evidence_id,
                "member": member.member_path,
                "filename": res.filename,
            })
        else:
            skipped.append({"member": member.member_path, "reason": res.message})
    return extracted, skipped


def apply_case_notes(case_id: str, notes: dict, actor: str) -> int:
    """Case notes give the account holder, bank headers, contacts and each file's device zone."""
    current = case_settings(case_id)
    merged = current.model_copy(update={k: notes[k] for k in CaseSettings.model_fields if k in notes})
    repo.update_case(case_id, settings=merged.model_dump())
    sources = notes.get("sources", {})
    applied = 0
    for ev in repo.list_evidence(case_id, role="evidence"):
        meta = sources.get(ev.original_filename)
        if meta is None:
            continue
        repo.update_evidence_meta(case_id, ev.evidence_id, meta_from_notes(meta, ev.source_meta).model_dump())
        applied += 1
    audit.log("case_notes_applied", actor, case_id, files=applied)
    return applied


def meta_from_notes(meta: dict, current: dict) -> SourceMeta:
    tz = meta.get("timezone", "Asia/Kolkata")
    header_zone = tz == "from header"
    return SourceMeta(
        kind=meta.get("kind", current.get("kind", "chat")),
        timezone="UTC" if header_zone else tz,
        timezone_confirmed=True,
        date_order=meta.get("date_order", "DMY"),
        recording_start=meta.get("recording_start"),
        device=meta.get("device", ""),
        speakers=meta.get("speakers", []),
    )


def pending_notes_for(case_id: str) -> dict:
    """Return the most recent case notes uploaded to this case, if any."""
    notes_rows = repo.list_evidence(case_id, role="case_notes")
    if not notes_rows:
        return {}
    return json.loads(Path(notes_rows[-1].stored_path).read_text(encoding="utf-8-sig"))


def set_source_meta(case_id: str, evidence_id: str, meta: SourceMeta, actor: str) -> None:
    repo.update_evidence_meta(case_id, evidence_id, meta.model_dump())
    repo.update_case(case_id, processing_status="needs_processing")
    audit.log("source_meta_changed", actor, case_id, evidence_id=evidence_id, meta=meta.model_dump())


def verify_integrity(case_id: str, actor: str) -> list[dict]:
    out = []
    for ev in repo.list_evidence(case_id):
        ok = store.verify(Path(ev.stored_path), ev.sha256)
        out.append({"evidence_id": ev.evidence_id, "file": ev.original_filename, "sha256": ev.sha256, "intact": ok})
    audit.log("integrity_check", actor, case_id, all_intact=all(r["intact"] for r in out), files=len(out))
    return out
