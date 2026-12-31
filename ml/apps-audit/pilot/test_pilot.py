"""Offline unit, integration, regression, and parameterized negative tests for ML1 P05F3-F7 v3.

Covers all five round-2 review finding groups plus all eight round-1 invariants, all eight
interruption stages, full F2->F3->F5/F6->F4->F7 integration, malformed nested evidence sweeps,
content-vs-observation identity, shared-seed dependence, and AST static safety checks.
Synthetic fixtures and fake clocks only.
"""
from __future__ import annotations

import ast
import copy
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
PREP_DIR = HERE.parent / "preparation"
for p in (str(HERE), str(PREP_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import calibration as cal
import evaluation as ev
import orchestration as orch
import reporting as rep
import synth_fixtures as sf


def _make_cal_samples(n: int = 3, **overrides: Any) -> list[cal.CalibrationSample]:
    base: list[cal.CalibrationSample] = []
    for i in range(n):
        kwargs: dict[str, Any] = {
            "sample_id": f"cal-{i+1}",
            "branch_role": "control_clone",
            "startup_s": 16.0 + i,
            "signin_s": 0.4 + 0.1 * i,
            "get_file_s": 0.2 + 0.05 * i,
            "shutdown_s": 2.0 + 0.2 * i,
            "healthcheck_interval_s": 15.0,
            "completed": True,
            "interrupted": False,
            "functions_table_rows": 0,
            "webhook_table_rows": 0,
            "evidence_origin": "synthetic",
        }
        kwargs.update(overrides)
        base.append(cal.CalibrationSample(**kwargs))
    return base


def _make_synth_cal_report() -> tuple[dict[str, Any], float, float, float]:
    r = cal.evaluate_calibration(_make_cal_samples(3))
    p = r["candidate_parameters"]
    return r, p["W_obs_s"], p["t_settle_min_s"], p["delta_max_s"]


def _make_post_delete_d1(run_id: str = "d1-synth", **kwargs: Any) -> dict[str, Any]:
    defaults: dict[str, Any] = {
        "target_uploads_status": "not_observed",
        "target_uploads_phys": 0,
        "target_db_logical": 0,
        "target_db_raw": 2,
        "target_chroma_meta": 1,
        "target_chroma_fts_content": 1,
        "target_chroma_queue": 1,
        "target_chroma_raw": 3,
        "file_count": 4,
    }
    defaults.update(kwargs)
    return sf.make_synth_scan_bundle(run_id, **defaults)


def _valid_c_timing(w_obs: float = 20.0) -> dict[str, Any]:
    return {
        "t_act0_s": 1.0,
        "t_deadline_s": 1.0 + w_obs,
        "t_stop_start_s": 1.0 + w_obs,
        "actual_W_s": w_obs,
        "post_response_settle_s": w_obs,
        "window_exceeded": False,
        "completed": True,
        "interrupted": False,
    }


def _valid_d_timing(w_obs: float = 20.0, latency: float = 0.25) -> dict[str, Any]:
    t_act0 = 50.0
    t_deadline = t_act0 + w_obs
    t_re = t_act0 + latency
    t_stop = max(t_deadline, t_re + 5.0)
    return {
        "t_act0_s": t_act0,
        "t_deadline_s": t_deadline,
        "t_req_start_s": t_act0,
        "t_req_end_s": t_re,
        "t_stop_start_s": t_stop,
        "actual_W_s": round(t_stop - t_act0, 4),
        "post_response_settle_s": round(t_stop - t_re, 4),
        "window_exceeded": (t_re + 5.0) > (t_deadline + 0.001),
        "completed": True,
        "interrupted": False,
    }


def _make_stat_meta(idx: int, **overrides: Any) -> dict[str, Any]:
    meta = {
        "replicate_id": f"rep-{idx}",
        "baseline_seed_id": f"seed-{idx}",
        "evidence_bundle_id": f"bundle-{idx}",
        "app_id": "open-webui",
        "app_version": "0.13.5",
        "deletion_path_id": "standalone-file-delete",
        "condition_id": "pilot-v3",
    }
    meta.update(overrides)
    return meta


def _eval_qualified(pair_id: str, t0: Any, c1: Any, d1: Any, **kwargs: Any) -> dict[str, Any]:
    kwargs.setdefault("delete_outcome", "accepted")
    return ev.evaluate_matched_pair(
        pair_id, t0, c1, d1,
        t0_qualified=True, source_immutability_ok=True, clones_verified=True,
        **kwargs,
    )


def _ok_adapter(t0: Any, c1: Any, d1: Any, **kwargs: Any) -> orch.SimulatedBranchAdapter:
    kwargs.setdefault("delete_response", orch.SimulatedDeleteResponse("http_200_ok", 0.25))
    kwargs.setdefault("source_unchanged_at_end", True)
    return orch.SimulatedBranchAdapter(t0_bundle=t0, c1_bundle=c1, d1_bundle=d1, **kwargs)


def _synth_registry() -> dict[str, Any]:
    return {"canaries": [dict(c) for c in sf.SYNTH_CANARY_META]}


class CalibrationAndTimingTest(unittest.TestCase):
    def test_recorder_calibration_validator_and_measured_provenance(self) -> None:
        t = [0.0]
        rec = cal.MonotonicRecorder(clock=lambda: t[0])
        rec.start("startup")
        t[0] = 2.5
        self.assertAlmostEqual(rec.stop("startup"), 2.5)
        self.assertTrue(rec.summary()["complete"])
        with self.assertRaises(ValueError):
            rec.start("startup")
        with self.assertRaises(ValueError):
            rec.stop("missing")
        rec.start("open")
        t[0] = 1.0
        with self.assertRaises(ValueError):
            rec.stop("open")

        cal_rep, w_obs, t_settle, d_max = _make_synth_cal_report()
        self.assertEqual(cal_rep["schema_version"], 4)
        self.assertTrue(cal_rep["synthetic_only"])
        self.assertTrue(cal_rep["not_real_calibration"])
        self.assertFalse(cal_rep["measured_provenance_verified"])
        self.assertFalse(cal_rep["candidate_parameters"]["freeze_permitted"])

        # CalibrationSample omitting completed defaults to False (fail-closed!).
        omitted = [cal.CalibrationSample(f"om-{i}", "control_clone", 1.0, 0.1, 0.1, 1.0) for i in range(3)]
        self.assertEqual(cal.evaluate_calibration(omitted)["status"], "insufficient_samples")

        ok_s, _ = cal.validate_calibration_report(cal_rep, w_obs_s=w_obs, t_settle_min_s=t_settle, delta_max_s=d_max, allow_synthetic_candidates=True)
        self.assertTrue(ok_s)
        # Disallow synthetic when real calibration required, and catch parameter mismatch.
        self.assertFalse(cal.validate_calibration_report(cal_rep, allow_synthetic_candidates=False)[0])
        self.assertFalse(cal.validate_calibration_report(cal_rep, w_obs_s=w_obs + 1.0, allow_synthetic_candidates=True)[0])

        # Measured sample without provenance_ref is rejected!
        no_prov = _make_cal_samples(3, evidence_origin="measured")
        self.assertEqual(cal.evaluate_calibration(no_prov)["status"], "insufficient_samples")
        # Mixed / unknown origins cannot derive parameters.
        mixed = _make_cal_samples(2, evidence_origin="synthetic") + _make_cal_samples(1, sample_id="cal-m", evidence_origin="measured", provenance_ref="ref-1")
        self.assertEqual(cal.evaluate_calibration(mixed)["status"], "rejected_origin_mixed")
        self.assertEqual(cal.evaluate_calibration(_make_cal_samples(3, evidence_origin="unknown"))["status"], "rejected_origin_unknown")
        self.assertEqual(cal.evaluate_calibration(None)["status"], "invalid_input")

    def test_timing_coherence_guards(self) -> None:
        r_bad = cal.assess_timing_comparability(
            {"actual_W_s": 1.0, "post_response_settle_s": 1.0, "window_exceeded": False},
            {"actual_W_s": 1.0, "post_response_settle_s": 5.0, "window_exceeded": False},
            w_obs_s=20.0, t_settle_min_s=5.0, delta_max_s=2.0,
        )
        self.assertIsNone(r_bad["timing_matched"])
        r_ok = cal.assess_timing_comparability(_valid_c_timing(), _valid_d_timing(), w_obs_s=20.0, t_settle_min_s=5.0, delta_max_s=2.0)
        self.assertTrue(r_ok["timing_matched"])
        c_short = {"t_act0_s": 0.0, "t_deadline_s": 20.0, "t_stop_start_s": 1.0, "actual_W_s": 1.0, "post_response_settle_s": 1.0, "window_exceeded": False, "completed": True, "interrupted": False}
        d_short = {"t_act0_s": 10.0, "t_deadline_s": 30.0, "t_req_start_s": 10.0, "t_req_end_s": 10.5, "t_stop_start_s": 11.0, "actual_W_s": 1.0, "post_response_settle_s": 5.0, "window_exceeded": False, "completed": True, "interrupted": False}
        r_short = cal.assess_timing_comparability(c_short, d_short, w_obs_s=20.0, t_settle_min_s=5.0, delta_max_s=2.0)
        self.assertFalse(r_short["timing_matched"])
        self.assertIn("control_stopped_before_common_deadline", r_short["reasons"])
        c_late = {"t_act0_s": 0.0, "t_deadline_s": 20.0, "t_stop_start_s": 21.0, "actual_W_s": 21.0, "post_response_settle_s": 21.0, "window_exceeded": True, "completed": True, "interrupted": False}
        d_late = {"t_act0_s": 30.0, "t_deadline_s": 50.0, "t_req_start_s": 30.0, "t_req_end_s": 30.2, "t_stop_start_s": 51.0, "actual_W_s": 21.0, "post_response_settle_s": 20.8, "window_exceeded": False, "completed": True, "interrupted": False}
        self.assertIn("control_window_exceeded", cal.assess_timing_comparability(c_late, d_late, w_obs_s=20.0, t_settle_min_s=5.0, delta_max_s=2.0)["reasons"])
        # Non-bool or missing completed/interrupted rejected.
        c_bad_int = dict(_valid_c_timing(), interrupted="no")
        self.assertIsNone(cal.assess_timing_comparability(c_bad_int, _valid_d_timing(), w_obs_s=20.0, t_settle_min_s=5.0, delta_max_s=2.0)["timing_matched"])
        c_no_comp = dict(_valid_c_timing())
        c_no_comp.pop("completed")
        self.assertIsNone(cal.assess_timing_comparability(c_no_comp, _valid_d_timing(), w_obs_s=20.0, t_settle_min_s=5.0, delta_max_s=2.0)["timing_matched"])


class Finding1PrepAndCalibrationHandoffTest(unittest.TestCase):
    def test_four_nested_prep_contradictions_and_calibration_handoff_stop_before_delete(self) -> None:
        t0, c1, d1 = sf.make_synth_scan_bundle("t0"), sf.make_synth_scan_bundle("c1"), _make_post_delete_d1()
        cal_rep, w_obs, t_settle, d_max = _make_synth_cal_report()
        with tempfile.TemporaryDirectory() as td:
            base_prep = sf.build_real_f2_prep_report(Path(td), pair_id="p-f1")

            # Exact 4 external-review reproductions + extra nested contradictions -> 0 delete calls!
            for label, mut in (
                ("exit_code=3", lambda r: r.__setitem__("exit_code", 3)),
                ("control.branch_eligible=False", lambda r: r["control"].__setitem__("branch_eligible", False)),
                ("storage.storage_gate_ok=False", lambda r: r["storage"].__setitem__("storage_gate_ok", False)),
                ("control_removed", lambda r: r.pop("control")),
                ("compose_removed", lambda r: r.pop("compose")),
                ("pair_id_mismatch", lambda r: r["identity"].__setitem__("pair_id", "other-pair")),
                ("storage_free_below_min", lambda r: r["storage"]["measured_values"].__setitem__("measured_free_gib", 1.0)),
            ):
                with self.subTest(case=label):
                    pr = copy.deepcopy(base_prep)
                    mut(pr)
                    ad = _ok_adapter(t0, c1, d1)
                    res = orch.run_simulated_pilot(
                        "p-f1", ad, prep_report=pr, calibration_report=cal_rep,
                        w_obs_s=w_obs, t_settle_min_s=t_settle, delta_max_s=d_max,
                        authorization_token="SIM",
                    )
                    self.assertEqual(res["final_state"], "invalidated_pair")
                    self.assertEqual(ad.delete_call_count, 0)
                    self.assertFalse(res["preparation_validated"])

            # Qualified workflow WITHOUT calibration_report refused (0 delete calls).
            ad_nc = _ok_adapter(t0, c1, d1)
            r_nc = orch.run_simulated_pilot("p-f1", ad_nc, prep_report=base_prep, calibration_report=None, authorization_token="SIM")
            self.assertEqual(r_nc["final_state"], "invalidated_pair")
            self.assertEqual(ad_nc.delete_call_count, 0)

            # Qualified workflow WITH mismatched calibration parameter refused (0 delete calls).
            ad_mm = _ok_adapter(t0, c1, d1)
            r_mm = orch.run_simulated_pilot("p-f1", ad_mm, prep_report=base_prep, calibration_report=cal_rep, w_obs_s=99.0, t_settle_min_s=t_settle, delta_max_s=d_max, authorization_token="SIM")
            self.assertEqual(r_mm["final_state"], "invalidated_pair")
            self.assertEqual(ad_mm.delete_call_count, 0)

            # explicit_synthetic_demo mode allowed, clearly un-qualified & synthetic!
            ad_demo = _ok_adapter(t0, c1, d1)
            r_demo = orch.run_simulated_pilot("p-f1", ad_demo, prep_report=base_prep, timing_mode="explicit_synthetic_demo", authorization_token="SIM")
            self.assertEqual(r_demo["final_state"], "evaluated")
            self.assertFalse(r_demo["qualified_integrated_workflow"])
            self.assertEqual(r_demo["timing_source"], "explicit_synthetic_demo_parameters")
            self.assertFalse(r_demo["calibration_is_real"])

            # Simulator omitting delete_response and source_unchanged_at_end fails closed!
            ad_def = orch.SimulatedBranchAdapter(t0_bundle=t0, c1_bundle=c1, d1_bundle=d1)
            r_def_sim = orch.run_simulated_pilot(
                "p-f1", ad_def, prep_report=base_prep, calibration_report=cal_rep,
                w_obs_s=w_obs, t_settle_min_s=t_settle, delta_max_s=d_max, authorization_token="SIM",
            )
            self.assertEqual(r_def_sim["final_state"], "invalidated_pair")
            self.assertEqual(r_def_sim["delete_outcome"], "uncertain")
            self.assertTrue(r_def_sim["reconciliation_required"])

            # Broken C1 or broken T0 stops at invalidated_control with 0 delete calls!
            c1_lost = sf.make_synth_scan_bundle("c1-lost", target_db_logical=0, target_uploads_status="not_observed", target_uploads_phys=0)
            ad_bad_c = _ok_adapter(t0, c1_lost, d1)
            r_bad_c = orch.run_simulated_pilot(
                "p-f1", ad_bad_c, prep_report=base_prep, calibration_report=cal_rep,
                w_obs_s=w_obs, t_settle_min_s=t_settle, delta_max_s=d_max, authorization_token="SIM",
            )
            self.assertEqual(r_bad_c["final_state"], "invalidated_control")
            self.assertEqual(ad_bad_c.delete_call_count, 0)

            t0_empty = sf.make_synth_scan_bundle("t0-empty", target_db_logical=0)
            ad_bad_t0 = _ok_adapter(t0_empty, c1, d1)
            r_bad_t0 = orch.run_simulated_pilot(
                "p-f1", ad_bad_t0, prep_report=base_prep, calibration_report=cal_rep,
                w_obs_s=w_obs, t_settle_min_s=t_settle, delta_max_s=d_max, authorization_token="SIM",
            )
            self.assertEqual(r_bad_t0["final_state"], "invalidated_control")
            self.assertEqual(ad_bad_t0.delete_call_count, 0)

            # Complete qualified integrated workflow (F2 -> F3 -> F5/F6 -> F4 -> F7)!
            ad_ok = _ok_adapter(t0, c1, d1)
            r_ok = orch.run_simulated_pilot(
                "p-f1", ad_ok, prep_report=base_prep, calibration_report=cal_rep,
                expected_registry=_synth_registry(),
                w_obs_s=w_obs, t_settle_min_s=t_settle, delta_max_s=d_max,
                authorization_token="SIM", statistical_unit_meta=_make_stat_meta(1),
            )
            self.assertEqual(r_ok["final_state"], "evaluated")
            self.assertTrue(r_ok["qualified_integrated_workflow"])
            self.assertFalse(r_ok["calibration_is_real"])
            self.assertEqual(r_ok["timing_source"], "synthetic_calibration_candidates")
            self.assertEqual(r_ok["evaluation"]["evidence_origin"], "synthetic")
            self.assertEqual(r_ok["evaluation"]["overall_status"], "valid_comparable")
            self.assertFalse(r_ok["resource_lifecycle"]["runtime_volumes_materialized"])
            self.assertEqual(len(r_ok["completed_stages"]), 8)


class Finding2CrossBundleIdentityAndCoverageTest(unittest.TestCase):
    def test_all_four_v2_f2_reproductions_and_valid_store_scoped_partial(self) -> None:
        t0, c1, d1 = sf.make_synth_scan_bundle("t0"), sf.make_synth_scan_bundle("c1"), _make_post_delete_d1()

        # 2a: target canary_id changed inside D1 -> rejected!
        d1_cid = copy.deepcopy(d1)
        for r in d1_cid["observations"]["observations"]:
            if r["canary_kind"] == "target":
                r["canary_id"] = "DIFF-TARGET-99"
        r2a = _eval_qualified("p-2a", t0, c1, d1_cid, expected_registry=_synth_registry(), control_timing=_valid_c_timing(), treatment_timing=_valid_d_timing(), w_obs_s=20.0, t_settle_min_s=5.0, delta_max_s=2.0)
        self.assertFalse(r2a["statistically_eligible"])
        self.assertFalse(r2a["evidence_valid"])
        self.assertIn("cross_bundle_canary_identity_mismatch:d1", r2a["structural_errors"])

        # 2b: extra target canary with different ID -> rejected (no silent overwrite!).
        d1_extra = copy.deepcopy(d1)
        for sid in ("uploads", "webui_db", "vector_db", "cache"):
            ex = copy.deepcopy([r for r in d1_extra["observations"]["observations"] if r["store_id"] == sid and r["canary_kind"] == "target"][0])
            ex["canary_id"] = "EXTRA-TARGET-02"
            d1_extra["observations"]["observations"].append(ex)
        r2b = _eval_qualified("p-2b", t0, c1, d1_extra, control_timing=_valid_c_timing(), treatment_timing=_valid_d_timing(), w_obs_s=20.0, t_settle_min_s=5.0, delta_max_s=2.0)
        self.assertFalse(r2b["statistically_eligible"])
        self.assertFalse(r2b["evidence_valid"])
        self.assertTrue(any("unsupported_role_cardinality" in e for e in r2b["structural_errors"]))

        # 2c: coverage_complete_in_scope=False with snapshot_id omitted -> never valid_comparable!
        d1_cov = copy.deepcopy(d1)
        d1_cov["summary"]["coverage_complete_in_scope"] = False
        d1_cov["summary"].pop("snapshot_id", None)
        r2c = _eval_qualified("p-2c", t0, c1, d1_cov, control_timing=_valid_c_timing(), treatment_timing=_valid_d_timing(), w_obs_s=20.0, t_settle_min_s=5.0, delta_max_s=2.0)
        self.assertNotEqual(r2c["overall_status"], "valid_comparable")
        self.assertFalse(r2c["statistically_eligible"])

        # Legitimate incomplete D1 (consistent basis="unavailable" & exit_code=4): preserves store-scoped contrast!
        d1_inc = copy.deepcopy(d1)
        d1_inc["summary"]["coverage_complete_in_scope"] = False
        d1_inc["summary"]["snapshot_identity_basis"] = "unavailable"
        d1_inc["summary"]["exit_code"] = 4
        d1_inc["summary"].pop("snapshot_id", None)
        r_inc = _eval_qualified("p-inc", t0, c1, d1_inc, control_timing=_valid_c_timing(), treatment_timing=_valid_d_timing(), w_obs_s=20.0, t_settle_min_s=5.0, delta_max_s=2.0)
        self.assertEqual(r_inc["overall_status"], "partially_inconclusive")
        self.assertFalse(r_inc["statistically_eligible"])
        self.assertEqual(r_inc["contrasts"]["C1_vs_D1"]["webui_db"]["logical_records"]["right"], 0)

        # 2d: same run_id across T0, C1, D1 -> rejected!
        r2d = _eval_qualified(
            "p-2d",
            sf.make_synth_scan_bundle("SAME"),
            sf.make_synth_scan_bundle("SAME"),
            _make_post_delete_d1("SAME"),
            control_timing=_valid_c_timing(), treatment_timing=_valid_d_timing(),
            w_obs_s=20.0, t_settle_min_s=5.0, delta_max_s=2.0,
        )
        self.assertFalse(r2d["statistically_eligible"])
        self.assertFalse(r2d["evidence_valid"])
        self.assertIn("duplicate_run_id_across_bundles:SAME", r2d["structural_errors"])

        # T0 empty / non-populated bundle fails control_valid even when t0_qualified=True!
        t0_empty = sf.make_synth_scan_bundle("t0-empty", target_db_logical=0)
        r_t0e = _eval_qualified("p-t0e", t0_empty, c1, d1)
        self.assertFalse(r_t0e["control_valid"])
        self.assertIn("t0_baseline_content_invalid", r_t0e["pair_invalidation_reasons"])

        # Identical content snapshot_id across independent T0/C1/D1 with distinct run_id & obs_id IS valid!
        c1_same_snap = sf.make_synth_scan_bundle("c1-indep")
        c1_same_snap["summary"]["snapshot_id"] = t0["summary"]["snapshot_id"]
        r_same_content = _eval_qualified("p-sc", t0, c1_same_snap, d1, control_timing=_valid_c_timing(), treatment_timing=_valid_d_timing(), w_obs_s=20.0, t_settle_min_s=5.0, delta_max_s=2.0)
        self.assertEqual(r_same_content["overall_status"], "valid_comparable")


class Finding3EvidenceOriginNonPromotionTest(unittest.TestCase):
    def test_forced_measured_and_unverified_measured_blocked_across_evaluator_and_reporter(self) -> None:
        t0, c1, d1 = sf.make_synth_scan_bundle("t0"), sf.make_synth_scan_bundle("c1"), _make_post_delete_d1()

        # Direct v2 reproduction: forced_evidence_origin="measured" MUST fail closed!
        r3 = _eval_qualified(
            "p-3", t0, c1, d1,
            forced_evidence_origin="measured",
            control_timing=_valid_c_timing(), treatment_timing=_valid_d_timing(),
            w_obs_s=20.0, t_settle_min_s=5.0, delta_max_s=2.0,
            statistical_unit_meta=_make_stat_meta(1),
        )
        self.assertNotEqual(r3["evidence_origin"], "measured")
        self.assertEqual(r3["evidence_origin"], "unknown")
        self.assertTrue(r3["not_experimental_results"])
        self.assertFalse(r3["statistically_eligible"])
        self.assertIn("unsupported_origin_override_promotion", r3["structural_errors"])
        agg3 = rep.aggregate_evaluations([r3])
        self.assertTrue(agg3["not_experimental_results"])
        self.assertIn("NON-EXPERIMENTAL OUTPUT", rep.render_markdown_summary(agg3))

        # Bundles claiming "measured" without measured_provenance downgrade to "unknown".
        tm, cm, dm = copy.deepcopy(t0), copy.deepcopy(c1), copy.deepcopy(d1)
        for b in (tm, cm, dm):
            b["evidence_origin"] = "measured"
            b["synthetic_only"] = False
            b["not_experimental_results"] = False
        rm = _eval_qualified("p-m", tm, cm, dm, statistical_unit_meta=_make_stat_meta(2))
        self.assertEqual(rm["evidence_origin"], "unknown")
        self.assertFalse(rm["measured_provenance_verified"])
        self.assertIn("unverified_measured_origin_downgraded", rm["structural_errors"])

        # Reporting rejects contradictory top-level "measured" vs statistical_unit "synthetic".
        r_spoof = _eval_qualified("p-sp", t0, c1, d1, control_timing=_valid_c_timing(), treatment_timing=_valid_d_timing(), w_obs_s=20.0, t_settle_min_s=5.0, delta_max_s=2.0, statistical_unit_meta=_make_stat_meta(3))
        r_spoof["evidence_origin"] = "measured"
        r_spoof["synthetic_only"] = False
        r_spoof["not_experimental_results"] = False
        r_spoof["measured_provenance_verified"] = True
        agg_sp = rep.aggregate_evaluations([r_spoof])
        self.assertEqual(agg_sp["independent_run_units_accepted"], 0)
        self.assertEqual(agg_sp["rejected_inputs"][0]["reason"], "contradictory_evaluation_record")
        self.assertEqual(agg_sp["evidence_origin"], "unknown")
        self.assertTrue(agg_sp["not_experimental_results"])


class Finding4StatisticalIndependenceTest(unittest.TestCase):
    def _build_five(self, mode: str) -> list[dict[str, Any]]:
        out = []
        shared_snap = "sha256:" + "d" * 64
        for i in range(5):
            ti = sf.make_synth_scan_bundle(f"t0-{i}", snapshot_seed_tag=f"s-{i}")
            ci = sf.make_synth_scan_bundle(f"c1-{i}", snapshot_seed_tag=f"s-{i}")
            di = _make_post_delete_d1(f"d1-{i}", snapshot_seed_tag=f"s-{i}")
            if mode == "same_d1_unverified":
                di["summary"]["snapshot_id"] = shared_snap
                di["branch_instance_id"] = None
            elif mode == "same_d1_indep_instances":
                di["summary"]["snapshot_id"] = shared_snap
                di["branch_instance_id"] = f"unique-d1-inst-{i}"
            m = _make_stat_meta(
                i,
                app_version=(f"0.13.{i}" if mode == "diff_ver" else "0.13.5"),
                baseline_seed_id=("SHARED-SEED" if mode == "same_seed" else f"seed-{i}"),
            )
            out.append(_eval_qualified(
                f"p-{i}", ti, ci, di,
                control_timing=_valid_c_timing(), treatment_timing=_valid_d_timing(),
                w_obs_s=20.0, t_settle_min_s=5.0, delta_max_s=2.0,
                statistical_unit_meta=m,
            ))
        return out

    def test_v2_f4_reproductions_and_content_vs_observation_distinction(self) -> None:
        # Case A: different app_version -> pooling refused!
        ra = rep.aggregate_evaluations(self._build_five("diff_ver"))
        self.assertIn("mixed_app_versions", ra["heterogeneity_reasons"])
        self.assertIsNone(ra["binary_summaries"]["H1_logical_db_removal"]["ci_95_low"])

        # Case B: reused D1 snapshot without distinct branch_instance_ids -> CI suppressed!
        rb = rep.aggregate_evaluations(self._build_five("same_d1_unverified"))
        self.assertIsNone(rb["binary_summaries"]["H1_logical_db_removal"]["ci_95_low"])
        self.assertEqual(rb["binary_summaries"]["H1_logical_db_removal"]["ci_status"], "independence_unverified_reused_d1_snapshot")

        # Case B contrast: identical D1 content hash WITH distinct run/obs/branch_instance IDs -> ALLOWED!
        rb_ok = rep.aggregate_evaluations(self._build_five("same_d1_indep_instances"))
        self.assertEqual(rb_ok["binary_summaries"]["H1_logical_db_removal"]["ci_status"], "wilson_score_95_computed")
        self.assertIsNotNone(rb_ok["binary_summaries"]["H1_logical_db_removal"]["ci_95_low"])

        # Case C: shared baseline_seed_id -> descriptive kept, naive Wilson CI suppressed!
        rc = rep.aggregate_evaluations(self._build_five("same_seed"))
        self.assertEqual(rc["independent_run_units_accepted"], 5)
        self.assertTrue(rc["dependence_assessment"]["shared_baseline_seed_detected"])
        self.assertIsNone(rc["binary_summaries"]["H1_logical_db_removal"]["ci_95_low"])
        self.assertEqual(rc["binary_summaries"]["H1_logical_db_removal"]["ci_status"], "shared_baseline_seed_dependence_ci_suppressed")

        # Reused single run_id across different pair_ids -> rejected!
        ev5 = self._build_five("ok")
        ev5[1]["statistical_unit"]["run_ids"]["d1"] = ev5[0]["statistical_unit"]["run_ids"]["d1"]
        rr = rep.aggregate_evaluations(ev5)
        self.assertEqual(rr["independent_run_units_accepted"], 4)
        self.assertEqual(rr["rejected_inputs"][0]["reason"], "reused_run_id_pseudoreplication")

        # Empty / non-list refused.
        self.assertEqual(rep.aggregate_evaluations([])["status"], "empty_input")
        self.assertEqual(rep.aggregate_evaluations("bad")["status"], "invalid_input")


class Finding5MalformedNestedEvidenceAndAllV1InvariantsTest(unittest.TestCase):
    def test_parameterized_malformed_nested_structures_never_raise_or_pass(self) -> None:
        t0, c1, d1 = sf.make_synth_scan_bundle("t0"), sf.make_synth_scan_bundle("c1"), _make_post_delete_d1()
        mutations = [
            ("uploads_target_str", lambda b: b["details"]["uploads_files"].__setitem__("target", "not-a-dict")),
            ("uploads_files_list", lambda b: b["details"].__setitem__("uploads_files", [])),
            ("ownership_str", lambda b: b["details"].__setitem__("ownership_mappings_ok", "yes")),
            ("ownership_val_str", lambda b: b["details"]["ownership_mappings_ok"].__setitem__("target", "true")),
            ("row_counts_bool", lambda b: b["details"]["webui_db_row_counts"].__setitem__("file", True)),
            ("chroma_target_int", lambda b: b["details"]["chroma_components"].__setitem__("target", 123)),
            ("chroma_col_str", lambda b: b["details"]["chroma_components"]["target"].__setitem__("collection_present", "true")),
            ("cache_audit_list", lambda b: b.__setitem__("cache_audit", [])),
            ("cache_hits_bool", lambda b: b["cache_audit"].__setitem__("marker_hits", True)),
            ("obs_row_str", lambda b: b["observations"]["observations"].__setitem__(0, "bad")),
            ("hot_journal_str", lambda b: b["details"].__setitem__("hot_journal_present", "false")),
            ("exit_code_bool", lambda b: b["summary"].__setitem__("exit_code", False)),
            ("cov_complete_str", lambda b: b["summary"].__setitem__("coverage_complete_in_scope", "true")),
        ]
        for name, mut in mutations:
            with self.subTest(case=name):
                bm = copy.deepcopy(d1)
                mut(bm)
                res = _eval_qualified(f"mal-{name}", t0, c1, bm)
                self.assertFalse(res["statistically_eligible"])
                self.assertFalse(res["pair_valid_for_attribution"])
                self.assertEqual(res["evidence_origin"], "synthetic")

        # Malformed reporting inputs never crash.
        e_base = _eval_qualified("p-m", t0, c1, d1, statistical_unit_meta=_make_stat_meta(1))
        e_bad_hyp = copy.deepcopy(e_base)
        e_bad_hyp["hypotheses"] = "not-a-dict"
        self.assertEqual(rep.aggregate_evaluations([e_bad_hyp])["independent_run_units_accepted"], 0)
        self.assertIn("Invalid Report Input", rep.render_markdown_summary("bad"))

    def test_v1_attribution_over_deletion_contamination_and_all_eight_interrupts(self) -> None:
        t0, c1, d1 = sf.make_synth_scan_bundle("t0"), sf.make_synth_scan_bundle("c1"), _make_post_delete_d1()
        for outcome, exp_h in (("rejected", "non_attributable_treatment_rejected"), ("uncertain", "inconclusive_treatment_uncertain")):
            r = _eval_qualified(f"o-{outcome}", t0, c1, d1, delete_outcome=outcome)
            self.assertFalse(r["pair_valid_for_attribution"])
            self.assertEqual(r["hypotheses"]["H1_logical_db_removal"]["outcome"], exp_h)

        d1_od = _make_post_delete_d1(retained_uploads_sha256="f" * 64)
        self.assertEqual(_eval_qualified("od1", t0, c1, d1_od, over_deletion_evidence={"note": "x"})["hypotheses"]["H5_retained_preservation"]["over_deletion_status"], "possible_over_deletion")
        self.assertEqual(_eval_qualified("od2", t0, c1, d1_od, over_deletion_evidence={"replicated_control_clean": True, "source_handler_linked": True, "export_defect_ruled_out": True, "evidence_ref": "ev-1"})["hypotheses"]["H5_retained_preservation"]["over_deletion_status"], "confirmed_over_deletion")

        # Liar summary + cache contaminated.
        d1_liar = _make_post_delete_d1(neg_contaminated_store="other_artifacts")
        d1_liar["summary"]["negative_control_status"] = "clean"
        d1_liar["summary"]["negative_control_clean"] = True
        d1_liar["summary"]["negative_control_hits"] = []
        self.assertEqual(_eval_qualified("liar", t0, c1, d1_liar)["overall_status"], "contaminated")

        # All 8 interruption stages + unknown stage.
        cal_rep, w_obs, t_settle, d_max = _make_synth_cal_report()
        stages = (
            "t0_archive_export", "extract_control_volume", "start_control_container", "export_control_snapshot",
            "extract_treatment_volume", "start_treatment_container", "export_treatment_snapshot", "offline_scan_and_audit",
        )
        with tempfile.TemporaryDirectory() as td:
            prep_rep = sf.build_real_f2_prep_report(Path(td), pair_id="p-int")
            for idx, stg in enumerate(stages):
                ad = _ok_adapter(t0, c1, d1, interrupt_at_stage=stg)
                res = orch.run_simulated_pilot("p-int", ad, prep_report=prep_rep, calibration_report=cal_rep, w_obs_s=w_obs, t_settle_min_s=t_settle, delta_max_s=d_max, authorization_token="SIM")
                self.assertEqual(res["final_state"], "interrupted")
                self.assertNotIn(stg, res["completed_stages"])
                self.assertEqual(ad.delete_call_count, 0 if idx <= 5 else 1)

            ad_unk = _ok_adapter(t0, c1, d1, interrupt_at_stage="bogus")
            self.assertEqual(orch.run_simulated_pilot("p-int", ad_unk, prep_report=prep_rep, calibration_report=cal_rep, w_obs_s=w_obs, t_settle_min_s=t_settle, delta_max_s=d_max, authorization_token="SIM")["final_state"], "manual_recovery_required")


class Round3Defect1And2RegressionTest(unittest.TestCase):
    def test_v3_defect1_missing_unknown_and_not_submitted_delete_outcome_fail_closed(self) -> None:
        t0, c1, d1 = sf.make_synth_scan_bundle("t0"), sf.make_synth_scan_bundle("c1"), _make_post_delete_d1("d1")

        # Exact v3 external reproduction: delete_outcome omitted completely!
        r_omit = ev.evaluate_matched_pair(
            "p-omit", t0, c1, d1,
            t0_qualified=True, source_immutability_ok=True, clones_verified=True,
            control_timing=_valid_c_timing(), treatment_timing=_valid_d_timing(),
            w_obs_s=20.0, t_settle_min_s=5.0, delta_max_s=2.0,
            statistical_unit_meta=_make_stat_meta(1),
        )
        self.assertEqual(r_omit["delete_outcome"], "unknown")
        self.assertNotEqual(r_omit["overall_status"], "valid_comparable")
        self.assertEqual(r_omit["overall_status"], "inconclusive_delete_outcome")
        self.assertFalse(r_omit["treatment_accepted"])
        self.assertFalse(r_omit["pair_valid_for_attribution"])
        self.assertFalse(r_omit["statistically_eligible"])
        self.assertEqual(r_omit["hypotheses"]["H1_logical_db_removal"]["outcome"], "inconclusive_treatment_unknown")
        # Descriptive contrast still preserved!
        self.assertEqual(r_omit["contrasts"]["C1_vs_D1"]["webui_db"]["logical_records"]["right"], 0)
        self.assertTrue(ev.validate_evaluation_record(r_omit)[0])

        # Explicit None and not_submitted also fail closed with distinct semantics.
        r_none = ev.evaluate_matched_pair(
            "p-none-del", t0, c1, d1,
            t0_qualified=True, source_immutability_ok=True, clones_verified=True,
            delete_outcome=None,
            control_timing=_valid_c_timing(), treatment_timing=_valid_d_timing(),
            w_obs_s=20.0, t_settle_min_s=5.0, delta_max_s=2.0,
        )
        self.assertEqual(r_none["delete_outcome"], "unknown")
        self.assertFalse(r_none["statistically_eligible"])

        r_ns = ev.evaluate_matched_pair(
            "p-ns", t0, c1, d1,
            t0_qualified=True, source_immutability_ok=True, clones_verified=True,
            delete_outcome="not_submitted",
            control_timing=_valid_c_timing(), treatment_timing=_valid_d_timing(),
            w_obs_s=20.0, t_settle_min_s=5.0, delta_max_s=2.0,
        )
        self.assertEqual(r_ns["overall_status"], "delete_not_submitted_no_treatment")
        self.assertEqual(r_ns["hypotheses"]["H1_logical_db_removal"]["outcome"], "non_attributable_no_treatment")
        self.assertFalse(r_ns["statistically_eligible"])
        self.assertTrue(ev.validate_evaluation_record(r_ns)[0])

    def test_v3_defect2_stale_contradictory_reports_rejected_and_mixed_batch_distinguishes_negatives(self) -> None:
        def _mk_pair(idx: int, *, target_db_logical: int = 0, delete_outcome: str = "accepted", latency: float = 0.25) -> dict[str, Any]:
            ti = sf.make_synth_scan_bundle(f"t0-r3-{idx}", snapshot_seed_tag=f"r3-{idx}")
            ci = sf.make_synth_scan_bundle(f"c1-r3-{idx}", snapshot_seed_tag=f"r3-{idx}")
            di = _make_post_delete_d1(f"d1-r3-{idx}", snapshot_seed_tag=f"r3-{idx}", target_db_logical=target_db_logical)
            return _eval_qualified(
                f"p-r3-{idx}", ti, ci, di,
                delete_outcome=delete_outcome,
                control_timing=_valid_c_timing(), treatment_timing=_valid_d_timing(latency=latency),
                w_obs_s=20.0, t_settle_min_s=5.0, delta_max_s=2.0,
                statistical_unit_meta=_make_stat_meta(idx),
            )

        base5 = [_mk_pair(i) for i in range(5)]

        # Exact v3 external reproductions: 2A (stale delete_outcome="rejected") and 2B (stale timing_matched=False).
        for label, mut in (
            ("stale_delete_rejected", lambda r: r.__setitem__("delete_outcome", "rejected")),
            ("stale_timing_false", lambda r: r["timing"].__setitem__("timing_matched", False)),
            ("stale_contaminated", lambda r: r.__setitem__("contaminated", True)),
            ("stale_evidence_invalid", lambda r: r.__setitem__("evidence_valid", False)),
            ("stale_control_invalid", lambda r: r.__setitem__("control_valid", False)),
            ("stale_struct_errors", lambda r: r.__setitem__("structural_errors", ["err"])),
            ("stale_inval_reasons", lambda r: r.__setitem__("pair_invalidation_reasons", ["bad"])),
            ("stale_incomp_store", lambda r: r.__setitem__("store_scoped_inconclusive", {"cache": "modified"})),
            ("stale_missing_d1_snap", lambda r: r["statistical_unit"]["snapshot_ids"].__setitem__("d1", None)),
            ("stale_window_exceeded", lambda r: r["timing"].__setitem__("window_exceeded", True)),
            ("stale_timing_reasons", lambda r: r["timing"].__setitem__("reasons", ["skew"])),
            ("stale_h4_no_h1", lambda r: (r["hypotheses"]["H1_logical_db_removal"].__setitem__("outcome", "contradicted"), r["hypotheses"]["H4_sqlite_physical_traces"].__setitem__("outcome", "supported"))),
            ("stale_h5_confirmed_blocked", lambda r: (r["hypotheses"]["H5_retained_preservation"].__setitem__("over_deletion_status", "confirmed_over_deletion"), r["hypotheses"]["H5_retained_preservation"].__setitem__("confirmation_blocked_reasons", ["missing"]))),
            ("stale_not_exp_false_on_synth", lambda r: r.__setitem__("not_experimental_results", False)),
        ):
            with self.subTest(case=label):
                tampered = copy.deepcopy(base5)
                for x in tampered:
                    mut(x)
                agg = rep.aggregate_evaluations(tampered)
                self.assertEqual(agg["independent_run_units_accepted"], 0)
                self.assertEqual(len(agg["rejected_inputs"]), 5)
                self.assertEqual(agg["status"], "all_inputs_rejected")
                h1 = agg["binary_summaries"]["H1_logical_db_removal"]
                self.assertEqual(h1["n"], 0)
                self.assertIsNone(h1["ci_95_low"])

        # Mixed batch: 3 legitimate positive + 2 legitimate negative + 1 consistent rejected
        # + 1 consistent timing_unmatched + 1 stale contradictory -> ONLY the 5 eligible enter n!
        stale = _mk_pair(99)
        stale["delete_outcome"] = "rejected"
        mixed = [
            _mk_pair(10, target_db_logical=0),
            _mk_pair(11, target_db_logical=0),
            _mk_pair(12, target_db_logical=0),
            _mk_pair(13, target_db_logical=1),  # legitimate negative (H1 contradicted)
            _mk_pair(14, target_db_logical=1),  # legitimate negative (H1 contradicted)
            _mk_pair(15, delete_outcome="rejected"),  # valid descriptive, excluded from CI
            _mk_pair(16, latency=25.0),  # valid timing_unmatched, excluded from CI
            stale,  # contradictory -> rejected_inputs completely!
        ]
        agg_m = rep.aggregate_evaluations(mixed)
        self.assertEqual(agg_m["independent_run_units_accepted"], 7)
        self.assertEqual(len(agg_m["rejected_inputs"]), 1)
        self.assertEqual(agg_m["rejected_inputs"][0]["reason"], "contradictory_evaluation_record")
        h1_m = agg_m["binary_summaries"]["H1_logical_db_removal"]
        self.assertEqual(h1_m["k"], 3)
        self.assertEqual(h1_m["n"], 5)
        self.assertEqual(h1_m["proportion"], 0.6)
        self.assertEqual(h1_m["ci_status"], "wilson_score_95_computed")
        # Descriptive count includes the 3 eligible + 1 valid timing_unmatched run (=4), while CI denominator excludes timing_unmatched (n=5, k=3).
        self.assertEqual(agg_m["hypothesis_counts"]["H1_logical_db_removal"]["supported"], 4)
        self.assertEqual(agg_m["hypothesis_counts"]["H1_logical_db_removal"]["contradicted"], 2)
        self.assertEqual(agg_m["hypothesis_counts"]["H1_logical_db_removal"]["non_attributable_treatment_rejected"], 1)


class V2TimingPolicyAndRegressionTest(unittest.TestCase):
    """Regression suite covering all 9 prospective v2 timing policy requirements."""

    def _v2_c(
        self,
        *,
        actual_w: float = 40.005154,
        policy_id: str = "r3-freeze-v2",
        policy_sha: str | None = "f" * 64,
        num_tol: float = 0.001,
        sched_tol: float = 0.1,
        window_exceeded: bool | None = None,
        oversleep_exceeded: bool | None = None,
    ) -> dict[str, Any]:
        t0 = 100.0
        td = t0 + 40.0
        ts = t0 + actual_w
        dev = round(ts - td, 6)
        we = (actual_w > 40.0 + sched_tol) if window_exceeded is None else window_exceeded
        oe = ((ts - td) > sched_tol) if oversleep_exceeded is None else oversleep_exceeded
        out: dict[str, Any] = {
            "completed": True,
            "interrupted": False,
            "policy_schema_version": 2,
            "policy_id": policy_id,
            "numeric_consistency_tol_s": num_tol,
            "scheduling_tolerance_s": sched_tol,
            "t_act0_s": t0,
            "t_deadline_s": td,
            "t_stop_start_s": round(ts, 6),
            "actual_W_s": round(actual_w, 6),
            "post_response_settle_s": round(actual_w, 6),
            "scheduling_deviation_s": dev,
            "window_exceeded": we,
            "scheduling_oversleep_exceeded": oe,
        }
        if policy_sha is not None:
            out["policy_sha256"] = policy_sha
        return out

    def _v2_d(
        self,
        *,
        req_latency: float = 0.25,
        extra_oversleep: float = 0.0,
        settle_override: float | None = None,
        policy_id: str = "r3-freeze-v2",
        policy_sha: str | None = "f" * 64,
        num_tol: float = 0.001,
        sched_tol: float = 0.1,
        window_exceeded: bool | None = None,
        oversleep_exceeded: bool | None = None,
    ) -> dict[str, Any]:
        t0 = 200.0
        td = t0 + 40.0
        t_re = t0 + req_latency
        target = max(td, t_re + 15.0)
        ts = (t_re + settle_override) if settle_override is not None else (target + extra_oversleep)
        actual_w = round(ts - t0, 6)
        settle = round(ts - t_re, 6)
        dev = round(ts - target, 6)
        we = ((t_re + 15.0) > (td + num_tol)) if window_exceeded is None else window_exceeded
        oe = ((ts - target) > sched_tol) if oversleep_exceeded is None else oversleep_exceeded
        out: dict[str, Any] = {
            "completed": True,
            "interrupted": False,
            "policy_schema_version": 2,
            "policy_id": policy_id,
            "numeric_consistency_tol_s": num_tol,
            "scheduling_tolerance_s": sched_tol,
            "t_act0_s": t0,
            "t_deadline_s": td,
            "t_req_start_s": t0,
            "t_req_end_s": round(t_re, 6),
            "t_stop_start_s": round(ts, 6),
            "actual_W_s": actual_w,
            "post_response_settle_s": settle,
            "scheduling_deviation_s": dev,
            "window_exceeded": we,
            "scheduling_oversleep_exceeded": oe,
        }
        if policy_sha is not None:
            out["policy_sha256"] = policy_sha
        return out

    def test_historical_original_control_remains_ineligible_across_all_modes(self) -> None:
        # Exact preserved historical Branch C timing record (open-webui-p05f-r3-c-001).
        hist_c = {
            "completed": True,
            "interrupted": False,
            "t_act0_s": 5419.297853,
            "t_deadline_s": 5459.297853,
            "t_stop_start_s": 5459.303008,
            "actual_W_s": 40.005154,
            "post_response_settle_s": 40.005154,
            "window_exceeded": True,
        }
        ideal_d_v1 = {
            "completed": True,
            "interrupted": False,
            "t_act0_s": 6000.0,
            "t_deadline_s": 6040.0,
            "t_req_start_s": 6000.0,
            "t_req_end_s": 6000.25,
            "t_stop_start_s": 6040.0,
            "actual_W_s": 40.0,
            "post_response_settle_s": 39.75,
            "window_exceeded": False,
        }
        r_001 = cal.assess_timing_comparability(hist_c, ideal_d_v1, w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0, clock_tolerance_s=0.001)
        self.assertFalse(r_001["timing_matched"])
        self.assertEqual(r_001["reasons"], ["control_window_exceeded"])

        r_100 = cal.assess_timing_comparability(hist_c, ideal_d_v1, w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0, clock_tolerance_s=0.1)
        self.assertFalse(r_100["timing_matched"])
        self.assertIn("control_window_exceeded_flag_contradicts_timestamps", r_100["reasons"])
        self.assertIn("control_window_exceeded", r_100["reasons"])

        r_mix = cal.assess_timing_comparability(hist_c, self._v2_d(), w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0)
        self.assertFalse(r_mix["timing_matched"])
        self.assertIn("mixed_policy_version", r_mix["reasons"])
        self.assertIn("control_window_exceeded", r_mix["reasons"])

    def test_v2_normal_os_jitter_passes_and_all_failure_modes_fail(self) -> None:
        # Normal OS deviations (+5.154 ms, +85 ms) pass cleanly under v2 100 ms scheduling tol.
        r_ok = cal.assess_timing_comparability(
            self._v2_c(actual_w=40.005154),
            self._v2_d(extra_oversleep=0.085),
            w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0,
            numeric_consistency_tol_s=0.001, scheduling_tolerance_s=0.1,
            expected_policy_schema_version=2, expected_policy_id="r3-freeze-v2",
            expected_policy_sha256="f" * 64,
        )
        self.assertTrue(r_ok["timing_matched"], r_ok)
        self.assertEqual(r_ok["timing_status"], "timing_matched")

        # Early stopping (39.990 s) fails even under 100 ms scheduling tolerance!
        r_early = cal.assess_timing_comparability(
            self._v2_c(actual_w=39.990), self._v2_d(),
            w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0,
        )
        self.assertFalse(r_early["timing_matched"])
        self.assertIn("control_stopped_before_common_deadline", r_early["reasons"])

        # Excessive oversleep (Control +250 ms; Treatment fast DELETE +250 ms wake overshoot).
        r_over_c = cal.assess_timing_comparability(
            self._v2_c(actual_w=40.250), self._v2_d(),
            w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0,
        )
        self.assertFalse(r_over_c["timing_matched"])
        self.assertIn("control_window_exceeded", r_over_c["reasons"])
        self.assertIn("control_scheduling_oversleep_exceeded", r_over_c["reasons"])

        r_over_d = cal.assess_timing_comparability(
            self._v2_c(), self._v2_d(req_latency=0.25, extra_oversleep=0.250),
            w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0,
        )
        self.assertFalse(r_over_d["timing_matched"])
        self.assertIn("treatment_scheduling_oversleep_exceeded", r_over_d["reasons"])

        # Insufficient settling (14.95 s < 15.0 s - 0.001 s) fails even under 100 ms scheduling tol!
        r_settle = cal.assess_timing_comparability(
            self._v2_c(), self._v2_d(req_latency=25.5, settle_override=14.95),
            w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0,
        )
        self.assertFalse(r_settle["timing_matched"])
        self.assertIn("treatment_insufficient_post_response_settle", r_settle["reasons"])

        # Contradictory stored flags fail.
        r_flag = cal.assess_timing_comparability(
            self._v2_c(actual_w=40.250, window_exceeded=False), self._v2_d(),
            w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0,
        )
        self.assertFalse(r_flag["timing_matched"])
        self.assertIn("control_window_exceeded_flag_contradicts_timestamps", r_flag["reasons"])
        r_flag2 = cal.assess_timing_comparability(
            self._v2_c(actual_w=40.005, oversleep_exceeded=True), self._v2_d(),
            w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0,
        )
        self.assertFalse(r_flag2["timing_matched"])
        self.assertIn("control_scheduling_oversleep_flag_contradicts_timestamps", r_flag2["reasons"])

        # Policy ID / SHA-256 / tolerance mismatches fail.
        r_pid = cal.assess_timing_comparability(
            self._v2_c(policy_id="other"), self._v2_d(policy_id="r3-freeze-v2"),
            w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0,
        )
        self.assertFalse(r_pid["timing_matched"])
        self.assertIn("timing_policy_id_mismatch", r_pid["reasons"])

        r_sha = cal.assess_timing_comparability(
            self._v2_c(policy_sha="a" * 64), self._v2_d(policy_sha="b" * 64),
            w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0,
        )
        self.assertFalse(r_sha["timing_matched"])
        self.assertIn("timing_policy_sha256_mismatch", r_sha["reasons"])

        r_tol = cal.assess_timing_comparability(
            self._v2_c(sched_tol=0.05), self._v2_d(sched_tol=0.1),
            w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0,
        )
        self.assertFalse(r_tol["timing_matched"])
        self.assertIn("timing_policy_tolerance_mismatch", r_tol["reasons"])

        # Excessive inter-branch skew (2.05 s > delta_max=2.0 + num_tol=0.001) fails even with sched_tol=0.1!
        r_skew = cal.assess_timing_comparability(
            self._v2_c(actual_w=40.0), self._v2_d(req_latency=27.05, extra_oversleep=0.0),
            w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0,
        )
        self.assertFalse(r_skew["timing_matched"])
        self.assertIn("window_exceeded", r_skew["reasons"])
        self.assertIn("skew_exceeded_delta_max", r_skew["reasons"])

        # Unknown policy schema version fails inconclusive.
        bad_ver = dict(self._v2_c(), policy_schema_version=99)
        r_unk = cal.assess_timing_comparability(bad_ver, self._v2_d(), w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0)
        self.assertIsNone(r_unk["timing_matched"])
        self.assertIn("invalid_policy_schema_version", r_unk["reasons"])

    def test_v2_1_action_deadline_horizon_not_extended_by_scheduling_tolerance(self) -> None:
        # Exact external review reproduction:
        # W_obs=40, t_settle_min=15, t_req_end rel=25.05, t_stop rel=40.05, sched_tol=0.1 -> MUST FAIL!
        t0 = 200.0
        td = t0 + 40.0
        d_ext = {
            "completed": True,
            "interrupted": False,
            "policy_schema_version": 2,
            "policy_id": "r3-freeze-v2",
            "policy_sha256": "f" * 64,
            "numeric_consistency_tol_s": 0.001,
            "scheduling_tolerance_s": 0.1,
            "t_act0_s": t0,
            "t_deadline_s": td,
            "t_req_start_s": t0,
            "t_req_end_s": t0 + 25.05,
            "t_stop_start_s": t0 + 40.05,
            "actual_W_s": 40.05,
            "post_response_settle_s": 15.0,
            "scheduling_deviation_s": 0.0,
            "action_deadline_exceeded": True,
            "window_exceeded": True,
            "scheduling_oversleep_exceeded": False,
        }
        r_ext = cal.assess_timing_comparability(
            self._v2_c(actual_w=40.000651), d_ext,
            w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0,
            numeric_consistency_tol_s=0.001, scheduling_tolerance_s=0.1,
            expected_policy_schema_version=2, expected_policy_id="r3-freeze-v2",
            expected_policy_sha256="f" * 64,
        )
        self.assertFalse(r_ext["timing_matched"])
        self.assertEqual(r_ext["timing_status"], "timing_unmatched")
        self.assertTrue(r_ext["action_deadline_exceeded"])
        self.assertIn("window_exceeded", r_ext["reasons"])
        self.assertEqual(r_ext["evaluation_rule_revision"], cal.EVALUATION_RULE_REVISION)

        # Claiming window_exceeded=False on that same 25.05 s action completion MUST flag contradiction!
        d_ext_lie = dict(d_ext, window_exceeded=False, action_deadline_exceeded=False)
        r_lie = cal.assess_timing_comparability(
            self._v2_c(actual_w=40.000651), d_ext_lie,
            w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0,
        )
        self.assertFalse(r_lie["timing_matched"])
        self.assertIn("treatment_window_exceeded_flag_contradicts_timestamps", r_lie["reasons"])
        self.assertIn("treatment_action_deadline_flag_contradicts_timestamps", r_lie["reasons"])

        # Just inside numeric rounding epsilon (25.0005 s) + legitimate 50 ms wake overshoot -> MATCHED!
        r_in = cal.assess_timing_comparability(
            self._v2_c(actual_w=40.000651),
            self._v2_d(req_latency=25.0005, extra_oversleep=0.050),
            w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0,
        )
        self.assertTrue(r_in["timing_matched"], r_in)

        # Just outside numeric tolerance (25.002 s) with ZERO wake overshoot -> UNMATCHED!
        r_out = cal.assess_timing_comparability(
            self._v2_c(actual_w=40.000651),
            self._v2_d(req_latency=25.002, extra_oversleep=0.0),
            w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0,
        )
        self.assertFalse(r_out["timing_matched"])
        self.assertIn("window_exceeded", r_out["reasons"])

        # Action completes safely inside deadline (24.95 s) + 80 ms OS wake overshoot -> MATCHED!
        r_wake_ok = cal.assess_timing_comparability(
            self._v2_c(actual_w=40.000651),
            self._v2_d(req_latency=24.95, extra_oversleep=0.080),
            w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0,
        )
        self.assertTrue(r_wake_ok["timing_matched"], r_wake_ok)

        # Action completes safely inside deadline (24.95 s) + 150 ms OS wake overshoot -> UNMATCHED!
        r_wake_bad = cal.assess_timing_comparability(
            self._v2_c(actual_w=40.000651),
            self._v2_d(req_latency=24.95, extra_oversleep=0.150),
            w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0,
        )
        self.assertFalse(r_wake_bad["timing_matched"])
        self.assertIn("treatment_scheduling_oversleep_exceeded", r_wake_bad["reasons"])
        self.assertNotIn("window_exceeded", r_wake_bad["reasons"])

        # Simulated orchestration also enforces strict v2.1 action deadline on slow DELETE (25.05 s)!
        t0_b, c1_b, d1_b = sf.make_synth_scan_bundle("t0-s"), sf.make_synth_scan_bundle("c1-s"), _make_post_delete_d1("d1-s")
        v2_samples = _make_cal_samples(5, startup_s=20.8, signin_s=0.37, get_file_s=0.055, shutdown_s=2.3, healthcheck_interval_s=5.07)
        v2_base = cal.evaluate_calibration(v2_samples, min_samples=5)
        import timing_policy as tp
        v2_pol = tp.build_derived_timing_policy_v2(
            policy_id="synth-v2-1", supersedes_policy_id="v1", supersedes_policy_sha256="1" * 64,
            source_run_id="s", source_csv_sha256="2" * 64, base_calibration_report=v2_base,
            observed_action_proxy_p95_s=0.425, configured_steady_state_healthcheck_s=15.0,
            configured_hc_provenance="compose.yaml", policy_settle_floor_s=15.0,
            policy_obs_buffer_s=10.0, policy_delta_max_floor_s=2.0, policy_http_timeout_floor_s=15.0,
            numeric_consistency_tol_s=0.001, scheduling_tolerance_s=0.1,
            scheduling_tolerance_basis="synth", scheduling_tolerance_benchmark_ref="b",
            scheduling_tolerance_benchmark_summary={"n": 10}, evaluated_scheduling_candidates=[{"ms": 100}],
            owner_selected=True, selection_utc="2026-12-30T12:00:00Z", selection_rationale="synth",
            rejected_alternatives=[], recalibration_triggers=[], allow_synthetic_source=True,
        )
        with tempfile.TemporaryDirectory() as td:
            pr = sf.build_real_f2_prep_report(Path(td), pair_id="p-v21")
            ad_slow = _ok_adapter(t0_b, c1_b, d1_b, delete_response=orch.SimulatedDeleteResponse("http_200_ok", 25.05))
            r_sim = orch.run_simulated_pilot(
                "p-v21", ad_slow, prep_report=pr, calibration_report=v2_base,
                timing_policy_doc=v2_pol, timing_mode="explicit_synthetic_demo",
                w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0,
                authorization_token="SIM", statistical_unit_meta=_make_stat_meta(7),
            )
        self.assertTrue(r_sim["treatment_timing"]["action_deadline_exceeded"])
        self.assertTrue(r_sim["treatment_timing"]["window_exceeded"])
        self.assertFalse(r_sim["evaluation"]["timing"]["timing_matched"])
        self.assertIn("window_exceeded", r_sim["evaluation"]["timing"]["reasons"])

    def test_unmodified_published_c2_record_remains_eligible_under_v2_1(self) -> None:
        import hashlib, re
        repo = HERE.parents[2]
        freeze_sha = hashlib.sha256(
            (repo / "experiments/ml1/open-webui-p05f-r3-control-002/timing-freeze-v2.json").read_bytes()
        ).hexdigest()
        yaml_text = (repo / "experiments/ml1/open-webui-p05f-r3-control-002/run.yaml").read_text(encoding="utf-8")
        # Pure-stdlib extraction of the exact unmodified monotonic_timing mapping (no PyYAML in CI).
        m = re.search(r"    monotonic_timing:\n((?:      [^\n]+\n)+)", yaml_text)
        self.assertIsNotNone(m, "monotonic_timing block missing from C2 run.yaml")
        c2_timing: dict[str, Any] = {}
        for ln in m.group(1).splitlines():
            k, _, raw_v = ln.strip().partition(":")
            v = raw_v.strip()
            if v == "true":
                c2_timing[k] = True
            elif v == "false":
                c2_timing[k] = False
            elif re.fullmatch(r"\d+", v):
                c2_timing[k] = int(v)
            elif re.fullmatch(r"-?\d+\.\d+", v):
                c2_timing[k] = float(v)
            else:
                c2_timing[k] = v.strip("\"'")
        self.assertEqual(c2_timing["policy_sha256"], freeze_sha)
        for name, d_tim, exp_ok in (
            ("ideal_40s", self._v2_d(policy_id="open-webui-r3-timing-freeze-002", policy_sha=freeze_sha, req_latency=0.25, extra_oversleep=0.0), True),
            ("jitter_80ms", self._v2_d(policy_id="open-webui-r3-timing-freeze-002", policy_sha=freeze_sha, req_latency=0.25, extra_oversleep=0.080), True),
            ("action_25_05s", self._v2_d(policy_id="open-webui-r3-timing-freeze-002", policy_sha=freeze_sha, req_latency=25.05, extra_oversleep=0.0), False),
        ):
            with self.subTest(case=name):
                res = cal.assess_timing_comparability(
                    c2_timing, d_tim, w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0,
                    numeric_consistency_tol_s=0.001, scheduling_tolerance_s=0.1,
                    expected_policy_schema_version=2, expected_policy_id="open-webui-r3-timing-freeze-002",
                    expected_policy_sha256=freeze_sha,
                )
                self.assertIs(res["timing_matched"], exp_ok, res)

    def test_evaluation_validator_and_reporting_block_mixed_or_tampered_v2_records(self) -> None:
        t0 = sf.make_synth_scan_bundle("t0-v2")
        c1 = sf.make_synth_scan_bundle("c1-v2")
        d1 = _make_post_delete_d1("d1-v2")
        ev_v2 = _eval_qualified(
            "p-v2-1", t0, c1, d1,
            expected_registry=_synth_registry(),
            control_timing=self._v2_c(actual_w=40.005154),
            treatment_timing=self._v2_d(extra_oversleep=0.020),
            w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0,
            expected_policy_schema_version=2, expected_policy_id="r3-freeze-v2",
            expected_policy_sha256="f" * 64,
            statistical_unit_meta=_make_stat_meta(1),
        )
        self.assertEqual(ev_v2["overall_status"], "valid_comparable", ev_v2["timing"])
        self.assertTrue(ev.validate_evaluation_record(ev_v2)[0])

        # Tampered early stop disguised with sched_tol=0.1 MUST be caught by validate_evaluation_record!
        tampered_early = copy.deepcopy(ev_v2)
        tampered_early["timing"]["actual_W_C_s"] = 39.95
        ok_te, errs_te = ev.validate_evaluation_record(tampered_early)
        self.assertFalse(ok_te)
        self.assertIn("timing_matched_numeric_contradiction", errs_te)

        # Mixed v1 & v2 evaluation records cannot be pooled in reporting.aggregate_evaluations!
        t0_b, c1_b, d1_b = sf.make_synth_scan_bundle("t0-v1b"), sf.make_synth_scan_bundle("c1-v1b"), _make_post_delete_d1("d1-v1b")
        ev_v1 = _eval_qualified(
            "p-v1-2", t0_b, c1_b, d1_b,
            expected_registry=_synth_registry(),
            control_timing=_valid_c_timing(40.0),
            treatment_timing=_valid_d_timing(40.0, 0.25),
            w_obs_s=40.0, t_settle_min_s=15.0, delta_max_s=2.0,
            statistical_unit_meta=_make_stat_meta(2),
        )
        agg = rep.aggregate_evaluations([ev_v2, ev_v1])
        self.assertEqual(agg["status"], "not_poolable_heterogeneous_or_origin")
        self.assertIn("mixed_timing_policies_refused", agg["heterogeneity_reasons"])
        self.assertIsNone(agg["binary_summaries"]["H1_logical_db_removal"]["ci_95_low"])


class StaticSafetyInvariantTest(unittest.TestCase):
    def test_zero_docker_subprocess_network_or_destructive_calls_in_pilot(self) -> None:
        forbidden_imports = {"subprocess", "socket", "urllib", "http", "requests", "httpx", "docker", "asyncio"}
        forbidden_attrs = {"rmtree", "unlink", "chmod", "chown", "system", "popen"}
        for fname in ("calibration.py", "evaluation.py", "orchestration.py", "reporting.py"):
            tree = ast.parse((HERE / fname).read_text(encoding="utf-8"), filename=fname)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        self.assertNotIn(a.name.split(".", 1)[0], forbidden_imports, fname)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(node.module.split(".", 1)[0], forbidden_imports, fname)
                elif isinstance(node, ast.Attribute):
                    if node.attr == "remove":
                        ok = (
                            isinstance(node.value, ast.Attribute)
                            and node.value.attr == "path"
                            and isinstance(node.value.value, ast.Name)
                            and node.value.value.id == "sys"
                        )
                        self.assertTrue(ok, f"{fname} calls non-sys.path .remove")
                    else:
                        self.assertNotIn(node.attr, forbidden_attrs, f"{fname} references .{node.attr}")


if __name__ == "__main__":
    unittest.main()
