"""Tests for registry.py. Files go to temporary folders only; no network, Docker or app.

Run from the repository root:  python3.11 -m unittest discover -s ml/apps-audit/canaries -v
"""
from __future__ import annotations

import contextlib
import copy
import dataclasses
import datetime as dt
import errno
import fcntl
import io
import json
import os
import stat
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest import mock

import generator
import registry

NOW = dt.datetime(2026, 12, 23, 10, 0, 0, tzinfo=dt.timezone.utc)


class TempRootCase(unittest.TestCase):
    """Each test gets an empty temporary registry folder."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "canaries"

    def make(self, name="w2", seed=42, **counts):
        return registry.create_registry(self.root, name, seed, now=NOW, **counts)

    def files(self):
        return sorted(p.name for p in self.root.iterdir()) if self.root.exists() else []


def rehash(document):
    """Recompute records_sha256 after a deliberate edit, so a later check is the one that fails."""
    document["records_sha256"] = registry.records_sha256(document["records"])
    return document


def run_main(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = registry.main(argv)
    return code, out.getvalue(), err.getvalue()


def fail_folder_flush():
    """Make fsync fail for folders only: the file is flushed and linked, then the folder flush fails."""
    real_fsync = os.fsync

    def fsync(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(errno.EIO, f"I/O error under {Path.home()}")
        return real_fsync(fd)

    return mock.patch.object(registry.os, "fsync", side_effect=fsync)


class RoundTripTest(TempRootCase):
    def test_saved_registry_loads_back_to_the_generated_canaries(self):
        document = registry.load_registry(self.make(targets=2, retained=2, negative_controls=2))
        self.assertEqual(registry.validate_registry(document), generator.generate(42, 2, 2, 2))

    def test_file_header(self):
        document = registry.load_registry(self.make())
        self.assertEqual(list(document), list(registry.TOP_LEVEL_KEYS))
        self.assertEqual(
            {key: document[key] for key in ("format", "schema_version", "generator", "name", "seed", "counts", "created_at")},
            {"format": "ml1-canary-registry", "schema_version": 1, "generator": "ml1-canary-v0", "name": "w2",
             "seed": 42, "counts": {"target": 1, "retained": 1, "negative_control": 1},
             "created_at": "2026-12-23T10:00:00Z"},
        )

    def test_file_is_readable_by_its_owner_only(self):
        self.assertEqual(stat.S_IMODE(self.make().stat().st_mode), 0o600)

    def test_each_tool_can_recreate_the_same_baseline(self):
        """Two independent creations from one seed (another tool, another machine) match except the time."""
        first = registry.load_registry(self.make())
        other_root = Path(self._tmp.name) / "other-tool"
        later = NOW + dt.timedelta(days=30)
        second = registry.load_registry(registry.create_registry(other_root, "w2", 42, now=later))
        self.assertEqual(first["records"], second["records"])
        self.assertEqual(first["records_sha256"], second["records_sha256"])
        self.assertNotEqual(first["created_at"], second["created_at"])

    def test_verify_accepts_a_saved_registry(self):
        self.assertEqual(len(registry.verify_registry(registry.load_registry(self.make()))), 3)


class OverwriteTest(TempRootCase):
    def test_existing_name_is_refused_and_left_unchanged(self):
        path = self.make()
        before = path.read_bytes()
        with self.assertRaises(registry.RegistryExistsError):
            self.make(seed=43)
        self.assertEqual(path.read_bytes(), before)

    def test_dangling_symlink_at_the_name_is_refused(self):
        self.root.mkdir(parents=True)
        (self.root / "w2.json").symlink_to(self.root / "missing-target")
        with self.assertRaises(registry.RegistryExistsError):
            self.make()

    def test_writer_that_ignores_the_lock_still_cannot_be_overwritten(self):
        """A competitor publishes the name between our check and our link: ours is refused, theirs kept."""
        real_link = os.link

        def competitor_first(source, target):
            Path(target).write_text("competitor\n")
            return real_link(source, target)

        with mock.patch.object(registry.os, "link", side_effect=competitor_first):
            with self.assertRaises(registry.RegistryExistsError):
                self.make()
        self.assertEqual((self.root / "w2.json").read_text(), "competitor\n")
        self.assertEqual(self.files(), [".registry.lock", "w2.json"])

    def test_only_the_registry_and_lock_file_remain(self):
        self.make()
        self.assertEqual(self.files(), [".registry.lock", "w2.json"])


class CollisionTest(TempRootCase):
    def test_same_seed_under_another_name_is_rejected(self):
        first = registry.load_registry(self.make("first"))
        with self.assertRaises(generator.CanaryCollisionError) as raised:
            self.make("second")
        message = str(raised.exception)
        self.assertIn("first.json", message)
        for record in first["records"]:
            self.assertNotIn(record["marker"], message)
        self.assertNotIn("second.json", self.files())

    def test_overlapping_larger_set_is_rejected(self):
        self.make("small")
        with self.assertRaises(generator.CanaryCollisionError):
            self.make("large", targets=3)

    def test_different_seed_is_accepted(self):
        self.make("first", seed=42)
        self.make("second", seed=43)
        self.assertEqual(self.files(), [".registry.lock", "first.json", "second.json"])

    def test_each_identifier_field_is_checked_against_existing_registries(self):
        existing = registry.validate_registry(registry.load_registry(self.make("first")))[0]
        fresh = generator.generate(43)
        for field in generator.ID_FIELDS:
            with self.subTest(field=field):
                clash = [dataclasses.replace(fresh[0], **{field: getattr(existing, field)})] + fresh[1:]
                with self.assertRaises(generator.CanaryCollisionError) as raised:
                    registry.check_against_existing(self.root, clash)
                self.assertIn(field, str(raised.exception))

    def test_invalid_file_in_the_folder_blocks_creation(self):
        """A file that cannot be checked is not assumed collision-free."""
        self.root.mkdir(parents=True)
        (self.root / "broken.json").write_text("{not json")
        with self.assertRaises(registry.RegistryError) as raised:
            self.make()
        self.assertIn("broken.json", str(raised.exception))
        self.assertNotIn("w2.json", self.files())


class ConcurrencyTest(TempRootCase):
    def test_parallel_creates_with_one_seed_save_exactly_one(self):
        workers = 8
        barrier = threading.Barrier(workers)
        outcomes = []

        def create(index):
            barrier.wait()
            try:
                outcomes.append(self.make(f"r{index}"))
            except generator.CanaryCollisionError as exc:
                outcomes.append(exc)

        threads = [threading.Thread(target=create, args=(i,)) for i in range(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        saved = [o for o in outcomes if isinstance(o, Path)]
        self.assertEqual((len(outcomes), len(saved)), (workers, 1))
        self.assertEqual([p for p in self.files() if p.endswith(".json")], [saved[0].name])

    def test_lock_held_elsewhere_times_out_without_writing(self):
        self.root.mkdir(parents=True)
        fd = os.open(self.root / registry.LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        with self.assertRaises(registry.RegistryBusyError):
            registry.create_registry(self.root, "w2", 42, now=NOW, lock_timeout_s=0.2)
        self.assertEqual(self.files(), [registry.LOCK_FILE])


class DurabilityTest(TempRootCase):
    def test_file_then_folder_are_flushed_before_create_returns(self):
        real_fsync = os.fsync
        flushed = []

        def recording_fsync(fd):
            is_folder = stat.S_ISDIR(os.fstat(fd).st_mode)
            flushed.append(("folder" if is_folder else "file", (self.root / "w2.json").exists()))
            return real_fsync(fd)

        with mock.patch.object(registry.os, "fsync", side_effect=recording_fsync):
            self.make()
        # The data is flushed before the name appears; the folder is flushed after it appears.
        self.assertEqual(flushed, [("file", False), ("folder", True)])

    def test_failed_flush_leaves_nothing_that_could_be_uploaded(self):
        with mock.patch.object(registry.os, "fsync", side_effect=OSError(errno.ENOSPC, "No space left")):
            with self.assertRaises(OSError):
                self.make()
        self.assertEqual(self.files(), [registry.LOCK_FILE])
        with self.assertRaises(registry.RegistryError):
            registry.load_plantable(self.root / "w2.json")

    def test_folder_flush_failure_after_publication_keeps_the_complete_file(self):
        with fail_folder_flush():
            with self.assertRaises(registry.RegistryUnconfirmedError) as raised:
                self.make()
        message = str(raised.exception)
        for phrase in ("published complete", "durability could not be confirmed", "EIO", "run verify"):
            self.assertIn(phrase, message)
        self.assertNotIn(str(Path.home()), message)
        path = self.root / "w2.json"
        self.assertEqual(self.files(), [registry.LOCK_FILE, "w2.json"])  # temporary name removed
        expected = registry.render(registry.build_registry("w2", 42, generator.generate(42), NOW))
        self.assertEqual(path.read_text(), expected)
        registry.verify_registry(registry.load_registry(path))

    def test_folder_without_hard_links_fails_closed(self):
        with mock.patch.object(registry.os, "link", side_effect=OSError(errno.EPERM, "Operation not permitted")):
            with self.assertRaises(OSError):
                self.make()
        self.assertEqual(self.files(), [registry.LOCK_FILE])


class PlantableTest(TempRootCase):
    def test_negative_controls_are_never_plantable(self):
        path = self.make(targets=2, retained=2, negative_controls=3)
        plantable = registry.load_plantable(path)
        everything = registry.validate_registry(registry.load_registry(path))
        never = {c.marker for c in everything if c.kind == "negative_control"}
        self.assertEqual([c.kind for c in plantable], ["target", "target", "retained", "retained"])
        self.assertEqual(len(never), 3)
        self.assertEqual(never & {c.marker for c in plantable}, set())

    def test_swapped_target_and_negative_control_markers_cannot_be_planted(self):
        """Every hash is recomputed, so the file is well formed, but its seed does not reproduce it."""
        document = registry.load_registry(self.make())
        target, negative = document["records"][0], document["records"][-1]
        self.assertEqual((target["kind"], negative["kind"]), ("target", "negative_control"))
        for key in ("marker", "marker_sha256"):
            target[key], negative[key] = negative[key], target[key]
        rehash(document)
        swapped = self.root / "swapped.json"
        swapped.write_text(registry.render(document))
        registry.load_registry(swapped)  # passes structural validation
        with self.assertRaises(registry.RegistryFormatError) as raised:
            registry.load_plantable(swapped)
        self.assertIn("not what this seed reproduces", str(raised.exception))

    def test_markers_for_upload_need_a_saved_registry(self):
        with self.assertRaises(registry.RegistryError):
            registry.load_plantable(self.root / "never-saved.json")


class ValidationTest(unittest.TestCase):
    def setUp(self):
        self.valid = registry.build_registry("w2", 42, generator.generate(42, 2, 2, 2), NOW)

    def assert_invalid(self, document, phrase=None):
        with self.assertRaises(registry.RegistryFormatError) as raised:
            registry.validate_registry(document)
        if phrase:
            self.assertIn(phrase, str(raised.exception))

    def edited(self, edit):
        document = copy.deepcopy(self.valid)
        edit(document)
        return document

    def test_valid_document_passes(self):
        self.assertEqual(len(registry.validate_registry(self.valid)), 6)

    def test_non_object_is_rejected(self):
        self.assert_invalid([], "not a JSON object")

    def test_header_problems_are_rejected(self):
        def set_key(key, value):
            def edit(document):
                document[key] = value
            return edit

        def set_count(kind, value):
            def edit(document):
                document["counts"][kind] = value
            return edit

        def drop(key):
            def edit(document):
                del document[key]
            return edit

        def drop_count(kind):
            def edit(document):
                del document["counts"][kind]
            return edit

        def capitalize_hash(document):
            document["records_sha256"] = document["records_sha256"].upper()

        cases = {
            "missing key": drop("created_at"),
            "unknown key": set_key("extra", 1),
            "other format": set_key("format", "something-else"),
            "newer schema": set_key("schema_version", 2),
            "schema as bool": set_key("schema_version", True),
            "other generator": set_key("generator", "ml1-canary-v9"),
            "bad name": set_key("name", "Bad Name"),
            "negative seed": set_key("seed", -1),
            "seed as bool": set_key("seed", True),
            "local time": set_key("created_at", "2026-12-23T10:00:00+05:30"),
            "counts missing a kind": drop_count("retained"),
            "zero count": set_count("negative_control", 0),
            "counts do not match records": set_count("target", 3),
            "records not a list": set_key("records", {}),
            "hash in capitals": capitalize_hash,
        }
        for label, edit in cases.items():
            with self.subTest(label):
                self.assert_invalid(self.edited(edit))

    def test_record_problems_are_rejected(self):
        def set_field(field, value):
            def edit(document):
                document["records"][0][field] = value
                rehash(document)
            return edit

        def capitalize_document_id(document):
            record = document["records"][0]
            record["synthetic_document_id"] = record["synthetic_document_id"].upper()
            rehash(document)

        marker = "ml1canary" + "a" * 32
        cases = {
            "unknown field": set_field("note", "x"),
            "unknown kind": set_field("kind", "decoy"),
            "negative index": set_field("index", -1),
            "index as bool": set_field("index", False),
            "id not a uuid": set_field("canary_id", "user-1"),
            "random uuid4": set_field("synthetic_user_id", str(uuid.uuid4())),
            "uuid in capitals": capitalize_document_id,
            "marker pattern": set_field("marker", "canary-123"),
            "marker edited": set_field("marker", marker),
            "plant as int": set_field("plant", 1),
        }
        for label, edit in cases.items():
            with self.subTest(label):
                self.assert_invalid(self.edited(edit))

    def test_negative_control_marked_plantable_is_rejected(self):
        def edit(document):
            document["records"][-1]["plant"] = True
            rehash(document)
        self.assert_invalid(self.edited(edit), "negative controls are never planted")

    def test_duplicate_record_is_rejected(self):
        def edit(document):
            document["records"][1] = copy.deepcopy(document["records"][0])
            rehash(document)
        self.assert_invalid(self.edited(edit))

    def test_records_changed_without_updating_the_hash_are_rejected(self):
        def edit(document):
            record = document["records"][0]
            record["marker"] = "ml1canary" + "b" * 32
            record["marker_sha256"] = generator.sha256_text(record["marker"])
        self.assert_invalid(self.edited(edit), "records_sha256")

    def test_consistent_records_that_the_seed_does_not_reproduce_fail_verify(self):
        def swap_markers(document):
            first, second = document["records"][0], document["records"][1]
            for key in ("marker", "marker_sha256"):
                first[key], second[key] = second[key], first[key]
            rehash(document)
        document = self.edited(swap_markers)
        registry.validate_registry(document)  # well formed and unique...
        with self.assertRaises(registry.RegistryFormatError):
            registry.verify_registry(document)  # ...but not what seed 42 produces


class FileReadingTest(TempRootCase):
    def write(self, data: bytes) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / "case.json"
        path.write_bytes(data)
        return path

    def test_unreadable_files_are_format_errors(self):
        valid = registry.render(registry.build_registry("w2", 42, generator.generate(42), NOW))
        cases = {
            "NaN seed": valid.replace('"seed": 42', '"seed": NaN').encode(),
            "deep nesting": b"[" * 100_000 + b"]" * 100_000,
            "not UTF-8": b'{"format": "\xff"}',
            "truncated": valid[: len(valid) // 2].encode(),
        }
        for label, data in cases.items():
            with self.subTest(label):
                with self.assertRaises(registry.RegistryFormatError):
                    registry.load_registry(self.write(data))

    def test_oversized_file_is_refused_before_reading(self):
        path = self.write(b"")
        with path.open("r+b") as handle:
            handle.truncate(registry.MAX_REGISTRY_BYTES + 1)  # sparse: no real disk use
        with self.assertRaises(registry.RegistryFormatError) as raised:
            registry.load_registry(path)
        self.assertIn("larger than", str(raised.exception))

    def test_missing_file_reports_the_errno_name(self):
        with self.assertRaises(registry.RegistryError) as raised:
            registry.load_registry(self.root / "absent.json")
        self.assertIn("ENOENT", str(raised.exception))


class RootSafetyTest(unittest.TestCase):
    def test_default_folder_is_under_shared_ml1(self):
        self.assertTrue(registry.DEFAULT_ROOT.is_relative_to(registry.REPO_ROOT / "shared" / "ml1"))

    def test_tracked_repository_folders_are_refused_and_not_created(self):
        target = registry.REPO_ROOT / "ml" / "apps-audit" / "canaries" / "must-not-be-created"
        with self.assertRaises(registry.RegistryError):
            registry.create_registry(target, "w2", 42, now=NOW)
        self.assertFalse(target.exists())

    def test_shared_ml1_and_folders_outside_the_repository_are_allowed(self):
        inside = registry.ALLOWED_REPO_AREA / "canaries"
        self.assertEqual(registry.check_root(inside), inside.resolve())
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(registry.check_root(Path(tmp)), Path(tmp).resolve())


class NoRealIdentifiersTest(TempRootCase):
    def test_every_value_in_the_file_is_synthetic_or_fixed(self):
        """There is no free-text field where a real name, e-mail or path could end up."""
        text = self.make(targets=3, retained=3, negative_controls=3).read_text()
        document = json.loads(text)
        allowed_strings = {registry.FORMAT, generator.GENERATOR, "w2", "2026-12-23T10:00:00Z", *generator.KINDS}

        def check(value):
            if isinstance(value, dict):
                for item in value.values():
                    check(item)
            elif isinstance(value, list):
                for item in value:
                    check(item)
            elif isinstance(value, str):
                synthetic = (value in allowed_strings or registry._is_v5_uuid(value)
                             or generator.MARKER_RE.fullmatch(value) or registry.SHA256_RE.fullmatch(value))
                self.assertTrue(synthetic, value)
            else:
                self.assertIsInstance(value, (int, bool))

        check(document)
        self.assertNotIn(str(Path.home()), text)
        self.assertNotIn("@", text)


class CommandLineTest(TempRootCase):
    def markers(self, path):
        return [record["marker"] for record in registry.load_registry(path)["records"]]

    def assert_no_markers(self, path, *outputs):
        for marker in self.markers(path):
            for output in outputs:
                self.assertNotIn(marker, output)

    def test_create_and_verify(self):
        code, out, err = run_main(["create", "--seed", "42", "--name", "w2", "--root", str(self.root)])
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Saved registry w2: 1 target, 1 retained, 1 negative control (seed 42, ml1-canary-v0)", out)
        path = self.root / "w2.json"
        code, verify_out, verify_err = run_main(["verify", str(path)])
        self.assertEqual((code, verify_err), (0, ""))
        self.assertIn("valid and reproducible", verify_out)
        self.assert_no_markers(path, out, verify_out)

    def test_default_name_comes_from_the_seed(self):
        code, _, _ = run_main(["create", "--seed", "7", "--root", str(self.root)])
        self.assertEqual(code, 0)
        self.assertTrue((self.root / "seed-7.json").exists())

    def test_refusals_exit_two(self):
        self.assertEqual(run_main(["create", "--seed", "42", "--name", "w2", "--root", str(self.root)])[0], 0)
        cases = {
            "name exists": (["--seed", "43", "--name", "w2"], "already exists"),
            "same seed": (["--seed", "42", "--name", "copy"], "already used in w2.json"),
            "bad seed": (["--seed", "-1", "--name", "neg"], "seed must be"),
            "bad name": (["--seed", "44", "--name", "Bad_Name"], "name must be"),
            "zero targets": (["--seed", "45", "--targets", "0"], "number of target"),
        }
        errors = []
        for label, (args, phrase) in cases.items():
            with self.subTest(label):
                code, out, err = run_main(["create", *args, "--root", str(self.root)])
                errors.append(err)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(phrase, err)
        self.assert_no_markers(self.root / "w2.json", *errors)

    def test_tracked_folder_is_refused(self):
        target = registry.REPO_ROOT / "docs" / "ml1" / "must-not-be-created"
        code, _, err = run_main(["create", "--seed", "42", "--root", str(target)])
        self.assertEqual(code, 2)
        self.assertIn("shared/ml1", err)
        self.assertFalse(target.exists())

    def test_save_failure_exits_three_with_only_the_errno_name(self):
        with mock.patch.object(registry.os, "link", side_effect=OSError(errno.EPERM, f"at {Path.home()}")):
            code, out, err = run_main(["create", "--seed", "42", "--root", str(self.root)])
        self.assertEqual((code, out), (3, ""))
        self.assertIn("not saved: EPERM", err)
        self.assertNotIn(str(Path.home()), err)

    def test_folder_flush_failure_after_publication_exits_four(self):
        with fail_folder_flush():
            code, out, err = run_main(["create", "--seed", "42", "--name", "w2", "--root", str(self.root)])
        self.assertEqual((code, out), (4, ""))
        self.assertIn("published, durability unconfirmed", err)
        self.assertIn("run verify on it before retrying", err)
        self.assertNotIn("not saved", err)
        self.assert_no_markers(self.root / "w2.json", err)
        self.assertEqual(run_main(["verify", str(self.root / "w2.json")])[0], 0)

    def test_verify_rejects_tampered_and_missing_files(self):
        run_main(["create", "--seed", "42", "--name", "w2", "--root", str(self.root)])
        tampered = self.root / "tampered.json"
        tampered.write_text((self.root / "w2.json").read_text().replace('"seed": 42', '"seed": 43'))
        for path, phrase in ((tampered, "not what this seed reproduces"), (self.root / "absent.json", "ENOENT")):
            with self.subTest(path=path.name):
                code, out, err = run_main(["verify", str(path)])
                self.assertEqual((code, out), (1, ""))
                self.assertIn(phrase, err)


if __name__ == "__main__":
    unittest.main()
