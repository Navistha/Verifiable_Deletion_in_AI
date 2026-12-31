"""Reusable offline aggregation and safe statistical reporting (ML1 P05F7 v4).

Python 3.11 standard library only. Consumes validated `ml1-p05-evaluation` schema v3 records
and never populates `survival.csv`, `experiments/ml1/`, or real research results.

Key statistical & provenance invariants:
- Empty inputs return `status: "empty_input"` (never `"ok"`).
- Reconciles top-level `pair_id`/`evidence_origin`/`synthetic_only`/`not_experimental_results`
  against nested `statistical_unit`; unverified `"measured"` declarations downgrade to `"unknown"`.
- Homogeneity checks include **`app_id`, `app_version`, `deletion_path_id`, and `condition_id`**.
- Distinguishes **content identity (`snapshot_id`)** from **observation identity (`run_id`,
  `observation_id`, `branch_instance_id`)**:
  - Reusing any `pair_id`, `evidence_bundle_id`, `run_id`, `observation_id`, or
    `(replicate_id, app_id, app_version, deletion_path_id, condition_id)` is rejected.
  - Reusing a `d1` `snapshot_id` across pairs WITHOUT distinct `branch_instance_ids.d1`
    suppresses Wilson CIs (`independence_unverified_reused_d1_snapshot`), while genuinely
    independent runs with distinct `run_ids`/`observation_ids`/`branch_instance_ids` may
    coincidentally share identical physical content hashes.
- **Shared `baseline_seed_id` dependence:** retained in descriptive summaries (`per_run_separated_units`,
  counts, proportions) while suppressing naive i.i.d. Wilson score 95% CIs
  (`shared_baseline_seed_dependence_ci_suppressed`).
- Computes **asymptotic Wilson score 95% CI** (`ml1Wilson1927Score`, NOT exact binomial
  Clopper-Pearson) ONLY when `n >= min_independent_units_for_ci` (default `5` — engineering
  policy, NOT universal theorem; keeps the approved 36-run `3 apps x 4 paths x 3 repeats`
  benchmark design unchanged).
"""
from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

import evaluation as ev_mod

REPORT_FORMAT = "ml1-p05-report"
REPORT_SCHEMA_VERSION = 4
DEFAULT_MIN_INDEPENDENT_UNITS_FOR_CI = 5
Z_95 = 1.959963984540054

_REQUIRED_UNIT_STR_KEYS = (
    "pair_id",
    "replicate_id",
    "baseline_seed_id",
    "evidence_bundle_id",
    "app_id",
    "app_version",
    "deletion_path_id",
    "condition_id",
    "evidence_origin",
)
_VALID_ORIGINS = frozenset({"synthetic", "measured", "mixed", "unknown"})


def _is_nonempty_str(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


def wilson_score_95_ci(k: int, n: int, *, min_n: int = DEFAULT_MIN_INDEPENDENT_UNITS_FOR_CI) -> dict[str, Any]:
    """Compute asymptotic Wilson score 95% interval (NOT exact binomial) when `n >= min_n`."""
    if isinstance(k, bool) or isinstance(n, bool) or not isinstance(k, int) or not isinstance(n, int):
        raise ValueError("k and n must be strict integers")
    if isinstance(min_n, bool) or not isinstance(min_n, int) or min_n < 1:
        raise ValueError("min_n must be a positive integer")
    if n < 0 or k < 0 or k > n:
        raise ValueError("require 0 <= k <= n")
    if n == 0 or n < min_n:
        return {
            "method": "wilson_score_95_asymptotic",
            "is_exact_binomial": False,
            "ci_status": "insufficient_independent_units",
            "k": k,
            "n": n,
            "min_n_policy_threshold": min_n,
            "proportion": None if n == 0 else round(k / n, 4),
            "ci_95_low": None,
            "ci_95_high": None,
        }
    p = k / n
    z2 = Z_95 * Z_95
    denom = 1.0 + z2 / n
    center = (p + z2 / (2.0 * n)) / denom
    half = (Z_95 * math.sqrt((p * (1.0 - p) + z2 / (4.0 * n)) / n)) / denom
    return {
        "method": "wilson_score_95_asymptotic",
        "is_exact_binomial": False,
        "ci_status": "wilson_score_95_computed",
        "k": k,
        "n": n,
        "min_n_policy_threshold": min_n,
        "proportion": round(p, 4),
        "ci_95_low": round(max(0.0, center - half), 4),
        "ci_95_high": round(min(1.0, center + half), 4),
    }


def _blocked_ci(k: int, n: int, min_n: int, reason: str) -> dict[str, Any]:
    return {
        "method": "wilson_score_95_asymptotic",
        "is_exact_binomial": False,
        "ci_status": reason,
        "k": k,
        "n": n,
        "min_n_policy_threshold": min_n,
        "proportion": None if n == 0 else round(k / n, 4),
        "ci_95_low": None,
        "ci_95_high": None,
    }


def _combine_origins(origins: list[str]) -> str:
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


def _reconcile_eval_origin(ev: Mapping[str, Any], unit: Mapping[str, Any]) -> tuple[str, bool]:
    top_o = ev.get("evidence_origin")
    unit_o = unit.get("evidence_origin")
    synth_flag = ev.get("synthetic_only")
    not_exp_flag = ev.get("not_experimental_results")
    meas_ver = ev.get("measured_provenance_verified")

    if top_o not in _VALID_ORIGINS or unit_o not in _VALID_ORIGINS or top_o != unit_o:
        return "unknown", False
    if top_o == "measured":
        if synth_flag is not False or not_exp_flag is not False or meas_ver is not True:
            return "unknown", False
        return "measured", True
    if top_o == "synthetic":
        if synth_flag is False or not_exp_flag is False:
            return "mixed", False
        return "synthetic", True
    return top_o, True


def aggregate_evaluations(
    evaluations: Any,
    *,
    min_independent_units_for_ci: int = DEFAULT_MIN_INDEPENDENT_UNITS_FOR_CI,
) -> dict[str, Any]:
    """Aggregate independent `ml1-p05-evaluation` v3 records with strict dependence & origin guards."""
    if not isinstance(evaluations, (list, tuple)):
        return {
            "format": REPORT_FORMAT,
            "schema_version": REPORT_SCHEMA_VERSION,
            "status": "invalid_input",
            "evidence_origin": "unknown",
            "synthetic_only": False,
            "not_experimental_results": True,
            "writes_survival_csv": False,
            "reasons": ["invalid_evaluations_container"],
        }
    if len(evaluations) == 0:
        return {
            "format": REPORT_FORMAT,
            "schema_version": REPORT_SCHEMA_VERSION,
            "status": "empty_input",
            "evidence_origin": "unknown",
            "synthetic_only": False,
            "not_experimental_results": True,
            "writes_survival_csv": False,
            "independent_run_units_accepted": 0,
            "rejected_inputs": [],
            "binary_summaries": {},
            "per_run_separated_units": [],
            "reasons": ["no_evaluations_supplied"],
        }

    seen_pair_ids: set[str] = set()
    seen_bundle_ids: set[str] = set()
    seen_run_ids: set[str] = set()
    seen_obs_ids: set[str] = set()
    seen_d1_inst_ids: set[str] = set()
    seen_treatment_exec_ids: set[str] = set()
    seen_replicates: set[tuple[str, str, str, str, str]] = set()
    d1_snap_to_instances: dict[str, list[str | None]] = {}

    accepted: list[tuple[Mapping[str, Any], str]] = []
    rejected: list[dict[str, Any]] = []
    for idx, item in enumerate(evaluations):
        if not isinstance(item, Mapping):
            rejected.append({"index": idx, "reason": "evaluation_not_mapping"})
            continue
        if item.get("format") != "ml1-p05-evaluation" or item.get("schema_version") != ev_mod.EVAL_SCHEMA_VERSION:
            rejected.append({"index": idx, "reason": "unsupported_evaluation_schema"})
            continue
        rec_ok, rec_errs = ev_mod.validate_evaluation_record(item)
        if not rec_ok:
            rejected.append({
                "index": idx,
                "pair_id": item.get("pair_id") if _is_nonempty_str(item.get("pair_id")) else None,
                "reason": "contradictory_evaluation_record",
                "errors": rec_errs,
            })
            continue
        unit = item.get("statistical_unit")
        if not isinstance(unit, Mapping):
            rejected.append({"index": idx, "reason": "missing_statistical_unit_provenance"})
            continue
        missing_keys = [k for k in _REQUIRED_UNIT_STR_KEYS if not _is_nonempty_str(unit.get(k))]
        if missing_keys:
            rejected.append({"index": idx, "reason": "incomplete_statistical_unit_provenance", "missing": missing_keys})
            continue
        if item.get("pair_id") != unit["pair_id"]:
            rejected.append({"index": idx, "reason": "pair_id_mismatch_between_top_level_and_unit"})
            continue

        snaps = unit.get("snapshot_ids")
        runs = unit.get("run_ids")
        obs_ids = unit.get("observation_ids")
        inst_ids = unit.get("branch_instance_ids")
        if not isinstance(snaps, Mapping) or any(not _is_nonempty_str(snaps.get(k)) for k in ("t0", "c1", "d1")):
            rejected.append({"index": idx, "reason": "incomplete_snapshot_ids"})
            continue
        if not isinstance(runs, Mapping) or any(not _is_nonempty_str(runs.get(k)) for k in ("t0", "c1", "d1")):
            rejected.append({"index": idx, "reason": "incomplete_run_ids"})
            continue
        run_list = [str(runs["t0"]), str(runs["c1"]), str(runs["d1"])]
        if len(set(run_list)) != 3:
            rejected.append({"index": idx, "reason": "duplicate_run_ids_within_pair"})
            continue
        if obs_ids is not None and not isinstance(obs_ids, Mapping):
            rejected.append({"index": idx, "reason": "malformed_observation_ids"})
            continue
        if inst_ids is not None and not isinstance(inst_ids, Mapping):
            rejected.append({"index": idx, "reason": "malformed_branch_instance_ids"})
            continue

        hyps = item.get("hypotheses")
        if hyps is not None and not isinstance(hyps, Mapping):
            rejected.append({"index": idx, "reason": "malformed_hypotheses_mapping"})
            continue

        pid = str(unit["pair_id"])
        bid = str(unit["evidence_bundle_id"])
        rep_key = (
            str(unit["replicate_id"]),
            str(unit["app_id"]),
            str(unit["app_version"]),
            str(unit["deletion_path_id"]),
            str(unit["condition_id"]),
        )
        obs_vals = [str(v) for v in (obs_ids.get(k) for k in ("t0", "c1", "d1")) if _is_nonempty_str(v)] if isinstance(obs_ids, Mapping) else []

        if pid in seen_pair_ids:
            rejected.append({"index": idx, "pair_id": pid, "reason": "duplicate_pair_id_pseudoreplication"})
            continue
        if bid in seen_bundle_ids:
            rejected.append({"index": idx, "pair_id": pid, "reason": "duplicate_evidence_bundle_id_pseudoreplication"})
            continue
        if any(r in seen_run_ids for r in run_list):
            rejected.append({"index": idx, "pair_id": pid, "reason": "reused_run_id_pseudoreplication"})
            continue
        if any(o in seen_obs_ids for o in obs_vals):
            rejected.append({"index": idx, "pair_id": pid, "reason": "reused_observation_id_pseudoreplication"})
            continue
        if rep_key in seen_replicates:
            rejected.append({"index": idx, "pair_id": pid, "reason": "duplicate_replicate_pseudoreplication"})
            continue

        eff_origin, _origin_ok = _reconcile_eval_origin(item, unit)
        d1_inst = inst_ids.get("d1") if isinstance(inst_ids, Mapping) and _is_nonempty_str(inst_ids.get("d1")) else None
        if d1_inst is not None and d1_inst in seen_d1_inst_ids:
            rejected.append({"index": idx, "pair_id": pid, "reason": "reused_d1_branch_instance_pseudoreplication"})
            continue
        eb_sum = item.get("evidence_binding_summary")
        t_exec_id = eb_sum.get("treatment_execution_run_id") if isinstance(eb_sum, Mapping) and _is_nonempty_str(eb_sum.get("treatment_execution_run_id")) else None
        if t_exec_id is not None and t_exec_id in seen_treatment_exec_ids:
            rejected.append({"index": idx, "pair_id": pid, "reason": "reused_treatment_execution_run_id_pseudoreplication"})
            continue
        d1_snap_to_instances.setdefault(str(snaps["d1"]), []).append(d1_inst)

        seen_pair_ids.add(pid)
        seen_bundle_ids.add(bid)
        seen_run_ids.update(run_list)
        seen_obs_ids.update(obs_vals)
        if d1_inst is not None:
            seen_d1_inst_ids.add(d1_inst)
        if t_exec_id is not None:
            seen_treatment_exec_ids.add(t_exec_id)
        seen_replicates.add(rep_key)
        accepted.append((item, eff_origin))

    # Content-identity vs observation-identity check for repeated d1 snapshots:
    # Identical content hash across pairs is allowed ONLY when EVERY pair provides a distinct d1 branch_instance_id.
    unverified_d1_snap_reuse: list[str] = []
    for snap_id, inst_list in d1_snap_to_instances.items():
        if len(inst_list) > 1:
            if any(i is None for i in inst_list) or len(set(inst_list)) != len(inst_list):
                unverified_d1_snap_reuse.append(snap_id)

    origins: list[str] = []
    apps: set[str] = set()
    app_versions: set[str] = set()
    paths: set[str] = set()
    conditions: set[str] = set()
    timing_policy_sigs: set[tuple[int, str | None]] = set()
    seed_counts: dict[str, int] = {}
    status_counts: dict[str, int] = {}
    hypothesis_counts: dict[str, dict[str, int]] = {}
    per_run_units: list[dict[str, Any]] = []
    eligible_h1_n = eligible_h1_k = eligible_h2_n = eligible_h2_k = 0

    for ev, eff_origin in accepted:
        unit = ev["statistical_unit"]
        t_obj = ev.get("timing") if isinstance(ev.get("timing"), Mapping) else {}
        t_pver = t_obj.get("policy_schema_version")
        t_pver_norm = t_pver if (not isinstance(t_pver, bool) and isinstance(t_pver, int)) else 1
        t_pid = str(t_obj["policy_id"]) if _is_nonempty_str(t_obj.get("policy_id")) else None
        timing_policy_sigs.add((t_pver_norm, t_pid))
        origins.append(eff_origin)
        apps.add(str(unit["app_id"]))
        app_versions.add(str(unit["app_version"]))
        paths.add(str(unit["deletion_path_id"]))
        conditions.add(str(unit["condition_id"]))
        seed_val = str(unit["baseline_seed_id"])
        seed_counts[seed_val] = seed_counts.get(seed_val, 0) + 1

        st = str(ev.get("overall_status", "unknown"))
        status_counts[st] = status_counts.get(st, 0) + 1
        hyps = ev.get("hypotheses") if isinstance(ev.get("hypotheses"), Mapping) else {}
        for hkey, hval in hyps.items():
            if not isinstance(hkey, str):
                continue
            outcome = str(hval.get("outcome", "unknown")) if isinstance(hval, Mapping) else "unknown"
            bucket = hypothesis_counts.setdefault(hkey, {})
            bucket[outcome] = bucket.get(outcome, 0) + 1

        if (
            ev.get("statistically_eligible") is True
            and ev.get("evidence_valid") is True
            and ev.get("control_valid") is True
            and ev.get("pair_valid_for_attribution") is True
            and ev.get("treatment_accepted") is True
            and ev.get("execution_record_valid") is not False
            and ev.get("evidence_binding_valid") is not False
            and ev.get("reconciliation_required") is not True
            and not ev.get("contaminated")
            and st == "valid_comparable"
        ):
            h1_entry = hyps.get("H1_logical_db_removal")
            h1o = h1_entry.get("outcome") if isinstance(h1_entry, Mapping) else None
            if h1o in ("supported", "contradicted"):
                eligible_h1_n += 1
                if h1o == "supported":
                    eligible_h1_k += 1
            h2_entry = hyps.get("H2_upload_removal")
            h2o = h2_entry.get("outcome") if isinstance(h2_entry, Mapping) else None
            if h2o in ("supported", "contradicted"):
                eligible_h2_n += 1
                if h2o == "supported":
                    eligible_h2_k += 1

        contrasts = ev.get("contrasts") if isinstance(ev.get("contrasts"), Mapping) else {}
        cd = contrasts.get("C1_vs_D1") if isinstance(contrasts.get("C1_vs_D1"), Mapping) else {}
        wdb = cd.get("webui_db") if isinstance(cd.get("webui_db"), Mapping) else {}
        vdb = cd.get("vector_db") if isinstance(cd.get("vector_db"), Mapping) else {}
        per_run_units.append({
            "pair_id": ev["pair_id"],
            "replicate_id": unit["replicate_id"],
            "baseline_seed_id": seed_val,
            "app_id": unit["app_id"],
            "app_version": unit["app_version"],
            "deletion_path_id": unit["deletion_path_id"],
            "condition_id": unit["condition_id"],
            "evidence_origin": eff_origin,
            "timing_policy_schema_version": t_pver_norm,
            "timing_policy_id": t_pid,
            "overall_status": st,
            "pair_valid_for_attribution": ev.get("pair_valid_for_attribution") is True,
            "statistically_eligible": ev.get("statistically_eligible") is True,
            "contaminated": ev.get("contaminated") is True,
            "webui_db_d1_logical_records": (wdb.get("logical_records") or {}).get("right") if isinstance(wdb.get("logical_records"), Mapping) else None,
            "webui_db_d1_physical_occurrences": (wdb.get("physical_occurrences") or {}).get("right") if isinstance(wdb.get("physical_occurrences"), Mapping) else None,
            "vector_db_d1_logical_records": (vdb.get("logical_records") or {}).get("right") if isinstance(vdb.get("logical_records"), Mapping) else None,
            "vector_db_d1_physical_occurrences": (vdb.get("physical_occurrences") or {}).get("right") if isinstance(vdb.get("physical_occurrences"), Mapping) else None,
        })

    shared_seeds = sorted(s for s, c in seed_counts.items() if c > 1)
    combined_origin = _combine_origins(origins)
    hetero_reasons: list[str] = []
    if len(apps) > 1:
        hetero_reasons.append("mixed_applications")
    if len(app_versions) > 1:
        hetero_reasons.append("mixed_app_versions")
    if len(paths) > 1:
        hetero_reasons.append("mixed_deletion_paths")
    if len(conditions) > 1:
        hetero_reasons.append("mixed_conditions")
    if len(timing_policy_sigs) > 1:
        hetero_reasons.append("mixed_timing_policies_refused")
    if combined_origin == "mixed":
        hetero_reasons.append("mixed_evidence_origins_refused")
    if combined_origin == "unknown":
        hetero_reasons.append("unknown_evidence_origin_refused")

    if unverified_d1_snap_reuse:
        independence_status = "unverified_reused_d1_snapshot_descriptive_only"
        ci_block_reason: str | None = "independence_unverified_reused_d1_snapshot"
    elif shared_seeds:
        independence_status = "shared_seed_dependent_descriptive_only"
        ci_block_reason = "shared_baseline_seed_dependence_ci_suppressed"
    else:
        independence_status = "distinct_provenance_units"
        ci_block_reason = None

    if hetero_reasons:
        block_code = "mixed_or_unknown_origin_not_poolable" if any("origin" in r for r in hetero_reasons) else "heterogeneous_conditions_not_poolable"
        bin_h1 = _blocked_ci(eligible_h1_k, eligible_h1_n, min_independent_units_for_ci, block_code)
        bin_h2 = _blocked_ci(eligible_h2_k, eligible_h2_n, min_independent_units_for_ci, block_code)
    elif ci_block_reason is not None:
        bin_h1 = _blocked_ci(eligible_h1_k, eligible_h1_n, min_independent_units_for_ci, ci_block_reason)
        bin_h2 = _blocked_ci(eligible_h2_k, eligible_h2_n, min_independent_units_for_ci, ci_block_reason)
    else:
        bin_h1 = wilson_score_95_ci(eligible_h1_k, eligible_h1_n, min_n=min_independent_units_for_ci)
        bin_h2 = wilson_score_95_ci(eligible_h2_k, eligible_h2_n, min_n=min_independent_units_for_ci)

    if not accepted:
        top_status = "all_inputs_rejected"
    elif rejected:
        top_status = "partial_with_rejected_inputs"
    elif hetero_reasons:
        top_status = "not_poolable_heterogeneous_or_origin"
    elif ci_block_reason is not None:
        top_status = "descriptive_only_dependence_detected"
    else:
        top_status = "ok"

    return {
        "format": REPORT_FORMAT,
        "schema_version": REPORT_SCHEMA_VERSION,
        "status": top_status,
        "evidence_origin": combined_origin,
        "synthetic_only": combined_origin == "synthetic",
        "not_experimental_results": combined_origin != "measured",
        "writes_survival_csv": False,
        "internal_format_only": True,
        "independent_run_units_accepted": len(accepted),
        "rejected_inputs": rejected,
        "heterogeneity_reasons": hetero_reasons,
        "dependence_assessment": {
            "independence_status": independence_status,
            "shared_baseline_seed_detected": bool(shared_seeds),
            "shared_baseline_seed_ids": shared_seeds,
            "unverified_reused_d1_snapshots": sorted(unverified_d1_snap_reuse),
            "content_equality_alone_treated_as_duplicate": False,
        },
        "status_counts": status_counts,
        "hypothesis_counts": hypothesis_counts,
        "binary_summaries": {
            "H1_logical_db_removal": bin_h1,
            "H2_upload_removal": bin_h2,
        },
        "per_run_separated_units": per_run_units,
        "statistical_safeguards": {
            "raw_occurrences_and_logical_records_separated": True,
            "renamed_pair_id_and_run_reuse_detected": True,
            "app_version_homogeneity_enforced": True,
            "timing_policy_homogeneity_enforced": True,
            "shared_seed_dependence_ci_suppressed": True,
            "heterogeneous_pooling_refused": True,
            "ci_method_is_asymptotic_wilson_score_not_exact_binomial": True,
            "min_n_is_engineering_policy_not_universal_theorem": True,
            "approved_36_run_design_unchanged": True,
        },
    }


def render_markdown_summary(report: Any) -> str:
    if not isinstance(report, Mapping):
        return "# ML1 P05 Pilot Aggregation Summary (Invalid Report Input)\n"
    origin = report.get("evidence_origin", "unknown")
    not_exp = report.get("not_experimental_results", True) is not False or origin != "measured"
    lines = [
        "# ML1 P05 Pilot Aggregation Summary (Internal Format v4)",
        "",
    ]
    if not_exp:
        lines.append(f"> **NON-EXPERIMENTAL OUTPUT (`evidence_origin={origin}`) — NOT MEASURED RESEARCH FINDINGS.**")
        lines.append("")
    lines.extend([
        f"- **Status:** `{report.get('status')}`",
        f"- **Evidence origin:** `{origin}`",
        f"- **Independent run units accepted:** `{report.get('independent_run_units_accepted', 0)}`",
        f"- **Rejected inputs:** `{len(report.get('rejected_inputs') or []) if isinstance(report.get('rejected_inputs'), list) else 0}`",
        f"- **Writes `survival.csv`:** `{report.get('writes_survival_csv', False)}`",
    ])
    hetero = report.get("heterogeneity_reasons")
    if isinstance(hetero, list) and hetero:
        lines.append(f"- **Pooling blocked:** `{', '.join(str(r) for r in hetero)}`")
    dep = report.get("dependence_assessment")
    if isinstance(dep, Mapping) and dep.get("independence_status") not in (None, "distinct_provenance_units"):
        lines.append(f"- **Dependence note:** `{dep.get('independence_status')}`")
    lines.extend([
        "",
        "| Hypothesis | Eligible n | Supported k | CI status | Wilson score 95% CI |",
        "| --- | ---: | ---: | --- | --- |",
    ])
    bins = report.get("binary_summaries")
    if isinstance(bins, Mapping):
        for hkey in sorted(str(k) for k in bins):
            b = bins.get(hkey)
            if not isinstance(b, Mapping):
                continue
            ci_txt = f"[{b.get('ci_95_low')}, {b.get('ci_95_high')}]" if b.get("ci_95_low") is not None else "n/a"
            lines.append(f"| `{hkey}` | {b.get('n')} | {b.get('k')} | `{b.get('ci_status')}` | {ci_txt} |")
    return "\n".join(lines) + "\n"
