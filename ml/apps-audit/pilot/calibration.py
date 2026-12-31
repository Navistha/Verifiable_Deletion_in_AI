"""Offline non-deletion timing calibration model, validator, and coherent timing checks (ML1 P05F3 v4).

Python 3.11 standard library only. Uses synthetic or externally supplied monotonic timing
samples only — NEVER runs Docker, sends HTTP requests, sleeps in real time, or freezes real
experimental parameters from synthetic data.

Calibration heuristic limitation:
- Linear `p95` on very small pilot samples (e.g., `n=3`) interpolates near the sample maximum
  and is strictly a **provisional pilot sizing heuristic**, NOT a validated tail quantile.
- Non-deletion calibration does NOT measure `DELETE` latency and does NOT prove asynchronous
  background completion. Empty hook tables never prove all background work stopped.
"""
from __future__ import annotations

import dataclasses
import math
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

CAL_FORMAT = "ml1-p05-calibration"
CAL_SCHEMA_VERSION = 4

VALID_ORIGINS = frozenset({"synthetic", "measured", "mixed", "unknown"})

DEFAULT_MIN_SAMPLES = 3
DEFAULT_SETTLE_HEADROOM_FACTOR = 2.0
DEFAULT_MIN_SETTLE_FLOOR_S = 5.0
DEFAULT_OBS_BUFFER_S = 10.0
DEFAULT_MIN_SKEW_TOLERANCE_S = 2.0
DEFAULT_HTTP_TIMEOUT_MIN_S = 15.0
DEFAULT_HTTP_TIMEOUT_FACTOR = 3.0
DEFAULT_CLOCK_TOLERANCE_S = 0.001
DEFAULT_NUMERIC_CONSISTENCY_TOL_S = 0.001
MAX_NUMERIC_CONSISTENCY_TOL_S = 0.01
MAX_SCHEDULING_TOLERANCE_S = 0.25


def _is_finite_num(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def _is_finite_pos(value: Any) -> bool:
    return _is_finite_num(value) and float(value) > 0.0


def _is_hex64(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


EVALUATION_RULE_REVISION = "v2.1-strict-action-deadline"


def _extract_policy_schema_version(timing: Any) -> int | None:
    if not isinstance(timing, Mapping):
        return None
    if "policy_schema_version" not in timing or timing["policy_schema_version"] is None:
        return 1
    ver = timing["policy_schema_version"]
    if isinstance(ver, bool) or not isinstance(ver, int) or ver not in (1, 2):
        return None
    return ver


def _is_finite_non_neg(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value)) and float(value) >= 0.0


def _is_strict_non_neg_int(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and value >= 0


@dataclasses.dataclass(frozen=True)
class CalibrationSample:
    sample_id: str
    branch_role: str  # "control_clone" or "disposable_clone"
    startup_s: float
    signin_s: float
    get_file_s: float
    shutdown_s: float
    healthcheck_interval_s: float = 15.0
    post_action_idle_s: float = 0.0
    completed: bool = False
    interrupted: bool = False
    evidence_origin: str = "synthetic"  # "synthetic" | "measured" | "unknown"
    provenance_ref: str | None = None
    functions_table_rows: int | None = 0
    webhook_table_rows: int | None = 0


class MonotonicRecorder:
    """Injectable-clock monotonic span recorder rejecting regressions, non-numerics, duplicates, and unclosed spans."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._active: dict[str, float] = {}
        self._spans: dict[str, float] = {}
        self._last_t: float | None = None

    def _tick(self) -> float:
        raw = self._clock()
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            raise ValueError("monotonic clock returned non-numeric value")
        now = float(raw)
        if not math.isfinite(now):
            raise ValueError("monotonic clock returned non-finite value")
        if self._last_t is not None and now < self._last_t:
            raise ValueError("monotonic clock regression detected")
        self._last_t = now
        return now

    def start(self, span_name: str) -> float:
        if not isinstance(span_name, str) or not span_name:
            raise ValueError("span_name must be a non-empty string")
        if span_name in self._active or span_name in self._spans:
            raise ValueError(f"duplicate span name: {span_name}")
        t0 = self._tick()
        self._active[span_name] = t0
        return t0

    def stop(self, span_name: str) -> float:
        if span_name not in self._active:
            raise ValueError(f"span not started: {span_name}")
        t1 = self._tick()
        elapsed = t1 - self._active.pop(span_name)
        if elapsed < 0.0:
            raise ValueError("negative span duration")
        self._spans[span_name] = round(elapsed, 6)
        return self._spans[span_name]

    def summary(self) -> dict[str, Any]:
        return {
            "complete": len(self._active) == 0,
            "unclosed_spans": sorted(self._active),
            "spans_s": dict(self._spans),
        }


def _validate_sample(sample: Any, seen_ids: set[str]) -> list[str]:
    errs: list[str] = []
    if not isinstance(sample, CalibrationSample):
        return ["invalid_sample_type"]
    if not isinstance(sample.sample_id, str) or not sample.sample_id.strip():
        errs.append("invalid_sample_id")
    elif sample.sample_id in seen_ids:
        errs.append("duplicate_sample_id")
    else:
        seen_ids.add(sample.sample_id)

    if sample.branch_role not in ("control_clone", "disposable_clone"):
        errs.append("invalid_branch_role")
    if not isinstance(sample.completed, bool) or not isinstance(sample.interrupted, bool):
        errs.append("invalid_completion_flags")
    elif sample.interrupted:
        errs.append("sample_interrupted")
    elif not sample.completed:
        errs.append("sample_incomplete")
    if sample.evidence_origin not in ("synthetic", "measured", "unknown"):
        errs.append("invalid_evidence_origin")
    elif sample.evidence_origin == "measured":
        if not isinstance(sample.provenance_ref, str) or not sample.provenance_ref.strip():
            errs.append("measured_sample_missing_provenance_ref")

    for fname in ("startup_s", "signin_s", "get_file_s", "shutdown_s", "healthcheck_interval_s", "post_action_idle_s"):
        if not _is_finite_non_neg(getattr(sample, fname)):
            errs.append(f"invalid_{fname}")
    for hname in ("functions_table_rows", "webhook_table_rows"):
        hv = getattr(sample, hname)
        if hv is not None and not _is_strict_non_neg_int(hv):
            errs.append(f"invalid_{hname}")
    return errs


def _classify_origin_set(origins: Sequence[str]) -> str:
    if not origins:
        return "unknown"
    uniq = set(origins)
    if uniq == {"measured"}:
        return "measured"
    if uniq == {"synthetic"}:
        return "synthetic"
    if uniq == {"unknown"}:
        return "unknown"
    return "mixed"


def _percentile_linear(values: Sequence[float], q: float) -> float:
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = q * (len(ordered) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (pos - lo) * (ordered[hi] - ordered[lo])


def evaluate_calibration(
    samples: Any,
    *,
    min_samples: int = DEFAULT_MIN_SAMPLES,
    settle_headroom_factor: float = DEFAULT_SETTLE_HEADROOM_FACTOR,
    min_settle_floor_s: float = DEFAULT_MIN_SETTLE_FLOOR_S,
    obs_buffer_s: float = DEFAULT_OBS_BUFFER_S,
    min_skew_tolerance_s: float = DEFAULT_MIN_SKEW_TOLERANCE_S,
    http_timeout_min_s: float = DEFAULT_HTTP_TIMEOUT_MIN_S,
) -> dict[str, Any]:
    """Validate non-deletion timing samples and derive provisional pilot candidate parameters."""
    base = {
        "format": CAL_FORMAT,
        "schema_version": CAL_SCHEMA_VERSION,
        "provisional": True,
        "measures_delete_latency": False,
        "proves_async_completion": False,
        "empty_hooks_do_not_prove_completion": True,
        "heuristic_limitation": "small_sample_p95_is_pilot_sizing_heuristic_not_tail_bound",
    }
    if not isinstance(samples, (list, tuple)):
        return {**base, "status": "invalid_input", "evidence_origin": "unknown", "synthetic_only": False, "not_real_calibration": True, "measured_provenance_verified": False, "provenance_refs": [], "min_samples_used": None, "valid_sample_count": 0, "rejected_sample_count": 0, "rejected_samples": [], "candidate_parameters": None, "reasons": ["invalid_samples_container"]}
    if (
        isinstance(min_samples, bool) or not isinstance(min_samples, int) or min_samples < 2
        or not _is_finite_non_neg(settle_headroom_factor) or float(settle_headroom_factor) < 1.0
        or not _is_finite_non_neg(min_settle_floor_s)
        or not _is_finite_non_neg(obs_buffer_s)
        or not _is_finite_non_neg(min_skew_tolerance_s)
        or not _is_finite_non_neg(http_timeout_min_s)
    ):
        return {**base, "status": "invalid_policy", "evidence_origin": "unknown", "synthetic_only": False, "not_real_calibration": True, "measured_provenance_verified": False, "provenance_refs": [], "min_samples_used": None, "valid_sample_count": 0, "rejected_sample_count": 0, "rejected_samples": [], "candidate_parameters": None, "reasons": ["invalid_calibration_policy"]}

    seen_ids: set[str] = set()
    valid: list[CalibrationSample] = []
    rejected: list[dict[str, Any]] = []
    for idx, s in enumerate(samples):
        errs = _validate_sample(s, seen_ids)
        if errs:
            rejected.append({"index": idx, "sample_id": s.sample_id if isinstance(s, CalibrationSample) and isinstance(s.sample_id, str) else None, "errors": errs})
        else:
            valid.append(s)

    origin = _classify_origin_set([s.evidence_origin for s in valid])
    prov_refs = sorted({s.provenance_ref.strip() for s in valid if isinstance(s.provenance_ref, str) and s.provenance_ref.strip()})
    meas_verified = origin == "measured" and len(prov_refs) >= 1 and len(valid) >= min_samples

    if len(valid) < min_samples:
        return {
            **base,
            "status": "insufficient_samples",
            "evidence_origin": origin,
            "synthetic_only": origin == "synthetic",
            "not_real_calibration": origin != "measured",
            "measured_provenance_verified": False,
            "provenance_refs": prov_refs,
            "min_samples_used": min_samples,
            "valid_sample_count": len(valid),
            "rejected_sample_count": len(rejected),
            "rejected_samples": rejected,
            "candidate_parameters": None,
            "reasons": ["insufficient_valid_calibration_samples"] + (["rejected_samples_present"] if rejected else []),
        }
    if origin in ("mixed", "unknown"):
        return {
            **base,
            "status": f"rejected_origin_{origin}",
            "evidence_origin": origin,
            "synthetic_only": False,
            "not_real_calibration": True,
            "measured_provenance_verified": False,
            "provenance_refs": prov_refs,
            "min_samples_used": min_samples,
            "valid_sample_count": len(valid),
            "rejected_sample_count": len(rejected),
            "rejected_samples": rejected,
            "candidate_parameters": None,
            "reasons": [f"calibration_origin_{origin}_cannot_derive_parameters"],
        }

    startup_vals = [float(s.startup_s) for s in valid]
    signin_vals = [float(s.signin_s) for s in valid]
    get_vals = [float(s.get_file_s) for s in valid]
    shutdown_vals = [float(s.shutdown_s) for s in valid]
    action_proxy_vals = [float(s.signin_s) + float(s.get_file_s) for s in valid]

    p95_startup = _percentile_linear(startup_vals, 0.95)
    p95_get = _percentile_linear(get_vals, 0.95)
    p95_shutdown = _percentile_linear(shutdown_vals, 0.95)
    p95_proxy = _percentile_linear(action_proxy_vals, 0.95)
    max_hc = max(float(s.healthcheck_interval_s) for s in valid)

    t_settle_min = round(max(float(min_settle_floor_s), p95_proxy * float(settle_headroom_factor)), 3)
    w_obs = round(max(max_hc, p95_proxy) + t_settle_min + float(obs_buffer_s), 3)
    delta_max = round(max(float(min_skew_tolerance_s), p95_shutdown * 0.5), 3)
    http_timeout = round(max(float(http_timeout_min_s), p95_get * DEFAULT_HTTP_TIMEOUT_FACTOR), 3)

    hooks_observed = any((s.functions_table_rows or 0) > 0 or (s.webhook_table_rows or 0) > 0 for s in valid)
    hooks_unknown = any(s.functions_table_rows is None or s.webhook_table_rows is None for s in valid)

    return {
        **base,
        "status": "provisional_candidates_computed",
        "evidence_origin": origin,
        "synthetic_only": origin == "synthetic",
        "not_real_calibration": not meas_verified,
        "measured_provenance_verified": meas_verified,
        "provenance_refs": prov_refs,
        "min_samples_used": min_samples,
        "async_hooks_observed": hooks_observed,
        "hook_counts_incomplete": hooks_unknown,
        "valid_sample_count": len(valid),
        "rejected_sample_count": len(rejected),
        "rejected_samples": rejected,
        "observed_stats_s": {
            "startup_p95_s": round(p95_startup, 3),
            "signin_p95_s": round(_percentile_linear(signin_vals, 0.95), 3),
            "get_file_p95_s": round(p95_get, 3),
            "shutdown_p95_s": round(p95_shutdown, 3),
            "max_healthcheck_interval_s": round(max_hc, 3),
        },
        "candidate_parameters": {
            "W_obs_s": w_obs,
            "t_settle_min_s": t_settle_min,
            "delta_max_s": delta_max,
            "http_timeout_s": http_timeout,
            "basis": "non_deletion_p95_plus_explicit_headroom",
            "freeze_permitted": meas_verified,
            "requires_owner_freeze_before_branch_c": True,
        },
        "reasons": (
            (["rejected_samples_present"] if rejected else [])
            + (["async_hooks_detected"] if hooks_observed else [])
            + (["hook_counts_unknown"] if hooks_unknown else [])
            + (["synthetic_samples_not_real_calibration"] if origin == "synthetic" else [])
        ),
    }


def validate_calibration_report(
    cal_report: Any,
    *,
    w_obs_s: Any = None,
    t_settle_min_s: Any = None,
    delta_max_s: Any = None,
    allow_synthetic_candidates: bool = False,
) -> tuple[bool, list[str]]:
    """Strictly validate an F3 `ml1-p05-calibration` v3 report and parameter parity."""
    errs: list[str] = []
    if not isinstance(cal_report, Mapping):
        return False, ["calibration_report_missing_or_invalid"]
    if cal_report.get("format") != CAL_FORMAT or cal_report.get("schema_version") != CAL_SCHEMA_VERSION:
        errs.append("calibration_report_unsupported_schema")
    if cal_report.get("status") != "provisional_candidates_computed":
        errs.append("calibration_report_status_invalid")
    if cal_report.get("provisional") is not True:
        errs.append("calibration_provisional_flag_invalid")
    if cal_report.get("measures_delete_latency") is not False:
        errs.append("calibration_measures_delete_flag_invalid")
    if cal_report.get("proves_async_completion") is not False:
        errs.append("calibration_async_flag_invalid")
    if cal_report.get("empty_hooks_do_not_prove_completion") is not True:
        errs.append("calibration_hook_warning_flag_invalid")

    origin = cal_report.get("evidence_origin")
    if origin not in ("synthetic", "measured"):
        errs.append("calibration_origin_not_usable")
    elif origin == "synthetic" and not allow_synthetic_candidates:
        errs.append("calibration_synthetic_not_permitted")

    synth_only = cal_report.get("synthetic_only")
    not_real = cal_report.get("not_real_calibration")
    meas_ver = cal_report.get("measured_provenance_verified")
    prov_refs = cal_report.get("provenance_refs")
    if origin == "synthetic":
        if synth_only is not True or not_real is not True or meas_ver is not False:
            errs.append("calibration_synthetic_origin_flags_contradictory")
    elif origin == "measured":
        if (
            synth_only is not False
            or not_real is not False
            or meas_ver is not True
            or not isinstance(prov_refs, list)
            or not any(isinstance(r, str) and r.strip() for r in prov_refs)
        ):
            errs.append("calibration_measured_origin_unverified")

    valid_cnt = cal_report.get("valid_sample_count")
    min_used = cal_report.get("min_samples_used")
    if not _is_strict_non_neg_int(min_used) or min_used < 2:
        errs.append("calibration_min_samples_invalid")
    if not _is_strict_non_neg_int(valid_cnt) or (_is_strict_non_neg_int(min_used) and valid_cnt < min_used):
        errs.append("calibration_valid_sample_count_insufficient")

    params = cal_report.get("candidate_parameters")
    if not isinstance(params, Mapping):
        errs.append("calibration_candidate_parameters_missing")
    else:
        for pk in ("W_obs_s", "t_settle_min_s", "delta_max_s", "http_timeout_s"):
            if not _is_finite_non_neg(params.get(pk)):
                errs.append(f"calibration_param_invalid:{pk}")
        if _is_finite_non_neg(params.get("W_obs_s")) and _is_finite_non_neg(params.get("t_settle_min_s")):
            if float(params["W_obs_s"]) < float(params["t_settle_min_s"]):
                errs.append("calibration_w_obs_less_than_settle")
        fp = params.get("freeze_permitted")
        if origin == "synthetic" and fp is not False:
            errs.append("calibration_synthetic_freeze_permitted_forbidden")
        elif origin == "measured" and fp is not True:
            errs.append("calibration_measured_freeze_flag_contradictory")

        for supplied, pk in ((w_obs_s, "W_obs_s"), (t_settle_min_s, "t_settle_min_s"), (delta_max_s, "delta_max_s")):
            if supplied is not None:
                if not _is_finite_non_neg(supplied) or not _is_finite_non_neg(params.get(pk)):
                    errs.append(f"calibration_param_mismatch:{pk}")
                elif abs(float(supplied) - float(params[pk])) > 1e-6:
                    errs.append(f"calibration_param_mismatch:{pk}")

    return len(errs) == 0, errs


def _check_branch_timing_coherence(
    timing: Any,
    role: str,
    w_obs_s: float,
    t_settle_min_s: float,
    numeric_tol: float,
    sched_tol: float,
    *,
    policy_version: int = 1,
) -> tuple[float | None, bool | None, bool | None, float | None, list[str]]:
    errs: list[str] = []
    if not isinstance(timing, Mapping):
        return None, None, None, None, [f"{role}_timing_missing_or_invalid"]
    if "interrupted" not in timing or not isinstance(timing["interrupted"], bool):
        return None, None, None, None, [f"{role}_timing_interrupted_missing_or_not_bool"]
    if timing["interrupted"] is True:
        errs.append(f"{role}_timing_interrupted")
    if "completed" not in timing or timing["completed"] is not True:
        return None, None, None, None, errs + [f"{role}_timing_incomplete_or_missing"]

    req = ("t_act0_s", "t_deadline_s", "t_stop_start_s", "actual_W_s", "post_response_settle_s", "window_exceeded")
    if role == "treatment":
        req = req + ("t_req_start_s", "t_req_end_s")
    if policy_version == 2:
        req = req + ("scheduling_deviation_s", "scheduling_oversleep_exceeded")
    if any(k not in timing for k in req):
        return None, None, None, None, errs + [f"{role}_timing_missing_required_fields"]

    num_keys = [k for k in req if k not in ("window_exceeded", "scheduling_oversleep_exceeded", "scheduling_deviation_s")]
    if any(not _is_finite_non_neg(timing[k]) for k in num_keys):
        return None, None, None, None, errs + [f"{role}_timing_invalid_numeric"]
    exceeded = timing["window_exceeded"]
    if not isinstance(exceeded, bool):
        return None, None, None, None, errs + [f"{role}_timing_window_exceeded_not_bool"]

    t_act0 = float(timing["t_act0_s"])
    t_deadline = float(timing["t_deadline_s"])
    t_stop = float(timing["t_stop_start_s"])
    actual_w = float(timing["actual_W_s"])
    settle = float(timing["post_response_settle_s"])

    # Timestamp arithmetic, early-stop, and minimum-settling checks ALWAYS use numeric_tol!
    if abs((t_act0 + w_obs_s) - t_deadline) > numeric_tol:
        errs.append(f"{role}_deadline_mismatch_w_obs")
    if t_stop + numeric_tol < t_act0:
        errs.append(f"{role}_stop_before_act0")
    if abs((t_stop - t_act0) - actual_w) > numeric_tol:
        errs.append(f"{role}_actual_w_inconsistent_with_timestamps")
    if settle > actual_w + numeric_tol:
        errs.append(f"{role}_settle_exceeds_elapsed_window")
    if actual_w + numeric_tol < w_obs_s:
        errs.append(f"{role}_stopped_before_common_deadline")
    if settle + numeric_tol < t_settle_min_s:
        errs.append(f"{role}_insufficient_post_response_settle")

    oversleep_exceeded: bool | None = None
    sched_dev_val: float | None = None

    if role == "control":
        target_stop = t_deadline
        expected_exceeded = actual_w > (w_obs_s + sched_tol)
        if exceeded != expected_exceeded:
            errs.append("control_window_exceeded_flag_contradicts_timestamps")
        if abs(settle - actual_w) > numeric_tol:
            errs.append("control_settle_inconsistent_with_actual_w")
        expected_oversleep = (t_stop - target_stop) > sched_tol
    else:
        t_rs = float(timing["t_req_start_s"])
        t_re = float(timing["t_req_end_s"])
        if not (t_act0 <= t_rs + numeric_tol and t_rs <= t_re + numeric_tol and t_re <= t_stop + numeric_tol):
            errs.append("treatment_request_timestamps_out_of_order")
        if abs((t_stop - t_re) - settle) > numeric_tol:
            errs.append("treatment_settle_inconsistent_with_req_end")
        target_stop = max(t_deadline, t_re + t_settle_min_s)
        # Prospective v2.1 rule: scheduling tolerance covers OS wake overshoot ONLY and
        # MUST NOT silently extend the predeclared action-completion horizon
        # (t_req_end + t_settle_min_s <= t_deadline + numeric_tol).
        expected_exceeded = (t_re + t_settle_min_s) > (t_deadline + numeric_tol)
        if exceeded != expected_exceeded:
            errs.append("treatment_window_exceeded_flag_contradicts_timestamps")
        expected_oversleep = (t_stop - target_stop) > sched_tol
        if policy_version == 2 and "action_deadline_exceeded" in timing:
            raw_ade = timing["action_deadline_exceeded"]
            if not isinstance(raw_ade, bool):
                errs.append("treatment_action_deadline_exceeded_not_bool")
            elif raw_ade != expected_exceeded:
                errs.append("treatment_action_deadline_flag_contradicts_timestamps")

    if policy_version == 2:
        raw_over = timing["scheduling_oversleep_exceeded"]
        raw_dev = timing["scheduling_deviation_s"]
        if not isinstance(raw_over, bool):
            errs.append(f"{role}_scheduling_oversleep_not_bool")
            oversleep_exceeded = None
        else:
            oversleep_exceeded = raw_over
            if raw_over != expected_oversleep:
                errs.append(f"{role}_scheduling_oversleep_flag_contradicts_timestamps")
        if not _is_finite_num(raw_dev):
            errs.append(f"{role}_scheduling_deviation_invalid")
            sched_dev_val = None
        else:
            sched_dev_val = round(float(raw_dev), 6)
            expected_dev = t_stop - target_stop
            if abs(float(raw_dev) - expected_dev) > numeric_tol:
                errs.append(f"{role}_scheduling_deviation_inconsistent_with_timestamps")
    else:
        oversleep_exceeded = expected_oversleep
        sched_dev_val = round(t_stop - target_stop, 6)

    return actual_w, exceeded, oversleep_exceeded, sched_dev_val, errs


def assess_timing_comparability(
    control_timing: Any,
    treatment_timing: Any,
    *,
    w_obs_s: Any,
    t_settle_min_s: Any,
    delta_max_s: Any,
    clock_tolerance_s: Any = DEFAULT_CLOCK_TOLERANCE_S,
    numeric_consistency_tol_s: Any = None,
    scheduling_tolerance_s: Any = None,
    expected_policy_schema_version: int | None = None,
    expected_policy_id: str | None = None,
    expected_policy_sha256: str | None = None,
) -> dict[str, Any]:
    """Validate monotonic timestamp coherence and compare Branch C vs Branch D.

    Supports both legacy v1 timing records (single `clock_tolerance_s` semantics preserved
    verbatim) and v2 timing records (separating `numeric_consistency_tol_s` from
    `scheduling_tolerance_s`, never widening `delta_max_s` or shrinking `t_settle_min_s`,
    and refusing mixed policy versions or policy mismatches).
    """
    if (
        not _is_finite_non_neg(w_obs_s)
        or not _is_finite_non_neg(t_settle_min_s)
        or not _is_finite_non_neg(delta_max_s)
        or not _is_finite_non_neg(clock_tolerance_s)
        or (numeric_consistency_tol_s is not None and not _is_finite_pos(numeric_consistency_tol_s))
        or (scheduling_tolerance_s is not None and not _is_finite_pos(scheduling_tolerance_s))
    ):
        return {
            "timing_status": "inconclusive",
            "timing_matched": None,
            "window_exceeded": None,
            "actual_W_C_s": None,
            "actual_W_D_s": None,
            "actual_skew_s": None,
            "abs_skew_s": None,
            "clock_tolerance_s": None,
            "reasons": ["invalid_timing_parameters"],
        }

    w_obs = float(w_obs_s)
    t_settle = float(t_settle_min_s)
    d_max = float(delta_max_s)
    legacy_tol = float(clock_tolerance_s)

    c_ver = _extract_policy_schema_version(control_timing)
    d_ver = _extract_policy_schema_version(treatment_timing)
    if c_ver is None or d_ver is None:
        return {
            "timing_status": "inconclusive",
            "timing_matched": None,
            "window_exceeded": None,
            "actual_W_C_s": None,
            "actual_W_D_s": None,
            "actual_skew_s": None,
            "abs_skew_s": None,
            "clock_tolerance_s": legacy_tol,
            "reasons": ["invalid_policy_schema_version"],
        }

    meta_reasons: list[str] = []
    if c_ver != d_ver:
        meta_reasons.append("mixed_policy_version")
    if expected_policy_schema_version is not None and (c_ver != expected_policy_schema_version or d_ver != expected_policy_schema_version):
        meta_reasons.append("policy_schema_version_mismatch")

    def _branch_tols(timing: Mapping[str, Any], ver: int) -> tuple[float | None, float | None, list[str]]:
        b_errs: list[str] = []
        if ver == 1:
            return legacy_tol, legacy_tol, b_errs
        nt = timing.get("numeric_consistency_tol_s")
        st = timing.get("scheduling_tolerance_s")
        if not _is_finite_pos(nt) or float(nt) > MAX_NUMERIC_CONSISTENCY_TOL_S:
            b_errs.append("invalid_numeric_consistency_tol_s")
            nt_f: float | None = None
        else:
            nt_f = float(nt)
        if not _is_finite_pos(st) or float(st) > MAX_SCHEDULING_TOLERANCE_S or float(st) >= min(d_max, t_settle):
            b_errs.append("invalid_scheduling_tolerance_s")
            st_f: float | None = None
        else:
            st_f = float(st)
        if nt_f is not None and st_f is not None and st_f < nt_f:
            b_errs.append("scheduling_tolerance_below_numeric_consistency_tol")
        return nt_f, st_f, b_errs

    c_nt, c_st, c_tol_errs = _branch_tols(control_timing, c_ver)
    d_nt, d_st, d_tol_errs = _branch_tols(treatment_timing, d_ver)
    if c_nt is None or c_st is None or d_nt is None or d_st is None:
        return {
            "timing_status": "inconclusive",
            "timing_matched": None,
            "window_exceeded": None,
            "actual_W_C_s": None,
            "actual_W_D_s": None,
            "actual_skew_s": None,
            "abs_skew_s": None,
            "clock_tolerance_s": legacy_tol,
            "reasons": meta_reasons + c_tol_errs + d_tol_errs,
        }

    meta_reasons.extend(c_tol_errs + d_tol_errs)

    if c_ver == 2 and d_ver == 2:
        c_pid = control_timing.get("policy_id")
        d_pid = treatment_timing.get("policy_id")
        if not isinstance(c_pid, str) or not c_pid.strip() or not isinstance(d_pid, str) or not d_pid.strip():
            meta_reasons.append("timing_policy_id_missing")
        elif c_pid != d_pid:
            meta_reasons.append("timing_policy_id_mismatch")
        elif expected_policy_id is not None and c_pid != expected_policy_id:
            meta_reasons.append("timing_policy_id_mismatch")

        c_sha = control_timing.get("policy_sha256")
        d_sha = treatment_timing.get("policy_sha256")
        if c_sha is not None or d_sha is not None or expected_policy_sha256 is not None:
            if not _is_hex64(c_sha) or not _is_hex64(d_sha):
                meta_reasons.append("timing_policy_sha256_mismatch")
            elif c_sha != d_sha:
                meta_reasons.append("timing_policy_sha256_mismatch")
            elif expected_policy_sha256 is not None and c_sha != expected_policy_sha256:
                meta_reasons.append("timing_policy_sha256_mismatch")

        if abs(c_nt - d_nt) > 1e-12 or abs(c_st - d_st) > 1e-12:
            meta_reasons.append("timing_policy_tolerance_mismatch")
        if numeric_consistency_tol_s is not None and abs(c_nt - float(numeric_consistency_tol_s)) > 1e-12:
            meta_reasons.append("timing_policy_tolerance_mismatch")
        if scheduling_tolerance_s is not None and abs(c_st - float(scheduling_tolerance_s)) > 1e-12:
            meta_reasons.append("timing_policy_tolerance_mismatch")
        eff_policy_ver: int | None = 2
        eff_policy_id: str | None = c_pid if (isinstance(c_pid, str) and c_pid == d_pid) else None
        eff_num_tol = c_nt
        eff_sched_tol = c_st
    else:
        eff_policy_ver = 1 if (c_ver == 1 and d_ver == 1) else None
        eff_policy_id = None
        eff_num_tol = min(c_nt, d_nt)
        eff_sched_tol = min(c_st, d_st)
        if expected_policy_id is not None:
            meta_reasons.append("timing_policy_id_mismatch")
        if expected_policy_sha256 is not None:
            meta_reasons.append("timing_policy_sha256_mismatch")

    wc, c_exc, c_over, c_dev, c_errs = _check_branch_timing_coherence(
        control_timing, "control", w_obs, t_settle, c_nt, c_st, policy_version=c_ver
    )
    wd, d_exc, d_over, d_dev, d_errs = _check_branch_timing_coherence(
        treatment_timing, "treatment", w_obs, t_settle, d_nt, d_st, policy_version=d_ver
    )
    if wc is None or wd is None:
        return {
            "timing_status": "inconclusive",
            "timing_matched": None,
            "window_exceeded": d_exc,
            "actual_W_C_s": None if wc is None else round(wc, 4),
            "actual_W_D_s": None if wd is None else round(wd, 4),
            "actual_skew_s": None,
            "abs_skew_s": None,
            "clock_tolerance_s": eff_sched_tol,
            "numeric_consistency_tol_s": eff_num_tol,
            "scheduling_tolerance_s": eff_sched_tol,
            "policy_schema_version": eff_policy_ver,
            "policy_id": eff_policy_id,
            "reasons": meta_reasons + c_errs + d_errs,
        }

    skew = round(wd - wc, 4)
    abs_skew = round(abs(skew), 4)
    reasons = meta_reasons + c_errs + d_errs
    if c_exc:
        reasons.append("control_window_exceeded")
    if c_ver == 2 and c_over:
        reasons.append("control_scheduling_oversleep_exceeded")
    if d_exc:
        reasons.append("window_exceeded")
    if d_ver == 2 and d_over:
        reasons.append("treatment_scheduling_oversleep_exceeded")
    # Inter-branch skew ALWAYS checked against delta_max_s + eff_num_tol (NEVER widened by scheduling_tolerance_s!).
    if abs_skew > d_max + eff_num_tol:
        reasons.append("skew_exceeded_delta_max")

    matched = len(reasons) == 0
    out: dict[str, Any] = {
        "timing_status": "timing_matched" if matched else "timing_unmatched",
        "timing_matched": matched,
        "window_exceeded": d_exc,
        "actual_W_C_s": round(wc, 4),
        "actual_W_D_s": round(wd, 4),
        "actual_skew_s": skew,
        "abs_skew_s": abs_skew,
        "W_obs_s": w_obs,
        "t_settle_min_s": t_settle,
        "delta_max_s": d_max,
        "clock_tolerance_s": eff_sched_tol,
        "reasons": reasons,
    }
    if c_ver == 2 or d_ver == 2:
        out.update({
            "policy_schema_version": eff_policy_ver,
            "policy_id": eff_policy_id,
            "evaluation_rule_revision": EVALUATION_RULE_REVISION,
            "numeric_consistency_tol_s": eff_num_tol,
            "scheduling_tolerance_s": eff_sched_tol,
            "control_scheduling_deviation_s": c_dev,
            "treatment_scheduling_deviation_s": d_dev,
            "control_window_exceeded": c_exc,
            "treatment_window_exceeded": d_exc,
            "action_deadline_exceeded": d_exc,
            "control_scheduling_oversleep_exceeded": c_over,
            "treatment_scheduling_oversleep_exceeded": d_over,
        })
    return out
