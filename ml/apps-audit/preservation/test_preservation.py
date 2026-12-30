"""Synthetic unit tests for ML1 offline baseline preservation utilities (P05F1).

Uses temporary directories with synthetic fixtures exclusively. No Docker, no network,
no application interaction, no real databases, registries, or experimental volumes.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import archive as ar  # noqa: E402
import compare as cmp  # noqa: E402
import manifest as mf  # noqa: E402
import preserve_cli as cli  # noqa: E402


def _make_rich_tree(root: Path, *, ns_mtime: int = 1_700_000_000_123_456_789) -> None:
    """Create a synthetic tree covering dirs, empty/binary/unicode/space files, perms, and symlinks."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "empty_dir").mkdir()
    nested = root / "nested" / "sub dir"
    nested.mkdir(parents=True)
    (root / "empty.txt").write_bytes(b"")
    (root / "alpha.txt").write_text("synthetic content\n", encoding="utf-8")
    (root / "bin data.bin").write_bytes(bytes(range(256)) * 4)
    (nested / "café notes.txt").write_text("résumé Ω\n", encoding="utf-8")
    ro_file = root / "readonly.txt"
    ro_file.write_text("locked", encoding="utf-8")
    os.chmod(ro_file, 0o444)
    os.chmod(root / "alpha.txt", 0o640)
    os.chmod(nested, 0o750)
    os.symlink("../alpha.txt", nested / "link_to_alpha")
    os.symlink("alpha.txt", root / "link_same_dir")
    # Set deterministic nanosecond timestamps on files and dirs (deepest first).
    for p in (root / "empty.txt", root / "alpha.txt", root / "bin data.bin", nested / "café notes.txt", ro_file):
        os.utime(p, ns=(ns_mtime, ns_mtime))
    if os.utime in os.supports_follow_symlinks:
        with contextlib.suppress(NotImplementedError):
            os.utime(nested / "link_to_alpha", ns=(ns_mtime, ns_mtime), follow_symlinks=False)
            os.utime(root / "link_same_dir", ns=(ns_mtime, ns_mtime), follow_symlinks=False)
    for d in (nested, root / "nested", root / "empty_dir"):
        os.utime(d, ns=(ns_mtime, ns_mtime))


def _write_custom_tar(path: Path, builder) -> Path:
    with tarfile.open(path, mode="w:", format=tarfile.PAX_FORMAT, encoding="utf-8") as tf:
        builder(tf)
    return path


class PreservationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="ml1-p05f1-test-")
        self.base = Path(self._tmp.name)

    def tearDown(self) -> None:
        # Ensure any read-only dirs created by permission tests can be cleaned up cleanly.
        for dirpath, dirnames, filenames in os.walk(self.base):
            with contextlib.suppress(OSError):
                os.chmod(dirpath, 0o700)
            for fn in filenames:
                p = Path(dirpath, fn)
                if not p.is_symlink():
                    with contextlib.suppress(OSError):
                        os.chmod(p, 0o600)
        self._tmp.cleanup()

    def test_deterministic_manifest_and_metadata_separation(self) -> None:
        src = self.base / "src"
        _make_rich_tree(src)
        m1 = mf.build_manifest(src, label="run1", chunk_size=13)
        m2 = mf.build_manifest(src, label="run2", chunk_size=65536)
        self.assertTrue(m1["complete"])
        self.assertTrue(m2["complete"])
        self.assertEqual(m1["entries_sha256"], m2["entries_sha256"])
        self.assertEqual(m1["summary"]["files"], 5)
        self.assertEqual(m1["summary"]["dirs"], 3)
        self.assertEqual(m1["summary"]["symlinks"], 2)
        paths = [e["path"] for e in m1["entries"]]
        self.assertEqual(paths, sorted(paths))
        self.assertIn("nested/sub dir/café notes.txt", paths)
        by_path = {e["path"]: e for e in m1["entries"]}
        self.assertEqual(by_path["empty.txt"]["size"], 0)
        self.assertEqual(by_path["empty.txt"]["sha256"], hashlib.sha256(b"").hexdigest())
        self.assertEqual(by_path["readonly.txt"]["mode"], "0444")
        self.assertEqual(by_path["nested/sub dir/link_to_alpha"]["link_target"], "../alpha.txt")
        self.assertEqual(by_path["alpha.txt"]["mtime_ns"], 1_700_000_000_123_456_789)
        self.assertIsInstance(by_path["alpha.txt"]["fs_info"]["ino"], int)

        # Informational metadata change (inode/atime) does not alter entries_sha256 and classifies info diff.
        m3 = json.loads(json.dumps(m1))
        m3["entries"][0]["fs_info"]["ino"] += 999
        self.assertEqual(mf.compute_entries_sha256(m3["entries"]), m1["entries_sha256"])
        res_info = cmp.compare_manifests(m1, m3)
        self.assertEqual(res_info["classification"], cmp.STATUS_INFO_DIFF)
        self.assertTrue(res_info["mandatory_equal"])
        self.assertFalse(res_info["application_equivalence_established"])

        # Exact verified_equal on genuinely identical manifest documents.
        m1_copy = json.loads(json.dumps(m1))
        res_eq = cmp.compare_manifests(m1, m1_copy)
        self.assertEqual(res_eq["classification"], cmp.STATUS_VERIFIED_EQUAL)
        self.assertTrue(res_eq["mandatory_equal"])
        self.assertEqual(res_eq["ownership_verification"], cmp.OWNERSHIP_VERIFIED_EQUAL)

        # Controlled synthetic access-time change (matches Linux relatime/atime updates).
        m_atime = json.loads(json.dumps(m1))
        m_atime["entries"][0]["fs_info"]["atime_ns"] += 1_000_000_000
        self.assertEqual(mf.compute_entries_sha256(m_atime["entries"]), m1["entries_sha256"])
        res_atime = cmp.compare_manifests(m1, m_atime)
        self.assertEqual(res_atime["classification"], cmp.STATUS_INFO_DIFF)
        self.assertTrue(res_atime["mandatory_equal"])
        self.assertEqual(cmp.exit_code_for_classification(res_atime["classification"]), mf.EXIT_OK)
        self.assertEqual({d["field"] for d in res_atime["differences"]["informational"]}, {"atime_ns"})

        # Two independent walks may legitimately differ in informational fs_info (e.g., atime_ns on Linux).
        res_indep = cmp.compare_manifests(m1, m2)
        self.assertIn(res_indep["classification"], (cmp.STATUS_VERIFIED_EQUAL, cmp.STATUS_INFO_DIFF))
        self.assertTrue(res_indep["mandatory_equal"])
        self.assertFalse(res_indep["application_equivalence_established"])
        for diff in res_indep["differences"]["informational"]:
            self.assertIn(diff["field"], cmp.INFO_FIELDS)

    def test_pax_roundtrip_preserves_nanoseconds_and_source_immutability(self) -> None:
        src = self.base / "src"
        _make_rich_tree(src, ns_mtime=1_700_000_000_987_654_321)
        arc = self.base / "golden.tar"
        restore = self.base / "restored"

        created = ar.create_archive(src, arc, archive_format="pax", chunk_size=17)
        self.assertTrue(created["source_unchanged"])
        self.assertEqual(created["archive_format"], "pax")
        val = ar.validate_archive(arc, redact_paths=False, return_raw_manifest=True)
        self.assertTrue(val["valid"])
        self.assertEqual(val["archive_format"], "pax")
        arch_by_path = {e["path"]: e for e in val["archive_manifest"]["entries"]}
        self.assertEqual(arch_by_path["alpha.txt"]["mtime_ns"], 1_700_000_000_987_654_321)
        self.assertEqual(arch_by_path["alpha.txt"]["mtime_precision"], "ns")

        extracted = ar.extract_archive_safe(arc, restore)
        self.assertEqual(extracted["status"], "extracted")
        after_restore = mf.build_manifest(restore, label="restored", chunk_size=19)
        self.assertTrue(after_restore["complete"])
        # On filesystems that preserve nanosecond mtimes, mandatory fields match cleanly.
        report = cmp.compare_manifests(created["source_manifest"], after_restore)
        self.assertIn(report["classification"], (cmp.STATUS_VERIFIED_EQUAL, cmp.STATUS_INFO_DIFF))
        self.assertTrue(report["mandatory_equal"])
        # Verify source stayed unchanged.
        src_after = mf.build_manifest(src, label="src-after")
        self.assertEqual(src_after["entries_sha256"], created["source_manifest"]["entries_sha256"])

    def test_ustar_reports_expected_archive_precision_loss_not_pax_diff(self) -> None:
        src = self.base / "src"
        src.mkdir()
        f = src / "file.txt"
        f.write_text("hello", encoding="utf-8")
        os.utime(f, ns=(1_700_000_000_456_789_000, 1_700_000_000_456_789_000))
        arc = self.base / "legacy.tar"
        created = ar.create_archive(src, arc, archive_format="ustar")
        val = ar.validate_archive(arc, redact_paths=False, return_raw_manifest=True)
        self.assertTrue(val["valid"])
        self.assertEqual(val["archive_format"], "ustar")

        report = cmp.compare_manifests(created["source_manifest"], val["archive_manifest"])
        self.assertEqual(report["classification"], cmp.STATUS_PRECISION_LOSS)
        self.assertFalse(report["mandatory_equal"])
        self.assertEqual(report["counts"]["expected_archive_precision_loss"], 1)
        self.assertEqual(cmp.exit_code_for_classification(report["classification"]), mf.EXIT_PRECISION_OR_UNSUPPORTED)

        # In contrast, subsecond mismatch between two ns-precision manifests is a confirmed_difference.
        m_a = mf.build_manifest(src)
        m_b = json.loads(json.dumps(m_a))
        m_b["entries"][0]["mtime_ns"] += 500
        m_b["entries_sha256"] = mf.compute_entries_sha256(m_b["entries"])
        rep_ns = cmp.compare_manifests(m_a, m_b)
        self.assertEqual(rep_ns["classification"], cmp.STATUS_CONFIRMED_DIFF)

    def test_large_file_streaming_hash_and_archive(self) -> None:
        src = self.base / "src"
        src.mkdir()
        big = src / "large.bin"
        # 1.25 MiB deterministic payload hashed and archived using tiny 16 KiB chunks.
        chunk = (b"ML1-STREAM-TEST!" * 1024)
        exp = hashlib.sha256()
        with big.open("wb") as handle:
            for _ in range(80):
                handle.write(chunk)
                exp.update(chunk)
        os.utime(big, ns=(1_700_000_001_000_000_000, 1_700_000_001_000_000_000))
        arc = self.base / "large.tar"
        created = ar.create_archive(src, arc, archive_format="pax", chunk_size=16 * 1024)
        entry = created["source_manifest"]["entries"][0]
        self.assertEqual(entry["size"], 80 * len(chunk))
        self.assertEqual(entry["sha256"], exp.hexdigest())
        val = ar.validate_archive(arc, limits=ar.ArchiveLimits(chunk_size=16 * 1024), redact_paths=False, return_raw_manifest=True)
        self.assertTrue(val["valid"])
        self.assertEqual(val["archive_manifest"]["entries"][0]["sha256"], exp.hexdigest())

    def test_confirmed_differences_missing_added_modified_mode(self) -> None:
        src = self.base / "src"
        src.mkdir()
        (src / "keep.txt").write_text("same", encoding="utf-8")
        (src / "mod.txt").write_text("before", encoding="utf-8")
        (src / "gone.txt").write_text("drop me", encoding="utf-8")
        left = mf.build_manifest(src)

        (src / "mod.txt").write_text("after!", encoding="utf-8")
        (src / "gone.txt").unlink()
        (src / "extra.txt").write_text("new", encoding="utf-8")
        os.chmod(src / "keep.txt", 0o600)
        right = mf.build_manifest(src)

        report = cmp.compare_manifests(left, right, redact_paths=True)
        self.assertEqual(report["classification"], cmp.STATUS_CONFIRMED_DIFF)
        self.assertFalse(report["mandatory_equal"])
        kinds = {d["kind"] for d in report["differences"]["confirmed"]}
        fields = {d["field"] for d in report["differences"]["confirmed"]}
        self.assertTrue({"added", "missing", "field_mismatch"}.issubset(kinds))
        self.assertIn("sha256", fields)
        self.assertIn("mode", fields)
        # Redacted report must not expose raw filenames.
        rendered = json.dumps(report)
        for name in ("extra.txt", "gone.txt", "mod.txt", "keep.txt"):
            self.assertNotIn(name, rendered)

    def test_incomplete_inventory_and_mid_read_change(self) -> None:
        src = self.base / "src"
        src.mkdir()
        f = src / "changing.txt"
        f.write_text("initial", encoding="utf-8")

        def mutate(root: Path) -> None:
            (root / "changing.txt").write_text("mutated-mid-scan", encoding="utf-8")

        m_changed = mf.build_manifest(src, _post_read_hook=mutate)
        self.assertFalse(m_changed["complete"])
        self.assertIsNone(m_changed["entries_sha256"])
        self.assertGreater(m_changed["summary"]["changed_during_inventory"], 0)
        rep = cmp.compare_manifests(m_changed, m_changed)
        self.assertEqual(rep["classification"], cmp.STATUS_INCOMPLETE)
        self.assertFalse(rep["mandatory_equal"])

        # Archiving a source with an unsupported FIFO entry must fail closed without creating output.
        fifo_dir = self.base / "fifo_src"
        fifo_dir.mkdir()
        if hasattr(os, "mkfifo"):
            os.mkfifo(fifo_dir / "pipe")
            m_fifo = mf.build_manifest(fifo_dir)
            self.assertFalse(m_fifo["complete"])
            self.assertEqual(m_fifo["summary"]["unsupported"], 1)
            rep_unsup = cmp.compare_manifests(m_fifo, m_fifo)
            self.assertEqual(rep_unsup["classification"], cmp.STATUS_UNSUPPORTED)
            out_tar = self.base / "should_not_exist.tar"
            with self.assertRaises(mf.PreservationError) as ctx:
                ar.create_archive(fifo_dir, out_tar)
            self.assertEqual(ctx.exception.exit_code, mf.EXIT_PRECISION_OR_UNSUPPORTED)
            self.assertFalse(out_tar.exists())

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "chmod 000 readable by root")
    def test_unreadable_file_marks_incomplete(self) -> None:
        src = self.base / "unreadable_src"
        src.mkdir()
        secret = src / "locked.txt"
        secret.write_text("cannot read", encoding="utf-8")
        os.chmod(secret, 0o000)
        m = mf.build_manifest(src, redact_paths=True)
        self.assertFalse(m["complete"])
        self.assertEqual(m["summary"]["unreadable"], 1)
        self.assertNotIn("locked.txt", json.dumps(m))
        with self.assertRaises(mf.PreservationError) as ctx:
            ar.create_archive(src, self.base / "blocked.tar")
        self.assertEqual(ctx.exception.exit_code, mf.EXIT_INCOMPLETE)
        self.assertFalse((self.base / "blocked.tar").exists())

    def test_no_overwrite_and_path_safety_guarantees(self) -> None:
        src = self.base / "src"
        src.mkdir()
        (src / "a.txt").write_text("ok", encoding="utf-8")
        existing = self.base / "existing.tar"
        existing.write_bytes(b"keep")
        with self.assertRaises(mf.PreservationError) as ctx:
            ar.create_archive(src, existing)
        self.assertEqual(ctx.exception.code, "output_exists")
        self.assertEqual(existing.read_bytes(), b"keep")

        # Output nested inside source directory refused.
        with self.assertRaises(mf.PreservationError) as ctx2:
            ar.create_archive(src, src / "inside.tar")
        self.assertEqual(ctx2.exception.code, "output_overlaps_source")

        # Symlink source root refused.
        sym_src = self.base / "sym_src"
        os.symlink(src, sym_src)
        with self.assertRaises(mf.PreservationError) as ctx3:
            mf.build_manifest(sym_src)
        self.assertEqual(ctx3.exception.code, "source_symlink_refused")

        # Non-empty restore directory refused.
        arc = self.base / "ok.tar"
        ar.create_archive(src, arc)
        non_empty = self.base / "non_empty"
        non_empty.mkdir()
        (non_empty / "stay.txt").write_text("preserve", encoding="utf-8")
        with self.assertRaises(mf.PreservationError) as ctx4:
            ar.extract_archive_safe(arc, non_empty)
        self.assertEqual(ctx4.exception.code, "restore_not_empty")
        self.assertEqual((non_empty / "stay.txt").read_text(encoding="utf-8"), "preserve")

        # Tracked repository path refused for output and restore.
        repo_root = Path(__file__).resolve().parents[3]
        with self.assertRaises(mf.PreservationError):
            mf.validate_output_file_location(repo_root / "docs" / "ml1" / "nope.json")

    def test_interrupted_archive_and_extraction_leave_no_partial_output(self) -> None:
        src = self.base / "src"
        src.mkdir()
        (src / "one.txt").write_text("first", encoding="utf-8")
        (src / "two.txt").write_text("second", encoding="utf-8")
        out_arc = self.base / "interrupted.tar"
        with mock.patch.object(ar, "_add_regular_streaming", side_effect=OSError("simulated disk error")):
            with self.assertRaises(mf.PreservationError):
                ar.create_archive(src, out_arc)
        self.assertFalse(out_arc.exists())
        self.assertEqual(list(self.base.glob(".ml1-tar-*")), [])

        # Interrupted extraction cleans up freshly created destination directory.
        good_arc = self.base / "good.tar"
        ar.create_archive(src, good_arc)
        restore_dir = self.base / "clean_fail_restore"
        real_open = os.open

        def fail_on_second(path, flags, *args, **kwargs):
            if str(path).endswith("two.txt"):
                raise OSError("simulated extract error")
            return real_open(path, flags, *args, **kwargs)

        with mock.patch("archive.os.open", side_effect=fail_on_second):
            with self.assertRaises(OSError):
                ar.extract_archive_safe(good_arc, restore_dir)
        self.assertFalse(restore_dir.exists())

    def test_defensive_validation_rejects_malicious_and_corrupt_archives(self) -> None:
        cases = []

        # 1. Absolute path
        cases.append(("abs", "invalid_archive", lambda tf: _add_bytes(tf, "/etc/passwd", b"x")))
        # 2. Traversal path
        cases.append(("trav", "invalid_archive", lambda tf: _add_bytes(tf, "../escape.txt", b"x")))
        # 3. Duplicate normalized member
        def dup_builder(tf: tarfile.TarFile) -> None:
            _add_bytes(tf, "a.txt", b"1")
            _add_bytes(tf, "./a.txt", b"2")
        cases.append(("dup", "invalid_archive", dup_builder))
        # 4. Hard link
        def hardlink_builder(tf: tarfile.TarFile) -> None:
            _add_bytes(tf, "a.txt", b"1")
            hl = tarfile.TarInfo("hl.txt")
            hl.type = tarfile.LNKTYPE
            hl.linkname = "a.txt"
            tf.addfile(hl)
        cases.append(("hardlink", "unsupported_condition", hardlink_builder))
        # 5. FIFO
        def fifo_builder(tf: tarfile.TarFile) -> None:
            fi = tarfile.TarInfo("p")
            fi.type = tarfile.FIFOTYPE
            tf.addfile(fi)
        cases.append(("fifo", "unsupported_condition", fifo_builder))
        # 6. Escaping symlink
        def esc_sym(tf: tarfile.TarFile) -> None:
            sy = tarfile.TarInfo("sub/bad")
            sy.type = tarfile.SYMTYPE
            sy.linkname = "../../outside"
            tf.addfile(sy)
        cases.append(("esc_sym", "invalid_archive", esc_sym))
        # 7. Unsafe setuid mode
        def suid(tf: tarfile.TarFile) -> None:
            ti = tarfile.TarInfo("suid_bin")
            ti.mode = 0o4755
            ti.size = 1
            tf.addfile(ti, io.BytesIO(b"x"))
        cases.append(("suid", "invalid_archive", suid))
        # 8. Invalid PAX mtime
        def bad_pax(tf: tarfile.TarFile) -> None:
            ti = tarfile.TarInfo("bad.txt")
            ti.size = 1
            ti.pax_headers = {"mtime": "NaN"}
            tf.addfile(ti, io.BytesIO(b"x"))
        cases.append(("bad_pax", "invalid_archive", bad_pax))
        # 9. Case collision
        def case_col(tf: tarfile.TarFile) -> None:
            _add_bytes(tf, "Readme.txt", b"1")
            _add_bytes(tf, "readme.txt", b"2")
        cases.append(("case_col", "invalid_archive", case_col))

        for name, expected_status, builder in cases:
            with self.subTest(case=name):
                p = _write_custom_tar(self.base / f"{name}.tar", builder)
                res = ar.validate_archive(p)
                self.assertFalse(res["valid"])
                self.assertEqual(res["status"], expected_status)
                with self.assertRaises(mf.PreservationError):
                    ar.extract_archive_safe(p, self.base / f"dst_{name}")
                self.assertFalse((self.base / f"dst_{name}").exists())

        # Truncated archive (1-byte cut, missing 2nd EOF block, and cut inside payload).
        src = self.base / "trunc_src"
        src.mkdir()
        (src / "payload.bin").write_bytes(b"A" * 2000)
        full = self.base / "full.tar"
        ar.create_archive(src, full)
        raw = full.read_bytes()
        with tarfile.open(full, "r:") as tf:
            pm = [m for m in tf.getmembers() if m.name == "payload.bin"][0]
            end_of_payload = pm.offset_data + 2048  # 2000B rounded up to 512B block
            mid_payload = pm.offset_data + 1000
        for label, cut in (
            ("one_byte_cut", len(raw) - 1),
            ("missing_second_eof_block", end_of_payload + 512),
            ("cut_payload", mid_payload),
        ):
            with self.subTest(case=label):
                tp = self.base / f"{label}.tar"
                tp.write_bytes(raw[:cut])
                res = ar.validate_archive(tp)
                self.assertFalse(res["valid"])
                self.assertEqual(res["status"], "invalid_archive")

        # Garbage bytes archive.
        garbage = self.base / "garbage.tar"
        garbage.write_bytes(b"not a valid tar stream at all" * 40)
        res_g = ar.validate_archive(garbage)
        self.assertFalse(res_g["valid"])
        self.assertEqual(res_g["status"], "invalid_archive")

        # Resource limits enforced.
        lim_res = ar.validate_archive(full, limits=ar.ArchiveLimits(max_total_bytes=100))
        self.assertFalse(lim_res["valid"])
        self.assertEqual(lim_res["status"], "incomplete_verification")
        lim_cnt = ar.validate_archive(full, limits=ar.ArchiveLimits(max_members=0))
        self.assertFalse(lim_cnt["valid"])
        self.assertEqual(lim_cnt["status"], "incomplete_verification")

        # Symlink archive file refused.
        sym_arc = self.base / "sym.tar"
        os.symlink(full, sym_arc)
        self.assertFalse(ar.validate_archive(sym_arc)["valid"])

    def test_manifest_tamper_rejected_and_cli_roundtrip(self) -> None:
        src = self.base / "cli_src"
        _make_rich_tree(src)
        arc = self.base / "cli.tar"
        man = self.base / "cli.manifest.json"
        restore = self.base / "cli_restore"
        report_path = self.base / "cli.report.json"

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli.main(["archive", "--root", str(src), "--out", str(arc), "--manifest-out", str(man), "--format", "pax"])
        self.assertEqual(rc, mf.EXIT_OK)

        # Tamper manifest size -> rejected by semantic summary check; tamper sha256 -> manifest_hash_mismatch.
        tampered_size = self.base / "tampered_size.json"
        doc_sz = json.loads(man.read_text(encoding="utf-8"))
        doc_sz["entries"][0]["size"] = 999999
        tampered_size.write_text(json.dumps(doc_sz), encoding="utf-8")
        with self.assertRaises(mf.PreservationError) as ctx_sz:
            mf.load_manifest(tampered_size)
        self.assertEqual(ctx_sz.exception.code, "manifest_invalid")

        tampered = self.base / "tampered.json"
        doc = json.loads(man.read_text(encoding="utf-8"))
        for entry in doc["entries"]:
            if entry["type"] == "file":
                entry["sha256"] = "0" * 64
                break
        tampered.write_text(json.dumps(doc), encoding="utf-8")
        with self.assertRaises(mf.PreservationError) as ctx:
            mf.load_manifest(tampered)
        self.assertEqual(ctx.exception.code, "manifest_hash_mismatch")

        # Validate CLI against expected manifest succeeds with redacted paths.
        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            rc2 = cli.main(["validate", "--archive", str(arc), "--expected-manifest", str(man)])
        self.assertEqual(rc2, mf.EXIT_OK)
        parsed = json.loads(buf2.getvalue())
        self.assertTrue(parsed["valid"])
        self.assertFalse(parsed["comparison"]["application_equivalence_established"])

        # Roundtrip CLI end-to-end.
        buf3 = io.StringIO()
        with contextlib.redirect_stdout(buf3):
            rc3 = cli.main(["roundtrip", "--root", str(src), "--archive", str(self.base / "rt.tar"), "--restore-dir", str(restore), "--report", str(report_path)])
        self.assertEqual(rc3, mf.EXIT_OK)
        self.assertTrue(report_path.is_file())
        rt_doc = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertTrue(rt_doc["source_unchanged"])
        self.assertIn(rt_doc["comparison"]["classification"], (cmp.STATUS_VERIFIED_EQUAL, cmp.STATUS_INFO_DIFF))

    def test_roundtrip_and_api_path_isolation_and_full_source_check(self) -> None:
        src = self.base / "iso_src"
        src.mkdir()
        (src / "data.txt").write_text("original-bytes", encoding="utf-8")
        before_man = mf.build_manifest(src)

        bad_cases = [
            ("restore_inside_src", src, self.base / "a1.tar", src / "nested_restore", self.base / "r1.json"),
            ("src_inside_restore", src, self.base / "a2.tar", self.base, self.base / "r2.json"),
            ("restore_equals_src", src, self.base / "a3.tar", src, self.base / "r3.json"),
            ("archive_inside_restore", src, self.base / "rest4" / "a4.tar", self.base / "rest4", self.base / "r4.json"),
            ("report_inside_src", src, self.base / "a5.tar", self.base / "rest5", src / "r5.json"),
            ("report_inside_restore", src, self.base / "a6.tar", self.base / "rest6", self.base / "rest6" / "r6.json"),
            ("report_equals_archive", src, self.base / "same7", self.base / "rest7", self.base / "same7"),
        ]
        for label, s_dir, arc_p, res_dir, rep_p in bad_cases:
            with self.subTest(case=label):
                out_buf, err_buf = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
                    rc = cli.main([
                        "roundtrip", "--root", str(s_dir), "--archive", str(arc_p),
                        "--restore-dir", str(res_dir), "--report", str(rep_p),
                    ])
                self.assertEqual(rc, mf.EXIT_REFUSED)
                self.assertEqual(mf.build_manifest(src)["entries_sha256"], before_man["entries_sha256"])
                if arc_p.parent != res_dir:
                    self.assertFalse(arc_p.exists())
                if rep_p != arc_p and rep_p.parent != src:
                    self.assertFalse(rep_p.exists())
                if res_dir not in (src, self.base):
                    self.assertFalse(res_dir.exists())

        # Direct extract_archive_safe API refuses overlapping protected source path.
        good_arc = self.base / "valid_iso.tar"
        ar.create_archive(src, good_arc)
        with self.assertRaises(mf.PreservationError) as ctx:
            ar.extract_archive_safe(good_arc, src / "inside_api", forbidden_overlaps=(src,))
        self.assertEqual(ctx.exception.exit_code, mf.EXIT_REFUSED)
        self.assertFalse((src / "inside_api").exists())

        # CLI archive refuses bad --manifest-out BEFORE creating archive file.
        blocked_arc = self.base / "no_partial.tar"
        out_buf = io.StringIO()
        with contextlib.redirect_stdout(out_buf):
            rc_arc = cli.main(["archive", "--root", str(src), "--out", str(blocked_arc), "--manifest-out", str(src / "m.json")])
        self.assertEqual(rc_arc, mf.EXIT_REFUSED)
        self.assertFalse(blocked_arc.exists())
        self.assertFalse((src / "m.json").exists())

        # CLI validate/compare refuse --out overlapping an input path.
        with contextlib.redirect_stdout(io.StringIO()):
            rc_val = cli.main(["validate", "--archive", str(good_arc), "--out", str(good_arc)])
        self.assertEqual(rc_val, mf.EXIT_REFUSED)

        # Full-operation source check catches modification occurring AFTER archive creation.
        real_extract = ar.extract_archive_safe

        def extract_then_mutate_source(archive_path, dest_dir, **kwargs):
            res = real_extract(archive_path, dest_dir, **kwargs)
            (src / "data.txt").write_text("changed-during-extract", encoding="utf-8")
            return res

        mut_arc = self.base / "mut_rt.tar"
        mut_res = self.base / "mut_restore"
        mut_rep = self.base / "mut_report.json"
        out_buf = io.StringIO()
        with mock.patch.object(ar, "extract_archive_safe", side_effect=extract_then_mutate_source):
            with contextlib.redirect_stdout(out_buf):
                rc_mut = cli.main(["roundtrip", "--root", str(src), "--archive", str(mut_arc), "--restore-dir", str(mut_res), "--report", str(mut_rep)])
        self.assertEqual(rc_mut, mf.EXIT_INCOMPLETE)
        rep_mut = json.loads(mut_rep.read_text(encoding="utf-8"))
        self.assertFalse(rep_mut["source_unchanged"])
        self.assertFalse(rep_mut["full_volume_equivalence_eligible"])

    def test_manifest_structural_and_semantic_integrity(self) -> None:
        src = self.base / "sem_src"
        src.mkdir()
        (src / "doc.txt").write_text("hello", encoding="utf-8")
        (src / "sub").mkdir()
        os.symlink("doc.txt", src / "lnk")
        base_doc = mf.build_manifest(src)

        mutations = []
        # 1. Missing entries_sha256 on complete manifest
        d1 = json.loads(json.dumps(base_doc))
        del d1["entries_sha256"]
        mutations.append(("missing_entries_sha256", d1))
        # 2. summary.unreadable=1 while complete=True
        d2 = json.loads(json.dumps(base_doc))
        d2["summary"]["unreadable"] = 1
        mutations.append(("unreadable_with_complete", d2))
        # 3. summary.files=9999 inconsistent with entries
        d3 = json.loads(json.dumps(base_doc))
        d3["summary"]["files"] = 9999
        mutations.append(("summary_files_mismatch", d3))
        # 4. Removed mode field (must raise PreservationError, not KeyError)
        d4 = json.loads(json.dumps(base_doc))
        del d4["entries"][0]["mode"]
        mutations.append(("missing_mode", d4))
        # 5. bool schema_version=True
        d5 = json.loads(json.dumps(base_doc))
        d5["schema_version"] = True
        mutations.append(("bool_schema_version", d5))
        # 6. complete=False with non-null entries_sha256
        d6 = json.loads(json.dumps(base_doc))
        d6["complete"] = False
        d6["restorable"] = False
        d6["summary"]["unreadable"] = 1
        d6["summary"]["issue_count"] = 1
        d6["issues"] = [{"code": "x", "kind": "unreadable", "path_ref": "a", "error": "EACCES"}]
        mutations.append(("incomplete_with_hash", d6))
        # 7. File entry with non-null link_target
        d7 = json.loads(json.dumps(base_doc))
        for e in d7["entries"]:
            if e["type"] == "file":
                e["link_target"] = "bogus"
        d7["entries_sha256"] = mf.compute_entries_sha256(d7["entries"])
        mutations.append(("file_with_link_target", d7))
        # 8. Inconsistent mtime_s vs mtime_ns
        d8 = json.loads(json.dumps(base_doc))
        d8["entries"][0]["mtime_s"] += 1
        d8["entries_sha256"] = mf.compute_entries_sha256(d8["entries"])
        mutations.append(("mtime_s_ns_mismatch", d8))
        # 9. Second-precision entry with nonzero subsecond mtime_ns
        d9 = json.loads(json.dumps(base_doc))
        d9["mtime_precision"] = "s"
        d9["root_metadata"]["mtime_precision"] = "s"
        d9["root_metadata"]["mtime_ns"] = d9["root_metadata"]["mtime_s"] * 1_000_000_000
        d9["root_metadata_sha256"] = mf.compute_root_metadata_sha256(d9["root_metadata"])
        for e in d9["entries"]:
            e["mtime_precision"] = "s"
            e["mtime_ns"] = e["mtime_s"] * 1_000_000_000 + 123
        d9["entries_sha256"] = mf.compute_entries_sha256(d9["entries"])
        mutations.append(("sec_prec_with_subsec", d9))
        # 10. Non-null fs_info on archive manifest
        arc = self.base / "sem.tar"
        ar.create_archive(src, arc)
        arch_doc = ar.validate_archive(arc, redact_paths=False, return_raw_manifest=True)["archive_manifest"]
        d10 = json.loads(json.dumps(arch_doc))
        d10["entries"][0]["fs_info"]["ino"] = 123
        mutations.append(("archive_with_fs_info", d10))
        # 11. Partial uid/gid pair (int, None)
        d11 = json.loads(json.dumps(base_doc))
        d11["ownership_supported"] = False
        d11["entries"][0]["gid"] = None
        d11["entries_sha256"] = mf.compute_entries_sha256(d11["entries"])
        mutations.append(("partial_uid_gid", d11))

        for name, bad in mutations:
            with self.subTest(case=name):
                with self.assertRaises(mf.PreservationError):
                    mf.validate_manifest_document(bad)
                with self.assertRaises(mf.PreservationError):
                    cmp.compare_manifests(base_doc, bad)

        # CLI compare returns structured error with empty stderr (no traceback).
        bad_file = self.base / "bad_manifest.json"
        good_file = self.base / "good_manifest.json"
        bad_file.write_text(json.dumps(d4), encoding="utf-8")
        good_file.write_text(json.dumps(base_doc), encoding="utf-8")
        out_buf, err_buf = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            rc = cli.main(["compare", "--left", str(good_file), "--right", str(bad_file)])
        self.assertEqual(rc, mf.EXIT_DIFF_OR_INVALID)
        self.assertEqual(err_buf.getvalue(), "")
        self.assertEqual(json.loads(out_buf.getvalue())["error"], "manifest_invalid")

    def test_ownership_verification_states_and_no_silent_downgrade(self) -> None:
        src = self.base / "own_src"
        src.mkdir()
        (src / "file.txt").write_text("abc", encoding="utf-8")
        m_ok = mf.build_manifest(src)

        # 1. Verified equal.
        eq = cmp.compare_manifests(m_ok, json.loads(json.dumps(m_ok)))
        self.assertEqual(eq["ownership_verification"], cmp.OWNERSHIP_VERIFIED_EQUAL)
        self.assertEqual(eq["classification"], cmp.STATUS_VERIFIED_EQUAL)
        self.assertTrue(eq["mandatory_equal"])

        # 2. Verified different UID.
        m_diff = json.loads(json.dumps(m_ok))
        m_diff["entries"][0]["uid"] += 1
        m_diff["entries_sha256"] = mf.compute_entries_sha256(m_diff["entries"])
        rep_diff = cmp.compare_manifests(m_ok, m_diff)
        self.assertEqual(rep_diff["ownership_verification"], cmp.OWNERSHIP_VERIFIED_DIFF)
        self.assertEqual(rep_diff["classification"], cmp.STATUS_CONFIRMED_DIFF)
        self.assertFalse(rep_diff["mandatory_equal"])

        # 3. Contradictory: UID modified AND ownership_supported=false with recomputed hash.
        m_contra = json.loads(json.dumps(m_diff))
        m_contra["ownership_supported"] = False
        m_contra["entries_sha256"] = mf.compute_entries_sha256(m_contra["entries"])
        rep_contra = cmp.compare_manifests(m_ok, m_contra)
        self.assertEqual(rep_contra["ownership_verification"], cmp.OWNERSHIP_CONTRADICTORY)
        self.assertEqual(rep_contra["classification"], cmp.STATUS_INCOMPLETE)
        self.assertFalse(rep_contra["mandatory_equal"])
        self.assertEqual({d["field"] for d in rep_contra["differences"]["confirmed"]}, {"uid"})

        # 4. Genuinely unsupported ownership (ownership_supported=false, root and entry uid=gid=null).
        m_unsup = json.loads(json.dumps(m_ok))
        m_unsup["ownership_supported"] = False
        m_unsup["root_metadata"]["uid"] = None
        m_unsup["root_metadata"]["gid"] = None
        m_unsup["root_metadata_sha256"] = mf.compute_root_metadata_sha256(m_unsup["root_metadata"])
        for e in m_unsup["entries"]:
            e["uid"] = None
            e["gid"] = None
        m_unsup["entries_sha256"] = mf.compute_entries_sha256(m_unsup["entries"])
        rep_unsup = cmp.compare_manifests(m_ok, m_unsup)
        self.assertEqual(rep_unsup["ownership_verification"], cmp.OWNERSHIP_UNSUPPORTED)
        self.assertEqual(rep_unsup["classification"], cmp.STATUS_INCOMPLETE)
        self.assertFalse(rep_unsup["mandatory_equal"])
        self.assertEqual(cmp.exit_code_for_classification(rep_unsup["classification"]), mf.EXIT_INCOMPLETE)

        # 5. Invalid declaration: ownership_supported=true while uid/gid are null.
        m_bad_own = json.loads(json.dumps(m_unsup))
        m_bad_own["ownership_supported"] = True
        with self.assertRaises(mf.PreservationError):
            mf.validate_manifest_document(m_bad_own)

    def test_privacy_redaction_manifest_and_symlink_targets(self) -> None:
        sentinel_file = "SENTINEL_FILENAME_991.txt"
        sentinel_t1 = "SENTINEL_TARGET_882.txt"
        sentinel_t2 = "SENTINEL_TARGET_773.txt"
        src1 = self.base / "priv_src1"
        src2 = self.base / "priv_src2"
        src1.mkdir()
        src2.mkdir()
        (src1 / sentinel_file).write_text("x", encoding="utf-8")
        (src2 / sentinel_file).write_text("x", encoding="utf-8")
        os.symlink(sentinel_t1, src1 / "lnk_name")
        os.symlink(sentinel_t2, src2 / "lnk_name")

        # CLI manifest --redact-paths writes sanitized_report manifest (non-restorable) with zero sentinels.
        red_out = self.base / "redacted.manifest.json"
        out_buf, err_buf = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            rc = cli.main(["manifest", "--root", str(src1), "--out", str(red_out), "--redact-paths"])
        self.assertEqual(rc, mf.EXIT_OK)
        raw_red = red_out.read_text(encoding="utf-8")
        red_doc = mf.load_manifest(red_out)
        self.assertEqual(red_doc["manifest_mode"], mf.MANIFEST_MODE_SANITIZED)
        self.assertTrue(red_doc["paths_redacted"])
        self.assertFalse(red_doc["restorable"])
        for blob in (raw_red, out_buf.getvalue(), err_buf.getvalue()):
            for tok in (sentinel_file, sentinel_t1, "lnk_name"):
                self.assertNotIn(tok, blob)

        # Compare two operational manifests with default redaction -> detects link_target diff without leaking target!
        m1_op = mf.build_manifest(src1, redact_paths=False)
        m2_op = mf.build_manifest(src2, redact_paths=False)
        f1 = self.base / "op1.json"
        f2 = self.base / "op2.json"
        rep_out = self.base / "cmp_red.json"
        f1.write_text(json.dumps(m1_op), encoding="utf-8")
        f2.write_text(json.dumps(m2_op), encoding="utf-8")
        out_buf2, err_buf2 = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out_buf2), contextlib.redirect_stderr(err_buf2):
            rc2 = cli.main(["compare", "--left", str(f1), "--right", str(f2), "--out", str(rep_out)])
        self.assertEqual(rc2, mf.EXIT_DIFF_OR_INVALID)
        rep_text = rep_out.read_text(encoding="utf-8")
        rep_data = json.loads(rep_text)
        diff_fields = {d["field"] for d in rep_data["differences"]["confirmed"]}
        self.assertIn("link_target", diff_fields)
        for blob in (rep_text, out_buf2.getvalue(), err_buf2.getvalue()):
            for tok in (sentinel_file, sentinel_t1, sentinel_t2, "lnk_name"):
                self.assertNotIn(tok, blob)

        # Comparing operational against sanitized_report is refused.
        with contextlib.redirect_stdout(io.StringIO()):
            rc3 = cli.main(["compare", "--left", str(f1), "--right", str(red_out)])
        self.assertEqual(rc3, mf.EXIT_REFUSED)

        # Tampered sanitized_report containing a raw filename is rejected.
        bad_red = json.loads(raw_red)
        bad_red["entries"][0]["path"] = sentinel_file
        bad_red["entries_sha256"] = mf.compute_entries_sha256(bad_red["entries"])
        with self.assertRaises(mf.PreservationError):
            mf.validate_manifest_document(bad_red)

    def test_cli_ustar_and_pax_roundtrip_end_to_end(self) -> None:
        src = self.base / "rt_rich_src"
        _make_rich_tree(src, ns_mtime=1_700_000_000_456_789_000)

        # PAX roundtrip succeeds (exit 0) and preserves exact nanoseconds.
        pax_arc = self.base / "rt_pax.tar"
        pax_res = self.base / "rt_pax_dir"
        pax_rep = self.base / "rt_pax_rep.json"
        out_pax = io.StringIO()
        with contextlib.redirect_stdout(out_pax):
            rc_pax = cli.main([
                "roundtrip", "--root", str(src), "--archive", str(pax_arc),
                "--restore-dir", str(pax_res), "--report", str(pax_rep), "--format", "pax",
            ])
        self.assertEqual(rc_pax, mf.EXIT_OK)
        pax_doc = json.loads(pax_rep.read_text(encoding="utf-8"))
        self.assertTrue(pax_doc["source_unchanged"])
        self.assertEqual(pax_doc["archive_mtime_precision"], "ns")
        self.assertIn(pax_doc["comparison"]["classification"], (cmp.STATUS_VERIFIED_EQUAL, cmp.STATUS_INFO_DIFF))

        # USTAR roundtrip reports expected_archive_precision_loss (exit 4), NOT manifest_hash_mismatch.
        ustar_arc = self.base / "rt_ustar.tar"
        ustar_res = self.base / "rt_ustar_dir"
        ustar_rep = self.base / "rt_ustar_rep.json"
        out_ustar, err_ustar = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out_ustar), contextlib.redirect_stderr(err_ustar):
            rc_ustar = cli.main([
                "roundtrip", "--root", str(src), "--archive", str(ustar_arc),
                "--restore-dir", str(ustar_res), "--report", str(ustar_rep), "--format", "ustar",
            ])
        self.assertEqual(rc_ustar, mf.EXIT_PRECISION_OR_UNSUPPORTED)
        self.assertEqual(err_ustar.getvalue(), "")
        ustar_doc = json.loads(ustar_rep.read_text(encoding="utf-8"))
        self.assertTrue(ustar_doc["source_unchanged"])
        self.assertEqual(ustar_doc["archive_mtime_precision"], "s")
        self.assertEqual(ustar_doc["comparison"]["classification"], cmp.STATUS_PRECISION_LOSS)
        self.assertFalse(ustar_doc["comparison"]["mandatory_equal"])
        self.assertGreater(ustar_doc["comparison"]["counts"]["expected_archive_precision_loss"], 0)

        # Validate CLI against operational source manifest also returns exit 4 for ustar.
        src_man = self.base / "rt_rich.manifest.json"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["manifest", "--root", str(src), "--out", str(src_man)]), mf.EXIT_OK)
        with contextlib.redirect_stdout(io.StringIO()):
            rc_val_u = cli.main(["validate", "--archive", str(ustar_arc), "--expected-manifest", str(src_man)])
        self.assertEqual(rc_val_u, mf.EXIT_PRECISION_OR_UNSUPPORTED)

        # Nonzero fractional subsecond diff MUST remain confirmed_difference even under archive_mtime_precision="s".
        m_src = mf.build_manifest(src)
        m_nonzero = json.loads(json.dumps(m_src))
        for e in m_nonzero["entries"]:
            e["mtime_ns"] = e["mtime_s"] * 1_000_000_000 + 500
        m_nonzero["entries_sha256"] = mf.compute_entries_sha256(m_nonzero["entries"])
        rep_nz = cmp.compare_manifests(m_src, m_nonzero, archive_mtime_precision="s")
        self.assertEqual(rep_nz["classification"], cmp.STATUS_CONFIRMED_DIFF)

        # Zero fractional subseconds under PAX ("ns") MUST remain confirmed_difference.
        m_trunc = json.loads(json.dumps(m_src))
        for e in m_trunc["entries"]:
            e["mtime_ns"] = e["mtime_s"] * 1_000_000_000
        m_trunc["entries_sha256"] = mf.compute_entries_sha256(m_trunc["entries"])
        rep_pax_diff = cmp.compare_manifests(m_src, m_trunc, archive_mtime_precision="ns")
        self.assertEqual(rep_pax_diff["classification"], cmp.STATUS_CONFIRMED_DIFF)

    def test_root_metadata_equivalence_and_policies(self) -> None:
        # 1. Source root 0755 vs newly created private restore root 0700 (PAX roundtrip).
        src = self.base / "root_src"
        _make_rich_tree(src, ns_mtime=1_700_000_000_250_000_000)
        os.chmod(src, 0o755)
        arc = self.base / "root_pax.tar"
        res_new = self.base / "root_restore_new"
        rep_new = self.base / "root_rep_new.json"
        with contextlib.redirect_stdout(io.StringIO()):
            rc_default = cli.main([
                "roundtrip", "--root", str(src), "--archive", str(arc),
                "--restore-dir", str(res_new), "--report", str(rep_new), "--format", "pax",
            ])
        self.assertEqual(rc_default, mf.EXIT_OK)
        doc_new = json.loads(rep_new.read_text(encoding="utf-8"))
        self.assertTrue(doc_new["archive_content_equal"])
        self.assertEqual(doc_new["root_equivalence"], cmp.ROOT_EQUIV_VERIFIED_DIFF)
        self.assertFalse(doc_new["full_volume_equivalence_eligible"])
        self.assertEqual(doc_new["comparison"]["root_differences"]["mandatory"], [{"field": "mode", "left": "0755", "right": "0700"}])
        # Neither source nor newly created restrictive restore dir is auto-chmodded.
        self.assertEqual(os.lstat(src).st_mode & 0o7777, 0o755)
        self.assertEqual(os.lstat(res_new).st_mode & 0o7777, 0o700)

        # With --require-root-equivalence, 0755 -> 0700 fails closed (exit 1).
        with contextlib.redirect_stdout(io.StringIO()):
            rc_req_fail = cli.main([
                "roundtrip", "--root", str(src), "--archive", str(self.base / "root_pax2.tar"),
                "--restore-dir", str(self.base / "root_restore_new2"), "--format", "pax",
                "--require-root-equivalence",
            ])
        self.assertEqual(rc_req_fail, mf.EXIT_DIFF_OR_INVALID)

        # 2. Matching pre-created empty restore root 0755 -> full_volume_equivalence_eligible=True (exit 0).
        res_match = self.base / "root_restore_0755"
        res_match.mkdir(mode=0o755)
        os.chmod(res_match, 0o755)
        rep_match = self.base / "root_rep_match.json"
        with contextlib.redirect_stdout(io.StringIO()):
            rc_match = cli.main([
                "roundtrip", "--root", str(src), "--archive", str(self.base / "root_pax_m.tar"),
                "--restore-dir", str(res_match), "--report", str(rep_match), "--format", "pax",
                "--require-root-equivalence",
            ])
        self.assertEqual(rc_match, mf.EXIT_OK)
        doc_match = json.loads(rep_match.read_text(encoding="utf-8"))
        self.assertTrue(doc_match["archive_content_equal"])
        self.assertEqual(doc_match["root_equivalence"], cmp.ROOT_EQUIV_VERIFIED_EQUAL)
        self.assertTrue(doc_match["full_volume_equivalence_eligible"])
        self.assertFalse(doc_match["comparison"]["application_equivalence_established"])

        # 3. Root-only permission change preserves entries_sha256 but changes root_metadata_sha256.
        m_0755 = mf.build_manifest(src)
        os.chmod(src, 0o750)
        m_0750 = mf.build_manifest(src)
        self.assertEqual(m_0755["entries_sha256"], m_0750["entries_sha256"])
        self.assertNotEqual(m_0755["root_metadata_sha256"], m_0750["root_metadata_sha256"])
        r_chmod = cmp.compare_manifests(m_0755, m_0750)
        self.assertTrue(r_chmod["archive_content_equal"])
        self.assertEqual(r_chmod["root_equivalence"], cmp.ROOT_EQUIV_VERIFIED_DIFF)
        self.assertFalse(r_chmod["full_volume_equivalence_eligible"])
        self.assertEqual(cmp.exit_code_for_report(r_chmod, require_root_equivalence=True), mf.EXIT_DIFF_OR_INVALID)
        os.chmod(src, 0o755)

        # 4. Root mtime change is observational under documented policy.
        m_rmtime = json.loads(json.dumps(m_0755))
        m_rmtime["root_metadata"]["mtime_ns"] += 5_000_000
        m_rmtime["root_metadata_sha256"] = mf.compute_root_metadata_sha256(m_rmtime["root_metadata"])
        r_rmtime = cmp.compare_manifests(m_0755, m_rmtime)
        self.assertEqual(r_rmtime["root_equivalence"], cmp.ROOT_EQUIV_VERIFIED_EQUAL)
        self.assertTrue(r_rmtime["full_volume_equivalence_eligible"])
        self.assertEqual(r_rmtime["root_mtime_status"], "different")

        # 5. Source immutability catches root-only chmod during roundtrip.
        real_extract = ar.extract_archive_safe

        def extract_then_chmod_src(archive_path, dest_dir, **kwargs):
            res = real_extract(archive_path, dest_dir, **kwargs)
            os.chmod(src, 0o750)
            return res

        rep_src_mod = self.base / "root_src_mod.json"
        with mock.patch.object(ar, "extract_archive_safe", side_effect=extract_then_chmod_src):
            with contextlib.redirect_stdout(io.StringIO()):
                rc_src_mod = cli.main([
                    "roundtrip", "--root", str(src), "--archive", str(self.base / "root_sm.tar"),
                    "--restore-dir", str(self.base / "root_sm_dir"), "--report", str(rep_src_mod),
                ])
        self.assertEqual(rc_src_mod, mf.EXIT_INCOMPLETE)
        doc_src_mod = json.loads(rep_src_mod.read_text(encoding="utf-8"))
        self.assertFalse(doc_src_mod["source_unchanged"])
        self.assertFalse(doc_src_mod["full_volume_equivalence_eligible"])
        os.chmod(src, 0o755)

        # 6. Archive validation has no root_metadata -> --require-root-equivalence fails closed (exit 3).
        src_man = self.base / "root_src.json"
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["manifest", "--root", str(src), "--out", str(src_man)])
        with contextlib.redirect_stdout(io.StringIO()):
            rc_val_req = cli.main([
                "validate", "--archive", str(arc), "--expected-manifest", str(src_man),
                "--require-root-equivalence",
            ])
        self.assertEqual(rc_val_req, mf.EXIT_INCOMPLETE)

        # 7. Unavailable / unsupported / contradictory root ownership never grants full equivalence.
        m_unsup = json.loads(json.dumps(m_0755))
        m_unsup["ownership_supported"] = False
        m_unsup["root_metadata"]["uid"] = None
        m_unsup["root_metadata"]["gid"] = None
        m_unsup["root_metadata_sha256"] = mf.compute_root_metadata_sha256(m_unsup["root_metadata"])
        for e in m_unsup["entries"]:
            e["uid"] = None
            e["gid"] = None
        m_unsup["entries_sha256"] = mf.compute_entries_sha256(m_unsup["entries"])
        r_unsup = cmp.compare_manifests(m_0755, m_unsup)
        self.assertEqual(r_unsup["root_equivalence"], cmp.ROOT_EQUIV_UNSUPPORTED)
        self.assertFalse(r_unsup["full_volume_equivalence_eligible"])

        m_contra = json.loads(json.dumps(m_0755))
        m_contra["ownership_supported"] = False
        m_contra["root_metadata"]["uid"] += 1
        m_contra["root_metadata_sha256"] = mf.compute_root_metadata_sha256(m_contra["root_metadata"])
        r_contra = cmp.compare_manifests(m_0755, m_contra)
        self.assertEqual(r_contra["root_equivalence"], cmp.ROOT_EQUIV_CONTRADICTORY)
        self.assertFalse(r_contra["full_volume_equivalence_eligible"])
        self.assertEqual({d["field"] for d in r_contra["root_differences"]["mandatory"]}, {"uid"})

        # 8. Empty roots (matching vs differing mode).
        e1 = self.base / "empty_a"
        e2 = self.base / "empty_b"
        e1.mkdir(mode=0o755)
        e2.mkdir(mode=0o755)
        os.chmod(e1, 0o755)
        os.chmod(e2, 0o755)
        r_empty_eq = cmp.compare_manifests(mf.build_manifest(e1), mf.build_manifest(e2))
        self.assertEqual(r_empty_eq["root_equivalence"], cmp.ROOT_EQUIV_VERIFIED_EQUAL)
        self.assertTrue(r_empty_eq["full_volume_equivalence_eligible"])
        os.chmod(e2, 0o700)
        r_empty_diff = cmp.compare_manifests(mf.build_manifest(e1), mf.build_manifest(e2))
        self.assertTrue(r_empty_diff["archive_content_equal"])
        self.assertEqual(r_empty_diff["root_equivalence"], cmp.ROOT_EQUIV_VERIFIED_DIFF)
        self.assertFalse(r_empty_diff["full_volume_equivalence_eligible"])

        # 9. USTAR with matching 0700 root: nanosecond source -> exit 4; whole-second source -> exit 0 & full equiv.
        u_ns = self.base / "u_ns"
        u_ns.mkdir(mode=0o700)
        os.chmod(u_ns, 0o700)
        (u_ns / "f.txt").write_text("x", encoding="utf-8")
        os.utime(u_ns / "f.txt", ns=(1_700_000_000_400_000_000, 1_700_000_000_400_000_000))
        rep_u_ns = self.base / "u_ns_rep.json"
        with contextlib.redirect_stdout(io.StringIO()):
            rc_u_ns = cli.main([
                "roundtrip", "--root", str(u_ns), "--archive", str(self.base / "u_ns.tar"),
                "--restore-dir", str(self.base / "u_ns_r"), "--report", str(rep_u_ns), "--format", "ustar",
            ])
        self.assertEqual(rc_u_ns, mf.EXIT_PRECISION_OR_UNSUPPORTED)
        doc_u_ns = json.loads(rep_u_ns.read_text(encoding="utf-8"))
        self.assertFalse(doc_u_ns["archive_content_equal"])
        self.assertEqual(doc_u_ns["root_equivalence"], cmp.ROOT_EQUIV_VERIFIED_EQUAL)
        self.assertFalse(doc_u_ns["full_volume_equivalence_eligible"])

        u_sec = self.base / "u_sec"
        u_sec.mkdir(mode=0o700)
        os.chmod(u_sec, 0o700)
        (u_sec / "f.txt").write_text("x", encoding="utf-8")
        os.utime(u_sec / "f.txt", ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
        rep_u_sec = self.base / "u_sec_rep.json"
        with contextlib.redirect_stdout(io.StringIO()):
            rc_u_sec = cli.main([
                "roundtrip", "--root", str(u_sec), "--archive", str(self.base / "u_sec.tar"),
                "--restore-dir", str(self.base / "u_sec_r"), "--report", str(rep_u_sec), "--format", "ustar",
                "--require-root-equivalence",
            ])
        self.assertEqual(rc_u_sec, mf.EXIT_OK)
        self.assertTrue(json.loads(rep_u_sec.read_text(encoding="utf-8"))["full_volume_equivalence_eligible"])

        # 10. Schema v1 rejected cleanly; tampered root_metadata.mode caught by root_metadata_sha256.
        v1_doc = json.loads(json.dumps(m_0755))
        v1_doc["schema_version"] = 1
        with self.assertRaises(mf.PreservationError) as ctx_v1:
            mf.validate_manifest_document(v1_doc)
        self.assertEqual(ctx_v1.exception.code, "manifest_schema_unsupported")

        bad_root = json.loads(json.dumps(m_0755))
        bad_root["root_metadata"]["mode"] = "0700"
        with self.assertRaises(mf.PreservationError) as ctx_rm:
            mf.validate_manifest_document(bad_root)
        self.assertEqual(ctx_rm.exception.code, "manifest_hash_mismatch")

    def test_privacy_contract_end_to_end_all_artifacts(self) -> None:
        s_file = "SENTINEL_FILE_301.txt"
        s_tgt1 = "SENTINEL_TARGET_302.txt"
        s_tgt2 = "SENTINEL_TARGET_309.txt"
        s_body = "SENTINEL_CONTENT_303"
        s_label = "SENTINEL_LABEL_304"

        src1 = self.base / "pc_src1"
        src2 = self.base / "pc_src2"
        src1.mkdir()
        src2.mkdir()
        (src1 / s_file).write_text(s_body, encoding="utf-8")
        (src2 / s_file).write_text(s_body, encoding="utf-8")
        os.symlink(s_tgt1, src1 / "lnk_pc")
        os.symlink(s_tgt2, src2 / "lnk_pc")

        # archive --show-paths is removed so callers cannot assume it alters --manifest-out.
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as ctx_flag:
                cli.main(["archive", "--root", str(src1), "--out", str(self.base / "nope.tar"), "--show-paths"])
        self.assertEqual(ctx_flag.exception.code, 2)

        # archive --manifest-out: stdout/stderr carry zero sentinels; private tar & op manifest carry raw paths.
        arc = self.base / "pc.tar"
        op_man = self.base / "pc_op.json"
        out_a, err_a = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out_a), contextlib.redirect_stderr(err_a):
            rc_a = cli.main(["archive", "--root", str(src1), "--out", str(arc), "--manifest-out", str(op_man), "--label", s_label])
        self.assertEqual(rc_a, mf.EXIT_OK)
        arc_stdout = json.loads(out_a.getvalue())
        self.assertEqual(arc_stdout["archive_privacy_class"], "private_evidence")
        self.assertEqual(arc_stdout["manifest_privacy_class"], "private_evidence")
        self.assertEqual(arc_stdout["manifest_mode"], mf.MANIFEST_MODE_OPERATIONAL)
        for blob in (out_a.getvalue(), err_a.getvalue()):
            for tok in (s_file, s_tgt1, s_body, s_label, "lnk_pc"):
                self.assertNotIn(tok, blob)
        op_text = op_man.read_text(encoding="utf-8")
        for tok in (s_file, s_tgt1, s_label):
            self.assertIn(tok, op_text)
        tar_raw = arc.read_bytes()
        for tok in (s_file.encode(), s_tgt1.encode(), s_body.encode()):
            self.assertIn(tok, tar_raw)

        # manifest --redact-paths: zero path/target/content sentinels; source_label remains verbatim (documented).
        red_man = self.base / "pc_red.json"
        out_m, err_m = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out_m), contextlib.redirect_stderr(err_m):
            rc_m = cli.main(["manifest", "--root", str(src1), "--out", str(red_man), "--redact-paths", "--label", s_label])
        self.assertEqual(rc_m, mf.EXIT_OK)
        red_text = red_man.read_text(encoding="utf-8")
        for blob in (red_text, out_m.getvalue(), err_m.getvalue()):
            for tok in (s_file, s_tgt1, s_body, "lnk_pc"):
                self.assertNotIn(tok, blob)
        self.assertIn(s_label, red_text)
        self.assertNotIn(s_label, out_m.getvalue())

        # validate, compare, roundtrip default redacted outputs have zero sentinels.
        op_man2 = self.base / "pc_op2.json"
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main(["manifest", "--root", str(src2), "--out", str(op_man2), "--label", s_label])

        val_rep = self.base / "pc_val.json"
        out_v, err_v = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out_v), contextlib.redirect_stderr(err_v):
            rc_v = cli.main(["validate", "--archive", str(arc), "--expected-manifest", str(op_man), "--out", str(val_rep)])
        self.assertEqual(rc_v, mf.EXIT_OK)
        for blob in (val_rep.read_text(encoding="utf-8"), out_v.getvalue(), err_v.getvalue()):
            for tok in (s_file, s_tgt1, s_body, s_label, "lnk_pc"):
                self.assertNotIn(tok, blob)

        cmp_rep = self.base / "pc_cmp.json"
        out_c, err_c = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out_c), contextlib.redirect_stderr(err_c):
            rc_c = cli.main(["compare", "--left", str(op_man), "--right", str(op_man2), "--out", str(cmp_rep)])
        self.assertEqual(rc_c, mf.EXIT_DIFF_OR_INVALID)
        for blob in (cmp_rep.read_text(encoding="utf-8"), out_c.getvalue(), err_c.getvalue()):
            for tok in (s_file, s_tgt1, s_tgt2, s_body, s_label, "lnk_pc"):
                self.assertNotIn(tok, blob)

        # --show-paths on compare intentionally reveals raw paths and symlink targets (not content/label).
        out_cs = io.StringIO()
        with contextlib.redirect_stdout(out_cs):
            self.assertEqual(cli.main(["compare", "--left", str(op_man), "--right", str(op_man2), "--show-paths"]), mf.EXIT_DIFF_OR_INVALID)
        self.assertIn(s_tgt1, out_cs.getvalue())
        self.assertIn(s_tgt2, out_cs.getvalue())
        self.assertNotIn(s_body, out_cs.getvalue())
        self.assertNotIn(s_label, out_cs.getvalue())

        rt_rep = self.base / "pc_rt.json"
        out_r, err_r = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out_r), contextlib.redirect_stderr(err_r):
            rc_r = cli.main(["roundtrip", "--root", str(src1), "--archive", str(self.base / "pc_rt.tar"), "--restore-dir", str(self.base / "pc_rt_dir"), "--report", str(rt_rep), "--label", s_label])
        self.assertEqual(rc_r, mf.EXIT_OK)
        for blob in (rt_rep.read_text(encoding="utf-8"), out_r.getvalue(), err_r.getvalue()):
            for tok in (s_file, s_tgt1, s_body, s_label, "lnk_pc"):
                self.assertNotIn(tok, blob)

    def test_validate_strict_flag_requires_expected_manifest_and_precedence(self) -> None:
        src = self.base / "vs_src"
        src.mkdir(mode=0o700)
        os.chmod(src, 0o700)
        (src / "a.txt").write_text("alpha", encoding="utf-8")
        arc = self.base / "vs.tar"
        src_man = self.base / "vs_src.json"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(
                cli.main(["archive", "--root", str(src), "--out", str(arc), "--manifest-out", str(src_man)]),
                mf.EXIT_OK,
            )

        # 1. --require-root-equivalence without --expected-manifest MUST fail closed (exit 2), no --out written.
        blocked_out = self.base / "vs_blocked.json"
        out_strict = io.StringIO()
        with contextlib.redirect_stdout(out_strict):
            rc_strict = cli.main([
                "validate", "--archive", str(arc), "--require-root-equivalence", "--out", str(blocked_out),
            ])
        self.assertEqual(rc_strict, mf.EXIT_REFUSED)
        self.assertFalse(blocked_out.exists())
        self.assertEqual(json.loads(out_strict.getvalue())["error"], "require_root_equivalence_requires_expected_manifest")

        # 2. Ordinary archive-only validation still exits 0 and reports unverified root equivalence.
        val_out = self.base / "vs_plain.json"
        out_plain = io.StringIO()
        with contextlib.redirect_stdout(out_plain):
            rc_plain = cli.main(["validate", "--archive", str(arc), "--out", str(val_out)])
        self.assertEqual(rc_plain, mf.EXIT_OK)
        self.assertEqual(out_plain.getvalue(), val_out.read_text(encoding="utf-8"))
        plain_doc = json.loads(out_plain.getvalue())
        self.assertTrue(plain_doc["valid"])
        self.assertFalse(plain_doc["full_volume_equivalence_eligible"])
        self.assertFalse(plain_doc["root_equivalence_checked"])

        # 3. With --expected-manifest on valid archive (no root metadata) -> exit 3 (unavailable).
        out_req_ok = io.StringIO()
        with contextlib.redirect_stdout(out_req_ok):
            rc_req_ok = cli.main([
                "validate", "--archive", str(arc), "--expected-manifest", str(src_man),
                "--require-root-equivalence",
            ])
        self.assertEqual(rc_req_ok, mf.EXIT_INCOMPLETE)
        req_doc = json.loads(out_req_ok.getvalue())
        self.assertTrue(req_doc["root_equivalence_checked"])
        self.assertFalse(req_doc["full_volume_equivalence_eligible"])

        # 4. Precedence preserved when --expected-manifest AND --require-root-equivalence are both given:
        #    malformed archive -> exit 1; unsupported FIFO -> exit 4; confirmed content diff -> exit 1.
        bad_tar = self.base / "vs_bad.tar"
        bad_tar.write_bytes(b"corrupt" * 100)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(
                cli.main(["validate", "--archive", str(bad_tar), "--expected-manifest", str(src_man), "--require-root-equivalence"]),
                mf.EXIT_DIFF_OR_INVALID,
            )

        fifo_tar = _write_custom_tar(self.base / "vs_fifo.tar", lambda tf: _add_fifo(tf, "pipe"))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(
                cli.main(["validate", "--archive", str(fifo_tar), "--expected-manifest", str(src_man), "--require-root-equivalence"]),
                mf.EXIT_PRECISION_OR_UNSUPPORTED,
            )

        diff_src = self.base / "vs_diff_src"
        diff_src.mkdir()
        (diff_src / "a.txt").write_text("DIFFERENT", encoding="utf-8")
        diff_tar = self.base / "vs_diff.tar"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["archive", "--root", str(diff_src), "--out", str(diff_tar)]), mf.EXIT_OK)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(
                cli.main(["validate", "--archive", str(diff_tar), "--expected-manifest", str(src_man), "--require-root-equivalence"]),
                mf.EXIT_DIFF_OR_INVALID,
            )

    def test_roundtrip_eligibility_requires_source_immutability_and_consistency(self) -> None:
        real_extract = ar.extract_archive_safe

        # 1. Exact reviewer reproduction: source 0700 -> restored 0700, then source chmod 0755 post-extract.
        s1 = self.base / "re_s1"
        s1.mkdir(mode=0o700)
        os.chmod(s1, 0o700)
        (s1 / "f.txt").write_text("payload", encoding="utf-8")
        os.utime(s1 / "f.txt", ns=(1_700_000_000_200_000_000, 1_700_000_000_200_000_000))
        rep1 = self.base / "re_rep1.json"
        out1 = io.StringIO()

        def extract_then_chmod_root(archive_path, dest_dir, **kwargs):
            res = real_extract(archive_path, dest_dir, **kwargs)
            os.chmod(s1, 0o755)
            return res

        with mock.patch.object(ar, "extract_archive_safe", side_effect=extract_then_chmod_root):
            with contextlib.redirect_stdout(out1):
                rc1 = cli.main([
                    "roundtrip", "--root", str(s1), "--archive", str(self.base / "re1.tar"),
                    "--restore-dir", str(self.base / "re1_dst"), "--report", str(rep1),
                    "--format", "pax", "--require-root-equivalence",
                ])
        self.assertEqual(rc1, mf.EXIT_INCOMPLETE)
        self.assertEqual(out1.getvalue(), rep1.read_text(encoding="utf-8"))
        d1 = json.loads(out1.getvalue())
        self.assertFalse(d1["source_unchanged"])
        self.assertFalse(d1["full_volume_equivalence_eligible"])
        # Truthful nested original-vs-restored snapshot comparison remains intact.
        self.assertTrue(d1["comparison"]["full_volume_equivalence_eligible"])
        self.assertTrue(d1["snapshot_comparison_full_volume_eligible"])
        self.assertIn("source_root_metadata_changed_during_roundtrip", d1["source_immutability_reasons"])
        self.assertIn("source_immutability_not_preserved", d1["operation_ineligible_reasons"])

        # 2. File-content mutation after extraction.
        s2 = self.base / "re_s2"
        s2.mkdir(mode=0o700)
        os.chmod(s2, 0o700)
        (s2 / "f.txt").write_text("before", encoding="utf-8")
        rep2 = self.base / "re_rep2.json"

        def extract_then_edit_file(archive_path, dest_dir, **kwargs):
            res = real_extract(archive_path, dest_dir, **kwargs)
            (s2 / "f.txt").write_text("after-mutation", encoding="utf-8")
            return res

        with mock.patch.object(ar, "extract_archive_safe", side_effect=extract_then_edit_file):
            with contextlib.redirect_stdout(io.StringIO()):
                rc2 = cli.main([
                    "roundtrip", "--root", str(s2), "--archive", str(self.base / "re2.tar"),
                    "--restore-dir", str(self.base / "re2_dst"), "--report", str(rep2),
                    "--format", "pax", "--require-root-equivalence",
                ])
        d2 = json.loads(rep2.read_text(encoding="utf-8"))
        self.assertEqual(rc2, mf.EXIT_INCOMPLETE)
        self.assertFalse(d2["source_unchanged"])
        self.assertFalse(d2["full_volume_equivalence_eligible"])
        self.assertTrue(d2["comparison"]["full_volume_equivalence_eligible"])
        self.assertIn("source_entries_changed_during_roundtrip", d2["source_immutability_reasons"])

        # 3. Incomplete post-operation source inventory (FIFO added after extraction).
        if hasattr(os, "mkfifo"):
            s3 = self.base / "re_s3"
            s3.mkdir(mode=0o700)
            os.chmod(s3, 0o700)
            (s3 / "f.txt").write_text("stable", encoding="utf-8")
            rep3 = self.base / "re_rep3.json"

            def extract_then_add_fifo(archive_path, dest_dir, **kwargs):
                res = real_extract(archive_path, dest_dir, **kwargs)
                os.mkfifo(s3 / "unexpected_pipe")
                return res

            with mock.patch.object(ar, "extract_archive_safe", side_effect=extract_then_add_fifo):
                with contextlib.redirect_stdout(io.StringIO()):
                    rc3 = cli.main([
                        "roundtrip", "--root", str(s3), "--archive", str(self.base / "re3.tar"),
                        "--restore-dir", str(self.base / "re3_dst"), "--report", str(rep3),
                        "--format", "pax", "--require-root-equivalence",
                    ])
            d3 = json.loads(rep3.read_text(encoding="utf-8"))
            self.assertEqual(rc3, mf.EXIT_INCOMPLETE)
            self.assertFalse(d3["source_unchanged"])
            self.assertFalse(d3["full_volume_equivalence_eligible"])
            self.assertIn("source_post_roundtrip_inventory_incomplete", d3["source_immutability_reasons"])

        # 4. Matching source 0700 and restored 0700 -> eligible & exit 0; stdout == saved JSON.
        s4 = self.base / "re_s4"
        s4.mkdir(mode=0o700)
        os.chmod(s4, 0o700)
        (s4 / "f.txt").write_text("clean", encoding="utf-8")
        os.utime(s4 / "f.txt", ns=(1_700_000_000_300_000_000, 1_700_000_000_300_000_000))
        rep4 = self.base / "re_rep4.json"
        out4 = io.StringIO()
        with contextlib.redirect_stdout(out4):
            rc4 = cli.main([
                "roundtrip", "--root", str(s4), "--archive", str(self.base / "re4.tar"),
                "--restore-dir", str(self.base / "re4_dst"), "--report", str(rep4),
                "--format", "pax", "--require-root-equivalence",
            ])
        self.assertEqual(rc4, mf.EXIT_OK)
        self.assertEqual(out4.getvalue(), rep4.read_text(encoding="utf-8"))
        d4 = json.loads(out4.getvalue())
        self.assertTrue(d4["source_unchanged"])
        self.assertTrue(d4["full_volume_equivalence_eligible"])
        self.assertEqual(d4["source_immutability_reasons"], [])
        self.assertEqual(d4["operation_ineligible_reasons"], [])

        # 5. Root mismatch (0755 -> 0700) with matching contents -> ineligible with reason.
        s5 = self.base / "re_s5"
        s5.mkdir(mode=0o755)
        os.chmod(s5, 0o755)
        (s5 / "f.txt").write_text("clean", encoding="utf-8")
        rep5 = self.base / "re_rep5.json"
        with contextlib.redirect_stdout(io.StringIO()):
            rc5 = cli.main([
                "roundtrip", "--root", str(s5), "--archive", str(self.base / "re5.tar"),
                "--restore-dir", str(self.base / "re5_dst"), "--report", str(rep5),
                "--format", "pax", "--require-root-equivalence",
            ])
        d5 = json.loads(rep5.read_text(encoding="utf-8"))
        self.assertEqual(rc5, mf.EXIT_DIFF_OR_INVALID)
        self.assertTrue(d5["source_unchanged"])
        self.assertTrue(d5["archive_content_equal"])
        self.assertFalse(d5["full_volume_equivalence_eligible"])
        self.assertIn("root_equivalence:verified_different", d5["operation_ineligible_reasons"])

        # 6. USTAR nanosecond precision loss with matching 0700 root -> exit 4, ineligible.
        rep6 = self.base / "re_rep6.json"
        with contextlib.redirect_stdout(io.StringIO()):
            rc6 = cli.main([
                "roundtrip", "--root", str(s4), "--archive", str(self.base / "re6.tar"),
                "--restore-dir", str(self.base / "re6_dst"), "--report", str(rep6),
                "--format", "ustar", "--require-root-equivalence",
            ])
        d6 = json.loads(rep6.read_text(encoding="utf-8"))
        self.assertEqual(rc6, mf.EXIT_PRECISION_OR_UNSUPPORTED)
        self.assertTrue(d6["source_unchanged"])
        self.assertFalse(d6["archive_content_equal"])
        self.assertFalse(d6["full_volume_equivalence_eligible"])
        self.assertIn("archive_content:expected_archive_precision_loss", d6["operation_ineligible_reasons"])

    def test_gnu_tar_posix_omitted_integer_second_mtime_header_stays_pax_ns(self) -> None:
        # GNU tar 1.35 `--format=posix` omits `pax_headers["mtime"]` when mtime is an exact
        # whole integer second while emitting `atime`/`ctime`/`path` PAX extended headers.
        src = self.base / "gnu_pax_src"
        src.mkdir()
        f = src / "exact_sec.bin"
        f.write_bytes(b"hello")
        os.chmod(f, 0o644)
        os.utime(f, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
        m_src = mf.build_manifest(src)

        arc_path = self.base / "gnu_pax.tar"
        with tarfile.open(arc_path, "w|", format=tarfile.PAX_FORMAT) as tf:
            ti = tarfile.TarInfo("exact_sec.bin")
            ti.size = 5
            ti.mode = 0o644
            ti.uid = m_src["entries"][0]["uid"]
            ti.gid = m_src["entries"][0]["gid"]
            ti.mtime = 1_700_000_000
            ti.pax_headers = {"atime": "1700000000.123456789", "ctime": "1700000000.987654321"}
            tf.addfile(ti, io.BytesIO(b"hello"))

        val = ar.validate_archive(arc_path, return_raw_manifest=True)
        self.assertTrue(val["valid"])
        self.assertEqual(val["archive_format"], "pax")
        self.assertEqual(val["entries_sha256"], m_src["entries_sha256"])
        self.assertEqual(val["archive_manifest"]["mtime_precision"], "ns")
        self.assertEqual(val["archive_manifest"]["entries"][0]["mtime_precision"], "ns")


def _add_fifo(tf: tarfile.TarFile, name: str) -> None:
    fi = tarfile.TarInfo(name=name)
    fi.type = tarfile.FIFOTYPE
    tf.addfile(fi)


def _add_bytes(tf: tarfile.TarFile, name: str, data: bytes) -> None:
    ti = tarfile.TarInfo(name=name)
    ti.size = len(data)
    ti.mode = 0o644
    ti.mtime = 1_700_000_000
    ti.pax_headers = {"mtime": "1700000000.000000000"}
    tf.addfile(ti, io.BytesIO(data))


if __name__ == "__main__":
    unittest.main()
