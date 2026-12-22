"""Unit tests for the SachSaar evidence ingestion module (Phase 2A).

Uses temporary dummy fixtures only while official synthetic datasets are being
prepared.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from modules.ingestion import (
    DuplicateEvidenceError,
    HashMismatchError,
    IngestionError,
    IngestionValidationError,
    compute_sha256,
    generate_evidence_id,
    ingest_evidence,
    load_evidence_metadata,
    metadata_path_for_id,
    to_canonical_storage_path,
    validate_evidence_file,
    validate_evidence_id,
    verify_sha256,
    write_metadata_json,
)


class TestHashing(unittest.TestCase):
    def test_compute_sha256_streaming_chunks(self) -> None:
        payload = b"SachSaar synthetic evidence bytes " * 100
        expected = hashlib.sha256(payload).hexdigest()

        with tempfile.TemporaryDirectory() as tmp_dir:
            sample = Path(tmp_dir) / "sample.txt"
            sample.write_bytes(payload)

            actual = compute_sha256(sample, chunk_size=16)

        self.assertEqual(actual, expected)

    def test_compute_sha256_invalid_chunk_size(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            sample = Path(tmp_dir) / "sample.txt"
            sample.write_bytes(b"data")

            with self.assertRaises(ValueError):
                compute_sha256(sample, chunk_size=0)

    def test_verify_sha256_success_and_mismatch(self) -> None:
        payload = b"integrity check payload"
        expected = hashlib.sha256(payload).hexdigest()

        with tempfile.TemporaryDirectory() as tmp_dir:
            sample = Path(tmp_dir) / "sample.txt"
            sample.write_bytes(payload)

            self.assertEqual(verify_sha256(sample, expected.upper()), expected)

            with self.assertRaises(HashMismatchError):
                verify_sha256(sample, "0" * 64)


class TestValidators(unittest.TestCase):
    def test_valid_file_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            sample = Path(tmp_dir) / "call_01.wav"
            sample.write_bytes(b"RIFFdummy")

            resolved = validate_evidence_file(sample)

        self.assertEqual(resolved, sample.resolve())

    def test_missing_file_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            missing = Path(tmp_dir) / "does_not_exist.txt"

            with self.assertRaises(IngestionValidationError):
                validate_evidence_file(missing)

    def test_directory_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaises(IngestionValidationError):
                validate_evidence_file(tmp_dir)

    def test_zero_byte_file_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            empty = Path(tmp_dir) / "empty.txt"
            empty.write_bytes(b"")

            with self.assertRaises(IngestionValidationError):
                validate_evidence_file(empty)

    def test_disallowed_extension_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            exe_file = Path(tmp_dir) / "script.exe"
            exe_file.write_bytes(b"binary")

            with self.assertRaises(IngestionValidationError):
                validate_evidence_file(exe_file)

    def test_unreadable_file_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            sample = Path(tmp_dir) / "locked.txt"
            sample.write_bytes(b"secret")

            with mock.patch.object(
                Path,
                "open",
                side_effect=PermissionError("Permission denied"),
            ):
                with self.assertRaises(IngestionValidationError):
                    validate_evidence_file(sample)


class TestEvidenceIdValidation(unittest.TestCase):
    def test_valid_generated_id(self) -> None:
        generated = generate_evidence_id()
        self.assertRegex(generated, r"^EV-[0-9A-F]{12}$")
        self.assertEqual(validate_evidence_id(generated), generated)

    def test_valid_caller_supplied_id(self) -> None:
        for candidate in ("CASE_01-item2", "a", "A" * 64):
            with self.subTest(evidence_id=candidate):
                self.assertEqual(validate_evidence_id(candidate), candidate)

    def test_invalid_ids_rejected(self) -> None:
        invalid_ids = [
            "",
            "   ",
            "..",
            "../secret",
            "..\\secret",
            "/etc/passwd",
            "C:\\temp\\id",
            "a/b",
            "a\\b",
            "id.json",
            "id@1",
            "id space",
            "id\n",
            "X" * 65,
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            meta_dir = Path(tmp_dir) / "metadata"
            meta_dir.mkdir()
            for candidate in invalid_ids:
                with self.subTest(evidence_id=candidate):
                    with self.assertRaises(ValueError):
                        validate_evidence_id(candidate)
                    with self.assertRaises(ValueError):
                        metadata_path_for_id(candidate, metadata_dir=meta_dir)
                    with self.assertRaises(ValueError):
                        load_evidence_metadata(candidate, metadata_dir=meta_dir)

    def test_invalid_id_rejected_before_copy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            base = Path(tmp_dir)
            source = base / "statement.txt"
            source.write_bytes(b"evidence bytes")
            originals_dir = base / "data" / "originals"
            processed_dir = base / "data" / "processed"
            metadata_dir = base / "data" / "metadata"

            for bad_id in ("", "../escape", "bad/id", "bad.id"):
                with self.subTest(evidence_id=bad_id):
                    with self.assertRaises(ValueError):
                        ingest_evidence(
                            source,
                            originals_dir=originals_dir,
                            processed_dir=processed_dir,
                            metadata_dir=metadata_dir,
                            evidence_id=bad_id,
                            repo_root=base,
                        )

            self.assertFalse(originals_dir.exists())
            self.assertFalse(metadata_dir.exists())


class TestMetadataAndPaths(unittest.TestCase):
    def test_canonical_storage_path_repo_relative_posix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo_root = Path(tmp_dir) / "repo"
            target = repo_root / "data" / "originals" / "example.wav"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"dummy")

            canonical = to_canonical_storage_path(target, repo_root=repo_root)

            self.assertEqual(canonical, "data/originals/example.wav")
            self.assertNotIn("\\", canonical)
            self.assertFalse(Path(canonical).is_absolute())

    def test_canonical_storage_path_external_absolute_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo_root = Path(tmp_dir) / "repo"
            repo_root.mkdir()
            external = Path(tmp_dir) / "other" / "clip.wav"
            external.parent.mkdir()
            external.write_bytes(b"dummy")

            with self.assertRaises(ValueError):
                to_canonical_storage_path(external, repo_root=repo_root)

    def test_canonical_storage_path_relative_anchored_to_repo_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            repo_root = Path(tmp_dir) / "repo"
            target = repo_root / "data" / "originals" / "clip.wav"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"dummy")

            canonical = to_canonical_storage_path(
                Path("data") / "originals" / "clip.wav",
                repo_root=repo_root,
            )

            self.assertEqual(canonical, "data/originals/clip.wav")
            self.assertNotIn("\\", canonical)
            self.assertFalse(Path(canonical).is_absolute())

            with self.assertRaises(ValueError):
                to_canonical_storage_path(
                    Path("..") / "outside.wav",
                    repo_root=repo_root,
                )

    def test_write_metadata_overwrite_false_preserves_existing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            base = Path(tmp_dir)
            source = base / "incoming.txt"
            source.write_bytes(b"first evidence")

            metadata = ingest_evidence(
                source,
                originals_dir=base / "data" / "originals",
                processed_dir=base / "data" / "processed",
                metadata_dir=base / "data" / "metadata",
                evidence_id="EV-KEEP0001",
                repo_root=base,
            )

            target = metadata_path_for_id("EV-KEEP0001", base / "data" / "metadata")
            original_content = target.read_text(encoding="utf-8")

            with self.assertRaises(FileExistsError):
                write_metadata_json(metadata, target, overwrite=False)

            self.assertEqual(target.read_text(encoding="utf-8"), original_content)
            tmp_files = list(target.parent.glob("*.tmp"))
            self.assertEqual(tmp_files, [])

    def test_write_metadata_failure_cleans_temp_file_and_leaves_no_partial(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            base = Path(tmp_dir)
            source = base / "incoming.txt"
            source.write_bytes(b"evidence bytes")

            metadata = ingest_evidence(
                source,
                originals_dir=base / "data" / "originals",
                processed_dir=base / "data" / "processed",
                metadata_dir=base / "data" / "metadata",
                evidence_id="EV-FAIL0001",
                repo_root=base,
            )

            meta_dir = base / "data" / "metadata"
            new_target = meta_dir / "EV-FAIL0002.json"

            with mock.patch(
                "modules.ingestion.metadata.json.dump",
                side_effect=OSError("Simulated disk full"),
            ):
                with self.assertRaises(OSError):
                    write_metadata_json(metadata, new_target, overwrite=False)

            self.assertFalse(new_target.exists())
            self.assertEqual(list(meta_dir.glob("*.tmp")), [])

            existing_target = metadata_path_for_id("EV-FAIL0001", meta_dir)
            before = existing_target.read_text(encoding="utf-8")
            with mock.patch(
                "modules.ingestion.metadata.json.dump",
                side_effect=OSError("Simulated disk full"),
            ):
                with self.assertRaises(OSError):
                    write_metadata_json(metadata, existing_target, overwrite=True)

            self.assertEqual(existing_target.read_text(encoding="utf-8"), before)
            self.assertEqual(list(meta_dir.glob("*.tmp")), [])


class TestIngestEvidence(unittest.TestCase):
    def test_ingest_preserves_bytes_and_metadata(self) -> None:
        payload = b"Dummy statement transcript line 1\nLine 2\n"
        expected_hash = hashlib.sha256(payload).hexdigest()

        with tempfile.TemporaryDirectory() as tmp_dir:
            base = Path(tmp_dir)
            source = base / "incoming" / "statement.txt"
            source.parent.mkdir()
            source.write_bytes(payload)

            originals_dir = base / "data" / "originals"
            processed_dir = base / "data" / "processed"
            metadata_dir = base / "data" / "metadata"

            metadata = ingest_evidence(
                source,
                originals_dir=originals_dir,
                processed_dir=processed_dir,
                metadata_dir=metadata_dir,
                evidence_id="EV-TEST0001",
                repo_root=base,
            )

            stored_path = originals_dir / "statement.txt"
            self.assertTrue(stored_path.exists())
            self.assertTrue(processed_dir.exists())
            self.assertEqual(list(processed_dir.iterdir()), [])
            self.assertEqual(stored_path.read_bytes(), payload)
            self.assertEqual(source.read_bytes(), payload)

            record = metadata.to_dict()
            self.assertEqual(
                set(record.keys()),
                {
                    "evidence_id",
                    "original_filename",
                    "file_type",
                    "file_size_bytes",
                    "sha256",
                    "ingestion_timestamp",
                    "storage_path",
                },
            )
            self.assertEqual(record["evidence_id"], "EV-TEST0001")
            self.assertEqual(record["original_filename"], "statement.txt")
            self.assertEqual(record["file_type"], "txt")
            self.assertEqual(record["file_size_bytes"], len(payload))
            self.assertEqual(record["sha256"], expected_hash)
            self.assertEqual(record["storage_path"], "data/originals/statement.txt")
            self.assertTrue(record["ingestion_timestamp"])

            persisted = load_evidence_metadata("EV-TEST0001", metadata_dir=metadata_dir)
            self.assertEqual(persisted.to_dict(), record)
            self.assertFalse((originals_dir / "EV-TEST0001.json").exists())

            sidecar = write_metadata_json(metadata, base / "meta" / "statement.meta.json")
            saved = json.loads(sidecar.read_text(encoding="utf-8"))
            self.assertEqual(saved, record)

    def test_metadata_persistence_failure_cleans_up_original(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            base = Path(tmp_dir)
            source = base / "statement.txt"
            source.write_bytes(b"clean payload")
            originals_dir = base / "data" / "originals"
            processed_dir = base / "data" / "processed"
            metadata_dir = base / "data" / "metadata"

            with mock.patch(
                "modules.ingestion.ingest.write_metadata_json",
                side_effect=OSError("Metadata write failed"),
            ):
                with self.assertRaises(OSError):
                    ingest_evidence(
                        source,
                        originals_dir=originals_dir,
                        processed_dir=processed_dir,
                        metadata_dir=metadata_dir,
                        evidence_id="EV-METAFAIL",
                        repo_root=base,
                    )

            self.assertFalse((originals_dir / "statement.txt").exists())
            self.assertFalse((metadata_dir / "EV-METAFAIL.json").exists())

    def test_same_filename_rejected_without_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            base = Path(tmp_dir)
            originals_dir = base / "originals"
            processed_dir = base / "processed"
            metadata_dir = base / "metadata"

            first = base / "note.txt"
            first.write_bytes(b"original content")
            ingest_evidence(
                first,
                originals_dir=originals_dir,
                processed_dir=processed_dir,
                metadata_dir=metadata_dir,
                repo_root=base,
            )

            second_dir = base / "second"
            second_dir.mkdir()
            second = second_dir / "note.txt"
            second.write_bytes(b"attempt to overwrite")

            with self.assertRaises(DuplicateEvidenceError):
                ingest_evidence(
                    second,
                    originals_dir=originals_dir,
                    processed_dir=processed_dir,
                    metadata_dir=metadata_dir,
                    repo_root=base,
                )

            self.assertEqual((originals_dir / "note.txt").read_bytes(), b"original content")

    def test_duplicate_content_different_filename_handling(self) -> None:
        payload = b"identical evidence bytes"
        with tempfile.TemporaryDirectory() as tmp_dir:
            base = Path(tmp_dir)
            originals_dir = base / "originals"
            processed_dir = base / "processed"
            metadata_dir = base / "metadata"

            first = base / "copy_a.txt"
            first.write_bytes(payload)
            ingest_evidence(
                first,
                originals_dir=originals_dir,
                processed_dir=processed_dir,
                metadata_dir=metadata_dir,
                repo_root=base,
            )

            second = base / "copy_b.txt"
            second.write_bytes(payload)

            with self.assertRaises(DuplicateEvidenceError):
                ingest_evidence(
                    second,
                    originals_dir=originals_dir,
                    processed_dir=processed_dir,
                    metadata_dir=metadata_dir,
                    reject_duplicate_content=True,
                    repo_root=base,
                )

            self.assertFalse((originals_dir / "copy_b.txt").exists())

            allowed = ingest_evidence(
                second,
                originals_dir=originals_dir,
                processed_dir=processed_dir,
                metadata_dir=metadata_dir,
                reject_duplicate_content=False,
                repo_root=base,
            )
            self.assertTrue((originals_dir / "copy_b.txt").exists())
            self.assertEqual(allowed.storage_path, "originals/copy_b.txt")

    def test_same_originals_and_processed_dir_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            base = Path(tmp_dir)
            source = base / "note.txt"
            source.write_bytes(b"content")
            shared = base / "shared"

            with self.assertRaises(IngestionError):
                ingest_evidence(
                    source,
                    originals_dir=shared,
                    processed_dir=shared,
                    metadata_dir=base / "metadata",
                    repo_root=base,
                )

    def test_same_originals_and_metadata_dir_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            base = Path(tmp_dir)
            source = base / "note.txt"
            source.write_bytes(b"content")
            shared = base / "shared"

            with self.assertRaises(IngestionError):
                ingest_evidence(
                    source,
                    originals_dir=shared,
                    processed_dir=base / "processed",
                    metadata_dir=shared,
                    repo_root=base,
                )

    def test_corrupted_copy_cleaned_up_on_hash_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            base = Path(tmp_dir)
            source = base / "note.txt"
            source.write_bytes(b"clean bytes")
            originals_dir = base / "originals"
            processed_dir = base / "processed"
            metadata_dir = base / "metadata"

            with mock.patch(
                "modules.ingestion.ingest.verify_sha256",
                side_effect=HashMismatchError("Simulated mismatch"),
            ):
                with self.assertRaises(HashMismatchError):
                    ingest_evidence(
                        source,
                        originals_dir=originals_dir,
                        processed_dir=processed_dir,
                        metadata_dir=metadata_dir,
                        repo_root=base,
                    )

            self.assertFalse((originals_dir / "note.txt").exists())


if __name__ == "__main__":
    unittest.main()
