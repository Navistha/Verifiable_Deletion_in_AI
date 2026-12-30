"""Offline unit and regression tests for runtime_control.py (ML1 P05 R3 Branch C).

Uses fake runners, fake HTTP openers, fake monotonic clocks, fake sleepers, and synthetic
secret sentinels ONLY — zero Docker, zero HTTP, zero real volumes, zero DELETE requests.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import runtime_control as rct
import calibration as cal
import compose_verify as cv
import openwebui_check as ow
import prep_model as pm
import runtime_calibrate as rc
import timing_policy as tp

FAKE_SECRET = "FAKE_SYNTHETIC_R3_SECRET_0123456789abcdef_DO_NOT_LEAK"
FAKE_SECRET_SHA256 = hashlib.sha256(FAKE_SECRET.encode("utf-8")).hexdigest()
FAKE_CID = "c" * 64
FAKE_IMAGE_ID = "sha256:" + "d" * 64
FAKE_FILE_ID = "b15ea3f3-cea3-40eb-bc0a-596c28358c16"
FAKE_UID = "synthetic-user-id-0001"


def _control_branch(volume: str = "ml1-open-webui-p05f-c-synth_data", port: int = 8318) -> pm.BranchSpec:
    return pm.BranchSpec(
        role="control",
        project_name="ml1-open-webui-p05f-c-synth",
        service_name="open-webui",
        volume_name=volume,
        network_name="ml1-open-webui-p05f-c-synth_default",
        port=port,
        pinned_image=pm.PINNED_OPEN_WEBUI_IMAGE,
        source_archive_sha256="e" * 64,
        source_run_id="open-webui-p05a-001",
    )


def _synth_policy() -> dict[str, Any]:
    samples = [
        cal.CalibrationSample(
            sample_id=f"s{i}", branch_role="disposable_clone",
            startup_s=20.8, signin_s=0.37, get_file_s=0.055, shutdown_s=2.3,
            healthcheck_interval_s=5.07, completed=True, interrupted=False,
            evidence_origin="synthetic",
        )
        for i in range(5)
    ]
    base = cal.evaluate_calibration(samples, min_samples=5)
    return tp.build_derived_timing_policy(
        policy_id="synth-policy",
        source_run_id="synth-run",
        source_csv_sha256="1" * 64,
        base_calibration_report=base,
        observed_action_proxy_p95_s=0.425,
        configured_steady_state_healthcheck_s=15.0,
        configured_hc_provenance="compose.yaml:healthcheck.interval",
        policy_settle_floor_s=15.0,
        policy_obs_buffer_s=10.0,
        policy_delta_max_floor_s=2.0,
        policy_http_timeout_floor_s=15.0,
        owner_selected=True,
        selection_utc="2026-12-30T10:25:00Z",
        selection_rationale="synth",
        rejected_alternatives=[],
        recalibration_triggers=[],
        allow_synthetic_source=True,
    )


def _compose_cfg(branch: pm.BranchSpec) -> dict[str, Any]:
    env = dict(cv.EXPECTED_BRANCH_ENV)
    env["WEBUI_SECRET_KEY"] = FAKE_SECRET
    return {
        "name": branch.project_name,
        "networks": {"default": {"ipam": {}, "name": branch.network_name}},
        "services": {
            branch.service_name: {
                "command": None,
                "entrypoint": None,
                "environment": env,
                "healthcheck": {"interval": "15s", "retries": 5, "start_period": "2m0s", "timeout": "5s"},
                "image": branch.pinned_image,
                "logging": {"driver": "json-file", "options": {"max-file": "3", "max-size": "10m"}},
                "mem_limit": "3221225472",
                "networks": {"default": None},
                "ports": [{"host_ip": "127.0.0.1", "mode": "ingress", "protocol": "tcp", "published": str(branch.port), "target": 8080}],
                "restart": "no",
                "stop_grace_period": "30s",
                "volumes": [{"source": "data", "target": "/app/backend/data", "type": "volume", "volume": {}}],
            }
        },
        "volumes": {"data": {"external": True, "name": branch.volume_name}},
    }


def _live_ins(branch: pm.BranchSpec) -> dict[str, Any]:
    full_env = {**ow.COMPOSE_ENV, **ow.IMAGE_ENV, "WEBUI_SECRET_KEY": FAKE_SECRET, "PATH": "/usr/bin"}
    return {
        "Id": FAKE_CID,
        "Image": FAKE_IMAGE_ID,
        "State": {
            "Status": "running", "Running": True, "Paused": False, "Restarting": False,
            "ExitCode": 0, "OOMKilled": False,
            "StartedAt": "2026-12-30T10:30:00Z", "FinishedAt": "0001-01-01T00:00:00Z",
            "Health": {"Status": "healthy", "Log": [{"Start": "2026-12-30T10:30:05Z"}, {"Start": "2026-12-30T10:30:10Z"}]},
        },
        "Config": {
            "Image": ow.IMAGE_REF,
            "Env": [f"{k}={v}" for k, v in sorted(full_env.items())],
            "Labels": {"com.docker.compose.project": branch.project_name, "com.docker.compose.service": branch.service_name},
        },
        "HostConfig": {
            "PortBindings": {ow.CONTAINER_PORT: [{"HostIp": ow.HOST_IP, "HostPort": str(branch.port)}]},
            "PublishAllPorts": False, "NetworkMode": branch.network_name, "Privileged": False,
        },
        "NetworkSettings": {"Ports": {ow.CONTAINER_PORT: [{"HostIp": ow.HOST_IP, "HostPort": str(branch.port)}]}},
        "Mounts": [{"Type": "volume", "Name": branch.volume_name, "Destination": ow.DATA_TARGET, "RW": True}],
    }


def _stopped_ins(branch: pm.BranchSpec) -> dict[str, Any]:
    d = _live_ins(branch)
    d["State"] = {
        "Status": "exited", "Running": False, "Paused": False, "Restarting": False,
        "ExitCode": 0, "OOMKilled": False,
        "StartedAt": "2026-12-30T10:30:00Z", "FinishedAt": "2026-12-30T10:31:15Z",
    }
    return d


def _img_ins() -> dict[str, Any]:
    return {
        "Id": FAKE_IMAGE_ID,
        "RepoDigests": [f"{ow.REPOSITORY}@{ow.INDEX_DIGEST}"],
        "Architecture": "arm64",
        "Os": "linux",
        "Config": {"Labels": {"org.opencontainers.image.revision": ow.SOURCE_REVISION}},
    }


class _Resp:
    def __init__(self, st: int, body: dict[str, Any]) -> None:
        self.status = st
        self._b = io.BytesIO(json.dumps(body).encode("utf-8"))

    def read(self, n: int = -1) -> bytes:
        return self._b.read(n)

    def __enter__(self) -> "_Resp":
        return self

    def __exit__(self, *a: object) -> None:
        return None


class _Opener:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def open(self, req: Any, timeout: float = 5.0) -> _Resp:
        m = req.get_method()
        self.calls.append((m, req.full_url))
        u = req.full_url
        if u.endswith(("/health", "/health/db", "/ready")):
            return _Resp(200, {"status": True})
        if u.endswith("/api/version"):
            return _Resp(200, {"version": "0.13.5"})
        if u.endswith("/api/v1/auths/signin"):
            return _Resp(200, {"token": "FAKE_JWT"})
        if u.endswith(f"/api/v1/files/{FAKE_FILE_ID}"):
            return _Resp(200, {"id": FAKE_FILE_ID, "user_id": FAKE_UID})
        return _Resp(404, {"detail": "unexpected"})


class _SimClock:
    def __init__(self) -> None:
        self.t = 10.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, dt: float) -> None:
        self.t += dt


class RuntimeControlTest(unittest.TestCase):
    def test_refuses_baseline_and_calibration_volumes(self) -> None:
        for vol in (
            "ml1-open-webui_data",
            "ml1-open-webui-p05f-cal1_data",
            "ml1-open-webui-p05f-fcal5_data",
            "ml1-open-webui-p05f-c_data",
        ):
            with self.assertRaises(rct.ControlRunError):
                rct.refuse_forbidden_control_target(project_name="ml1-open-webui-p05f-c2", volume_name=vol, port=8318)
        with self.assertRaises(rct.ControlRunError):
            rct.refuse_forbidden_control_target(
                project_name="ml1-open-webui-p05f-c", volume_name="ml1-open-webui-p05f-c2_data", port=8318
            )

    def test_v2_policy_records_normal_os_jitter_without_exceeding_window(self) -> None:
        branch = pm.BranchSpec(
            role="control",
            project_name="ml1-open-webui-p05f-c2",
            service_name="open-webui",
            volume_name="ml1-open-webui-p05f-c2_data",
            network_name="ml1-open-webui-p05f-c2_default",
            port=8318,
            pinned_image=pm.PINNED_OPEN_WEBUI_IMAGE,
            source_archive_sha256="e" * 64,
            source_run_id="open-webui-p05a-001",
        )
        v1_pol = _synth_policy()
        v2_pol = tp.build_derived_timing_policy_v2(
            policy_id="synth-policy-v2",
            supersedes_policy_id="synth-policy",
            supersedes_policy_sha256="2" * 64,
            source_run_id="synth-run",
            source_csv_sha256="1" * 64,
            base_calibration_report=v1_pol["base_calibration_report"],
            observed_action_proxy_p95_s=0.425,
            configured_steady_state_healthcheck_s=15.0,
            configured_hc_provenance="compose.yaml:healthcheck.interval",
            policy_settle_floor_s=15.0,
            policy_obs_buffer_s=10.0,
            policy_delta_max_floor_s=2.0,
            policy_http_timeout_floor_s=15.0,
            numeric_consistency_tol_s=0.001,
            scheduling_tolerance_s=0.1,
            scheduling_tolerance_basis="synthetic jitter test",
            scheduling_tolerance_benchmark_ref="synth-bench",
            scheduling_tolerance_benchmark_summary={"n": 10},
            evaluated_scheduling_candidates=[{"ms": 100, "selected": True}],
            owner_selected=True,
            selection_utc="2026-12-30T10:42:00Z",
            selection_rationale="synth v2",
            rejected_alternatives=[],
            recalibration_triggers=[],
            allow_synthetic_source=True,
        )
        cfg = _compose_cfg(branch)
        live = _live_ins(branch)
        stopped = _stopped_ins(branch)
        img = _img_ins()
        clk = _SimClock()
        insp_count = 0
        final_slept = [False]

        def jitter_sleep(dt: float) -> None:
            clk.sleep(dt)
            if not final_slept[0] and dt < 0.25 and clk.t >= 52.0:
                # Simulate +18ms macOS wake overshoot on the final deadline sleep.
                clk.sleep(0.018)
                final_slept[0] = True

        def runner(argv: Any, timeout_s: float) -> rc.CmdOutcome:
            nonlocal insp_count
            cmd = list(argv)
            if "config" in cmd:
                return rc.CmdOutcome(0, json.dumps(cfg), "")
            if "up" in cmd or "stop" in cmd:
                clk.sleep(2.0)
                return rc.CmdOutcome(0, "", "")
            if "ps" in cmd:
                return rc.CmdOutcome(0, FAKE_CID + "\n", "")
            if cmd[:3] == ["docker", "image", "inspect"]:
                return rc.CmdOutcome(0, json.dumps([img]), "")
            if cmd[:2] == ["docker", "inspect"] and "{{json .State.Health.Log}}" in cmd:
                return rc.CmdOutcome(0, "[]", "")
            if cmd[:2] == ["docker", "inspect"]:
                insp_count += 1
                return rc.CmdOutcome(0, json.dumps([live if insp_count == 1 else stopped]), "")
            if cmd[:2] == ["docker", "stats"]:
                return rc.CmdOutcome(0, "707MiB / 3GiB|23.0%|0.7%|6kB / 8kB|0B / 45MB", "")
            return rc.CmdOutcome(1, "", f"unexpected: {cmd}")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cp = root / "creds.json"
            mp = root / "mappings.json"
            cp.write_text(json.dumps({"users": {"c1": {"kind": "target", "email": "t@e.invalid", "password": "pw"}}}), encoding="utf-8")
            mp.write_text(json.dumps({"files": {"c1": {"app_user_id": FAKE_UID, "app_file_id": FAKE_FILE_ID}}}), encoding="utf-8")
            res = rct.run_live_control_branch(
                run_id="r3-c2-test",
                pair_id="pair-test-2",
                branch=branch,
                timing_policy_doc=v2_pol,
                timing_policy_sha256="a" * 64,
                compose_file=root / "compose.yaml",
                override_file=root / "override.yaml",
                env_file=root / ".env",
                credentials_path=cp,
                mappings_path=mp,
                disk_path=root,
                expected_baseline_secret_sha256=FAKE_SECRET_SHA256,
                expected_architecture="arm64",
                runner=runner,
                opener=_Opener(),
                clock=clk,
                sleeper=jitter_sleep,
                allow_synthetic_policy=True,
            )
        self.assertTrue(res["completed"], res)
        self.assertEqual(res["policy_schema_version"], 2)
        self.assertEqual(res["timing"]["policy_schema_version"], 2)
        self.assertEqual(res["timing"]["policy_id"], "synth-policy-v2")
        self.assertEqual(res["timing"]["policy_sha256"], "a" * 64)
        self.assertEqual(res["timing"]["numeric_consistency_tol_s"], 0.001)
        self.assertEqual(res["timing"]["scheduling_tolerance_s"], 0.1)
        self.assertFalse(res["timing"]["window_exceeded"])
        self.assertFalse(res["timing"]["scheduling_oversleep_exceeded"])
        self.assertEqual(res["delete_requests_sent"], 0)

    def test_live_control_happy_path_enforces_40s_window_and_zero_delete(self) -> None:
        branch = _control_branch()
        pol = _synth_policy()
        cfg = _compose_cfg(branch)
        live = _live_ins(branch)
        stopped = _stopped_ins(branch)
        img = _img_ins()
        clk = _SimClock()
        opener = _Opener()
        insp_count = 0

        def runner(argv: Any, timeout_s: float) -> rc.CmdOutcome:
            nonlocal insp_count
            cmd = list(argv)
            if "config" in cmd:
                return rc.CmdOutcome(0, json.dumps(cfg), "")
            if "up" in cmd:
                clk.sleep(2.0)
                return rc.CmdOutcome(0, "", "")
            if "ps" in cmd:
                return rc.CmdOutcome(0, FAKE_CID + "\n", "")
            if cmd[:3] == ["docker", "image", "inspect"]:
                return rc.CmdOutcome(0, json.dumps([img]), "")
            if cmd[:2] == ["docker", "inspect"] and "{{json .State.Health.Log}}" in cmd:
                return rc.CmdOutcome(0, json.dumps(live["State"]["Health"]["Log"]), "")
            if cmd[:2] == ["docker", "inspect"]:
                insp_count += 1
                return rc.CmdOutcome(0, json.dumps([live if insp_count == 1 else stopped]), "")
            if cmd[:2] == ["docker", "stats"]:
                return rc.CmdOutcome(0, "707MiB / 3GiB|23.0%|0.7%|6kB / 8kB|0B / 45MB", "")
            if "stop" in cmd:
                clk.sleep(2.0)
                return rc.CmdOutcome(0, "", "")
            return rc.CmdOutcome(1, "", f"unexpected: {cmd}")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cp = root / "creds.json"
            mp = root / "mappings.json"
            cp.write_text(json.dumps({"users": {"c1": {"kind": "target", "email": "t@e.invalid", "password": "pw"}}}), encoding="utf-8")
            mp.write_text(json.dumps({"files": {"c1": {"app_user_id": FAKE_UID, "app_file_id": FAKE_FILE_ID}}}), encoding="utf-8")

            res = rct.run_live_control_branch(
                run_id="r3-c-test",
                pair_id="pair-test",
                branch=branch,
                timing_policy_doc=pol,
                compose_file=root / "compose.yaml",
                override_file=root / "override.yaml",
                env_file=root / ".env",
                credentials_path=cp,
                mappings_path=mp,
                disk_path=root,
                expected_baseline_secret_sha256=FAKE_SECRET_SHA256,
                expected_architecture="arm64",
                runner=runner,
                opener=opener,
                clock=clk,
                sleeper=clk.sleep,
                allow_synthetic_policy=True,
            )
        self.assertTrue(res["completed"], res)
        self.assertFalse(res["interrupted"])
        self.assertEqual(res["delete_requests_sent"], 0)
        self.assertTrue(res["runtime_identity_verified"])
        self.assertTrue(res["runtime_mounts_verified"])
        self.assertTrue(res["post_stop_inspect_ok"])
        self.assertEqual(res["cleanup_status"], "stopped_cleanly")
        self.assertAlmostEqual(res["timing"]["actual_W_s"], 40.0, places=3)
        self.assertFalse(res["timing"]["window_exceeded"])
        self.assertTrue(all(m in ("GET", "POST") for m, _ in opener.calls))
        self.assertNotIn(FAKE_SECRET, json.dumps(res))

    def test_rejects_synthetic_policy_by_default_and_synthetic_control_gate(self) -> None:
        branch = _control_branch()
        pol = _synth_policy()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with self.assertRaises(rct.ControlRunError) as ctx:
                rct.run_live_control_branch(
                    run_id="r3-c-test", pair_id="pair-test", branch=branch, timing_policy_doc=pol,
                    compose_file=root / "c.yaml", override_file=root / "o.yaml", env_file=root / ".env",
                    credentials_path=root / "c.json", mappings_path=root / "m.json", disk_path=root,
                    expected_baseline_secret_sha256=FAKE_SECRET_SHA256, expected_architecture="arm64",
                )
            self.assertEqual(ctx.exception.code, "timing_policy_invalid")

        with self.assertRaises(rct.ControlRunError) as ctx2:
            rct.evaluate_live_control_gate(
                t0_bundle={"evidence_origin": "synthetic", "synthetic_only": True},
                c1_bundle={"evidence_origin": "measured", "synthetic_only": False},
                expected_registry={},
            )
        self.assertEqual(ctx2.exception.code, "synthetic_bundle_refused")

    def test_post_stop_oom_fails_closed(self) -> None:
        branch = _control_branch()
        pol = _synth_policy()
        cfg = _compose_cfg(branch)
        live = _live_ins(branch)
        stopped_oom = _stopped_ins(branch)
        stopped_oom["State"]["OOMKilled"] = True
        img = _img_ins()
        clk = _SimClock()
        insp_count = 0

        def runner(argv: Any, timeout_s: float) -> rc.CmdOutcome:
            nonlocal insp_count
            cmd = list(argv)
            if "config" in cmd:
                return rc.CmdOutcome(0, json.dumps(cfg), "")
            if "up" in cmd or "stop" in cmd:
                return rc.CmdOutcome(0, "", "")
            if "ps" in cmd:
                return rc.CmdOutcome(0, FAKE_CID + "\n", "")
            if cmd[:3] == ["docker", "image", "inspect"]:
                return rc.CmdOutcome(0, json.dumps([img]), "")
            if cmd[:2] == ["docker", "inspect"] and "{{json .State.Health.Log}}" in cmd:
                return rc.CmdOutcome(0, "[]", "")
            if cmd[:2] == ["docker", "inspect"]:
                insp_count += 1
                return rc.CmdOutcome(0, json.dumps([live if insp_count == 1 else stopped_oom]), "")
            if cmd[:2] == ["docker", "stats"]:
                return rc.CmdOutcome(0, "1|2|3|4|5", "")
            return rc.CmdOutcome(1, "", "unexpected")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cp = root / "creds.json"
            mp = root / "mappings.json"
            cp.write_text(json.dumps({"users": {"c1": {"kind": "target", "email": "t@e.invalid", "password": "pw"}}}), encoding="utf-8")
            mp.write_text(json.dumps({"files": {"c1": {"app_user_id": FAKE_UID, "app_file_id": FAKE_FILE_ID}}}), encoding="utf-8")
            res = rct.run_live_control_branch(
                run_id="r3-c-oom", pair_id="pair-test", branch=branch, timing_policy_doc=pol,
                compose_file=root / "c.yaml", override_file=root / "o.yaml", env_file=root / ".env",
                credentials_path=cp, mappings_path=mp, disk_path=root,
                expected_baseline_secret_sha256=FAKE_SECRET_SHA256, expected_architecture="arm64",
                runner=runner, opener=_Opener(), clock=clk, sleeper=clk.sleep,
                allow_synthetic_policy=True,
            )
        self.assertFalse(res["completed"])
        self.assertTrue(res["interrupted"])
        self.assertEqual(res["rejection_reason"], "post_stop_oom_killed")
        self.assertFalse(res["post_stop_inspect_ok"])

    def test_expected_registry_from_doc_converts_records(self) -> None:
        doc = {
            "records": [
                {"canary_id": "c1", "kind": "target", "marker": "M1"},
                {"canary_id": "c2", "kind": "retained", "marker": "M2"},
                {"canary_id": "c3", "kind": "negative_control", "marker": "M3"},
            ]
        }
        out = rct.expected_registry_from_doc(doc)
        self.assertEqual(len(out["canaries"]), 3)
        self.assertEqual(out["canaries"][0]["marker_sha256"], hashlib.sha256(b"M1").hexdigest())


if __name__ == "__main__":
    unittest.main()
