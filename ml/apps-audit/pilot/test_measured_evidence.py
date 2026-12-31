"""Offline synthetic regression tests for measured_evidence.py and M1-M6 hardening (ML1 P05 R3).

Pure Python 3.11+ standard library only (zero PyYAML). Uses synthetic temporary directories,
fake runners/openers/clocks, and stubbed disk_usage (via test_runtime_treatment) ONLY — zero
Docker, zero live HTTP, zero real volumes/data, zero real ledger creation, zero survival.csv writes.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

import sys

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
PREP_DIR = HERE.parent / "preparation"
DEPLOY_DIR = HERE.parent / "deployments"
for _d in (str(HERE), str(PREP_DIR), str(DEPLOY_DIR)):
    if _d not in sys.path:
        sys.path.insert(0, _d)

import measured_evidence as me
import runtime_control as rct
import runtime_treatment as rt
import synth_fixtures as sf
import test_runtime_treatment as trt


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_json(path: Path, obj: Any) -> str:
    raw = (json.dumps(obj, indent=2, sort_keys=True) + "\n").encode("utf-8")
    path.write_bytes(raw)
    return _sha256_bytes(raw)


def _write_manifest(directory: Path, rel_paths: list[str]) -> str:
    lines: list[str] = []
    for rel in sorted(rel_paths):
        digest = _sha256_bytes((directory / rel).read_bytes())
        lines.append(f"{digest}  {rel}")
    raw = ("\n".join(lines) + "\n").encode("utf-8")
    (directory / "MANIFEST.sha256").write_bytes(raw)
    return _sha256_bytes(raw)


def _build_synth_measured_env(
    root: Path,
    *,
    pair_id: str = "pair-me-001",
    treat_exec_run_id: str = "open-webui-p05f-r3-d-synth-001",
    tag: str = "me001",
    historical_cache_summary: bool = False,
    archive_bytes: bytes = b"SYNTH_TAR_PAYLOAD_" * 100,
    with_real_large_stream_bytes: bytes | None = None,
) -> dict[str, Any]:
    """Create a complete synthetic measured-evidence directory tree (temp dir only)."""
    pol_path = REPO_ROOT / "experiments/ml1/open-webui-p05f-r3-control-002/timing-freeze-v2.json"
    pol_bytes = pol_path.read_bytes()
    pol_sha = _sha256_bytes(pol_bytes)
    pol_doc = json.loads(pol_bytes.decode("utf-8"))
    c2_bind = rt.load_published_r3_c2_binding(REPO_ROOT)

    sim_dir = root / "sim"
    sim_dir.mkdir(mode=0o700)
    ledger_dir = root / "ledger"
    ledger_dir.mkdir(mode=0o700)
    exec_res, _op = trt._run_default_sim(
        sim_dir,
        pair_id=pair_id,
        run_id=treat_exec_run_id,
        state_dir=ledger_dir,
    )

    t0_b, c_b, d_b, _reg_old, smeta = trt._synth_pair_bundles(tag)
    # Use the actual canary IDs/markers written by _write_fixtures() in trt so target_canary_id aligns!
    reg_doc = {
        "records": [
            {"canary_id": trt.FAKE_TARGET_CID, "kind": "target", "marker": "M_T"},
            {"canary_id": trt.FAKE_RETAINED_CID, "kind": "retained", "marker": "M_R"},
            {"canary_id": trt.FAKE_NEG_CID, "kind": "negative_control", "marker": "M_N"},
        ]
    }
    norm_reg = rct.expected_registry_from_doc(reg_doc)
    reg_path = root / "registry.json"
    reg_file_sha = _write_json(reg_path, reg_doc)
    reg_canon_sha = rt.canonical_registry_sha256(norm_reg)

    # Align synthetic scan bundle canary IDs + marker_sha256s with reg_doc.
    old_to_new = {}
    for item in _reg_old["canaries"]:
        kind = item["kind"]
        match = next(c for c in norm_reg["canaries"] if c["kind"] == kind)
        old_to_new[item["canary_id"]] = (match["canary_id"], match["marker_sha256"])
    for bx in (t0_b, c_b, d_b):
        for row in bx["observations"]["observations"]:
            new_cid, new_msha = old_to_new[row["canary_id"]]
            row["canary_id"] = new_cid
            row["marker_sha256"] = new_msha
        for fentry in bx["details"].get("files", []):
            remapped: dict[str, Any] = {}
            for k, v in (fentry.get("hits") or {}).items():
                remapped[old_to_new[k][0] if k in old_to_new else k] = v
            if "hits" in fentry:
                fentry["hits"] = remapped

    # Build a valid control execution record matching C2 schema.
    ctrl_exec_doc = {
        "run_id": c2_bind.control_run_id,
        "pair_id": c2_bind.control_pair_id,
        "branch_role": "control",
        "completed": True,
        "interrupted": False,
        "delete_requests_sent": 0,
        "rejection_reason": None,
        "rejection_details": [],
        "unclosed_spans": [],
        "compose_config_ok": True,
        "runtime_identity_verified": True,
        "runtime_mounts_verified": True,
        "health_checks_ok": True,
        "target_get_verified": True,
        "stop_attempted": True,
        "stop_succeeded": True,
        "post_stop_inspect_ok": True,
        "version_verified": "0.13.5",
        "state_after_stop": "exited",
        "running_after_stop": False,
        "exit_code_after_stop": 0,
        "oom_killed": False,
        "cleanup_status": "stopped_cleanly",
        "below_hard_floor_after_op": False,
        "timing": dict(c2_bind.expected_control_timing or {}),
    }

    # Write per-branch directories (parent + nested scan dir with separate manifests, like R1/C2!).
    def _write_branch(
        role: str,
        dir_name: str,
        scan_sub: str,
        bundle: dict[str, Any],
        *,
        exec_doc: dict[str, Any] | None = None,
        tar_bytes: bytes | None = None,
    ) -> tuple[me.VerifiedBranchSource, str]:
        pdir = root / dir_name
        pdir.mkdir(mode=0o700)
        sdir = pdir / scan_sub
        sdir.mkdir(mode=0o700)
        _write_json(sdir / "summary.json", bundle["summary"])
        _write_json(sdir / "observations.json", bundle["observations"])
        scan_det = {
            k: v
            for k, v in bundle["details"].items()
            if k not in ("uploads_files", "ownership_mappings_ok", "webui_db_row_counts", "chroma_components", "hot_journal_present")
        }
        _write_json(sdir / "details.json", scan_det)
        scan_msha = _write_manifest(sdir, ["summary.json", "observations.json", "details.json"])

        supp_doc = {
            "uploads_files": bundle["details"]["uploads_files"],
            "ownership_mappings_ok": bundle["details"]["ownership_mappings_ok"],
            "webui_db_row_counts": bundle["details"]["webui_db_row_counts"],
            "chroma_components": bundle["details"]["chroma_components"],
            "hot_journal_present": bundle["details"].get("hot_journal_present", False),
        }
        parent_files = ["supplemental-details.json", "cache-audit.json"]
        _write_json(pdir / "supplemental-details.json", supp_doc)
        if historical_cache_summary:
            cache_doc = {"status": "clean", "marker_hits": 0, "files_count": 2, "symlinks_count": 0}
        else:
            cache_doc = dict(bundle["cache_audit"])
        _write_json(pdir / "cache-audit.json", cache_doc)
        exec_rel: str | None = None
        if exec_doc is not None:
            exec_rel = "execution.json"
            _write_json(pdir / exec_rel, exec_doc)
            parent_files.append(exec_rel)
        tar_rel: str | None = None
        tar_sha: str | None = None
        if tar_bytes is not None:
            tar_rel = "full-volume.tar"
            (pdir / tar_rel).write_bytes(tar_bytes)
            tar_sha = _sha256_bytes(tar_bytes)
            parent_files.append(tar_rel)
        # Also include an excluded secret file (like branch-c2.env) to mirror real parent layout.
        (pdir / "branch.env").write_text("SYNTH_ONLY=1\n", encoding="utf-8")
        parent_msha = _write_manifest(pdir, parent_files)
        wid = me.ProspectiveWrapperIdentity(
            observation_id=f"obs-{role}-{tag}",
            branch_instance_id=f"inst-{role}-{tag}",
            assignment_mode="live_capture_assigned",
            assigned_utc="2026-12-31T09:00:00Z",
        )
        return me.VerifiedBranchSource(
            role=role,
            parent_dir=pdir,
            expected_parent_manifest_sha256=parent_msha,
            scan_dir=sdir,
            expected_scan_manifest_sha256=scan_msha,
            supplemental_details_rel="supplemental-details.json",
            cache_audit_rel="cache-audit.json",
            wrapper_identity=wid,
            execution_record_rel=exec_rel,
            large_archive_rel=tar_rel,
            expected_large_archive_sha256=tar_sha,
            excluded_parent_subdirs=(scan_sub,),
            excluded_parent_files=("branch.env",),
        ), (tar_sha or "")

    t0_src, t0_tar_sha = _write_branch(
        "baseline_t0", "r1-t0", "t0-scan", t0_b,
        tar_bytes=(with_real_large_stream_bytes if with_real_large_stream_bytes is not None else archive_bytes),
    )
    ctrl_src, _ = _write_branch("control", "c2", "c2-scan", c_b, exec_doc=ctrl_exec_doc, tar_bytes=archive_bytes)
    treat_src, _ = _write_branch("treatment", "d1", "d1-scan", d_b, exec_doc=exec_res, tar_bytes=archive_bytes)

    binding = rt.ExperimentEvidenceBinding(
        pair_id=pair_id,
        treatment_execution_run_id=treat_exec_run_id,
        control_execution_run_id=c2_bind.control_run_id,
        timing_policy_id=c2_bind.timing_policy_id,
        timing_policy_sha256=pol_sha,
        expected_target_canary_id=trt.FAKE_TARGET_CID,
        expected_registry_sha256=reg_canon_sha,
        t0_archive_sha256=t0_tar_sha,
        expected_replicate_id=smeta["replicate_id"],
        expected_evidence_bundle_id=smeta["evidence_bundle_id"],
        expected_baseline_seed_id=smeta["baseline_seed_id"],
        expected_app_id=smeta["app_id"],
        expected_app_version=smeta["app_version"],
        expected_deletion_path_id=smeta["deletion_path_id"],
        expected_condition_id=smeta["condition_id"],
        t0=rt.BranchEvidenceExpectation(
            role="baseline_t0",
            scan_run_id=t0_b["summary"]["run_id"],
            snapshot_id=t0_b["summary"]["snapshot_id"],
            observation_id=t0_src.wrapper_identity.observation_id,
            branch_instance_id=t0_src.wrapper_identity.branch_instance_id,
            manifest_sha256=t0_src.expected_scan_manifest_sha256,
            parent_manifest_sha256=t0_src.expected_parent_manifest_sha256,
        ),
        control=rt.BranchEvidenceExpectation(
            role="control",
            scan_run_id=c_b["summary"]["run_id"],
            execution_run_id=c2_bind.control_run_id,
            snapshot_id=c_b["summary"]["snapshot_id"],
            observation_id=ctrl_src.wrapper_identity.observation_id,
            branch_instance_id=ctrl_src.wrapper_identity.branch_instance_id,
            manifest_sha256=ctrl_src.expected_scan_manifest_sha256,
            parent_manifest_sha256=ctrl_src.expected_parent_manifest_sha256,
        ),
        treatment=rt.BranchEvidenceExpectation(
            role="treatment",
            scan_run_id=d_b["summary"]["run_id"],
            execution_run_id=treat_exec_run_id,
            snapshot_id=d_b["summary"]["snapshot_id"],
            observation_id=treat_src.wrapper_identity.observation_id,
            branch_instance_id=treat_src.wrapper_identity.branch_instance_id,
            manifest_sha256=treat_src.expected_scan_manifest_sha256,
            parent_manifest_sha256=treat_src.expected_parent_manifest_sha256,
        ),
        binding_origin="synth_measured_rehearsal",
        require_measured_fields=True,
    )

    spec = me.MeasuredPairSpec(
        pair_id=pair_id,
        t0=t0_src,
        control=ctrl_src,
        treatment=treat_src,
        timing_policy_path=pol_path,
        expected_timing_policy_sha256=pol_sha,
        expected_registry_path=reg_path,
        expected_registry_file_sha256=reg_file_sha,
        expected_registry_canonical_sha256=reg_canon_sha,
        attempt_state_dir=ledger_dir,
        evidence_binding=binding,
        control_binding=c2_bind,
        t0_qualified=True,
        source_immutability_ok=True,
        clones_verified=True,
        statistical_unit_meta=smeta,
    )
    return {
        "spec": spec,
        "pol_doc": pol_doc,
        "pol_sha": pol_sha,
        "c2_bind": c2_bind,
        "norm_reg": norm_reg,
        "exec_res": exec_res,
        "smeta": smeta,
        "t0_b": t0_b,
        "c_b": c_b,
        "d_b": d_b,
        "ledger_dir": ledger_dir,
    }


class TestMeasuredEvidenceM1ToM6(unittest.TestCase):
    def test_end_to_end_rehearsal_passes_and_is_json_serializable(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = _build_synth_measured_env(Path(td))
            res = me.load_and_evaluate_measured_pair(env["spec"])
            self.assertTrue(res["evaluation_record_valid"], res["evaluation_record_errors"])
            ev_out = res["evaluation"]
            self.assertEqual(ev_out["overall_status"], "valid_comparable")
            self.assertTrue(ev_out["statistically_eligible"])
            self.assertEqual(ev_out["evidence_origin"], "measured")
            self.assertEqual(ev_out["hypotheses"]["H1_logical_db_removal"]["outcome"], "supported")
            self.assertEqual(res["reporting_summary"]["binary_summaries"]["H1_logical_db_removal"]["k"], 1)
            self.assertEqual(res["reporting_summary"]["binary_summaries"]["H1_logical_db_removal"]["n"], 1)
            self.assertTrue(res["measured_verification"]["single_read_verified"])
            self.assertTrue(res["measured_verification"]["no_caller_mutable_bundle_boundary"])
            self.assertTrue(res["measured_verification"]["public_loader_returns_deep_immutable"])
            self.assertEqual(res["measured_verification"]["warnings"], [])
            # Verify entire returned payload serializes cleanly as strict JSON (no MappingProxyType leaks!).
            encoded = json.dumps(res, allow_nan=False)
            self.assertIn("valid_comparable", encoded)

    def test_public_branch_loader_returns_deep_immutable_views(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = _build_synth_measured_env(Path(td))
            loaded = me.load_verified_branch_evidence(env["spec"].treatment)
            with self.assertRaises(TypeError):
                loaded["bundle"]["summary"]["run_id"] = "tampered"  # type: ignore[index]
            with self.assertRaises(TypeError):
                loaded["bundle"]["observations"]["observations"][0]["logical_record_count"] = 1  # type: ignore[index]
            with self.assertRaises(AttributeError):
                loaded["warnings"].append("mutated")  # type: ignore[attr-defined]

    def test_m1_single_read_prevents_toctou_and_tampered_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = _build_synth_measured_env(Path(td))
            sdir = env["spec"].treatment.scan_dir
            # Tamper observations.json to reverse H1 without updating manifest.
            obs_path = sdir / "observations.json"
            obs = json.loads(obs_path.read_text(encoding="utf-8"))
            for row in obs["observations"]:
                if row["store_id"] == "webui_db" and row["canary_kind"] == "target":
                    row["logical_record_count"] = 1
                    row["observation_status"] = "present"
            obs_path.write_text(json.dumps(obs), encoding="utf-8")
            with self.assertRaises(me.MeasuredEvidenceError) as ctx:
                me.load_and_evaluate_measured_pair(env["spec"])
            self.assertEqual(ctx.exception.code, "file_sha256_mismatch")

    def test_m2_external_manifest_pin_uncovered_files_and_unsafe_paths(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = _build_synth_measured_env(root)
            # Wrong external scan manifest pin.
            bad_t = me.VerifiedBranchSource(**{**env["spec"].treatment.__dict__, "expected_scan_manifest_sha256": "0" * 64})
            bad_spec = me.MeasuredPairSpec(**{**env["spec"].__dict__, "treatment": bad_t})
            with self.assertRaises(me.MeasuredEvidenceError) as ctx:
                me.load_and_evaluate_measured_pair(bad_spec)
            self.assertEqual(ctx.exception.code, "evidence_sha256_mismatch")

            # Rewrite scan MANIFEST.sha256 self-referentially (external pin stays old -> refused!).
            obs_path = env["spec"].treatment.scan_dir / "observations.json"
            obs_path.write_text(obs_path.read_text(encoding="utf-8") + " ", encoding="utf-8")
            _write_manifest(env["spec"].treatment.scan_dir, ["summary.json", "observations.json", "details.json"])
            with self.assertRaises(me.MeasuredEvidenceError):
                me.load_and_evaluate_measured_pair(env["spec"])

        with tempfile.TemporaryDirectory() as td:
            env = _build_synth_measured_env(Path(td))
            (env["spec"].treatment.scan_dir / "rogue.json").write_text("{}\n", encoding="utf-8")
            with self.assertRaises(me.MeasuredEvidenceError) as ctx:
                me.load_and_evaluate_measured_pair(env["spec"])
            self.assertEqual(ctx.exception.code, "scan_dir_uncovered_files")

        with tempfile.TemporaryDirectory() as td:
            env = _build_synth_measured_env(Path(td))
            (env["spec"].treatment.parent_dir / "rogue-parent.json").write_text("{}\n", encoding="utf-8")
            with self.assertRaises(me.MeasuredEvidenceError) as ctx:
                me.load_and_evaluate_measured_pair(env["spec"])
            self.assertEqual(ctx.exception.code, "parent_dir_uncovered_files")

        # Unsafe/duplicate/self-referential manifest syntax.
        good_h = "a" * 64
        for bad_text, expected_code in (
            (f"{good_h}  ../escape.json\n", "unsafe_manifest_path"),
            (f"{good_h}  /abs/path.json\n", "unsafe_manifest_path"),
            (f"{good_h}  dir\\file.json\n", "unsafe_manifest_path"),
            (f"{good_h}  MANIFEST.sha256\n", "unsafe_manifest_path"),
            (f"{good_h}  summary.json\n{good_h}  summary.json\n", "manifest_duplicate_entry"),
        ):
            with self.assertRaises(me.MeasuredEvidenceError) as ctx:
                me.parse_manifest_text(bad_text)
            self.assertEqual(ctx.exception.code, expected_code)

        # Duplicate JSON key rejected strictly.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            f = root / "dup.json"
            raw = b'{"a": 1, "a": 2}\n'
            f.write_bytes(raw)
            h = _sha256_bytes(raw)
            with self.assertRaises(me.MeasuredEvidenceError) as ctx:
                me.read_verified_json_once(root, "dup.json", {"dup.json": h})
            self.assertEqual(ctx.exception.code, "duplicate_json_key")

        # Symlink inside parent_dir refused even when listed in manifest.
        with tempfile.TemporaryDirectory() as td:
            env = _build_synth_measured_env(Path(td))
            target = env["spec"].treatment.parent_dir / "supplemental-details.json"
            link = env["spec"].treatment.parent_dir / "bad-link.json"
            os.symlink(target, link)
            with self.assertRaises(me.MeasuredEvidenceError) as ctx:
                me.load_and_evaluate_measured_pair(env["spec"])
            self.assertEqual(ctx.exception.code, "parent_dir_symlink_refused")

    def test_m3_supplemental_and_cache_verification_and_historical_null_honesty(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = _build_synth_measured_env(Path(td))
            # Tamper supplemental JSON (webui_db_row_counts) without manifest update -> refused.
            sp = env["spec"].treatment.parent_dir / "supplemental-details.json"
            sd = json.loads(sp.read_text(encoding="utf-8"))
            sd["webui_db_row_counts"]["file"] = 999
            sp.write_text(json.dumps(sd), encoding="utf-8")
            with self.assertRaises(me.MeasuredEvidenceError) as ctx:
                me.load_and_evaluate_measured_pair(env["spec"])
            self.assertEqual(ctx.exception.code, "file_sha256_mismatch")

        with tempfile.TemporaryDirectory() as td:
            env = _build_synth_measured_env(Path(td))
            # Contradictory cache audit (clean + marker_hits > 0) even with updated manifest pin -> refused!
            cp = env["spec"].treatment.parent_dir / "cache-audit.json"
            _write_json(cp, {"status": "clean", "marker_hits": 1, "files_sha256": {}, "symlinks": {}})
            new_p = _write_manifest(env["spec"].treatment.parent_dir, ["supplemental-details.json", "cache-audit.json", "execution.json", "full-volume.tar"])
            bad_t = me.VerifiedBranchSource(**{**env["spec"].treatment.__dict__, "expected_parent_manifest_sha256": new_p})
            bad_spec = me.MeasuredPairSpec(**{**env["spec"].__dict__, "treatment": bad_t})
            with self.assertRaises(me.MeasuredEvidenceError) as ctx:
                me.load_and_evaluate_measured_pair(bad_spec)
            self.assertEqual(ctx.exception.code, "cache_audit_contradictory")

        with tempfile.TemporaryDirectory() as td:
            # Historical summary without files_sha256/symlinks stays None + emits warning (never fabricated {}).
            env = _build_synth_measured_env(Path(td), historical_cache_summary=True)
            loaded = me.load_verified_branch_evidence(env["spec"].control)
            self.assertIsNone(loaded["bundle"]["cache_audit"]["files_sha256"])
            self.assertIsNone(loaded["bundle"]["cache_audit"]["symlinks"])
            self.assertIn("control:cache_per_file_map_unavailable_historical_summary", loaded["warnings"])

    def test_m4_no_external_mutation_during_evaluation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = _build_synth_measured_env(Path(td))
            caller_meta = dict(env["smeta"])
            # Also confirm mutating a dict passed via statistical_unit_meta uses an isolated JSON snapshot.
            class _MutatingMap(dict):
                def get(self, key: str, default: Any = None) -> Any:
                    if key == "app_version":
                        return "9.9.9"
                    return super().get(key, default)
            mm = _MutatingMap(caller_meta)
            spec = me.MeasuredPairSpec(**{**env["spec"].__dict__, "statistical_unit_meta": mm})
            res = me.load_and_evaluate_measured_pair(spec)
            # json.dumps serialized the underlying dict entries consistently, not lazy mutation mid-eval.
            self.assertEqual(res["evaluation"]["statistical_unit"]["app_version"], "0.13.5")
            self.assertEqual(res["evaluation"]["overall_status"], "valid_comparable")

    def test_m5_mandatory_attempt_ledger_and_no_auto_dir_creation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = _build_synth_measured_env(root)
            # Direct call to evaluate_and_report_treatment_pair(allow_synthetic=False) without attempt_state_dir refused!
            t0_l = me._load_verified_branch_internal(env["spec"].t0)
            c_l = me._load_verified_branch_internal(env["spec"].control)
            d_l = me._load_verified_branch_internal(env["spec"].treatment)
            with self.assertRaises(rt.TreatmentRunError) as ctx:
                rt.evaluate_and_report_treatment_pair(
                    pair_id=env["spec"].pair_id,
                    t0_bundle=t0_l["bundle"],
                    control_bundle=c_l["bundle"],
                    d1_bundle=d_l["bundle"],
                    expected_registry=env["norm_reg"],
                    control_timing=c_l["execution_record"]["timing"],
                    treatment_exec_result=d_l["execution_record"],
                    timing_policy_doc=env["pol_doc"],
                    timing_policy_sha256=env["pol_sha"],
                    evidence_binding=env["spec"].evidence_binding,
                    attempt_state_dir=None,
                    allow_synthetic=False,
                )
            self.assertEqual(ctx.exception.code, "measured_attempt_ledger_required")

            # Disabling require_attempt_ledger in measured mode refused!
            with self.assertRaises(rt.TreatmentRunError) as ctx2:
                rt.evaluate_and_report_treatment_pair(
                    pair_id=env["spec"].pair_id,
                    t0_bundle=t0_l["bundle"],
                    control_bundle=c_l["bundle"],
                    d1_bundle=d_l["bundle"],
                    expected_registry=env["norm_reg"],
                    control_timing=c_l["execution_record"]["timing"],
                    treatment_exec_result=d_l["execution_record"],
                    timing_policy_doc=env["pol_doc"],
                    timing_policy_sha256=env["pol_sha"],
                    evidence_binding=env["spec"].evidence_binding,
                    attempt_state_dir=env["ledger_dir"],
                    require_attempt_ledger=False,
                    allow_synthetic=False,
                )
            self.assertEqual(ctx2.exception.code, "measured_attempt_ledger_required")

            # Missing attempt_state_dir fails closed AND is NEVER created during read-only evaluation!
            nonexistent = root / "must-not-be-created"
            spec_missing_led = me.MeasuredPairSpec(**{**env["spec"].__dict__, "attempt_state_dir": nonexistent})
            with self.assertRaises(me.MeasuredEvidenceError) as ctx3:
                me.load_and_evaluate_measured_pair(spec_missing_led)
            self.assertIn("attempt_state_dir_missing", ctx3.exception.code)
            self.assertFalse(nonexistent.exists())

            # Tampered ledger invalidates evaluation (zero H1 observations).
            led_file = next(env["ledger_dir"].glob("pair-*.json"))
            led_doc = json.loads(led_file.read_text(encoding="utf-8"))
            led_doc["delete_http_status"] = 500
            led_file.write_text(json.dumps(led_doc), encoding="utf-8")
            os.chmod(led_file, 0o600)
            res_bad = me.load_and_evaluate_measured_pair(env["spec"])
            self.assertEqual(res_bad["evaluation"]["overall_status"], "invalidated_pair")
            self.assertFalse(res_bad["evaluation"]["statistically_eligible"])
            self.assertEqual(res_bad["reporting_summary"]["binary_summaries"]["H1_logical_db_removal"]["n"], 0)

    def test_m6_large_stream_and_synthetic_promotion_and_swapped_branches(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # 2.5 MiB payload exercises multi-chunk streaming (STREAM_CHUNK_BYTES = 1 MiB).
            big = (b"ML1_STREAM_CHUNK_DATA_" * 120000)
            self.assertGreater(len(big), 2 * 1024 * 1024)
            env = _build_synth_measured_env(Path(td), with_real_large_stream_bytes=big)
            res = me.load_and_evaluate_measured_pair(env["spec"])
            self.assertEqual(res["measured_verification"]["verified_digests"]["baseline_t0"]["large_archive_bytes"], len(big))
            self.assertEqual(res["evaluation"]["overall_status"], "valid_comparable")

            # Swapping treatment & control scan dirs fails closed.
            swapped = me.MeasuredPairSpec(
                **{
                    **env["spec"].__dict__,
                    "control": me.VerifiedBranchSource(**{**env["spec"].treatment.__dict__, "role": "control"}),
                    "treatment": me.VerifiedBranchSource(**{**env["spec"].control.__dict__, "role": "treatment"}),
                }
            )
            with self.assertRaises(me.MeasuredEvidenceError):
                me.load_and_evaluate_measured_pair(swapped)

            # Synthetic run_id prefix refused by _check_synthetic_not_present even with matching manifest!
            bad_b = sf.make_synth_scan_bundle("synth-rogue-scan")
            with self.assertRaises(me.MeasuredEvidenceError) as ctx:
                me._check_synthetic_not_present({"evidence_origin": "measured", "synthetic_only": False, "summary": bad_b["summary"]}, "treatment")
            self.assertEqual(ctx.exception.code, "synthetic_promotion_refused")

    def test_bad_control_execution_record_and_policy_and_registry_pins(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = _build_synth_measured_env(Path(td))
            bad_pol_spec = me.MeasuredPairSpec(**{**env["spec"].__dict__, "expected_timing_policy_sha256": "0" * 64})
            with self.assertRaises(me.MeasuredEvidenceError) as ctx:
                me.load_and_evaluate_measured_pair(bad_pol_spec)
            self.assertEqual(ctx.exception.code, "evidence_sha256_mismatch")

            bad_reg_spec = me.MeasuredPairSpec(**{**env["spec"].__dict__, "expected_registry_file_sha256": "0" * 64})
            with self.assertRaises(me.MeasuredEvidenceError) as ctx2:
                me.load_and_evaluate_measured_pair(bad_reg_spec)
            self.assertEqual(ctx2.exception.code, "evidence_sha256_mismatch")

            # Control execution record with nonzero delete_requests_sent refused!
            cp = env["spec"].control.parent_dir / "execution.json"
            cd = json.loads(cp.read_text(encoding="utf-8"))
            cd["delete_requests_sent"] = 1
            _write_json(cp, cd)
            new_cp = _write_manifest(env["spec"].control.parent_dir, ["supplemental-details.json", "cache-audit.json", "execution.json", "full-volume.tar"])
            bad_c = me.VerifiedBranchSource(**{**env["spec"].control.__dict__, "expected_parent_manifest_sha256": new_cp})
            with self.assertRaises(me.MeasuredEvidenceError) as ctx3:
                me.load_and_evaluate_measured_pair(me.MeasuredPairSpec(**{**env["spec"].__dict__, "control": bad_c}))
            self.assertEqual(ctx3.exception.code, "control_execution_record_invalid")

    def test_runtime_control_build_measured_scan_bundle_hardened(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td) / "scan"
            sdir.mkdir()
            b = sf.make_synth_scan_bundle("c2-hardened-scan")
            for name, key in (("summary.json", "summary"), ("observations.json", "observations"), ("details.json", "details")):
                _write_json(sdir / name, b[key])
            msha = _write_manifest(sdir, ["summary.json", "observations.json", "details.json"])
            mprov = {"source_kind": "verified_local_manifests", "evidence_ref": "c2", "capture_utc": "2026-12-31T00:00:00Z", "manifest_sha256": "a" * 64}
            out = rct.build_measured_scan_bundle(
                scan_dir=sdir, observation_id="o1", branch_instance_id="i1",
                measured_provenance=mprov,
                uploads_files=b["details"]["uploads_files"],
                ownership_mappings_ok=b["details"]["ownership_mappings_ok"],
                webui_db_row_counts=b["details"]["webui_db_row_counts"],
                chroma_components=b["details"]["chroma_components"],
                cache_audit=b["cache_audit"],
                expected_scan_manifest_sha256=msha,
            )
            self.assertEqual(out["scan_manifest_sha256"], msha)

            # Wrong external expected_scan_manifest_sha256 refused.
            with self.assertRaises(rct.ControlRunError) as ctx:
                rct.build_measured_scan_bundle(
                    scan_dir=sdir, observation_id="o1", branch_instance_id="i1",
                    measured_provenance=mprov,
                    uploads_files=b["details"]["uploads_files"],
                    ownership_mappings_ok=b["details"]["ownership_mappings_ok"],
                    webui_db_row_counts=b["details"]["webui_db_row_counts"],
                    chroma_components=b["details"]["chroma_components"],
                    cache_audit=b["cache_audit"],
                    expected_scan_manifest_sha256="b" * 64,
                )
            self.assertEqual(ctx.exception.code, "scan_manifest_mismatch")

            # Extra uncovered file in scan_dir refused.
            (sdir / "extra.json").write_text("{}\n", encoding="utf-8")
            with self.assertRaises(rct.ControlRunError) as ctx2:
                rct.build_measured_scan_bundle(
                    scan_dir=sdir, observation_id="o1", branch_instance_id="i1",
                    measured_provenance=mprov,
                    uploads_files=b["details"]["uploads_files"],
                    ownership_mappings_ok=b["details"]["ownership_mappings_ok"],
                    webui_db_row_counts=b["details"]["webui_db_row_counts"],
                    chroma_components=b["details"]["chroma_components"],
                    cache_audit=b["cache_audit"],
                    expected_scan_manifest_sha256=msha,
                )
            self.assertEqual(ctx2.exception.code, "scan_dir_uncovered_or_missing_files")
            (sdir / "extra.json").unlink()

            # Duplicate JSON key refused even when manifest matches!
            (sdir / "summary.json").write_bytes(b'{"run_id": "a", "run_id": "b"}\n')
            dup_msha = _write_manifest(sdir, ["summary.json", "observations.json", "details.json"])
            with self.assertRaises(rct.ControlRunError) as ctx3:
                rct.build_measured_scan_bundle(
                    scan_dir=sdir, observation_id="o1", branch_instance_id="i1",
                    measured_provenance=mprov,
                    uploads_files=b["details"]["uploads_files"],
                    ownership_mappings_ok=b["details"]["ownership_mappings_ok"],
                    webui_db_row_counts=b["details"]["webui_db_row_counts"],
                    chroma_components=b["details"]["chroma_components"],
                    cache_audit=b["cache_audit"],
                    expected_scan_manifest_sha256=dup_msha,
                )
            self.assertEqual(ctx3.exception.code, "scan_json_duplicate_key")

            # Restore valid summary and prove Path.read_text TOCTOU hook can no longer tamper bytes.
            _write_json(sdir / "summary.json", b["summary"])
            good_msha = _write_manifest(sdir, ["summary.json", "observations.json", "details.json"])
            tampered_txt = json.dumps({**b["summary"], "snapshot_id": "sha256:" + "f" * 64})
            orig_rt = Path.read_text

            def _toctou_hook(self_p: Path, *a: Any, **kw: Any) -> str:
                if self_p.name == "summary.json":
                    return tampered_txt
                return orig_rt(self_p, *a, **kw)

            with unittest.mock.patch.object(Path, "read_text", _toctou_hook):
                clean_out = rct.build_measured_scan_bundle(
                    scan_dir=sdir, observation_id="o1", branch_instance_id="i1",
                    measured_provenance=mprov,
                    uploads_files=b["details"]["uploads_files"],
                    ownership_mappings_ok=b["details"]["ownership_mappings_ok"],
                    webui_db_row_counts=b["details"]["webui_db_row_counts"],
                    chroma_components=b["details"]["chroma_components"],
                    cache_audit=b["cache_audit"],
                    expected_scan_manifest_sha256=good_msha,
                )
            self.assertEqual(clean_out["summary"]["snapshot_id"], b["summary"]["snapshot_id"])

            # Symlink inside scan_dir refused.
            (sdir / "summary.json").unlink()
            other_f = Path(td) / "other.json"
            other_f.write_text("{}\n", encoding="utf-8")
            os.symlink(other_f, sdir / "summary.json")
            with self.assertRaises(rct.ControlRunError) as ctx4:
                rct.build_measured_scan_bundle(
                    scan_dir=sdir, observation_id="o1", branch_instance_id="i1",
                    measured_provenance=mprov,
                    uploads_files=b["details"]["uploads_files"],
                    ownership_mappings_ok=b["details"]["ownership_mappings_ok"],
                    webui_db_row_counts=b["details"]["webui_db_row_counts"],
                    chroma_components=b["details"]["chroma_components"],
                    cache_audit=b["cache_audit"],
                    expected_scan_manifest_sha256=good_msha,
                )
            self.assertEqual(ctx4.exception.code, "scan_dir_unexpected_entry")

    def test_additional_fail_closed_edge_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env = _build_synth_measured_env(Path(td))
            # require_measured_fields=False refused.
            weak_bind = rt.ExperimentEvidenceBinding(**{**env["spec"].evidence_binding.__dict__, "require_measured_fields": False})
            with self.assertRaises(me.MeasuredEvidenceError) as ctx:
                me.load_and_evaluate_measured_pair(me.MeasuredPairSpec(**{**env["spec"].__dict__, "evidence_binding": weak_bind}))
            self.assertEqual(ctx.exception.code, "measured_binding_requirements_disabled")

            # Canonical registry mismatch refused even when file SHA matches.
            bad_canon = me.MeasuredPairSpec(**{**env["spec"].__dict__, "expected_registry_canonical_sha256": "0" * 64})
            with self.assertRaises(me.MeasuredEvidenceError) as ctx2:
                me.load_and_evaluate_measured_pair(bad_canon)
            self.assertEqual(ctx2.exception.code, "registry_canonical_sha256_mismatch")

            # Contradictory raw_hits_by_kind with status="clean" refused.
            with self.assertRaises(me.MeasuredEvidenceError) as ctx3:
                me._normalize_cache_audit(
                    {"status": "clean", "marker_hits": 0, "raw_hits_by_kind": {"negative_control": 1, "target": 0, "retained": 0}},
                    role="control",
                )
            self.assertEqual(ctx3.exception.code, "cache_audit_contradictory")

            # Identical parent and scan manifest SHA refused.
            same_sha = env["spec"].control.expected_parent_manifest_sha256
            bad_c = me.VerifiedBranchSource(**{**env["spec"].control.__dict__, "expected_scan_manifest_sha256": same_sha})
            with self.assertRaises(me.MeasuredEvidenceError) as ctx4:
                me.load_and_evaluate_measured_pair(me.MeasuredPairSpec(**{**env["spec"].__dict__, "control": bad_c}))
            self.assertIn(ctx4.exception.code, ("evidence_sha256_mismatch", "parent_and_scan_manifest_identical"))

            # Control top-level policy_sha256 mismatch refused.
            cp = env["spec"].control.parent_dir / "execution.json"
            cd = json.loads(cp.read_text(encoding="utf-8"))
            cd["policy_sha256"] = "0" * 64
            _write_json(cp, cd)
            new_cp = _write_manifest(env["spec"].control.parent_dir, ["supplemental-details.json", "cache-audit.json", "execution.json", "full-volume.tar"])
            bad_c2 = me.VerifiedBranchSource(**{**env["spec"].control.__dict__, "expected_parent_manifest_sha256": new_cp})
            with self.assertRaises(me.MeasuredEvidenceError) as ctx5:
                me.load_and_evaluate_measured_pair(me.MeasuredPairSpec(**{**env["spec"].__dict__, "control": bad_c2}))
            self.assertEqual(ctx5.exception.code, "control_execution_policy_mismatch")


def _update_cache_and_rebind(spec: me.MeasuredPairSpec, role: str, mutate_cache: Any) -> me.MeasuredPairSpec:
    src = getattr(spec, role)
    cpath = src.parent_dir / src.cache_audit_rel
    doc = json.loads(cpath.read_text(encoding="utf-8"))
    mutate_cache(doc)
    _write_json(cpath, doc)
    rels = [src.supplemental_details_rel, src.cache_audit_rel]
    if src.execution_record_rel:
        rels.append(src.execution_record_rel)
    if src.large_archive_rel:
        rels.append(src.large_archive_rel)
    new_pm = _write_manifest(src.parent_dir, rels)
    new_src = me.VerifiedBranchSource(**{**src.__dict__, "expected_parent_manifest_sha256": new_pm})
    old_b = getattr(spec.evidence_binding, role)
    new_b = type(old_b)(**{**old_b.__dict__, "parent_manifest_sha256": new_pm})
    new_eb = type(spec.evidence_binding)(**{**spec.evidence_binding.__dict__, role: new_b})
    return me.MeasuredPairSpec(**{**spec.__dict__, role: new_src, "evidence_binding": new_eb})


class TestPart1To4CacheCompletenessSyntheticAndRehearsal(unittest.TestCase):
    def test_part1_cases_a_b_c_d_and_verified_vs_unconfirmed_empty(self) -> None:
        import evaluation as ev
        import reporting as rep

        # Case A: Remove files_sha256 and symlinks from T0 alone -> inconclusive, stat_eligible=False, H1 n=0.
        with tempfile.TemporaryDirectory() as td:
            env = _build_synth_measured_env(Path(td))
            spec = _update_cache_and_rebind(env["spec"], "t0", lambda d: (d.pop("files_sha256", None), d.pop("symlinks", None)))
            res = me.load_and_evaluate_measured_pair(spec)
            ev_out = res["evaluation"]
            self.assertEqual(ev_out["overall_status"], "partially_inconclusive")
            self.assertFalse(ev_out["statistically_eligible"])
            self.assertEqual(ev_out["cache_comparison"]["t0_status"], "inconclusive")
            self.assertEqual(res["reporting_summary"]["binary_summaries"]["H1_logical_db_removal"]["n"], 0)

        # Case B: symlinks=None across all 3 branches while declaring symlinks_count=30 -> inconclusive, H1 n=0.
        with tempfile.TemporaryDirectory() as td:
            env = _build_synth_measured_env(Path(td))
            spec = env["spec"]
            for role in ("t0", "control", "treatment"):
                spec = _update_cache_and_rebind(spec, role, lambda d: d.update({"symlinks": None, "symlinks_count": 30}))
            res = me.load_and_evaluate_measured_pair(spec)
            ev_out = res["evaluation"]
            self.assertEqual(ev_out["overall_status"], "partially_inconclusive")
            self.assertFalse(ev_out["statistically_eligible"])
            self.assertEqual(ev_out["cache_comparison"]["t0_status"], "inconclusive")
            self.assertEqual(ev_out["cache_comparison"]["c1_status"], "inconclusive")
            self.assertEqual(ev_out["cache_comparison"]["d1_status"], "inconclusive")
            self.assertEqual(res["reporting_summary"]["binary_summaries"]["H1_logical_db_removal"]["n"], 0)

        # Case C: empty maps with files_count=83, symlinks_count=30 -> loader raises & evaluator invalidates!
        with tempfile.TemporaryDirectory() as td:
            env = _build_synth_measured_env(Path(td))
            spec = env["spec"]
            for role in ("t0", "control", "treatment"):
                spec = _update_cache_and_rebind(
                    spec, role,
                    lambda d: d.update({"files_sha256": {}, "symlinks": {}, "files_count": 83, "symlinks_count": 30}),
                )
            with self.assertRaises(me.MeasuredEvidenceError) as ctx:
                me.load_and_evaluate_measured_pair(spec)
            self.assertEqual(ctx.exception.code, "cache_audit_count_mismatch")

            # Also verify direct evaluation.evaluate_matched_pair rejects Case C as invalid evidence.
            for bx in (env["t0_b"], env["c_b"], env["d_b"]):
                bx["cache_audit"] = {"status": "clean", "marker_hits": 0, "files_sha256": {}, "symlinks": {}, "files_count": 83, "symlinks_count": 30}
            direct = ev.evaluate_matched_pair(
                "pair-c", env["t0_b"], env["c_b"], env["d_b"],
                t0_qualified=True, source_immutability_ok=True, clones_verified=True,
                delete_outcome="accepted",
            )
            self.assertFalse(direct["evidence_valid"])
            self.assertEqual(direct["overall_status"], "invalidated_pair")
            self.assertFalse(direct["statistically_eligible"])

        # Case D: matching files_sha256={"x": "oops"} -> loader raises & evaluator invalidates!
        with tempfile.TemporaryDirectory() as td:
            env = _build_synth_measured_env(Path(td))
            spec = env["spec"]
            for role in ("t0", "control", "treatment"):
                spec = _update_cache_and_rebind(spec, role, lambda d: d.update({"files_sha256": {"x": "oops"}, "symlinks": {}}))
            with self.assertRaises(me.MeasuredEvidenceError) as ctx:
                me.load_and_evaluate_measured_pair(spec)
            self.assertEqual(ctx.exception.code, "cache_audit_invalid_sha256")

            for bx in (env["t0_b"], env["c_b"], env["d_b"]):
                bx["cache_audit"] = {"status": "clean", "marker_hits": 0, "files_sha256": {"x": "oops"}, "symlinks": {}}
            direct = ev.evaluate_matched_pair(
                "pair-d", env["t0_b"], env["c_b"], env["d_b"],
                t0_qualified=True, source_immutability_ok=True, clones_verified=True,
                delete_outcome="accepted",
            )
            self.assertFalse(direct["evidence_valid"])
            self.assertEqual(direct["overall_status"], "invalidated_pair")
            self.assertFalse(direct["statistically_eligible"])

        # Verified empty inventory (explicit 0 counts + 0 bytes) passes cleanly!
        with tempfile.TemporaryDirectory() as td:
            env = _build_synth_measured_env(Path(td))
            spec = env["spec"]
            for role in ("t0", "control", "treatment"):
                spec = _update_cache_and_rebind(
                    spec, role,
                    lambda d: d.update({"files_sha256": {}, "symlinks": {}, "files_count": 0, "symlinks_count": 0, "total_bytes": 0}),
                )
            res = me.load_and_evaluate_measured_pair(spec)
            self.assertEqual(res["evaluation"]["overall_status"], "valid_comparable")
            self.assertTrue(res["evaluation"]["statistically_eligible"])
            self.assertEqual(res["reporting_summary"]["binary_summaries"]["H1_logical_db_removal"]["k"], 1)

        # Unconfirmed empty inventory (no count fields) stays inconclusive (not malformed).
        with tempfile.TemporaryDirectory() as td:
            env = _build_synth_measured_env(Path(td))
            spec = env["spec"]
            for role in ("t0", "control", "treatment"):
                spec = _update_cache_and_rebind(
                    spec, role,
                    lambda d: (d.update({"files_sha256": {}, "symlinks": {}}), d.pop("files_count", None), d.pop("symlinks_count", None)),
                )
            res = me.load_and_evaluate_measured_pair(spec)
            self.assertEqual(res["evaluation"]["overall_status"], "partially_inconclusive")
            self.assertFalse(res["evaluation"]["statistically_eligible"])
            self.assertEqual(res["reporting_summary"]["binary_summaries"]["H1_logical_db_removal"]["n"], 0)

        # Tampered cache_comparison bypassed into reporting.aggregate_evaluations() is rejected!
        with tempfile.TemporaryDirectory() as td:
            env = _build_synth_measured_env(Path(td))
            valid_rec = copy.deepcopy(me.load_and_evaluate_measured_pair(env["spec"])["evaluation"])
            valid_rec["cache_comparison"]["t0_status"] = "inconclusive"
            ok_v, errs_v = ev.validate_evaluation_record(valid_rec)
            self.assertFalse(ok_v)
            self.assertIn("statistically_eligible_contradicts_cache_status", errs_v)
            agg = rep.aggregate_evaluations([valid_rec])
            self.assertEqual(agg["independent_run_units_accepted"], 0)

    def test_part2_synthetic_declarations_rejected_across_all_source_docs(self) -> None:
        import evaluation as ev

        synth_flags = {
            "synthetic_only": True,
            "evidence_origin": "synthetic",
            "not_experimental_results": True,
        }
        # Inject into treatment summary.json (re-manifested cleanly) -> refused!
        with tempfile.TemporaryDirectory() as td:
            env = _build_synth_measured_env(Path(td))
            spath = env["spec"].treatment.scan_dir / "summary.json"
            sdoc = json.loads(spath.read_text(encoding="utf-8"))
            sdoc.update(synth_flags)
            _write_json(spath, sdoc)
            new_sm = _write_manifest(env["spec"].treatment.scan_dir, ["summary.json", "observations.json", "details.json"])
            old_b = env["spec"].evidence_binding.treatment
            new_src = me.VerifiedBranchSource(**{**env["spec"].treatment.__dict__, "expected_scan_manifest_sha256": new_sm})
            new_eb = type(env["spec"].evidence_binding)(**{
                **env["spec"].evidence_binding.__dict__,
                "treatment": type(old_b)(**{**old_b.__dict__, "manifest_sha256": new_sm}),
            })
            bad_spec = me.MeasuredPairSpec(**{**env["spec"].__dict__, "treatment": new_src, "evidence_binding": new_eb})
            with self.assertRaises(me.MeasuredEvidenceError) as ctx:
                me.load_and_evaluate_measured_pair(bad_spec)
            self.assertEqual(ctx.exception.code, "synthetic_declaration_refused")

            # runtime_control.build_measured_scan_bundle() also refuses it!
            with self.assertRaises(rct.ControlRunError) as ctx_rc:
                rct.build_measured_scan_bundle(
                    scan_dir=env["spec"].treatment.scan_dir,
                    observation_id="o1", branch_instance_id="i1",
                    measured_provenance={"source_kind": "verified_local_manifests", "evidence_ref": "x", "capture_utc": "2026-12-31T00:00:00Z", "manifest_sha256": "a" * 64},
                    uploads_files=env["d_b"]["details"]["uploads_files"],
                    ownership_mappings_ok=env["d_b"]["details"]["ownership_mappings_ok"],
                    webui_db_row_counts=env["d_b"]["details"]["webui_db_row_counts"],
                    chroma_components=env["d_b"]["details"]["chroma_components"],
                    cache_audit=env["d_b"]["cache_audit"],
                    expected_scan_manifest_sha256=new_sm,
                )
            self.assertEqual(ctx_rc.exception.code, "synthetic_promotion_refused")

            # Direct evaluation.evaluate_matched_pair() detects contradiction when wrapper claims "measured".
            fake_meas = copy.deepcopy(env["d_b"])
            fake_meas["evidence_origin"] = "measured"
            fake_meas["synthetic_only"] = False
            fake_meas["not_experimental_results"] = False
            fake_meas["summary"].update(synth_flags)
            t_meas = copy.deepcopy(env["t0_b"])
            c_meas = copy.deepcopy(env["c_b"])
            for bx in (t_meas, c_meas):
                bx["evidence_origin"] = "measured"
                bx["synthetic_only"] = False
                bx["not_experimental_results"] = False
            direct = ev.evaluate_matched_pair(
                "pair-syn-lie", t_meas, c_meas, fake_meas,
                t0_qualified=True, source_immutability_ok=True, clones_verified=True,
                measured_provenance={"source_kind": "verified_local_manifests", "evidence_ref": "r", "capture_utc": "2026-12-31T00:00:00Z", "manifest_sha256": "a" * 64},
                delete_outcome="accepted",
            )
            self.assertFalse(direct["evidence_valid"])
            self.assertNotEqual(direct["evidence_origin"], "measured")
            self.assertFalse(direct["statistically_eligible"])

        # Same guard fires for observations.json, details.json, supplemental, cache_audit, nested timing, timing_policy, and registry!
        for target_rel in ("observations.json", "details.json", "supplemental", "cache_audit", "execution_timing"):
            with tempfile.TemporaryDirectory() as td:
                env = _build_synth_measured_env(Path(td))
                spec = env["spec"]
                src = spec.treatment
                if target_rel in ("observations.json", "details.json"):
                    fp = src.scan_dir / target_rel
                    doc = json.loads(fp.read_text(encoding="utf-8"))
                    doc["evidence_origin"] = "synthetic"
                    _write_json(fp, doc)
                    new_sm = _write_manifest(src.scan_dir, ["summary.json", "observations.json", "details.json"])
                    old_b = spec.evidence_binding.treatment
                    new_src = me.VerifiedBranchSource(**{**src.__dict__, "expected_scan_manifest_sha256": new_sm})
                    new_eb = type(spec.evidence_binding)(**{
                        **spec.evidence_binding.__dict__,
                        "treatment": type(old_b)(**{**old_b.__dict__, "manifest_sha256": new_sm}),
                    })
                    spec = me.MeasuredPairSpec(**{**spec.__dict__, "treatment": new_src, "evidence_binding": new_eb})
                elif target_rel == "supplemental":
                    fp = src.parent_dir / src.supplemental_details_rel
                    doc = json.loads(fp.read_text(encoding="utf-8"))
                    doc["synthetic_only"] = True
                    _write_json(fp, doc)
                    new_pm = _write_manifest(src.parent_dir, [src.supplemental_details_rel, src.cache_audit_rel, src.execution_record_rel, src.large_archive_rel])
                    spec = me.MeasuredPairSpec(**{**spec.__dict__, "treatment": me.VerifiedBranchSource(**{**src.__dict__, "expected_parent_manifest_sha256": new_pm})})
                elif target_rel == "cache_audit":
                    spec = _update_cache_and_rebind(spec, "treatment", lambda d: d.update({"not_experimental_results": True}))
                else:
                    fp = src.parent_dir / src.execution_record_rel
                    doc = json.loads(fp.read_text(encoding="utf-8"))
                    doc["timing"]["evidence_origin"] = "synthetic"
                    _write_json(fp, doc)
                    new_pm = _write_manifest(src.parent_dir, [src.supplemental_details_rel, src.cache_audit_rel, src.execution_record_rel, src.large_archive_rel])
                    spec = me.MeasuredPairSpec(**{**spec.__dict__, "treatment": me.VerifiedBranchSource(**{**src.__dict__, "expected_parent_manifest_sha256": new_pm})})
                with self.assertRaises(me.MeasuredEvidenceError) as ctx:
                    me.load_and_evaluate_measured_pair(spec)
                self.assertEqual(ctx.exception.code, "synthetic_declaration_refused", target_rel)

        # Canary registry with synthetic_user_id / synthetic_document_id is STILL accepted (legitimate synthetic canaries!).
        with tempfile.TemporaryDirectory() as td:
            env = _build_synth_measured_env(Path(td))
            reg_p = env["spec"].expected_registry_path
            reg_doc = json.loads(reg_p.read_text(encoding="utf-8"))
            for r in reg_doc["records"]:
                r["synthetic_user_id"] = "fake-user-1"
                r["synthetic_document_id"] = "fake-doc-1"
            new_reg_sha = _write_json(reg_p, reg_doc)
            spec_ok = me.MeasuredPairSpec(**{**env["spec"].__dict__, "expected_registry_file_sha256": new_reg_sha})
            res = me.load_and_evaluate_measured_pair(spec_ok)
            self.assertEqual(res["evaluation"]["overall_status"], "valid_comparable")

    def test_part4_rehearsal_with_derived_cache_inventory_and_separate_archive(self) -> None:
        import cache_inventory as ci
        import test_cache_inventory as tci

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Build a real synthetic PAX archive containing cache/ file + symlink.
            tar_bytes_path = root / "synth-vol.tar"
            tar_sha, _ = tci._build_tar(tar_bytes_path, [
                {"name": "cache", "type": "dir"},
                {"name": "cache/weights.bin", "type": "file", "data": b"synth model weights"},
                {"name": "cache/current.bin", "type": "symlink", "target": "weights.bin"},
            ])
            tar_bytes = tar_bytes_path.read_bytes()
            env = _build_synth_measured_env(root, historical_cache_summary=True, archive_bytes=tar_bytes)
            # Align historical summary counts cleanly with our 1-file, 1-symlink, 19-byte synthetic cache.
            spec = env["spec"]
            for role in ("t0", "control", "treatment"):
                spec = _update_cache_and_rebind(
                    spec, role,
                    lambda d: d.update({"files_count": 1, "symlinks_count": 1, "total_bytes": len(b"synth model weights")}),
                )

            # Without derived cache inventories, historical summaries stay inconclusive (H1 n=0).
            res_missing = me.load_and_evaluate_measured_pair(spec)
            self.assertEqual(res_missing["evaluation"]["overall_status"], "partially_inconclusive")
            self.assertFalse(res_missing["evaluation"]["statistically_eligible"])
            self.assertEqual(res_missing["reporting_summary"]["binary_summaries"]["H1_logical_db_removal"]["n"], 0)

            # Derive separate private cache inventories with independent MANIFEST.sha256.
            derived_dir = root / "derived-cache"
            derived_dir.mkdir(mode=0o700)
            rel_names: list[str] = []
            for role, brole in (("t0", "baseline_t0"), ("control", "control"), ("treatment", "treatment")):
                src = getattr(spec, role)
                inv = ci.build_cache_inventory_from_archive(
                    tar_path=src.parent_dir / src.large_archive_rel,
                    expected_archive_sha256=tar_sha,
                    source_role=brole,
                    source_run_id=f"run-{role}",
                    source_archive_label="full-volume.tar",
                    derivation_mode="retrospective_archive_derivation",
                    derived_utc="2026-12-31T09:10:00Z",
                    expected_counts={"files_count": 1, "symlinks_count": 1, "total_bytes": len(b"synth model weights")},
                )
                rname = f"{role}-cache-inv.json"
                _write_json(derived_dir / rname, inv)
                rel_names.append(rname)
            derived_msha = _write_manifest(derived_dir, rel_names)

            # Also exercise SeparateArchiveSource on T0 (mirroring R1 tar + C2 supplemental split).
            sep_dir = root / "r1-separate-tar"
            sep_dir.mkdir(mode=0o700)
            (sep_dir / "t0-full-volume.tar").write_bytes(tar_bytes)
            sep_msha = _write_manifest(sep_dir, ["t0-full-volume.tar"])
            new_t0 = me.VerifiedBranchSource(**{
                **spec.t0.__dict__,
                "large_archive_rel": None,
                "expected_large_archive_sha256": None,
                "separate_archive": me.SeparateArchiveSource(
                    parent_dir=sep_dir,
                    expected_manifest_sha256=sep_msha,
                    archive_rel="t0-full-volume.tar",
                    expected_archive_sha256=tar_sha,
                ),
                "derived_cache": me.DerivedCacheSource(
                    derived_dir=derived_dir,
                    expected_manifest_sha256=derived_msha,
                    inventory_rel="t0-cache-inv.json",
                ),
            })
            new_c = me.VerifiedBranchSource(**{
                **spec.control.__dict__,
                "derived_cache": me.DerivedCacheSource(derived_dir=derived_dir, expected_manifest_sha256=derived_msha, inventory_rel="control-cache-inv.json"),
            })
            new_d = me.VerifiedBranchSource(**{
                **spec.treatment.__dict__,
                "derived_cache": me.DerivedCacheSource(derived_dir=derived_dir, expected_manifest_sha256=derived_msha, inventory_rel="treatment-cache-inv.json"),
            })
            spec_derived = me.MeasuredPairSpec(**{**spec.__dict__, "t0": new_t0, "control": new_c, "treatment": new_d})
            res_ok = me.load_and_evaluate_measured_pair(spec_derived)
            self.assertTrue(res_ok["evaluation_record_valid"], res_ok["evaluation_record_errors"])
            self.assertEqual(res_ok["evaluation"]["overall_status"], "valid_comparable")
            self.assertTrue(res_ok["evaluation"]["statistically_eligible"])
            self.assertEqual(res_ok["reporting_summary"]["binary_summaries"]["H1_logical_db_removal"]["k"], 1)
            self.assertEqual(res_ok["reporting_summary"]["binary_summaries"]["H1_logical_db_removal"]["n"], 1)
            self.assertTrue(any("cache_map_derived_retrospectively_markers_from_historical_summary" in w for w in res_ok["measured_verification"]["warnings"]))
            json.dumps(res_ok, allow_nan=False)

            # Wrong role on derived cache inventory (pointing control at t0 inventory) fails closed.
            bad_role_c = me.VerifiedBranchSource(**{
                **spec_derived.control.__dict__,
                "derived_cache": me.DerivedCacheSource(derived_dir=derived_dir, expected_manifest_sha256=derived_msha, inventory_rel="t0-cache-inv.json"),
            })
            with self.assertRaises(me.MeasuredEvidenceError) as ctx_role:
                me.load_and_evaluate_measured_pair(me.MeasuredPairSpec(**{**spec_derived.__dict__, "control": bad_role_c}))
            self.assertEqual(ctx_role.exception.code, "derived_cache_inventory_invalid")

            # Summary count mismatch vs derived inventory fails closed.
            bad_spec = _update_cache_and_rebind(spec_derived, "control", lambda d: d.update({"files_count": 99}))
            with self.assertRaises(me.MeasuredEvidenceError) as ctx_mm:
                me.load_and_evaluate_measured_pair(bad_spec)
            self.assertEqual(ctx_mm.exception.code, "derived_cache_summary_mismatch")


class TestPart2MarkerReconciliationAndRegistryBinding(unittest.TestCase):
    """Comprehensive regression suite covering all 9 marker reconciliation & registry-binding cases."""

    def _build_derived_env(self, root: Path) -> dict[str, Any]:
        import cache_inventory as ci
        import test_cache_inventory as tci

        canaries_dir = HERE.parent / "canaries"
        sys.path.insert(0, str(canaries_dir))
        try:
            import registry as reg_mod
            reg_dir = root / "reg"
            reg_dir.mkdir(mode=0o700)
            reg_path = reg_dir / "pilot-reg.json"
            reg_mod.create_registry(reg_dir, "pilot-reg", seed=20261231, targets=1, retained=1, negative_controls=1)
        finally:
            sys.path.remove(str(canaries_dir))
        reg_bytes = reg_path.read_bytes()
        reg_doc = json.loads(reg_bytes.decode("utf-8"))
        reg_file_sha = _sha256_bytes(reg_bytes)
        reg_canon_sha = ci._canonical_registry_records_sha256(reg_doc)
        target_marker = next(r["marker"] for r in reg_doc["records"] if r["kind"] == "target")
        neg_marker = next(r["marker"] for r in reg_doc["records"] if r["kind"] == "negative_control")

        base_payload = b"clean synth model bytes"
        base_tar_p = root / "base.tar"
        base_sha, _ = tci._build_tar(base_tar_p, [
            {"name": "cache", "type": "dir"},
            {"name": "cache/w.bin", "type": "file", "data": base_payload},
        ])
        base_tar_bytes = base_tar_p.read_bytes()

        env = _build_synth_measured_env(root, historical_cache_summary=True, archive_bytes=base_tar_bytes)
        return {
            "env": env,
            "reg_path": reg_path,
            "reg_file_sha": reg_file_sha,
            "reg_canon_sha": reg_canon_sha,
            "target_marker": target_marker,
            "neg_marker": neg_marker,
            "base_tar_bytes": base_tar_bytes,
            "base_tar_sha": base_sha,
            "base_payload_len": len(base_payload),
        }

    def _make_pair_with_marker_docs(
        self,
        root: Path,
        *,
        hist_by_role: dict[str, dict[str, Any]],
        der_overrides_by_role: dict[str, dict[str, Any]] | None = None,
        marker_scan_performed: bool = True,
    ) -> tuple[me.MeasuredPairSpec, dict[str, Any]]:
        import cache_inventory as ci
        import test_cache_inventory as tci

        payload = b"synth model weight payload"
        tar_p = root / "vol.tar"
        tar_sha, _ = tci._build_tar(tar_p, [
            {"name": "cache", "type": "dir"},
            {"name": "cache/w.bin", "type": "file", "data": payload},
        ])
        tar_bytes = tar_p.read_bytes()
        env = _build_synth_measured_env(root, historical_cache_summary=True, archive_bytes=tar_bytes)
        spec = env["spec"]
        der_overrides_by_role = der_overrides_by_role or {}

        derived_dir = root / "derived-markers"
        derived_dir.mkdir(mode=0o700)
        rel_names: list[str] = []
        for role, brole in (("t0", "baseline_t0"), ("control", "control"), ("treatment", "treatment")):
            src = getattr(spec, role)
            inv = ci.build_cache_inventory_from_archive(
                tar_path=src.parent_dir / src.large_archive_rel,
                expected_archive_sha256=tar_sha,
                source_role=brole,
                source_run_id=f"run-{role}",
                source_archive_label="full-volume.tar",
                derivation_mode="retrospective_archive_derivation",
                derived_utc="2026-12-31T10:00:00Z",
                expected_counts={"files_count": 1, "symlinks_count": 0, "total_bytes": len(payload)},
            )
            if marker_scan_performed:
                inv.update({
                    "marker_scan_performed": True,
                    "status": "clean",
                    "marker_hits": 0,
                    "raw_hits_by_kind": {"negative_control": 0, "retained": 0, "target": 0},
                    "negative_control_clean": True,
                    "registry_file_sha256": spec.expected_registry_file_sha256,
                    "registry_canonical_sha256": spec.expected_registry_canonical_sha256,
                    "scanner_code_sha256": ci._scanner_code_sha256(),
                    "scanner_module_name": ci.SCANNER_MODULE_NAME,
                    "excluded_areas": [],
                })
            if role in der_overrides_by_role:
                inv.update(der_overrides_by_role[role])
            rname = f"{role}-inv.json"
            _write_json(derived_dir / rname, inv)
            rel_names.append(rname)
        dmsha = _write_manifest(derived_dir, rel_names)

        for role in ("t0", "control", "treatment"):
            base_h = {"files_count": 1, "symlinks_count": 0, "total_bytes": len(payload)}
            base_h.update(hist_by_role[role])
            spec = _update_cache_and_rebind(
                spec, role,
                lambda d, bh=base_h: (d.clear(), d.update(bh)),
            )
            cur = getattr(spec, role)
            new_cur = me.VerifiedBranchSource(**{
                **cur.__dict__,
                "derived_cache": me.DerivedCacheSource(
                    derived_dir=derived_dir,
                    expected_manifest_sha256=dmsha,
                    inventory_rel=f"{role}-inv.json",
                ),
            })
            spec = me.MeasuredPairSpec(**{**spec.__dict__, role: new_cur})
        return spec, env

    def test_case1_historical_contaminated_vs_clean_rescan_blocked_and_preserved(self) -> None:
        # Subcase 1a: Historical target hit (negative_control_clean=True) vs clean derived -> disagreement, H1 n=0.
        with tempfile.TemporaryDirectory() as td:
            clean_h = {"status": "clean", "marker_hits": 0, "raw_hits_by_kind": {"negative_control": 0, "retained": 0, "target": 0}}
            dirty_target_h = {
                "status": "contaminated",
                "marker_hits": 1,
                "raw_hits_by_kind": {"negative_control": 0, "retained": 0, "target": 1},
                "negative_control_clean": True,
            }
            spec, _ = self._make_pair_with_marker_docs(
                Path(td),
                hist_by_role={"t0": clean_h, "control": dirty_target_h, "treatment": clean_h},
            )
            res = me.load_and_evaluate_measured_pair(spec)
            ev_out = res["evaluation"]
            self.assertNotEqual(ev_out["overall_status"], "valid_comparable")
            self.assertEqual(ev_out["overall_status"], "partially_inconclusive")
            self.assertFalse(ev_out["statistically_eligible"])
            self.assertEqual(res["reporting_summary"]["binary_summaries"]["H1_logical_db_removal"]["n"], 0)
            cc = ev_out["cache_comparison"]
            self.assertEqual(cc["c1_marker_reconciliation"], "disagreement")
            self.assertEqual(cc["c1_status"], "inconclusive")
            self.assertEqual(cc["marker_observations"]["c1"]["historical"]["marker_hits"], 1)
            self.assertEqual(cc["marker_observations"]["c1"]["derived"]["marker_hits"], 0)
            # Descriptive contrast remains available!
            self.assertIn("C1_vs_D1", ev_out["contrasts"])

        # Subcase 1b: Historical untyped contamination (no raw_hits_by_kind) vs clean derived -> neg-control precedence!
        with tempfile.TemporaryDirectory() as td:
            clean_h = {"status": "clean", "marker_hits": 0, "raw_hits_by_kind": {"negative_control": 0, "retained": 0, "target": 0}}
            untyped_h = {"status": "contaminated", "marker_hits": 1}
            spec, _ = self._make_pair_with_marker_docs(
                Path(td),
                hist_by_role={"t0": clean_h, "control": untyped_h, "treatment": clean_h},
            )
            res = me.load_and_evaluate_measured_pair(spec)
            ev_out = res["evaluation"]
            self.assertEqual(ev_out["overall_status"], "contaminated")
            self.assertTrue(ev_out["contaminated"])
            self.assertFalse(ev_out["statistically_eligible"])
            self.assertEqual(ev_out["cache_comparison"]["c1_marker_reconciliation"], "contaminated_negative_control")
            self.assertEqual(res["reporting_summary"]["binary_summaries"]["H1_logical_db_removal"]["n"], 0)

    def test_case2_historical_clean_vs_contaminated_rescan_blocked_and_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            clean_h = {"status": "clean", "marker_hits": 0, "raw_hits_by_kind": {"negative_control": 0, "retained": 0, "target": 0}}
            spec, _ = self._make_pair_with_marker_docs(
                Path(td),
                hist_by_role={"t0": clean_h, "control": clean_h, "treatment": clean_h},
                der_overrides_by_role={
                    "treatment": {
                        "status": "contaminated",
                        "marker_hits": 1,
                        "raw_hits_by_kind": {"negative_control": 0, "retained": 0, "target": 1},
                        "negative_control_clean": True,
                    }
                },
            )
            res = me.load_and_evaluate_measured_pair(spec)
            ev_out = res["evaluation"]
            self.assertEqual(ev_out["overall_status"], "partially_inconclusive")
            self.assertFalse(ev_out["statistically_eligible"])
            self.assertEqual(ev_out["cache_comparison"]["d1_marker_reconciliation"], "disagreement")
            self.assertEqual(ev_out["cache_comparison"]["marker_observations"]["d1"]["historical"]["marker_hits"], 0)
            self.assertEqual(ev_out["cache_comparison"]["marker_observations"]["d1"]["derived"]["marker_hits"], 1)
            self.assertEqual(res["reporting_summary"]["binary_summaries"]["H1_logical_db_removal"]["n"], 0)

    def test_case3_and_case4_matching_clean_and_matching_positive(self) -> None:
        # Case 3: Matching clean observations -> matched_clean, eligible, H1 k=1, n=1!
        with tempfile.TemporaryDirectory() as td:
            clean_h = {"status": "clean", "marker_hits": 0, "raw_hits_by_kind": {"negative_control": 0, "retained": 0, "target": 0}}
            spec, _ = self._make_pair_with_marker_docs(
                Path(td),
                hist_by_role={"t0": clean_h, "control": clean_h, "treatment": clean_h},
            )
            res = me.load_and_evaluate_measured_pair(spec)
            self.assertTrue(res["evaluation_record_valid"], res["evaluation_record_errors"])
            ev_out = res["evaluation"]
            self.assertEqual(ev_out["overall_status"], "valid_comparable")
            self.assertTrue(ev_out["statistically_eligible"])
            self.assertEqual(ev_out["cache_comparison"]["t0_marker_reconciliation"], "matched_clean")
            self.assertEqual(ev_out["cache_comparison"]["c1_marker_reconciliation"], "matched_clean")
            self.assertEqual(ev_out["cache_comparison"]["d1_marker_reconciliation"], "matched_clean")
            self.assertEqual(res["reporting_summary"]["binary_summaries"]["H1_logical_db_removal"]["k"], 1)
            self.assertEqual(res["reporting_summary"]["binary_summaries"]["H1_logical_db_removal"]["n"], 1)
            self.assertEqual(res["measured_verification"]["warnings"], [])

        # Case 4: Matching positive observations (target=1 on both sides) -> matched_positive, contaminated, H1 n=0.
        with tempfile.TemporaryDirectory() as td:
            clean_h = {"status": "clean", "marker_hits": 0, "raw_hits_by_kind": {"negative_control": 0, "retained": 0, "target": 0}}
            pos_h = {
                "status": "contaminated",
                "marker_hits": 1,
                "raw_hits_by_kind": {"negative_control": 0, "retained": 0, "target": 1},
                "negative_control_clean": True,
            }
            spec, _ = self._make_pair_with_marker_docs(
                Path(td),
                hist_by_role={"t0": clean_h, "control": clean_h, "treatment": pos_h},
                der_overrides_by_role={"treatment": dict(pos_h)},
            )
            res = me.load_and_evaluate_measured_pair(spec)
            ev_out = res["evaluation"]
            self.assertEqual(ev_out["overall_status"], "contaminated")
            self.assertFalse(ev_out["statistically_eligible"])
            self.assertEqual(ev_out["cache_comparison"]["d1_marker_reconciliation"], "matched_positive")
            self.assertEqual(res["reporting_summary"]["binary_summaries"]["H1_logical_db_removal"]["n"], 0)

    def test_case5_missing_or_incomplete_historical_not_overwritten(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            clean_h = {"status": "clean", "marker_hits": 0, "raw_hits_by_kind": {"negative_control": 0, "retained": 0, "target": 0}}
            inc_h = {"status": "inconclusive", "marker_hits": None}
            spec, _ = self._make_pair_with_marker_docs(
                Path(td),
                hist_by_role={"t0": inc_h, "control": clean_h, "treatment": clean_h},
            )
            res = me.load_and_evaluate_measured_pair(spec)
            ev_out = res["evaluation"]
            self.assertEqual(ev_out["overall_status"], "partially_inconclusive")
            self.assertFalse(ev_out["statistically_eligible"])
            self.assertEqual(ev_out["cache_comparison"]["t0_marker_reconciliation"], "incomplete_historical")
            self.assertIsNone(ev_out["cache_comparison"]["marker_observations"]["t0"]["historical"]["marker_hits"])
            self.assertEqual(ev_out["cache_comparison"]["marker_observations"]["t0"]["derived"]["marker_hits"], 0)
            self.assertEqual(res["reporting_summary"]["binary_summaries"]["H1_logical_db_removal"]["n"], 0)

    def test_case6_and_case7_registry_substitution_and_missing_provenance(self) -> None:
        # Case 6: Different valid registry substituted in derived JSON -> refused!
        with tempfile.TemporaryDirectory() as td:
            clean_h = {"status": "clean", "marker_hits": 0, "raw_hits_by_kind": {"negative_control": 0, "retained": 0, "target": 0}}
            spec, _ = self._make_pair_with_marker_docs(
                Path(td),
                hist_by_role={"t0": clean_h, "control": clean_h, "treatment": clean_h},
                der_overrides_by_role={
                    "control": {"registry_canonical_sha256": "f" * 64},
                },
            )
            with self.assertRaises(me.MeasuredEvidenceError) as ctx:
                me.load_and_evaluate_measured_pair(spec)
            self.assertEqual(ctx.exception.code, "derived_cache_inventory_invalid")

        # Case 7a: Missing registry provenance inside derived JSON -> refused!
        with tempfile.TemporaryDirectory() as td:
            clean_h = {"status": "clean", "marker_hits": 0, "raw_hits_by_kind": {"negative_control": 0, "retained": 0, "target": 0}}
            spec, _ = self._make_pair_with_marker_docs(
                Path(td),
                hist_by_role={"t0": clean_h, "control": clean_h, "treatment": clean_h},
                der_overrides_by_role={
                    "control": {"registry_file_sha256": None},
                },
            )
            with self.assertRaises(me.MeasuredEvidenceError) as ctx:
                me.load_and_evaluate_measured_pair(spec)
            self.assertEqual(ctx.exception.code, "derived_cache_inventory_invalid")

        # Case 7b: Standalone load_verified_branch_evidence() without registry pins refuses marker-scanned derived cache!
        with tempfile.TemporaryDirectory() as td:
            clean_h = {"status": "clean", "marker_hits": 0, "raw_hits_by_kind": {"negative_control": 0, "retained": 0, "target": 0}}
            spec, _ = self._make_pair_with_marker_docs(
                Path(td),
                hist_by_role={"t0": clean_h, "control": clean_h, "treatment": clean_h},
            )
            with self.assertRaises(me.MeasuredEvidenceError) as ctx_pub:
                me.load_verified_branch_evidence(spec.control)
            self.assertEqual(ctx_pub.exception.code, "derived_cache_registry_provenance_missing")

            # Passing exact registry pins succeeds and returns deep-immutable reconciled views!
            loaded = me.load_verified_branch_evidence(
                spec.control,
                expected_registry_file_sha256=spec.expected_registry_file_sha256,
                expected_registry_canonical_sha256=spec.expected_registry_canonical_sha256,
            )
            self.assertEqual(loaded["bundle"]["cache_audit"]["marker_observation_reconciliation"], "matched_clean")

    def test_case8_negative_control_contamination_precedence_and_case9_sum_mismatch(self) -> None:
        # Case 8a: Historical negative_control=1 vs derived clean=0 -> contaminated_negative_control!
        with tempfile.TemporaryDirectory() as td:
            clean_h = {"status": "clean", "marker_hits": 0, "raw_hits_by_kind": {"negative_control": 0, "retained": 0, "target": 0}}
            neg_h = {
                "status": "contaminated",
                "marker_hits": 1,
                "raw_hits_by_kind": {"negative_control": 1, "retained": 0, "target": 0},
                "negative_control_clean": False,
            }
            spec, _ = self._make_pair_with_marker_docs(
                Path(td),
                hist_by_role={"t0": clean_h, "control": neg_h, "treatment": clean_h},
            )
            res = me.load_and_evaluate_measured_pair(spec)
            ev_out = res["evaluation"]
            self.assertEqual(ev_out["overall_status"], "contaminated")
            self.assertTrue(ev_out["contaminated"])
            self.assertFalse(ev_out["statistically_eligible"])
            self.assertEqual(ev_out["cache_comparison"]["c1_marker_reconciliation"], "contaminated_negative_control")
            self.assertEqual(res["reporting_summary"]["binary_summaries"]["H1_logical_db_removal"]["n"], 0)

        # Case 8b: Derived negative_control=1 vs historical clean=0 -> contaminated_negative_control!
        with tempfile.TemporaryDirectory() as td:
            clean_h = {"status": "clean", "marker_hits": 0, "raw_hits_by_kind": {"negative_control": 0, "retained": 0, "target": 0}}
            spec, _ = self._make_pair_with_marker_docs(
                Path(td),
                hist_by_role={"t0": clean_h, "control": clean_h, "treatment": clean_h},
                der_overrides_by_role={
                    "t0": {
                        "status": "contaminated",
                        "marker_hits": 1,
                        "raw_hits_by_kind": {"negative_control": 1, "retained": 0, "target": 0},
                        "negative_control_clean": False,
                    }
                },
            )
            res = me.load_and_evaluate_measured_pair(spec)
            ev_out = res["evaluation"]
            self.assertEqual(ev_out["overall_status"], "contaminated")
            self.assertTrue(ev_out["contaminated"])
            self.assertFalse(ev_out["statistically_eligible"])
            self.assertEqual(ev_out["cache_comparison"]["t0_marker_reconciliation"], "contaminated_negative_control")
            self.assertEqual(res["reporting_summary"]["binary_summaries"]["H1_logical_db_removal"]["n"], 0)

        # Case 9: Contradictory raw_hits_by_kind sum vs aggregate marker_hits refused in BOTH loader and evaluator!
        import evaluation as ev
        with tempfile.TemporaryDirectory() as td:
            clean_h = {"status": "clean", "marker_hits": 0, "raw_hits_by_kind": {"negative_control": 0, "retained": 0, "target": 0}}
            bad_h = {
                "status": "contaminated",
                "marker_hits": 1,
                "raw_hits_by_kind": {"negative_control": 0, "retained": 0, "target": 2},
                "negative_control_clean": True,
            }
            spec, env = self._make_pair_with_marker_docs(
                Path(td),
                hist_by_role={"t0": clean_h, "control": bad_h, "treatment": clean_h},
            )
            with self.assertRaises(me.MeasuredEvidenceError) as ctx_h:
                me.load_and_evaluate_measured_pair(spec)
            self.assertEqual(ctx_h.exception.code, "cache_audit_raw_hits_sum_mismatch")

            # Direct evaluation.evaluate_matched_pair() rejects sum mismatch too.
            bad_c = copy.deepcopy(env["c_b"])
            bad_c["cache_audit"] = {
                "status": "contaminated",
                "marker_hits": 1,
                "raw_hits_by_kind": {"negative_control": 0, "retained": 0, "target": 2},
                "files_sha256": {},
                "symlinks": {},
                "files_count": 0,
                "symlinks_count": 0,
            }
            direct = ev.evaluate_matched_pair(
                "pair-sum-bad", env["t0_b"], bad_c, env["d_b"],
                t0_qualified=True, source_immutability_ok=True, clones_verified=True,
                delete_outcome="accepted",
            )
            self.assertFalse(direct["evidence_valid"])
            self.assertIn("c1_cache_raw_hits_sum_mismatch", direct["structural_errors"])
            self.assertFalse(direct["statistically_eligible"])

    def test_methodology_or_coverage_difference_and_tampered_reconciliation_validator(self) -> None:
        import evaluation as ev
        import reporting as rep

        with tempfile.TemporaryDirectory() as td:
            clean_h = {"status": "clean", "marker_hits": 0, "raw_hits_by_kind": {"negative_control": 0, "retained": 0, "target": 0}}
            spec, _ = self._make_pair_with_marker_docs(
                Path(td),
                hist_by_role={"t0": clean_h, "control": clean_h, "treatment": clean_h},
                der_overrides_by_role={"control": {"excluded_areas": ["cache/tmp"]}},
            )
            res = me.load_and_evaluate_measured_pair(spec)
            ev_out = res["evaluation"]
            self.assertEqual(ev_out["overall_status"], "partially_inconclusive")
            self.assertFalse(ev_out["statistically_eligible"])
            self.assertEqual(ev_out["cache_comparison"]["c1_marker_reconciliation"], "methodology_or_coverage_difference")
            self.assertEqual(res["reporting_summary"]["binary_summaries"]["H1_logical_db_removal"]["n"], 0)

        # Tampering marker_reconciliation inside evaluation record is caught by validate_evaluation_record().
        with tempfile.TemporaryDirectory() as td:
            clean_h = {"status": "clean", "marker_hits": 0, "raw_hits_by_kind": {"negative_control": 0, "retained": 0, "target": 0}}
            spec, _ = self._make_pair_with_marker_docs(
                Path(td),
                hist_by_role={"t0": clean_h, "control": clean_h, "treatment": clean_h},
            )
            rec = copy.deepcopy(me.load_and_evaluate_measured_pair(spec)["evaluation"])
            rec["cache_comparison"]["t0_marker_reconciliation"] = "disagreement"
            ok_v, errs_v = ev.validate_evaluation_record(rec)
            self.assertFalse(ok_v)
            self.assertIn("statistically_eligible_contradicts_marker_reconciliation:t0_marker_reconciliation", errs_v)
            agg = rep.aggregate_evaluations([rec])
            self.assertEqual(agg["independent_run_units_accepted"], 0)

    def test_real_stream_marker_scan_and_standalone_branch_loader(self) -> None:
        """End-to-end streaming archive marker scan with real v1 registry into load_verified_branch_evidence()."""
        import cache_inventory as ci

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fx = self._build_derived_env(root)
            spec = fx["env"]["spec"]
            # Rescan clean tar with real v1 registry and verify zero marker leakage + registry binding.
            inv = ci.build_cache_inventory_from_archive(
                tar_path=spec.t0.parent_dir / spec.t0.large_archive_rel,
                expected_archive_sha256=fx["base_tar_sha"],
                source_role="baseline_t0",
                source_run_id="r-t0",
                source_archive_label="full-volume.tar",
                derivation_mode="retrospective_archive_derivation",
                derived_utc="2026-12-31T10:00:00Z",
                expected_counts={"files_count": 1, "symlinks_count": 0, "total_bytes": fx["base_payload_len"]},
                marker_scan_registry_path=fx["reg_path"],
                expected_registry_file_sha256=fx["reg_file_sha"],
                expected_registry_canonical_sha256=fx["reg_canon_sha"],
            )
            self.assertNotIn(fx["target_marker"], json.dumps(inv))
            self.assertNotIn(fx["neg_marker"], json.dumps(inv))
            ddir = root / "d-real"
            ddir.mkdir(mode=0o700)
            _write_json(ddir / "t0-inv.json", inv)
            dmsha = _write_manifest(ddir, ["t0-inv.json"])
            spec_t0 = _update_cache_and_rebind(
                spec, "t0",
                lambda d: (d.clear(), d.update({"status": "clean", "marker_hits": 0, "files_count": 1, "symlinks_count": 0, "total_bytes": fx["base_payload_len"]})),
            ).t0
            src_t0 = me.VerifiedBranchSource(**{
                **spec_t0.__dict__,
                "derived_cache": me.DerivedCacheSource(derived_dir=ddir, expected_manifest_sha256=dmsha, inventory_rel="t0-inv.json"),
            })
            loaded = me.load_verified_branch_evidence(
                src_t0,
                expected_registry_file_sha256=fx["reg_file_sha"],
                expected_registry_canonical_sha256=fx["reg_canon_sha"],
            )
            self.assertEqual(loaded["bundle"]["cache_audit"]["marker_observation_reconciliation"], "matched_clean")
            self.assertEqual(loaded["bundle"]["cache_audit"]["registry_file_sha256"], fx["reg_file_sha"])
            self.assertEqual(loaded["bundle"]["cache_audit"]["registry_canonical_sha256"], fx["reg_canon_sha"])


if __name__ == "__main__":
    unittest.main()
