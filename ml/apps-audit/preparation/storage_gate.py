"""Pure storage-feasibility and sequential stage-history gate calculations (ML1 P05F2A v2).

Python 3.11 standard library only. Implements the published Step D §7.2-§7.3 Option A Lean
storage formula with strict sequential stage-history validation, mandatory minimum policy
thresholds (caller overrides may tighten, never silently weaken), zero double-counting,
and zero reclamation credit for unverified deleted Docker resources.

Separates:
- Stage-history eligibility validation (`validate_stage_history`).
- Pure budget arithmetic (`evaluate_storage_gate`).
- Optional read-only host free-space measurement (`measure_host_free_gib`).

Zero Docker commands and zero storage cleanup.
"""
from __future__ import annotations

import math
import shutil
from pathlib import Path
from typing import Any

import prep_model as pm

# Published Step D §7.2 mandatory minimum policy constants and engineering estimates (GiB).
HARD_RUNTIME_FLOOR_GIB = 5.0
HOST_FLUCTUATION_ALLOWANCE_GIB = 3.5
TRANSIENT_BUFFER_GIB = 1.0
PREFERRED_MARGIN_GIB = 1.0
OPTION_A_LEAN_STEADY_GIB = 0.97
OPTION_A_LEAN_PEAK_GIB = 2.0  # ceil_0.1(0.97 + 1.0)
OPTION_A_LEAN_MIN_START_GIB = 10.5  # 5.0 + 2.0 + 3.5
OPTION_A_LEAN_PREF_START_GIB = 11.5  # min + 1.0

OPTION_A_FULL_MIN_START_GIB = 11.3
OPTION_A_FULL_PREF_START_GIB = 12.3

# Per-stage sequential allocation estimates (Option A Lean, Step D §7.3).
OPTION_A_LEAN_STAGES: tuple[tuple[str, float], ...] = (
    ("t0_archive_export", 0.26),
    ("extract_control_volume", 0.26),
    ("start_control_container", 0.06),
    ("export_control_snapshot", 0.03),
    ("extract_treatment_volume", 0.26),
    ("start_treatment_container", 0.06),
    ("export_treatment_snapshot", 0.03),
    ("offline_scan_and_audit", 0.01),
)
STAGE_IDS = tuple(name for name, _ in OPTION_A_LEAN_STAGES)


def _is_finite_non_neg_number(val: Any) -> bool:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    return math.isfinite(float(val)) and float(val) >= 0.0


def measure_host_free_gib(path: Path) -> float:
    """Read-only host free-space measurement using Python stdlib shutil.disk_usage (no Docker)."""
    return shutil.disk_usage(path).free / float(1024**3)


def validate_stage_history(stage_id: Any, completed_stages: Any) -> tuple[bool, list[str], list[pm.PrepFinding]]:
    """Validate Option A Lean sequential stage history before any budget subtraction.

    Requires `completed_stages` to be a list or tuple matching the exact ordered prefix
    `STAGE_IDS[:STAGE_IDS.index(stage_id)]`. Rejects None, strings, dicts, sets, unknown
    entries, duplicates, current stage already completed, future stages, missing predecessors,
    and out-of-order histories.
    """
    findings: list[pm.PrepFinding] = []
    if not isinstance(stage_id, str) or stage_id not in STAGE_IDS:
        findings.append(pm.PrepFinding(pm.STATUS_UNSUPPORTED_ENV, "unknown_storage_stage", "stage_id is not a recognized Step D §7.3 gate", "storage"))
    if not isinstance(completed_stages, (list, tuple)):
        findings.append(
            pm.PrepFinding(pm.STATUS_UNSUPPORTED_ENV, "invalid_completed_stages_type", "completed_stages must be a list or tuple of stage IDs", "storage")
        )
        return False, [], findings

    bad_entries = any(not isinstance(item, str) or item not in STAGE_IDS for item in completed_stages)
    if bad_entries:
        findings.append(pm.PrepFinding(pm.STATUS_UNSUPPORTED_ENV, "unknown_completed_stage", "completed_stages contains non-string or unrecognized stage IDs", "storage"))
    if findings:
        return False, [], findings

    completed_list = list(completed_stages)
    if len(set(completed_list)) != len(completed_list):
        findings.append(pm.PrepFinding(pm.STATUS_MANUAL_INTERVENTION, "duplicate_completed_stage", "completed_stages contains duplicate entries", "storage"))

    idx = STAGE_IDS.index(stage_id)
    expected_prefix = list(STAGE_IDS[:idx])
    completed_set = set(completed_list)

    if stage_id in completed_set:
        findings.append(pm.PrepFinding(pm.STATUS_MANUAL_INTERVENTION, "stage_already_marked_completed", "cannot gate a stage already listed in completed_stages", "storage"))

    future_items = [s for s in completed_list if STAGE_IDS.index(s) > idx]
    if future_items:
        findings.append(pm.PrepFinding(pm.STATUS_MANUAL_INTERVENTION, "future_stage_marked_completed", "future stage(s) cannot be marked completed before the current stage", "storage"))

    missing_preds = [s for s in expected_prefix if s not in completed_set]
    if missing_preds:
        findings.append(pm.PrepFinding(pm.STATUS_MANUAL_INTERVENTION, "missing_predecessor_stage", "mandatory preceding stage(s) are not marked completed", "storage"))

    if not findings and completed_list != expected_prefix:
        findings.append(pm.PrepFinding(pm.STATUS_MANUAL_INTERVENTION, "contradictory_stage_order", "completed_stages must match the exact sequential Option A Lean prefix order", "storage"))

    return len(findings) == 0, completed_list, findings


def evaluate_storage_gate(
    measured_free_gib: Any,
    *,
    stage_id: Any = "t0_archive_export",
    completed_stages: Any = (),
    hard_floor_gib: Any = HARD_RUNTIME_FLOOR_GIB,
    host_fluctuation_gib: Any = HOST_FLUCTUATION_ALLOWANCE_GIB,
    transient_buffer_gib: Any = TRANSIENT_BUFFER_GIB,
    preferred_margin_gib: Any = PREFERRED_MARGIN_GIB,
    unverified_reclaimed_docker_gib: Any = 0.0,
    measurement_source: str = "supplied_synthetic",
) -> dict[str, Any]:
    """Evaluate one Option A Lean storage gate with strict history and policy-floor enforcement.

    Deleted Docker resources (`unverified_reclaimed_docker_gib`) are NEVER credited as
    available host free space. Caller-supplied overrides may only tighten thresholds, never
    weaken mandatory published policy floors.
    """
    findings: list[pm.PrepFinding] = []
    if not _is_finite_non_neg_number(measured_free_gib):
        findings.append(pm.PrepFinding(pm.STATUS_UNSUPPORTED_ENV, "invalid_free_space_reading", "measured_free_gib must be a finite non-negative number", "storage"))

    numeric_checks = (
        ("hard_floor_gib", hard_floor_gib, HARD_RUNTIME_FLOOR_GIB),
        ("host_fluctuation_gib", host_fluctuation_gib, HOST_FLUCTUATION_ALLOWANCE_GIB),
        ("transient_buffer_gib", transient_buffer_gib, TRANSIENT_BUFFER_GIB),
        ("preferred_margin_gib", preferred_margin_gib, PREFERRED_MARGIN_GIB),
    )
    for label, val, floor_val in numeric_checks:
        if not _is_finite_non_neg_number(val):
            findings.append(pm.PrepFinding(pm.STATUS_UNSUPPORTED_ENV, f"invalid_{label}", f"{label} must be a finite non-negative number", "storage"))
        elif float(val) < floor_val:
            findings.append(pm.PrepFinding(pm.STATUS_MANUAL_INTERVENTION, "policy_threshold_weakened", f"{label} cannot be lowered below published floor {floor_val} GiB", "storage"))

    if not _is_finite_non_neg_number(unverified_reclaimed_docker_gib):
        findings.append(pm.PrepFinding(pm.STATUS_UNSUPPORTED_ENV, "invalid_unverified_reclaimed_docker_gib", "unverified_reclaimed_docker_gib must be a finite non-negative number", "storage"))

    history_ok, completed_list, hist_findings = validate_stage_history(stage_id, completed_stages)
    findings.extend(hist_findings)

    if findings:
        st = pm.worst_status([f.status for f in findings])
        return {
            "format": pm.PREP_FORMAT,
            "schema_version": pm.PREP_SCHEMA_VERSION,
            "section": "storage",
            "status": st,
            "exit_code": pm.exit_code_for_status(st),
            "storage_gate_ok": False,
            "stage_history_valid": history_ok,
            "readiness": "invalid_input",
            "stage_id": stage_id if isinstance(stage_id, str) else None,
            "execution_authorized": False,
            "commands_executed": [],
            "findings": [f.to_dict() for f in findings],
            "reasons": sorted({f.code for f in findings}),
        }

    free_gib = float(measured_free_gib)
    completed_set = set(completed_list)
    remaining_stages = [(name, delta) for name, delta in OPTION_A_LEAN_STAGES if name not in completed_set]
    remaining_steady_gib = round(sum(delta for _, delta in remaining_stages), 4)

    # Use published 2.0 GiB rounded peak when starting fresh at t0_archive_export with default buffer.
    if (
        not completed_set
        and stage_id == "t0_archive_export"
        and abs(float(transient_buffer_gib) - TRANSIENT_BUFFER_GIB) < 1e-9
    ):
        remaining_peak_gib = OPTION_A_LEAN_PEAK_GIB
    else:
        remaining_peak_gib = round(remaining_steady_gib + float(transient_buffer_gib), 4)

    # unverified_reclaimed_docker_gib is intentionally NEVER added to free_gib.
    reclamation_ignored = float(unverified_reclaimed_docker_gib) > 0.0
    required_min_gib = round(float(hard_floor_gib) + remaining_peak_gib + float(host_fluctuation_gib), 4)
    required_pref_gib = round(required_min_gib + float(preferred_margin_gib), 4)

    if free_gib < float(hard_floor_gib):
        readiness = "hard_floor_breached"
        findings.append(
            pm.PrepFinding(pm.STATUS_INSUFFICIENT_STORAGE, "below_hard_runtime_floor", "host free space is below the mandatory hard runtime abort floor", "storage")
        )
    elif free_gib < required_min_gib:
        readiness = "insufficient_storage"
        findings.append(
            pm.PrepFinding(pm.STATUS_INSUFFICIENT_STORAGE, "below_stage_minimum_free_space", "host free space is below the stage minimum requirement", "storage")
        )
    elif free_gib < required_pref_gib:
        readiness = "minimum_borderline"
    else:
        readiness = "preferred"

    st = pm.worst_status([f.status for f in findings])
    return {
        "format": pm.PREP_FORMAT,
        "schema_version": pm.PREP_SCHEMA_VERSION,
        "section": "storage",
        "status": st,
        "exit_code": pm.exit_code_for_status(st),
        "storage_gate_ok": st == pm.STATUS_READY,
        "stage_history_valid": True,
        "readiness": readiness,
        "stage_id": stage_id,
        "completed_stages": completed_list,
        "remaining_stages": [name for name, _ in remaining_stages],
        "measured_values": {
            "measurement_source": str(measurement_source),
            "measured_free_gib": round(free_gib, 4),
            "unverified_reclaimed_docker_gib_not_credited": round(float(unverified_reclaimed_docker_gib), 4),
            "reclamation_credit_refused": reclamation_ignored,
        },
        "policy_estimates": {
            "evidence_class": "engineering_estimate_and_design_constraint",
            "hard_floor_gib": float(hard_floor_gib),
            "host_fluctuation_allowance_gib": float(host_fluctuation_gib),
            "transient_buffer_gib": float(transient_buffer_gib),
            "preferred_margin_gib": float(preferred_margin_gib),
            "remaining_steady_gib": remaining_steady_gib,
            "remaining_peak_gib": remaining_peak_gib,
            "required_minimum_gib": required_min_gib,
            "required_preferred_gib": required_pref_gib,
            "option_a_lean_start_min_gib": OPTION_A_LEAN_MIN_START_GIB,
            "option_a_lean_start_pref_gib": OPTION_A_LEAN_PREF_START_GIB,
        },
        "margin_above_minimum_gib": round(free_gib - required_min_gib, 4),
        "margin_above_hard_floor_gib": round(free_gib - float(hard_floor_gib), 4),
        "execution_authorized": False,
        "commands_executed": [],
        "findings": [f.to_dict() for f in findings],
        "reasons": sorted({f.code for f in findings}),
    }
