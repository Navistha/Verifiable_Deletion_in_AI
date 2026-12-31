"""Offline matched-pilot state machine and simulated runner (ML1 P05F5 / P05F6 v4).

Python 3.11 standard library only. Uses injectable simulated adapters and fake monotonic
clocks ONLY — zero Docker, zero Compose CLI, zero HTTP requests, zero real volumes, zero
real deletions, and zero filesystem mutations. Live deletion execution is NOT implemented.

Key v3 upgrades:
- Reuses shared `preparation.prep_qualify.validate_preparation_report()` directly (zero
  drifting qualification logic) — stops with `delete_call_count == 0` on any missing,
  failed, malformed, or contradictory nested F2 preparation report.
- Integrates F3 `calibration.validate_calibration_report()` explicitly:
  - `timing_mode="qualified_workflow"` (default): REQUIRES a valid F3 calibration report
    matching `w_obs_s`/`t_settle_min_s`/`delta_max_s` before any branch runs.
  - `timing_mode="explicit_synthetic_demo"`: permits explicit synthetic timing parameters
    while permanently flagging `qualified_integrated_workflow=False` and
    `timing_source="explicit_synthetic_demo_parameters"`.
- Strict upfront validation of all adapter fields (no malformed dicts, durations, or response objects).
- Explicit pre-treatment `validate_control_gate(t0, c1, expected_registry=...)` stops Branch D
  with `delete_call_count == 0` if `T0` or `C1` fails.
- Forced conservative `forced_evidence_origin="synthetic"`; zero promotion to `"measured"`.
- Explicit `resource_lifecycle` distinguishing planned, offline-verified, and unmaterialized runtime resources.
"""
from __future__ import annotations

import contextlib
import dataclasses
import math
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import calibration as cal
import evaluation as ev

HERE = Path(__file__).resolve().parent
PREPARATION_DIR = HERE.parent / "preparation"

SIM_FORMAT = "ml1-p05-simulation"
SIM_SCHEMA_VERSION = 4

VALID_TIMING_MODES = frozenset({"qualified_workflow", "explicit_synthetic_demo"})

TERMINAL_SIM_STATES = frozenset({
    "evaluated",
    "aborted_storage_floor",
    "interrupted",
    "invalidated_pair",
    "invalidated_control",
    "authorization_refused",
    "manual_recovery_required",
})


@contextlib.contextmanager
def _temp_sys_path(directory: Path) -> Iterator[None]:
    entry = str(directory)
    inserted = False
    if entry not in sys.path:
        sys.path.insert(0, entry)
        inserted = True
    try:
        yield
    finally:
        if inserted and entry in sys.path:
            sys.path.remove(entry)


def _import_preparation_helpers() -> tuple[Any, Any, Any, Any]:
    with _temp_sys_path(PREPARATION_DIR):
        import prep_model
        import prep_qualify
        import prep_state
        import storage_gate
    return prep_model, prep_qualify, prep_state, storage_gate


def _is_finite_non_neg(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value)) and float(value) >= 0.0


@dataclasses.dataclass
class SimClock:
    """Deterministic fake monotonic clock (zero real wall-clock sleeping)."""

    now_s: float = 0.0

    def __call__(self) -> float:
        return self.now_s

    def advance(self, delta_s: float) -> float:
        if not _is_finite_non_neg(delta_s):
            raise ValueError("SimClock delta must be a finite non-negative number")
        self.now_s += float(delta_s)
        return self.now_s


@dataclasses.dataclass(frozen=True)
class SimulatedDeleteResponse:
    kind: str  # "http_200_ok" | "http_401" | "http_404" | "http_400" | "http_500" | "timeout" | "drop" | "malformed"
    latency_s: float = 0.25


def classify_simulated_delete_response(resp: SimulatedDeleteResponse) -> tuple[str, bool, str]:
    """Classify single DELETE response using Step E §5 fail-closed 3-tier semantics."""
    if resp.kind == "http_200_ok":
        return "accepted", False, "treatment_action_done"
    if resp.kind in ("http_401", "http_404"):
        return "rejected", False, "delete_rejected"
    if resp.kind == "http_400":
        return "partial_ambiguous", True, "delete_uncertain"
    if resp.kind in ("http_500", "timeout", "drop", "malformed"):
        return "uncertain", True, "delete_uncertain"
    return "uncertain", True, "delete_uncertain"


class SimulatedBranchAdapter:
    """Pure in-memory simulator implementing zero real Docker, HTTP, or disk actions."""

    def __init__(
        self,
        *,
        t0_bundle: Any,
        c1_bundle: Any,
        d1_bundle: Any,
        free_gib_by_stage: Mapping[str, float] | None = None,
        delete_response: SimulatedDeleteResponse = SimulatedDeleteResponse("unknown", 0.0),
        source_unchanged_at_end: bool = False,
        interrupt_at_stage: str | None = None,
        startup_s: float = 1.0,
        signin_get_s: float = 0.2,
        shutdown_s: float = 0.5,
    ) -> None:
        self.t0_bundle = t0_bundle
        self.c1_bundle = c1_bundle
        self.d1_bundle = d1_bundle
        self.free_gib_by_stage = free_gib_by_stage if free_gib_by_stage is not None else {}
        self.delete_response = delete_response
        self.source_unchanged_at_end = source_unchanged_at_end
        self.interrupt_at_stage = interrupt_at_stage
        self.startup_s = startup_s
        self.signin_get_s = signin_get_s
        self.shutdown_s = shutdown_s
        self.delete_call_count = 0
        self.events: list[str] = []

    def free_gib(self, stage_id: str) -> float:
        return float(self.free_gib_by_stage.get(stage_id, 14.76))

    def delete_file(self) -> SimulatedDeleteResponse:
        self.delete_call_count += 1
        self.events.append(f"simulated_delete_call_{self.delete_call_count}")
        if self.delete_call_count > 1:
            raise RuntimeError("safety invariant violated: DELETE must never be retried")
        return self.delete_response


def run_simulated_pilot(
    pair_id: str,
    adapter: SimulatedBranchAdapter,
    *,
    prep_report: Any = None,
    calibration_report: Any = None,
    timing_policy_doc: Any = None,
    timing_mode: str = "qualified_workflow",
    expected_registry: Any = None,
    w_obs_s: float = 20.0,
    t_settle_min_s: float = 5.0,
    delta_max_s: float = 2.0,
    authorization_token: str | None = None,
    clock: SimClock | None = None,
    over_deletion_evidence: Any = None,
    statistical_unit_meta: Any = None,
) -> dict[str, Any]:
    """Run one complete offline simulated matched pilot (F5/F6) feeding F4 evaluation."""
    pm, pq, ps, sg = _import_preparation_helpers()
    clk = clock if clock is not None else SimClock(0.0)
    state = "planned"
    history: list[dict[str, Any]] = []
    completed_storage_stages: list[str] = []
    storage_checks: list[dict[str, Any]] = []
    delete_outcome = "not_submitted"
    reconciliation_required = False
    control_timing: dict[str, Any] | None = None
    treatment_timing: dict[str, Any] | None = None
    control_gate: dict[str, Any] | None = None
    eval_report: dict[str, Any] | None = None
    prep_ok = False
    cal_ok = False
    timing_source = "unvalidated"
    prep_sm = ps.PreparationStateMachine(pair_id if isinstance(pair_id, str) and pair_id else "invalid-pair", clock=clk)

    def _step(to_state: str, note: str) -> None:
        nonlocal state
        history.append({"seq": len(history) + 1, "from": state, "to": to_state, "t_s": round(clk(), 4), "note": note})
        state = to_state

    def _finish(recovery_guidance: str | None = None) -> dict[str, Any]:
        return {
            "format": SIM_FORMAT,
            "schema_version": SIM_SCHEMA_VERSION,
            "simulated_only": True,
            "evidence_origin": "synthetic",
            "not_experimental_results": True,
            "execution_authorized": False,
            "real_commands_executed": [],
            "real_deletions_executed": 0,
            "pair_id": pair_id,
            "final_state": state,
            "terminal": state in TERMINAL_SIM_STATES,
            "timing_mode": timing_mode,
            "timing_source": timing_source,
            "preparation_validated": prep_ok,
            "calibration_validated": cal_ok,
            "calibration_is_real": False,
            "qualified_integrated_workflow": bool(prep_ok and cal_ok and timing_mode == "qualified_workflow"),
            "resource_lifecycle": {
                "planned_only": not prep_ok,
                "offline_prep_manifests_verified": prep_ok,
                "runtime_volumes_materialized": False,
                "runtime_containers_started": False,
            },
            "completed_stages": list(completed_storage_stages),
            "delete_call_count": adapter.delete_call_count if isinstance(adapter, SimulatedBranchAdapter) else 0,
            "delete_outcome": delete_outcome,
            "reconciliation_required": reconciliation_required,
            "recovery_guidance": recovery_guidance,
            "prep_state_summary": prep_sm.summary(),
            "control_gate": control_gate,
            "storage_checks": storage_checks,
            "control_timing": control_timing,
            "treatment_timing": treatment_timing,
            "history": history,
            "evaluation": eval_report,
        }

    # Upfront strict input & adapter validation.
    if not isinstance(pair_id, str) or not pair_id.strip() or not isinstance(adapter, SimulatedBranchAdapter):
        _step("manual_recovery_required", "invalid_pair_id_or_adapter")
        return _finish("Supply valid pair_id and SimulatedBranchAdapter.")
    if timing_mode not in VALID_TIMING_MODES:
        _step("manual_recovery_required", "invalid_timing_mode")
        return _finish("timing_mode must be 'qualified_workflow' or 'explicit_synthetic_demo'.")
    if not isinstance(adapter.source_unchanged_at_end, bool):
        _step("manual_recovery_required", "invalid_source_unchanged_flag")
        return _finish("source_unchanged_at_end must be a strict boolean.")
    if not isinstance(adapter.free_gib_by_stage, Mapping) or any(not isinstance(k, str) or not _is_finite_non_neg(v) for k, v in adapter.free_gib_by_stage.items()):
        _step("manual_recovery_required", "invalid_free_gib_by_stage")
        return _finish("free_gib_by_stage must map stage names to finite non-negative numbers.")
    if not isinstance(adapter.delete_response, SimulatedDeleteResponse) or not _is_finite_non_neg(adapter.delete_response.latency_s):
        _step("manual_recovery_required", "invalid_delete_response")
        return _finish("delete_response must be a SimulatedDeleteResponse with finite non-negative latency_s.")
    for tname, tval in (
        ("w_obs_s", w_obs_s),
        ("t_settle_min_s", t_settle_min_s),
        ("delta_max_s", delta_max_s),
        ("startup_s", adapter.startup_s),
        ("signin_get_s", adapter.signin_get_s),
        ("shutdown_s", adapter.shutdown_s),
    ):
        if not _is_finite_non_neg(tval):
            _step("manual_recovery_required", f"invalid_timing_param:{tname}")
            return _finish(f"{tname} must be a finite non-negative number.")
    if adapter.interrupt_at_stage is not None and adapter.interrupt_at_stage not in sg.STAGE_IDS:
        _step("manual_recovery_required", f"unknown_interrupt_stage:{adapter.interrupt_at_stage}")
        return _finish("interrupt_at_stage must be one of the 8 recognized Option A Lean stages.")

    # Shared strict F2 preparation handoff validator (ZERO drifting logic!).
    prep_ok, prep_reasons = pq.validate_preparation_report(prep_report, expected_pair_id=pair_id)
    ps.advance_from_prep_report(prep_sm, prep_report if isinstance(prep_report, Mapping) else {}, expected_pair_id=pair_id)
    if not prep_ok:
        _step("invalidated_pair", f"prep_handoff_failed:{','.join(prep_reasons[:4])}")
        return _finish("Complete valid F2 preparation qualification before starting simulated branches.")
    _step("preflight_verified", "f2_prep_report_verified")

    # Explicit F3 calibration integration vs explicit synthetic demo parameters.
    policy_ver = 1
    policy_id: str | None = None
    num_tol_s = cal.DEFAULT_CLOCK_TOLERANCE_S
    sched_tol_s = cal.DEFAULT_CLOCK_TOLERANCE_S
    if timing_policy_doc is not None:
        import timing_policy as tp
        tp_ok, tp_errs = tp.validate_timing_policy(
            timing_policy_doc,
            expected_schema_version=tp.POLICY_SCHEMA_VERSION_V2,
            expected_w_obs_s=w_obs_s,
            expected_t_settle_min_s=t_settle_min_s,
            expected_delta_max_s=delta_max_s,
            require_frozen_measured=False,
            allow_synthetic_source=True,
        )
        if not tp_ok:
            _step("invalidated_pair", f"timing_policy_handoff_failed:{','.join(tp_errs[:4])}")
            return _finish("Supply a valid v2 timing_policy_doc matching timing parameters.")
        policy_ver = 2
        policy_id = str(timing_policy_doc["policy_id"])
        num_tol_s = float(timing_policy_doc["clock_tolerances"]["numeric_consistency_tol_s"])
        sched_tol_s = float(timing_policy_doc["clock_tolerances"]["scheduling_tolerance_s"])
    if timing_mode == "qualified_workflow":
        cal_ok, cal_reasons = cal.validate_calibration_report(
            calibration_report,
            w_obs_s=w_obs_s,
            t_settle_min_s=t_settle_min_s,
            delta_max_s=delta_max_s,
            allow_synthetic_candidates=True,
        )
        if not cal_ok:
            _step("invalidated_pair", f"calibration_handoff_failed:{','.join(cal_reasons[:4])}")
            return _finish("Supply a valid F3 calibration report matching timing parameters, or use explicit_synthetic_demo mode.")
        timing_source = (
            "synthetic_calibration_candidates"
            if calibration_report.get("evidence_origin") == "synthetic"
            else "measured_calibration_candidates_unverified_in_sim"
        )
    else:
        cal_ok = False
        timing_source = "explicit_synthetic_demo_parameters"

    def _storage_gate_only(stage_id: str) -> bool:
        free_gib = adapter.free_gib(stage_id)
        gate = sg.evaluate_storage_gate(free_gib, stage_id=stage_id, completed_stages=tuple(completed_storage_stages))
        storage_checks.append({"stage_id": stage_id, "free_gib": free_gib, "ok": gate["storage_gate_ok"], "readiness": gate["readiness"]})
        if not gate["storage_gate_ok"]:
            _step("aborted_storage_floor", f"storage_gate_failed:{stage_id}")
            return False
        return True

    def _maybe_interrupt(stage_id: str) -> bool:
        if adapter.interrupt_at_stage == stage_id:
            _step("interrupted", f"interrupted_at:{stage_id}")
            return True
        return False

    # Stage 0: t0_archive_export
    if not _storage_gate_only("t0_archive_export"):
        return _finish("Preserve original baseline untouched; wait for host storage recovery.")
    if _maybe_interrupt("t0_archive_export"):
        return _finish("Interrupted before T0 archive export completed; verify original baseline intact (0 treatment actions).")
    completed_storage_stages.append("t0_archive_export")
    _step("t0_frozen", "simulated_t0_archive_and_m0_after_ok")

    # Stage 1: extract_control_volume
    if not _storage_gate_only("extract_control_volume"):
        return _finish("Preserve T0 archive; stop before Branch C extraction.")
    if _maybe_interrupt("extract_control_volume"):
        return _finish("Interrupted during control volume extraction; preserve T0 archive (0 treatment actions).")
    completed_storage_stages.append("extract_control_volume")
    _step("clones_prepared", "simulated_control_clone_ready_treatment_sequential")

    # Stage 2: start_control_container
    if not _storage_gate_only("start_control_container"):
        return _finish("Preserve T0 archive and stopped control clone.")
    if _maybe_interrupt("start_control_container"):
        return _finish("Interrupted before control container startup completed; inspect control clone (0 treatment actions).")
    _step("control_running", "simulated_control_healthy")
    clk.advance(adapter.startup_s + adapter.signin_get_s)
    c_act0 = clk()
    c_deadline = c_act0 + float(w_obs_s)
    clk.advance(max(0.0, c_deadline - clk()))
    c_stop = clk()
    c_actual_w = round(c_stop - c_act0, 4)
    clk.advance(adapter.shutdown_s)
    control_timing = {
        "t_act0_s": round(c_act0, 4),
        "t_deadline_s": round(c_deadline, 4),
        "t_stop_start_s": round(c_stop, 4),
        "actual_W_s": c_actual_w,
        "window_exceeded": c_actual_w > float(w_obs_s) + sched_tol_s,
        "post_response_settle_s": c_actual_w,
        "completed": True,
        "interrupted": False,
        **(
            {
                "policy_schema_version": 2,
                "policy_id": policy_id,
                "numeric_consistency_tol_s": num_tol_s,
                "scheduling_tolerance_s": sched_tol_s,
                "scheduling_deviation_s": round(c_stop - c_deadline, 6),
                "scheduling_oversleep_exceeded": (c_stop - c_deadline) > sched_tol_s,
            }
            if policy_ver == 2
            else {}
        ),
    }
    completed_storage_stages.append("start_control_container")
    _step("control_quiesced", "simulated_control_exit_0")

    # Stage 3: export_control_snapshot
    if not _storage_gate_only("export_control_snapshot"):
        return _finish("Control stopped; retain C1 volume and wait for disk recovery.")
    if _maybe_interrupt("export_control_snapshot"):
        return _finish("Interrupted during C1 export; retain C1 volume and re-export to new dir (0 treatment actions).")
    completed_storage_stages.append("export_control_snapshot")
    _step("control_scanned", "simulated_c1_scan_ok_no_delete")

    # EXPLICIT PRE-TREATMENT CONTROL QUALIFICATION GATE (prevents DELETE on broken T0/C1!)
    control_gate = ev.validate_control_gate(adapter.t0_bundle, adapter.c1_bundle, expected_registry=expected_registry)
    if not control_gate["control_valid"]:
        _step("invalidated_control", f"control_gate_failed:{','.join(control_gate['reasons'])}")
        return _finish("Baseline or control failed mandatory gate; Branch D stopped with 0 treatment actions.")

    # Stage 4: extract_treatment_volume
    if not _storage_gate_only("extract_treatment_volume"):
        return _finish("Retain T0 and C1; do not start Branch D.")
    if _maybe_interrupt("extract_treatment_volume"):
        return _finish("Interrupted before treatment clone ready; retain T0/C1 (0 treatment actions).")
    completed_storage_stages.append("extract_treatment_volume")

    # Stage 5: start_treatment_container
    if not _storage_gate_only("start_treatment_container"):
        return _finish("Retain T0, C1, and stopped treatment clone.")
    if _maybe_interrupt("start_treatment_container"):
        return _finish("Interrupted before treatment container startup completed; retain T0/C1 (0 treatment actions).")
    _step("treatment_running", "simulated_treatment_healthy")

    # Explicit authorization boundary BEFORE Branch D's single DELETE.
    if not isinstance(authorization_token, str) or not authorization_token.strip():
        _step("authorization_refused", "missing_explicit_delete_authorization")
        return _finish("Refused single DELETE without explicit authorization token (0 treatment actions).")

    clk.advance(adapter.startup_s + adapter.signin_get_s)
    d_act0 = clk()
    d_deadline = d_act0 + float(w_obs_s)
    d_req_start = clk()
    resp = adapter.delete_file()
    clk.advance(max(0.0, float(resp.latency_s)))
    d_req_end = clk()
    delete_outcome, reconciliation_required, next_action_state = classify_simulated_delete_response(resp)
    _step(next_action_state, f"simulated_delete:{resp.kind}")

    target_stop = max(d_deadline, d_req_end + float(t_settle_min_s))
    # Prospective v2.1 rule: action-completion deadline checked against numeric tolerance,
    # NEVER widened by scheduling_tolerance_s (which covers OS wake overshoot only).
    action_deadline_exceeded = (d_req_end + float(t_settle_min_s)) > (d_deadline + num_tol_s)
    window_exceeded = action_deadline_exceeded
    clk.advance(max(0.0, target_stop - clk()))
    d_stop = clk()
    d_settle = round(d_stop - d_req_end, 4)
    d_actual_w = round(d_stop - d_act0, 4)
    clk.advance(adapter.shutdown_s)
    treatment_timing = {
        "t_act0_s": round(d_act0, 4),
        "t_deadline_s": round(d_deadline, 4),
        "t_req_start_s": round(d_req_start, 4),
        "t_req_end_s": round(d_req_end, 4),
        "t_stop_start_s": round(d_stop, 4),
        "actual_W_s": d_actual_w,
        "window_exceeded": window_exceeded,
        "post_response_settle_s": d_settle,
        "completed": True,
        "interrupted": False,
        **(
            {
                "policy_schema_version": 2,
                "policy_id": policy_id,
                "numeric_consistency_tol_s": num_tol_s,
                "scheduling_tolerance_s": sched_tol_s,
                "scheduling_deviation_s": round(d_stop - target_stop, 6),
                "action_deadline_exceeded": action_deadline_exceeded,
                "scheduling_oversleep_exceeded": (d_stop - target_stop) > sched_tol_s,
            }
            if policy_ver == 2
            else {}
        ),
    }
    completed_storage_stages.append("start_treatment_container")
    _step("treatment_quiesced", "simulated_treatment_exit_0")

    # Stage 6: export_treatment_snapshot
    if not _storage_gate_only("export_treatment_snapshot"):
        return _finish("Treatment container stopped; retain D1 volume and journal. Do NOT retry DELETE.")
    if _maybe_interrupt("export_treatment_snapshot"):
        return _finish("Interrupted post-DELETE during D1 export; retain D1 volume and journal; do NOT retry DELETE.")
    completed_storage_stages.append("export_treatment_snapshot")
    _step("treatment_scanned", "simulated_d1_scan_ok_never_qualify_baseline")

    # Stage 7: offline_scan_and_audit
    if not _storage_gate_only("offline_scan_and_audit"):
        return _finish("Volumes stopped and preserved; wait for disk recovery before offline audit. Do NOT retry DELETE.")
    if _maybe_interrupt("offline_scan_and_audit"):
        return _finish("Interrupted before final offline audit; all volumes preserved; do NOT retry DELETE.")

    eval_report = ev.evaluate_matched_pair(
        pair_id,
        adapter.t0_bundle,
        adapter.c1_bundle,
        adapter.d1_bundle,
        t0_qualified=True,
        source_immutability_ok=adapter.source_unchanged_at_end,
        clones_verified=True,
        expected_registry=expected_registry,
        forced_evidence_origin="synthetic",
        control_timing=control_timing,
        treatment_timing=treatment_timing,
        w_obs_s=w_obs_s,
        t_settle_min_s=t_settle_min_s,
        delta_max_s=delta_max_s,
        **(
            {
                "numeric_consistency_tol_s": num_tol_s,
                "scheduling_tolerance_s": sched_tol_s,
                "expected_policy_schema_version": 2,
                "expected_policy_id": policy_id,
            }
            if policy_ver == 2
            else {}
        ),
        delete_outcome=delete_outcome,
        over_deletion_evidence=over_deletion_evidence,
        statistical_unit_meta=statistical_unit_meta,
    )
    completed_storage_stages.append("offline_scan_and_audit")

    if not adapter.source_unchanged_at_end:
        _step("invalidated_pair", "original_baseline_m0_changed_post_pair")
        return _finish("Original baseline mutated post-pair; pair invalidated for attribution. Do NOT retry DELETE.")

    _step("source_rechecked", "simulated_m0_unchanged")
    _step("evaluated", f"evaluation_status:{eval_report['overall_status']}")
    guidance = (
        "Manual reconciliation required before interpreting uncertain/partial DELETE; do NOT retry."
        if reconciliation_required
        else None
    )
    return _finish(guidance)
