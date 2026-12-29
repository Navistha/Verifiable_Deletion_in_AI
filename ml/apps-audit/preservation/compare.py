"""Structured manifest comparison and classification reporting (ML1 P05F1).

Python 3.11 standard library only. Distinguishes seven explicit classifications:
  1. verified_equal
  2. informational_metadata_difference
  3. expected_archive_precision_loss
  4. confirmed_difference
  5. incomplete_verification
  6. unsupported_condition
  7. invalid_archive

Matching file hashes never establish application-level equivalence; reports always
emit `application_equivalence_established: false`. Path references are SHA-256-redacted
by default so sensitive filenames never leak into public reports.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import manifest as mf

STATUS_VERIFIED_EQUAL = "verified_equal"
STATUS_INFO_DIFF = "informational_metadata_difference"
STATUS_PRECISION_LOSS = "expected_archive_precision_loss"
STATUS_CONFIRMED_DIFF = "confirmed_difference"
STATUS_INCOMPLETE = "incomplete_verification"
STATUS_UNSUPPORTED = "unsupported_condition"
STATUS_INVALID_ARCHIVE = "invalid_archive"

OWNERSHIP_VERIFIED_EQUAL = "verified_equal"
OWNERSHIP_VERIFIED_DIFF = "verified_different"
OWNERSHIP_UNSUPPORTED = "unsupported"
OWNERSHIP_CONTRADICTORY = "contradictory"
OWNERSHIP_UNVERIFIED = "unavailable_or_unverified"

ROOT_EQUIV_VERIFIED_EQUAL = "verified_equal"
ROOT_EQUIV_VERIFIED_DIFF = "verified_different"
ROOT_EQUIV_UNSUPPORTED = "unsupported"
ROOT_EQUIV_CONTRADICTORY = "contradictory"
ROOT_EQUIV_UNVERIFIED = "unavailable_or_unverified"

MANDATORY_FIELDS = ("type", "size", "sha256", "mode", "uid", "gid", "link_target")
INFO_FIELDS = ("ino", "atime_ns", "ctime_ns", "dir_size", "nlink")


def _evaluate_root_equivalence(
    left_doc: Mapping[str, Any],
    right_doc: Mapping[str, Any],
    *,
    archive_mtime_precision: str | None,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]], str, list[str]]:
    """Evaluate root directory metadata separately from interior archive-content equality.

    Policy:
    - Root `mode` and numeric `uid`/`gid` are mandatory for `full_volume_equivalence_eligible`.
    - Root `mtime` is recorded observationally (`matched`, `precision_loss`, `different`,
      `unavailable`) because extracting interior members into a staging directory updates
      the parent directory mtime on POSIX.
    - Never silently treat missing, unsupported, contradictory, or differing root metadata
      as equivalent.
    """
    lr = left_doc.get("root_metadata")
    rr = right_doc.get("root_metadata")
    if lr is None or rr is None:
        return (
            ROOT_EQUIV_UNVERIFIED,
            [],
            [],
            "unavailable",
            ["root_metadata_unavailable_for_one_or_both_sides"],
        )

    mandatory_diffs: list[dict[str, Any]] = []
    info_diffs: list[dict[str, Any]] = []
    extra_reasons: list[str] = []

    if lr["mode"] != rr["mode"]:
        mandatory_diffs.append({"field": "mode", "left": lr["mode"], "right": rr["mode"]})

    left_root_has_num = lr["uid"] is not None or lr["gid"] is not None
    right_root_has_num = rr["uid"] is not None or rr["gid"] is not None
    root_contra = (
        (not left_doc["ownership_supported"] and left_root_has_num)
        or (not right_doc["ownership_supported"] and right_root_has_num)
    )
    root_unsup = (not root_contra) and (not left_doc["ownership_supported"] or not right_doc["ownership_supported"])

    for own_field in ("uid", "gid"):
        lv, rv = lr[own_field], rr[own_field]
        if lv is not None and rv is not None and lv != rv:
            mandatory_diffs.append({"field": own_field, "left": lv, "right": rv})

    # Root timestamps are observational under the documented extraction policy.
    if lr["mtime_s"] == rr["mtime_s"] and lr["mtime_ns"] == rr["mtime_ns"]:
        root_mtime_status = "matched"
    elif (
        lr["mtime_s"] == rr["mtime_s"]
        and (
            lr["mtime_precision"] == "s"
            or rr["mtime_precision"] == "s"
            or (archive_mtime_precision == "s" and rr["mtime_ns"] % 1_000_000_000 == 0)
        )
    ):
        root_mtime_status = "precision_loss"
        info_diffs.append({
            "field": "mtime_ns",
            "left": lr["mtime_ns"],
            "right": rr["mtime_ns"],
            "policy": "informational_root_timestamp",
        })
    else:
        root_mtime_status = "different"
        info_diffs.append({
            "field": "mtime_ns",
            "left": lr["mtime_ns"],
            "right": rr["mtime_ns"],
            "policy": "informational_root_timestamp",
        })

    l_fs, r_fs = lr.get("fs_info") or {}, rr.get("fs_info") or {}
    for info_field in INFO_FIELDS:
        lv, rv = l_fs.get(info_field), r_fs.get(info_field)
        if lv is not None and rv is not None and lv != rv:
            info_diffs.append({"field": info_field, "left": lv, "right": rv})

    if root_contra:
        extra_reasons.append("root_metadata_ownership_contradictory")
        if mandatory_diffs:
            extra_reasons.append("root_metadata_mandatory_differs")
        return ROOT_EQUIV_CONTRADICTORY, mandatory_diffs, info_diffs, root_mtime_status, extra_reasons
    if root_unsup:
        extra_reasons.append("root_metadata_ownership_unsupported")
        if mandatory_diffs:
            extra_reasons.append("root_metadata_mandatory_differs")
        return ROOT_EQUIV_UNSUPPORTED, mandatory_diffs, info_diffs, root_mtime_status, extra_reasons
    if mandatory_diffs:
        extra_reasons.append("root_metadata_mandatory_differs")
        return ROOT_EQUIV_VERIFIED_DIFF, mandatory_diffs, info_diffs, root_mtime_status, extra_reasons
    return ROOT_EQUIV_VERIFIED_EQUAL, mandatory_diffs, info_diffs, root_mtime_status, extra_reasons


def compare_manifests(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    *,
    redact_paths: bool = True,
    left_label: str = "left",
    right_label: str = "right",
    archive_validation_status: str | None = None,
    archive_mtime_precision: str | None = None,
) -> dict[str, Any]:
    """Compare two `ml1-fs-manifest` v1 objects with strict classification precedence."""
    if archive_mtime_precision not in (None, "ns", "s"):
        raise mf.PreservationError(
            "invalid_archive_precision",
            "archive_mtime_precision must be None, 'ns', or 's'",
            mf.EXIT_REFUSED,
        )

    reasons: list[str] = []
    confirmed: list[dict[str, Any]] = []
    precision_loss: list[dict[str, Any]] = []
    informational: list[dict[str, Any]] = []
    unchecked: list[str] = []

    if archive_validation_status == STATUS_INVALID_ARCHIVE:
        reasons.append("archive_failed_validation")
        return _build_report(
            classification=STATUS_INVALID_ARCHIVE,
            mandatory_equal=False,
            ownership_verification=OWNERSHIP_UNVERIFIED,
            root_equivalence=ROOT_EQUIV_UNVERIFIED,
            root_mtime_status="unavailable",
            root_mandatory_diffs=[],
            root_info_diffs=[],
            full_volume_equivalence_eligible=False,
            left_label=left_label,
            right_label=right_label,
            checked={
                "sides_compared": False,
                "entries_left": 0,
                "entries_right": 0,
                "ownership_verification": OWNERSHIP_UNVERIFIED,
                "root_equivalence": ROOT_EQUIV_UNVERIFIED,
                "archive_mtime_precision": archive_mtime_precision,
            },
            unchecked=["archive_payload_comparison_skipped_due_to_invalid_archive"],
            reasons=reasons,
            confirmed=[],
            precision_loss=[],
            informational=[],
            redact_paths=redact_paths,
        )

    left_doc = mf.validate_manifest_document(dict(left) if isinstance(left, Mapping) else left)
    right_doc = mf.validate_manifest_document(dict(right) if isinstance(right, Mapping) else right)

    if left_doc["manifest_mode"] != right_doc["manifest_mode"]:
        raise mf.PreservationError(
            "manifest_mode_mismatch",
            "cannot compare an operational manifest against a sanitized_report manifest",
            mf.EXIT_REFUSED,
        )
    already_redacted = left_doc["paths_redacted"] and right_doc["paths_redacted"]
    effective_redact = bool(redact_paths or already_redacted)

    def p_ref(rel: str) -> str:
        return rel if already_redacted else mf.path_ref(rel, redact=redact_paths)

    def val_ref(field: str, value: Any) -> Any:
        if field == "link_target" and isinstance(value, str):
            return p_ref(value)
        return value

    # Check completeness & unsupported conditions before claiming equality.
    left_kinds = {i.get("kind") or i.get("category") for i in left_doc["issues"]}
    right_kinds = {i.get("kind") or i.get("category") for i in right_doc["issues"]}
    has_unsupported = (
        archive_validation_status == STATUS_UNSUPPORTED
        or "unsupported_type" in left_kinds
        or "unsupported_type" in right_kinds
        or "unsupported_condition" in left_kinds
        or "unsupported_condition" in right_kinds
    )
    has_incomplete = (
        archive_validation_status == STATUS_INCOMPLETE
        or not left_doc["complete"]
        or not right_doc["complete"]
    )
    if not left_doc["complete"]:
        reasons.append(f"{left_label}_manifest_incomplete")
        unchecked.append(f"{left_label}_incomplete_entries_or_issues")
    if not right_doc["complete"]:
        reasons.append(f"{right_label}_manifest_incomplete")
        unchecked.append(f"{right_label}_incomplete_entries_or_issues")
    if has_unsupported:
        reasons.append("unsupported_filesystem_or_archive_condition")

    left_map = {e["path"]: e for e in left_doc["entries"]}
    right_map = {e["path"]: e for e in right_doc["entries"]}
    all_paths = sorted(set(left_map) | set(right_map))

    # Strict ownership-declaration analysis: never silently skip mandatory uid/gid.
    left_root_meta = left_doc.get("root_metadata")
    right_root_meta = right_doc.get("root_metadata")
    left_has_numeric = (
        any(e["uid"] is not None or e["gid"] is not None for e in left_doc["entries"])
        or (left_root_meta is not None and (left_root_meta["uid"] is not None or left_root_meta["gid"] is not None))
    )
    right_has_numeric = (
        any(e["uid"] is not None or e["gid"] is not None for e in right_doc["entries"])
        or (right_root_meta is not None and (right_root_meta["uid"] is not None or right_root_meta["gid"] is not None))
    )
    ownership_contradictory = (
        (not left_doc["ownership_supported"] and left_has_numeric)
        or (not right_doc["ownership_supported"] and right_has_numeric)
    )
    ownership_both_supported = left_doc["ownership_supported"] and right_doc["ownership_supported"]
    ownership_mismatch = False
    shared_ownership_compared = 0

    if ownership_contradictory:
        has_incomplete = True
        reasons.append("contradictory_ownership_declaration")
        unchecked.append("ownership_declaration_contradicts_numeric_uid_gid")
    elif not ownership_both_supported:
        has_incomplete = True
        reasons.append("mandatory_ownership_verification_unsupported")
        unchecked.append("numeric_uid_gid_not_supported_on_both_sides")

    for rel in all_paths:
        le = left_map.get(rel)
        re_ = right_map.get(rel)
        if le is None:
            confirmed.append({"path_ref": p_ref(rel), "kind": "added", "field": "path"})
            continue
        if re_ is None:
            confirmed.append({"path_ref": p_ref(rel), "kind": "missing", "field": "path"})
            continue

        # Mandatory equality fields (always compare uid/gid when both entries have numeric values).
        for field in MANDATORY_FIELDS:
            lv, rv = le.get(field), re_.get(field)
            if field in ("uid", "gid"):
                if lv is None or rv is None:
                    continue
                if field == "uid":
                    shared_ownership_compared += 1
                if lv != rv:
                    ownership_mismatch = True
                    confirmed.append({
                        "path_ref": p_ref(rel),
                        "kind": "field_mismatch",
                        "field": field,
                        "left": lv,
                        "right": rv,
                    })
                continue
            if lv != rv:
                confirmed.append({
                    "path_ref": p_ref(rel),
                    "kind": "field_mismatch",
                    "field": field,
                    "left": val_ref(field, lv),
                    "right": val_ref(field, rv),
                })

        # Timestamp comparison: distinguish ustar subsecond truncation from real mtime changes.
        if le["mtime_s"] != re_["mtime_s"]:
            confirmed.append({
                "path_ref": p_ref(rel),
                "kind": "field_mismatch",
                "field": "mtime_s",
                "left": le["mtime_s"],
                "right": re_["mtime_s"],
            })
        elif le["mtime_ns"] != re_["mtime_ns"]:
            # Only attribute subsecond loss to archive precision when either side is integer-second
            # OR an explicit integer-second archive roundtrip left zero fractional seconds on right.
            manifest_s_precision = (le["mtime_precision"] == "s" or re_["mtime_precision"] == "s")
            ustar_roundtrip_truncation = (
                archive_mtime_precision == "s"
                and (re_["mtime_ns"] % 1_000_000_000 == 0)
            )
            if manifest_s_precision or ustar_roundtrip_truncation:
                precision_loss.append({
                    "path_ref": p_ref(rel),
                    "kind": "subsecond_mtime_truncated",
                    "field": "mtime_ns",
                    "left_precision": le["mtime_precision"],
                    "right_precision": re_["mtime_precision"],
                    "archive_mtime_precision": archive_mtime_precision,
                    "left_mtime_ns": le["mtime_ns"],
                    "right_mtime_ns": re_["mtime_ns"],
                })
            else:
                confirmed.append({
                    "path_ref": p_ref(rel),
                    "kind": "field_mismatch",
                    "field": "mtime_ns",
                    "left": le["mtime_ns"],
                    "right": re_["mtime_ns"],
                })

        # Informational filesystem-dependent fields (never fail mandatory equality).
        l_fs = le.get("fs_info") or {}
        r_fs = re_.get("fs_info") or {}
        for info_field in INFO_FIELDS:
            lv, rv = l_fs.get(info_field), r_fs.get(info_field)
            if lv is None or rv is None:
                continue
            if lv != rv:
                informational.append({
                    "path_ref": p_ref(rel),
                    "kind": "informational_diff",
                    "field": info_field,
                    "left": lv,
                    "right": rv,
                })

    if ownership_contradictory:
        ownership_verification = OWNERSHIP_CONTRADICTORY
    elif not ownership_both_supported:
        ownership_verification = OWNERSHIP_UNSUPPORTED
    elif ownership_mismatch:
        ownership_verification = OWNERSHIP_VERIFIED_DIFF
    elif shared_ownership_compared > 0:
        ownership_verification = OWNERSHIP_VERIFIED_EQUAL
    else:
        ownership_verification = OWNERSHIP_UNVERIFIED

    if confirmed:
        reasons.append("mandatory_field_differences_detected")
    if precision_loss:
        reasons.append("subsecond_mtime_truncation_from_integer_second_archive")
    if informational:
        reasons.append("filesystem_dependent_informational_metadata_differs")

    # Strict worst-case classification precedence.
    if has_unsupported:
        classification = STATUS_UNSUPPORTED
        mandatory_equal = False
    elif has_incomplete:
        classification = STATUS_INCOMPLETE
        mandatory_equal = False
    elif confirmed:
        classification = STATUS_CONFIRMED_DIFF
        mandatory_equal = False
    elif precision_loss:
        classification = STATUS_PRECISION_LOSS
        mandatory_equal = False
    elif informational:
        classification = STATUS_INFO_DIFF
        mandatory_equal = True
    else:
        classification = STATUS_VERIFIED_EQUAL
        mandatory_equal = True
        reasons.append("all_mandatory_and_informational_fields_match")

    root_equivalence, root_mand_diffs, root_info_diffs, root_mtime_status, root_reasons = _evaluate_root_equivalence(
        left_doc,
        right_doc,
        archive_mtime_precision=archive_mtime_precision,
    )
    reasons.extend(root_reasons)
    if root_equivalence != ROOT_EQUIV_VERIFIED_EQUAL:
        unchecked.append(f"root_equivalence:{root_equivalence}")

    empty_verified_ownership = (
        len(left_map) == 0
        and len(right_map) == 0
        and left_doc["ownership_supported"]
        and right_doc["ownership_supported"]
    )
    full_volume_equivalence_eligible = bool(
        mandatory_equal
        and root_equivalence == ROOT_EQUIV_VERIFIED_EQUAL
        and (ownership_verification == OWNERSHIP_VERIFIED_EQUAL or empty_verified_ownership)
    )

    return _build_report(
        classification=classification,
        mandatory_equal=mandatory_equal,
        ownership_verification=ownership_verification,
        root_equivalence=root_equivalence,
        root_mtime_status=root_mtime_status,
        root_mandatory_diffs=root_mand_diffs,
        root_info_diffs=root_info_diffs,
        full_volume_equivalence_eligible=full_volume_equivalence_eligible,
        left_label=left_label,
        right_label=right_label,
        checked={
            "sides_compared": True,
            "entries_left": len(left_map),
            "entries_right": len(right_map),
            "paths_compared": len(all_paths),
            "mandatory_fields": list(MANDATORY_FIELDS) + ["mtime_s", "mtime_ns"],
            "informational_fields": list(INFO_FIELDS),
            "left_complete": left_doc["complete"],
            "right_complete": right_doc["complete"],
            "left_entries_sha256": left_doc["entries_sha256"],
            "right_entries_sha256": right_doc["entries_sha256"],
            "left_root_metadata_sha256": left_doc["root_metadata_sha256"],
            "right_root_metadata_sha256": right_doc["root_metadata_sha256"],
            "ownership_verification": ownership_verification,
            "root_equivalence": root_equivalence,
            "root_mtime_status": root_mtime_status,
            "archive_mtime_precision": archive_mtime_precision,
        },
        unchecked=unchecked + [
            "application_level_equivalence_not_established_by_file_hashes",
            "physical_disk_blocks_and_freelist_bytes_not_compared",
        ],
        reasons=sorted(set(reasons)),
        confirmed=confirmed,
        precision_loss=precision_loss,
        informational=informational,
        redact_paths=effective_redact,
    )


def _build_report(
    *,
    classification: str,
    mandatory_equal: bool,
    ownership_verification: str,
    root_equivalence: str,
    root_mtime_status: str,
    root_mandatory_diffs: list[dict[str, Any]],
    root_info_diffs: list[dict[str, Any]],
    full_volume_equivalence_eligible: bool,
    left_label: str,
    right_label: str,
    checked: dict[str, Any],
    unchecked: list[str],
    reasons: list[str],
    confirmed: list[dict[str, Any]],
    precision_loss: list[dict[str, Any]],
    informational: list[dict[str, Any]],
    redact_paths: bool,
) -> dict[str, Any]:
    return {
        "format": "ml1-preservation-comparison",
        "schema_version": 2,
        "classification": classification,
        "mandatory_equal": mandatory_equal,
        "archive_content_equal": mandatory_equal,
        "ownership_verification": ownership_verification,
        "root_equivalence": root_equivalence,
        "root_mtime_status": root_mtime_status,
        "full_volume_equivalence_eligible": full_volume_equivalence_eligible,
        "application_equivalence_established": False,
        "left_label": left_label,
        "right_label": right_label,
        "paths_redacted": redact_paths,
        "checked": checked,
        "unchecked": unchecked,
        "reasons": reasons,
        "counts": {
            "confirmed_differences": len(confirmed),
            "expected_archive_precision_loss": len(precision_loss),
            "informational_metadata_differences": len(informational),
            "root_mandatory_differences": len(root_mandatory_diffs),
            "root_informational_differences": len(root_info_diffs),
        },
        "differences": {
            "confirmed": confirmed,
            "expected_archive_precision_loss": precision_loss,
            "informational": informational,
        },
        "root_differences": {
            "mandatory": root_mandatory_diffs,
            "informational": root_info_diffs,
        },
    }


def exit_code_for_classification(classification: str) -> int:
    if classification in (STATUS_VERIFIED_EQUAL, STATUS_INFO_DIFF):
        return mf.EXIT_OK
    if classification in (STATUS_CONFIRMED_DIFF, STATUS_INVALID_ARCHIVE):
        return mf.EXIT_DIFF_OR_INVALID
    if classification == STATUS_INCOMPLETE:
        return mf.EXIT_INCOMPLETE
    return mf.EXIT_PRECISION_OR_UNSUPPORTED


def exit_code_for_report(report: Mapping[str, Any], *, require_root_equivalence: bool = False) -> int:
    """Compute CLI exit code, optionally failing closed when root equivalence is not verified."""
    rc = exit_code_for_classification(str(report["classification"]))
    if rc != mf.EXIT_OK or not require_root_equivalence:
        return rc
    if report["full_volume_equivalence_eligible"]:
        return mf.EXIT_OK
    req = report.get("root_equivalence")
    if req == ROOT_EQUIV_VERIFIED_DIFF:
        return mf.EXIT_DIFF_OR_INVALID
    return mf.EXIT_INCOMPLETE
