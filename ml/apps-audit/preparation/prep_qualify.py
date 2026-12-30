"""Offline baseline, clone, and matched-pair qualification orchestrator (ML1 P05F2A v2).

Python 3.11 standard library only. Directly reuses the published F1 preservation helpers
(`preservation/manifest.py` and `preservation/compare.py`) without duplicating validation
or comparison logic.

Enforces:
- Strict plan and argument type checks before dereferencing nested attributes.
- Internally consistent validation of supplied F1 archive-validation and roundtrip reports
  (never trusts isolated summary booleans when nested/digest/issue fields contradict them).
- Explicit `ObservationProvenance` envelopes binding baseline_m0, baseline_m0_after,
  control_m0, and treatment_m0 to distinct evidence IDs/origins and intended resources
  (legitimately identical content hashes pass; reused/swapped/baseline-substituted evidence fails).
- Mandatory baseline secret SHA-256 parity (`require_baseline_secret_match=True`).
- Strict sequential Option A Lean storage-history validation.

Always sets:
- `execution_authorized: false`
- `commands_executed: []`
- `archive_implies_full_volume_equivalence: false`
- `physical_resource_independence_verified: false`
- `application_equivalence_established: false`
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import compose_verify as cv
import prep_model as pm
import storage_gate as sg

_SUMMARY_INT_KEYS = (
    "files",
    "dirs",
    "symlinks",
    "total_file_bytes",
    "unsupported",
    "unreadable",
    "changed_during_inventory",
    "issue_count",
)
_VALID_ARCHIVE_STATUSES = frozenset({"valid", "invalid_archive", "unsupported_condition", "incomplete_verification"})
_VALID_ROOT_EQUIV = frozenset({
    "verified_equal",
    "verified_different",
    "unsupported",
    "contradictory",
    "unavailable_or_unverified",
})
_ROUNDTRIP_REQUIRED_KEYS = (
    "command",
    "archive_format",
    "archive_mtime_precision",
    "archive_sha256",
    "archive_bytes",
    "source_unchanged",
    "source_immutability_reasons",
    "source_entries_sha256_before",
    "source_entries_sha256_after",
    "source_root_metadata_sha256_before",
    "source_root_metadata_sha256_after",
    "restored_entries_sha256",
    "restored_root_metadata_sha256",
    "archive_content_equal",
    "root_equivalence",
    "snapshot_comparison_full_volume_eligible",
    "full_volume_equivalence_eligible",
    "operation_ineligible_reasons",
    "comparison",
)


def _validate_manifest_safe(
    raw_doc: Any,
    label: str,
    mf: Any,
) -> tuple[dict[str, Any] | None, list[pm.PrepFinding]]:
    if raw_doc is None:
        return None, [pm.PrepFinding(pm.STATUS_INSUFFICIENT_EVIDENCE, f"{label}_manifest_missing", f"{label} manifest is required", label)]
    if not isinstance(raw_doc, Mapping):
        return None, [pm.PrepFinding(pm.STATUS_INSUFFICIENT_EVIDENCE, f"{label}_manifest_invalid", f"{label} manifest must be a mapping", label)]
    try:
        doc = mf.validate_manifest_document(dict(raw_doc))
    except mf.PreservationError as exc:
        st = pm.STATUS_UNSUPPORTED_ENV if exc.code == "manifest_schema_unsupported" else pm.STATUS_INSUFFICIENT_EVIDENCE
        return None, [pm.PrepFinding(st, f"{label}_{exc.code}", f"{label} manifest failed validation", label)]
    if doc["source_kind"] != "filesystem":
        return None, [pm.PrepFinding(pm.STATUS_INSUFFICIENT_EVIDENCE, f"{label}_not_filesystem_manifest", f"{label} must be a filesystem manifest (not archive-only)", label)]
    if doc["manifest_mode"] != mf.MANIFEST_MODE_OPERATIONAL or doc["paths_redacted"]:
        return None, [pm.PrepFinding(pm.STATUS_INSUFFICIENT_EVIDENCE, f"{label}_not_operational_manifest", f"{label} must be an operational (unredacted) manifest", label)]
    if not doc["complete"]:
        return None, [pm.PrepFinding(pm.STATUS_INSUFFICIENT_EVIDENCE, f"{label}_manifest_incomplete", f"{label} manifest is incomplete", label)]
    return doc, []


def _validate_archive_validation_report(
    archive_validation: Any,
    expected_archive: pm.ArchiveRef,
    m0_doc: Mapping[str, Any] | None,
    mf: Any,
) -> tuple[bool, list[pm.PrepFinding]]:
    """Validate F1 archive.validate_archive report strictly without trusting summary booleans alone."""
    findings: list[pm.PrepFinding] = []
    if archive_validation is None:
        return False, [pm.PrepFinding(pm.STATUS_INSUFFICIENT_EVIDENCE, "archive_validation_missing", "archive validation report is required", "archive")]
    if not isinstance(archive_validation, Mapping):
        return False, [pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, "archive_report_malformed", "archive validation report must be a mapping", "archive")]

    req = ("status", "valid", "archive_sha256", "archive_bytes", "archive_format", "summary", "issues", "entries_sha256")
    if any(k not in archive_validation for k in req):
        return False, [pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, "archive_report_missing_fields", "archive validation report is missing required F1 fields", "archive")]

    raw_status = archive_validation["status"]
    raw_valid = archive_validation["valid"]
    raw_sha = archive_validation["archive_sha256"]
    raw_bytes = archive_validation["archive_bytes"]
    raw_fmt = archive_validation["archive_format"]
    raw_summary = archive_validation["summary"]
    raw_issues = archive_validation["issues"]
    raw_entries = archive_validation["entries_sha256"]

    if not isinstance(raw_valid, bool) or raw_status not in _VALID_ARCHIVE_STATUSES:
        return False, [pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, "archive_report_malformed", "archive status/valid fields are invalid", "archive")]
    if raw_valid is True and raw_status != "valid":
        findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, "archive_report_contradictory", "valid=true contradicts non-valid archive status", "archive"))
    if raw_valid is False and raw_status == "valid":
        findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, "archive_report_contradictory", "valid=false contradicts status=valid", "archive"))

    if not raw_valid or raw_status != "valid":
        st = (
            pm.STATUS_UNSUPPORTED_ENV if raw_status == "unsupported_condition"
            else pm.STATUS_INSUFFICIENT_EVIDENCE if raw_status == "incomplete_verification"
            else pm.STATUS_BASELINE_MISMATCH
        )
        findings.append(pm.PrepFinding(st, "archive_validation_failed", "baseline archive did not pass defensive validation", "archive"))

    if not pm.is_strict_int(raw_bytes) or raw_bytes <= 0:
        findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, "archive_bytes_invalid", "archive_bytes must be a positive integer", "archive"))

    if not isinstance(raw_issues, list):
        findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, "archive_issues_malformed", "archive issues field must be a list", "archive"))
    elif raw_valid and len(raw_issues) > 0:
        findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, "archive_issues_nonempty_on_valid", "valid archive report cannot carry non-empty issues", "archive"))

    if not isinstance(raw_summary, Mapping) or any(not pm.is_strict_int(raw_summary.get(k)) or raw_summary[k] < 0 for k in _SUMMARY_INT_KEYS):
        findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, "archive_summary_malformed", "archive summary counts must be non-negative integers", "archive"))
    elif raw_valid:
        if (
            raw_summary["unsupported"] != 0
            or raw_summary["unreadable"] != 0
            or raw_summary["changed_during_inventory"] != 0
            or raw_summary["issue_count"] != 0
        ):
            findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, "archive_summary_contradicts_valid", "valid archive summary contains error/issue counts", "archive"))
        if isinstance(raw_issues, list) and raw_summary["issue_count"] != len(raw_issues):
            findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, "archive_issue_count_mismatch", "archive summary issue_count disagrees with issues list length", "archive"))

    if not pm.is_hex64(raw_sha) or raw_sha != expected_archive.archive_sha256:
        findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, "archive_sha256_mismatch", "archive SHA-256 does not match expected baseline archive", "archive"))
    if raw_fmt not in ("pax", "ustar") or raw_fmt != expected_archive.archive_format:
        findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, "archive_format_mismatch", "archive format does not match expected ArchiveRef", "archive"))
    if not pm.is_hex64(raw_entries):
        findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, "archive_entries_hash_invalid", "archive entries_sha256 must be lowercase 64-hex", "archive"))
    elif m0_doc is not None and raw_entries != m0_doc["entries_sha256"]:
        findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, "archive_entries_hash_mismatch", "archive entries_sha256 does not match baseline M0", "archive"))

    # If nested archive_manifest is included, validate it via F1 and check cross-field parity.
    raw_arch_man = archive_validation.get("archive_manifest")
    if raw_arch_man is not None:
        if not isinstance(raw_arch_man, Mapping):
            findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, "archive_manifest_malformed", "nested archive_manifest must be a mapping", "archive"))
        else:
            try:
                am_doc = mf.validate_manifest_document(dict(raw_arch_man))
            except mf.PreservationError:
                findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, "archive_manifest_invalid", "nested archive_manifest failed F1 validation", "archive"))
            else:
                if (
                    am_doc["source_kind"] != "archive"
                    or not am_doc["complete"]
                    or am_doc["archive_format"] != raw_fmt
                    or am_doc["entries_sha256"] != raw_entries
                    or am_doc["summary"] != raw_summary
                ):
                    findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, "archive_manifest_contradicts_report", "nested archive_manifest contradicts top-level archive validation report", "archive"))

    return len(findings) == 0, findings


def _validate_roundtrip_report(
    raw: Any,
    role: str,
    archive_ref: pm.ArchiveRef,
    m0_doc: Mapping[str, Any] | None,
    b_doc: Mapping[str, Any] | None,
) -> tuple[bool | None, list[pm.PrepFinding]]:
    """Validate optional F1 preserve_cli roundtrip report with strict cross-field consistency.

    Returns `(None, [])` ONLY when the optional report is genuinely absent (`raw is None`).
    Any supplied malformed or contradictory report fails closed.
    """
    if raw is None:
        return None, []
    if not isinstance(raw, Mapping):
        return False, [pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, f"{role}_roundtrip_invalid", "supplied roundtrip report must be a mapping", role)]
    if any(k not in raw for k in _ROUNDTRIP_REQUIRED_KEYS):
        return False, [pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, f"{role}_roundtrip_missing_fields", "supplied roundtrip report is missing required F1 fields", role)]

    findings: list[pm.PrepFinding] = []
    if raw["command"] != "roundtrip":
        findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, f"{role}_roundtrip_invalid_command", "roundtrip report command must equal 'roundtrip'", role))
    if raw["archive_format"] != archive_ref.archive_format:
        findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, f"{role}_roundtrip_format_mismatch", "roundtrip archive_format does not match shared ArchiveRef", role))
    expected_prec = "s" if archive_ref.archive_format == "ustar" else "ns"
    if raw["archive_mtime_precision"] != expected_prec:
        findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, f"{role}_roundtrip_precision_mismatch", "roundtrip archive_mtime_precision disagrees with archive_format", role))
    if raw["archive_sha256"] != archive_ref.archive_sha256:
        findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, f"{role}_roundtrip_archive_mismatch", "roundtrip archive_sha256 does not match shared ArchiveRef", role))
    if not pm.is_strict_int(raw["archive_bytes"]) or raw["archive_bytes"] <= 0:
        findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, f"{role}_roundtrip_bytes_invalid", "roundtrip archive_bytes must be a positive integer", role))

    # Strict booleans and reason lists.
    for bkey in ("source_unchanged", "archive_content_equal", "snapshot_comparison_full_volume_eligible", "full_volume_equivalence_eligible"):
        if not isinstance(raw[bkey], bool):
            findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, f"{role}_roundtrip_invalid_type", f"roundtrip {bkey} must be a strict boolean", role))
    for lkey in ("source_immutability_reasons", "operation_ineligible_reasons"):
        if not isinstance(raw[lkey], list) or not all(isinstance(x, str) for x in raw[lkey]):
            findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, f"{role}_roundtrip_invalid_reasons", f"roundtrip {lkey} must be a list of strings", role))

    # Source immutability internal consistency.
    src_e_before = raw["source_entries_sha256_before"]
    src_e_after = raw["source_entries_sha256_after"]
    src_r_before = raw["source_root_metadata_sha256_before"]
    src_r_after = raw["source_root_metadata_sha256_after"]
    rst_e = raw["restored_entries_sha256"]
    rst_r = raw["restored_root_metadata_sha256"]
    all_digests_ok = all(pm.is_hex64(x) for x in (src_e_before, src_e_after, src_r_before, src_r_after, rst_e, rst_r))
    if not all_digests_ok:
        findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, f"{role}_roundtrip_digest_invalid", "roundtrip manifest digests must be lowercase 64-hex", role))

    if raw["source_unchanged"] is not True:
        findings.append(pm.PrepFinding(pm.STATUS_SOURCE_IMMUTABILITY_FAILURE, f"{role}_roundtrip_source_changed", "F1 roundtrip report shows source_unchanged is not true", role))
    elif (
        (isinstance(raw["source_immutability_reasons"], list) and len(raw["source_immutability_reasons"]) > 0)
        or src_e_before != src_e_after
        or src_r_before != src_r_after
    ):
        findings.append(pm.PrepFinding(pm.STATUS_SOURCE_IMMUTABILITY_FAILURE, f"{role}_roundtrip_source_contradiction", "roundtrip source_unchanged=true contradicts digests or reasons", role))

    # Cross-check against actual M0 and branch manifests.
    if m0_doc is not None and all_digests_ok:
        if src_e_before != m0_doc["entries_sha256"] or src_r_before != m0_doc["root_metadata_sha256"]:
            findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, f"{role}_roundtrip_source_manifest_mismatch", "roundtrip source hashes do not match baseline M0", role))
    if b_doc is not None and all_digests_ok:
        if rst_e != b_doc["entries_sha256"] or rst_r != b_doc["root_metadata_sha256"]:
            findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, f"{role}_roundtrip_restored_manifest_mismatch", "roundtrip restored hashes do not match branch manifest", role))

    # Operation eligibility & root/content consistency.
    if raw["root_equivalence"] not in _VALID_ROOT_EQUIV or raw["root_equivalence"] != "verified_equal":
        findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, f"{role}_roundtrip_root_not_equal", "roundtrip root_equivalence is not verified_equal", role))
    if raw["archive_content_equal"] is not True:
        findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, f"{role}_roundtrip_content_not_equal", "roundtrip archive_content_equal is not true", role))
    if raw["snapshot_comparison_full_volume_eligible"] is not True or raw["full_volume_equivalence_eligible"] is not True:
        findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, f"{role}_roundtrip_not_eligible", "F1 roundtrip report is not full_volume_equivalence_eligible", role))
    if isinstance(raw["operation_ineligible_reasons"], list) and len(raw["operation_ineligible_reasons"]) > 0:
        findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, f"{role}_roundtrip_ineligible_reasons_present", "roundtrip report contains operation_ineligible_reasons", role))

    # Nested comparison consistency.
    comp = raw["comparison"]
    if not isinstance(comp, Mapping):
        findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, f"{role}_roundtrip_comparison_missing", "roundtrip nested comparison must be a mapping", role))
    else:
        checked = comp.get("checked")
        if (
            comp.get("format") != "ml1-preservation-comparison"
            or comp.get("schema_version") != 2
            or comp.get("application_equivalence_established") is not False
            or comp.get("archive_content_equal") != raw["archive_content_equal"]
            or comp.get("mandatory_equal") != raw["archive_content_equal"]
            or comp.get("root_equivalence") != raw["root_equivalence"]
            or comp.get("full_volume_equivalence_eligible") != raw["snapshot_comparison_full_volume_eligible"]
            or comp.get("classification") not in ("verified_equal", "informational_metadata_difference")
            or not isinstance(checked, Mapping)
            or checked.get("left_entries_sha256") != src_e_before
            or checked.get("right_entries_sha256") != rst_e
            or checked.get("left_root_metadata_sha256") != src_r_before
            or checked.get("right_root_metadata_sha256") != rst_r
        ):
            findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, f"{role}_roundtrip_comparison_contradiction", "roundtrip nested comparison contradicts top-level fields or digests", role))

    return len(findings) == 0, findings


def _evaluate_branch(
    role: str,
    branch_manifest_raw: Any,
    branch_archive_sha256: Any,
    m0_doc: Mapping[str, Any] | None,
    archive_ref: pm.ArchiveRef,
    archive_valid: bool,
    source_immutability_ok: bool,
    provenance_ok: bool,
    roundtrip_report: Any,
    mf: Any,
    cmp: Any,
) -> dict[str, Any]:
    findings: list[pm.PrepFinding] = []
    b_doc, m_findings = _validate_manifest_safe(branch_manifest_raw, role, mf)
    findings.extend(m_findings)

    roundtrip_ok, rt_findings = _validate_roundtrip_report(roundtrip_report, role, archive_ref, m0_doc, b_doc)
    findings.extend(rt_findings)

    if branch_archive_sha256 is None:
        findings.append(pm.PrepFinding(pm.STATUS_INSUFFICIENT_EVIDENCE, f"{role}_archive_provenance_missing", "branch archive SHA-256 provenance is required", role))
    elif branch_archive_sha256 != archive_ref.archive_sha256:
        findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, f"{role}_archive_provenance_mismatch", "branch manifest provenance does not match shared archive SHA-256", role))

    interior_equal = False
    root_equiv = cmp.ROOT_EQUIV_UNVERIFIED
    own_verif = cmp.OWNERSHIP_UNVERIFIED
    root_mtime_status = "unavailable"
    comp_full_elig = False

    if m0_doc is not None and b_doc is not None:
        arch_prec = "s" if archive_ref.archive_format == "ustar" else "ns"
        try:
            comparison = cmp.compare_manifests(
                m0_doc,
                b_doc,
                redact_paths=True,
                left_label="baseline_m0",
                right_label=f"{role}_m0",
                archive_mtime_precision=arch_prec,
            )
        except mf.PreservationError as exc:
            findings.append(pm.PrepFinding(pm.STATUS_MANUAL_INTERVENTION, f"{role}_comparison_error", f"manifest comparison failed ({exc.code})", role))
        else:
            interior_equal = bool(comparison["archive_content_equal"])
            root_equiv = str(comparison["root_equivalence"])
            own_verif = str(comparison["ownership_verification"])
            root_mtime_status = str(comparison["root_mtime_status"])
            comp_full_elig = bool(comparison["full_volume_equivalence_eligible"])

            if own_verif == cmp.OWNERSHIP_CONTRADICTORY or root_equiv == cmp.ROOT_EQUIV_CONTRADICTORY:
                findings.append(pm.PrepFinding(pm.STATUS_MANUAL_INTERVENTION, f"{role}_ownership_contradictory", "ownership declaration contradicts numeric uid/gid", role))
            elif own_verif == cmp.OWNERSHIP_UNSUPPORTED or root_equiv == cmp.ROOT_EQUIV_UNSUPPORTED:
                findings.append(pm.PrepFinding(pm.STATUS_UNSUPPORTED_ENV, f"{role}_ownership_unsupported", "mandatory numeric ownership is unsupported", role))

            if not interior_equal:
                cls_name = str(comparison["classification"])
                if cls_name in (cmp.STATUS_CONFIRMED_DIFF, cmp.STATUS_PRECISION_LOSS, cmp.STATUS_INVALID_ARCHIVE):
                    findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, f"{role}_interior_{cls_name}", f"interior comparison failed: {cls_name}", role))
                elif cls_name == cmp.STATUS_UNSUPPORTED:
                    findings.append(pm.PrepFinding(pm.STATUS_UNSUPPORTED_ENV, f"{role}_interior_{cls_name}", f"interior comparison unsupported: {cls_name}", role))
                elif own_verif not in (cmp.OWNERSHIP_UNSUPPORTED, cmp.OWNERSHIP_CONTRADICTORY):
                    findings.append(pm.PrepFinding(pm.STATUS_INSUFFICIENT_EVIDENCE, f"{role}_interior_{cls_name}", f"interior comparison incomplete: {cls_name}", role))

            if root_equiv == cmp.ROOT_EQUIV_VERIFIED_DIFF:
                findings.append(pm.PrepFinding(pm.STATUS_BASELINE_MISMATCH, f"{role}_root_metadata_mismatch", "branch root mode or numeric uid/gid differs from baseline", role))
            elif root_equiv == cmp.ROOT_EQUIV_UNVERIFIED:
                findings.append(pm.PrepFinding(pm.STATUS_INSUFFICIENT_EVIDENCE, f"{role}_root_metadata_unverified", "branch root equivalence could not be verified", role))

    branch_eligible = bool(
        not findings
        and archive_valid
        and source_immutability_ok
        and provenance_ok
        and b_doc is not None
        and comp_full_elig
        and (roundtrip_ok is not False)
    )
    st = pm.worst_status([f.status for f in findings])
    return {
        "role": role,
        "status": st,
        "branch_eligible": branch_eligible,
        "interior_content_equal": interior_equal,
        "root_equivalence": root_equiv,
        "root_mtime_status": root_mtime_status,
        "ownership_verification": own_verif,
        "provenance_ok": provenance_ok,
        "comparison_full_volume_eligible": comp_full_elig,
        "roundtrip_ok": roundtrip_ok,
        "application_equivalence_established": False,
        "branch_entries_sha256": b_doc["entries_sha256"] if b_doc is not None else None,
        "branch_root_metadata_sha256": b_doc["root_metadata_sha256"] if b_doc is not None else None,
        "findings": [f.to_dict() for f in findings],
        "reasons": sorted({f.code for f in findings}),
    }


def _malformed_plan_response(id_report: dict[str, Any]) -> dict[str, Any]:
    st = id_report["status"]
    return {
        "format": pm.PREP_FORMAT,
        "schema_version": pm.PREP_SCHEMA_VERSION,
        "section": "matched_pair_preparation",
        "status": st,
        "exit_code": pm.exit_code_for_status(st),
        "execution_authorized": False,
        "commands_executed": [],
        "application_equivalence_established": False,
        "verdicts": {
            "identity_ok": False,
            "baseline_protected_read_only": False,
            "provenance_ok": False,
            "physical_resource_independence_verified": False,
            "archive_structural_valid": False,
            "archive_implies_full_volume_equivalence": False,
            "source_immutability_ok": False,
            "control_branch_eligible": False,
            "treatment_branch_eligible": False,
            "compose_pair_ok": False,
            "storage_gate_ok": False,
            "matched_pair_eligible": False,
        },
        "identity": id_report,
        "provenance": None,
        "control": None,
        "treatment": None,
        "compose": None,
        "storage": None,
        "findings": id_report["findings"],
        "reasons": id_report["reasons"],
    }


def evaluate_preparation(
    plan: Any,
    *,
    baseline_manifest: Any = None,
    baseline_manifest_after: Any = None,
    baseline_provenance: Any = None,
    baseline_after_provenance: Any = None,
    archive_validation: Any = None,
    control_manifest: Any = None,
    control_archive_sha256: Any = None,
    control_provenance: Any = None,
    control_roundtrip_report: Any = None,
    treatment_manifest: Any = None,
    treatment_archive_sha256: Any = None,
    treatment_provenance: Any = None,
    treatment_roundtrip_report: Any = None,
    control_compose_config: Any = None,
    treatment_compose_config: Any = None,
    expected_baseline_secret_sha256: str | None = None,
    measured_free_gib: Any = None,
    storage_stage_id: Any = "t0_archive_export",
    completed_storage_stages: Any = (),
    unverified_reclaimed_docker_gib: Any = 0.0,
    compose_cli_json_defaults: bool = False,
) -> dict[str, Any]:
    """Run complete offline F2A qualification across identity, provenance, archive, clones, Compose, and storage."""
    # 1. Identity & plan structural guard (never dereference malformed plan objects).
    id_report = pm.validate_pair_identity(plan)
    struct_ok, _ = pm.has_valid_plan_structure(plan)
    if not struct_ok:
        return _malformed_plan_response(id_report)

    mf, cmp = pm.import_preservation()
    all_findings: list[pm.PrepFinding] = []
    all_statuses = [id_report["status"]]
    all_reasons = set(id_report["reasons"])

    # 2. Baseline M0 & post-export M0_after immutability check.
    m0_doc, m0_findings = _validate_manifest_safe(baseline_manifest, "baseline_m0", mf)
    m0_after_doc, m0a_findings = _validate_manifest_safe(baseline_manifest_after, "baseline_m0_after", mf)
    all_findings.extend(m0_findings)
    all_findings.extend(m0a_findings)

    source_immutability_ok = False
    if m0_doc is not None and m0_after_doc is not None:
        imm_cmp = cmp.compare_manifests(m0_doc, m0_after_doc, redact_paths=True, left_label="m0", right_label="m0_after")
        entries_same = (m0_doc["entries_sha256"] == m0_after_doc["entries_sha256"])
        root_same = (m0_doc["root_metadata_sha256"] == m0_after_doc["root_metadata_sha256"])
        if (
            entries_same
            and root_same
            and imm_cmp["archive_content_equal"]
            and imm_cmp["root_equivalence"] == cmp.ROOT_EQUIV_VERIFIED_EQUAL
        ):
            source_immutability_ok = True
        else:
            if not entries_same or imm_cmp["classification"] in (cmp.STATUS_CONFIRMED_DIFF, cmp.STATUS_PRECISION_LOSS):
                all_findings.append(pm.PrepFinding(pm.STATUS_SOURCE_IMMUTABILITY_FAILURE, "source_entries_mutated", "baseline M0_after interior entries differ from M0", "baseline"))
            elif imm_cmp["ownership_verification"] == cmp.OWNERSHIP_CONTRADICTORY:
                all_findings.append(pm.PrepFinding(pm.STATUS_MANUAL_INTERVENTION, "source_ownership_contradictory", "baseline interior ownership declaration contradicts numeric uid/gid", "baseline"))
            elif imm_cmp["ownership_verification"] == cmp.OWNERSHIP_UNSUPPORTED:
                all_findings.append(pm.PrepFinding(pm.STATUS_UNSUPPORTED_ENV, "source_ownership_unsupported", "baseline interior numeric ownership verification is unsupported", "baseline"))
            elif not imm_cmp["archive_content_equal"]:
                all_findings.append(pm.PrepFinding(pm.STATUS_INSUFFICIENT_EVIDENCE, "source_immutability_incomplete", "baseline interior immutability comparison did not complete cleanly", "baseline"))

            if not root_same or imm_cmp["root_equivalence"] == cmp.ROOT_EQUIV_VERIFIED_DIFF:
                all_findings.append(pm.PrepFinding(pm.STATUS_SOURCE_IMMUTABILITY_FAILURE, "source_root_mutated", "baseline M0_after root metadata differs from M0", "baseline"))
            elif imm_cmp["root_equivalence"] == cmp.ROOT_EQUIV_UNSUPPORTED:
                all_findings.append(pm.PrepFinding(pm.STATUS_UNSUPPORTED_ENV, "source_root_ownership_unsupported", "baseline root ownership verification is unsupported", "baseline"))
            elif imm_cmp["root_equivalence"] == cmp.ROOT_EQUIV_CONTRADICTORY:
                all_findings.append(pm.PrepFinding(pm.STATUS_MANUAL_INTERVENTION, "source_root_ownership_contradictory", "baseline root ownership declaration contradicts numeric uid/gid", "baseline"))
            elif imm_cmp["root_equivalence"] == cmp.ROOT_EQUIV_UNVERIFIED:
                all_findings.append(pm.PrepFinding(pm.STATUS_INSUFFICIENT_EVIDENCE, "source_root_unverified", "baseline root equivalence could not be verified", "baseline"))

    # 3. Archive structural validity & strict cross-field consistency.
    archive_valid, arch_findings = _validate_archive_validation_report(archive_validation, plan.archive, m0_doc, mf)
    all_findings.extend(arch_findings)

    # 4. Pre-validate branch manifests minimally for provenance hash matching.
    c_doc_pre, _ = _validate_manifest_safe(control_manifest, "control", mf)
    d_doc_pre, _ = _validate_manifest_safe(treatment_manifest, "treatment", mf)

    # Explicit independent observation provenance across all 4 manifest slots.
    prov_ok, prov_stage_ok, prov_findings = pm.validate_observation_provenance_set(
        plan,
        {
            "baseline_m0": baseline_provenance,
            "baseline_m0_after": baseline_after_provenance,
            "control_m0": control_provenance,
            "treatment_m0": treatment_provenance,
        },
        {
            "baseline_m0": m0_doc,
            "baseline_m0_after": m0_after_doc,
            "control_m0": c_doc_pre,
            "treatment_m0": d_doc_pre,
        },
    )
    all_findings.extend(prov_findings)

    # 5. Control and treatment clone verification (independently evaluated against M0).
    c_eval = _evaluate_branch(
        "control", control_manifest, control_archive_sha256, m0_doc, plan.archive,
        archive_valid, source_immutability_ok, prov_stage_ok["control_m0"], control_roundtrip_report, mf, cmp,
    )
    d_eval = _evaluate_branch(
        "treatment", treatment_manifest, treatment_archive_sha256, m0_doc, plan.archive,
        archive_valid, source_immutability_ok, prov_stage_ok["treatment_m0"], treatment_roundtrip_report, mf, cmp,
    )
    all_statuses.extend([c_eval["status"], d_eval["status"]])
    all_reasons.update(c_eval["reasons"])
    all_reasons.update(d_eval["reasons"])

    c_present = control_manifest is not None
    d_present = treatment_manifest is not None
    partial_prep = (c_present != d_present) or (c_eval["branch_eligible"] != d_eval["branch_eligible"])
    if partial_prep:
        all_findings.append(pm.PrepFinding(pm.STATUS_PARTIAL_PREPARATION, "partial_branch_preparation", "only one experimental branch is present or eligible", "pair"))

    # 6. Offline Compose configuration verification (baseline secret parity mandatory here).
    compose_report: dict[str, Any] | None = None
    compose_ok = False
    if control_compose_config is None or treatment_compose_config is None:
        all_findings.append(pm.PrepFinding(pm.STATUS_INSUFFICIENT_EVIDENCE, "compose_config_missing", "both control and treatment Compose configs are required", "compose"))
    else:
        compose_report = cv.verify_pair_compose_configs(
            plan,
            control_compose_config,
            treatment_compose_config,
            expected_baseline_secret_sha256=expected_baseline_secret_sha256,
            require_baseline_secret_match=True,
            compose_cli_json_defaults=compose_cli_json_defaults,
        )
        compose_ok = bool(compose_report["compose_pair_ok"])
        all_statuses.append(compose_report["status"])
        all_reasons.update(compose_report["reasons"])

    # 7. Storage feasibility & strict sequential stage-history gate.
    storage_report: dict[str, Any] | None = None
    storage_ok = False
    if measured_free_gib is None:
        all_findings.append(pm.PrepFinding(pm.STATUS_INSUFFICIENT_EVIDENCE, "storage_reading_missing", "host free-space reading is required for preparation gating", "storage"))
    else:
        storage_report = sg.evaluate_storage_gate(
            measured_free_gib,
            stage_id=storage_stage_id,
            completed_stages=completed_storage_stages,
            unverified_reclaimed_docker_gib=unverified_reclaimed_docker_gib,
        )
        storage_ok = bool(storage_report["storage_gate_ok"])
        all_statuses.append(storage_report["status"])
        all_reasons.update(storage_report["reasons"])

    all_statuses.extend([f.status for f in all_findings])
    all_reasons.update(f.code for f in all_findings)
    final_status = pm.worst_status(all_statuses)

    matched_pair_eligible = bool(
        id_report["identity_ok"]
        and prov_ok
        and source_immutability_ok
        and archive_valid
        and c_eval["branch_eligible"]
        and d_eval["branch_eligible"]
        and compose_ok
        and storage_ok
        and final_status == pm.STATUS_READY
    )
    return {
        "format": pm.PREP_FORMAT,
        "schema_version": pm.PREP_SCHEMA_VERSION,
        "section": "matched_pair_preparation",
        "status": final_status,
        "exit_code": pm.exit_code_for_status(final_status),
        "execution_authorized": False,
        "commands_executed": [],
        "application_equivalence_established": False,
        "verdicts": {
            "identity_ok": id_report["identity_ok"],
            "baseline_protected_read_only": id_report["baseline_protected_read_only"],
            "provenance_ok": prov_ok,
            "physical_resource_independence_verified": False,
            "archive_structural_valid": archive_valid,
            "archive_implies_full_volume_equivalence": False,
            "source_immutability_ok": source_immutability_ok,
            "control_branch_eligible": c_eval["branch_eligible"],
            "treatment_branch_eligible": d_eval["branch_eligible"],
            "compose_pair_ok": compose_ok,
            "storage_gate_ok": storage_ok,
            "matched_pair_eligible": matched_pair_eligible,
        },
        "identity": id_report,
        "provenance": {
            "provenance_ok": prov_ok,
            "physical_resource_independence_verified": False,
            "stages": prov_stage_ok,
        },
        "control": c_eval,
        "treatment": d_eval,
        "compose": compose_report,
        "storage": storage_report,
        "findings": [f.to_dict() for f in all_findings],
        "reasons": sorted(all_reasons),
    }


def _is_finite_non_neg(value: Any) -> bool:
    import math
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value)) and float(value) >= 0.0


def validate_preparation_report(
    prep_report: Any,
    *,
    expected_pair_id: str | None = None,
) -> tuple[bool, list[str]]:
    """Shared strict validator for `ml1-p05f2a-preparation` v2 reports before downstream use.

    Refuses missing, malformed, unsupported, or internally contradictory nested evidence even
    when top-level `status == ready_for_next_preparation_stage` or `matched_pair_eligible == True`.
    """
    errs: list[str] = []
    if not isinstance(prep_report, Mapping):
        return False, ["prep_report_missing_or_invalid"]

    # Top-level contract & safety boundary checks.
    if prep_report.get("format") != pm.PREP_FORMAT or prep_report.get("schema_version") != pm.PREP_SCHEMA_VERSION:
        errs.append("prep_report_unsupported_schema")
    if prep_report.get("section") != "matched_pair_preparation":
        errs.append("prep_report_invalid_section")
    top_status = prep_report.get("status")
    top_exit = prep_report.get("exit_code")
    if top_status != pm.STATUS_READY:
        errs.append("prep_report_status_not_ready")
    if not pm.is_strict_int(top_exit) or top_exit != pm.exit_code_for_status(top_status) or top_exit != 0:
        errs.append("prep_report_exit_code_inconsistent")
    if prep_report.get("execution_authorized") is not False:
        errs.append("prep_report_execution_flag_invalid")
    if prep_report.get("commands_executed") != [] or not isinstance(prep_report.get("commands_executed"), list):
        errs.append("prep_report_commands_executed_invalid")
    if prep_report.get("application_equivalence_established") is not False:
        errs.append("prep_report_app_equivalence_flag_invalid")
    if not isinstance(prep_report.get("findings"), list) or len(prep_report["findings"]) > 0:
        errs.append("prep_report_findings_nonempty_or_invalid")
    if not isinstance(prep_report.get("reasons"), list) or len(prep_report["reasons"]) > 0:
        errs.append("prep_report_reasons_nonempty_or_invalid")

    # Top-level verdicts.
    verdicts = prep_report.get("verdicts")
    req_true = (
        "identity_ok",
        "baseline_protected_read_only",
        "provenance_ok",
        "archive_structural_valid",
        "source_immutability_ok",
        "control_branch_eligible",
        "treatment_branch_eligible",
        "compose_pair_ok",
        "storage_gate_ok",
        "matched_pair_eligible",
    )
    req_false = (
        "physical_resource_independence_verified",
        "archive_implies_full_volume_equivalence",
    )
    if not isinstance(verdicts, Mapping):
        errs.append("prep_report_verdicts_missing_or_invalid")
        verdicts_map: Mapping[str, Any] = {}
    else:
        verdicts_map = verdicts
        for k in req_true:
            if verdicts_map.get(k) is not True:
                errs.append(f"prep_verdict_not_true:{k}")
        for k in req_false:
            if verdicts_map.get(k) is not False:
                errs.append(f"prep_verdict_not_false:{k}")

    # Identity report.
    id_blk = prep_report.get("identity")
    if not isinstance(id_blk, Mapping):
        errs.append("prep_identity_missing_or_invalid")
    else:
        if (
            id_blk.get("format") != pm.PREP_FORMAT
            or id_blk.get("schema_version") != pm.PREP_SCHEMA_VERSION
            or id_blk.get("section") != "identity"
            or id_blk.get("status") != pm.STATUS_READY
            or not pm.is_strict_int(id_blk.get("exit_code"))
            or id_blk.get("exit_code") != 0
            or id_blk.get("identity_ok") is not True
            or id_blk.get("baseline_protected_read_only") is not True
            or id_blk.get("execution_authorized") is not False
            or not isinstance(id_blk.get("commands_executed"), list)
            or id_blk.get("commands_executed") != []
            or not isinstance(id_blk.get("findings"), list)
            or len(id_blk["findings"]) > 0
            or not isinstance(id_blk.get("reasons"), list)
            or len(id_blk["reasons"]) > 0
        ):
            errs.append("prep_identity_inconsistent_or_failed")
        pid = id_blk.get("pair_id")
        if not isinstance(pid, str) or not pid.strip():
            errs.append("prep_identity_pair_id_missing")
        elif expected_pair_id is not None and pid != expected_pair_id:
            errs.append("prep_report_pair_id_mismatch")
        if verdicts_map and id_blk.get("identity_ok") is not verdicts_map.get("identity_ok"):
            errs.append("prep_identity_verdict_contradiction")
        if verdicts_map and id_blk.get("baseline_protected_read_only") is not verdicts_map.get("baseline_protected_read_only"):
            errs.append("prep_baseline_protection_verdict_contradiction")

    # Provenance report.
    prov_blk = prep_report.get("provenance")
    if not isinstance(prov_blk, Mapping):
        errs.append("prep_provenance_missing_or_invalid")
    else:
        stages = prov_blk.get("stages")
        if (
            prov_blk.get("provenance_ok") is not True
            or prov_blk.get("physical_resource_independence_verified") is not False
            or not isinstance(stages, Mapping)
            or any(stages.get(s) is not True for s in pm.OBSERVATION_STAGES)
        ):
            errs.append("prep_provenance_inconsistent_or_failed")

    # Control and treatment branch reports (both required!).
    for role in ("control", "treatment"):
        b_blk = prep_report.get(role)
        v_key = f"{role}_branch_eligible"
        if not isinstance(b_blk, Mapping):
            errs.append(f"prep_{role}_missing_or_invalid")
            continue
        rt_ok = b_blk.get("roundtrip_ok")
        if (
            b_blk.get("role") != role
            or b_blk.get("status") != pm.STATUS_READY
            or b_blk.get("branch_eligible") is not True
            or b_blk.get("interior_content_equal") is not True
            or b_blk.get("root_equivalence") != "verified_equal"
            or b_blk.get("ownership_verification") != "verified_equal"
            or b_blk.get("provenance_ok") is not True
            or b_blk.get("comparison_full_volume_eligible") is not True
            or not (rt_ok is None or rt_ok is True)
            or b_blk.get("application_equivalence_established") is not False
            or not pm.is_hex64(b_blk.get("branch_entries_sha256"))
            or not pm.is_hex64(b_blk.get("branch_root_metadata_sha256"))
            or not isinstance(b_blk.get("findings"), list)
            or len(b_blk["findings"]) > 0
            or not isinstance(b_blk.get("reasons"), list)
            or len(b_blk["reasons"]) > 0
        ):
            errs.append(f"prep_{role}_inconsistent_or_failed")
        if verdicts_map and b_blk.get("branch_eligible") is not verdicts_map.get(v_key):
            errs.append(f"prep_{role}_verdict_contradiction")

    # Compose pair report & nested single-branch Compose checks.
    cmp_blk = prep_report.get("compose")
    if not isinstance(cmp_blk, Mapping):
        errs.append("prep_compose_missing_or_invalid")
    else:
        if (
            cmp_blk.get("format") != pm.PREP_FORMAT
            or cmp_blk.get("schema_version") != pm.PREP_SCHEMA_VERSION
            or cmp_blk.get("section") != "compose"
            or cmp_blk.get("status") != pm.STATUS_READY
            or not pm.is_strict_int(cmp_blk.get("exit_code"))
            or cmp_blk.get("exit_code") != 0
            or cmp_blk.get("compose_pair_ok") is not True
            or cmp_blk.get("diagnostic_only") is not False
            or cmp_blk.get("execution_authorized") is not False
            or not isinstance(cmp_blk.get("commands_executed"), list)
            or cmp_blk.get("commands_executed") != []
            or cmp_blk.get("secret_fingerprint_matches_between_branches") is not True
            or cmp_blk.get("secret_fingerprint_matches_baseline") is not True
            or not isinstance(cmp_blk.get("pair_findings"), list)
            or len(cmp_blk["pair_findings"]) > 0
            or not isinstance(cmp_blk.get("reasons"), list)
            or len(cmp_blk["reasons"]) > 0
        ):
            errs.append("prep_compose_inconsistent_or_failed")
        for role in ("control", "treatment"):
            cb = cmp_blk.get(role)
            if (
                not isinstance(cb, Mapping)
                or cb.get("status") != pm.STATUS_READY
                or cb.get("config_ok") is not True
                or cb.get("secret_present_and_strong") is not True
                or not isinstance(cb.get("findings"), list)
                or len(cb["findings"]) > 0
                or not isinstance(cb.get("reasons"), list)
                or len(cb["reasons"]) > 0
            ):
                errs.append(f"prep_compose_{role}_inconsistent_or_failed")

    # Storage gate report & nested budget consistency.
    stg_blk = prep_report.get("storage")
    if not isinstance(stg_blk, Mapping):
        errs.append("prep_storage_missing_or_invalid")
    else:
        mv = stg_blk.get("measured_values")
        pe = stg_blk.get("policy_estimates")
        stg_ok_shape = (
            stg_blk.get("format") == pm.PREP_FORMAT
            and stg_blk.get("schema_version") == pm.PREP_SCHEMA_VERSION
            and stg_blk.get("section") == "storage"
            and stg_blk.get("status") == pm.STATUS_READY
            and pm.is_strict_int(stg_blk.get("exit_code"))
            and stg_blk.get("exit_code") == 0
            and stg_blk.get("storage_gate_ok") is True
            and stg_blk.get("stage_history_valid") is True
            and stg_blk.get("readiness") in ("preferred", "minimum_borderline")
            and stg_blk.get("stage_id") in sg.STAGE_IDS
            and isinstance(stg_blk.get("completed_stages"), list)
            and isinstance(stg_blk.get("remaining_stages"), list)
            and stg_blk.get("execution_authorized") is False
            and isinstance(stg_blk.get("commands_executed"), list)
            and stg_blk.get("commands_executed") == []
            and isinstance(stg_blk.get("findings"), list)
            and len(stg_blk["findings"]) == 0
            and isinstance(stg_blk.get("reasons"), list)
            and len(stg_blk["reasons"]) == 0
            and isinstance(mv, Mapping)
            and isinstance(pe, Mapping)
            and _is_finite_non_neg(mv.get("measured_free_gib"))
            and _is_finite_non_neg(mv.get("unverified_reclaimed_docker_gib_not_credited"))
            and isinstance(mv.get("reclamation_credit_refused"), bool)
            and _is_finite_non_neg(pe.get("hard_floor_gib"))
            and _is_finite_non_neg(pe.get("required_minimum_gib"))
            and _is_finite_non_neg(pe.get("required_preferred_gib"))
            and float(pe["required_minimum_gib"]) >= float(pe["hard_floor_gib"])
            and float(mv["measured_free_gib"]) >= float(pe["required_minimum_gib"])
        )
        if not stg_ok_shape:
            errs.append("prep_storage_inconsistent_or_failed")

    return len(errs) == 0, errs
