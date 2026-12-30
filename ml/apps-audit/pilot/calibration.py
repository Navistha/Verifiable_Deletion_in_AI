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
    tol: float,
) -> tuple[float | None, bool | None, list[str]]:
    errs: list[str] = []
    if not isinstance(timing, Mapping):
        return None, None, [f"{role}_timing_missing_or_invalid"]
    if "interrupted" not in timing or not isinstance(timing["interrupted"], bool):
        return None, None, [f"{role}_timing_interrupted_missing_or_not_bool"]
    if timing["interrupted"] is True:
        errs.append(f"{role}_timing_interrupted")
    if "completed" not in timing or timing["completed"] is not True:
        return None, None, errs + [f"{role}_timing_incomplete_or_missing"]

    req = ("t_act0_s", "t_deadline_s", "t_stop_start_s", "actual_W_s", "post_response_settle_s", "window_exceeded")
    if role == "treatment":
        req = req + ("t_req_start_s", "t_req_end_s")
    if any(k not in timing for k in req):
        return None, None, errs + [f"{role}_timing_missing_required_fields"]

    num_keys = [k for k in req if k != "window_exceeded"]
    if any(not _is_finite_non_neg(timing[k]) for k in num_keys):
        return None, None, errs + [f"{role}_timing_invalid_numeric"]
    exceeded = timing["window_exceeded"]
    if not isinstance(exceeded, bool):
        return None, None, errs + [f"{role}_timing_window_exceeded_not_bool"]

    t_act0 = float(timing["t_act0_s"])
    t_deadline = float(timing["t_deadline_s"])
    t_stop = float(timing["t_stop_start_s"])
    actual_w = float(timing["actual_W_s"])
    settle = float(timing["post_response_settle_s"])

    if abs((t_act0 + w_obs_s) - t_deadline) > tol:
        errs.append(f"{role}_deadline_mismatch_w_obs")
    if t_stop + tol < t_act0:
        errs.append(f"{role}_stop_before_act0")
    if abs((t_stop - t_act0) - actual_w) > tol:
        errs.append(f"{role}_actual_w_inconsistent_with_timestamps")
    if settle > actual_w + tol:
        errs.append(f"{role}_settle_exceeds_elapsed_window")
    if actual_w + tol < w_obs_s:
        errs.append(f"{role}_stopped_before_common_deadline")
    if settle + tol < t_settle_min_s:
        errs.append(f"{role}_insufficient_post_response_settle")

    if role == "control":
        expected_exceeded = actual_w > (w_obs_s + tol)
        if exceeded != expected_exceeded:
            errs.append("control_window_exceeded_flag_contradicts_timestamps")
        if abs(settle - actual_w) > tol:
            errs.append("control_settle_inconsistent_with_actual_w")
    else:
        t_rs = float(timing["t_req_start_s"])
        t_re = float(timing["t_req_end_s"])
        if not (t_act0 <= t_rs + tol and t_rs <= t_re + tol and t_re <= t_stop + tol):
            errs.append("treatment_request_timestamps_out_of_order")
        if abs((t_stop - t_re) - settle) > tol:
            errs.append("treatment_settle_inconsistent_with_req_end")
        expected_exceeded = (t_re + t_settle_min_s) > (t_deadline + tol)
        if exceeded != expected_exceeded:
            errs.append("treatment_window_exceeded_flag_contradicts_timestamps")

    return actual_w, exceeded, errs


def assess_timing_comparability(
    control_timing: Any,
    treatment_timing: Any,
    *,
    w_obs_s: Any,
    t_settle_min_s: Any,
    delta_max_s: Any,
    clock_tolerance_s: Any = DEFAULT_CLOCK_TOLERANCE_S,
) -> dict[str, Any]:
    """Validate full monotonic timestamp coherence and compare Branch C vs Branch D (Step D §4.3)."""
    if (
        not _is_finite_non_neg(w_obs_s)
        or not _is_finite_non_neg(t_settle_min_s)
        or not _is_finite_non_neg(delta_max_s)
        or not _is_finite_non_neg(clock_tolerance_s)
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
    tol = float(clock_tolerance_s)

    wc, c_exc, c_errs = _check_branch_timing_coherence(control_timing, "control", w_obs, t_settle, tol)
    wd, d_exc, d_errs = _check_branch_timing_coherence(treatment_timing, "treatment", w_obs, t_settle, tol)
    if wc is None or wd is None:
        return {
            "timing_status": "inconclusive",
            "timing_matched": None,
            "window_exceeded": d_exc,
            "actual_W_C_s": None if wc is None else round(wc, 4),
            "actual_W_D_s": None if wd is None else round(wd, 4),
            "actual_skew_s": None,
            "abs_skew_s": None,
            "clock_tolerance_s": tol,
            "reasons": c_errs + d_errs,
        }

    skew = round(wd - wc, 4)
    abs_skew = round(abs(skew), 4)
    reasons = c_errs + d_errs
    if c_exc:
        reasons.append("control_window_exceeded")
    if d_exc:
        reasons.append("window_exceeded")
    if abs_skew > d_max + tol:
        reasons.append("skew_exceeded_delta_max")

    matched = len(reasons) == 0
    return {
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
        "clock_tolerance_s": tol,
        "reasons": reasons,
    }
