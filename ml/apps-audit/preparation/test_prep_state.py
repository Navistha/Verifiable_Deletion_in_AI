"""Offline unit tests for P05F2 v2 preparation state machine and shared synthetic fixtures."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import compose_verify as cv
import prep_model as pm
import prep_qualify as pq
import prep_state as ps
import synth_fixtures as sf


class PreparationStateMachineTest(unittest.TestCase):
    def test_valid_sequential_happy_path_and_evidence_binding(self) -> None:
        ticks = iter([0.0, 1.0, 2.0, 3.0, 4.0, 5.0])
        sm = ps.PreparationStateMachine("pair-synth-01", clock=lambda: next(ticks))
        for to_state, code in (
            ("identity_verified", "identity_ok"),
            ("storage_gated", "storage_ok"),
            ("compose_verified", "compose_ok"),
            ("baseline_frozen", "m0_frozen"),
            ("clones_prepared", "mc0_md0_ok"),
            ("pair_qualified", "matched_pair_eligible"),
        ):
            sm.transition(to_state, code, evidence_ok=True)
        s = sm.summary()
        self.assertEqual(s["state"], "pair_qualified")
        self.assertTrue(s["terminal"])
        self.assertTrue(s["pair_qualified"])
        self.assertFalse(s["execution_authorized"])
        self.assertEqual(s["commands_executed"], [])
        self.assertEqual(s["transition_count"], 6)

        # Forward transition omitting evidence_ok (defaults False), False, or string "true" refused.
        sm2 = ps.PreparationStateMachine("pair-synth-bad", clock=lambda: 1.0)
        with self.assertRaises(ps.PreparationTransitionError):
            sm2.transition("identity_verified", "omitted_default_false")
        with self.assertRaises(ps.PreparationTransitionError):
            sm2.transition("identity_verified", "nope", evidence_ok=False)
        with self.assertRaises(ps.PreparationTransitionError):
            sm2.transition("identity_verified", "nope", evidence_ok="true")  # type: ignore[arg-type]

    def test_advance_from_real_f2_prep_report_and_failed_report(self) -> None:
        import copy
        with tempfile.TemporaryDirectory() as td:
            prep_rep = sf.build_real_f2_prep_report(Path(td), pair_id="synth-sm-001")
            ok, errs = pq.validate_preparation_report(prep_rep, expected_pair_id="synth-sm-001")
            self.assertTrue(ok, errs)
            sm = ps.PreparationStateMachine("synth-sm-001", clock=lambda: 0.0)
            out = ps.advance_from_prep_report(sm, prep_rep, expected_pair_id="synth-sm-001")
            self.assertEqual(out["state"], "pair_qualified")
            self.assertTrue(out["pair_qualified"])
            self.assertTrue(out["resource_status"]["offline_prep_manifests_verified"])
            self.assertFalse(out["resource_status"]["physical_runtime_volumes_materialized"])
            self.assertFalse(out["resource_status"]["containers_started"])

            # All 4 external-review nested contradictions blocked by shared validator & state machine.
            for label, mut in (
                ("exit_code=3", lambda r: r.__setitem__("exit_code", 3)),
                ("control.branch_eligible=False", lambda r: r["control"].__setitem__("branch_eligible", False)),
                ("storage.storage_gate_ok=False", lambda r: r["storage"].__setitem__("storage_gate_ok", False)),
                ("control_removed", lambda r: r.pop("control")),
                ("compose_secret_false", lambda r: r["compose"].__setitem__("secret_fingerprint_matches_baseline", False)),
                ("app_equiv_true", lambda r: r.__setitem__("application_equivalence_established", True)),
                ("findings_nonempty", lambda r: r.__setitem__("findings", [{"code": "fake"}])),
            ):
                with self.subTest(case=label):
                    pr = copy.deepcopy(prep_rep)
                    mut(pr)
                    v_ok, v_errs = pq.validate_preparation_report(pr, expected_pair_id="synth-sm-001")
                    self.assertFalse(v_ok)
                    self.assertTrue(len(v_errs) > 0)
                    sm_m = ps.PreparationStateMachine("synth-sm-001", clock=lambda: 0.0)
                    out_m = ps.advance_from_prep_report(sm_m, pr, expected_pair_id="synth-sm-001")
                    self.assertNotEqual(out_m["state"], "pair_qualified")
                    self.assertFalse(out_m["pair_qualified"])

            sm_bad = ps.PreparationStateMachine("synth-sm-002", clock=lambda: 0.0)
            out_bad = ps.advance_from_prep_report(sm_bad, {})
            self.assertEqual(out_bad["state"], "blocked_evidence")
            self.assertFalse(out_bad["pair_qualified"])
            self.assertTrue(out_bad["resource_status"]["planned_resources_only"])

    def test_illegal_skip_terminal_exit_and_clock_regression_rejected(self) -> None:
        sm = ps.PreparationStateMachine("pair-synth-02", clock=lambda: 1.0)
        with self.assertRaises(ps.PreparationTransitionError):
            sm.transition("pair_qualified", "skip_ahead")
        sm.transition("blocked_conflict", "baseline_collision", evidence_ok=False)
        with self.assertRaises(ps.PreparationTransitionError):
            sm.transition("identity_verified", "retry_from_terminal")

        times = iter([5.0, 4.0])
        sm_reg = ps.PreparationStateMachine("pair-synth-03", clock=lambda: next(times))
        sm_reg.transition("identity_verified", "ok", evidence_ok=True)
        with self.assertRaises(ps.PreparationTransitionError):
            sm_reg.transition("storage_gated", "regressed", evidence_ok=True)

    def test_shared_synthetic_fixtures_satisfy_compose_identity_and_origin(self) -> None:
        plan = sf.make_synth_plan()
        self.assertTrue(pm.validate_pair_identity(plan)["identity_ok"])
        c_cfg = sf.make_synth_compose_config(plan.control)
        d_cfg = sf.make_synth_compose_config(plan.treatment)
        res = cv.verify_pair_compose_configs(
            plan,
            c_cfg,
            d_cfg,
            expected_baseline_secret_sha256=sf.FAKE_SYNTH_SECRET_SHA256,
            require_baseline_secret_match=True,
        )
        self.assertTrue(res["compose_pair_ok"])
        b = sf.make_synth_scan_bundle("synth-r1")
        self.assertEqual(b["evidence_origin"], "synthetic")
        self.assertTrue(b["synthetic_only"])
        self.assertEqual(b["summary"]["format"], "ml1-scan-evidence")
        self.assertEqual(b["summary"]["schema_version"], 2)


if __name__ == "__main__":
    unittest.main()
