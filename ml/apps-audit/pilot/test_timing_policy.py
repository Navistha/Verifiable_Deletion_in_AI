"""Offline tests for derived timing policy freeze report and validator (ML1 P05 R3)."""
from __future__ import annotations

import copy
import csv
import hashlib
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import calibration as cal
import timing_policy as tp


def _load_fresh_fcal_report() -> tuple[dict, float, str]:
    csv_path = REPO_ROOT / "experiments" / "ml1" / "open-webui-p05f-fcal-001" / "calibration-samples.csv"
    csv_sha = hashlib.sha256(csv_path.read_bytes()).hexdigest()
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    samples = [
        cal.CalibrationSample(
            sample_id=r["sample_id"],
            branch_role="disposable_clone",
            startup_s=float(r["startup_s"]),
            signin_s=float(r["signin_s"]),
            get_file_s=float(r["get_file_s"]),
            shutdown_s=float(r["shutdown_s"]),
            healthcheck_interval_s=float(r["healthcheck_interval_s_used"]),
            post_action_idle_s=0.0,
            completed=True,
            interrupted=False,
            evidence_origin="measured",
            provenance_ref=r["provenance_ref"],
            functions_table_rows=int(r["hook_functions_rows"]),
            webhook_table_rows=int(r["hook_channel_webhook_rows"]),
        )
        for r in rows
    ]
    base_rep = cal.evaluate_calibration(samples, min_samples=5)
    proxy_p95 = cal._percentile_linear([s.signin_s + s.get_file_s for s in samples], 0.95)
    return base_rep, proxy_p95, csv_sha


class TimingPolicyTest(unittest.TestCase):
    def test_base_f3_reports_appropriately_reject_40_15_while_derived_policy_validates(self) -> None:
        base_rep, proxy_p95, csv_sha = _load_fresh_fcal_report()
        # Original unmodified F3 reports MUST still reject 40.0/15.0 (no weakening!).
        ok_raw, errs_raw = cal.validate_calibration_report(
            base_rep, w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0
        )
        self.assertFalse(ok_raw)
        self.assertTrue(any("W_obs_s" in e for e in errs_raw))
        self.assertTrue(any("t_settle_min_s" in e for e in errs_raw))

        policy = tp.build_derived_timing_policy(
            policy_id="test-r3-freeze",
            source_run_id="open-webui-p05f-fcal-001",
            source_csv_sha256=csv_sha,
            base_calibration_report=base_rep,
            observed_action_proxy_p95_s=proxy_p95,
            configured_steady_state_healthcheck_s=15.0,
            configured_hc_provenance="ml/apps-audit/deployments/open-webui/compose.yaml:healthcheck.interval",
            policy_settle_floor_s=15.0,
            policy_obs_buffer_s=10.0,
            policy_delta_max_floor_s=2.0,
            policy_http_timeout_floor_s=15.0,
            owner_selected=True,
            selection_utc="2026-12-30T10:25:00Z",
            selection_rationale="Conservative steady-state HC scheduling floor.",
            rejected_alternatives=[],
            recalibration_triggers=["app_version_change"],
        )
        self.assertEqual(policy["status"], "frozen_for_r3_pilot")
        self.assertEqual(policy["measured_inputs_preserved"]["observed_startup_healthcheck_max_s"], 5.075)
        self.assertEqual(policy["configured_policy_inputs"]["configured_hc_label"], "configured_not_measured")
        self.assertAlmostEqual(policy["transformation"]["policy_hc_headroom_over_observed_s"], 9.925, places=3)
        self.assertAlmostEqual(policy["transformation"]["policy_w_obs_headroom_over_base_s"], 19.925, places=3)
        self.assertEqual(policy["selected_parameters"]["W_obs_s"], 40.0)
        self.assertEqual(policy["selected_parameters"]["t_settle_min_s"], 15.0)
        self.assertEqual(policy["selected_parameters"]["delta_max_s"], 2.0)
        self.assertEqual(policy["selected_parameters"]["http_timeout_s"], 15.0)

        ok, errs = tp.validate_timing_policy(
            policy,
            expected_w_obs_s=40.0,
            expected_t_settle_min_s=15.0,
            expected_delta_max_s=2.0,
            expected_http_timeout_s=15.0,
            require_frozen_measured=True,
        )
        self.assertTrue(ok, errs)

    def test_tampered_policy_and_http_timeout_mismatch_fail_closed(self) -> None:
        base_rep, proxy_p95, csv_sha = _load_fresh_fcal_report()
        policy = tp.build_derived_timing_policy(
            policy_id="test-r3-freeze",
            source_run_id="open-webui-p05f-fcal-001",
            source_csv_sha256=csv_sha,
            base_calibration_report=base_rep,
            observed_action_proxy_p95_s=proxy_p95,
            configured_steady_state_healthcheck_s=15.0,
            configured_hc_provenance="compose.yaml:healthcheck.interval",
            policy_settle_floor_s=15.0,
            policy_obs_buffer_s=10.0,
            policy_delta_max_floor_s=2.0,
            policy_http_timeout_floor_s=15.0,
            owner_selected=True,
            selection_utc="2026-12-30T10:25:00Z",
            selection_rationale="test",
            rejected_alternatives=[],
            recalibration_triggers=[],
        )
        ok_http, errs_http = tp.validate_timing_policy(policy, expected_http_timeout_s=30.0)
        self.assertFalse(ok_http)
        self.assertIn("policy_param_parity_mismatch:http_timeout_s", errs_http)

        relabelled = copy.deepcopy(policy)
        relabelled["configured_policy_inputs"]["configured_hc_label"] = "measured"
        ok_rel, errs_rel = tp.validate_timing_policy(relabelled)
        self.assertFalse(ok_rel)
        self.assertIn("policy_configured_hc_relabelled", errs_rel)

        tampered_w = copy.deepcopy(policy)
        tampered_w["selected_parameters"]["W_obs_s"] = 41.0
        ok_tw, errs_tw = tp.validate_timing_policy(tampered_w)
        self.assertFalse(ok_tw)
        self.assertIn("policy_w_obs_formula_mismatch", errs_tw)

    def test_synthetic_base_report_cannot_produce_frozen_measured_policy(self) -> None:
        synth_samples = [
            cal.CalibrationSample(
                sample_id=f"s{i}", branch_role="disposable_clone",
                startup_s=20.0, signin_s=0.3, get_file_s=0.05, shutdown_s=2.0,
                healthcheck_interval_s=5.0, completed=True, interrupted=False,
                evidence_origin="synthetic",
            )
            for i in range(5)
        ]
        synth_rep = cal.evaluate_calibration(synth_samples, min_samples=5)
        with self.assertRaises(ValueError):
            tp.build_derived_timing_policy(
                policy_id="bad", source_run_id="synth", source_csv_sha256="a" * 64,
                base_calibration_report=synth_rep, observed_action_proxy_p95_s=0.35,
                configured_steady_state_healthcheck_s=15.0, configured_hc_provenance="compose.yaml",
                policy_settle_floor_s=15.0, policy_obs_buffer_s=10.0,
                policy_delta_max_floor_s=2.0, policy_http_timeout_floor_s=15.0,
                owner_selected=True, selection_utc="2026-12-30T10:25:00Z",
                selection_rationale="bad", rejected_alternatives=[], recalibration_triggers=[],
            )
        p_synth = tp.build_derived_timing_policy(
            policy_id="synth-demo", source_run_id="synth", source_csv_sha256="a" * 64,
            base_calibration_report=synth_rep, observed_action_proxy_p95_s=0.35,
            configured_steady_state_healthcheck_s=15.0, configured_hc_provenance="compose.yaml",
            policy_settle_floor_s=15.0, policy_obs_buffer_s=10.0,
            policy_delta_max_floor_s=2.0, policy_http_timeout_floor_s=15.0,
            owner_selected=True, selection_utc="2026-12-30T10:25:00Z",
            selection_rationale="demo", rejected_alternatives=[], recalibration_triggers=[],
            allow_synthetic_source=True,
        )
        self.assertEqual(p_synth["status"], "proposed_policy_not_frozen")
        ok, errs = tp.validate_timing_policy(p_synth, require_frozen_measured=True, allow_synthetic_source=True)
        self.assertFalse(ok)
        self.assertIn("policy_source_not_measured", errs)

    def test_v2_policy_separates_numeric_and_scheduling_tolerances_and_rejects_v1_swap(self) -> None:
        base_rep, proxy_p95, csv_sha = _load_fresh_fcal_report()
        v1_path = REPO_ROOT / "experiments" / "ml1" / "open-webui-p05f-r3-control-001" / "timing-freeze.json"
        v1_sha = hashlib.sha256(v1_path.read_bytes()).hexdigest()

        v2 = tp.build_derived_timing_policy_v2(
            policy_id="test-r3-freeze-v2",
            supersedes_policy_id="open-webui-r3-timing-freeze-001",
            supersedes_policy_sha256=v1_sha,
            source_run_id="open-webui-p05f-fcal-001",
            source_csv_sha256=csv_sha,
            base_calibration_report=base_rep,
            observed_action_proxy_p95_s=proxy_p95,
            configured_steady_state_healthcheck_s=15.0,
            configured_hc_provenance="ml/apps-audit/deployments/open-webui/compose.yaml:healthcheck.interval",
            policy_settle_floor_s=15.0,
            policy_obs_buffer_s=10.0,
            policy_delta_max_floor_s=2.0,
            policy_http_timeout_floor_s=15.0,
            numeric_consistency_tol_s=0.001,
            scheduling_tolerance_s=0.1,
            scheduling_tolerance_basis="non-application macOS monotonic sleep benchmark (max 5.0975ms, n=150)",
            scheduling_tolerance_benchmark_ref="ml1-monotonic-sleep-jitter-2026-12-30",
            scheduling_tolerance_benchmark_summary={"n": 150, "max_ms": 5.0975},
            evaluated_scheduling_candidates=[{"ms": 1, "selected": False}, {"ms": 100, "selected": True}],
            owner_selected=True,
            selection_utc="2026-12-30T10:42:00Z",
            selection_rationale="Separate arithmetic consistency from real-clock OS wake jitter.",
            rejected_alternatives=[],
            recalibration_triggers=["os_change"],
        )
        ok, errs = tp.validate_timing_policy(
            v2,
            expected_schema_version=2,
            expected_policy_id="test-r3-freeze-v2",
            expected_w_obs_s=40.0,
            expected_t_settle_min_s=15.0,
            expected_delta_max_s=2.0,
            expected_http_timeout_s=15.0,
            expected_numeric_consistency_tol_s=0.001,
            expected_scheduling_tolerance_s=0.1,
            require_frozen_measured=True,
        )
        self.assertTrue(ok, errs)

        # v1 policy MUST NOT pass expected_schema_version=2 or separate clock tolerances.
        import json
        v1_doc = json.loads(v1_path.read_text(encoding="utf-8"))
        self.assertTrue(tp.validate_timing_policy(v1_doc, expected_schema_version=1)[0])
        ok_swap, errs_swap = tp.validate_timing_policy(
            v1_doc, expected_schema_version=2, expected_scheduling_tolerance_s=0.1
        )
        self.assertFalse(ok_swap)
        self.assertIn("policy_schema_version_mismatch", errs_swap)
        self.assertIn("policy_v1_does_not_define_separate_clock_tolerances", errs_swap)

        # Refuse excessive scheduling tolerance or flag tampering.
        with self.assertRaises(ValueError):
            tp.build_derived_timing_policy_v2(
                policy_id="bad", supersedes_policy_id="v1", supersedes_policy_sha256=v1_sha,
                source_run_id="r", source_csv_sha256=csv_sha, base_calibration_report=base_rep,
                observed_action_proxy_p95_s=proxy_p95, configured_steady_state_healthcheck_s=15.0,
                configured_hc_provenance="compose.yaml", policy_settle_floor_s=15.0,
                policy_obs_buffer_s=10.0, policy_delta_max_floor_s=2.0, policy_http_timeout_floor_s=15.0,
                numeric_consistency_tol_s=0.001, scheduling_tolerance_s=2.0,
                scheduling_tolerance_basis="too wide", scheduling_tolerance_benchmark_ref="b",
                scheduling_tolerance_benchmark_summary={}, evaluated_scheduling_candidates=[{"ms": 2000}],
                owner_selected=True, selection_utc="2026-12-30T10:42:00Z", selection_rationale="bad",
                rejected_alternatives=[], recalibration_triggers=[],
            )
        tampered = copy.deepcopy(v2)
        tampered["retroactively_qualifies_prior_runs"] = True
        self.assertFalse(tp.validate_timing_policy(tampered, expected_schema_version=2)[0])
        tampered2 = copy.deepcopy(v2)
        tampered2["clock_tolerances"]["never_widens_delta_max_s"] = False
        self.assertFalse(tp.validate_timing_policy(tampered2, expected_schema_version=2)[0])


if __name__ == "__main__":
    unittest.main()
