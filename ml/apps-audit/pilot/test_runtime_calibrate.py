"""Offline unit and regression tests for runtime_calibrate.py safety boundaries and calculations (ML1 P05 R2).

Zero Docker, zero HTTP, zero real volumes, zero credentials. Uses fake runners, fake HTTP
openers, fake monotonic clocks, and fake secret sentinels only.
"""
from __future__ import annotations

import copy
import csv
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

import calibration as cal
import runtime_calibrate as rc
import compose_verify as cv
import openwebui_check as ow
import prep_model as pm

FAKE_SECRET = "FAKE_SYNTHETIC_R2_SECRET_0123456789abcdef_DO_NOT_LEAK"
FAKE_SECRET_SHA256 = hashlib.sha256(FAKE_SECRET.encode("utf-8")).hexdigest()
FAKE_CID = "a" * 64
FAKE_IMAGE_ID = "sha256:" + "b" * 64
FAKE_FILE_ID = "b15ea3f3-cea3-40eb-bc0a-596c28358c16"
FAKE_UID = "synthetic-user-id-0001"


def _make_branch() -> pm.BranchSpec:
    return pm.BranchSpec(
        role="control",
        project_name="ml1-open-webui-p05f-cal1",
        service_name="open-webui",
        volume_name="ml1-open-webui-p05f-cal1_data",
        network_name="ml1-open-webui-p05f-cal1_default",
        port=8311,
        pinned_image=pm.PINNED_OPEN_WEBUI_IMAGE,
        source_archive_sha256="c" * 64,
        source_run_id="open-webui-p05a-001",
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


def _live_container_inspect(branch: pm.BranchSpec, *, cid: str = FAKE_CID) -> dict[str, Any]:
    full_env = {**ow.COMPOSE_ENV, **ow.IMAGE_ENV, "WEBUI_SECRET_KEY": FAKE_SECRET, "PATH": "/usr/local/bin:/usr/bin"}
    return {
        "Id": cid,
        "Image": FAKE_IMAGE_ID,
        "State": {
            "Status": "running",
            "Running": True,
            "Paused": False,
            "Restarting": False,
            "ExitCode": 0,
            "OOMKilled": False,
            "StartedAt": "2026-12-30T10:00:00Z",
            "FinishedAt": "0001-01-01T00:00:00Z",
            "Health": {
                "Status": "healthy",
                "Log": [
                    {"Start": "2026-12-30T10:00:05.000000000Z"},
                    {"Start": "2026-12-30T10:00:10.050000000Z"},
                    {"Start": "2026-12-30T10:00:15.100000000Z"},
                ],
            },
        },
        "Config": {
            "Image": ow.IMAGE_REF,
            "Env": [f"{k}={v}" for k, v in sorted(full_env.items())],
            "Labels": {
                "com.docker.compose.project": branch.project_name,
                "com.docker.compose.service": branch.service_name,
            },
        },
        "HostConfig": {
            "PortBindings": {ow.CONTAINER_PORT: [{"HostIp": ow.HOST_IP, "HostPort": str(branch.port)}]},
            "PublishAllPorts": False,
            "NetworkMode": branch.network_name,
            "Privileged": False,
        },
        "NetworkSettings": {
            "Ports": {ow.CONTAINER_PORT: [{"HostIp": ow.HOST_IP, "HostPort": str(branch.port)}]},
        },
        "Mounts": [
            {
                "Type": "volume",
                "Name": branch.volume_name,
                "Destination": ow.DATA_TARGET,
                "RW": True,
            }
        ],
    }


def _stopped_container_inspect(branch: pm.BranchSpec, *, cid: str = FAKE_CID) -> dict[str, Any]:
    doc = _live_container_inspect(branch, cid=cid)
    doc["State"] = {
        "Status": "exited",
        "Running": False,
        "Paused": False,
        "Restarting": False,
        "ExitCode": 0,
        "OOMKilled": False,
        "StartedAt": "2026-12-30T10:00:00Z",
        "FinishedAt": "2026-12-30T10:00:20Z",
    }
    return doc


def _image_inspect() -> dict[str, Any]:
    return {
        "Id": FAKE_IMAGE_ID,
        "RepoDigests": [f"{ow.REPOSITORY}@{ow.INDEX_DIGEST}"],
        "Architecture": "arm64",
        "Os": "linux",
        "Config": {
            "Labels": {
                "org.opencontainers.image.revision": ow.SOURCE_REVISION,
            }
        },
    }


class _FakeHttpResponse:
    def __init__(self, status: int, body: dict[str, Any]) -> None:
        self.status = status
        self._buf = io.BytesIO(json.dumps(body).encode("utf-8"))

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self) -> "_FakeHttpResponse":
        return self

    def __exit__(self, *args: object) -> None:
        return None


class _FakeOpener:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def open(self, req: Any, timeout: float = 5.0) -> _FakeHttpResponse:
        method = req.get_method()
        url = req.full_url
        self.calls.append((method, url))
        if url.endswith(("/health", "/health/db", "/ready")):
            return _FakeHttpResponse(200, {"status": True})
        if url.endswith("/api/version"):
            return _FakeHttpResponse(200, {"version": "0.13.5"})
        if url.endswith("/api/v1/auths/signin"):
            return _FakeHttpResponse(200, {"token": "FAKE_JWT_IN_MEMORY_ONLY"})
        if url.endswith(f"/api/v1/files/{FAKE_FILE_ID}"):
            return _FakeHttpResponse(200, {"id": FAKE_FILE_ID, "user_id": FAKE_UID})
        return _FakeHttpResponse(404, {"detail": "unexpected"})


class _FakeClock:
    def __init__(self) -> None:
        self._t = 100.0

    def __call__(self) -> float:
        self._t += 0.5
        return self._t


def _write_creds_and_mappings(root: Path) -> tuple[Path, Path]:
    cp = root / "creds.json"
    mp = root / "mappings.json"
    cp.write_text(json.dumps({
        "users": {"c1": {"kind": "target", "email": "t@example.invalid", "password": "fake-pw-not-real"}}
    }), encoding="utf-8")
    mp.write_text(json.dumps({
        "files": {"c1": {"app_user_id": FAKE_UID, "app_file_id": FAKE_FILE_ID}}
    }), encoding="utf-8")
    return cp, mp


def _run_simulated_cycle(
    *,
    root: Path,
    live_mutator: Any = None,
    image_mutator: Any = None,
    post_stop_override: rc.CmdOutcome | None = None,
    stop_override: rc.CmdOutcome | None = None,
) -> tuple[cal.CalibrationSample | None, dict[str, Any], list[tuple[str, str]], list[list[str]]]:
    branch = _make_branch()
    cp, mp = _write_creds_and_mappings(root)
    compose_cfg = _compose_cfg(branch)
    live_ins = _live_container_inspect(branch)
    if live_mutator is not None:
        live_mutator(live_ins)
    img_ins = _image_inspect()
    if image_mutator is not None:
        image_mutator(img_ins)
    stopped_ins = _stopped_container_inspect(branch)

    opener = _FakeOpener()
    commands: list[list[str]] = []
    inspect_calls = 0

    def runner(argv: Any, timeout_s: float) -> rc.CmdOutcome:
        nonlocal inspect_calls
        cmd = list(argv)
        commands.append(cmd)
        if "config" in cmd and "--format" in cmd:
            return rc.CmdOutcome(0, json.dumps(compose_cfg), "")
        if "up" in cmd:
            return rc.CmdOutcome(0, "", "")
        if "ps" in cmd:
            return rc.CmdOutcome(0, FAKE_CID + "\n", "")
        if cmd[:3] == ["docker", "image", "inspect"]:
            return rc.CmdOutcome(0, json.dumps([img_ins]), "")
        if cmd[:2] == ["docker", "inspect"] and "{{json .State.Health.Log}}" in cmd:
            return rc.CmdOutcome(0, json.dumps(live_ins["State"]["Health"]["Log"]), "")
        if cmd[:2] == ["docker", "inspect"]:
            inspect_calls += 1
            if inspect_calls == 1:
                return rc.CmdOutcome(0, json.dumps([live_ins]), "")
            if post_stop_override is not None:
                return post_stop_override
            return rc.CmdOutcome(0, json.dumps([stopped_ins]), "")
        if cmd[:2] == ["docker", "stats"]:
            return rc.CmdOutcome(0, "700MiB / 3GiB|23.0%|0.5%|1kB / 1kB|0B / 0B", "")
        if "stop" in cmd:
            if stop_override is not None:
                return stop_override
            return rc.CmdOutcome(0, "", "")
        if cmd[:2] == ["docker", "run"]:
            return rc.CmdOutcome(0, json.dumps({"ok": True, "functions_rows": 0, "webhook_rows": 0, "tables_checked": ["channel_webhook", "function"]}), "")
        return rc.CmdOutcome(1, "", f"unexpected command: {cmd}")

    sample, record = rc.run_single_calibration_sample(
        sample_id="test-s01",
        run_id="test-cal-run",
        branch=branch,
        compose_file=root / "compose.yaml",
        override_file=root / "override.yaml",
        env_file=root / ".env",
        credentials_path=cp,
        mappings_path=mp,
        disk_path=root,
        cycle_index=1,
        clone_id="cal1",
        warmup_note="synthetic_test",
        expected_baseline_secret_sha256=FAKE_SECRET_SHA256,
        expected_architecture="arm64",
        runner=runner,
        opener=opener,
        clock=_FakeClock(),
    )
    return sample, record, opener.calls, commands


class RuntimeCalibrateSafetyTest(unittest.TestCase):
    def test_refuses_baseline_project_volume_port_and_out_of_block(self) -> None:
        for kwargs in (
            {"project_name": "ml1-open-webui", "volume_name": "ml1-open-webui-p05f-cal1_data", "port": 8311},
            {"project_name": "ml1-open-webui-p05f-cal1", "volume_name": "ML1-OPEN-WEBUI_DATA", "port": 8311},
            {"project_name": "ml1-open-webui-p05f-cal1", "volume_name": "ml1-open-webui-p05f-cal1_data", "port": 8310},
            {"project_name": "ml1-open-webui-p05f-cal1", "volume_name": "ml1-open-webui-p05f-cal1_data", "port": 9000},
        ):
            with self.assertRaises(rc.CalibrationRunError):
                rc.refuse_baseline_target(**kwargs)
        rc.refuse_baseline_target(project_name="ml1-open-webui-p05f-cal1", volume_name="ml1-open-webui-p05f-cal1_data", port=8311)

    def test_http_allowlist_blocks_delete_and_non_loopback(self) -> None:
        rc.validate_calibration_http_target("GET", "http://127.0.0.1:8311/health")
        rc.validate_calibration_http_target("GET", f"http://127.0.0.1:8311/api/v1/files/{FAKE_FILE_ID}")
        rc.validate_calibration_http_target("POST", "http://127.0.0.1:8311/api/v1/auths/signin")
        for method, url in (
            ("DELETE", f"http://127.0.0.1:8311/api/v1/files/{FAKE_FILE_ID}"),
            ("PUT", f"http://127.0.0.1:8311/api/v1/files/{FAKE_FILE_ID}"),
            ("POST", "http://127.0.0.1:8311/api/v1/files/"),
            ("GET", "http://example.com:8311/health"),
            ("GET", f"http://127.0.0.1:8311/api/v1/files/{FAKE_FILE_ID}?x=1"),
        ):
            with self.assertRaises(rc.CalibrationRunError):
                rc.validate_calibration_http_target(method, url)

    def test_healthcheck_interval_parsing_with_rfc3339nano(self) -> None:
        hc_log = [
            {"Start": "2026-12-27T08:18:11.022122424Z"},
            {"Start": "2026-12-27T08:18:26.07897575Z"},
            {"Start": "2026-12-27T08:18:41.145778174Z"},
        ]
        intervals = rc.compute_healthcheck_intervals(hc_log)
        self.assertEqual(len(intervals), 2)
        self.assertAlmostEqual(intervals[0], 15.0569, places=3)
        self.assertAlmostEqual(intervals[1], 15.0668, places=3)

    def test_credentials_loader_reads_target_only(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            cp = p / "creds.json"
            mp = p / "map.json"
            cp.write_text(json.dumps({
                "users": {
                    "c1": {"kind": "retained", "email": "r@example.invalid", "password": "pw1"},
                    "c2": {"kind": "target", "email": "t@example.invalid", "password": "pw2"},
                }
            }), encoding="utf-8")
            mp.write_text(json.dumps({"files": {"c2": {"app_user_id": "uid-2", "app_file_id": "fid-2"}}}), encoding="utf-8")
            email, pw, uid, fid = rc.load_target_credentials_and_file_id(cp, mp)
            self.assertEqual((email, pw, uid, fid), ("t@example.invalid", "pw2", "uid-2", "fid-2"))

    def test_sensitivity_analysis_computes_measured_subsets(self) -> None:
        samples = [
            cal.CalibrationSample(
                sample_id=f"s{i}", branch_role="disposable_clone",
                startup_s=16.0 + i * 0.2, signin_s=0.12, get_file_s=0.04, shutdown_s=2.0,
                completed=True, interrupted=False, evidence_origin="measured",
                provenance_ref=f"test-run:s{i}", functions_table_rows=0, webhook_table_rows=0,
            )
            for i in range(1, 6)
        ]
        recs = [{"sample_id": f"s{i}", "clone_id": "cal1", "cycle_index": i} for i in range(1, 6)]
        sa = rc.sensitivity_analysis(samples, recs)
        self.assertEqual(sa["all_valid_min5"]["status"], "provisional_candidates_computed")
        self.assertTrue(sa["all_valid_min5"]["candidate_parameters"]["freeze_permitted"])
        self.assertEqual(sa["cal1_excluding_cycle1_warmup"]["count"], 4)
        self.assertEqual(sa["floor_15s_healthcheck_sensitivity"]["t_settle_min_s"], 15.0)


class RuntimeCalibrateHardeningRegressionTest(unittest.TestCase):
    def test_valid_full_cycle_passes_and_never_leaks_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sample, record, http_calls, _ = _run_simulated_cycle(root=Path(td))
            self.assertIsNotNone(sample)
            self.assertTrue(record["completed"])
            self.assertFalse(record["interrupted"])
            self.assertTrue(record["runtime_mounts_verified"])
            self.assertTrue(record["runtime_identity_verified"])
            self.assertTrue(record["post_stop_inspect_ok"])
            self.assertEqual(record["state_after_stop"], "exited")
            self.assertEqual(record["exit_code_after_stop"], 0)
            self.assertIs(record["oom_killed"], False)
            self.assertEqual(record["cleanup_status"], "stopped_cleanly")
            self.assertEqual(record["healthcheck_interval_source"], "observed_health_log_max")
            self.assertAlmostEqual(record["healthcheck_interval_s_used"], 5.05, places=3)
            self.assertEqual(record["delete_requests_sent"], 0)
            self.assertTrue(all(m in ("GET", "POST") for m, _ in http_calls))
            dumped = json.dumps(record)
            self.assertNotIn(FAKE_SECRET, dumped)
            self.assertNotIn(FAKE_SECRET_SHA256, dumped)
            self.assertNotIn("FAKE_JWT_IN_MEMORY_ONLY", dumped)

    def test_post_stop_failures_fail_closed_and_retain_partial_spans(self) -> None:
        branch = _make_branch()
        wrong_id = _stopped_container_inspect(branch, cid="d" * 64)
        oom_true = _stopped_container_inspect(branch)
        oom_true["State"]["OOMKilled"] = True
        exit_nonzero = _stopped_container_inspect(branch)
        exit_nonzero["State"]["ExitCode"] = 137
        exit_bool = _stopped_container_inspect(branch)
        exit_bool["State"]["ExitCode"] = False
        oom_missing = _stopped_container_inspect(branch)
        del oom_missing["State"]["OOMKilled"]
        still_running = _stopped_container_inspect(branch)
        still_running["State"]["Status"] = "running"
        still_running["State"]["Running"] = True

        cases = [
            ("inspect_nonzero", rc.CmdOutcome(1, "", "daemon error"), "post_stop_inspect_failed"),
            ("inspect_timeout", rc.CmdOutcome(-1, "", "command_timed_out", timed_out=True), "post_stop_inspect_timeout"),
            ("inspect_malformed", rc.CmdOutcome(0, "not-json", ""), "post_stop_inspect_malformed"),
            ("wrong_cid", rc.CmdOutcome(0, json.dumps([wrong_id]), ""), "post_stop_container_id_mismatch"),
            ("oom_true", rc.CmdOutcome(0, json.dumps([oom_true]), ""), "post_stop_oom_killed"),
            ("exit_nonzero", rc.CmdOutcome(0, json.dumps([exit_nonzero]), ""), "post_stop_exit_nonzero"),
            ("exit_bool", rc.CmdOutcome(0, json.dumps([exit_bool]), ""), "post_stop_exit_code_invalid"),
            ("oom_missing", rc.CmdOutcome(0, json.dumps([oom_missing]), ""), "post_stop_oom_flag_invalid"),
            ("still_running", rc.CmdOutcome(0, json.dumps([still_running]), ""), "post_stop_not_stopped"),
        ]
        for label, outcome, expected_reason in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as td:
                sample, record, _, _ = _run_simulated_cycle(root=Path(td), post_stop_override=outcome)
                self.assertIsNone(sample, label)
                self.assertFalse(record["completed"], label)
                self.assertTrue(record["interrupted"], label)
                self.assertFalse(record["post_stop_inspect_ok"], label)
                self.assertEqual(record["rejection_reason"], expected_reason, label)
                # Partial spans must be retained verbatim.
                for span in ("startup_s", "signin_s", "get_file_s", "shutdown_s"):
                    self.assertIn(span, record["spans_s"], label)

    def test_failed_stop_records_cleanup_failure_without_claiming_clean(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sample, record, _, _ = _run_simulated_cycle(
                root=Path(td),
                stop_override=rc.CmdOutcome(1, "", "stop failed"),
            )
            self.assertIsNone(sample)
            self.assertFalse(record["completed"])
            self.assertTrue(record["interrupted"])
            self.assertTrue(record["stop_attempted"])
            self.assertIs(record["stop_succeeded"], False)
            self.assertEqual(record["cleanup_status"], "stop_failed_manual_check_required")
            self.assertIn("shutdown_s", record["spans_s"])

    def test_live_mount_and_identity_defects_refused_before_http(self) -> None:
        def wrong_dest(ins: dict[str, Any]) -> None:
            ins["Mounts"][0]["Destination"] = "/wrong/target"

        def read_only(ins: dict[str, Any]) -> None:
            ins["Mounts"][0]["RW"] = False

        def bind_mount(ins: dict[str, Any]) -> None:
            ins["Mounts"][0]["Type"] = "bind"

        def extra_mount(ins: dict[str, Any]) -> None:
            ins["Mounts"].append({"Type": "tmpfs", "Name": "", "Destination": "/tmp", "RW": True})

        def baseline_mount(ins: dict[str, Any]) -> None:
            ins["Mounts"][0]["Name"] = rc.BASELINE_VOLUME

        def publish_all(ins: dict[str, Any]) -> None:
            ins["HostConfig"]["PublishAllPorts"] = True

        def wrong_env(ins: dict[str, Any]) -> None:
            ins["Config"]["Env"] = [
                "ENABLE_OPENAI_API=true" if e.startswith("ENABLE_OPENAI_API=") else e
                for e in ins["Config"]["Env"]
            ]

        def wrong_secret(ins: dict[str, Any]) -> None:
            ins["Config"]["Env"] = [
                "WEBUI_SECRET_KEY=DIFFERENT_SECRET_VALUE_0123456789abcdef" if e.startswith("WEBUI_SECRET_KEY=") else e
                for e in ins["Config"]["Env"]
            ]

        cases = [
            ("wrong_dest", wrong_dest, "runtime_mount_mismatch"),
            ("read_only", read_only, "runtime_mount_mismatch"),
            ("bind_mount", bind_mount, "runtime_mount_mismatch"),
            ("extra_mount", extra_mount, "runtime_mount_mismatch"),
            ("baseline_mount", baseline_mount, "runtime_mount_mismatch"),
            ("publish_all", publish_all, "runtime_identity_mismatch"),
            ("wrong_env", wrong_env, "runtime_identity_mismatch"),
            ("wrong_secret", wrong_secret, "runtime_identity_mismatch"),
        ]
        for label, mut, expected_reason in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as td:
                sample, record, http_calls, _ = _run_simulated_cycle(root=Path(td), live_mutator=mut)
                self.assertIsNone(sample, label)
                self.assertFalse(record["completed"], label)
                self.assertTrue(record["interrupted"], label)
                self.assertFalse(record["runtime_mounts_verified"], label)
                self.assertFalse(record["runtime_identity_verified"], label)
                self.assertEqual(record["rejection_reason"], expected_reason, label)
                self.assertEqual(http_calls, [], f"{label} made HTTP calls before identity verification")

    def test_wrong_image_architecture_refused_before_http(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sample, record, http_calls, _ = _run_simulated_cycle(
                root=Path(td),
                image_mutator=lambda img: img.__setitem__("Architecture", "amd64"),
            )
            self.assertIsNone(sample)
            self.assertEqual(record["rejection_reason"], "runtime_identity_mismatch")
            self.assertEqual(http_calls, [])

    def test_public_calibration_csv_reproduces_recorded_parameters_and_sensitivity(self) -> None:
        csv_path = REPO_ROOT / "experiments" / "ml1" / "open-webui-p05f-r1-r2-001" / "calibration-samples.csv"
        with csv_path.open("r", encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 6)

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
                completed=(r["completed"] == "true"),
                interrupted=(r["interrupted"] == "true"),
                evidence_origin="measured",
                provenance_ref=r["provenance_ref"],
                functions_table_rows=0,
                webhook_table_rows=None,
            )
            for r in rows
        ]
        # Verify explicit healthcheck provenance: 5 configured fallbacks, 1 observed max.
        sources = [r["healthcheck_interval_source"] for r in rows]
        self.assertEqual(sources.count("configured_default_fallback"), 5)
        self.assertEqual(sources.count("observed_health_log_max"), 1)
        # Historical cal1-c01..c05 must keep unavailable fields empty (never fabricated).
        for r in rows[:5]:
            self.assertEqual(r["state_after_stop"], "")
            self.assertEqual(r["exit_code_after_stop"], "")
            self.assertEqual(r["oom_killed"], "")
            self.assertEqual(r["container_id_short"], "")

        ev = cal.evaluate_calibration(samples, min_samples=5)
        self.assertEqual(ev["status"], "provisional_candidates_computed")
        self.assertEqual(ev["observed_stats_s"]["startup_p95_s"], 24.617)
        self.assertEqual(ev["observed_stats_s"]["signin_p95_s"], 0.379)
        self.assertEqual(ev["observed_stats_s"]["get_file_p95_s"], 0.059)
        self.assertEqual(ev["observed_stats_s"]["shutdown_p95_s"], 2.77)
        self.assertEqual(ev["observed_stats_s"]["max_healthcheck_interval_s"], 15.0)
        self.assertEqual(ev["candidate_parameters"]["W_obs_s"], 30.0)
        self.assertEqual(ev["candidate_parameters"]["t_settle_min_s"], 5.0)
        self.assertEqual(ev["candidate_parameters"]["delta_max_s"], 2.0)
        self.assertEqual(ev["candidate_parameters"]["http_timeout_s"], 15.0)

        ev_hc15 = cal.evaluate_calibration(samples, min_samples=5, min_settle_floor_s=15.0)
        self.assertEqual(ev_hc15["candidate_parameters"]["W_obs_s"], 40.0)
        self.assertEqual(ev_hc15["candidate_parameters"]["t_settle_min_s"], 15.0)

        ev_hc30 = cal.evaluate_calibration(samples, min_samples=5, min_settle_floor_s=30.0)
        self.assertEqual(ev_hc30["candidate_parameters"]["W_obs_s"], 55.0)
        self.assertEqual(ev_hc30["candidate_parameters"]["t_settle_min_s"], 30.0)

        # Supplementary cal1 warm-restart subset explicitly uses min_samples=2 override.
        sa = rc.sensitivity_analysis(samples, [{"sample_id": r["sample_id"], "clone_id": r["clone_id"], "cycle_index": int(r["cycle_index"])} for r in rows])
        self.assertEqual(sa["cal1_excluding_cycle1_warmup"]["count"], 4)
        self.assertEqual(sa["cal1_excluding_cycle1_warmup"]["observed_stats_s"]["startup_p95_s"], 15.769)
        self.assertEqual(sa["cal1_excluding_cycle1_warmup"]["observed_stats_s"]["get_file_p95_s"], 0.022)
        # Under strict min_samples=5, 4-sample warm subset is ineligible.
        ev_warm_min5 = cal.evaluate_calibration(samples[1:5], min_samples=5)
        self.assertEqual(ev_warm_min5["status"], "insufficient_samples")

    def test_fresh_five_clone_calibration_csv_reproduces_candidates(self) -> None:
        csv_path = REPO_ROOT / "experiments" / "ml1" / "open-webui-p05f-fcal-001" / "calibration-samples.csv"
        with csv_path.open("r", encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 5)
        self.assertEqual(len({r["clone_root_ino"] for r in rows}), 5)
        for r in rows:
            self.assertEqual(r["evidence_eligibility"], "strictly_eligible_v2_measured")
            self.assertEqual(r["healthcheck_interval_source"], "observed_health_log_max")
            self.assertEqual(r["runtime_identity_verified"], "true")
            self.assertEqual(r["runtime_mounts_verified"], "true")
            self.assertEqual(r["post_stop_inspect_ok"], "true")
            self.assertEqual(r["state_after_stop"], "exited")
            self.assertEqual(r["exit_code_after_stop"], "0")
            self.assertEqual(r["oom_killed"], "false")
            self.assertEqual(r["hook_functions_rows"], "0")
            self.assertEqual(r["hook_channel_webhook_rows"], "0")
            self.assertEqual(r["delete_requests_sent"], "0")

        samples_obs = [
            cal.CalibrationSample(
                sample_id=r["sample_id"],
                branch_role="disposable_clone",
                startup_s=float(r["startup_s"]),
                signin_s=float(r["signin_s"]),
                get_file_s=float(r["get_file_s"]),
                shutdown_s=float(r["shutdown_s"]),
                healthcheck_interval_s=float(r["healthcheck_interval_s_used"]),
                post_action_idle_s=0.0,
                completed=(r["completed"] == "true"),
                interrupted=(r["interrupted"] == "true"),
                evidence_origin="measured",
                provenance_ref=r["provenance_ref"],
                functions_table_rows=int(r["hook_functions_rows"]),
                webhook_table_rows=int(r["hook_channel_webhook_rows"]),
            )
            for r in rows
        ]
        ev_obs = cal.evaluate_calibration(samples_obs, min_samples=5)
        self.assertEqual(ev_obs["observed_stats_s"]["startup_p95_s"], 21.121)
        self.assertEqual(ev_obs["observed_stats_s"]["max_healthcheck_interval_s"], 5.075)
        self.assertEqual(ev_obs["candidate_parameters"]["W_obs_s"], 20.075)
        self.assertEqual(ev_obs["candidate_parameters"]["t_settle_min_s"], 5.0)
        self.assertEqual(ev_obs["candidate_parameters"]["delta_max_s"], 2.0)
        self.assertEqual(ev_obs["candidate_parameters"]["http_timeout_s"], 15.0)
        self.assertFalse(ev_obs["hook_counts_incomplete"])

        ev_15 = cal.evaluate_calibration(samples_obs, min_samples=5, min_settle_floor_s=15.0)
        self.assertEqual(ev_15["candidate_parameters"]["W_obs_s"], 30.075)
        ev_30 = cal.evaluate_calibration(samples_obs, min_samples=5, min_settle_floor_s=30.0)
        self.assertEqual(ev_30["candidate_parameters"]["W_obs_s"], 45.075)

        samples_cfg_hc = [
            cal.CalibrationSample(
                sample_id=s.sample_id,
                branch_role=s.branch_role,
                startup_s=s.startup_s,
                signin_s=s.signin_s,
                get_file_s=s.get_file_s,
                shutdown_s=s.shutdown_s,
                healthcheck_interval_s=15.0,
                post_action_idle_s=0.0,
                completed=True,
                interrupted=False,
                evidence_origin="measured",
                provenance_ref=s.provenance_ref,
                functions_table_rows=0,
                webhook_table_rows=0,
            )
            for s in samples_obs
        ]
        ev_cfg = cal.evaluate_calibration(samples_cfg_hc, min_samples=5, min_settle_floor_s=15.0)
        self.assertEqual(ev_cfg["candidate_parameters"]["W_obs_s"], 40.0)
        self.assertEqual(ev_cfg["candidate_parameters"]["t_settle_min_s"], 15.0)


if __name__ == "__main__":
    unittest.main()
