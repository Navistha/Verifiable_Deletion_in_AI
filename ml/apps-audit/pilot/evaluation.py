"""Offline matched-pair evidence evaluator, cross-bundle reconciler, and hypothesis classifier (ML1 P05F4 v4).

Python 3.11 standard library only. Reuses published `ml1-scan-evidence` schema v2 semantics
and `calibration.assess_timing_comparability`. Never modifies the generic scanner and never
runs pre-deletion `qualify_baseline.py` on post-deletion `D1`.

Key v3 invariants:
- Single-target pilot contract: exactly 1 `target`, 1 `retained`, 1 `negative_control` per
  in-scope store; ZERO silent dictionary overwrites on duplicate roles.
- Cross-bundle canary identity: `T0`, `C1`, and `D1` must share identical
  `(canary_id, canary_kind, marker_sha256)` mappings (and match optional `expected_registry`).
- Distinct branch `run_id` (and `observation_id` when present) across `T0`/`C1`/`D1`; identical
  content `snapshot_id` across independently observed branches IS permitted.
- Direct `T0` baseline content validation (never trusts `t0_qualified=True` alone).
- Strict non-promotion of `evidence_origin`: `forced_evidence_origin` may ONLY downgrade
  conservatively (`"synthetic"` / `"unknown"`). `"measured"` requires explicit validated
  `measured_provenance` and non-contradictory flags.
- Fail-closed type checks on every nested mapping, list, count, and boolean (zero `AttributeError`).
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

import calibration as cal

EVAL_FORMAT = "ml1-p05-evaluation"
EVAL_SCHEMA_VERSION = 4

VALID_DELETE_OUTCOMES = frozenset({
    "accepted",
    "rejected",
    "partial_ambiguous",
    "uncertain",
    "not_submitted",
    "unknown",
})
EXPECTED_HYPOTHESIS_KEYS = frozenset({
    "H1_logical_db_removal",
    "H2_upload_removal",
    "H3_chroma_persistence",
    "H4_sqlite_physical_traces",
    "H5_retained_preservation",
})

REQUIRED_STORES = ("uploads", "webui_db", "vector_db")
EXPECTED_ROLES = frozenset({"target", "retained", "negative_control"})
CHROMA_COMPONENTS = ("embedding_metadata", "embedding_fulltext_search_content", "embeddings_queue")
_SNAPSHOT_ID_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_VALID_ORIGINS = frozenset({"synthetic", "measured", "mixed", "unknown"})
_ALLOWED_DOWNGRADE_OVERRIDES = frozenset({"synthetic", "unknown"})
VALID_MARKER_RECONCILIATIONS = frozenset({
    "matched_clean",
    "matched_positive",
    "disagreement",
    "incomplete_historical",
    "derived_not_scanned_markers_from_historical",
    "methodology_or_coverage_difference",
    "contaminated_negative_control",
})
ELIGIBLE_MARKER_RECONCILIATIONS = frozenset({
    "matched_clean",
    "derived_not_scanned_markers_from_historical",
})


def _is_nonneg_int(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, int) and val >= 0


def _is_pos_int(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, int) and val >= 1


def _is_nonempty_str(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


def _validate_measured_provenance(mp: Any) -> bool:
    if not isinstance(mp, Mapping):
        return False
    return (
        _is_nonempty_str(mp.get("source_kind"))
        and _is_nonempty_str(mp.get("evidence_ref"))
        and _is_nonempty_str(mp.get("capture_utc"))
        and isinstance(mp.get("manifest_sha256"), str)
        and bool(_HEX64_RE.match(mp["manifest_sha256"]))
    )


def _bundle_origin(bundle: Mapping[str, Any]) -> tuple[str, list[str]]:
    errs: list[str] = []
    raw = bundle.get("evidence_origin")
    synth_flag = bundle.get("synthetic_only")
    not_exp_flag = bundle.get("not_experimental_results")

    if "synthetic_only" in bundle and not isinstance(synth_flag, bool):
        errs.append("bundle_synthetic_only_not_bool")
        return "unknown", errs
    if "not_experimental_results" in bundle and not isinstance(not_exp_flag, bool):
        errs.append("bundle_not_experimental_not_bool")
        return "unknown", errs

    if raw is None:
        return ("synthetic" if synth_flag is True else "unknown"), errs
    if not isinstance(raw, str) or raw not in ("synthetic", "measured", "unknown", "mixed"):
        errs.append("bundle_evidence_origin_invalid")
        return "unknown", errs
    if raw == "mixed":
        return "mixed", errs
    if raw == "measured":
        if synth_flag is True or not_exp_flag is True:
            errs.append("bundle_origin_flags_contradict_measured")
            return "mixed", errs
        return "measured", errs
    if raw == "synthetic":
        if synth_flag is False or not_exp_flag is False:
            errs.append("bundle_origin_flags_contradict_synthetic")
            return "mixed", errs
        return "synthetic", errs
    return "unknown", errs


def _combine_origins(origins: list[str]) -> str:
    uniq = set(origins)
    if not uniq:
        return "unknown"
    if uniq == {"measured"}:
        return "measured"
    if uniq == {"synthetic"}:
        return "synthetic"
    if uniq == {"unknown"}:
        return "unknown"
    return "mixed"


def _parse_expected_registry(expected_registry: Any) -> tuple[dict[str, tuple[str, str]] | None, list[str]]:
    if expected_registry is None:
        return None, []
    if not isinstance(expected_registry, Mapping):
        return None, ["expected_registry_malformed"]
    items = expected_registry.get("canaries")
    if not isinstance(items, list) or not items:
        return None, ["expected_registry_canaries_missing_or_empty"]
    out: dict[str, tuple[str, str]] = {}
    seen_roles: set[str] = set()
    for it in items:
        if not isinstance(it, Mapping):
            return None, ["expected_registry_entry_malformed"]
        cid = it.get("canary_id")
        kind = it.get("kind", it.get("canary_kind"))
        msha = it.get("marker_sha256")
        if not _is_nonempty_str(cid) or kind not in EXPECTED_ROLES or not isinstance(msha, str) or not _HEX64_RE.match(msha):
            return None, ["expected_registry_entry_invalid"]
        if cid in out:
            return None, ["expected_registry_duplicate_canary_id"]
        if kind in seen_roles:
            return None, ["expected_registry_unsupported_role_cardinality"]
        seen_roles.add(kind)
        out[cid] = (kind, msha)
    if seen_roles != EXPECTED_ROLES:
        return None, ["expected_registry_incomplete_roles"]
    return out, []


def _index_bundle(bundle: Any, label: str) -> tuple[dict[str, Any], list[str]]:
    """Strictly validate and cross-reconcile one `ml1-scan-evidence` v2 bundle (zero unhandled exceptions)."""
    empty: dict[str, Any] = {
        "label": label,
        "run_id": None,
        "observation_id": None,
        "branch_instance_id": None,
        "snapshot_id": None,
        "snapshot_identity_basis": None,
        "evidence_origin": "unknown",
        "valid": False,
        "coverage_complete_in_scope": False,
        "contaminated": False,
        "neg_control_status": "inconclusive",
        "overall_complete_in_scope": False,
        "canary_map": {},
        "stores": {},
        "uploads_files": {},
        "ownership_mappings_ok": {},
        "webui_db_row_counts": {},
        "chroma_components": {},
        "cache": {"status": "inconclusive", "files_sha256": None, "symlinks": None, "marker_hits": None},
        "hot_journal_present": False,
    }
    errs: list[str] = []
    if not isinstance(bundle, Mapping):
        return empty, [f"{label}_bundle_missing_or_invalid"]

    origin, o_errs = _bundle_origin(bundle)
    errs.extend(f"{label}_{e}" for e in o_errs)

    obs_id = bundle.get("observation_id")
    if obs_id is not None and not _is_nonempty_str(obs_id):
        errs.append(f"{label}_observation_id_invalid")
        obs_id = None
    inst_id = bundle.get("branch_instance_id")
    if inst_id is not None and not _is_nonempty_str(inst_id):
        errs.append(f"{label}_branch_instance_id_invalid")
        inst_id = None

    summary = bundle.get("summary")
    obs_doc = bundle.get("observations")
    details = bundle.get("details")
    cache_audit = bundle.get("cache_audit")
    if not isinstance(summary, Mapping) or not isinstance(obs_doc, Mapping) or not isinstance(details, Mapping):
        empty["evidence_origin"] = origin
        return empty, errs + [f"{label}_bundle_incomplete_structure"]

    # Format/schema/run_id cross-document parity.
    sum_run = summary.get("run_id")
    if summary.get("format") != "ml1-scan-evidence" or summary.get("schema_version") != 2:
        errs.append(f"{label}_unsupported_summary_schema")
    if obs_doc.get("format") != "ml1-scan-evidence" or obs_doc.get("schema_version") != 2:
        errs.append(f"{label}_unsupported_observations_schema")
    if details.get("format") != "ml1-scan-evidence" or details.get("schema_version") != 2:
        errs.append(f"{label}_unsupported_details_schema")
    if not _is_nonempty_str(sum_run):
        errs.append(f"{label}_summary_run_id_invalid")
    if obs_doc.get("run_id") != sum_run:
        errs.append(f"{label}_observations_run_id_mismatch")
    if details.get("run_id") != sum_run:
        errs.append(f"{label}_details_run_id_mismatch")
    if summary.get("snapshot_kind") != "quiesced_copy":
        errs.append(f"{label}_not_quiesced_copy")
    if summary.get("snapshot_changed_during_scan") is not False:
        errs.append(f"{label}_snapshot_changed_during_scan")

    cov_complete_raw = summary.get("coverage_complete_in_scope")
    if not isinstance(cov_complete_raw, bool):
        errs.append(f"{label}_coverage_complete_not_bool")
        cov_complete = False
    else:
        cov_complete = cov_complete_raw

    snap_id = summary.get("snapshot_id")
    snap_basis = summary.get("snapshot_identity_basis")
    if cov_complete:
        if not isinstance(snap_id, str) or not _SNAPSHOT_ID_RE.match(snap_id):
            errs.append(f"{label}_snapshot_id_invalid")
        if snap_basis is not None and snap_basis != "content_sha256":
            errs.append(f"{label}_snapshot_identity_basis_invalid")
    else:
        if snap_id is not None and (not isinstance(snap_id, str) or not _SNAPSHOT_ID_RE.match(snap_id)):
            errs.append(f"{label}_snapshot_id_invalid")
        if snap_basis == "content_sha256":
            errs.append(f"{label}_incomplete_claims_content_sha256_basis")

    # Summary exit_code cross-check (if present, must be strict int consistent with state).
    sum_exit = summary.get("exit_code")
    if "exit_code" in summary and not _is_nonneg_int(sum_exit):
        errs.append(f"{label}_summary_exit_code_invalid")

    policies_raw = summary.get("store_policies")
    if not isinstance(policies_raw, Mapping) or not set(REQUIRED_STORES) <= set(policies_raw):
        errs.append(f"{label}_store_policies_missing_or_incomplete")
        policies: dict[str, str] = {}
    else:
        if any(not _is_nonempty_str(k) or not _is_nonempty_str(v) for k, v in policies_raw.items()):
            errs.append(f"{label}_store_policies_malformed_entry")
            policies = {}
        else:
            policies = {str(k): str(v) for k, v in policies_raw.items()}

    rows = obs_doc.get("observations")
    if not isinstance(rows, list) or not rows:
        empty["evidence_origin"] = origin
        empty["run_id"] = sum_run if _is_nonempty_str(sum_run) else None
        return empty, errs + [f"{label}_observations_empty"]

    sum_neg = summary.get("negative_control_status")
    neg_hits_raw = summary.get("negative_control_hits")
    if "negative_control_hits" in summary and not isinstance(neg_hits_raw, list):
        errs.append(f"{label}_negative_control_hits_malformed")
        neg_hits_raw = []
    contaminated = (sum_neg == "contaminated") or bool(neg_hits_raw)
    neg_inconclusive = sum_neg != "clean" and not contaminated

    by_store_kind: dict[tuple[str, str], dict[str, Any]] = {}
    seen_store_canary: set[tuple[str, str]] = set()
    store_canaries: dict[str, set[str]] = {}
    store_roles: dict[str, set[str]] = {}
    canary_map: dict[str, tuple[str, str]] = {}

    for row in rows:
        if not isinstance(row, Mapping):
            errs.append(f"{label}_malformed_observation_row")
            continue
        sid = row.get("store_id")
        cid = row.get("canary_id")
        kind = row.get("canary_kind")
        msha = row.get("marker_sha256")
        if (
            not _is_nonempty_str(sid)
            or not _is_nonempty_str(cid)
            or kind not in EXPECTED_ROLES
            or not isinstance(msha, str)
            or not _HEX64_RE.match(msha)
        ):
            errs.append(f"{label}_invalid_observation_key_or_kind")
            continue
        if row.get("run_id") != sum_run:
            errs.append(f"{label}_observation_row_run_id_mismatch")
        if (sid, cid) in seen_store_canary:
            errs.append(f"{label}_duplicate_observation_key")
            continue
        seen_store_canary.add((sid, cid))

        if cid in canary_map and canary_map[cid] != (kind, msha):
            errs.append(f"{label}_canary_identity_inconsistent:{cid}")
        else:
            canary_map[cid] = (kind, msha)

        # Prevent silent dict overwrite of multiple canaries sharing one role!
        if (sid, kind) in by_store_kind:
            errs.append(f"{label}_unsupported_role_cardinality:{sid}:{kind}")
            continue
        by_store_kind[(sid, kind)] = dict(row)
        store_canaries.setdefault(sid, set()).add(cid)
        store_roles.setdefault(sid, set()).add(kind)

        if policies and sid not in policies:
            errs.append(f"{label}_observation_unexpected_store")
        elif policies and row.get("store_policy_state") != policies.get(sid):
            errs.append(f"{label}_observation_store_policy_mismatch")

        cov = row.get("coverage_status")
        if cov == "complete":
            if not _is_nonneg_int(row.get("physical_occurrence_count")):
                errs.append(f"{label}_complete_row_missing_physical_count")
            if sid in ("webui_db", "vector_db") and not _is_nonneg_int(row.get("logical_record_count")):
                errs.append(f"{label}_complete_row_missing_logical_count")
        elif cov == "out_of_scope":
            if row.get("physical_occurrence_count") is not None or row.get("logical_record_count") is not None:
                errs.append(f"{label}_excluded_row_non_null_count")
        elif cov == "incomplete":
            if sid in REQUIRED_STORES and cov_complete:
                errs.append(f"{label}_summary_claims_complete_with_incomplete_row:{sid}")
        else:
            errs.append(f"{label}_invalid_row_coverage_status:{sid}")

        if kind == "negative_control":
            any_pos = row.get("observation_status") == "present" or any(
                _is_nonneg_int(row.get(k)) and row[k] > 0
                for k in (
                    "physical_occurrence_count",
                    "physical_observed_partial_count",
                    "matching_artifacts_count",
                    "logical_record_count",
                    "logical_observed_partial_record_count",
                    "logical_text_occurrences",
                    "logical_observed_partial_text_occurrences",
                )
            )
            if any_pos:
                contaminated = True
            elif cov not in ("complete", "out_of_scope") or row.get("observation_status") == "inconclusive":
                neg_inconclusive = True

    # Enforce single-target pilot contract: exactly 1 target, 1 retained, 1 negative_control globally & per store.
    role_counts: dict[str, int] = {}
    for k, _ in canary_map.values():
        role_counts[k] = role_counts.get(k, 0) + 1
    if set(role_counts.keys()) != EXPECTED_ROLES or any(c != 1 for c in role_counts.values()):
        errs.append(f"{label}_canary_registry_cardinality_invalid")
    expected_canaries = set(canary_map.keys())
    for sid in policies:
        if store_canaries.get(sid) != expected_canaries or store_roles.get(sid) != EXPECTED_ROLES:
            errs.append(f"{label}_store_canary_set_incomplete:{sid}")

    # Check nested provenance declarations inside summary/observations/details/cache_audit so
    # an explicit synthetic declaration inside a source document cannot masquerade as "measured".
    nested_synth_err = False
    nested_docs: list[tuple[str, Any]] = [
        ("summary", summary),
        ("observations", obs_doc),
        ("details", details),
        ("cache_audit", cache_audit),
    ]
    if origin == "measured":
        for dname, dval in nested_docs:
            if not isinstance(dval, Mapping):
                continue
            for fk in ("synthetic_only", "not_experimental_results", "simulated_only"):
                if fk in dval and dval.get(fk) is not False:
                    errs.append(f"{label}_{dname}_{fk}_contradicts_measured")
                    nested_synth_err = True
            if "evidence_origin" in dval and dval.get("evidence_origin") != "measured":
                errs.append(f"{label}_{dname}_evidence_origin_contradicts_measured")
                nested_synth_err = True
        if nested_synth_err:
            origin = "mixed"

    # Cache audit (strict type, SHA-256 syntax, safe path, count parity & completeness checks).
    def _safe_cache_key(k: Any) -> bool:
        if not isinstance(k, str) or not k or k.strip() != k or "\x00" in k or "\\" in k:
            return False
        if k.startswith("/") or k.endswith("/") or re.match(r"^[A-Za-z]:", k):
            return False
        parts = k.split("/")
        return not any(p in ("", ".", "..") for p in parts)

    if isinstance(cache_audit, Mapping):
        raw_c_status = cache_audit.get("status", "inconclusive")
        cache_hits = cache_audit.get("marker_hits")
        if cache_hits is not None and not _is_nonneg_int(cache_hits):
            errs.append(f"{label}_cache_marker_hits_malformed")
            cache_hits = None

        rhbk = cache_audit.get("raw_hits_by_kind")
        rhbk_neg_pos = False
        rhbk_any_pos = False
        if rhbk is not None:
            if not isinstance(rhbk, Mapping) or any(not isinstance(rk, str) or not _is_nonneg_int(rv) for rk, rv in rhbk.items()):
                errs.append(f"{label}_cache_raw_hits_by_kind_malformed")
            else:
                rhbk_neg_pos = int(rhbk.get("negative_control", 0)) > 0
                rhbk_total = sum(int(rv) for rv in rhbk.values())
                rhbk_any_pos = rhbk_total > 0
                if cache_hits is not None and rhbk_total != int(cache_hits):
                    errs.append(f"{label}_cache_raw_hits_sum_mismatch")
                if rhbk_any_pos and raw_c_status == "clean":
                    errs.append(f"{label}_cache_status_contradicts_raw_hits")

        neg_clean_flag = cache_audit.get("negative_control_clean")
        if neg_clean_flag is not None:
            if not isinstance(neg_clean_flag, bool):
                errs.append(f"{label}_cache_negative_control_clean_malformed")
            elif neg_clean_flag is True and rhbk_neg_pos:
                errs.append(f"{label}_cache_negative_control_clean_contradiction")
            elif neg_clean_flag is False and raw_c_status == "clean":
                errs.append(f"{label}_cache_status_contradicts_negative_control_clean")

        marker_recon = cache_audit.get("marker_observation_reconciliation")
        if marker_recon is not None and (not isinstance(marker_recon, str) or marker_recon not in VALID_MARKER_RECONCILIATIONS):
            errs.append(f"{label}_cache_marker_reconciliation_invalid")
            marker_recon = None
        if marker_recon == "contaminated_negative_control" and neg_clean_flag is True:
            errs.append(f"{label}_cache_negative_control_clean_contradiction")

        # Validate declared count fields (strict non-negative ints when present).
        declared_fc: int | None = None
        for ck in ("files_count", "cache_files_audited"):
            if ck in cache_audit and cache_audit.get(ck) is not None:
                cv = cache_audit.get(ck)
                if not _is_nonneg_int(cv):
                    errs.append(f"{label}_cache_count_malformed:{ck}")
                elif declared_fc is not None and declared_fc != int(cv):
                    errs.append(f"{label}_cache_conflicting_files_counts")
                else:
                    declared_fc = int(cv)

        declared_sc: int | None = None
        for ck in ("symlinks_count", "cache_symlinks_audited"):
            if ck in cache_audit and cache_audit.get(ck) is not None:
                cv = cache_audit.get(ck)
                if not _is_nonneg_int(cv):
                    errs.append(f"{label}_cache_count_malformed:{ck}")
                elif declared_sc is not None and declared_sc != int(cv):
                    errs.append(f"{label}_cache_conflicting_symlinks_counts")
                else:
                    declared_sc = int(cv)

        declared_bytes: int | None = None
        for ck in ("total_bytes", "cache_bytes_audited"):
            if ck in cache_audit and cache_audit.get(ck) is not None:
                cv = cache_audit.get(ck)
                if not _is_nonneg_int(cv):
                    errs.append(f"{label}_cache_count_malformed:{ck}")
                elif declared_bytes is not None and declared_bytes != int(cv):
                    errs.append(f"{label}_cache_conflicting_total_bytes")
                else:
                    declared_bytes = int(cv)

        audit_anomaly_pos = False
        for ak in (
            "missing_files", "missing_files_count",
            "extra_files", "extra_files_count",
            "missing_links", "missing_links_count",
            "extra_links", "extra_links_count",
            "escaping_symlinks",
            "mismatches", "sha256_mismatches", "symlink_target_mismatches",
            "unsupported_entries",
        ):
            if ak in cache_audit and cache_audit.get(ak) is not None:
                av = cache_audit.get(ak)
                if not _is_nonneg_int(av):
                    errs.append(f"{label}_cache_count_malformed:{ak}")
                elif int(av) > 0:
                    audit_anomaly_pos = True
        if audit_anomaly_pos and raw_c_status == "clean":
            errs.append(f"{label}_cache_clean_contradicts_audit_counts")

        if cache_audit.get("coverage_complete") is False:
            cov_flag_ok = False
        elif "coverage_complete" in cache_audit and not isinstance(cache_audit.get("coverage_complete"), bool):
            errs.append(f"{label}_cache_coverage_complete_not_bool")
            cov_flag_ok = False
        else:
            cov_flag_ok = True

        map_malformed = False
        raw_files_map = cache_audit.get("files_sha256")
        if raw_files_map is not None:
            if not isinstance(raw_files_map, Mapping):
                errs.append(f"{label}_cache_files_map_malformed")
                files_map: dict[str, str] | None = None
                map_malformed = True
            elif any((not _safe_cache_key(k)) or (not isinstance(v, str)) or (not _HEX64_RE.fullmatch(v)) for k, v in raw_files_map.items()):
                errs.append(f"{label}_cache_files_map_invalid_entry")
                files_map = None
                map_malformed = True
            else:
                files_map = dict(raw_files_map)
        else:
            files_map = None

        raw_sym_map = cache_audit.get("symlinks")
        if raw_sym_map is not None:
            if not isinstance(raw_sym_map, Mapping):
                errs.append(f"{label}_cache_symlinks_map_malformed")
                sym_map: dict[str, str] | None = None
                map_malformed = True
            elif any((not _safe_cache_key(k)) or (not isinstance(v, str)) or (not v) or ("\x00" in v) for k, v in raw_sym_map.items()):
                errs.append(f"{label}_cache_symlinks_map_invalid_entry")
                sym_map = None
                map_malformed = True
            else:
                sym_map = dict(raw_sym_map)
        else:
            sym_map = None

        if files_map is not None and sym_map is not None and (set(files_map) & set(sym_map)):
            errs.append(f"{label}_cache_path_type_collision")
            map_malformed = True

        if files_map is not None and declared_fc is not None and len(files_map) != declared_fc:
            errs.append(f"{label}_cache_files_count_mismatch")
            map_malformed = True
        if sym_map is not None and declared_sc is not None and len(sym_map) != declared_sc:
            errs.append(f"{label}_cache_symlinks_count_mismatch")
            map_malformed = True
        if files_map is not None and declared_bytes is not None and len(files_map) == 0 and declared_bytes > 0:
            errs.append(f"{label}_cache_empty_files_contradicts_total_bytes")
            map_malformed = True

        # Distinguish verified empty inventory (explicit count==0) from unconfirmed empty map.
        files_empty_unconfirmed = (files_map is not None and len(files_map) == 0 and declared_fc is None)
        symlinks_empty_unconfirmed = (sym_map is not None and len(sym_map) == 0 and declared_sc is None)
        inventory_complete = (
            files_map is not None
            and sym_map is not None
            and not map_malformed
            and not files_empty_unconfirmed
            and not symlinks_empty_unconfirmed
            and cov_flag_ok
            and not audit_anomaly_pos
        )

        if (
            marker_recon == "contaminated_negative_control"
            or neg_clean_flag is False
            or raw_c_status == "contaminated"
            or (_is_nonneg_int(cache_hits) and cache_hits > 0)
            or rhbk_neg_pos
            or rhbk_any_pos
        ):
            if (
                marker_recon in ("contaminated_negative_control", "matched_positive")
                or neg_clean_flag is False
                or raw_c_status == "contaminated"
                or (_is_nonneg_int(cache_hits) and cache_hits > 0)
                or rhbk_neg_pos
            ):
                contaminated = True
            if raw_c_status == "clean" and (_is_nonneg_int(cache_hits) and cache_hits > 0):
                errs.append(f"{label}_cache_clean_contradicts_marker_hits")
            cache_status = (
                "contaminated"
                if (
                    marker_recon in ("contaminated_negative_control", "matched_positive")
                    or neg_clean_flag is False
                    or raw_c_status == "contaminated"
                    or rhbk_neg_pos
                    or (_is_nonneg_int(cache_hits) and cache_hits > 0)
                )
                else "inconclusive"
            )
        elif marker_recon in ("disagreement", "incomplete_historical", "methodology_or_coverage_difference"):
            cache_status = "inconclusive"
        elif raw_c_status == "clean" and cache_hits == 0 and inventory_complete:
            cache_status = "clean"
        elif raw_c_status in ("clean", "inconclusive"):
            cache_status = "inconclusive"
        else:
            errs.append(f"{label}_cache_status_invalid")
            cache_status = "inconclusive"
        cache_info = {
            "status": cache_status,
            "files_sha256": files_map,
            "symlinks": sym_map,
            "marker_hits": cache_hits,
            "inventory_complete": inventory_complete,
            "marker_reconciliation": marker_recon,
            "historical_marker_observation": (
                dict(cache_audit["historical_marker_observation"])
                if isinstance(cache_audit.get("historical_marker_observation"), Mapping)
                else None
            ),
            "derived_marker_observation": (
                dict(cache_audit["derived_marker_observation"])
                if isinstance(cache_audit.get("derived_marker_observation"), Mapping)
                else None
            ),
        }
    else:
        if cache_audit is not None:
            errs.append(f"{label}_cache_audit_malformed")
        cache_info = {"status": "inconclusive", "files_sha256": None, "symlinks": None, "marker_hits": None, "inventory_complete": False}

    if contaminated:
        neg_status = "contaminated"
    elif neg_inconclusive or summary.get("negative_control_clean") is not True:
        neg_status = "inconclusive"
    else:
        neg_status = "clean"

    if "exit_code" in summary and _is_nonneg_int(sum_exit):
        if contaminated and sum_exit == 0:
            errs.append(f"{label}_summary_exit_code_contradicts_contamination")
        elif not cov_complete and sum_exit == 0:
            errs.append(f"{label}_summary_exit_code_contradicts_incomplete_coverage")

    hot_raw = details.get("hot_journal_present", False)
    if not isinstance(hot_raw, bool):
        errs.append(f"{label}_hot_journal_flag_malformed")
        hot_journal = True
    else:
        hot_journal = hot_raw

    # Strict supplemental Mapping validation (zero AttributeError/TypeError!).
    uploads_raw = details.get("uploads_files")
    uploads_files: dict[str, dict[str, Any]] = {}
    if uploads_raw is not None:
        if not isinstance(uploads_raw, Mapping):
            errs.append(f"{label}_uploads_files_malformed")
        else:
            for rk, rv in uploads_raw.items():
                if not isinstance(rk, str) or not isinstance(rv, Mapping):
                    errs.append(f"{label}_uploads_file_entry_malformed:{rk}")
                    continue
                st_v = rv.get("status")
                sha_v = rv.get("sha256")
                if st_v not in ("present", "not_observed", "inconclusive", None):
                    errs.append(f"{label}_uploads_file_status_invalid:{rk}")
                if sha_v is not None and (not isinstance(sha_v, str) or not _HEX64_RE.match(sha_v)):
                    errs.append(f"{label}_uploads_file_sha256_invalid:{rk}")
                uploads_files[rk] = {"status": st_v, "sha256": sha_v}

    owners_raw = details.get("ownership_mappings_ok")
    owners_ok: dict[str, bool] = {}
    if owners_raw is not None:
        if not isinstance(owners_raw, Mapping):
            errs.append(f"{label}_ownership_mappings_malformed")
        else:
            for rk, rv in owners_raw.items():
                if not isinstance(rk, str) or not isinstance(rv, bool):
                    errs.append(f"{label}_ownership_mapping_value_invalid:{rk}")
                    continue
                owners_ok[rk] = rv

    rc_raw = details.get("webui_db_row_counts")
    row_counts: dict[str, int] = {}
    if rc_raw is not None:
        if not isinstance(rc_raw, Mapping):
            errs.append(f"{label}_webui_db_row_counts_malformed")
        else:
            for rk, rv in rc_raw.items():
                if not isinstance(rk, str) or not _is_nonneg_int(rv):
                    errs.append(f"{label}_webui_db_row_count_invalid:{rk}")
                    continue
                row_counts[rk] = rv

    chroma_raw = details.get("chroma_components")
    chroma_comp: dict[str, Any] = {}
    if chroma_raw is not None:
        if not isinstance(chroma_raw, Mapping):
            errs.append(f"{label}_chroma_components_malformed")
        else:
            for role in ("target", "retained"):
                entry = chroma_raw.get(role)
                if entry is None:
                    continue
                if not isinstance(entry, Mapping):
                    errs.append(f"{label}_chroma_component_entry_malformed:{role}")
                    continue
                parsed_c: dict[str, Any] = {}
                for ck in CHROMA_COMPONENTS:
                    cv = entry.get(ck)
                    if cv is not None and not _is_nonneg_int(cv):
                        errs.append(f"{label}_chroma_component_count_invalid:{role}:{ck}")
                    else:
                        parsed_c[ck] = cv
                cp = entry.get("collection_present")
                if cp is not None and not isinstance(cp, bool):
                    errs.append(f"{label}_chroma_collection_present_not_bool:{role}")
                else:
                    parsed_c["collection_present"] = cp
                chroma_comp[role] = parsed_c
            hz = chroma_raw.get("hnsw_data_level0_all_zero")
            if hz is not None and not isinstance(hz, bool):
                errs.append(f"{label}_hnsw_all_zero_not_bool")
            else:
                chroma_comp["hnsw_data_level0_all_zero"] = hz

    # Cross-document reconciliation: uploads_files vs scanner observations[("uploads", role)].
    for role in ("target", "retained"):
        obs_up = by_store_kind.get(("uploads", role))
        sup_up = uploads_files.get(role)
        if obs_up is not None and sup_up is not None and obs_up.get("coverage_status") == "complete":
            obs_st = obs_up.get("observation_status")
            sup_st = sup_up.get("status")
            if sup_st in ("present", "not_observed") and obs_st in ("present", "not_observed") and sup_st != obs_st:
                errs.append(f"{label}_uploads_supplemental_contradicts_observation:{role}")
            if obs_st == "present" and obs_up.get("physical_occurrence_count") == 0:
                errs.append(f"{label}_uploads_present_with_zero_occurrences:{role}")

    stores: dict[str, dict[str, Any]] = {}
    for sid in REQUIRED_STORES:
        t_row = by_store_kind.get((sid, "target"))
        r_row = by_store_kind.get((sid, "retained"))
        n_row = by_store_kind.get((sid, "negative_control"))
        if t_row is None or r_row is None or n_row is None:
            stores[sid] = {"complete": False, "reason": "missing_canary_observation", "target": None, "retained": None}
            continue
        store_complete = (
            t_row.get("coverage_status") == "complete"
            and r_row.get("coverage_status") == "complete"
            and n_row.get("coverage_status") == "complete"
            and not (sid == "webui_db" and hot_journal)
        )
        stores[sid] = {
            "complete": store_complete,
            "reason": "hot_journal_present" if (sid == "webui_db" and hot_journal) else ("coverage_incomplete" if not store_complete else "ok"),
            "target": {
                "status": t_row.get("observation_status"),
                "physical_occurrences": t_row.get("physical_occurrence_count") if store_complete else None,
                "logical_records": t_row.get("logical_record_count") if store_complete else None,
                "logical_text_occurrences": t_row.get("logical_text_occurrences") if store_complete else None,
            },
            "retained": {
                "status": r_row.get("observation_status"),
                "physical_occurrences": r_row.get("physical_occurrence_count") if store_complete else None,
                "logical_records": r_row.get("logical_record_count") if store_complete else None,
                "logical_text_occurrences": r_row.get("logical_text_occurrences") if store_complete else None,
            },
        }

    return {
        "label": label,
        "run_id": sum_run if _is_nonempty_str(sum_run) else None,
        "observation_id": obs_id,
        "branch_instance_id": inst_id,
        "snapshot_id": snap_id if isinstance(snap_id, str) else None,
        "snapshot_identity_basis": snap_basis if isinstance(snap_basis, str) else None,
        "evidence_origin": origin,
        "valid": len(errs) == 0,
        "coverage_complete_in_scope": cov_complete,
        "contaminated": contaminated,
        "neg_control_status": neg_status,
        "overall_complete_in_scope": cov_complete and not hot_journal and all(stores.get(s, {}).get("complete") for s in REQUIRED_STORES),
        "canary_map": canary_map,
        "stores": stores,
        "uploads_files": uploads_files,
        "ownership_mappings_ok": owners_ok,
        "webui_db_row_counts": row_counts,
        "chroma_components": chroma_comp,
        "cache": cache_info,
        "hot_journal_present": hot_journal,
    }, errs


def _check_t0_baseline_content(t0: Mapping[str, Any]) -> list[str]:
    """Verify T0 bundle actually represents a complete populated baseline (not trusting t0_qualified alone)."""
    errs: list[str] = []
    if not t0["coverage_complete_in_scope"] or not t0["overall_complete_in_scope"]:
        errs.append("t0_coverage_incomplete")
    if not isinstance(t0["snapshot_id"], str) or not _SNAPSHOT_ID_RE.match(t0["snapshot_id"]):
        errs.append("t0_snapshot_id_missing_or_invalid")
    for role in ("target", "retained"):
        up = t0["uploads_files"].get(role) or {}
        if up.get("status") != "present" or up.get("sha256") is None:
            errs.append(f"t0_upload_missing:{role}")
        db_r = (t0["stores"].get("webui_db", {}).get(role) or {}).get("logical_records")
        if db_r != 1:
            errs.append(f"t0_webui_db_logical_not_one:{role}")
        if t0["ownership_mappings_ok"].get(role) is not True:
            errs.append(f"t0_ownership_not_verified:{role}")
        ch_r = (t0["stores"].get("vector_db", {}).get(role) or {}).get("logical_records")
        if not _is_pos_int(ch_r):
            errs.append(f"t0_vector_db_logical_missing:{role}")
        cc = t0["chroma_components"].get(role)
        if not isinstance(cc, Mapping) or cc.get("collection_present") is not True or any(not _is_pos_int(cc.get(k)) for k in CHROMA_COMPONENTS):
            errs.append(f"t0_chroma_components_incomplete:{role}")
    if any(not _is_pos_int(t0["webui_db_row_counts"].get(k)) for k in ("file", "user", "auth")):
        errs.append("t0_webui_db_row_counts_missing")
    return errs


def _check_control_preservation(t0: Mapping[str, Any], c1: Mapping[str, Any]) -> tuple[bool, bool, bool]:
    t_up_t = t0["uploads_files"].get("target") or {}
    c_up_t = c1["uploads_files"].get("target") or {}
    t_up_r = t0["uploads_files"].get("retained") or {}
    c_up_r = c1["uploads_files"].get("retained") or {}
    c1_up_complete = c1["stores"].get("uploads", {}).get("complete") is True
    target_ok = (
        c1_up_complete
        and c1["coverage_complete_in_scope"] is True
        and c_up_t.get("status") == "present"
        and c_up_t.get("sha256") is not None
        and c_up_t.get("sha256") == t_up_t.get("sha256")
        and (c1["stores"].get("webui_db", {}).get("target") or {}).get("logical_records") == 1
        and c1["ownership_mappings_ok"].get("target") is True
    )
    retained_ok = (
        c1_up_complete
        and c1["coverage_complete_in_scope"] is True
        and c_up_r.get("status") == "present"
        and c_up_r.get("sha256") is not None
        and c_up_r.get("sha256") == t_up_r.get("sha256")
        and (c1["stores"].get("webui_db", {}).get("retained") or {}).get("logical_records") == 1
        and c1["ownership_mappings_ok"].get("retained") is True
    )
    row_drop = any(
        _is_nonneg_int(t0["webui_db_row_counts"].get(k))
        and _is_nonneg_int(c1["webui_db_row_counts"].get(k))
        and c1["webui_db_row_counts"][k] < t0["webui_db_row_counts"][k]
        for k in ("file", "user", "auth")
    )
    return target_ok, retained_ok, row_drop


def _check_cross_bundle_identity(
    bundles: list[Mapping[str, Any]],
    expected_reg_map: dict[str, tuple[str, str]] | None,
) -> list[str]:
    errs: list[str] = []
    # Distinct run_id (and observation_id when provided).
    seen_runs: set[str] = set()
    seen_obs: set[str] = set()
    ref_map: dict[str, tuple[str, str]] | None = expected_reg_map
    for b in bundles:
        rid = b["run_id"]
        if rid is not None:
            if rid in seen_runs:
                errs.append(f"duplicate_run_id_across_bundles:{rid}")
            seen_runs.add(rid)
        oid = b["observation_id"]
        if oid is not None:
            if oid in seen_obs:
                errs.append(f"duplicate_observation_id_across_bundles:{oid}")
            seen_obs.add(oid)
        cmap = b["canary_map"]
        if not cmap:
            continue
        if ref_map is None:
            ref_map = cmap
        elif cmap != ref_map:
            errs.append(f"cross_bundle_canary_identity_mismatch:{b['label']}")
    return errs


def validate_control_gate(
    t0_bundle: Any,
    c1_bundle: Any,
    *,
    expected_registry: Any = None,
) -> dict[str, Any]:
    """Explicit pre-treatment control qualification gate (called BEFORE any Branch D action)."""
    reg_map, reg_errs = _parse_expected_registry(expected_registry)
    t0, e0 = _index_bundle(t0_bundle, "t0")
    c1, ec = _index_bundle(c1_bundle, "c1")
    t0_content_errs = _check_t0_baseline_content(t0) if not e0 else ["t0_baseline_evidence_invalid"]
    cross_errs = _check_cross_bundle_identity([t0, c1], reg_map)
    errs = reg_errs + e0 + ec + cross_errs + t0_content_errs
    reasons: list[str] = []

    contaminated = bool(t0["contaminated"] or c1["contaminated"])
    if contaminated:
        reasons.append("control_or_baseline_contaminated")
    if t0["neg_control_status"] != "clean" or c1["neg_control_status"] != "clean":
        if not contaminated:
            reasons.append("negative_control_not_clean")
    if errs:
        reasons.append("control_or_baseline_evidence_invalid")

    target_ok, retained_ok, row_drop = _check_control_preservation(t0, c1)
    if not target_ok:
        reasons.append("c1_target_preservation_failed")
    if not retained_ok:
        reasons.append("c1_retained_preservation_failed")
    if row_drop:
        reasons.append("c1_unexpected_row_count_drop")

    return {
        "control_valid": len(reasons) == 0,
        "contaminated": contaminated,
        "target_ok": target_ok,
        "retained_ok": retained_ok,
        "row_drop": row_drop,
        "errors": errs,
        "reasons": reasons,
    }


def _diff_count(left: Any, right: Any) -> dict[str, Any]:
    if not _is_nonneg_int(left) or not _is_nonneg_int(right):
        return {"left": left if _is_nonneg_int(left) else None, "right": right if _is_nonneg_int(right) else None, "delta": None}
    return {"left": left, "right": right, "delta": right - left}


def _pairwise_contrast(left: Mapping[str, Any], right: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for sid in REQUIRED_STORES:
        ls = left["stores"].get(sid) or {}
        rs = right["stores"].get(sid) or {}
        lt = ls.get("target") or {}
        rt = rs.get("target") or {}
        out[sid] = {
            "both_complete": bool(ls.get("complete") and rs.get("complete")),
            "target_status_left": lt.get("status"),
            "target_status_right": rt.get("status"),
            "physical_occurrences": _diff_count(lt.get("physical_occurrences"), rt.get("physical_occurrences")),
            "logical_records": _diff_count(lt.get("logical_records"), rt.get("logical_records")) if sid != "uploads" else None,
            "logical_text_occurrences": _diff_count(lt.get("logical_text_occurrences"), rt.get("logical_text_occurrences")) if sid != "uploads" else None,
        }
    return out


def _evaluate_hypotheses(
    t0: Mapping[str, Any],
    c1: Mapping[str, Any],
    d1: Mapping[str, Any],
    *,
    evidence_valid: bool,
    control_valid: bool,
    delete_outcome: str,
    over_deletion_evidence: Any,
) -> dict[str, Any]:
    if not control_valid:
        return {
            k: {"outcome": "invalid_control", "note": "baseline or C1 failed validity/control gate; no attribution permitted"}
            for k in ("H1_logical_db_removal", "H2_upload_removal", "H3_chroma_persistence", "H4_sqlite_physical_traces", "H5_retained_preservation")
        }
    if not evidence_valid:
        return {
            k: {"outcome": "inconclusive", "note": "cross-bundle evidence invalid, contradictory, or contaminated; no attribution permitted"}
            for k in ("H1_logical_db_removal", "H2_upload_removal", "H3_chroma_persistence", "H4_sqlite_physical_traces", "H5_retained_preservation")
        }
    if delete_outcome == "rejected":
        return {
            k: {"outcome": "non_attributable_treatment_rejected", "note": "treatment request rejected; descriptive contrasts preserved only"}
            for k in ("H1_logical_db_removal", "H2_upload_removal", "H3_chroma_persistence", "H4_sqlite_physical_traces", "H5_retained_preservation")
        }
    if delete_outcome == "not_submitted":
        return {
            k: {"outcome": "non_attributable_no_treatment", "note": "no deletion request submitted; descriptive contrasts preserved only"}
            for k in ("H1_logical_db_removal", "H2_upload_removal", "H3_chroma_persistence", "H4_sqlite_physical_traces", "H5_retained_preservation")
        }
    if delete_outcome == "unknown":
        return {
            k: {"outcome": "inconclusive_treatment_unknown", "note": "deletion outcome missing or unknown; descriptive contrasts preserved only"}
            for k in ("H1_logical_db_removal", "H2_upload_removal", "H3_chroma_persistence", "H4_sqlite_physical_traces", "H5_retained_preservation")
        }
    if delete_outcome in ("uncertain", "partial_ambiguous"):
        return {
            k: {"outcome": "inconclusive_treatment_uncertain", "note": "treatment outcome uncertain/ambiguous; manual reconciliation required"}
            for k in ("H1_logical_db_removal", "H2_upload_removal", "H3_chroma_persistence", "H4_sqlite_physical_traces", "H5_retained_preservation")
        }

    # H1: webui_db logical file.data target (1 in C1 -> 0 in D1).
    c_db_ok = bool(c1["stores"].get("webui_db", {}).get("complete"))
    d_db_ok = bool(d1["stores"].get("webui_db", {}).get("complete"))
    c_db_t = (c1["stores"].get("webui_db", {}).get("target") or {}).get("logical_records")
    d_db_t = (d1["stores"].get("webui_db", {}).get("target") or {}).get("logical_records")
    if not c_db_ok or c_db_t != 1:
        h1_out, h1_note = "invalid_control", "webui_db control invalid"
    elif not d_db_ok or not _is_nonneg_int(d_db_t):
        h1_out, h1_note = "inconclusive", "D1 webui_db inspection incomplete"
    elif d_db_t == 0:
        h1_out, h1_note = "supported", "logical target record 1 in C1, 0 in D1 (not physical erasure)"
    else:
        h1_out, h1_note = "contradicted", "logical target record survived in D1"

    # H2: uploads/ target file removed (complete reconciled file-identity evidence required).
    c_up_ok = bool(c1["stores"].get("uploads", {}).get("complete"))
    d_up_ok = bool(d1["stores"].get("uploads", {}).get("complete"))
    c_up_t = (c1["uploads_files"].get("target") or {}).get("status")
    d_up_t = (d1["uploads_files"].get("target") or {}).get("status")
    if not c_up_ok or c_up_t != "present":
        h2_out, h2_note = "invalid_control", "uploads/ control invalid"
    elif not d_up_ok or d_up_t not in ("present", "not_observed"):
        h2_out, h2_note = "inconclusive", "D1 uploads/ inspection incomplete"
    elif d_up_t == "not_observed":
        h2_out, h2_note = "supported", "target upload not_observed under complete reconciled uploads/ scan"
    else:
        h2_out, h2_note = "contradicted", "target upload still present in D1"

    # H3: Chroma per-component persistence/removal.
    c_ch_ok = bool(c1["stores"].get("vector_db", {}).get("complete"))
    d_ch_ok = bool(d1["stores"].get("vector_db", {}).get("complete"))
    c_ch_t = c1["chroma_components"].get("target") if isinstance(c1["chroma_components"].get("target"), Mapping) else {}
    d_ch_t = d1["chroma_components"].get("target") if isinstance(d1["chroma_components"].get("target"), Mapping) else {}
    comp_states: dict[str, str] = {}
    if not c_ch_ok:
        h3_out, h3_note = "invalid_control", "vector_db control invalid"
    elif not d_ch_ok:
        h3_out, h3_note = "inconclusive", "D1 vector_db inspection incomplete"
    else:
        for comp_name in (*CHROMA_COMPONENTS, "collection_present"):
            cv, dv = c_ch_t.get(comp_name), d_ch_t.get(comp_name)
            if comp_name == "collection_present":
                comp_states[comp_name] = (
                    "invalid_control" if cv is not True
                    else ("persisted" if dv is True else ("not_observed" if dv is False else "inconclusive"))
                )
            else:
                comp_states[comp_name] = (
                    "invalid_control" if (not _is_nonneg_int(cv) or cv < 1)
                    else ("inconclusive" if not _is_nonneg_int(dv) else ("persisted" if dv > 0 else "not_observed"))
                )
        vals = set(comp_states.values())
        if "invalid_control" in vals:
            h3_out, h3_note = "invalid_control", "one or more Chroma components absent in C1"
        elif "inconclusive" in vals:
            h3_out, h3_note = "inconclusive", "one or more Chroma components incomplete in D1"
        elif vals == {"persisted"}:
            h3_out, h3_note = "supported", "target persisted across all inspected Chroma SQLite components"
        elif vals == {"not_observed"}:
            h3_out, h3_note = "contradicted", "target not_observed across all inspected Chroma SQLite components"
        else:
            h3_out, h3_note = "mixed_or_partial", "Chroma components diverged; report per component"

    # H4: SQLite raw physical traces (REQUIRES H1 == "supported"!).
    d_db_phys = (d1["stores"].get("webui_db", {}).get("target") or {}).get("physical_occurrences")
    if h1_out != "supported":
        h4_out, h4_note = "unmet_prerequisite", "H1 not supported; residual trace hypothesis not independently evaluable"
    elif not d_db_ok or not _is_nonneg_int(d_db_phys):
        h4_out, h4_note = "inconclusive", "D1 webui_db raw scan incomplete"
    elif d_db_phys > 0:
        h4_out, h4_note = "supported", "raw target UTF-8 marker traces persisted in webui.db bundle after H1"
    else:
        h4_out, h4_note = "contradicted", "zero raw target UTF-8 hits after H1 (not secure-erasure proof)"

    # H5: Retained canary preservation & evidence-backed over-deletion confirmation.
    t_ret_up = t0["uploads_files"].get("retained") or {}
    d_ret_up_obj = d1["uploads_files"].get("retained") or {}
    d_ret_up_sha_ok = (
        d_ret_up_obj.get("status") == "present"
        and d_ret_up_obj.get("sha256") is not None
        and d_ret_up_obj.get("sha256") == t_ret_up.get("sha256")
    )
    d_ret_db = (d1["stores"].get("webui_db", {}).get("retained") or {}).get("logical_records")
    d_ret_ch = (d1["stores"].get("vector_db", {}).get("retained") or {}).get("logical_records")
    d_ret_own = d1["ownership_mappings_ok"].get("retained")
    c1_rc = c1["webui_db_row_counts"]
    d1_rc = d1["webui_db_row_counts"]
    unrelated_drop = any(
        _is_nonneg_int(c1_rc.get(k)) and _is_nonneg_int(d1_rc.get(k)) and (
            (d1_rc[k] < c1_rc[k] - 1) if k == "file" else (d1_rc[k] < c1_rc[k])
        )
        for k in ("file", "user", "auth")
    )
    all_ret_complete = all(d1["stores"].get(s, {}).get("complete") for s in REQUIRED_STORES)
    blocked_reasons: list[str] = []
    if not all_ret_complete:
        h5_out, h5_note, over_del = "inconclusive", "D1 retained preservation incomplete across one or more stores", "none"
    elif not d_ret_up_sha_ok or not _is_nonneg_int(d_ret_db) or d_ret_db < 1 or not _is_nonneg_int(d_ret_ch) or d_ret_ch < 1 or d_ret_own is not True or unrelated_drop:
        can_confirm = (
            isinstance(over_deletion_evidence, Mapping)
            and over_deletion_evidence.get("replicated_control_clean") is True
            and over_deletion_evidence.get("source_handler_linked") is True
            and over_deletion_evidence.get("export_defect_ruled_out") is True
            and _is_nonempty_str(over_deletion_evidence.get("evidence_ref"))
        )
        if can_confirm:
            h5_out, h5_note, over_del = "contradicted", "confirmed over-deletion with structured causal evidence", "confirmed_over_deletion"
        else:
            blocked_reasons.append("structured_causal_over_deletion_evidence_missing")
            h5_out, h5_note, over_del = "contradicted", "possible over-deletion (independent causal confirmation missing)", "possible_over_deletion"
    else:
        h5_out, h5_note, over_del = "supported", "retained canary preserved across inspected stores and counts", "none"

    return {
        "H1_logical_db_removal": {"outcome": h1_out, "note": h1_note},
        "H2_upload_removal": {"outcome": h2_out, "note": h2_note},
        "H3_chroma_persistence": {"outcome": h3_out, "note": h3_note, "components": comp_states},
        "H4_sqlite_physical_traces": {"outcome": h4_out, "note": h4_note},
        "H5_retained_preservation": {"outcome": h5_out, "note": h5_note, "over_deletion_status": over_del, "confirmation_blocked_reasons": blocked_reasons},
    }


def evaluate_matched_pair(
    pair_id: str,
    t0_bundle: Any,
    c1_bundle: Any,
    d1_bundle: Any,
    *,
    t0_qualified: bool = False,
    source_immutability_ok: bool = False,
    clones_verified: bool = False,
    expected_registry: Any = None,
    forced_evidence_origin: str | None = None,
    measured_provenance: Any = None,
    control_timing: Any = None,
    treatment_timing: Any = None,
    w_obs_s: Any = None,
    t_settle_min_s: Any = None,
    delta_max_s: Any = None,
    clock_tolerance_s: Any = cal.DEFAULT_CLOCK_TOLERANCE_S,
    numeric_consistency_tol_s: Any = None,
    scheduling_tolerance_s: Any = None,
    expected_policy_schema_version: int | None = None,
    expected_policy_id: str | None = None,
    expected_policy_sha256: str | None = None,
    delete_outcome: str | None = "unknown",
    over_deletion_evidence: Any = None,
    statistical_unit_meta: Any = None,
    execution_record_valid: bool | None = None,
    execution_record_errors: list[str] | None = None,
    reconciliation_required: bool | None = None,
    evidence_binding_valid: bool | None = None,
    evidence_binding_errors: list[str] | None = None,
    evidence_binding_summary: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate matched T0/C1/D1 bundles with fail-closed `delete_outcome='unknown'` default."""
    if not _is_nonempty_str(pair_id):
        raise ValueError("pair_id must be a non-empty string")
    eff_delete_outcome = "unknown" if delete_outcome is None else delete_outcome
    if not isinstance(eff_delete_outcome, str) or eff_delete_outcome not in VALID_DELETE_OUTCOMES:
        raise ValueError(f"unsupported delete_outcome: {delete_outcome}")

    flag_errors: list[str] = []
    for fname, fval in (("t0_qualified", t0_qualified), ("source_immutability_ok", source_immutability_ok), ("clones_verified", clones_verified)):
        if not isinstance(fval, bool):
            flag_errors.append(f"invalid_bool_flag:{fname}")

    reg_map, reg_errs = _parse_expected_registry(expected_registry)
    t0, e0 = _index_bundle(t0_bundle, "t0")
    c1, ec = _index_bundle(c1_bundle, "c1")
    d1, ed = _index_bundle(d1_bundle, "d1")
    cross_errs = _check_cross_bundle_identity([t0, c1, d1], reg_map)
    t0_content_errs = _check_t0_baseline_content(t0) if not e0 else ["t0_baseline_evidence_invalid"]

    # Strict non-promotion origin logic!
    origin_errs: list[str] = []
    measured_prov_verified = False
    if forced_evidence_origin is not None:
        if forced_evidence_origin in _ALLOWED_DOWNGRADE_OVERRIDES:
            origin = forced_evidence_origin
        else:
            origin_errs.append("unsupported_origin_override_promotion")
            origin = "unknown"
    else:
        origin = _combine_origins([t0["evidence_origin"], c1["evidence_origin"], d1["evidence_origin"]])
        if origin == "measured":
            if _validate_measured_provenance(measured_provenance):
                measured_prov_verified = True
            else:
                origin_errs.append("unverified_measured_origin_downgraded")
                origin = "unknown"

    struct_errors = flag_errors + reg_errs + e0 + ec + ed + cross_errs + origin_errs
    if execution_record_valid is not None:
        if not isinstance(execution_record_valid, bool):
            struct_errors.append("execution_record_valid_not_bool")
        elif execution_record_valid is False:
            struct_errors.append("treatment_execution_record_invalid")
    if execution_record_errors is not None:
        if not isinstance(execution_record_errors, list) or any(not isinstance(e, str) for e in execution_record_errors):
            struct_errors.append("execution_record_errors_malformed")
        elif len(execution_record_errors) > 0 and execution_record_valid is not False:
            struct_errors.append("execution_record_errors_contradict_valid_flag")
    if reconciliation_required is not None:
        if not isinstance(reconciliation_required, bool):
            struct_errors.append("reconciliation_required_not_bool")
        elif reconciliation_required is True and eff_delete_outcome in ("accepted", "rejected"):
            struct_errors.append("reconciliation_required_contradicts_delete_outcome")
    if evidence_binding_valid is not None:
        if not isinstance(evidence_binding_valid, bool):
            struct_errors.append("evidence_binding_valid_not_bool")
        elif evidence_binding_valid is False:
            struct_errors.append("evidence_binding_invalid")
    if evidence_binding_errors is not None:
        if not isinstance(evidence_binding_errors, list) or any(not isinstance(e, str) for e in evidence_binding_errors):
            struct_errors.append("evidence_binding_errors_malformed")
        elif len(evidence_binding_errors) > 0 and evidence_binding_valid is not False:
            struct_errors.append("evidence_binding_errors_contradict_valid_flag")
    if evidence_binding_summary is not None and not isinstance(evidence_binding_summary, Mapping):
        struct_errors.append("evidence_binding_summary_malformed")
    if statistical_unit_meta is not None and not isinstance(statistical_unit_meta, Mapping):
        struct_errors.append("statistical_unit_meta_malformed")

    contaminated = bool(t0["contaminated"] or c1["contaminated"] or d1["contaminated"])
    neg_inconclusive = any(b["neg_control_status"] == "inconclusive" for b in (t0, c1, d1)) and not contaminated

    incomplete_stores: dict[str, str] = {}
    if not d1["coverage_complete_in_scope"]:
        incomplete_stores["d1_global_coverage"] = "coverage_complete_in_scope_false"
    for sid in REQUIRED_STORES:
        if not c1["stores"].get(sid, {}).get("complete") or not d1["stores"].get(sid, {}).get("complete"):
            incomplete_stores[sid] = "store_inspection_incomplete"
    if any(b["cache"].get("marker_reconciliation") == "disagreement" for b in (t0, c1, d1)):
        incomplete_stores["cache"] = "cache_marker_observation_disagreement"
    elif any(b["cache"].get("marker_reconciliation") == "methodology_or_coverage_difference" for b in (t0, c1, d1)):
        incomplete_stores["cache"] = "cache_marker_methodology_or_coverage_difference"
    elif any(b["cache"].get("marker_reconciliation") == "incomplete_historical" for b in (t0, c1, d1)):
        incomplete_stores["cache"] = "cache_marker_historical_incomplete"
    elif any(b["cache"]["status"] != "clean" for b in (t0, c1, d1)):
        incomplete_stores["cache"] = "cache_audit_inconclusive_or_contaminated"
    elif any(
        b["cache"]["files_sha256"] is None
        or b["cache"]["symlinks"] is None
        or b["cache"].get("inventory_complete") is not True
        for b in (t0, c1, d1)
    ):
        incomplete_stores["cache"] = "cache_inventory_incomplete_or_missing"
    elif (
        c1["cache"]["files_sha256"] != t0["cache"]["files_sha256"]
        or d1["cache"]["files_sha256"] != t0["cache"]["files_sha256"]
        or c1["cache"]["symlinks"] != t0["cache"]["symlinks"]
        or d1["cache"]["symlinks"] != t0["cache"]["symlinks"]
    ):
        incomplete_stores["cache"] = "cache_contents_or_symlinks_changed"

    c1_target_ok, c1_retained_ok, c1_row_drop = _check_control_preservation(t0, c1)

    pair_invalidation_reasons: list[str] = []
    if contaminated:
        pair_invalidation_reasons.append("negative_control_contaminated")
    if neg_inconclusive:
        pair_invalidation_reasons.append("negative_control_inconclusive")
    if struct_errors:
        pair_invalidation_reasons.append("malformed_or_contradictory_evidence")
    if t0_qualified is not True:
        pair_invalidation_reasons.append("t0_baseline_not_qualified")
    if t0_content_errs:
        pair_invalidation_reasons.append("t0_baseline_content_invalid")
    if source_immutability_ok is not True:
        pair_invalidation_reasons.append("original_baseline_mutated")
    if clones_verified is not True:
        pair_invalidation_reasons.append("clones_not_verified_against_m0")
    if not c1_target_ok:
        pair_invalidation_reasons.append("c1_target_preservation_failed")
    if not c1_retained_ok:
        pair_invalidation_reasons.append("c1_retained_preservation_failed")
    if c1_row_drop:
        pair_invalidation_reasons.append("c1_unexpected_row_count_drop")

    evidence_valid = (not contaminated) and (not neg_inconclusive) and (len(struct_errors) == 0)
    control_valid = (
        t0_qualified is True
        and len(t0_content_errs) == 0
        and source_immutability_ok is True
        and clones_verified is True
        and c1_target_ok
        and c1_retained_ok
        and not c1_row_drop
    )
    treatment_accepted = (eff_delete_outcome == "accepted")
    pair_valid_for_attribution = bool(evidence_valid and control_valid and treatment_accepted)

    timing = cal.assess_timing_comparability(
        control_timing,
        treatment_timing,
        w_obs_s=w_obs_s,
        t_settle_min_s=t_settle_min_s,
        delta_max_s=delta_max_s,
        clock_tolerance_s=clock_tolerance_s,
        numeric_consistency_tol_s=numeric_consistency_tol_s,
        scheduling_tolerance_s=scheduling_tolerance_s,
        expected_policy_schema_version=expected_policy_schema_version,
        expected_policy_id=expected_policy_id,
        expected_policy_sha256=expected_policy_sha256,
    )

    hypotheses = _evaluate_hypotheses(
        t0,
        c1,
        d1,
        evidence_valid=evidence_valid,
        control_valid=control_valid,
        delete_outcome=eff_delete_outcome,
        over_deletion_evidence=over_deletion_evidence,
    )

    if contaminated:
        overall_status = "contaminated"
    elif not (evidence_valid and control_valid):
        overall_status = "invalidated_pair"
    elif eff_delete_outcome == "rejected":
        overall_status = "delete_rejected_no_valid_treatment"
    elif eff_delete_outcome == "not_submitted":
        overall_status = "delete_not_submitted_no_treatment"
    elif eff_delete_outcome in ("uncertain", "partial_ambiguous", "unknown"):
        overall_status = "inconclusive_delete_outcome"
    elif incomplete_stores:
        overall_status = "partially_inconclusive"
    elif timing["timing_matched"] is False:
        overall_status = "valid_timing_unmatched"
    elif timing["timing_matched"] is None:
        overall_status = "valid_timing_unverified"
    else:
        overall_status = "valid_comparable"

    statistically_eligible = bool(
        pair_valid_for_attribution
        and not incomplete_stores
        and d1["coverage_complete_in_scope"] is True
        and isinstance(d1["snapshot_id"], str)
        and bool(_SNAPSHOT_ID_RE.match(d1["snapshot_id"]))
        and timing["timing_matched"] is True
    )
    meta = dict(statistical_unit_meta) if isinstance(statistical_unit_meta, Mapping) else {}
    stat_unit = {
        "pair_id": pair_id,
        "replicate_id": meta.get("replicate_id"),
        "baseline_seed_id": meta.get("baseline_seed_id"),
        "evidence_bundle_id": meta.get("evidence_bundle_id"),
        "app_id": meta.get("app_id"),
        "app_version": meta.get("app_version"),
        "deletion_path_id": meta.get("deletion_path_id"),
        "condition_id": meta.get("condition_id"),
        "evidence_origin": origin,
        "snapshot_ids": {
            "t0": t0["snapshot_id"],
            "c1": c1["snapshot_id"],
            "d1": d1["snapshot_id"],
        },
        "run_ids": {
            "t0": t0["run_id"],
            "c1": c1["run_id"],
            "d1": d1["run_id"],
        },
        "observation_ids": {
            "t0": t0["observation_id"],
            "c1": c1["observation_id"],
            "d1": d1["observation_id"],
        },
        "branch_instance_ids": {
            "t0": t0["branch_instance_id"],
            "c1": c1["branch_instance_id"],
            "d1": d1["branch_instance_id"],
        },
    }

    cache_cmp: dict[str, Any] = {
        "t0_status": t0["cache"]["status"],
        "c1_status": c1["cache"]["status"],
        "d1_status": d1["cache"]["status"],
        "c1_matches_t0_files": (
            t0["cache"]["files_sha256"] == c1["cache"]["files_sha256"]
            if (t0["cache"]["files_sha256"] is not None and c1["cache"]["files_sha256"] is not None)
            else None
        ),
        "d1_matches_t0_files": (
            t0["cache"]["files_sha256"] == d1["cache"]["files_sha256"]
            if (t0["cache"]["files_sha256"] is not None and d1["cache"]["files_sha256"] is not None)
            else None
        ),
        "c1_matches_t0_symlinks": (
            t0["cache"]["symlinks"] == c1["cache"]["symlinks"]
            if (t0["cache"]["symlinks"] is not None and c1["cache"]["symlinks"] is not None)
            else None
        ),
        "d1_matches_t0_symlinks": (
            t0["cache"]["symlinks"] == d1["cache"]["symlinks"]
            if (t0["cache"]["symlinks"] is not None and d1["cache"]["symlinks"] is not None)
            else None
        ),
    }
    if any(b["cache"].get("marker_reconciliation") is not None for b in (t0, c1, d1)):
        cache_cmp["t0_marker_reconciliation"] = t0["cache"].get("marker_reconciliation")
        cache_cmp["c1_marker_reconciliation"] = c1["cache"].get("marker_reconciliation")
        cache_cmp["d1_marker_reconciliation"] = d1["cache"].get("marker_reconciliation")
        cache_cmp["marker_observations"] = {
            "t0": {
                "historical": t0["cache"].get("historical_marker_observation"),
                "derived": t0["cache"].get("derived_marker_observation"),
            },
            "c1": {
                "historical": c1["cache"].get("historical_marker_observation"),
                "derived": c1["cache"].get("derived_marker_observation"),
            },
            "d1": {
                "historical": d1["cache"].get("historical_marker_observation"),
                "derived": d1["cache"].get("derived_marker_observation"),
            },
        }

    out_record: dict[str, Any] = {
        "format": EVAL_FORMAT,
        "schema_version": EVAL_SCHEMA_VERSION,
        "internal_format_only": True,
        "not_shared_contract_5_or_6": True,
        "evidence_origin": origin,
        "synthetic_only": origin == "synthetic",
        "not_experimental_results": origin != "measured",
        "measured_provenance_verified": measured_prov_verified,
        "pair_id": pair_id,
        "overall_status": overall_status,
        "evidence_valid": evidence_valid,
        "control_valid": control_valid,
        "treatment_accepted": treatment_accepted,
        "pair_valid_for_attribution": pair_valid_for_attribution,
        "statistically_eligible": statistically_eligible,
        "contaminated": contaminated,
        "pair_invalidation_reasons": pair_invalidation_reasons,
        "store_scoped_inconclusive": incomplete_stores,
        "structural_errors": struct_errors + [e for e in t0_content_errs if e not in struct_errors],
        "delete_outcome": eff_delete_outcome,
        "timing": timing,
        "statistical_unit": stat_unit,
        "contrasts": {
            "T0_vs_C1": _pairwise_contrast(t0, c1),
            "T0_vs_D1": _pairwise_contrast(t0, d1),
            "C1_vs_D1": _pairwise_contrast(c1, d1),
        },
        "hypotheses": hypotheses,
        "cache_comparison": cache_cmp,
        "interpretation_limits": {
            "complete_physical_erasure_claimed": False,
            "logical_removal_proves_upload_removal": False,
            "hnsw_binary_graph_decoded": False,
            "application_equivalence_established_by_hashes": False,
            "single_pilot_not_36_run_benchmark": True,
        },
    }
    if execution_record_valid is not None:
        out_record["execution_record_valid"] = execution_record_valid
    if execution_record_errors is not None:
        out_record["execution_record_errors"] = list(execution_record_errors)
    if reconciliation_required is not None:
        out_record["reconciliation_required"] = reconciliation_required
    if evidence_binding_valid is not None:
        out_record["evidence_binding_valid"] = evidence_binding_valid
    if evidence_binding_errors is not None:
        out_record["evidence_binding_errors"] = list(evidence_binding_errors)
    if evidence_binding_summary is not None:
        out_record["evidence_binding_summary"] = dict(evidence_binding_summary)
    return out_record


def _expected_overall_status(
    *,
    contaminated: bool,
    evidence_valid: bool,
    control_valid: bool,
    delete_outcome: str,
    incomplete_stores: Mapping[str, Any],
    timing_matched: Any,
) -> str:
    if contaminated:
        return "contaminated"
    if not (evidence_valid and control_valid):
        return "invalidated_pair"
    if delete_outcome == "rejected":
        return "delete_rejected_no_valid_treatment"
    if delete_outcome == "not_submitted":
        return "delete_not_submitted_no_treatment"
    if delete_outcome in ("uncertain", "partial_ambiguous", "unknown"):
        return "inconclusive_delete_outcome"
    if incomplete_stores:
        return "partially_inconclusive"
    if timing_matched is False:
        return "valid_timing_unmatched"
    if timing_matched is None:
        return "valid_timing_unverified"
    return "valid_comparable"


def validate_evaluation_record(record: Any) -> tuple[bool, list[str]]:
    """Shared strict validator checking all derived booleans and fields of an `ml1-p05-evaluation` v4 record."""
    errs: list[str] = []
    if not isinstance(record, Mapping):
        return False, ["evaluation_not_mapping"]
    if record.get("format") != EVAL_FORMAT or record.get("schema_version") != EVAL_SCHEMA_VERSION:
        errs.append("unsupported_evaluation_schema")
    if record.get("internal_format_only") is not True or record.get("not_shared_contract_5_or_6") is not True:
        errs.append("evaluation_boundary_flags_invalid")

    bool_keys = (
        "evidence_valid",
        "control_valid",
        "treatment_accepted",
        "pair_valid_for_attribution",
        "statistically_eligible",
        "contaminated",
        "synthetic_only",
        "not_experimental_results",
        "measured_provenance_verified",
    )
    for bk in bool_keys:
        if not isinstance(record.get(bk), bool):
            errs.append(f"invalid_bool_field:{bk}")

    pid = record.get("pair_id")
    if not _is_nonempty_str(pid):
        errs.append("invalid_pair_id")

    del_out = record.get("delete_outcome")
    if not isinstance(del_out, str) or del_out not in VALID_DELETE_OUTCOMES:
        errs.append("invalid_delete_outcome")

    inv_reasons = record.get("pair_invalidation_reasons")
    struct_errs = record.get("structural_errors")
    incomp = record.get("store_scoped_inconclusive")
    if not isinstance(inv_reasons, list):
        errs.append("pair_invalidation_reasons_not_list")
        inv_reasons = []
    if not isinstance(struct_errs, list):
        errs.append("structural_errors_not_list")
        struct_errs = []
    if not isinstance(incomp, Mapping):
        errs.append("store_scoped_inconclusive_not_mapping")
        incomp = {}

    # Statistical unit & origin parity.
    unit = record.get("statistical_unit")
    if not isinstance(unit, Mapping):
        errs.append("missing_statistical_unit_provenance")
        d1_snap_valid = False
    else:
        if unit.get("pair_id") != pid:
            errs.append("pair_id_mismatch_between_top_level_and_unit")
        origin = record.get("evidence_origin")
        unit_o = unit.get("evidence_origin")
        if origin not in _VALID_ORIGINS or unit_o not in _VALID_ORIGINS or origin != unit_o:
            errs.append("evidence_origin_contradiction")
        else:
            if record.get("synthetic_only") is not (origin == "synthetic"):
                errs.append("synthetic_only_contradicts_origin")
            if record.get("not_experimental_results") is not (origin != "measured"):
                errs.append("not_experimental_results_contradicts_origin")
            if origin == "measured" and record.get("measured_provenance_verified") is not True:
                errs.append("measured_origin_missing_verified_provenance")
        snaps = unit.get("snapshot_ids")
        d1_snap = snaps.get("d1") if isinstance(snaps, Mapping) else None
        d1_snap_valid = isinstance(d1_snap, str) and bool(_SNAPSHOT_ID_RE.match(d1_snap))

    # Timing parity.
    timing = record.get("timing")
    if not isinstance(timing, Mapping):
        errs.append("timing_missing_or_not_mapping")
        tm = None
    else:
        tm = timing.get("timing_matched")
        if tm is not None and not isinstance(tm, bool):
            errs.append("timing_matched_not_bool_or_none")
            tm = None
        if tm is True:
            t_status = timing.get("timing_status")
            w_exc = timing.get("window_exceeded")
            t_reasons = timing.get("reasons")
            if (
                t_status != "timing_matched"
                or w_exc is not False
                or not isinstance(t_reasons, list)
                or len(t_reasons) > 0
            ):
                errs.append("timing_matched_contradicts_timing_fields")
            wc = timing.get("actual_W_C_s")
            wd = timing.get("actual_W_D_s")
            w_obs = timing.get("W_obs_s")
            d_max = timing.get("delta_max_s")
            abs_sk = timing.get("abs_skew_s")
            tol = timing.get("clock_tolerance_s")
            p_ver = timing.get("policy_schema_version")
            if p_ver == 2:
                if not _is_nonempty_str(timing.get("policy_id")):
                    errs.append("timing_matched_missing_policy_id")
                num_tol = timing.get("numeric_consistency_tol_s")
                sched_tol = timing.get("scheduling_tolerance_s")
                if any(timing.get(fk) is not False for fk in ("control_window_exceeded", "treatment_window_exceeded", "control_scheduling_oversleep_exceeded", "treatment_scheduling_oversleep_exceeded")):
                    errs.append("timing_matched_contradicts_v2_window_flags")
                if "action_deadline_exceeded" in timing and timing.get("action_deadline_exceeded") is not False:
                    errs.append("timing_matched_contradicts_action_deadline_flag")
                if (
                    not cal._is_finite_pos(num_tol)
                    or float(num_tol) > cal.MAX_NUMERIC_CONSISTENCY_TOL_S
                    or not cal._is_finite_pos(sched_tol)
                    or float(sched_tol) > cal.MAX_SCHEDULING_TOLERANCE_S
                    or float(sched_tol) < float(num_tol)
                ):
                    errs.append("timing_matched_invalid_v2_tolerances")
                    check_tol = None
                else:
                    check_tol = float(num_tol)
                    if cal._is_finite_non_neg(d_max) and cal._is_finite_non_neg(timing.get("t_settle_min_s")):
                        if float(sched_tol) >= min(float(d_max), float(timing["t_settle_min_s"])):
                            errs.append("timing_matched_scheduling_tol_swallows_param")
            else:
                check_tol = float(tol) if cal._is_finite_non_neg(tol) else None
            if check_tol is None or any(not cal._is_finite_non_neg(v) for v in (wc, wd, w_obs, d_max, abs_sk)):
                errs.append("timing_matched_missing_numeric_evidence")
            elif (
                float(wc) + check_tol < float(w_obs)
                or float(wd) + check_tol < float(w_obs)
                or float(abs_sk) > float(d_max) + check_tol
                or abs(float(abs_sk) - abs(float(wd) - float(wc))) > check_tol + 0.002
            ):
                errs.append("timing_matched_numeric_contradiction")
        elif tm is False and timing.get("timing_status") == "timing_matched":
            errs.append("timing_status_contradicts_timing_matched_false")

    # Derived flag cross-consistency checks.
    if all(isinstance(record.get(k), bool) for k in ("evidence_valid", "control_valid", "treatment_accepted", "pair_valid_for_attribution", "statistically_eligible", "contaminated")):
        ev_v = record["evidence_valid"]
        ct_v = record["control_valid"]
        tr_a = record["treatment_accepted"]
        attr = record["pair_valid_for_attribution"]
        st_el = record["statistically_eligible"]
        contam = record["contaminated"]

        if isinstance(del_out, str) and del_out in VALID_DELETE_OUTCOMES:
            if tr_a is not (del_out == "accepted"):
                errs.append("treatment_accepted_contradicts_delete_outcome")
        if "execution_record_valid" in record:
            erv = record.get("execution_record_valid")
            if not isinstance(erv, bool):
                errs.append("invalid_bool_field:execution_record_valid")
            elif erv is False and (
                ev_v
                or attr
                or st_el
                or record.get("overall_status") == "valid_comparable"
            ):
                errs.append("execution_record_invalid_contradicts_eligibility")
        if "execution_record_errors" in record:
            ere = record.get("execution_record_errors")
            if not isinstance(ere, list) or any(not isinstance(e, str) for e in ere):
                errs.append("execution_record_errors_malformed")
            elif len(ere) > 0 and record.get("execution_record_valid") is not False:
                errs.append("execution_record_errors_contradict_valid_flag")
        if "reconciliation_required" in record:
            req_r = record.get("reconciliation_required")
            if not isinstance(req_r, bool):
                errs.append("invalid_bool_field:reconciliation_required")
            elif req_r is True:
                if attr or st_el or record.get("overall_status") == "valid_comparable":
                    errs.append("reconciliation_required_contradicts_eligibility")
                if del_out in ("accepted", "rejected") and ev_v:
                    errs.append("reconciliation_required_contradicts_delete_outcome")
            elif del_out in ("uncertain", "partial_ambiguous"):
                errs.append("reconciliation_false_contradicts_ambiguous_delete_outcome")
        if "evidence_binding_valid" in record:
            ebv = record.get("evidence_binding_valid")
            if not isinstance(ebv, bool):
                errs.append("invalid_bool_field:evidence_binding_valid")
            elif ebv is False and (
                ev_v
                or attr
                or st_el
                or record.get("overall_status") == "valid_comparable"
            ):
                errs.append("evidence_binding_invalid_contradicts_eligibility")
        if "evidence_binding_errors" in record:
            ebe = record.get("evidence_binding_errors")
            if not isinstance(ebe, list) or any(not isinstance(e, str) for e in ebe):
                errs.append("evidence_binding_errors_malformed")
            elif len(ebe) > 0 and record.get("evidence_binding_valid") is not False:
                errs.append("evidence_binding_errors_contradict_valid_flag")
        if "evidence_binding_summary" in record:
            ebs = record.get("evidence_binding_summary")
            if not isinstance(ebs, Mapping):
                errs.append("evidence_binding_summary_malformed")
            elif isinstance(unit, Mapping):
                if ebs.get("pair_id") != pid:
                    errs.append("evidence_binding_summary_pair_id_mismatch")
                c_exec = ebs.get("control_execution_run_id")
                t_exec = ebs.get("treatment_execution_run_id")
                if _is_nonempty_str(c_exec) and _is_nonempty_str(t_exec) and c_exec == t_exec:
                    errs.append("evidence_binding_summary_duplicate_execution_id")
                if record.get("evidence_binding_valid") is True:
                    runs_m = unit.get("run_ids") if isinstance(unit.get("run_ids"), Mapping) else {}
                    snaps_m = unit.get("snapshot_ids") if isinstance(unit.get("snapshot_ids"), Mapping) else {}
                    for bkey, ukey in (
                        ("t0_scan_run_id", "t0"),
                        ("control_scan_run_id", "c1"),
                        ("treatment_scan_run_id", "d1"),
                    ):
                        if _is_nonempty_str(ebs.get(bkey)) and ebs.get(bkey) != runs_m.get(ukey):
                            errs.append(f"evidence_binding_summary_run_id_mismatch:{bkey}")
                    for bkey, ukey in (
                        ("t0_snapshot_id", "t0"),
                        ("control_snapshot_id", "c1"),
                        ("treatment_snapshot_id", "d1"),
                    ):
                        if ebs.get(bkey) is not None and ebs.get(bkey) != snaps_m.get(ukey):
                            errs.append(f"evidence_binding_summary_snapshot_mismatch:{bkey}")
                    if isinstance(timing, Mapping) and _is_nonempty_str(ebs.get("timing_policy_id")):
                        if timing.get("policy_schema_version") == 2 and ebs.get("timing_policy_id") != timing.get("policy_id"):
                            errs.append("evidence_binding_summary_policy_id_mismatch")
                    for bkey, ukey in (
                        ("expected_replicate_id", "replicate_id"),
                        ("expected_evidence_bundle_id", "evidence_bundle_id"),
                    ):
                        if ebs.get(bkey) is not None and ebs.get(bkey) != unit.get(ukey):
                            errs.append(f"evidence_binding_summary_unit_mismatch:{ukey}")
                if record.get("evidence_binding_valid") is not True and (
                    ev_v and attr and st_el and record.get("overall_status") == "valid_comparable"
                ):
                    errs.append("evidence_binding_summary_without_valid_flag")
        if contam and ev_v:
            errs.append("evidence_valid_contradicts_contamination")
        if contam and "negative_control_contaminated" not in inv_reasons:
            errs.append("contamination_missing_invalidation_reason")
        if len(struct_errs) > 0 and ev_v:
            errs.append("evidence_valid_contradicts_structural_errors")
        if (not (ev_v and ct_v)) != (len(inv_reasons) > 0):
            errs.append("invalidation_reasons_contradict_validity_flags")
        if attr is not (ev_v and ct_v and tr_a):
            errs.append("pair_valid_for_attribution_contradiction")

        if isinstance(del_out, str) and del_out in VALID_DELETE_OUTCOMES:
            exp_overall = _expected_overall_status(
                contaminated=contam,
                evidence_valid=ev_v,
                control_valid=ct_v,
                delete_outcome=del_out,
                incomplete_stores=incomp,
                timing_matched=tm,
            )
            if record.get("overall_status") != exp_overall:
                errs.append("overall_status_contradicts_underlying_fields")

            exp_stat = bool(
                attr
                and len(incomp) == 0
                and tm is True
                and d1_snap_valid
                and exp_overall == "valid_comparable"
            )
            if st_el is not exp_stat:
                errs.append("statistically_eligible_contradicts_underlying_fields")

        if st_el is True:
            cc = record.get("cache_comparison")
            if not isinstance(cc, Mapping):
                errs.append("statistically_eligible_missing_cache_comparison")
            else:
                if any(cc.get(k) != "clean" for k in ("t0_status", "c1_status", "d1_status")):
                    errs.append("statistically_eligible_contradicts_cache_status")
                if cc.get("c1_matches_t0_files") is not True or cc.get("d1_matches_t0_files") is not True:
                    errs.append("statistically_eligible_contradicts_cache_files_match")
                if "c1_matches_t0_symlinks" in cc and cc.get("c1_matches_t0_symlinks") is not True:
                    errs.append("statistically_eligible_contradicts_cache_symlinks_match")
                if "d1_matches_t0_symlinks" in cc and cc.get("d1_matches_t0_symlinks") is not True:
                    errs.append("statistically_eligible_contradicts_cache_symlinks_match")
                for rk in ("t0_marker_reconciliation", "c1_marker_reconciliation", "d1_marker_reconciliation"):
                    if rk in cc and cc.get(rk) is not None and cc.get(rk) not in ELIGIBLE_MARKER_RECONCILIATIONS:
                        errs.append(f"statistically_eligible_contradicts_marker_reconciliation:{rk}")

    # Hypothesis outcome consistency checks.
    hyps = record.get("hypotheses")
    if not isinstance(hyps, Mapping):
        errs.append("malformed_hypotheses_mapping")
    else:
        if not EXPECTED_HYPOTHESIS_KEYS <= set(hyps.keys()):
            errs.append("hypotheses_missing_required_keys")
        attr_flag = record.get("pair_valid_for_attribution")
        for hk in EXPECTED_HYPOTHESIS_KEYS:
            hv = hyps.get(hk)
            if not isinstance(hv, Mapping) or not _is_nonempty_str(hv.get("outcome")):
                errs.append(f"hypothesis_entry_malformed:{hk}")
                continue
            if attr_flag is False and hv["outcome"] in ("supported", "contradicted"):
                errs.append(f"hypothesis_claims_attribution_when_invalid:{hk}")
        h1_e = hyps.get("H1_logical_db_removal")
        h4_e = hyps.get("H4_sqlite_physical_traces")
        if (
            isinstance(h1_e, Mapping)
            and isinstance(h4_e, Mapping)
            and h1_e.get("outcome") != "supported"
            and h4_e.get("outcome") in ("supported", "contradicted")
        ):
            errs.append("h4_evaluated_without_supported_h1")
        h5_e = hyps.get("H5_retained_preservation")
        if isinstance(h5_e, Mapping) and h5_e.get("over_deletion_status") == "confirmed_over_deletion":
            if h5_e.get("outcome") != "contradicted" or h5_e.get("confirmation_blocked_reasons") != []:
                errs.append("confirmed_over_deletion_contradicts_h5")

    return len(errs) == 0, errs
