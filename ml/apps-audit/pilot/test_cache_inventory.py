"""Offline unit tests for cache_inventory.py (ML1 P05 R3).

Pure Python 3.11+ standard library only (zero PyYAML, zero Docker, zero real archives).
Tests single-pass streaming, symlink safety, path uniqueness, reference cross-checks,
redaction, marker scanning (including cross-chunk splits with zero marker leakage), and
honest `marker_scan_performed=False` semantics on synthetic temporary tar archives.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
PRES_DIR = HERE.parent / "preservation"
for _d in (str(HERE), str(PRES_DIR)):
    if _d not in sys.path:
        sys.path.insert(0, _d)

import cache_inventory as ci


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _build_tar(
    tar_path: Path,
    members: list[dict[str, Any]],
) -> tuple[str, dict[str, Any]]:
    """Build a synthetic PAX tar and matching reference `ml1-fs-manifest` v2."""
    entries: list[dict[str, Any]] = []
    with tarfile.open(tar_path, mode="w", format=tarfile.PAX_FORMAT) as tf:
        for m in members:
            ti = tarfile.TarInfo(name=m["name"])
            ti.mode = m.get("mode", 0o644 if m["type"] == "file" else 0o755)
            ti.uid = 0
            ti.gid = 0
            ti.mtime = 1700000000
            ti.pax_headers = {"mtime": "1700000000.123456789"}
            if m["type"] == "dir":
                ti.type = tarfile.DIRTYPE
                ti.size = 0
                tf.addfile(ti)
                if m["name"] != "cache":
                    entries.append({"path": m["name"], "type": "dir", "size": None, "sha256": None, "link_target": None})
            elif m["type"] == "symlink":
                ti.type = tarfile.SYMTYPE
                ti.size = 0
                ti.linkname = m["target"]
                tf.addfile(ti)
                entries.append({"path": m["name"], "type": "symlink", "size": None, "sha256": None, "link_target": m["target"]})
            elif m["type"] == "hardlink":
                ti.type = tarfile.LNKTYPE
                ti.size = 0
                ti.linkname = m["target"]
                tf.addfile(ti)
            elif m["type"] == "file":
                data = m["data"]
                ti.type = tarfile.REGTYPE
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
                entries.append({"path": m["name"], "type": "file", "size": len(data), "sha256": _sha256(data), "link_target": None})
    raw = tar_path.read_bytes()
    ref_man = {"format": "ml1-fs-manifest", "schema_version": 2, "entries": entries}
    return _sha256(raw), ref_man


def _write_synth_registry(path: Path, *, target_marker: str = "SYNTH_TARGET_MARKER_0123456789abcdef") -> None:
    canaries_dir = HERE.parent / "canaries"
    added = str(canaries_dir) not in sys.path
    if added:
        sys.path.insert(0, str(canaries_dir))
    try:
        import registry as reg
        reg.create_registry(path.parent, path.stem, seed=20261231, targets=1, retained=1, negative_controls=1)
    finally:
        if added and str(canaries_dir) in sys.path:
            sys.path.remove(str(canaries_dir))


class TestCacheInventory(unittest.TestCase):
    def test_single_pass_streaming_inventory_and_redaction_and_source_immutability(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tar_p = root / "vol.tar"
            payload_a = b"model weights chunk A " * 100
            payload_b = b"tokenizer json payload"
            tar_sha, ref_man = _build_tar(tar_p, [
                {"name": "uploads", "type": "dir"},
                {"name": "uploads/u.txt", "type": "file", "data": b"outside cache"},
                {"name": "cache", "type": "dir"},
                {"name": "cache/blobs", "type": "dir"},
                {"name": "cache/blobs/sha_a", "type": "file", "data": payload_a},
                {"name": "cache/blobs/tok.json", "type": "file", "data": payload_b},
                {"name": "cache/refs", "type": "dir"},
                {"name": "cache/refs/model.bin", "type": "symlink", "target": "../blobs/sha_a"},
            ])
            st_before = os.stat(tar_p)
            inv = ci.build_cache_inventory_from_archive(
                tar_path=tar_p,
                expected_archive_sha256=tar_sha,
                source_role="baseline_t0",
                source_run_id="r-test-001",
                source_archive_label="vol.tar",
                derivation_mode="retrospective_archive_derivation",
                derived_utc="2026-12-31T09:00:00Z",
                expected_counts={"files_count": 2, "symlinks_count": 1, "dirs_count": 2, "total_bytes": len(payload_a) + len(payload_b)},
                reference_manifest=ref_man,
                chunk_size=128,
            )
            st_after = os.stat(tar_p)
            self.assertEqual((st_before.st_size, st_before.st_mtime_ns), (st_after.st_size, st_after.st_mtime_ns))
            self.assertTrue(inv["coverage_complete"])
            self.assertTrue(inv["reference_comparison"]["all_matched"])
            self.assertEqual(inv["files_count"], 2)
            self.assertEqual(inv["symlinks_count"], 1)
            self.assertEqual(inv["dirs_count"], 2)
            self.assertEqual(inv["files_sha256"]["cache/blobs/sha_a"], _sha256(payload_a))
            self.assertEqual(inv["symlinks"]["cache/refs/model.bin"], "../blobs/sha_a")
            self.assertFalse(inv["marker_scan_performed"])
            self.assertIsNone(inv["marker_hits"])
            self.assertEqual(inv["status"], "inconclusive")
            ok, errs = ci.validate_cache_inventory_doc(inv, expected_archive_sha256=tar_sha, expected_role="baseline_t0")
            self.assertTrue(ok, errs)

            # Redacted mode hides raw filenames & targets and is refused when require_unredacted=True.
            red = ci.build_cache_inventory_from_archive(
                tar_path=tar_p,
                expected_archive_sha256=tar_sha,
                source_role="baseline_t0",
                source_run_id="r-test-001",
                source_archive_label="vol.tar",
                derivation_mode="retrospective_archive_derivation",
                derived_utc="2026-12-31T09:00:00Z",
                reference_manifest=ref_man,
                redact_paths=True,
            )
            serialized = json.dumps(red)
            self.assertNotIn("sha_a", serialized)
            self.assertNotIn("../blobs/sha_a", serialized)
            ok_r, errs_r = ci.validate_cache_inventory_doc(red, require_unredacted=True)
            self.assertFalse(ok_r)
            self.assertIn("cache_inventory_paths_redacted_refused", errs_r)

    def test_refuses_bad_pin_symlink_archive_and_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tar_p = root / "vol.tar"
            tar_sha, _ = _build_tar(tar_p, [
                {"name": "cache", "type": "dir"},
                {"name": "cache/a.bin", "type": "file", "data": b"abc"},
            ])
            with self.assertRaises(ci.CacheInventoryError) as ctx:
                ci.build_cache_inventory_from_archive(
                    tar_path=tar_p, expected_archive_sha256="0" * 64, source_role="control",
                    source_run_id="r1", source_archive_label="vol.tar",
                    derivation_mode="post_run_archive_derivation", derived_utc="2026-12-31T09:00:00Z",
                )
            self.assertEqual(ctx.exception.code, "archive_sha256_mismatch")

            link_p = root / "link.tar"
            os.symlink(tar_p, link_p)
            with self.assertRaises(ci.CacheInventoryError) as ctx2:
                ci.build_cache_inventory_from_archive(
                    tar_path=link_p, expected_archive_sha256=tar_sha, source_role="control",
                    source_run_id="r1", source_archive_label="link.tar",
                    derivation_mode="post_run_archive_derivation", derived_utc="2026-12-31T09:00:00Z",
                )
            self.assertEqual(ctx2.exception.code, "archive_symlink_refused")

            dup_p = root / "dup.tar"
            dup_sha, _ = _build_tar(dup_p, [
                {"name": "cache", "type": "dir"},
                {"name": "cache/a.bin", "type": "file", "data": b"1"},
                {"name": "cache/a.bin", "type": "file", "data": b"2"},
            ])
            with self.assertRaises(ci.CacheInventoryError) as ctx3:
                ci.build_cache_inventory_from_archive(
                    tar_path=dup_p, expected_archive_sha256=dup_sha, source_role="control",
                    source_run_id="r1", source_archive_label="dup.tar",
                    derivation_mode="post_run_archive_derivation", derived_utc="2026-12-31T09:00:00Z",
                )
            self.assertEqual(ctx3.exception.code, "duplicate_tar_member")

    def test_detects_escaping_symlink_hardlink_count_and_ref_mismatches(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            esc_p = root / "esc.tar"
            esc_sha, _ = _build_tar(esc_p, [
                {"name": "cache", "type": "dir"},
                {"name": "cache/bad_link", "type": "symlink", "target": "../uploads/secret.txt"},
            ])
            inv = ci.build_cache_inventory_from_archive(
                tar_path=esc_p, expected_archive_sha256=esc_sha, source_role="treatment",
                source_run_id="d1", source_archive_label="esc.tar",
                derivation_mode="post_run_archive_derivation", derived_utc="2026-12-31T09:00:00Z",
            )
            self.assertFalse(inv["coverage_complete"])
            self.assertEqual(inv["escaping_symlinks"], 1)

            hl_p = root / "hl.tar"
            hl_sha, _ = _build_tar(hl_p, [
                {"name": "cache", "type": "dir"},
                {"name": "cache/a.bin", "type": "file", "data": b"ok"},
                {"name": "cache/hl", "type": "hardlink", "target": "cache/a.bin"},
            ])
            inv_hl = ci.build_cache_inventory_from_archive(
                tar_path=hl_p, expected_archive_sha256=hl_sha, source_role="treatment",
                source_run_id="d1", source_archive_label="hl.tar",
                derivation_mode="post_run_archive_derivation", derived_utc="2026-12-31T09:00:00Z",
            )
            self.assertFalse(inv_hl["coverage_complete"])
            self.assertEqual(inv_hl["unsupported_entries"], 1)

            mm_p = root / "mm.tar"
            mm_sha, ref_man = _build_tar(mm_p, [
                {"name": "cache", "type": "dir"},
                {"name": "cache/a.bin", "type": "file", "data": b"actual"},
            ])
            ref_man["entries"][0]["sha256"] = "f" * 64
            inv_mm = ci.build_cache_inventory_from_archive(
                tar_path=mm_p, expected_archive_sha256=mm_sha, source_role="control",
                source_run_id="c1", source_archive_label="mm.tar",
                derivation_mode="retrospective_archive_derivation", derived_utc="2026-12-31T09:00:00Z",
                expected_counts={"files_count": 9},
                reference_manifest=ref_man,
            )
            self.assertFalse(inv_mm["coverage_complete"])
            self.assertFalse(inv_mm["reference_comparison"]["all_matched"])
            self.assertEqual(inv_mm["reference_comparison"]["sha256_mismatches"], 1)
            self.assertTrue(inv_mm["expected_count_mismatches"])

    def test_streaming_marker_scan_cross_chunk_without_leaking_marker(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            reg_p = root / "synth-reg.json"
            _write_synth_registry(reg_p)
            reg_bytes = reg_p.read_bytes()
            reg_file_sha = _sha256(reg_bytes)
            reg_doc = json.loads(reg_bytes.decode("utf-8"))
            reg_canon_sha = ci._canonical_registry_records_sha256(reg_doc)
            neg_marker = next(r["marker"] for r in reg_doc["records"] if r["kind"] == "negative_control")

            clean_tar = root / "clean.tar"
            clean_sha, _ = _build_tar(clean_tar, [
                {"name": "cache", "type": "dir"},
                {"name": "cache/weights.bin", "type": "file", "data": b"clean model bytes " * 20},
            ])
            clean_inv = ci.build_cache_inventory_from_archive(
                tar_path=clean_tar, expected_archive_sha256=clean_sha, source_role="treatment",
                source_run_id="d-clean", source_archive_label="clean.tar",
                derivation_mode="post_run_archive_derivation", derived_utc="2026-12-31T09:00:00Z",
                marker_scan_registry_path=reg_p,
                expected_registry_file_sha256=reg_file_sha,
                expected_registry_canonical_sha256=reg_canon_sha,
                chunk_size=16,
            )
            self.assertTrue(clean_inv["marker_scan_performed"])
            self.assertEqual(clean_inv["marker_hits"], 0)
            self.assertEqual(clean_inv["status"], "clean")
            self.assertTrue(clean_inv["negative_control_clean"])
            self.assertEqual(clean_inv["registry_file_sha256"], reg_file_sha)
            self.assertEqual(clean_inv["registry_canonical_sha256"], reg_canon_sha)
            self.assertEqual(clean_inv["scanner_module_name"], ci.SCANNER_MODULE_NAME)
            self.assertEqual(len(clean_inv["scanner_code_sha256"]), 64)
            self.assertEqual(clean_inv["excluded_areas"], [])
            ok_c, errs_c = ci.validate_cache_inventory_doc(
                clean_inv,
                expected_archive_sha256=clean_sha,
                expected_role="treatment",
                expected_registry_file_sha256=reg_file_sha,
                expected_registry_canonical_sha256=reg_canon_sha,
            )
            self.assertTrue(ok_c, errs_c)

            dirty_tar = root / "dirty.tar"
            # Place marker across a 16-byte chunk boundary!
            dirty_data = (b"X" * 10) + neg_marker.encode("utf-8") + (b"Y" * 10)
            dirty_sha, _ = _build_tar(dirty_tar, [
                {"name": "cache", "type": "dir"},
                {"name": "cache/weights.bin", "type": "file", "data": dirty_data},
            ])
            dirty_inv = ci.build_cache_inventory_from_archive(
                tar_path=dirty_tar, expected_archive_sha256=dirty_sha, source_role="treatment",
                source_run_id="d-dirty", source_archive_label="dirty.tar",
                derivation_mode="post_run_archive_derivation", derived_utc="2026-12-31T09:00:00Z",
                marker_scan_registry_path=reg_p,
                expected_registry_file_sha256=reg_file_sha,
                expected_registry_canonical_sha256=reg_canon_sha,
                chunk_size=16,
            )
            self.assertEqual(dirty_inv["status"], "contaminated")
            self.assertFalse(dirty_inv["negative_control_clean"])
            self.assertEqual(dirty_inv["raw_hits_by_kind"]["negative_control"], 1)
            self.assertNotIn(neg_marker, json.dumps(dirty_inv))

    def test_registry_provenance_binding_and_raw_hits_sum_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            reg_dir_a = root / "reg_a"
            reg_dir_b = root / "reg_b"
            reg_dir_a.mkdir()
            reg_dir_b.mkdir()
            reg_a = reg_dir_a / "reg-a.json"
            reg_b = reg_dir_b / "reg-b.json"
            canaries_dir = HERE.parent / "canaries"
            sys.path.insert(0, str(canaries_dir))
            try:
                import registry as reg_mod
                reg_mod.create_registry(reg_dir_a, "reg-a", seed=111111, targets=1, retained=1, negative_controls=1)
                reg_mod.create_registry(reg_dir_b, "reg-b", seed=222222, targets=1, retained=1, negative_controls=1)
            finally:
                sys.path.remove(str(canaries_dir))

            raw_a = reg_a.read_bytes()
            fsha_a = _sha256(raw_a)
            csha_a = ci._canonical_registry_records_sha256(json.loads(raw_a.decode("utf-8")))
            raw_b = reg_b.read_bytes()
            fsha_b = _sha256(raw_b)
            csha_b = ci._canonical_registry_records_sha256(json.loads(raw_b.decode("utf-8")))

            tar_p = root / "clean.tar"
            tar_sha, _ = _build_tar(tar_p, [
                {"name": "cache", "type": "dir"},
                {"name": "cache/w.bin", "type": "file", "data": b"bytes"},
            ])

            # Missing expected registry pins refused.
            with self.assertRaises(ci.CacheInventoryError) as ctx_miss:
                ci.build_cache_inventory_from_archive(
                    tar_path=tar_p, expected_archive_sha256=tar_sha, source_role="baseline_t0",
                    source_run_id="r1", source_archive_label="clean.tar",
                    derivation_mode="retrospective_archive_derivation", derived_utc="2026-12-31T09:00:00Z",
                    marker_scan_registry_path=reg_a,
                )
            self.assertEqual(ctx_miss.exception.code, "registry_provenance_missing")

            # Substituting a different valid registry (reg_b) against reg_a pins refused.
            with self.assertRaises(ci.CacheInventoryError) as ctx_sub:
                ci.build_cache_inventory_from_archive(
                    tar_path=tar_p, expected_archive_sha256=tar_sha, source_role="baseline_t0",
                    source_run_id="r1", source_archive_label="clean.tar",
                    derivation_mode="retrospective_archive_derivation", derived_utc="2026-12-31T09:00:00Z",
                    marker_scan_registry_path=reg_b,
                    expected_registry_file_sha256=fsha_a,
                    expected_registry_canonical_sha256=csha_a,
                )
            self.assertEqual(ctx_sub.exception.code, "registry_file_sha256_mismatch")

            # Even if file pin matches reg_b, mismatched canonical pin is refused.
            with self.assertRaises(ci.CacheInventoryError) as ctx_can:
                ci.build_cache_inventory_from_archive(
                    tar_path=tar_p, expected_archive_sha256=tar_sha, source_role="baseline_t0",
                    source_run_id="r1", source_archive_label="clean.tar",
                    derivation_mode="retrospective_archive_derivation", derived_utc="2026-12-31T09:00:00Z",
                    marker_scan_registry_path=reg_b,
                    expected_registry_file_sha256=fsha_b,
                    expected_registry_canonical_sha256=csha_a,
                )
            self.assertEqual(ctx_can.exception.code, "registry_canonical_sha256_mismatch")

            # Symlink registry refused.
            reg_link = root / "reg-link.json"
            os.symlink(reg_a, reg_link)
            with self.assertRaises(ci.CacheInventoryError) as ctx_sym:
                ci.build_cache_inventory_from_archive(
                    tar_path=tar_p, expected_archive_sha256=tar_sha, source_role="baseline_t0",
                    source_run_id="r1", source_archive_label="clean.tar",
                    derivation_mode="retrospective_archive_derivation", derived_utc="2026-12-31T09:00:00Z",
                    marker_scan_registry_path=reg_link,
                    expected_registry_file_sha256=fsha_a,
                    expected_registry_canonical_sha256=csha_a,
                )
            self.assertEqual(ctx_sym.exception.code, "registry_symlink_refused")

            # Validate missing provenance & raw_hits_by_kind sum mismatch in validate_cache_inventory_doc().
            inv = ci.build_cache_inventory_from_archive(
                tar_path=tar_p, expected_archive_sha256=tar_sha, source_role="baseline_t0",
                source_run_id="r1", source_archive_label="clean.tar",
                derivation_mode="retrospective_archive_derivation", derived_utc="2026-12-31T09:00:00Z",
                marker_scan_registry_path=reg_a,
                expected_registry_file_sha256=fsha_a,
                expected_registry_canonical_sha256=csha_a,
            )
            bad_sum = dict(inv, status="contaminated", marker_hits=1, raw_hits_by_kind={"target": 2, "retained": 0, "negative_control": 0})
            ok_s, errs_s = ci.validate_cache_inventory_doc(bad_sum)
            self.assertFalse(ok_s)
            self.assertIn("cache_inventory_raw_hits_sum_mismatch", errs_s)

            bad_prov = {k: v for k, v in inv.items() if k != "registry_canonical_sha256"}
            ok_p, errs_p = ci.validate_cache_inventory_doc(bad_prov)
            self.assertFalse(ok_p)
            self.assertIn("cache_inventory_registry_canonical_sha256_missing_or_invalid", errs_p)

            ok_wrong_r, errs_wrong_r = ci.validate_cache_inventory_doc(
                inv,
                expected_registry_file_sha256=fsha_b,
                expected_registry_canonical_sha256=csha_b,
            )
            self.assertFalse(ok_wrong_r)
            self.assertIn("cache_inventory_registry_file_sha256_mismatch", errs_wrong_r)
            self.assertIn("cache_inventory_registry_canonical_sha256_mismatch", errs_wrong_r)


if __name__ == "__main__":
    unittest.main()
