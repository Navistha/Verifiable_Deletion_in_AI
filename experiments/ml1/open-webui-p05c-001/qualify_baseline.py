"""Independent populated-baseline qualification checker (ML 1, P05 Step C).

Python 3.11 standard library only. Reads sanitized output produced by
ml/apps-audit/scanners/openwebui_scan.py (`ml1-scan-evidence` schema v2) plus verified
canary registry metadata (and optional mappings.json) to evaluate the Step C
populated-baseline qualification policy documented in ml/apps-audit/scanners/README.md.

Does NOT modify the generic scanner, does NOT hardcode P05A IDs/markers/counts,
and NEVER prints raw markers, seeds, credentials, emails, arbitrary manifest names,
or app user UUIDs.

Explicitly separates verdicts:
  A. scanner_execution_ok          (strict manifest, schema v2, exit 0, no mid-scan change)
  B. snapshot_technically_eligible (quiesced_copy, content_sha256, complete, exact exclusions/policies)
  C. negative_control_clean        (clean status, zero hits across EVERY in-scope store incl. other_artifacts)
  D. populated_baseline_qualified  (every planted canary present in uploads/webui_db/vector_db + consistent counts)
  E. mappings_provenance_ok        (when supplied: source run_id, registry digest/name, optional file SHA-256, owner refs)

Qualification levels:
  ownership_verified_populated_baseline   A+B+C+D+E passed with verified mappings
  presence_only_without_ownership_verification  A+B+C+D passed without --mappings (only when not required)
  not_qualified                           one or more required checks failed

Exit codes:
  0  qualified at the requested level (still subject to explicit remaining_limitations)
  1  one or more qualification checks failed
  2  invalid arguments or unreadable inputs
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]

EXPECTED_EVIDENCE_FILES = frozenset({"summary.json", "observations.json", "details.json"})
REQUIRED_PROFILE_STORES = ("uploads", "webui_db", "vector_db", "cache")
RAW_ONLY_STORES = frozenset({"uploads", "cache", "other_artifacts"})
LOGICAL_STORES = frozenset({"webui_db", "vector_db"})
REQUIRED_POPULATED_STORES = (
    ("uploads", "physical"),
    ("webui_db", "logical"),
    ("vector_db", "logical"),
)
ALLOWED_STORE_POLICIES = frozenset({
    "required_inspected",
    "required_missing",
    "required_unreadable",
    "explicitly_excluded",
    "optional_absent",
    "optional_inspected",
    "unexpected_filesystem_type",
    "inspected_unexpected_or_extra",
})
ALLOWED_STORE_BUCKETS = frozenset(REQUIRED_PROFILE_STORES) | {"other_artifacts"}
CANONICAL_UNIQUE_DB_PATHS = frozenset({
    "webui.db",
    "webui.db-wal",
    "webui.db-shm",
    "webui.db-journal",
    "vector_db/chroma.sqlite3",
    "vector_db/chroma.sqlite3-wal",
    "vector_db/chroma.sqlite3-shm",
    "vector_db/chroma.sqlite3-journal",
})
REQUIRED_FILE_ENTRY_KEYS = frozenset({
    "path",
    "store_bucket",
    "expected_size",
    "bytes_inspected",
    "status",
    "error_code",
    "truncated",
    "modified_during_scan",
    "is_empty",
    "all_zero",
    "file_sha256",
    "total_hits_by_canary",
    "observed_partial_hits_by_canary",
})
BAD_STORE_POLICY_STATES = frozenset({"required_missing", "required_unreadable", "unexpected_filesystem_type"})

RUN_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
SHA256_RE = re.compile(r"[0-9a-f]{64}")
SNAPSHOT_ID_RE = re.compile(r"sha256:[0-9a-f]{64}")

DEFAULT_LIMITATIONS_BEFORE_DELETION = (
    "cache/ store not independently scanned when excluded from non-cache copy.",
    "HNSW binary graph decoding remains pending (all_zero never proves absent embeddings).",
    "Fresh independent chromadb 1.5.9 Python API cross-check remains pending outside Docker.",
    "Chroma collections mapping verifies canary collection identity only (no user_id stored in collections).",
    "No matched restart-control and deletion branches created yet (Step D).",
    "DELETE /api/v1/files/{id} source cleanup body not yet verified (Step E).",
    "No deletion experiment has been performed yet (Step F).",
)

EXCLUDED_NULL_FIELDS = (
    "physical_occurrence_count",
    "physical_observed_partial_count",
    "matching_artifacts_count",
    "logical_text_occurrences",
    "logical_observed_partial_text_occurrences",
    "logical_record_count",
    "logical_observed_partial_record_count",
    "files_inspected",
    "bytes_inspected",
)


def _open_regular_nofollow(path: Path) -> int:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    return os.open(path, flags)


def sha256_file_nofollow(path: Path) -> str:
    fd = _open_regular_nofollow(path)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError("not_regular_file")
        digest = hashlib.sha256()
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            while chunk := handle.read(65536):
                digest.update(chunk)
        return digest.hexdigest()
    finally:
        if fd >= 0:
            os.close(fd)


def _is_nonneg_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_valid_manifest_entry_name(name: str) -> bool:
    if not name or "\\" in name or "/" in name or name in (".", ".."):
        return False
    if os.path.isabs(name):
        return False
    return True


def verify_manifest(scan_dir: Path) -> tuple[bool, list[str], str | None]:
    """Strictly validate MANIFEST.sha256 structure before opening any listed target.

    Accepts exactly one entry each for summary.json, observations.json, and details.json.
    Never echoes arbitrary manifest filenames or paths into error codes.
    """
    if not scan_dir.exists() or scan_dir.is_symlink() or not scan_dir.is_dir():
        return False, ["scan_dir_invalid"], None
    manifest = scan_dir / "MANIFEST.sha256"
    try:
        st = os.lstat(manifest)
    except OSError:
        return False, ["manifest_missing"], None
    if stat.S_ISLNK(st.st_mode):
        return False, ["manifest_symlink"], None
    if not stat.S_ISREG(st.st_mode):
        return False, ["manifest_not_regular_file"], None

    try:
        raw_bytes = _read_regular_bytes(manifest)
        raw_text = raw_bytes.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return False, ["manifest_unreadable"], None

    manifest_sha = hashlib.sha256(raw_bytes).hexdigest()
    lines = [line for line in raw_text.splitlines() if line != ""]
    if not lines:
        return False, ["manifest_empty"], manifest_sha

    parsed: dict[str, str] = {}
    issues: list[str] = []
    for line in lines:
        parts = line.split("  ")
        if len(parts) != 2:
            issues.append("manifest_malformed_line")
            continue
        expected_sha, name = parts
        if SHA256_RE.fullmatch(expected_sha) is None:
            issues.append("manifest_invalid_digest")
            continue
        if not _is_valid_manifest_entry_name(name):
            issues.append("manifest_invalid_entry_name")
            continue
        if name not in EXPECTED_EVIDENCE_FILES:
            issues.append("manifest_unexpected_entry")
            continue
        if name in parsed:
            issues.append("manifest_duplicate_entry")
            continue
        parsed[name] = expected_sha

    if set(parsed) != EXPECTED_EVIDENCE_FILES:
        issues.append("manifest_missing_entry")

    # Refuse opening ANY target file until the entire manifest structure is clean.
    if issues:
        return False, sorted(set(issues)), manifest_sha

    for name in sorted(EXPECTED_EVIDENCE_FILES):
        target = scan_dir / name
        try:
            tst = os.lstat(target)
        except OSError:
            issues.append("manifest_target_missing")
            continue
        if stat.S_ISLNK(tst.st_mode):
            issues.append("manifest_target_symlink")
            continue
        if not stat.S_ISREG(tst.st_mode):
            issues.append("manifest_target_not_regular_file")
            continue
        try:
            actual_sha = sha256_file_nofollow(target)
        except OSError:
            issues.append("manifest_target_unreadable")
            continue
        if actual_sha != parsed[name]:
            issues.append("manifest_digest_mismatch")

    return (len(issues) == 0), sorted(set(issues)), manifest_sha


def _read_regular_bytes(path: Path) -> bytes:
    fd = _open_regular_nofollow(path)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError("not_regular_file")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            return handle.read()
    finally:
        if fd >= 0:
            os.close(fd)


def _load_registry_meta(registry_path: Path) -> tuple[str, str, dict[str, int], dict[str, dict[str, Any]]]:
    """Load only non-sensitive canary metadata; never returns seeds or raw markers."""
    sys.path.insert(0, str(REPO_ROOT / "ml/apps-audit/canaries"))
    import registry as reg  # type: ignore[import-not-found]

    doc = reg.load_registry(registry_path)
    verified = reg.verify_registry(doc)
    by_id: dict[str, dict[str, Any]] = {}
    for c in verified:
        by_id[c.canary_id] = {
            "canary_id": c.canary_id,
            "kind": c.kind,
            "plant": c.plant,
            "marker_sha256": c.marker_sha256,
            "synthetic_user_id": c.synthetic_user_id,
            "synthetic_document_id": c.synthetic_document_id,
        }
    return str(doc["records_sha256"]), str(doc["name"]), dict(doc["counts"]), by_id


def _validate_summary(
    summary: Any,
    *,
    expected_records_sha: str,
    expected_reg_name: str,
    expected_reg_counts: dict[str, int],
    expected_excl_set: set[str],
) -> tuple[list[str], list[str], list[str], dict[str, str]]:
    """Validate summary.json structure and return (exec_issues, elig_issues, neg_issues, store_policies)."""
    exec_issues: list[str] = []
    elig_issues: list[str] = []
    neg_issues: list[str] = []
    store_policies: dict[str, str] = {}

    if not isinstance(summary, dict):
        return ["summary_not_object"], ["snapshot_metadata_invalid"], ["negative_control_metadata_invalid"], {}

    if summary.get("format") != "ml1-scan-evidence" or type(summary.get("schema_version")) is not int or summary.get("schema_version") != 2:
        exec_issues.append("unexpected_summary_schema")
    run_id = summary.get("run_id")
    if not isinstance(run_id, str) or RUN_ID_RE.fullmatch(run_id) is None:
        exec_issues.append("summary_run_id_invalid")
    if type(summary.get("exit_code")) is not int or summary.get("exit_code") != 0:
        exec_issues.append("scanner_exit_nonzero")
    if summary.get("snapshot_changed_during_scan") is not False:
        exec_issues.append("snapshot_changed_during_scan")
    if summary.get("snapshot_change_codes") != []:
        exec_issues.append("snapshot_change_codes_nonempty")
    if summary.get("discovery_issues") != []:
        exec_issues.append("discovery_issues_nonempty")

    reg_meta = summary.get("registry")
    if not isinstance(reg_meta, dict):
        exec_issues.append("summary_registry_missing")
    else:
        if reg_meta.get("records_sha256") != expected_records_sha:
            exec_issues.append("registry_records_sha256_mismatch")
        if reg_meta.get("name") != expected_reg_name:
            exec_issues.append("registry_name_mismatch")
        if reg_meta.get("counts") != expected_reg_counts:
            exec_issues.append("registry_counts_mismatch")

    totals = summary.get("totals")
    if not isinstance(totals, dict):
        exec_issues.append("summary_totals_missing")
    else:
        fs = totals.get("files_scanned")
        fd = totals.get("files_discovered")
        bi = totals.get("bytes_inspected")
        un = totals.get("unreadable_discovery_entries")
        if not _is_nonneg_int(fs) or fs < 1:
            elig_issues.append("totals_files_scanned_invalid")
        if not _is_nonneg_int(fd) or fd != fs:
            elig_issues.append("totals_files_discovered_mismatch")
        if not _is_nonneg_int(bi):
            elig_issues.append("totals_bytes_inspected_invalid")
        if not _is_nonneg_int(un) or un != 0:
            elig_issues.append("totals_unreadable_entries_nonzero")

    snap_id = summary.get("snapshot_id")
    if not isinstance(snap_id, str) or SNAPSHOT_ID_RE.fullmatch(snap_id) is None:
        elig_issues.append("snapshot_id_invalid_or_missing")
    if summary.get("snapshot_identity_basis") != "content_sha256":
        elig_issues.append("snapshot_identity_basis_not_content_sha256")
    if summary.get("snapshot_kind") != "quiesced_copy":
        elig_issues.append("snapshot_kind_not_quiesced")
    if not isinstance(summary.get("snapshot_profile"), str) or not summary["snapshot_profile"]:
        elig_issues.append("snapshot_profile_missing")
    elif summary["snapshot_profile"] != "open-webui-pilot":
        elig_issues.append("snapshot_profile_unexpected")
    expected_class = "restricted_diagnostic_complete" if expected_excl_set else "full_complete"
    if summary.get("inspection_classification") != expected_class:
        elig_issues.append("inspection_classification_unexpected")
    if summary.get("quiesced_snapshot_eligible") is not True:
        elig_issues.append("quiesced_snapshot_eligible_not_true")
    if summary.get("coverage_complete_in_scope") is not True:
        elig_issues.append("coverage_incomplete_in_scope")
    if not _is_nonneg_int(summary.get("meaningful_files_scanned")) or summary["meaningful_files_scanned"] < 1:
        elig_issues.append("no_meaningful_files_scanned")

    excl_raw = summary.get("exclusions")
    if not isinstance(excl_raw, list):
        elig_issues.append("exclusions_not_list")
        actual_excl_set: set[str] = set()
    else:
        actual_excl_set = set()
        for item in excl_raw:
            if not isinstance(item, dict) or not isinstance(item.get("store_id"), str) or not isinstance(item.get("reason"), str) or not item["reason"]:
                elig_issues.append("exclusion_entry_malformed")
                continue
            sid = item["store_id"]
            if sid in actual_excl_set:
                elig_issues.append("exclusion_duplicate_store")
                continue
            actual_excl_set.add(sid)
        if actual_excl_set != expected_excl_set:
            elig_issues.append("exclusion_set_mismatch")

    policies_raw = summary.get("store_policies")
    if not isinstance(policies_raw, dict) or not policies_raw:
        elig_issues.append("store_policies_missing_or_invalid")
    else:
        for sid, state in policies_raw.items():
            if not isinstance(sid, str) or not isinstance(state, str) or state not in ALLOWED_STORE_POLICIES:
                elig_issues.append("store_policy_invalid")
                continue
            store_policies[sid] = state
            if state in BAD_STORE_POLICY_STATES:
                elig_issues.append("store_policy_bad_state")
        for req_sid in REQUIRED_PROFILE_STORES:
            if req_sid not in store_policies:
                elig_issues.append("store_policy_required_store_missing")
                continue
            expected_state = "explicitly_excluded" if req_sid in expected_excl_set else "required_inspected"
            if store_policies[req_sid] != expected_state:
                elig_issues.append("store_policy_state_mismatch")
        allowed_policy_stores = set(REQUIRED_PROFILE_STORES) | {"other_artifacts"}
        if not set(store_policies) <= allowed_policy_stores:
            elig_issues.append("store_policy_unexpected_store")
        if "other_artifacts" in store_policies and store_policies["other_artifacts"] != "inspected_unexpected_or_extra":
            elig_issues.append("store_policy_other_artifacts_invalid")

    if summary.get("negative_control_status") != "clean":
        neg_issues.append("negative_control_status_not_clean")
    if summary.get("negative_control_clean") is not True:
        neg_issues.append("negative_control_clean_not_true")
    if summary.get("negative_control_hits") != []:
        neg_issues.append("negative_control_hits_nonempty")

    return exec_issues, elig_issues, neg_issues, store_policies


def _validate_observations(
    obs_doc: Any,
    *,
    expected_run_id: str | None,
    reg_by_id: dict[str, dict[str, Any]],
    store_policies: dict[str, str],
    expected_excl_set: set[str],
) -> tuple[list[str], list[str], list[str], dict[tuple[str, str], dict[str, Any]]]:
    """Validate observations.json strictly BEFORE building the lookup map."""
    exec_issues: list[str] = []
    neg_issues: list[str] = []
    base_issues: list[str] = []
    obs_by_key: dict[tuple[str, str], dict[str, Any]] = {}

    if not isinstance(obs_doc, dict):
        return ["observations_not_object"], [], ["observations_invalid"], {}
    if obs_doc.get("format") != "ml1-scan-evidence" or type(obs_doc.get("schema_version")) is not int or obs_doc.get("schema_version") != 2:
        exec_issues.append("unexpected_observations_schema")
    if expected_run_id is None or obs_doc.get("run_id") != expected_run_id:
        exec_issues.append("observations_run_id_mismatch")

    rows = obs_doc.get("observations")
    if not isinstance(rows, list) or not rows:
        base_issues.append("observations_empty_or_invalid")
        return exec_issues, neg_issues, base_issues, {}

    expected_stores = set(store_policies) if store_policies else set(REQUIRED_PROFILE_STORES)
    expected_canary_ids = set(reg_by_id)
    seen_keys: set[tuple[str, str]] = set()
    store_canaries_seen: dict[str, set[str]] = {}

    for row in rows:
        if not isinstance(row, dict):
            base_issues.append("observation_row_not_object")
            continue
        sid = row.get("store_id")
        cid = row.get("canary_id")
        if not isinstance(sid, str) or not sid or not isinstance(cid, str) or not cid:
            base_issues.append("observation_key_missing_or_invalid")
            continue
        key = (sid, cid)
        if key in seen_keys:
            base_issues.append("duplicate_observation_key")
            continue
        seen_keys.add(key)

        if row.get("run_id") != expected_run_id:
            exec_issues.append("observation_row_run_id_mismatch")

        reg_entry = reg_by_id.get(cid)
        if reg_entry is None:
            base_issues.append("observation_unknown_canary_id")
            continue
        if row.get("canary_kind") != reg_entry["kind"]:
            base_issues.append("observation_canary_kind_mismatch")
        if row.get("marker_sha256") != reg_entry["marker_sha256"]:
            base_issues.append("observation_marker_sha256_mismatch")

        if sid not in expected_stores:
            base_issues.append("observation_unexpected_store")
        elif row.get("store_policy_state") != store_policies.get(sid):
            base_issues.append("observation_store_policy_mismatch")

        store_canaries_seen.setdefault(sid, set()).add(cid)
        obs_by_key[key] = row

        # Validate negative-control cleanliness even before deciding store classification,
        # so any positive hit anywhere (including other_artifacts) always fails Verdict C.
        is_neg = reg_entry["kind"] == "negative_control"
        any_pos_val = any(
            _is_nonneg_int(row.get(f)) and row[f] > 0
            for f in (
                "physical_occurrence_count",
                "physical_observed_partial_count",
                "matching_artifacts_count",
                "logical_text_occurrences",
                "logical_observed_partial_text_occurrences",
                "logical_record_count",
                "logical_observed_partial_record_count",
            )
        )
        if is_neg and (any_pos_val or row.get("observation_status") == "present"):
            neg_issues.append("negative_control_positive_observation")

        if sid in expected_excl_set:
            if row.get("store_policy_state") != "explicitly_excluded":
                base_issues.append("excluded_store_policy_invalid")
            if row.get("observation_status") != "out_of_scope":
                base_issues.append("excluded_store_status_not_out_of_scope")
            if row.get("coverage_status") != "out_of_scope":
                base_issues.append("excluded_store_coverage_not_out_of_scope")
            if row.get("zero_within_store_scope_established") is not False:
                base_issues.append("excluded_store_zero_flag_invalid")
            if row.get("physical_measurement_state") != "out_of_scope":
                base_issues.append("excluded_store_physical_state_invalid")
            expected_excl_log = "not_applicable" if sid in RAW_ONLY_STORES else "out_of_scope"
            if row.get("logical_measurement_state") != expected_excl_log:
                base_issues.append("excluded_store_logical_state_invalid")
            for field in EXCLUDED_NULL_FIELDS:
                if row.get(field) is not None:
                    base_issues.append("excluded_store_non_null_field")
            continue

        # In-scope store checks (uploads, webui_db, vector_db, cache if not excluded, other_artifacts if present).
        if row.get("coverage_status") != "complete":
            base_issues.append("in_scope_coverage_incomplete")
        if row.get("error_codes") != []:
            base_issues.append("in_scope_error_codes_nonempty")
        files_n = row.get("files_inspected")
        bytes_n = row.get("bytes_inspected")
        if not _is_nonneg_int(files_n) or not _is_nonneg_int(bytes_n):
            base_issues.append("in_scope_inspection_totals_invalid")

        has_logical = sid in LOGICAL_STORES
        phys_tot = row.get("physical_occurrence_count")
        phys_part = row.get("physical_observed_partial_count")
        match_art = row.get("matching_artifacts_count")
        phys_state = row.get("physical_measurement_state")
        phys_ok = _is_nonneg_int(phys_tot) and _is_nonneg_int(phys_part) and _is_nonneg_int(match_art)
        if not phys_ok:
            base_issues.append("in_scope_physical_counts_invalid")
        else:
            if phys_part != phys_tot:
                base_issues.append("in_scope_physical_partial_mismatch")
            if _is_nonneg_int(files_n) and match_art > files_n:
                base_issues.append("in_scope_matching_artifacts_exceed_files")
            if phys_tot == 0:
                if phys_state != "complete_zero" or match_art != 0:
                    base_issues.append("in_scope_physical_zero_state_mismatch")
            else:
                if phys_state != "complete_positive" or match_art < 1 or match_art > phys_tot:
                    base_issues.append("in_scope_physical_positive_state_mismatch")

        log_state = row.get("logical_measurement_state")
        log_rec = row.get("logical_record_count")
        log_rec_part = row.get("logical_observed_partial_record_count")
        log_occ = row.get("logical_text_occurrences")
        log_occ_part = row.get("logical_observed_partial_text_occurrences")
        if has_logical:
            log_ok = (
                _is_nonneg_int(log_rec)
                and _is_nonneg_int(log_rec_part)
                and _is_nonneg_int(log_occ)
                and _is_nonneg_int(log_occ_part)
            )
            if not log_ok:
                base_issues.append("in_scope_logical_counts_invalid")
            else:
                if log_rec_part != log_rec or log_occ_part != log_occ:
                    base_issues.append("in_scope_logical_partial_mismatch")
                if log_rec == 0:
                    if log_occ != 0 or log_state != "complete_zero":
                        base_issues.append("in_scope_logical_zero_state_mismatch")
                else:
                    # Every distinct matching logical record must contain >= 1 text occurrence.
                    if log_occ < log_rec or log_state != "complete_positive":
                        base_issues.append("in_scope_logical_positive_state_mismatch")
        else:
            if log_state != "not_applicable" or any(x is not None for x in (log_rec, log_rec_part, log_occ, log_occ_part)):
                base_issues.append("raw_only_store_logical_fields_invalid")

        if phys_ok and (not has_logical or (_is_nonneg_int(log_rec) and _is_nonneg_int(log_occ))):
            positive = (phys_tot > 0) or (has_logical and (log_rec > 0 or log_occ > 0))
            if positive:
                if row.get("observation_status") != "present" or row.get("zero_within_store_scope_established") is not False:
                    base_issues.append("observation_positive_status_mismatch")
            else:
                if row.get("observation_status") != "not_observed" or row.get("zero_within_store_scope_established") is not True:
                    base_issues.append("observation_zero_status_mismatch")

            if is_neg and (positive or row.get("observation_status") != "not_observed" or row.get("zero_within_store_scope_established") is not True):
                neg_issues.append("negative_control_not_clean_in_store")

    # Ensure every expected store (incl. other_artifacts if present in policies) covers ALL registry canaries.
    for sid in sorted(expected_stores):
        if store_canaries_seen.get(sid) != expected_canary_ids:
            base_issues.append("store_observation_set_incomplete")

    return exec_issues, neg_issues, base_issues, obs_by_key


def _validate_details_consistency(
    details: Any,
    *,
    summary: Any,
    expected_run_id: str | None,
    reg_by_id: dict[str, dict[str, Any]],
    store_policies: dict[str, str],
    expected_excl_set: set[str],
    obs_by_key: dict[tuple[str, str], dict[str, Any]],
) -> tuple[list[str], list[str], list[str]]:
    exec_issues: list[str] = []
    neg_issues: list[str] = []
    base_issues: list[str] = []

    if not isinstance(details, dict):
        return ["details_not_object"], [], ["details_invalid"]
    if details.get("format") != "ml1-scan-evidence" or type(details.get("schema_version")) is not int or details.get("schema_version") != 2:
        exec_issues.append("unexpected_details_schema")
    if expected_run_id is None or details.get("run_id") != expected_run_id:
        exec_issues.append("details_run_id_mismatch")

    neg_ids = {cid for cid, meta in reg_by_id.items() if meta["kind"] == "negative_control"}
    expected_canary_ids = set(reg_by_id)
    files_list = details.get("files")
    if not isinstance(files_list, list):
        base_issues.append("details_files_missing_or_invalid")
    else:
        seen_canonical: set[str] = set()
        canonical_sha: dict[str, str] = {}
        bucket_file_count: dict[str, int] = {}
        bucket_bytes: dict[str, int] = {}
        bucket_phys: dict[str, dict[str, int]] = {}
        bucket_partial: dict[str, dict[str, int]] = {}
        bucket_match_files: dict[str, dict[str, int]] = {}
        meaningful_count = 0
        total_bytes = 0
        all_files_struct_ok = True

        for fitem in files_list:
            if not isinstance(fitem, dict):
                base_issues.append("details_file_entry_invalid")
                all_files_struct_ok = False
                continue
            if not REQUIRED_FILE_ENTRY_KEYS <= set(fitem):
                base_issues.append("details_file_entry_missing_keys")
                all_files_struct_ok = False
                continue
            fpath = fitem.get("path")
            bucket = fitem.get("store_bucket")
            exp_size = fitem.get("expected_size")
            bytes_insp = fitem.get("bytes_inspected")
            status = fitem.get("status")
            err_code = fitem.get("error_code")
            truncated = fitem.get("truncated")
            modified = fitem.get("modified_during_scan")
            is_empty = fitem.get("is_empty")
            all_zero = fitem.get("all_zero")
            fsha = fitem.get("file_sha256")
            tot_map = fitem.get("total_hits_by_canary")
            part_map = fitem.get("observed_partial_hits_by_canary")

            # Check negative-control hits even if other fields on this entry are malformed.
            for map_obj in (tot_map, part_map):
                if isinstance(map_obj, dict):
                    for cid in neg_ids:
                        val = map_obj.get(cid)
                        if _is_nonneg_int(val) and val > 0:
                            neg_issues.append("negative_control_hit_in_details_files")

            if not isinstance(fpath, str) or not fpath:
                base_issues.append("details_file_path_invalid")
                all_files_struct_ok = False
                continue
            # Do NOT assume hashed display paths (e.g. uploads/sha256:<16>) are unique;
            # enforce uniqueness only for canonical DB bundle paths guaranteed unique by scanner.
            if fpath in CANONICAL_UNIQUE_DB_PATHS:
                if fpath in seen_canonical:
                    base_issues.append("details_duplicate_canonical_file")
                    all_files_struct_ok = False
                seen_canonical.add(fpath)

            if not isinstance(bucket, str) or bucket not in ALLOWED_STORE_BUCKETS:
                base_issues.append("details_file_bucket_invalid")
                all_files_struct_ok = False
                continue
            if bucket in expected_excl_set:
                base_issues.append("details_file_in_excluded_store")
                all_files_struct_ok = False
            if bucket == "other_artifacts" and "other_artifacts" not in store_policies:
                base_issues.append("details_other_artifacts_missing_policy")
                all_files_struct_ok = False

            if not _is_nonneg_int(exp_size) or not _is_nonneg_int(bytes_insp):
                base_issues.append("details_file_size_invalid")
                all_files_struct_ok = False
                continue
            if status != "ok" or truncated is not False or modified is not False or err_code is not None:
                base_issues.append("details_file_incomplete_or_modified")
                all_files_struct_ok = False
            elif bytes_insp != exp_size:
                base_issues.append("details_file_bytes_mismatch_expected_size")
                all_files_struct_ok = False

            if type(is_empty) is not bool or is_empty != (bytes_insp == 0):
                base_issues.append("details_file_is_empty_invalid")
                all_files_struct_ok = False
            if is_empty is True:
                if all_zero is not None:
                    base_issues.append("details_file_all_zero_invalid")
                    all_files_struct_ok = False
            elif type(all_zero) is not bool:
                base_issues.append("details_file_all_zero_invalid")
                all_files_struct_ok = False
            if not isinstance(fsha, str) or SHA256_RE.fullmatch(fsha) is None:
                base_issues.append("details_file_sha256_invalid")
                all_files_struct_ok = False
            elif fpath in CANONICAL_UNIQUE_DB_PATHS and fpath not in canonical_sha:
                canonical_sha[fpath] = fsha

            if (
                not isinstance(tot_map, dict)
                or not isinstance(part_map, dict)
                or set(tot_map) != expected_canary_ids
                or set(part_map) != expected_canary_ids
            ):
                base_issues.append("details_file_hit_maps_invalid")
                all_files_struct_ok = False
                continue

            hits_ok = True
            for cid in expected_canary_ids:
                tv = tot_map.get(cid)
                pv = part_map.get(cid)
                if not _is_nonneg_int(tv) or not _is_nonneg_int(pv) or tv != pv:
                    base_issues.append("details_file_hit_counts_invalid")
                    hits_ok = False
                    all_files_struct_ok = False
            if not hits_ok:
                continue

            bucket_file_count[bucket] = bucket_file_count.get(bucket, 0) + 1
            bucket_bytes[bucket] = bucket_bytes.get(bucket, 0) + bytes_insp
            total_bytes += bytes_insp
            if bucket in REQUIRED_PROFILE_STORES:
                meaningful_count += 1
            b_phys = bucket_phys.setdefault(bucket, {cid: 0 for cid in expected_canary_ids})
            b_part = bucket_partial.setdefault(bucket, {cid: 0 for cid in expected_canary_ids})
            b_art = bucket_match_files.setdefault(bucket, {cid: 0 for cid in expected_canary_ids})
            for cid in expected_canary_ids:
                tv = tot_map[cid]
                b_phys[cid] += tv
                b_part[cid] += part_map[cid]
                if tv > 0:
                    b_art[cid] += 1

        if isinstance(summary, dict):
            totals = summary.get("totals")
            if isinstance(totals, dict):
                if totals.get("files_scanned") != len(files_list):
                    base_issues.append("details_files_count_mismatch_summary")
                if all_files_struct_ok and totals.get("bytes_inspected") != total_bytes:
                    base_issues.append("details_bytes_total_mismatch_summary")
            if all_files_struct_ok and summary.get("meaningful_files_scanned") != meaningful_count:
                base_issues.append("details_meaningful_files_mismatch_summary")

        if "other_artifacts" in store_policies and bucket_file_count.get("other_artifacts", 0) == 0:
            base_issues.append("details_other_artifacts_empty_with_policy")

        if all_files_struct_ok:
            in_scope_stores = set(store_policies) - expected_excl_set
            for sid in sorted(in_scope_stores):
                exp_n = bucket_file_count.get(sid, 0)
                exp_b = bucket_bytes.get(sid, 0)
                for cid in sorted(expected_canary_ids):
                    obs = obs_by_key.get((sid, cid))
                    if obs is None:
                        continue
                    if obs.get("files_inspected") != exp_n:
                        base_issues.append("details_store_files_inspected_mismatch")
                    if obs.get("bytes_inspected") != exp_b:
                        base_issues.append("details_store_bytes_inspected_mismatch")
                    exp_phys = bucket_phys.get(sid, {}).get(cid, 0)
                    exp_part = bucket_partial.get(sid, {}).get(cid, 0)
                    exp_art = bucket_match_files.get(sid, {}).get(cid, 0)
                    if obs.get("physical_occurrence_count") != exp_phys:
                        base_issues.append("details_store_physical_count_mismatch")
                    if obs.get("physical_observed_partial_count") != exp_part:
                        base_issues.append("details_store_physical_partial_mismatch")
                    if obs.get("matching_artifacts_count") != exp_art:
                        base_issues.append("details_store_matching_artifacts_mismatch")

        # Raw-vs-copy bundle SHA-256 consistency when source_copy_sha256 is recorded.
        bundle_checks = (
            ("webui_db", "webui_db", {"main": "webui.db", "-wal": "webui.db-wal", "-shm": "webui.db-shm", "-journal": "webui.db-journal"}),
            ("vector_db", "chroma_vector_db", {
                "main": "vector_db/chroma.sqlite3",
                "-wal": "vector_db/chroma.sqlite3-wal",
                "-shm": "vector_db/chroma.sqlite3-shm",
                "-journal": "vector_db/chroma.sqlite3-journal",
            }),
        )
        for sid, dkey, key_map in bundle_checks:
            if sid in expected_excl_set:
                continue
            sec = details.get(dkey)
            copy_map = sec.get("source_copy_sha256") if isinstance(sec, dict) else None
            if isinstance(copy_map, dict):
                for suffix, canonical_path in key_map.items():
                    if suffix in copy_map and copy_map[suffix] is not None:
                        if canonical_path not in canonical_sha or copy_map[suffix] != canonical_sha[canonical_path]:
                            base_issues.append("details_raw_vs_copy_sha256_mismatch")

    for sid, dkey in (("webui_db", "webui_db"), ("vector_db", "chroma_vector_db")):
        if sid in expected_excl_set:
            continue
        sec = details.get(dkey)
        if not isinstance(sec, dict):
            base_issues.append("details_logical_section_missing")
            continue
        if sec.get("status") != "ok" or sec.get("complete") is not True or sec.get("opened") is not True:
            base_issues.append("details_logical_section_incomplete")
        rec_map = sec.get("logical_record_count_by_canary")
        occ_map = sec.get("logical_text_occurrences_by_canary")
        if not isinstance(rec_map, dict) or not isinstance(occ_map, dict):
            base_issues.append("details_logical_maps_missing")
            continue
        for cid in reg_by_id:
            obs = obs_by_key.get((sid, cid))
            if obs is None:
                continue
            if rec_map.get(cid) != obs.get("logical_record_count"):
                base_issues.append("details_logical_record_mismatch")
            if occ_map.get(cid) != obs.get("logical_text_occurrences"):
                base_issues.append("details_logical_text_mismatch")

    return exec_issues, neg_issues, base_issues


def _check_mappings_provenance_and_ownership(
    details: dict[str, Any],
    mappings_path: Path,
    *,
    expected_records_sha: str,
    expected_reg_name: str,
    reg_by_id: dict[str, dict[str, Any]],
    expected_source_run_id: str | None,
    expected_mappings_sha256: str | None,
) -> tuple[bool, list[str], dict[str, Any]]:
    """Verify mappings provenance and report accurately what ownership evidence exists."""
    issues: list[str] = []
    try:
        actual_sha = sha256_file_nofollow(mappings_path)
        raw = json.loads(_read_regular_bytes(mappings_path).decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False, ["mappings_unreadable_or_invalid_json"], {"checked": True, "ok": False}

    if expected_mappings_sha256 is None or not isinstance(expected_mappings_sha256, str) or not expected_mappings_sha256.strip():
        issues.append("expected_mappings_sha256_required")
    else:
        norm_expected = expected_mappings_sha256.strip().lower()
        if SHA256_RE.fullmatch(norm_expected) is None:
            issues.append("expected_mappings_sha256_invalid")
        elif actual_sha != norm_expected:
            issues.append("mappings_file_sha256_mismatch")

    if not isinstance(raw, dict):
        return False, sorted(set(issues + ["mappings_not_object"])), {"checked": True, "ok": False}

    source_run_id = raw.get("run_id")
    if expected_source_run_id is None or not isinstance(expected_source_run_id, str) or not expected_source_run_id.strip():
        issues.append("expected_source_run_id_required")
    elif RUN_ID_RE.fullmatch(expected_source_run_id.strip()) is None:
        issues.append("expected_source_run_id_invalid")
    if not isinstance(source_run_id, str) or RUN_ID_RE.fullmatch(source_run_id) is None:
        issues.append("mappings_source_run_id_invalid")
    elif isinstance(expected_source_run_id, str) and expected_source_run_id.strip() and source_run_id != expected_source_run_id.strip():
        issues.append("mappings_source_run_id_mismatch")

    if raw.get("registry_records_sha256") != expected_records_sha:
        issues.append("mappings_registry_records_sha256_mismatch")
    if "registry_name" in raw and raw.get("registry_name") != expected_reg_name:
        issues.append("mappings_registry_name_mismatch")
    if "negative_control_sent_to_app" in raw and raw.get("negative_control_sent_to_app") is not False:
        issues.append("mappings_negative_control_sent_flag_invalid")

    files_map = raw.get("files")
    if not isinstance(files_map, dict):
        return False, sorted(set(issues + ["mappings_files_not_object"])), {"checked": True, "ok": False}

    users_map = raw.get("users")
    planted_ids = {cid for cid, meta in reg_by_id.items() if meta["plant"] is True}
    neg_ids = {cid for cid, meta in reg_by_id.items() if meta["kind"] == "negative_control"}

    if set(files_map) & neg_ids:
        issues.append("mappings_contains_negative_control_file")
    if isinstance(users_map, dict) and (set(users_map) & neg_ids):
        issues.append("mappings_contains_negative_control_user")
    if set(files_map) - set(reg_by_id):
        issues.append("mappings_contains_unknown_canary")

    expected_owner: dict[str, str] = {}
    expected_file: dict[str, str] = {}
    seen_file_ids: set[str] = set()
    for cid in sorted(planted_ids):
        entry = files_map.get(cid)
        if not isinstance(entry, dict):
            issues.append("mappings_missing_planted_canary")
            continue
        uid = entry.get("app_user_id")
        fid = entry.get("app_file_id")
        if not isinstance(uid, str) or not uid or not isinstance(fid, str) or not fid:
            issues.append("mappings_incomplete_ids")
            continue
        if fid in seen_file_ids:
            issues.append("mappings_duplicate_app_file_id")
            continue
        seen_file_ids.add(fid)
        if "synthetic_user_id" in entry and entry["synthetic_user_id"] != reg_by_id[cid]["synthetic_user_id"]:
            issues.append("mappings_synthetic_user_mismatch")
        if "synthetic_document_id" in entry and entry["synthetic_document_id"] != reg_by_id[cid]["synthetic_document_id"]:
            issues.append("mappings_synthetic_document_mismatch")
        if isinstance(users_map, dict):
            u_entry = users_map.get(cid)
            if not isinstance(u_entry, dict) or u_entry.get("app_user_id") != uid:
                issues.append("mappings_user_table_mismatch")
        expected_owner[cid] = uid
        expected_file[cid] = fid

    webui_db = details.get("webui_db") if isinstance(details.get("webui_db"), dict) else {}
    own_refs = webui_db.get("file_ownership_refs") if isinstance(webui_db.get("file_ownership_refs"), list) else []
    matched_webui: dict[str, bool] = {}
    seen_ref_canaries: set[str] = set()
    for ref in own_refs:
        if not isinstance(ref, dict):
            issues.append("webui_ownership_ref_malformed")
            continue
        m_ids = ref.get("matched_canary_ids")
        if not isinstance(m_ids, list):
            continue
        for cid in m_ids:
            if cid in expected_owner:
                if cid in seen_ref_canaries:
                    issues.append("webui_ownership_ref_duplicate_canary")
                    continue
                seen_ref_canaries.add(cid)
                ok = (ref.get("owner_ref") == expected_owner[cid]) and (ref.get("file_ref") == expected_file[cid])
                matched_webui[cid] = ok
                if not ok:
                    issues.append("webui_ownership_mismatch")
    for cid in sorted(planted_ids):
        if cid not in matched_webui:
            issues.append("webui_ownership_ref_missing")

    chroma = details.get("chroma_vector_db") if isinstance(details.get("chroma_vector_db"), dict) else {}
    collections = chroma.get("collections") if isinstance(chroma.get("collections"), list) else []
    mapped_chroma_ids = {
        col.get("mapped_canary_id") for col in collections if isinstance(col, dict) and isinstance(col.get("mapped_canary_id"), str)
    }
    chroma_matched: dict[str, bool] = {}
    for cid in sorted(planted_ids):
        ok = cid in mapped_chroma_ids
        chroma_matched[cid] = ok
        if not ok:
            issues.append("chroma_collection_mapping_missing")

    detail = {
        "checked": True,
        "ok": len(issues) == 0,
        "source_run_id_verified": expected_source_run_id is not None and source_run_id == expected_source_run_id,
        "source_run_id": source_run_id if (isinstance(source_run_id, str) and RUN_ID_RE.fullmatch(source_run_id)) else None,
        "registry_records_sha256_matched": raw.get("registry_records_sha256") == expected_records_sha,
        "mappings_file_sha256_checked": expected_mappings_sha256 is not None,
        "webui_ownership_matched": {cid: matched_webui.get(cid, False) for cid in sorted(planted_ids)},
        "chroma_collection_canary_mapped": chroma_matched,
        "ownership_evidence_scope": (
            "webui_db proves file.id and file.user_id match mappings.json; "
            "vector_db proves Chroma collection mapping to canary_id only (no user_id stored in collections)."
        ),
    }
    return (len(issues) == 0), sorted(set(issues)), detail


def qualify_baseline(
    *,
    scan_dir: Path,
    registry_path: Path,
    mappings_path: Path | None = None,
    expected_excluded: Sequence[str] = (),
    expected_source_run_id: str | None = None,
    expected_mappings_sha256: str | None = None,
    require_ownership_verification: bool = False,
) -> tuple[int, dict[str, Any]]:
    manifest_ok, manifest_issues, manifest_sha = verify_manifest(scan_dir)
    if not manifest_ok:
        report = {
            "format": "ml1-baseline-qualification",
            "schema_version": 2,
            "qualified": False,
            "qualification_level": "not_qualified",
            "verdicts": {
                "scanner_execution_ok": False,
                "snapshot_technically_eligible": False,
                "negative_control_clean": False,
                "populated_baseline_qualified": False,
                "mappings_provenance_ok": False if (mappings_path is not None or require_ownership_verification) else None,
            },
            "issues": manifest_issues,
            "manifest_sha256": manifest_sha,
            "remaining_limitations_before_deletion": list(DEFAULT_LIMITATIONS_BEFORE_DELETION),
        }
        return 1, report

    summary = json.loads(_read_regular_bytes(scan_dir / "summary.json").decode("utf-8"))
    obs_doc = json.loads(_read_regular_bytes(scan_dir / "observations.json").decode("utf-8"))
    details = json.loads(_read_regular_bytes(scan_dir / "details.json").decode("utf-8"))
    records_sha, reg_name, reg_counts, reg_by_id = _load_registry_meta(registry_path)

    expected_excl_set = set(expected_excluded)
    exec_issues, elig_issues, neg_issues, store_policies = _validate_summary(
        summary,
        expected_records_sha=records_sha,
        expected_reg_name=reg_name,
        expected_reg_counts=reg_counts,
        expected_excl_set=expected_excl_set,
    )
    summary_run_id = summary.get("run_id") if isinstance(summary, dict) and isinstance(summary.get("run_id"), str) else None

    obs_exec_i, obs_neg_i, base_issues, obs_by_key = _validate_observations(
        obs_doc,
        expected_run_id=summary_run_id,
        reg_by_id=reg_by_id,
        store_policies=store_policies,
        expected_excl_set=expected_excl_set,
    )
    exec_issues.extend(obs_exec_i)
    neg_issues.extend(obs_neg_i)

    det_exec_i, det_neg_i, det_base_i = _validate_details_consistency(
        details,
        summary=summary,
        expected_run_id=summary_run_id,
        reg_by_id=reg_by_id,
        store_policies=store_policies,
        expected_excl_set=expected_excl_set,
        obs_by_key=obs_by_key,
    )
    exec_issues.extend(det_exec_i)
    neg_issues.extend(det_neg_i)
    base_issues.extend(det_base_i)

    neg_ids = [cid for cid, meta in reg_by_id.items() if meta["kind"] == "negative_control"]
    planted_target_ids = [cid for cid, meta in reg_by_id.items() if meta["kind"] == "target" and meta["plant"] is True]
    planted_retained_ids = [cid for cid, meta in reg_by_id.items() if meta["kind"] == "retained" and meta["plant"] is True]

    if not neg_ids:
        neg_issues.append("registry_missing_negative_control")
    if not planted_target_ids:
        base_issues.append("registry_missing_planted_target")
    if not planted_retained_ids:
        base_issues.append("registry_missing_planted_retained")

    for role_label, cids in (("target", planted_target_ids), ("retained", planted_retained_ids)):
        for cid in cids:
            for store_id, mode in REQUIRED_POPULATED_STORES:
                if store_id in expected_excl_set:
                    base_issues.append("required_populated_store_excluded")
                    continue
                row = obs_by_key.get((store_id, cid))
                if row is None:
                    base_issues.append(f"{role_label}_observation_missing")
                    continue
                if row.get("observation_status") != "present":
                    base_issues.append(f"{role_label}_not_present_in_{store_id}")
                if mode == "physical":
                    if (
                        row.get("physical_measurement_state") != "complete_positive"
                        or not _is_nonneg_int(row.get("physical_occurrence_count"))
                        or row["physical_occurrence_count"] < 1
                    ):
                        base_issues.append(f"{role_label}_physical_missing_in_{store_id}")
                else:
                    if (
                        row.get("logical_measurement_state") != "complete_positive"
                        or not _is_nonneg_int(row.get("logical_record_count"))
                        or row["logical_record_count"] < 1
                        or not _is_nonneg_int(row.get("logical_text_occurrences"))
                        or row["logical_text_occurrences"] < row["logical_record_count"]
                    ):
                        base_issues.append(f"{role_label}_logical_missing_in_{store_id}")

    ownership_detail: dict[str, Any] = {"checked": False, "ok": None}
    map_issues: list[str] = []
    mappings_provenance_ok: bool | None = None
    if mappings_path is not None:
        m_ok, m_issues, m_info = _check_mappings_provenance_and_ownership(
            details if isinstance(details, dict) else {},
            mappings_path,
            expected_records_sha=records_sha,
            expected_reg_name=reg_name,
            reg_by_id=reg_by_id,
            expected_source_run_id=expected_source_run_id,
            expected_mappings_sha256=expected_mappings_sha256,
        )
        ownership_detail = m_info
        mappings_provenance_ok = m_ok and (summary.get("mappings_supplied") is True)
        map_issues.extend(m_issues)
        if summary.get("mappings_supplied") is not True:
            map_issues.append("mappings_not_supplied_to_scanner")
    elif require_ownership_verification:
        mappings_provenance_ok = False
        map_issues.append("mappings_required_but_not_supplied")
        if expected_source_run_id is None or not str(expected_source_run_id).strip():
            map_issues.append("expected_source_run_id_required")
        if expected_mappings_sha256 is None or not str(expected_mappings_sha256).strip():
            map_issues.append("expected_mappings_sha256_required")
    elif expected_source_run_id is not None or expected_mappings_sha256 is not None:
        mappings_provenance_ok = False
        map_issues.append("mappings_required_for_expected_provenance")

    scanner_execution_ok = len(exec_issues) == 0
    snapshot_technically_eligible = len(elig_issues) == 0
    negative_control_clean = len(neg_issues) == 0
    populated_baseline_core_ok = (
        scanner_execution_ok
        and snapshot_technically_eligible
        and negative_control_clean
        and len(base_issues) == 0
    )

    if mappings_path is not None:
        populated_baseline_qualified = populated_baseline_core_ok and (mappings_provenance_ok is True)
        qualification_level = "ownership_verified_populated_baseline" if populated_baseline_qualified else "not_qualified"
    elif require_ownership_verification or expected_source_run_id is not None or expected_mappings_sha256 is not None:
        populated_baseline_qualified = False
        qualification_level = "not_qualified"
    else:
        populated_baseline_qualified = populated_baseline_core_ok
        qualification_level = "presence_only_without_ownership_verification" if populated_baseline_qualified else "not_qualified"

    all_issues = sorted(set(exec_issues + elig_issues + neg_issues + base_issues + map_issues))
    report: dict[str, Any] = {
        "format": "ml1-baseline-qualification",
        "schema_version": 2,
        "run_id": summary_run_id,
        "snapshot_id": summary.get("snapshot_id") if isinstance(summary, dict) and isinstance(summary.get("snapshot_id"), str) and SNAPSHOT_ID_RE.fullmatch(summary["snapshot_id"]) else None,
        "manifest_sha256": manifest_sha,
        "mappings_run_id_matches_scan": summary.get("mappings_run_id_matches_scan") if isinstance(summary, dict) else None,
        "qualified": populated_baseline_qualified,
        "qualification_level": qualification_level,
        "verdicts": {
            "scanner_execution_ok": scanner_execution_ok,
            "snapshot_technically_eligible": snapshot_technically_eligible,
            "negative_control_clean": negative_control_clean,
            "populated_baseline_qualified": populated_baseline_qualified,
            "mappings_provenance_ok": mappings_provenance_ok,
        },
        "ownership_verification": ownership_detail,
        "issues": all_issues,
        "remaining_limitations_before_deletion": list(DEFAULT_LIMITATIONS_BEFORE_DELETION),
    }
    return (0 if populated_baseline_qualified else 1), report


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Independent Step C populated-baseline qualifier (never alters scanner outputs).")
    parser.add_argument("--scan-dir", required=True, type=Path, help="directory containing summary.json, observations.json, details.json, MANIFEST.sha256")
    parser.add_argument("--registry", required=True, type=Path, help="verified private canary registry JSON")
    parser.add_argument("--mappings", type=Path, default=None, help="optional sanitized mappings.json for provenance and ownership verification")
    parser.add_argument("--expected-source-run-id", default=None, help="expected seeding source run_id in mappings.json (may differ from scan run_id)")
    parser.add_argument("--expected-mappings-sha256", default=None, help="expected 64-hex SHA-256 of mappings.json")
    parser.add_argument("--require-ownership-verification", action="store_true", help="refuse presence-only qualification without verified mappings")
    parser.add_argument("--expected-excluded", action="append", default=[], dest="expected_excluded", metavar="STORE",
                        help="whole store explicitly expected to be excluded (repeatable)")
    parser.add_argument("--json", action="store_true", help="emit JSON report")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        code, report = qualify_baseline(
            scan_dir=args.scan_dir,
            registry_path=args.registry,
            mappings_path=args.mappings,
            expected_excluded=args.expected_excluded,
            expected_source_run_id=args.expected_source_run_id,
            expected_mappings_sha256=args.expected_mappings_sha256,
            require_ownership_verification=args.require_ownership_verification,
        )
    except Exception as exc:
        print(f"error (qualify_failed): {type(exc).__name__}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False))
    else:
        print(f"run_id: {report.get('run_id')}")
        print(f"qualification_level: {report.get('qualification_level')}")
        for k, v in report["verdicts"].items():
            print(f"{k}: {v}")
        if report["issues"]:
            print("issues: " + ", ".join(report["issues"]))
        print(f"exit_code: {code}")
    return code


if __name__ == "__main__":
    sys.exit(main())
