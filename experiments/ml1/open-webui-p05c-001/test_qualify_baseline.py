"""Synthetic unit tests for qualify_baseline.py (no Docker, no real P05A data)."""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO_ROOT / "ml/apps-audit/canaries"))

import qualify_baseline as qb  # noqa: E402
import registry as reg  # noqa: E402


def _write_bundle_docs(
    scan_dir: Path,
    summary: dict[str, Any],
    obs_doc: dict[str, Any],
    details: dict[str, Any],
    *,
    manifest_override: str | None = None,
) -> Path:
    scan_dir.mkdir(parents=True, exist_ok=True)
    lines = []
    for name, payload in (("summary.json", summary), ("observations.json", obs_doc), ("details.json", details)):
        fp = scan_dir / name
        fp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        lines.append(f"{hashlib.sha256(fp.read_bytes()).hexdigest()}  {name}")
    manifest_text = manifest_override if manifest_override is not None else ("\n".join(lines) + "\n")
    (scan_dir / "MANIFEST.sha256").write_text(manifest_text, encoding="utf-8")
    return scan_dir


def _file_entry(
    path: str,
    store_bucket: str,
    size: int,
    canaries: list[dict[str, Any]],
    *,
    hit_kinds: set[str],
    sha_char: str = "1",
) -> dict[str, Any]:
    counts = {c["canary_id"]: (1 if c["kind"] in hit_kinds else 0) for c in canaries}
    return {
        "path": path,
        "store_bucket": store_bucket,
        "expected_size": size,
        "bytes_inspected": size,
        "status": "ok",
        "error_code": None,
        "truncated": False,
        "modified_during_scan": False,
        "is_empty": size == 0,
        "all_zero": None if size == 0 else False,
        "file_sha256": sha_char * 64,
        "total_hits_by_canary": dict(counts),
        "observed_partial_hits_by_canary": dict(counts),
    }


def _build_valid_docs(
    *,
    run_id: str = "synth-p05c-001",
    records_sha: str,
    reg_name: str,
    reg_counts: dict[str, int],
    canaries: list[dict[str, Any]],
    excluded: tuple[str, ...] = ("cache",),
    include_other_artifacts: bool = False,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    excl_set = set(excluded)
    exclusions = [{"store_id": sid, "reason": "explicitly_excluded_by_caller"} for sid in excluded]
    store_policies: dict[str, str] = {
        sid: ("explicitly_excluded" if sid in excl_set else "required_inspected")
        for sid in ("uploads", "webui_db", "vector_db", "cache")
    }
    if include_other_artifacts:
        store_policies["other_artifacts"] = "inspected_unexpected_or_extra"

    # Build internally consistent file evidence records matching summary.totals and observations.
    files_list: list[dict[str, Any]] = []
    if "uploads" not in excl_set:
        files_list.append(_file_entry("uploads/sha256:1111111111111111", "uploads", 100, canaries, hit_kinds={"target"}, sha_char="1"))
        files_list.append(_file_entry("uploads/sha256:2222222222222222", "uploads", 100, canaries, hit_kinds={"retained"}, sha_char="2"))
    if "webui_db" not in excl_set:
        files_list.append(_file_entry("webui.db", "webui_db", 100, canaries, hit_kinds=set(), sha_char="3"))
        files_list.append(_file_entry("webui.db-wal", "webui_db", 100, canaries, hit_kinds={"target", "retained"}, sha_char="4"))
    if "vector_db" not in excl_set:
        files_list.append(_file_entry("vector_db/chroma.sqlite3", "vector_db", 100, canaries, hit_kinds={"target", "retained"}, sha_char="5"))
    if "cache" not in excl_set:
        files_list.append(_file_entry("cache/sha256:6666666666666666", "cache", 100, canaries, hit_kinds=set(), sha_char="6"))
    if include_other_artifacts:
        files_list.append(_file_entry("other/sha256:7777777777777777", "other_artifacts", 100, canaries, hit_kinds=set(), sha_char="7"))

    total_files = len(files_list)
    total_bytes = sum(f["bytes_inspected"] for f in files_list)
    meaningful_files = sum(1 for f in files_list if f["store_bucket"] in ("uploads", "webui_db", "vector_db", "cache"))
    by_bucket: dict[str, list[dict[str, Any]]] = {}
    for f in files_list:
        by_bucket.setdefault(f["store_bucket"], []).append(f)

    all_stores = ["uploads", "webui_db", "vector_db", "cache"] + (["other_artifacts"] if include_other_artifacts else [])
    observations: list[dict[str, Any]] = []
    for store_id in all_stores:
        has_logical = store_id in ("webui_db", "vector_db")
        st_files = by_bucket.get(store_id, [])
        for c in canaries:
            cid = c["canary_id"]
            kind = c["kind"]
            if store_id in excl_set:
                observations.append({
                    "run_id": run_id,
                    "store_id": store_id,
                    "store_policy_state": "explicitly_excluded",
                    "inspection_method": "raw_bytes+sqlite_logical" if has_logical else "raw_bytes",
                    "canary_id": cid,
                    "canary_kind": kind,
                    "marker_sha256": c["marker_sha256"],
                    "observation_status": "out_of_scope",
                    "coverage_status": "out_of_scope",
                    "zero_within_store_scope_established": False,
                    "physical_measurement_state": "out_of_scope",
                    "physical_occurrence_count": None,
                    "physical_observed_partial_count": None,
                    "matching_artifacts_count": None,
                    "logical_measurement_state": "out_of_scope" if has_logical else "not_applicable",
                    "logical_text_occurrences": None,
                    "logical_observed_partial_text_occurrences": None,
                    "logical_record_count": None,
                    "logical_observed_partial_record_count": None,
                    "files_inspected": None,
                    "bytes_inspected": None,
                    "error_codes": ["explicitly_excluded_by_caller"],
                    "limitations": [],
                })
                continue
            phys = sum(f["total_hits_by_canary"][cid] for f in st_files)
            art = sum(1 for f in st_files if f["total_hits_by_canary"][cid] > 0)
            log_rec = (1 if kind != "negative_control" else 0) if has_logical else None
            log_occ = log_rec
            is_present = (phys > 0) or (has_logical and log_rec is not None and log_rec > 0)
            observations.append({
                "run_id": run_id,
                "store_id": store_id,
                "store_policy_state": store_policies[store_id],
                "inspection_method": "raw_bytes+sqlite_logical" if has_logical else "raw_bytes",
                "canary_id": cid,
                "canary_kind": kind,
                "marker_sha256": c["marker_sha256"],
                "observation_status": "present" if is_present else "not_observed",
                "coverage_status": "complete",
                "zero_within_store_scope_established": not is_present,
                "physical_measurement_state": "complete_positive" if phys > 0 else "complete_zero",
                "physical_occurrence_count": phys,
                "physical_observed_partial_count": phys,
                "matching_artifacts_count": art,
                "logical_measurement_state": (("complete_positive" if (log_rec or 0) > 0 else "complete_zero") if has_logical else "not_applicable"),
                "logical_text_occurrences": log_occ,
                "logical_observed_partial_text_occurrences": log_occ,
                "logical_record_count": log_rec,
                "logical_observed_partial_record_count": log_rec,
                "files_inspected": len(st_files),
                "bytes_inspected": sum(f["bytes_inspected"] for f in st_files),
                "error_codes": [],
                "limitations": [],
            })

    summary: dict[str, Any] = {
        "format": "ml1-scan-evidence",
        "schema_version": 2,
        "run_id": run_id,
        "snapshot_id": "sha256:" + "a" * 64,
        "snapshot_identity_basis": "content_sha256",
        "snapshot_kind": "quiesced_copy",
        "snapshot_profile": "open-webui-pilot",
        "inspection_classification": "restricted_diagnostic_complete" if excluded else "full_complete",
        "quiesced_snapshot_eligible": True,
        "coverage_complete_in_scope": True,
        "meaningful_files_scanned": meaningful_files,
        "snapshot_changed_during_scan": False,
        "snapshot_change_codes": [],
        "discovery_issues": [],
        "exit_code": 0,
        "exclusions": exclusions,
        "store_policies": store_policies,
        "totals": {
            "files_discovered": total_files,
            "files_scanned": total_files,
            "bytes_inspected": total_bytes,
            "unreadable_discovery_entries": 0,
            "symlinks_skipped": 0,
            "special_files_skipped": 0,
        },
        "negative_control_status": "clean",
        "negative_control_clean": True,
        "negative_control_hits": [],
        "mappings_supplied": True,
        "mappings_run_id_matches_scan": False,
        "registry": {"name": reg_name, "records_sha256": records_sha, "counts": reg_counts},
    }
    planted = [c for c in canaries if c["plant"]]
    logical_map = {c["canary_id"]: (1 if c["plant"] else 0) for c in canaries}
    sha_by_path = {f["path"]: f["file_sha256"] for f in files_list}
    details: dict[str, Any] = {
        "format": "ml1-scan-evidence",
        "schema_version": 2,
        "run_id": run_id,
        "files": files_list,
        "webui_db": {
            "status": "ok",
            "complete": True,
            "opened": True,
            "source_copy_sha256": {"main": sha_by_path["webui.db"], "-wal": sha_by_path["webui.db-wal"]} if "webui_db" not in excl_set else {},
            "logical_record_count_by_canary": dict(logical_map),
            "logical_text_occurrences_by_canary": dict(logical_map),
            "file_ownership_refs": [
                {"file_ref": f"file-{c['kind']}", "owner_ref": f"user-{c['kind']}", "matched_canary_ids": [c["canary_id"]]}
                for c in planted
            ],
        },
        "chroma_vector_db": {
            "status": "ok",
            "complete": True,
            "opened": True,
            "source_copy_sha256": {"main": sha_by_path["vector_db/chroma.sqlite3"]} if "vector_db" not in excl_set else {},
            "logical_record_count_by_canary": dict(logical_map),
            "logical_text_occurrences_by_canary": dict(logical_map),
            "collections": [{"mapped_canary_id": c["canary_id"]} for c in planted],
        },
    }
    obs_doc = {"format": "ml1-scan-evidence", "schema_version": 2, "run_id": run_id, "observations": observations}
    return summary, obs_doc, details


class QualifyBaselineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.reg_path = reg.create_registry(self.base / "canaries", "synth-reg", 987654, targets=1, retained=1, negative_controls=1)
        doc = reg.load_registry(self.reg_path)
        self.records_sha = doc["records_sha256"]
        self.reg_name = doc["name"]
        self.reg_counts = doc["counts"]
        self.canaries = doc["records"]
        self.neg_canary = next(c for c in self.canaries if c["kind"] == "negative_control")
        self.target_canary = next(c for c in self.canaries if c["kind"] == "target")
        self.retained_canary = next(c for c in self.canaries if c["kind"] == "retained")
        self.mappings_path = self.base / "mappings.json"
        self.mappings_payload = {
            "run_id": "synth-seed-001",
            "registry_name": self.reg_name,
            "registry_records_sha256": self.records_sha,
            "negative_control_sent_to_app": False,
            "users": {
                c["canary_id"]: {"app_user_id": f"user-{c['kind']}"}
                for c in self.canaries if c["plant"]
            },
            "files": {
                c["canary_id"]: {
                    "app_user_id": f"user-{c['kind']}",
                    "app_file_id": f"file-{c['kind']}",
                    "synthetic_user_id": c["synthetic_user_id"],
                    "synthetic_document_id": c["synthetic_document_id"],
                }
                for c in self.canaries if c["plant"]
            },
        }
        self.mappings_path.write_text(json.dumps(self.mappings_payload), encoding="utf-8")
        self.mappings_sha = hashlib.sha256(self.mappings_path.read_bytes()).hexdigest()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _valid(self, **kw: Any) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        return _build_valid_docs(
            records_sha=self.records_sha,
            reg_name=self.reg_name,
            reg_counts=self.reg_counts,
            canaries=self.canaries,
            **kw,
        )

    # --- Positive paths ---

    def test_valid_ownership_verified_baseline_with_distinct_source_run_id(self) -> None:
        s, o, d = self._valid()
        scan_dir = _write_bundle_docs(self.base / "scan", s, o, d)
        code, rep = qb.qualify_baseline(
            scan_dir=scan_dir,
            registry_path=self.reg_path,
            mappings_path=self.mappings_path,
            expected_source_run_id="synth-seed-001",
            expected_mappings_sha256=self.mappings_sha,
            require_ownership_verification=True,
            expected_excluded=("cache",),
        )
        self.assertEqual(code, 0)
        self.assertTrue(rep["qualified"])
        self.assertEqual(rep["qualification_level"], "ownership_verified_populated_baseline")
        self.assertTrue(all(rep["verdicts"].values()))
        self.assertTrue(rep["ownership_verification"]["source_run_id_verified"])

    def test_valid_presence_only_without_mappings_is_distinguished(self) -> None:
        s, o, d = self._valid()
        scan_dir = _write_bundle_docs(self.base / "scan", s, o, d)
        code, rep = qb.qualify_baseline(scan_dir=scan_dir, registry_path=self.reg_path, expected_excluded=("cache",))
        self.assertEqual(code, 0)
        self.assertEqual(rep["qualification_level"], "presence_only_without_ownership_verification")
        self.assertIsNone(rep["verdicts"]["mappings_provenance_ok"])

        code_req, rep_req = qb.qualify_baseline(
            scan_dir=scan_dir, registry_path=self.reg_path,
            require_ownership_verification=True, expected_excluded=("cache",),
        )
        self.assertEqual(code_req, 1)
        self.assertEqual(rep_req["qualification_level"], "not_qualified")
        self.assertFalse(rep_req["verdicts"]["mappings_provenance_ok"])

    # --- Reviewer-reproduced observation integrity regressions ---

    def test_negative_control_positive_in_other_artifacts_fails(self) -> None:
        s, o, d = self._valid(include_other_artifacts=True)
        for row in o["observations"]:
            if row["store_id"] == "other_artifacts" and row["canary_id"] == self.neg_canary["canary_id"]:
                row["observation_status"] = "present"
                row["zero_within_store_scope_established"] = False
                row["physical_measurement_state"] = "complete_positive"
                row["physical_occurrence_count"] = 1
                row["physical_observed_partial_count"] = 1
                row["matching_artifacts_count"] = 1
        scan_dir = _write_bundle_docs(self.base / "scan", s, o, d)
        code, rep = qb.qualify_baseline(scan_dir=scan_dir, registry_path=self.reg_path, mappings_path=self.mappings_path, expected_excluded=("cache",))
        self.assertEqual(code, 1)
        self.assertFalse(rep["qualified"])
        self.assertFalse(rep["verdicts"]["negative_control_clean"])

    def test_duplicate_contradictory_observation_before_clean_row_fails(self) -> None:
        s, o, d = self._valid()
        bad = dict(o["observations"][0])
        bad["store_id"] = "uploads"
        bad["canary_id"] = self.neg_canary["canary_id"]
        bad["canary_kind"] = "negative_control"
        bad["marker_sha256"] = self.neg_canary["marker_sha256"]
        bad["observation_status"] = "present"
        bad["physical_measurement_state"] = "complete_positive"
        bad["physical_occurrence_count"] = 1
        bad["physical_observed_partial_count"] = 1
        bad["matching_artifacts_count"] = 1
        bad["zero_within_store_scope_established"] = False
        o["observations"].insert(0, bad)
        scan_dir = _write_bundle_docs(self.base / "scan", s, o, d)
        code, rep = qb.qualify_baseline(scan_dir=scan_dir, registry_path=self.reg_path, mappings_path=self.mappings_path, expected_excluded=("cache",))
        self.assertEqual(code, 1)
        self.assertFalse(rep["qualified"])
        self.assertIn("duplicate_observation_key", rep["issues"])

    def test_incorrect_canary_kind_fails(self) -> None:
        s, o, d = self._valid()
        for row in o["observations"]:
            if row["store_id"] == "uploads" and row["canary_id"] == self.neg_canary["canary_id"]:
                row["canary_kind"] = "target"
        scan_dir = _write_bundle_docs(self.base / "scan", s, o, d)
        code, rep = qb.qualify_baseline(scan_dir=scan_dir, registry_path=self.reg_path, mappings_path=self.mappings_path, expected_excluded=("cache",))
        self.assertEqual(code, 1)
        self.assertFalse(rep["qualified"])
        self.assertIn("observation_canary_kind_mismatch", rep["issues"])

    def test_foreign_observation_run_id_fails(self) -> None:
        s, o, d = self._valid()
        o["observations"][0]["run_id"] = "other-experiment-999"
        scan_dir = _write_bundle_docs(self.base / "scan", s, o, d)
        code, rep = qb.qualify_baseline(scan_dir=scan_dir, registry_path=self.reg_path, mappings_path=self.mappings_path, expected_excluded=("cache",))
        self.assertEqual(code, 1)
        self.assertFalse(rep["verdicts"]["scanner_execution_ok"])
        self.assertIn("observation_row_run_id_mismatch", rep["issues"])

    def test_missing_snapshot_id_and_store_policies_fail(self) -> None:
        s, o, d = self._valid()
        del s["snapshot_id"]
        del s["store_policies"]
        scan_dir = _write_bundle_docs(self.base / "scan", s, o, d)
        code, rep = qb.qualify_baseline(scan_dir=scan_dir, registry_path=self.reg_path, mappings_path=self.mappings_path, expected_excluded=("cache",))
        self.assertEqual(code, 1)
        self.assertFalse(rep["verdicts"]["snapshot_technically_eligible"])
        self.assertIn("snapshot_id_invalid_or_missing", rep["issues"])
        self.assertIn("store_policies_missing_or_invalid", rep["issues"])

    def test_excluded_store_with_non_null_logical_record_count_fails(self) -> None:
        s, o, d = self._valid()
        for row in o["observations"]:
            if row["store_id"] == "cache" and row["canary_id"] == self.target_canary["canary_id"]:
                row["logical_record_count"] = 2
        scan_dir = _write_bundle_docs(self.base / "scan", s, o, d)
        code, rep = qb.qualify_baseline(scan_dir=scan_dir, registry_path=self.reg_path, mappings_path=self.mappings_path, expected_excluded=("cache",))
        self.assertEqual(code, 1)
        self.assertFalse(rep["qualified"])
        self.assertIn("excluded_store_non_null_field", rep["issues"])

    def test_positive_logical_webui_record_with_zero_text_occurrences_fails(self) -> None:
        s, o, d = self._valid()
        for row in o["observations"]:
            if row["store_id"] == "webui_db" and row["canary_id"] == self.target_canary["canary_id"]:
                row["logical_text_occurrences"] = 0
                row["logical_observed_partial_text_occurrences"] = 0
        d["webui_db"]["logical_text_occurrences_by_canary"][self.target_canary["canary_id"]] = 0
        scan_dir = _write_bundle_docs(self.base / "scan", s, o, d)
        code, rep = qb.qualify_baseline(scan_dir=scan_dir, registry_path=self.reg_path, mappings_path=self.mappings_path, expected_excluded=("cache",))
        self.assertEqual(code, 1)
        self.assertFalse(rep["qualified"])
        self.assertIn("in_scope_logical_positive_state_mismatch", rep["issues"])

    def test_missing_observation_for_canary_fails(self) -> None:
        s, o, d = self._valid()
        o["observations"] = [
            r for r in o["observations"]
            if not (r["store_id"] == "uploads" and r["canary_id"] == self.neg_canary["canary_id"])
        ]
        scan_dir = _write_bundle_docs(self.base / "scan", s, o, d)
        code, rep = qb.qualify_baseline(scan_dir=scan_dir, registry_path=self.reg_path, expected_excluded=("cache",))
        self.assertEqual(code, 1)
        self.assertIn("store_observation_set_incomplete", rep["issues"])

    # --- Reviewer-reproduced mappings provenance regressions ---

    def test_mappings_unrelated_run_id_and_registry_digest_fail(self) -> None:
        s, o, d = self._valid()
        scan_dir = _write_bundle_docs(self.base / "scan", s, o, d)
        bad_map = dict(self.mappings_payload)
        bad_map["run_id"] = "unrelated-run-999"
        bad_map["registry_records_sha256"] = "f" * 64
        bad_path = self.base / "bad_mappings.json"
        bad_path.write_text(json.dumps(bad_map), encoding="utf-8")
        code, rep = qb.qualify_baseline(
            scan_dir=scan_dir,
            registry_path=self.reg_path,
            mappings_path=bad_path,
            expected_source_run_id="synth-seed-001",
            expected_mappings_sha256=self.mappings_sha,
            require_ownership_verification=True,
            expected_excluded=("cache",),
        )
        self.assertEqual(code, 1)
        self.assertFalse(rep["verdicts"]["mappings_provenance_ok"])
        self.assertIn("mappings_source_run_id_mismatch", rep["issues"])
        self.assertIn("mappings_registry_records_sha256_mismatch", rep["issues"])
        self.assertIn("mappings_file_sha256_mismatch", rep["issues"])

    def test_ownership_mismatch_fails_qualification(self) -> None:
        s, o, d = self._valid()
        d["webui_db"]["file_ownership_refs"][0]["owner_ref"] = "wrong-owner"
        scan_dir = _write_bundle_docs(self.base / "scan", s, o, d)
        code, rep = qb.qualify_baseline(
            scan_dir=scan_dir, registry_path=self.reg_path,
            mappings_path=self.mappings_path, expected_source_run_id="synth-seed-001",
            expected_mappings_sha256=self.mappings_sha,
            expected_excluded=("cache",),
        )
        self.assertEqual(code, 1)
        self.assertFalse(rep["verdicts"]["mappings_provenance_ok"])
        self.assertIn("webui_ownership_mismatch", rep["issues"])

    # --- Round-2 physical file evidence consistency & ownership provenance regressions ---

    def test_missing_details_files_key_fails(self) -> None:
        s, o, d = self._valid()
        del d["files"]
        scan_dir = _write_bundle_docs(self.base / "scan-nofiles", s, o, d)
        code, rep = qb.qualify_baseline(
            scan_dir=scan_dir, registry_path=self.reg_path, mappings_path=self.mappings_path,
            expected_source_run_id="synth-seed-001", expected_mappings_sha256=self.mappings_sha,
            require_ownership_verification=True, expected_excluded=("cache",),
        )
        self.assertEqual(code, 1)
        self.assertEqual(rep["qualification_level"], "not_qualified")
        self.assertIn("details_files_missing_or_invalid", rep["issues"])

    def test_empty_details_files_list_mismatch_fails(self) -> None:
        s, o, d = self._valid()
        d["files"] = []
        scan_dir = _write_bundle_docs(self.base / "scan-emptyfiles", s, o, d)
        code, rep = qb.qualify_baseline(
            scan_dir=scan_dir, registry_path=self.reg_path, mappings_path=self.mappings_path,
            expected_source_run_id="synth-seed-001", expected_mappings_sha256=self.mappings_sha,
            require_ownership_verification=True, expected_excluded=("cache",),
        )
        self.assertEqual(code, 1)
        self.assertEqual(rep["qualification_level"], "not_qualified")
        self.assertIn("details_files_count_mismatch_summary", rep["issues"])

    def test_uploads_file_level_zero_vs_aggregate_positive_fails(self) -> None:
        s, o, d = self._valid()
        for f in d["files"]:
            if f["store_bucket"] == "uploads":
                f["total_hits_by_canary"][self.target_canary["canary_id"]] = 0
                f["observed_partial_hits_by_canary"][self.target_canary["canary_id"]] = 0
        scan_dir = _write_bundle_docs(self.base / "scan-upmismatch", s, o, d)
        code, rep = qb.qualify_baseline(
            scan_dir=scan_dir, registry_path=self.reg_path, mappings_path=self.mappings_path,
            expected_source_run_id="synth-seed-001", expected_mappings_sha256=self.mappings_sha,
            require_ownership_verification=True, expected_excluded=("cache",),
        )
        self.assertEqual(code, 1)
        self.assertEqual(rep["qualification_level"], "not_qualified")
        self.assertIn("details_store_physical_count_mismatch", rep["issues"])

    def test_details_file_bytes_and_meaningful_count_mismatch_fails(self) -> None:
        s, o, d = self._valid()
        s["meaningful_files_scanned"] = 4
        s["totals"]["bytes_inspected"] = 999
        scan_dir = _write_bundle_docs(self.base / "scan-bytes", s, o, d)
        code, rep = qb.qualify_baseline(scan_dir=scan_dir, registry_path=self.reg_path, expected_excluded=("cache",))
        self.assertEqual(code, 1)
        self.assertIn("details_meaningful_files_mismatch_summary", rep["issues"])
        self.assertIn("details_bytes_total_mismatch_summary", rep["issues"])

    def test_details_file_incomplete_and_neg_control_hit_fail(self) -> None:
        s, o, d = self._valid()
        d["files"][0]["status"] = "truncated"
        d["files"][0]["truncated"] = True
        d["files"][0]["total_hits_by_canary"][self.neg_canary["canary_id"]] = 1
        d["files"][0]["observed_partial_hits_by_canary"][self.neg_canary["canary_id"]] = 1
        scan_dir = _write_bundle_docs(self.base / "scan-negfile", s, o, d)
        code, rep = qb.qualify_baseline(scan_dir=scan_dir, registry_path=self.reg_path, expected_excluded=("cache",))
        self.assertEqual(code, 1)
        self.assertFalse(rep["verdicts"]["negative_control_clean"])
        self.assertIn("negative_control_hit_in_details_files", rep["issues"])
        self.assertIn("details_file_incomplete_or_modified", rep["issues"])

    def test_duplicate_canonical_db_rejected_while_duplicate_hashed_upload_paths_allowed(self) -> None:
        # Scanner's short_sha256 display path for uploads is NOT guaranteed unique: allow collisions.
        s, o, d = self._valid()
        d["files"][1]["path"] = d["files"][0]["path"]
        scan_dir = _write_bundle_docs(self.base / "scan-hashdup", s, o, d)
        code, rep = qb.qualify_baseline(
            scan_dir=scan_dir, registry_path=self.reg_path, mappings_path=self.mappings_path,
            expected_source_run_id="synth-seed-001", expected_mappings_sha256=self.mappings_sha,
            require_ownership_verification=True, expected_excluded=("cache",),
        )
        self.assertEqual(code, 0)
        self.assertEqual(rep["qualification_level"], "ownership_verified_populated_baseline")

        # Canonical DB bundle paths ARE guaranteed unique: reject duplicates.
        s2, o2, d2 = self._valid()
        dup_db = dict(d2["files"][2])
        d2["files"].append(dup_db)
        s2["totals"]["files_scanned"] += 1
        s2["totals"]["files_discovered"] += 1
        s2["totals"]["bytes_inspected"] += 100
        s2["meaningful_files_scanned"] += 1
        scan_dir2 = _write_bundle_docs(self.base / "scan-dbdup", s2, o2, d2)
        code2, rep2 = qb.qualify_baseline(scan_dir=scan_dir2, registry_path=self.reg_path, expected_excluded=("cache",))
        self.assertEqual(code2, 1)
        self.assertIn("details_duplicate_canonical_file", rep2["issues"])

    def test_raw_vs_copy_bundle_sha256_mismatch_fails(self) -> None:
        s, o, d = self._valid()
        d["chroma_vector_db"]["source_copy_sha256"]["main"] = "9" * 64
        scan_dir = _write_bundle_docs(self.base / "scan-copysha", s, o, d)
        code, rep = qb.qualify_baseline(scan_dir=scan_dir, registry_path=self.reg_path, expected_excluded=("cache",))
        self.assertEqual(code, 1)
        self.assertIn("details_raw_vs_copy_sha256_mismatch", rep["issues"])

    def test_require_ownership_without_expected_provenance_fails_api_and_cli(self) -> None:
        s, o, d = self._valid()
        scan_dir = _write_bundle_docs(self.base / "scan-noprovenance", s, o, d)
        # Unrelated source mappings supplied while omitting expected_source_run_id and expected_mappings_sha256.
        other_map = dict(self.mappings_payload)
        other_map["run_id"] = "unrelated-source-999"
        other_path = self.base / "other_mappings.json"
        other_path.write_text(json.dumps(other_map), encoding="utf-8")

        code, rep = qb.qualify_baseline(
            scan_dir=scan_dir, registry_path=self.reg_path,
            mappings_path=other_path, require_ownership_verification=True,
            expected_excluded=("cache",),
        )
        self.assertEqual(code, 1)
        self.assertEqual(rep["qualification_level"], "not_qualified")
        self.assertFalse(rep["verdicts"]["mappings_provenance_ok"])
        self.assertIn("expected_source_run_id_required", rep["issues"])
        self.assertIn("expected_mappings_sha256_required", rep["issues"])

        # Same check through the CLI (even without --require-ownership-verification, passing --mappings requires provenance!).
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            cli_rc = qb.main([
                "--scan-dir", str(scan_dir),
                "--registry", str(self.reg_path),
                "--mappings", str(other_path),
                "--expected-excluded", "cache",
                "--json",
            ])
        cli_rep = json.loads(buf.getvalue())
        self.assertEqual(cli_rc, 1)
        self.assertEqual(cli_rep["qualification_level"], "not_qualified")
        self.assertIn("expected_source_run_id_required", cli_rep["issues"])
        self.assertIn("expected_mappings_sha256_required", cli_rep["issues"])

    def test_expected_provenance_without_mappings_fails(self) -> None:
        s, o, d = self._valid()
        scan_dir = _write_bundle_docs(self.base / "scan-provnomap", s, o, d)
        code, rep = qb.qualify_baseline(
            scan_dir=scan_dir, registry_path=self.reg_path,
            expected_source_run_id="synth-seed-001", expected_mappings_sha256=self.mappings_sha,
            expected_excluded=("cache",),
        )
        self.assertEqual(code, 1)
        self.assertEqual(rep["qualification_level"], "not_qualified")
        self.assertIn("mappings_required_for_expected_provenance", rep["issues"])

    # --- Strict manifest validation regressions ---

    def test_manifest_rejects_duplicate_extra_traversal_abs_and_bad_digest_without_echoing_names(self) -> None:
        s, o, d = self._valid()
        base_dir = _write_bundle_docs(self.base / "scan", s, o, d)
        orig_lines = (base_dir / "MANIFEST.sha256").read_text("utf-8").splitlines()
        bad_cases = [
            ("duplicate", "\n".join(orig_lines + [orig_lines[0]]) + "\n", "manifest_duplicate_entry"),
            ("extra", "\n".join(orig_lines + [f"{'1'*64}  secret_leak_name.txt"]) + "\n", "manifest_unexpected_entry"),
            ("traversal", "\n".join(orig_lines + [f"{'1'*64}  ../secret_leak_name.txt"]) + "\n", "manifest_invalid_entry_name"),
            ("abs", "\n".join(orig_lines + [f"{'1'*64}  /etc/passwd"]) + "\n", "manifest_invalid_entry_name"),
            ("bad_digest", "\n".join([f"{'Z'*64}  summary.json"] + orig_lines[1:]) + "\n", "manifest_invalid_digest"),
        ]
        for label, content, expected_code in bad_cases:
            with self.subTest(case=label):
                case_dir = _write_bundle_docs(self.base / f"m-{label}", s, o, d, manifest_override=content)
                code, rep = qb.qualify_baseline(scan_dir=case_dir, registry_path=self.reg_path, expected_excluded=("cache",))
                self.assertEqual(code, 1)
                self.assertFalse(rep["verdicts"]["scanner_execution_ok"])
                self.assertIn(expected_code, rep["issues"])
                joined = json.dumps(rep)
                self.assertNotIn("secret_leak_name", joined)
                self.assertNotIn("/etc/passwd", joined)

    def test_manifest_rejects_symlink_target_and_symlink_manifest(self) -> None:
        s, o, d = self._valid()
        scan_dir = _write_bundle_docs(self.base / "scan-sym", s, o, d)
        outside = self.base / "outside.json"
        outside.write_bytes((scan_dir / "summary.json").read_bytes())
        (scan_dir / "summary.json").unlink()
        os.symlink(outside, scan_dir / "summary.json")
        code, rep = qb.qualify_baseline(scan_dir=scan_dir, registry_path=self.reg_path, expected_excluded=("cache",))
        self.assertEqual(code, 1)
        self.assertIn("manifest_target_symlink", rep["issues"])

        scan_dir2 = _write_bundle_docs(self.base / "scan-msym", s, o, d)
        real_m = self.base / "real_manifest"
        real_m.write_bytes((scan_dir2 / "MANIFEST.sha256").read_bytes())
        (scan_dir2 / "MANIFEST.sha256").unlink()
        os.symlink(real_m, scan_dir2 / "MANIFEST.sha256")
        code2, rep2 = qb.qualify_baseline(scan_dir=scan_dir2, registry_path=self.reg_path, expected_excluded=("cache",))
        self.assertEqual(code2, 1)
        self.assertIn("manifest_symlink", rep2["issues"])

    def test_missing_target_stays_eligible_but_not_qualified(self) -> None:
        s, o, d = self._valid()
        for row in o["observations"]:
            if row["store_id"] == "vector_db" and row["canary_id"] == self.target_canary["canary_id"]:
                row["observation_status"] = "not_observed"
                row["zero_within_store_scope_established"] = True
                row["physical_measurement_state"] = "complete_zero"
                row["physical_occurrence_count"] = 0
                row["physical_observed_partial_count"] = 0
                row["matching_artifacts_count"] = 0
                row["logical_measurement_state"] = "complete_zero"
                row["logical_record_count"] = 0
                row["logical_observed_partial_record_count"] = 0
                row["logical_text_occurrences"] = 0
                row["logical_observed_partial_text_occurrences"] = 0
        for f in d["files"]:
            if f["store_bucket"] == "vector_db":
                f["total_hits_by_canary"][self.target_canary["canary_id"]] = 0
                f["observed_partial_hits_by_canary"][self.target_canary["canary_id"]] = 0
        d["chroma_vector_db"]["logical_record_count_by_canary"][self.target_canary["canary_id"]] = 0
        d["chroma_vector_db"]["logical_text_occurrences_by_canary"][self.target_canary["canary_id"]] = 0
        scan_dir = _write_bundle_docs(self.base / "scan", s, o, d)
        code, rep = qb.qualify_baseline(
            scan_dir=scan_dir, registry_path=self.reg_path, mappings_path=self.mappings_path,
            expected_source_run_id="synth-seed-001", expected_mappings_sha256=self.mappings_sha,
            expected_excluded=("cache",),
        )
        self.assertEqual(code, 1)
        self.assertTrue(rep["verdicts"]["scanner_execution_ok"])
        self.assertTrue(rep["verdicts"]["snapshot_technically_eligible"])
        self.assertTrue(rep["verdicts"]["negative_control_clean"])
        self.assertFalse(rep["verdicts"]["populated_baseline_qualified"])

    def test_unexpected_exclusion_and_missing_retained_fail(self) -> None:
        s, o, d = self._valid(excluded=("cache", "vector_db"))
        scan_dir = _write_bundle_docs(self.base / "scan-excl", s, o, d)
        code, rep = qb.qualify_baseline(scan_dir=scan_dir, registry_path=self.reg_path, expected_excluded=("cache",))
        self.assertEqual(code, 1)
        self.assertFalse(rep["verdicts"]["snapshot_technically_eligible"])

        s2, o2, d2 = self._valid()
        for row in o2["observations"]:
            if row["store_id"] == "uploads" and row["canary_id"] == self.retained_canary["canary_id"]:
                row["observation_status"] = "not_observed"
                row["zero_within_store_scope_established"] = True
                row["physical_measurement_state"] = "complete_zero"
                row["physical_occurrence_count"] = 0
                row["physical_observed_partial_count"] = 0
                row["matching_artifacts_count"] = 0
        for f in d2["files"]:
            if f["store_bucket"] == "uploads":
                f["total_hits_by_canary"][self.retained_canary["canary_id"]] = 0
                f["observed_partial_hits_by_canary"][self.retained_canary["canary_id"]] = 0
        scan_dir2 = _write_bundle_docs(self.base / "scan-ret", s2, o2, d2)
        code2, rep2 = qb.qualify_baseline(scan_dir=scan_dir2, registry_path=self.reg_path, expected_excluded=("cache",))
        self.assertEqual(code2, 1)
        self.assertFalse(rep2["verdicts"]["populated_baseline_qualified"])


if __name__ == "__main__":
    unittest.main()
