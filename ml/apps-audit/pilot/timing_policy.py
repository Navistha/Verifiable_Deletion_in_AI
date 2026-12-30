"""Derived R3 timing policy freeze report and validator (ML1 P05 R3).

Python 3.11 standard library only. Keeps original `calibration.py` measured reports
100% unmodified and NEVER weakens or bypasses `calibration.validate_calibration_report()`.

Purpose:
- Fresh calibration (`open-webui-p05f-fcal-001`, n=5) measured Docker `start_period=120s`
  healthcheck polling at ~5.06-5.075s, so unmodified F3 emits `W_obs_s=20.075s`,
  `t_settle_min_s=5.0s` (or `30.075s` with `15s` settle floor; `45.075s` with `30s`).
- `compose.yaml` configures a steady-state healthcheck interval of `15.0s`.
- This module constructs and validates a separate, transparent derived policy report
  adopting `configured_steady_state_healthcheck_s=15.0` as a conservative scheduling floor,
  preserving the observed startup healthcheck maximum verbatim and recording the added
  policy headroom separately — never relabelling configured values as measured timings.
"""
from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

import calibration as cal

POLICY_FORMAT = "ml1-p05-timing-policy"
POLICY_SCHEMA_VERSION = 1

_REQUIRED_POLICY_PARAMS = ("W_obs_s", "t_settle_min_s", "delta_max_s", "http_timeout_s")


def _is_finite_pos(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value)) and float(value) > 0.0


def _is_finite_non_neg(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value)) and float(value) >= 0.0


def _is_hex64(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def build_derived_timing_policy(
    *,
    policy_id: str,
    source_run_id: str,
    source_csv_sha256: str,
    base_calibration_report: Mapping[str, Any],
    observed_action_proxy_p95_s: float,
    configured_steady_state_healthcheck_s: float,
    configured_hc_provenance: str,
    policy_settle_floor_s: float,
    policy_obs_buffer_s: float,
    policy_delta_max_floor_s: float,
    policy_http_timeout_floor_s: float,
    owner_selected: bool,
    selection_utc: str,
    selection_rationale: str,
    rejected_alternatives: list[dict[str, Any]],
    recalibration_triggers: list[str],
    allow_synthetic_source: bool = False,
) -> dict[str, Any]:
    """Create a transparent derived timing policy from a validated unmodified F3 report."""
    ok, errs = cal.validate_calibration_report(
        base_calibration_report,
        allow_synthetic_candidates=allow_synthetic_source,
    )
    if not ok:
        raise ValueError(f"base_calibration_report invalid: {errs}")
    if not isinstance(policy_id, str) or not policy_id.strip():
        raise ValueError("policy_id must be a non-empty string")
    if not isinstance(source_run_id, str) or not source_run_id.strip():
        raise ValueError("source_run_id must be a non-empty string")
    if not _is_hex64(source_csv_sha256):
        raise ValueError("source_csv_sha256 must be lowercase 64-hex")
    if not isinstance(configured_hc_provenance, str) or not configured_hc_provenance.strip():
        raise ValueError("configured_hc_provenance must be a non-empty string")
    if not isinstance(owner_selected, bool):
        raise ValueError("owner_selected must be a strict boolean")
    for name, val in (
        ("observed_action_proxy_p95_s", observed_action_proxy_p95_s),
        ("configured_steady_state_healthcheck_s", configured_steady_state_healthcheck_s),
        ("policy_settle_floor_s", policy_settle_floor_s),
        ("policy_obs_buffer_s", policy_obs_buffer_s),
        ("policy_delta_max_floor_s", policy_delta_max_floor_s),
        ("policy_http_timeout_floor_s", policy_http_timeout_floor_s),
    ):
        if not _is_finite_non_neg(val):
            raise ValueError(f"{name} must be finite non-negative")
    if not _is_finite_pos(configured_steady_state_healthcheck_s):
        raise ValueError("configured_steady_state_healthcheck_s must be > 0")

    obs_stats = base_calibration_report.get("observed_stats_s")
    base_params = base_calibration_report.get("candidate_parameters")
    if not isinstance(obs_stats, Mapping) or not isinstance(base_params, Mapping):
        raise ValueError("base_calibration_report missing observed_stats_s or candidate_parameters")

    obs_hc_max = float(obs_stats["max_healthcheck_interval_s"])
    obs_get_p95 = float(obs_stats["get_file_p95_s"])
    obs_shut_p95 = float(obs_stats["shutdown_p95_s"])
    obs_proxy_p95 = float(observed_action_proxy_p95_s)

    cfg_hc = float(configured_steady_state_healthcheck_s)
    settle_floor = float(policy_settle_floor_s)
    obs_buffer = float(policy_obs_buffer_s)
    delta_floor = float(policy_delta_max_floor_s)
    http_floor = float(policy_http_timeout_floor_s)

    effective_hc_floor = max(obs_hc_max, cfg_hc)
    hc_headroom = round(effective_hc_floor - obs_hc_max, 3)

    t_settle_min = round(max(settle_floor, obs_proxy_p95 * cal.DEFAULT_SETTLE_HEADROOM_FACTOR), 3)
    w_obs = round(max(effective_hc_floor, obs_proxy_p95) + t_settle_min + obs_buffer, 3)
    delta_max = round(max(delta_floor, obs_shut_p95 * 0.5), 3)
    http_timeout = round(max(http_floor, obs_get_p95 * cal.DEFAULT_HTTP_TIMEOUT_FACTOR), 3)

    base_w_obs = float(base_params["W_obs_s"])
    base_settle = float(base_params["t_settle_min_s"])
    origin = str(base_calibration_report["evidence_origin"])

    return {
        "format": POLICY_FORMAT,
        "schema_version": POLICY_SCHEMA_VERSION,
        "policy_id": policy_id,
        "status": "frozen_for_r3_pilot" if (owner_selected and origin == "measured") else "proposed_policy_not_frozen",
        "owner_selected": owner_selected,
        "selection_utc": selection_utc,
        "source_run_id": source_run_id,
        "source_csv_sha256": source_csv_sha256,
        "source_evidence_origin": origin,
        "historical_samples_pooled": False,
        "pilot_sizing_policy_only": True,
        "measures_delete_latency": False,
        "proves_async_completion": False,
        "retrospective_adjustment_permitted": False,
        "measured_inputs_preserved": {
            "evidence_origin": origin,
            "valid_sample_count": base_calibration_report["valid_sample_count"],
            "observed_stats_s": dict(obs_stats),
            "observed_startup_healthcheck_max_s": round(obs_hc_max, 3),
            "observed_action_proxy_p95_s": round(obs_proxy_p95, 6),
        },
        "configured_policy_inputs": {
            "configured_steady_state_healthcheck_s": round(cfg_hc, 3),
            "configured_hc_label": "configured_not_measured",
            "configured_hc_provenance": configured_hc_provenance,
            "policy_settle_floor_s": round(settle_floor, 3),
            "policy_obs_buffer_s": round(obs_buffer, 3),
            "policy_delta_max_floor_s": round(delta_floor, 3),
            "policy_http_timeout_floor_s": round(http_floor, 3),
        },
        "transformation": {
            "effective_hc_scheduling_floor_s": round(effective_hc_floor, 3),
            "policy_hc_headroom_over_observed_s": hc_headroom,
            "policy_settle_headroom_over_base_s": round(t_settle_min - base_settle, 3),
            "policy_w_obs_headroom_over_base_s": round(w_obs - base_w_obs, 3),
            "formula": "W_obs_s = max(max(obs_hc_max, cfg_hc), obs_action_proxy_p95) + max(settle_floor, 2*obs_action_proxy_p95) + obs_buffer",
        },
        "selected_parameters": {
            "W_obs_s": w_obs,
            "t_settle_min_s": t_settle_min,
            "delta_max_s": delta_max,
            "http_timeout_s": http_timeout,
            "basis": "derived_policy_floor_over_measured_calibration",
        },
        "base_calibration_report": dict(base_calibration_report),
        "selection_rationale": selection_rationale,
        "rejected_alternatives": list(rejected_alternatives),
        "recalibration_triggers": list(recalibration_triggers),
    }


def validate_timing_policy(
    policy: Any,
    *,
    expected_w_obs_s: float | None = None,
    expected_t_settle_min_s: float | None = None,
    expected_delta_max_s: float | None = None,
    expected_http_timeout_s: float | None = None,
    require_frozen_measured: bool = True,
    allow_synthetic_source: bool = False,
) -> tuple[bool, list[str]]:
    """Strictly validate derived policy structure, base F3 report, transformation math, and parameter parity."""
    errs: list[str] = []
    if not isinstance(policy, Mapping):
        return False, ["policy_missing_or_invalid"]
    if policy.get("format") != POLICY_FORMAT or policy.get("schema_version") != POLICY_SCHEMA_VERSION:
        errs.append("policy_unsupported_schema")
    if policy.get("historical_samples_pooled") is not False:
        errs.append("policy_historical_pooling_forbidden")
    if policy.get("pilot_sizing_policy_only") is not True:
        errs.append("policy_sizing_flag_invalid")
    if policy.get("measures_delete_latency") is not False:
        errs.append("policy_measures_delete_flag_invalid")
    if policy.get("proves_async_completion") is not False:
        errs.append("policy_async_flag_invalid")
    if policy.get("retrospective_adjustment_permitted") is not False:
        errs.append("policy_retrospective_flag_invalid")
    if not _is_hex64(policy.get("source_csv_sha256")):
        errs.append("policy_source_csv_sha256_invalid")

    base_rep = policy.get("base_calibration_report")
    base_ok, base_errs = cal.validate_calibration_report(
        base_rep,
        allow_synthetic_candidates=allow_synthetic_source,
    )
    if not base_ok:
        errs.extend([f"base:{e}" for e in base_errs])
        return False, errs

    origin = base_rep["evidence_origin"]
    if policy.get("source_evidence_origin") != origin:
        errs.append("policy_origin_mismatch_vs_base")
    if require_frozen_measured:
        if origin != "measured":
            errs.append("policy_source_not_measured")
        if policy.get("owner_selected") is not True:
            errs.append("policy_not_owner_selected")
        if policy.get("status") != "frozen_for_r3_pilot":
            errs.append("policy_status_not_frozen")

    meas = policy.get("measured_inputs_preserved")
    cfg = policy.get("configured_policy_inputs")
    xform = policy.get("transformation")
    sel = policy.get("selected_parameters")
    if not all(isinstance(x, Mapping) for x in (meas, cfg, xform, sel)):
        return False, errs + ["policy_nested_section_missing"]

    if cfg.get("configured_hc_label") != "configured_not_measured":
        errs.append("policy_configured_hc_relabelled")
    if meas.get("evidence_origin") != origin:
        errs.append("policy_measured_inputs_origin_mismatch")

    obs_hc_base = float(base_rep["observed_stats_s"]["max_healthcheck_interval_s"])
    obs_get_p95 = float(base_rep["observed_stats_s"]["get_file_p95_s"])
    obs_shut_p95 = float(base_rep["observed_stats_s"]["shutdown_p95_s"])
    if abs(float(meas.get("observed_startup_healthcheck_max_s", -1.0)) - obs_hc_base) > 1e-6:
        errs.append("policy_observed_hc_max_mismatch")
    obs_proxy = meas.get("observed_action_proxy_p95_s")
    if not _is_finite_non_neg(obs_proxy):
        return False, errs + ["policy_obs_proxy_invalid"]

    for key in (
        "configured_steady_state_healthcheck_s",
        "policy_settle_floor_s",
        "policy_obs_buffer_s",
        "policy_delta_max_floor_s",
        "policy_http_timeout_floor_s",
    ):
        if not _is_finite_non_neg(cfg.get(key)):
            return False, errs + [f"policy_cfg_invalid:{key}"]

    for key in _REQUIRED_POLICY_PARAMS:
        if not _is_finite_pos(sel.get(key)):
            errs.append(f"policy_selected_param_invalid:{key}")
    if errs:
        return False, errs

    eff_hc = max(obs_hc_base, float(cfg["configured_steady_state_healthcheck_s"]))
    exp_settle = round(max(float(cfg["policy_settle_floor_s"]), float(obs_proxy) * cal.DEFAULT_SETTLE_HEADROOM_FACTOR), 3)
    exp_w = round(max(eff_hc, float(obs_proxy)) + exp_settle + float(cfg["policy_obs_buffer_s"]), 3)
    exp_delta = round(max(float(cfg["policy_delta_max_floor_s"]), obs_shut_p95 * 0.5), 3)
    exp_http = round(max(float(cfg["policy_http_timeout_floor_s"]), obs_get_p95 * cal.DEFAULT_HTTP_TIMEOUT_FACTOR), 3)

    if abs(float(xform.get("effective_hc_scheduling_floor_s", -1.0)) - round(eff_hc, 3)) > 1e-6:
        errs.append("policy_effective_hc_floor_mismatch")
    if abs(float(xform.get("policy_hc_headroom_over_observed_s", -1.0)) - round(eff_hc - obs_hc_base, 3)) > 1e-6:
        errs.append("policy_hc_headroom_mismatch")
    if abs(float(sel["W_obs_s"]) - exp_w) > 1e-6:
        errs.append("policy_w_obs_formula_mismatch")
    if abs(float(sel["t_settle_min_s"]) - exp_settle) > 1e-6:
        errs.append("policy_t_settle_formula_mismatch")
    if abs(float(sel["delta_max_s"]) - exp_delta) > 1e-6:
        errs.append("policy_delta_max_formula_mismatch")
    if abs(float(sel["http_timeout_s"]) - exp_http) > 1e-6:
        errs.append("policy_http_timeout_formula_mismatch")

    for supplied, key in (
        (expected_w_obs_s, "W_obs_s"),
        (expected_t_settle_min_s, "t_settle_min_s"),
        (expected_delta_max_s, "delta_max_s"),
        (expected_http_timeout_s, "http_timeout_s"),
    ):
        if supplied is not None:
            if not _is_finite_pos(supplied) or abs(float(supplied) - float(sel[key])) > 1e-6:
                errs.append(f"policy_param_parity_mismatch:{key}")

    return len(errs) == 0, errs
