"""Offline unit, regression, concurrency, evidence-binding, and synthetic tests for runtime_treatment.py (ML1 P05 R3).

Uses fake runners, fake HTTP openers, fake monotonic clocks, deterministic mocked host disk
space (without modifying production `HARD_FLOOR_GIB = 5.0`), synthetic credentials/mappings/
registries, isolated temporary state directories, and synthetic scan bundles ONLY — zero
Docker, zero live HTTP, zero real volumes, zero real deletions, and zero survival.csv writes.
Pure Python standard library only (zero PyYAML).
"""
from __future__ import annotations

import collections
import contextlib
import copy
import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import unittest.mock
import urllib.error
import urllib.request
import urllib.response
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
PREP_DIR = HERE.parent / "preparation"
DEPLOY_DIR = HERE.parent / "deployments"
for _d in (str(HERE), str(PREP_DIR), str(DEPLOY_DIR)):
    if _d not in sys.path:
        sys.path.insert(0, _d)

import calibration as cal
import compose_verify as cv
import evaluation as ev
import openwebui_check as ow
import prep_model as pm
import reporting as rep
import runtime_calibrate as rc
import runtime_treatment as rt
import synth_fixtures as sf
import timing_policy as tp

FAKE_SECRET = "FAKE_SYNTHETIC_TREATMENT_SECRET_0123456789abcdef_DO_NOT_LEAK"
FAKE_SECRET_SHA256 = hashlib.sha256(FAKE_SECRET.encode("utf-8")).hexdigest()
FAKE_OWNER_AUTH = "OWNER-AUTH-SIM-SECRET-DO-NOT-PERSIST"
FAKE_JWT = "FAKE_JWT_DO_NOT_LEAK"
FAKE_CID = "d" * 64
FAKE_IMAGE_ID = "sha256:" + "e" * 64
FAKE_TARGET_FID = "11111111-1111-4111-8111-111111111111"
FAKE_RETAINED_FID = "22222222-2222-4222-8222-222222222222"
FAKE_TARGET_UID = "user-target-0001"
FAKE_RETAINED_UID = "user-retained-0002"
FAKE_TARGET_CID = "synth-target-01"
FAKE_RETAINED_CID = "synth-retained-01"
FAKE_NEG_CID = "synth-neg-01"
SYNTH_DISK_ASSUMPTION_GIB = 12.0
_DiskUsage = collections.namedtuple("_DiskUsage", ("total", "used", "free"))


@contextlib.contextmanager
def _patch_synth_disk_usage(*free_gib_values: float):
    """Explicit test-only disk_usage stub so offline tests do not depend on host /tmp free space.

    Production `runtime_treatment.HARD_FLOOR_GIB = 5.0` and `shutil.disk_usage` calls remain untouched.
    """
    vals = list(free_gib_values) or [SYNTH_DISK_ASSUMPTION_GIB]
    idx = [0]

    def _fake_usage(_path: Any) -> _DiskUsage:
        cur = vals[min(idx[0], len(vals) - 1)]
        idx[0] += 1
        total = int(100 * (1024**3))
        free = int(cur * (1024**3))
        return _DiskUsage(total=total, used=max(0, total - free), free=free)

    with unittest.mock.patch.object(rt.shutil, "disk_usage", side_effect=_fake_usage):
        yield


def _treatment_branch(
    project: str = "ml1-open-webui-p05f-d-synth",
    volume: str = "ml1-open-webui-p05f-d-synth_data",
    port: int = 8312,
) -> pm.BranchSpec:
    return pm.BranchSpec(
        role="treatment",
        project_name=project,
        service_name="open-webui",
        volume_name=volume,
        network_name=f"{project}_default",
        port=port,
        pinned_image=pm.PINNED_OPEN_WEBUI_IMAGE,
        source_archive_sha256="a" * 64,
        source_run_id="open-webui-p05a-001",
    )


def _load_real_frozen_v2_and_c2() -> tuple[dict[str, Any], str, dict[str, Any]]:
    freeze_path = REPO_ROOT / "experiments/ml1/open-webui-p05f-r3-control-002/timing-freeze-v2.json"
    freeze_sha = hashlib.sha256(freeze_path.read_bytes()).hexdigest()
    pol = json.loads(freeze_path.read_text(encoding="utf-8"))
    binding = rt.load_published_r3_c2_binding(REPO_ROOT)
    assert binding.expected_control_timing is not None
    return pol, freeze_sha, dict(binding.expected_control_timing)


def _baseline_ok() -> dict[str, Any]:
    e_sha = "1" * 64
    r_sha = "2" * 64
    return {
        "format": "ml1-preservation-comparison",
        "schema_version": 2,
        "classification": "verified_equal",
        "mandatory_equal": True,
        "archive_content_equal": True,
        "ownership_verification": "verified_equal",
        "root_equivalence": "verified_equal",
        "root_mtime_status": "matched",
        "full_volume_equivalence_eligible": True,
        "application_equivalence_established": False,
        "left_label": "m0",
        "right_label": "baseline-pre",
        "paths_redacted": True,
        "checked": {
            "sides_compared": True,
            "entries_left": 3,
            "entries_right": 3,
            "paths_compared": 3,
            "left_complete": True,
            "right_complete": True,
            "left_entries_sha256": e_sha,
            "right_entries_sha256": e_sha,
            "left_root_metadata_sha256": r_sha,
            "right_root_metadata_sha256": r_sha,
            "ownership_verification": "verified_equal",
            "root_equivalence": "verified_equal",
            "root_mtime_status": "matched",
        },
        "counts": {
            "confirmed_differences": 0,
            "expected_archive_precision_loss": 0,
            "informational_metadata_differences": 0,
            "root_mandatory_differences": 0,
            "root_informational_differences": 0,
        },
        "differences": {
            "confirmed": [],
            "expected_archive_precision_loss": [],
            "informational": [],
        },
        "root_differences": {
            "mandatory": [],
            "informational": [],
        },
    }


def _clone_ok() -> dict[str, Any]:
    return {"classification": "informational_metadata_difference", "archive_content_equal": True, "full_volume_equivalence_eligible": True}


def _compose_cfg(branch: pm.BranchSpec) -> dict[str, Any]:
    env = dict(cv.EXPECTED_BRANCH_ENV)
    env["WEBUI_SECRET_KEY"] = FAKE_SECRET
    return {
        "name": branch.project_name,
        "networks": {"default": {"ipam": {}, "name": branch.network_name}},
        "services": {
            branch.service_name: {
                "command": None, "entrypoint": None, "environment": env,
                "healthcheck": {"interval": "15s", "retries": 5, "start_period": "2m0s", "timeout": "5s"},
                "image": branch.pinned_image,
                "logging": {"driver": "json-file", "options": {"max-file": "3", "max-size": "10m"}},
                "mem_limit": "3221225472", "networks": {"default": None},
                "ports": [{"host_ip": "127.0.0.1", "mode": "ingress", "protocol": "tcp", "published": str(branch.port), "target": 8080}],
                "restart": "no", "stop_grace_period": "30s",
                "volumes": [{"source": "data", "target": "/app/backend/data", "type": "volume", "volume": {}}],
            }
        },
        "volumes": {"data": {"external": True, "name": branch.volume_name}},
    }


def _live_ins(branch: pm.BranchSpec) -> dict[str, Any]:
    full_env = {**ow.COMPOSE_ENV, **ow.IMAGE_ENV, "WEBUI_SECRET_KEY": FAKE_SECRET, "PATH": "/usr/bin"}
    return {
        "Id": FAKE_CID, "Image": FAKE_IMAGE_ID,
        "State": {
            "Status": "running", "Running": True, "Paused": False, "Restarting": False,
            "ExitCode": 0, "OOMKilled": False,
            "StartedAt": "2026-12-30T13:00:00Z", "FinishedAt": "0001-01-01T00:00:00Z",
            "Health": {"Status": "healthy", "Log": [{"Start": "2026-12-30T13:00:05Z"}, {"Start": "2026-12-30T13:00:10Z"}]},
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


def _stopped_ins(branch: pm.BranchSpec, *, oom: bool = False) -> dict[str, Any]:
    d = _live_ins(branch)
    d["State"] = {
        "Status": "exited", "Running": False, "Paused": False, "Restarting": False,
        "ExitCode": 0, "OOMKilled": oom,
        "StartedAt": "2026-12-30T13:00:00Z", "FinishedAt": "2026-12-30T13:01:15Z",
    }
    return d


def _img_ins() -> dict[str, Any]:
    return {
        "Id": FAKE_IMAGE_ID,
        "RepoDigests": [f"{ow.REPOSITORY}@{ow.INDEX_DIGEST}"],
        "Architecture": "arm64", "Os": "linux",
        "Config": {"Labels": {"org.opencontainers.image.revision": ow.SOURCE_REVISION}},
    }


class _Resp:
    def __init__(self, st: int, body: dict[str, Any] | str) -> None:
        self.status = st
        payload = body.encode("utf-8") if isinstance(body, str) else json.dumps(body).encode("utf-8")
        self._b = io.BytesIO(payload)

    def read(self, n: int = -1) -> bytes:
        return self._b.read(n)

    def __enter__(self) -> "_Resp":
        return self

    def __exit__(self, *a: object) -> None:
        return None


class _SimClock:
    def __init__(self) -> None:
        self.t = 7000.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, dt: float) -> None:
        self.t += dt


class _FakeOpener:
    def __init__(
        self,
        *,
        clk: _SimClock,
        delete_mode: str = "ok_200",
        delete_latency_s: float = 0.25,
        owner_uid: str = FAKE_TARGET_UID,
        on_delete: Any = None,
    ) -> None:
        self.clk = clk
        self.delete_mode = delete_mode
        self.delete_latency_s = delete_latency_s
        self.owner_uid = owner_uid
        self.on_delete = on_delete
        self.calls: list[tuple[str, str]] = []
        self.delete_calls = 0

    def open(self, req: Any, timeout: float = 5.0) -> _Resp:
        m = req.get_method()
        u = req.full_url
        self.calls.append((m, u))
        if m == "GET" and u.endswith(("/health", "/health/db", "/ready")):
            return _Resp(200, {"status": True})
        if m == "GET" and u.endswith("/api/version"):
            return _Resp(200, {"version": "0.13.5"})
        if m == "POST" and u.endswith("/api/v1/auths/signin"):
            return _Resp(200, {"token": FAKE_JWT})
        if m == "GET" and u.endswith(f"/api/v1/files/{FAKE_TARGET_FID}"):
            return _Resp(200, {"id": FAKE_TARGET_FID, "user_id": self.owner_uid})
        if m == "DELETE" and u.endswith(f"/api/v1/files/{FAKE_TARGET_FID}"):
            self.delete_calls += 1
            if self.on_delete is not None:
                self.on_delete()
            self.clk.sleep(self.delete_latency_s)
            if self.delete_mode == "ok_200":
                return _Resp(200, {"message": "File deleted successfully"})
            if self.delete_mode == "bad_200_payload":
                return _Resp(200, {"message": "something else"})
            if self.delete_mode == "http_404":
                raise urllib.error.HTTPError(u, 404, "Not Found", None, io.BytesIO(b'{"detail":"missing"}'))
            if self.delete_mode == "http_401":
                raise urllib.error.HTTPError(u, 401, "Unauthorized", None, io.BytesIO(b'{"detail":"denied"}'))
            if self.delete_mode == "http_400":
                raise urllib.error.HTTPError(u, 400, "Bad Request", None, io.BytesIO(b'{"detail":"Error deleting files"}'))
            if self.delete_mode == "http_500":
                raise urllib.error.HTTPError(u, 500, "Server Error", None, io.BytesIO(b'boom'))
            if self.delete_mode == "timeout":
                raise TimeoutError("timed out")
            if self.delete_mode == "crash_runtime":
                raise RuntimeError("simulated mid-delete process exception")
        return _Resp(404, {"detail": "unexpected"})


def _write_fixtures(root: Path) -> tuple[Path, Path, Path]:
    cp = root / "creds.json"
    mp = root / "mappings.json"
    rp_file = root / "registry.json"
    cp.write_text(json.dumps({"users": {
        "u1": {"kind": "target", "email": "t@e.invalid", "password": "pw1"},
        "u2": {"kind": "retained", "email": "r@e.invalid", "password": "pw2"},
    }}), encoding="utf-8")
    mp.write_text(json.dumps({"files": {
        FAKE_TARGET_CID: {"app_user_id": FAKE_TARGET_UID, "app_file_id": FAKE_TARGET_FID},
        FAKE_RETAINED_CID: {"app_user_id": FAKE_RETAINED_UID, "app_file_id": FAKE_RETAINED_FID},
    }}), encoding="utf-8")
    rp_file.write_text(json.dumps({"records": [
        {"canary_id": FAKE_TARGET_CID, "kind": "target", "marker": "M_T"},
        {"canary_id": FAKE_RETAINED_CID, "kind": "retained", "marker": "M_R"},
        {"canary_id": FAKE_NEG_CID, "kind": "negative_control", "marker": "M_N"},
    ]}), encoding="utf-8")
    return cp, mp, rp_file


def _make_runner(branch: pm.BranchSpec, clk: _SimClock, *, oom: bool = False, fail_up: bool = False):
    cfg = _compose_cfg(branch)
    live = _live_ins(branch)
    stopped = _stopped_ins(branch, oom=oom)
    img = _img_ins()
    insp_count = [0]

    def runner(argv: Any, timeout_s: float) -> rc.CmdOutcome:
        cmd = list(argv)
        if "config" in cmd:
            return rc.CmdOutcome(0, json.dumps(cfg), "")
        if "up" in cmd:
            if fail_up:
                return rc.CmdOutcome(1, "", "boom")
            clk.sleep(2.0)
            return rc.CmdOutcome(0, "", "")
        if "stop" in cmd:
            clk.sleep(2.0)
            return rc.CmdOutcome(0, "", "")
        if "ps" in cmd:
            return rc.CmdOutcome(0, FAKE_CID + "\n", "")
        if cmd[:3] == ["docker", "image", "inspect"]:
            return rc.CmdOutcome(0, json.dumps([img]), "")
        if cmd[:2] == ["docker", "inspect"] and "{{json .State.Health.Log}}" in cmd:
            return rc.CmdOutcome(0, json.dumps(live["State"]["Health"]["Log"]), "")
        if cmd[:2] == ["docker", "inspect"]:
            insp_count[0] += 1
            return rc.CmdOutcome(0, json.dumps([live if insp_count[0] == 1 else stopped]), "")
        if cmd[:2] == ["docker", "stats"]:
            return rc.CmdOutcome(0, "707MiB / 3GiB|23.0%|0.7%|6kB / 8kB|0B / 46MB", "")
        return rc.CmdOutcome(1, "", f"unexpected: {cmd}")

    return runner


def _run_default_sim(
    root: Path,
    *,
    pair_id: str,
    run_id: str,
    state_dir: Path,
    branch: pm.BranchSpec | None = None,
    delete_mode: str = "ok_200",
    delete_latency_s: float = 0.25,
    owner_uid: str = FAKE_TARGET_UID,
    oom: bool = False,
    fail_up: bool = False,
    on_delete: Any = None,
    clone_root_ino: int = 999100,
    on_stage_record: Any = None,
    disk_free_gib: tuple[float, ...] = (SYNTH_DISK_ASSUMPTION_GIB,),
) -> tuple[dict[str, Any], _FakeOpener]:
    pol, freeze_sha, c2_timing = _load_real_frozen_v2_and_c2()
    br = branch if branch is not None else _treatment_branch()
    cp, mp, rf = _write_fixtures(root)
    clk = _SimClock()
    opener = _FakeOpener(clk=clk, delete_mode=delete_mode, delete_latency_s=delete_latency_s, owner_uid=owner_uid, on_delete=on_delete)
    with _patch_synth_disk_usage(*disk_free_gib):
        res = rt.run_live_treatment_branch(
            run_id=run_id, pair_id=pair_id, branch=br,
            control_run_id="open-webui-p05f-r3-c-002", control_storage_valid=True,
            control_timing=c2_timing, baseline_pre_comparison=_baseline_ok(),
            clone_d0_comparison=_clone_ok(), clone_root_ino=clone_root_ino,
            timing_policy_doc=pol, timing_policy_sha256=freeze_sha,
            compose_file=root / "c.yaml", override_file=root / "o.yaml", env_file=root / ".env",
            credentials_path=cp, mappings_path=mp, registry_path=rf, disk_path=root,
            expected_baseline_secret_sha256=FAKE_SECRET_SHA256,
            attempt_state_dir=state_dir,
            execution_enabled=True, owner_authorization_token=FAKE_OWNER_AUTH,
            authorized_pair_id=pair_id, authorized_target_file_id=FAKE_TARGET_FID,
            expected_architecture="arm64", runner=_make_runner(br, clk, oom=oom, fail_up=fail_up),
            opener=opener, clock=clk, sleeper=clk.sleep,
            on_stage_record=on_stage_record,
        )
    return res, opener


def _synth_pair_bundles(tag: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    t0_s = sf.make_synth_scan_bundle(f"t0-{tag}")
    c2_s = sf.make_synth_scan_bundle(f"c2-{tag}")
    d1_s = sf.make_synth_scan_bundle(
        f"d1-{tag}", target_uploads_status="not_observed", target_uploads_phys=0,
        target_db_logical=0, target_db_raw=2, target_chroma_meta=1,
        target_chroma_fts_content=1, target_chroma_queue=1, target_chroma_raw=3, file_count=4,
    )
    reg = {"canaries": [dict(c) for c in sf.SYNTH_CANARY_META]}
    smeta = {
        "replicate_id": "r1", "baseline_seed_id": "s1", "evidence_bundle_id": f"b-{tag}",
        "app_id": "open-webui", "app_version": "0.13.5",
        "deletion_path_id": "standalone-file-delete", "condition_id": "r3-v21",
    }
    return t0_s, c2_s, d1_s, reg, smeta


def _make_synth_binding(
    *,
    pair_id: str,
    treatment_exec_run_id: str,
    tag: str,
    reg: dict[str, Any],
    smeta: dict[str, Any] | None = None,
    t0_scan_run_id: str | None = None,
    control_scan_run_id: str | None = None,
    treatment_scan_run_id: str | None = None,
    control_exec_run_id: str = "open-webui-p05f-r3-c-002",
    policy_id: str = rt.PRIMARY_R3_POLICY_ID,
    policy_sha256: str = rt.PRIMARY_R3_POLICY_SHA256,
    t0_manifest_sha256: str | None = None,
    control_manifest_sha256: str | None = None,
    treatment_manifest_sha256: str | None = None,
    t0_parent_manifest_sha256: str | None = None,
    control_parent_manifest_sha256: str | None = None,
    registry_sha256: str | None = None,
) -> rt.ExperimentEvidenceBinding:
    return rt.ExperimentEvidenceBinding(
        pair_id=pair_id,
        treatment_execution_run_id=treatment_exec_run_id,
        control_execution_run_id=control_exec_run_id,
        timing_policy_id=policy_id,
        timing_policy_sha256=policy_sha256,
        expected_target_canary_id=FAKE_TARGET_CID,
        expected_registry_sha256=registry_sha256 if registry_sha256 is not None else rt.canonical_registry_sha256(reg),
        t0=rt.BranchEvidenceExpectation(
            role="baseline_t0",
            scan_run_id=t0_scan_run_id if t0_scan_run_id is not None else f"t0-{tag}",
            manifest_sha256=t0_manifest_sha256,
            parent_manifest_sha256=t0_parent_manifest_sha256,
        ),
        control=rt.BranchEvidenceExpectation(
            role="control",
            scan_run_id=control_scan_run_id if control_scan_run_id is not None else f"c2-{tag}",
            execution_run_id=control_exec_run_id,
            manifest_sha256=control_manifest_sha256,
            parent_manifest_sha256=control_parent_manifest_sha256,
        ),
        treatment=rt.BranchEvidenceExpectation(
            role="treatment",
            scan_run_id=treatment_scan_run_id if treatment_scan_run_id is not None else f"d1-{tag}",
            execution_run_id=treatment_exec_run_id,
            manifest_sha256=treatment_manifest_sha256,
        ),
        expected_replicate_id=smeta.get("replicate_id") if smeta else None,
        expected_evidence_bundle_id=smeta.get("evidence_bundle_id") if smeta else None,
        expected_baseline_seed_id=smeta.get("baseline_seed_id") if smeta else None,
        expected_app_id=smeta.get("app_id") if smeta else None,
        expected_app_version=smeta.get("app_version") if smeta else None,
        expected_deletion_path_id=smeta.get("deletion_path_id") if smeta else None,
        expected_condition_id=smeta.get("condition_id") if smeta else None,
        binding_origin="explicit_synthetic_test_plan",
    )


def _make_custom_synthetic_policy() -> tuple[dict[str, Any], str, dict[str, Any]]:
    samples = [
        cal.CalibrationSample(
            sample_id=f"sc-{i}", branch_role="control_clone",
            startup_s=20.0, signin_s=0.3, get_file_s=0.05, shutdown_s=2.0,
            healthcheck_interval_s=5.0, completed=True, interrupted=False,
            evidence_origin="synthetic", provenance_ref=f"synth:{i}",
        )
        for i in range(5)
    ]
    base_cal = cal.evaluate_calibration(samples, min_samples=5)
    pol = tp.build_derived_timing_policy_v2(
        policy_id="synth-future-policy-v2",
        supersedes_policy_id="synth-future-policy-v1",
        supersedes_policy_sha256="1" * 64,
        source_run_id="synth-fcal-001",
        source_csv_sha256="2" * 64,
        base_calibration_report=base_cal,
        observed_action_proxy_p95_s=0.35,
        configured_steady_state_healthcheck_s=15.0,
        configured_hc_provenance="synthetic:compose.yaml",
        policy_settle_floor_s=15.0,
        policy_obs_buffer_s=10.0,
        policy_delta_max_floor_s=2.0,
        policy_http_timeout_floor_s=15.0,
        numeric_consistency_tol_s=0.001,
        scheduling_tolerance_s=0.1,
        scheduling_tolerance_basis="synthetic test basis",
        scheduling_tolerance_benchmark_ref="synth-bench-001",
        scheduling_tolerance_benchmark_summary={"total_n": 10},
        evaluated_scheduling_candidates=[{"scheduling_tolerance_s": 0.1, "selected": True}],
        owner_selected=False,
        selection_utc="2026-12-31T00:00:00Z",
        selection_rationale="synthetic reusable binding test",
        rejected_alternatives=[{"candidate": "none", "reason": "synthetic"}],
        recalibration_triggers=["synthetic_trigger"],
        allow_synthetic_source=True,
    )
    pol_sha = hashlib.sha256(json.dumps(pol, sort_keys=True).encode("utf-8")).hexdigest()
    ctrl_timing = {
        "completed": True, "interrupted": False,
        "policy_schema_version": 2, "policy_id": "synth-future-policy-v2", "policy_sha256": pol_sha,
        "numeric_consistency_tol_s": 0.001, "scheduling_tolerance_s": 0.1,
        "t_act0_s": 100.0, "t_deadline_s": 140.0, "t_stop_start_s": 140.005,
        "actual_W_s": 40.005, "post_response_settle_s": 40.005, "scheduling_deviation_s": 0.005,
        "window_exceeded": False, "scheduling_oversleep_exceeded": False,
    }
    return pol, pol_sha, ctrl_timing


class RuntimeTreatmentSafetyAndExecutionTest(unittest.TestCase):
    def test_disabled_by_default_and_refuses_reserved_targets_and_c1(self) -> None:
        pol, freeze_sha, c2_timing = _load_real_frozen_v2_and_c2()
        branch = _treatment_branch()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cp, mp, rf = _write_fixtures(root)
            with self.assertRaises(rt.TreatmentRunError) as ctx:
                rt.run_live_treatment_branch(
                    run_id="d-test", pair_id="p-test", branch=branch,
                    control_run_id="open-webui-p05f-r3-c-002", control_storage_valid=True,
                    control_timing=c2_timing, baseline_pre_comparison=_baseline_ok(),
                    clone_d0_comparison=_clone_ok(), clone_root_ino=999001,
                    timing_policy_doc=pol, timing_policy_sha256=freeze_sha,
                    compose_file=root / "c.yaml", override_file=root / "o.yaml", env_file=root / ".env",
                    credentials_path=cp, mappings_path=mp, registry_path=rf, disk_path=root,
                    expected_baseline_secret_sha256=FAKE_SECRET_SHA256,
                )
            self.assertEqual(ctx.exception.code, "treatment_execution_disabled_or_unauthorized")

            for proj, vol, port in (
                ("ml1-open-webui", "ml1-open-webui_data", 8310),
                ("ml1-open-webui-p05f-c", "ml1-open-webui-p05f-c_data", 8311),
                ("ml1-open-webui-p05f-c2", "ml1-open-webui-p05f-c2_data", 8318),
                ("ml1-open-webui-p05f-fcal3", "ml1-open-webui-p05f-fcal3_data", 8315),
                ("ml1-open-webui-p05f-d-x", "ml1-open-webui-p05f-d-x_data", 9999),
            ):
                with self.assertRaises(rt.TreatmentRunError):
                    rt.refuse_forbidden_treatment_target(project_name=proj, volume_name=vol, port=port)

            errs_c1 = rt.verify_control_provenance_for_treatment(
                control_run_id="open-webui-p05f-r3-c-001", control_storage_valid=True,
                control_timing=c2_timing, timing_policy_doc=pol, timing_policy_sha256=freeze_sha,
            )
            self.assertIn("historical_descriptive_c1_refused_for_primary_treatment", errs_c1)

            errs_ino = rt.verify_baseline_and_clone_ready(
                baseline_pre_comparison=_baseline_ok(), clone_d0_comparison=_clone_ok(), clone_root_ino=142449,
            )
            self.assertIn("treatment_clone_root_ino_reused", errs_ino)

            for bad_m, bad_u in (
                ("DELETE", f"http://127.0.0.1:8312/api/v1/files/{FAKE_RETAINED_FID}"),
                ("DELETE", "http://127.0.0.1:8312/api/v1/files/"),
                ("DELETE", f"http://127.0.0.1:8312/api/v1/files/{FAKE_TARGET_FID}?force=1"),
                ("DELETE", f"http://localhost:8312/api/v1/files/{FAKE_TARGET_FID}"),
                ("DELETE", f"http://127.0.0.1:8318/api/v1/files/{FAKE_TARGET_FID}"),
                ("DELETE", f"http://127.0.0.1:9000/api/v1/files/{FAKE_TARGET_FID}"),
                ("PUT", f"http://127.0.0.1:8312/api/v1/files/{FAKE_TARGET_FID}"),
                ("PATCH", f"http://127.0.0.1:8312/api/v1/files/{FAKE_TARGET_FID}"),
            ):
                with self.assertRaises(rt.TreatmentRunError):
                    rt.validate_treatment_http_target(bad_m, bad_u, target_file_id=FAKE_TARGET_FID)

            for unsafe_fid in ("..", "a/b", "a\\b", "a?x", "a#y", "a b", " leading"):
                with self.assertRaises(rt.TreatmentRunError):
                    rt.validate_treatment_http_target("DELETE", f"http://127.0.0.1:8312/api/v1/files/{unsafe_fid}", target_file_id=unsafe_fid)

    def test_disk_floor_safety_checks_remain_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as sd:
            with self.assertRaises(rt.TreatmentRunError) as ctx:
                _run_default_sim(Path(td), pair_id="p-disk-low", run_id="d-disk-low", state_dir=Path(sd), disk_free_gib=(4.9,))
            self.assertEqual(ctx.exception.code, "below_hard_floor")

        with tempfile.TemporaryDirectory() as td2, tempfile.TemporaryDirectory() as sd2:
            res, op = _run_default_sim(Path(td2), pair_id="p-disk-drop", run_id="d-disk-drop", state_dir=Path(sd2), disk_free_gib=(12.0, 4.9))
            self.assertTrue(res["interrupted"])
            self.assertTrue(res["below_hard_floor_after_op"])
            self.assertEqual(res["rejection_reason"], "below_hard_floor_after_op")
            self.assertEqual(op.delete_calls, 1)

    def test_delete_classification_and_single_shot_outcomes_with_c2_pairing(self) -> None:
        pol, freeze_sha, c2_timing = _load_real_frozen_v2_and_c2()
        cases = [
            ("accepted_200", "ok_200", 0.25, "accepted", False, True, "valid_comparable", "completed_accepted"),
            ("rejected_404", "http_404", 0.15, "rejected", False, False, "delete_rejected_no_valid_treatment", "completed_rejected"),
            ("rejected_401", "http_401", 0.15, "rejected", False, False, "delete_rejected_no_valid_treatment", "completed_rejected"),
            ("ambiguous_400", "http_400", 0.25, "partial_ambiguous", True, False, "inconclusive_delete_outcome", "unresolved_ambiguous"),
            ("uncertain_500", "http_500", 0.25, "uncertain", True, False, "inconclusive_delete_outcome", "unresolved_ambiguous"),
            ("uncertain_timeout", "timeout", 0.25, "uncertain", True, False, "inconclusive_delete_outcome", "unresolved_ambiguous"),
            ("uncertain_bad_200", "bad_200_payload", 0.25, "uncertain", True, False, "inconclusive_delete_outcome", "unresolved_ambiguous"),
            ("timing_unmatched_25_05s", "ok_200", 25.05, "accepted", False, False, "valid_timing_unmatched", "completed_accepted"),
        ]
        for label, d_mode, d_lat, exp_out, exp_recon, exp_stat_el, exp_overall, exp_lstate in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as sd:
                stages: list[str] = []
                res, opener = _run_default_sim(
                    Path(td), pair_id=f"pair-{label}", run_id=f"d-{label}", state_dir=Path(sd),
                    delete_mode=d_mode, delete_latency_s=d_lat,
                    on_stage_record=lambda nm, _snap: stages.append(nm),
                )
                self.assertTrue(res["completed"], res)
                self.assertEqual(opener.delete_calls, 1)
                self.assertEqual(res["delete_requests_sent"], 1)
                self.assertEqual(res["retries_attempted"], 0)
                self.assertEqual(res["delete_outcome"], exp_out)
                self.assertIs(res["reconciliation_required"], exp_recon)
                self.assertTrue(res["attempt_ledger_recorded"])
                self.assertEqual(res["attempt_ledger_state"], exp_lstate)
                self.assertEqual(res["control_binding_mode"], "published_r3_c2")
                self.assertIn("delete_intent_recorded", stages)
                self.assertIn("post_delete_response", stages)
                self.assertIn("final", stages)
                self.assertNotIn(FAKE_SECRET, json.dumps(res))
                self.assertNotIn(FAKE_JWT, json.dumps(res))
                self.assertNotIn(FAKE_OWNER_AUTH, json.dumps(res))

                t0_s, c2_s, d1_s, reg, smeta = _synth_pair_bundles(label)
                eb = _make_synth_binding(pair_id=f"pair-{label}", treatment_exec_run_id=f"d-{label}", tag=label, reg=reg, smeta=smeta)
                pipe = rt.evaluate_and_report_treatment_pair(
                    pair_id=f"pair-{label}",
                    t0_bundle=t0_s, control_bundle=c2_s, d1_bundle=d1_s,
                    expected_registry=reg, control_timing=c2_timing, treatment_exec_result=res,
                    timing_policy_doc=pol, timing_policy_sha256=freeze_sha,
                    evidence_binding=eb, attempt_state_dir=Path(sd),
                    t0_qualified=True, source_immutability_ok=True, clones_verified=True,
                    statistical_unit_meta=smeta, allow_synthetic=True,
                )
                self.assertFalse(pipe["writes_survival_csv"])
                self.assertTrue(pipe["storage_control_gate"]["control_valid"])
                self.assertTrue(pipe["evidence_binding_valid"], pipe["evidence_binding_errors"])
                self.assertTrue(pipe["execution_record_valid"], pipe["execution_record_errors"])
                self.assertEqual(pipe["control_provenance_errors"], [])
                self.assertTrue(pipe["evaluation_record_valid"], pipe["evaluation_record_errors"])
                self.assertEqual(pipe["evaluation"]["overall_status"], exp_overall)
                self.assertIs(pipe["evaluation"]["statistically_eligible"], exp_stat_el)
                self.assertTrue(pipe["evaluation"]["synthetic_only"])
                self.assertEqual(pipe["reporting_summary"]["independent_run_units_accepted"], 1)

    def test_interrupted_wrong_owner_incomplete_and_contaminated_paths(self) -> None:
        pol, freeze_sha, c2_timing = _load_real_frozen_v2_and_c2()
        with tempfile.TemporaryDirectory() as td1, tempfile.TemporaryDirectory() as sd1:
            r_own, op_wrong = _run_default_sim(
                Path(td1), pair_id="p-own", run_id="d-own", state_dir=Path(sd1),
                owner_uid="someone-else", clone_root_ino=999201,
            )
            self.assertFalse(r_own["completed"])
            self.assertEqual(r_own["rejection_reason"], "target_ownership_check_failed")
            self.assertEqual(op_wrong.delete_calls, 0)
            self.assertEqual(r_own["attempt_ledger_state"], "interrupted_pre_delete")

        with tempfile.TemporaryDirectory() as td2, tempfile.TemporaryDirectory() as sd2:
            r_oom, op_oom = _run_default_sim(
                Path(td2), pair_id="p-oom", run_id="d-oom", state_dir=Path(sd2),
                oom=True, clone_root_ino=999202,
            )
            self.assertTrue(r_oom["interrupted"])
            self.assertEqual(r_oom["rejection_reason"], "post_stop_oom_killed")
            self.assertEqual(op_oom.delete_calls, 1)
            self.assertEqual(r_oom["delete_outcome"], "accepted")
            self.assertTrue(r_oom["reconciliation_required"])
            self.assertEqual(r_oom["attempt_ledger_state"], "interrupted_post_delete")

        with tempfile.TemporaryDirectory() as td3, tempfile.TemporaryDirectory() as sd3:
            r_up, op_up = _run_default_sim(
                Path(td3), pair_id="p-up", run_id="d-up", state_dir=Path(sd3),
                fail_up=True, clone_root_ino=999203,
            )
            self.assertTrue(r_up["interrupted"])
            self.assertEqual(op_up.delete_calls, 0)
            self.assertEqual(r_up["attempt_ledger_state"], "interrupted_pre_delete")

        with tempfile.TemporaryDirectory() as td4, tempfile.TemporaryDirectory() as sd4:
            r_ok, _ = _run_default_sim(
                Path(td4), pair_id="p-eval", run_id="d-eval", state_dir=Path(sd4),
                clone_root_ino=999204,
            )
            t0_s, c2_s, d1_inc, reg, _ = _synth_pair_bundles("ic")
            d1_inc["summary"]["coverage_complete_in_scope"] = False
            d1_inc["summary"]["snapshot_identity_basis"] = "unavailable"
            d1_inc["summary"]["exit_code"] = 4
            d1_inc["summary"].pop("snapshot_id", None)
            eb_ic = _make_synth_binding(pair_id="p-eval", treatment_exec_run_id="d-eval", tag="ic", reg=reg)
            p_inc = rt.evaluate_and_report_treatment_pair(
                pair_id="p-eval", t0_bundle=t0_s, control_bundle=c2_s, d1_bundle=d1_inc,
                expected_registry=reg, control_timing=c2_timing, treatment_exec_result=r_ok,
                timing_policy_doc=pol, timing_policy_sha256=freeze_sha,
                evidence_binding=eb_ic, attempt_state_dir=Path(sd4),
                t0_qualified=True, source_immutability_ok=True, clones_verified=True,
                allow_synthetic=True,
            )
            self.assertEqual(p_inc["evaluation"]["overall_status"], "partially_inconclusive")
            self.assertFalse(p_inc["evaluation"]["statistically_eligible"])

            d1_inc_neg = sf.make_synth_scan_bundle("d1-inc-neg", incomplete_stores=("vector_db",))
            eb_neg = _make_synth_binding(pair_id="p-eval", treatment_exec_run_id="d-eval", tag="ic", reg=reg, treatment_scan_run_id="d1-inc-neg")
            p_inc_neg = rt.evaluate_and_report_treatment_pair(
                pair_id="p-eval", t0_bundle=t0_s, control_bundle=c2_s, d1_bundle=d1_inc_neg,
                expected_registry=reg, control_timing=c2_timing, treatment_exec_result=r_ok,
                timing_policy_doc=pol, timing_policy_sha256=freeze_sha,
                evidence_binding=eb_neg, attempt_state_dir=Path(sd4),
                t0_qualified=True, source_immutability_ok=True, clones_verified=True,
                allow_synthetic=True,
            )
            self.assertEqual(p_inc_neg["evaluation"]["overall_status"], "invalidated_pair")
            self.assertIn("negative_control_inconclusive", p_inc_neg["evaluation"]["pair_invalidation_reasons"])

            d1_contam = sf.make_synth_scan_bundle("d1-contam", neg_contaminated_store="webui_db")
            eb_ct = _make_synth_binding(pair_id="p-eval", treatment_exec_run_id="d-eval", tag="ic", reg=reg, treatment_scan_run_id="d1-contam")
            p_contam = rt.evaluate_and_report_treatment_pair(
                pair_id="p-eval", t0_bundle=t0_s, control_bundle=c2_s, d1_bundle=d1_contam,
                expected_registry=reg, control_timing=c2_timing, treatment_exec_result=r_ok,
                timing_policy_doc=pol, timing_policy_sha256=freeze_sha,
                evidence_binding=eb_ct, attempt_state_dir=Path(sd4),
                t0_qualified=True, source_immutability_ok=True, clones_verified=True,
                allow_synthetic=True,
            )
            self.assertEqual(p_contam["evaluation"]["overall_status"], "contaminated")
            self.assertFalse(p_contam["evaluation"]["statistically_eligible"])

            with self.assertRaises(rt.TreatmentRunError) as ctx_s:
                rt.evaluate_and_report_treatment_pair(
                    pair_id="p-eval", t0_bundle=t0_s, control_bundle=c2_s, d1_bundle=d1_contam,
                    expected_registry=reg, control_timing=c2_timing, treatment_exec_result=r_ok,
                    timing_policy_doc=pol, timing_policy_sha256=freeze_sha,
                    evidence_binding=eb_ct, allow_synthetic=False,
                )
            self.assertEqual(ctx_s.exception.code, "synthetic_bundle_refused")


class ExecutionRecordConsistencyTest(unittest.TestCase):
    """Correction 1 regressions: contradictory/incomplete execution records never reach attribution."""

    def test_all_contradictory_execution_mutations_fail_closed(self) -> None:
        pol, freeze_sha, c2_timing = _load_real_frozen_v2_and_c2()
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as sd:
            base_res, _ = _run_default_sim(Path(td), pair_id="pair-c1", run_id="d-c1", state_dir=Path(sd))
        t0_s, c2_s, d1_s, reg, smeta = _synth_pair_bundles("c1")
        eb = _make_synth_binding(pair_id="pair-c1", treatment_exec_run_id="d-c1", tag="c1", reg=reg, smeta=smeta)

        mutations: list[tuple[str, Any, str]] = [
            ("pair_id_mismatch", lambda d: d.update({"pair_id": "different-pair"}), "exec_pair_id_mismatch"),
            ("control_run_id_c1", lambda d: d.update({"control_run_id": "open-webui-p05f-r3-c-001"}), "exec_control_run_id_mismatch"),
            ("delete_not_attempted_zero", lambda d: d.update({"delete_attempted": False, "delete_requests_sent": 0}), "exec_delete_not_attempted"),
            ("reconciliation_required_true", lambda d: d.update({"reconciliation_required": True}), "exec_reconciliation_required_contradicts_definitive_outcome"),
            ("incomplete_and_interrupted", lambda d: d.update({"completed": False, "interrupted": True}), "exec_not_completed"),
            ("retries_attempted_one", lambda d: d.update({"retries_attempted": 1}), "exec_retries_attempted_nonzero"),
            ("delete_requests_sent_two", lambda d: d.update({"delete_requests_sent": 2}), "exec_delete_requests_sent_not_one"),
            ("accepted_with_http_500", lambda d: d.update({"delete_http_status": 500}), "exec_accepted_outcome_contradicts_http_status_or_detail"),
            ("delete_outcome_not_submitted", lambda d: d.update({"delete_outcome": "not_submitted"}), "exec_delete_outcome_invalid_for_submitted_treatment"),
            ("wrong_target_canary_id", lambda d: d.update({"target_canary_id": "cc518034-wrong"}), "exec_target_canary_id_mismatch"),
            ("run_id_reuses_control", lambda d: d.update({"run_id": "open-webui-p05f-r3-c-002"}), "exec_run_id_mismatch"),
            ("policy_sha256_mismatch", lambda d: d.update({"policy_sha256": "0" * 64}), "exec_policy_sha256_mismatch"),
            ("ownership_unverified", lambda d: d.update({"target_ownership_verified_before_delete": False}), "exec_safety_check_failed:target_ownership_verified_before_delete"),
            ("post_stop_oom_true", lambda d: d.update({"oom_killed": True}), "exec_oom_killed_not_false"),
            ("hard_floor_breached", lambda d: d.update({"below_hard_floor_after_op": True}), "exec_below_hard_floor_after_op"),
            ("attempt_ledger_missing", lambda d: d.update({"attempt_ledger_recorded": False}), "exec_attempt_ledger_not_recorded"),
            ("attempt_key_wrong", lambda d: d.update({"attempt_key": "pair-wrong-0000000000000000"}), "exec_attempt_key_mismatch"),
            ("attempt_ledger_state_wrong", lambda d: d.update({"attempt_ledger_state": "intent_recorded"}), "exec_attempt_ledger_state_mismatch"),
            ("timing_actual_w_tampered", lambda d: d["timing"].update({"actual_W_s": 3.0}), "exec_timing:treatment_actual_w_inconsistent_with_timestamps"),
        ]
        for name, mutator, expected_err in mutations:
            with self.subTest(mutation=name):
                mut = copy.deepcopy(base_res)
                mutator(mut)
                pipe = rt.evaluate_and_report_treatment_pair(
                    pair_id="pair-c1",
                    t0_bundle=t0_s, control_bundle=c2_s, d1_bundle=d1_s,
                    expected_registry=reg, control_timing=c2_timing, treatment_exec_result=mut,
                    timing_policy_doc=pol, timing_policy_sha256=freeze_sha,
                    evidence_binding=eb,
                    t0_qualified=True, source_immutability_ok=True, clones_verified=True,
                    statistical_unit_meta=smeta, allow_synthetic=True,
                )
                self.assertFalse(pipe["execution_record_valid"], name)
                self.assertIn(expected_err, pipe["execution_record_errors"], name)
                ev_rec = pipe["evaluation"]
                self.assertFalse(ev_rec["evidence_valid"], name)
                self.assertFalse(ev_rec["pair_valid_for_attribution"], name)
                self.assertFalse(ev_rec["statistically_eligible"], name)
                self.assertEqual(ev_rec["overall_status"], "invalidated_pair", name)
                for hval in ev_rec["hypotheses"].values():
                    self.assertEqual(hval["outcome"], "inconclusive", name)
                self.assertTrue(pipe["evaluation_record_valid"], pipe["evaluation_record_errors"])
                agg = pipe["reporting_summary"]
                self.assertEqual(agg["status_counts"], {"invalidated_pair": 1})
                self.assertEqual(agg["binary_summaries"]["H1_logical_db_removal"]["n"], 0)
                self.assertEqual(agg["binary_summaries"]["H2_upload_removal"]["n"], 0)

    def test_reporting_rejects_bypass_with_contradictory_flags(self) -> None:
        pol, freeze_sha, c2_timing = _load_real_frozen_v2_and_c2()
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as sd:
            base_res, _ = _run_default_sim(Path(td), pair_id="pair-rep", run_id="d-rep", state_dir=Path(sd))
        t0_s, c2_s, d1_s, reg, smeta = _synth_pair_bundles("rep")
        eb = _make_synth_binding(pair_id="pair-rep", treatment_exec_run_id="d-rep", tag="rep", reg=reg, smeta=smeta)
        ok_pipe = rt.evaluate_and_report_treatment_pair(
            pair_id="pair-rep", t0_bundle=t0_s, control_bundle=c2_s, d1_bundle=d1_s,
            expected_registry=reg, control_timing=c2_timing, treatment_exec_result=base_res,
            timing_policy_doc=pol, timing_policy_sha256=freeze_sha,
            evidence_binding=eb,
            t0_qualified=True, source_immutability_ok=True, clones_verified=True,
            statistical_unit_meta=smeta, allow_synthetic=True,
        )
        self.assertEqual(ok_pipe["evaluation"]["overall_status"], "valid_comparable")

        for label, mutator, exp_err in (
            ("recon_true_on_valid", lambda d: d.update({"reconciliation_required": True}), "reconciliation_required_contradicts_eligibility"),
            ("exec_invalid_on_valid", lambda d: d.update({"execution_record_valid": False}), "execution_record_invalid_contradicts_eligibility"),
            ("exec_errors_with_valid_true", lambda d: d.update({"execution_record_errors": ["oops"]}), "execution_record_errors_contradict_valid_flag"),
            ("binding_invalid_on_valid", lambda d: d.update({"evidence_binding_valid": False}), "evidence_binding_invalid_contradicts_eligibility"),
            ("binding_errors_with_valid_true", lambda d: d.update({"evidence_binding_errors": ["mismatch"]}), "evidence_binding_errors_contradict_valid_flag"),
            ("missing_binding_valid_flag", lambda d: d.pop("evidence_binding_valid"), "evidence_binding_summary_without_valid_flag"),
            ("binding_summary_run_id_swapped", lambda d: d["statistical_unit"]["run_ids"].update({"d1": "d1-unrelated"}), "evidence_binding_summary_run_id_mismatch:treatment_scan_run_id"),
            ("missing_v2_policy_id", lambda d: d["timing"].update({"policy_id": ""}), "timing_matched_missing_policy_id"),
        ):
            with self.subTest(bypass=label):
                tampered = copy.deepcopy(ok_pipe["evaluation"])
                mutator(tampered)
                ok, errs = ev.validate_evaluation_record(tampered)
                self.assertFalse(ok)
                self.assertIn(exp_err, errs)
                agg = rep.aggregate_evaluations([tampered])
                self.assertEqual(agg["independent_run_units_accepted"], 0)
                self.assertEqual(agg["status"], "all_inputs_rejected")
                self.assertEqual(agg["rejected_inputs"][0]["reason"], "contradictory_evaluation_record")

        # Duplicate treatment_execution_run_id across two renamed pairs rejected as pseudoreplication!
        other_ev = copy.deepcopy(ok_pipe["evaluation"])
        other_ev["pair_id"] = "pair-rep-2"
        other_ev["statistical_unit"]["pair_id"] = "pair-rep-2"
        other_ev["statistical_unit"]["replicate_id"] = "r2"
        other_ev["statistical_unit"]["evidence_bundle_id"] = "b-rep-2"
        other_ev["statistical_unit"]["baseline_seed_id"] = "s2"
        other_ev["statistical_unit"]["run_ids"] = {"t0": "t0-2", "c1": "c2-2", "d1": "d1-2"}
        other_ev["statistical_unit"]["observation_ids"] = {"t0": "obs-t0-2", "c1": "obs-c2-2", "d1": "obs-d1-2"}
        other_ev["statistical_unit"]["branch_instance_ids"] = {"t0": "inst-t0-2", "c1": "inst-c2-2", "d1": "inst-d1-2"}
        other_ev["evidence_binding_summary"]["pair_id"] = "pair-rep-2"
        other_ev["evidence_binding_summary"]["t0_scan_run_id"] = "t0-2"
        other_ev["evidence_binding_summary"]["control_scan_run_id"] = "c2-2"
        other_ev["evidence_binding_summary"]["treatment_scan_run_id"] = "d1-2"
        other_ev["evidence_binding_summary"]["expected_replicate_id"] = "r2"
        other_ev["evidence_binding_summary"]["expected_evidence_bundle_id"] = "b-rep-2"
        agg_dup = rep.aggregate_evaluations([ok_pipe["evaluation"], other_ev])
        self.assertEqual(agg_dup["independent_run_units_accepted"], 1)
        self.assertEqual(agg_dup["rejected_inputs"][0]["reason"], "reused_treatment_execution_run_id_pseudoreplication")


class ExperimentEvidenceBindingTest(unittest.TestCase):
    """v3 regressions: exact Cases A–E (incl. H1 reversal), swaps, manifests, ledger, and distinct IDs."""

    def test_cases_a_through_e_and_h1_reversal_fail_closed(self) -> None:
        pol, freeze_sha, c2_timing = _load_real_frozen_v2_and_c2()
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as sd:
            state_dir = Path(sd)
            base_res, _ = _run_default_sim(Path(td), pair_id="pair-rep", run_id="d-rep", state_dir=state_dir)
            t0_s, c2_s, d1_s, reg, smeta = _synth_pair_bundles("rep")
            _, c_other, d_other, _, _ = _synth_pair_bundles("other")
            eb = _make_synth_binding(pair_id="pair-rep", treatment_exec_run_id="d-rep", tag="rep", reg=reg, smeta=smeta)

            # Legitimate matched pair qualifies cleanly: H1 supported (k=1, n=1).
            ok_p = rt.evaluate_and_report_treatment_pair(
                pair_id="pair-rep", t0_bundle=t0_s, control_bundle=c2_s, d1_bundle=d1_s,
                expected_registry=reg, control_timing=c2_timing, treatment_exec_result=base_res,
                timing_policy_doc=pol, timing_policy_sha256=freeze_sha,
                evidence_binding=eb, attempt_state_dir=state_dir,
                t0_qualified=True, source_immutability_ok=True, clones_verified=True,
                statistical_unit_meta=smeta, allow_synthetic=True,
            )
            self.assertEqual(ok_p["evaluation"]["overall_status"], "valid_comparable")
            self.assertTrue(ok_p["evaluation"]["statistically_eligible"])
            self.assertEqual(ok_p["evaluation"]["hypotheses"]["H1_logical_db_removal"]["outcome"], "supported")
            self.assertEqual(ok_p["reporting_summary"]["binary_summaries"]["H1_logical_db_removal"]["k"], 1)
            self.assertEqual(ok_p["reporting_summary"]["binary_summaries"]["H1_logical_db_removal"]["n"], 1)

            # Missing evidence_binding refused unconditionally.
            with self.assertRaises(rt.TreatmentRunError) as ctx_m:
                rt.evaluate_and_report_treatment_pair(
                    pair_id="pair-rep", t0_bundle=t0_s, control_bundle=c2_s, d1_bundle=d1_s,
                    expected_registry=reg, control_timing=c2_timing, treatment_exec_result=base_res,
                    timing_policy_doc=pol, timing_policy_sha256=freeze_sha,
                    t0_qualified=True, source_immutability_ok=True, clones_verified=True,
                    statistical_unit_meta=smeta, allow_synthetic=True,
                )
            self.assertEqual(ctx_m.exception.code, "evidence_binding_missing")

            res_a = copy.deepcopy(base_res)
            res_a["run_id"] = "different-treatment"

            bad_cases = [
                ("A_exec_run_id_different", res_a, t0_s, c2_s, d1_s, "binding_exec_run_id_mismatch"),
                ("B_control_bundle_other", base_res, t0_s, c_other, d1_s, "bundle_scan_run_id_mismatch:control"),
                ("C_treatment_bundle_other", base_res, t0_s, c2_s, d_other, "bundle_scan_run_id_mismatch:treatment"),
                ("D_control_bundle_named_c1", base_res, t0_s, sf.make_synth_scan_bundle("open-webui-p05f-r3-c-001"), d1_s, "bundle_is_historical_c1:control"),
                ("E_treatment_d1_unrelated_H1_reversal", base_res, t0_s, c2_s, sf.make_synth_scan_bundle("d1-unrelated"), "bundle_scan_run_id_mismatch:treatment"),
                ("swap_control_and_treatment", base_res, t0_s, d1_s, c2_s, "swapped_evidence_bundle:control_got_treatment"),
            ]
            for name, r_arg, t0_a, c_a, d1_a, exp_err in bad_cases:
                with self.subTest(case=name):
                    p = rt.evaluate_and_report_treatment_pair(
                        pair_id="pair-rep", t0_bundle=t0_a, control_bundle=c_a, d1_bundle=d1_a,
                        expected_registry=reg, control_timing=c2_timing, treatment_exec_result=r_arg,
                        timing_policy_doc=pol, timing_policy_sha256=freeze_sha,
                        evidence_binding=eb, attempt_state_dir=state_dir,
                        t0_qualified=True, source_immutability_ok=True, clones_verified=True,
                        statistical_unit_meta=smeta, allow_synthetic=True,
                    )
                    self.assertFalse(p["evidence_binding_valid"], name)
                    self.assertIn(exp_err, p["evidence_binding_errors"], name)
                    ev_r = p["evaluation"]
                    self.assertEqual(ev_r["overall_status"], "invalidated_pair", name)
                    self.assertFalse(ev_r["statistically_eligible"], name)
                    self.assertFalse(ev_r["pair_valid_for_attribution"], name)
                    self.assertIn(ev_r["hypotheses"]["H1_logical_db_removal"]["outcome"], ("inconclusive", "invalid_control"), name)
                    self.assertTrue(p["evaluation_record_valid"], p["evaluation_record_errors"])
                    h1_b = p["reporting_summary"]["binary_summaries"]["H1_logical_db_removal"]
                    self.assertEqual((h1_b["k"], h1_b["n"]), (0, 0), name)

            # Verify Case E cannot contaminate an otherwise valid pair's conclusions in aggregation!
            d1_unrel = sf.make_synth_scan_bundle("d1-unrelated")
            p_e = rt.evaluate_and_report_treatment_pair(
                pair_id="pair-rep", t0_bundle=t0_s, control_bundle=c2_s, d1_bundle=d1_unrel,
                expected_registry=reg, control_timing=c2_timing, treatment_exec_result=base_res,
                timing_policy_doc=pol, timing_policy_sha256=freeze_sha,
                evidence_binding=eb, attempt_state_dir=state_dir,
                t0_qualified=True, source_immutability_ok=True, clones_verified=True,
                statistical_unit_meta=smeta, allow_synthetic=True,
            )
            # Separate legitimate pair 2 (distinct IDs).
            with tempfile.TemporaryDirectory() as td2, tempfile.TemporaryDirectory() as sd2:
                br2 = _treatment_branch("ml1-open-webui-p05f-d-legit2", "ml1-open-webui-p05f-d-legit2_data", 8320)
                r2, _ = _run_default_sim(Path(td2), pair_id="pair-legit-2", run_id="d-legit-2", state_dir=Path(sd2), branch=br2, clone_root_ino=999302)
            t0_2, c2_2, d1_2, reg_2, sm_2 = _synth_pair_bundles("legit2")
            sm_2["replicate_id"] = "r2"
            sm_2["baseline_seed_id"] = "s2"
            eb_2 = _make_synth_binding(pair_id="pair-legit-2", treatment_exec_run_id="d-legit-2", tag="legit2", reg=reg_2, smeta=sm_2)
            p_2 = rt.evaluate_and_report_treatment_pair(
                pair_id="pair-legit-2", t0_bundle=t0_2, control_bundle=c2_2, d1_bundle=d1_2,
                expected_registry=reg_2, control_timing=c2_timing, treatment_exec_result=r2,
                timing_policy_doc=pol, timing_policy_sha256=freeze_sha,
                evidence_binding=eb_2,
                t0_qualified=True, source_immutability_ok=True, clones_verified=True,
                statistical_unit_meta=sm_2, allow_synthetic=True,
            )
            mixed_agg = rep.aggregate_evaluations([p_2["evaluation"], p_e["evaluation"]])
            self.assertEqual(mixed_agg["binary_summaries"]["H1_logical_db_removal"]["k"], 1)
            self.assertEqual(mixed_agg["binary_summaries"]["H1_logical_db_removal"]["n"], 1)
            self.assertEqual(mixed_agg["status_counts"]["valid_comparable"], 1)
            self.assertEqual(mixed_agg["status_counts"]["invalidated_pair"], 1)

    def test_distinct_exec_and_scan_ids_manifests_registry_and_measured_requirements(self) -> None:
        pol, freeze_sha, c2_timing = _load_real_frozen_v2_and_c2()
        # Published R1/C2 loader returns exact published pins & None for private-only fields!
        refs = rt.load_published_r3_baseline_and_c2_refs(REPO_ROOT)
        self.assertEqual(refs["t0_scan_run_id"], "open-webui-p05f-r1-t0")
        self.assertEqual(refs["t0_archive_sha256"], "4c60a54815a5dd1c474f7ae6876e054432b001d72f0a03487f7011654d397cf5")
        self.assertEqual(refs["c2_execution_run_id"], "open-webui-p05f-r3-c-002")
        self.assertEqual(refs["c2_manifest_sha256"], "70702d1cc6b432f9a4aea4b60b08af27c85554098c7f9c89a367ad3ba26ed481")
        self.assertIsNone(refs["c2_scan_run_id"])
        self.assertIsNone(refs["c2_scan_manifest_sha256"])

        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as sd:
            state_dir = Path(sd)
            base_res, _ = _run_default_sim(Path(td), pair_id="pair-dist", run_id="d-exec-001", state_dir=state_dir)
            t0_s = sf.make_synth_scan_bundle("open-webui-p05f-r1-t0")
            c2_s = sf.make_synth_scan_bundle("open-webui-p05f-r3-c-002-scan")
            d1_s = sf.make_synth_scan_bundle(
                "d-exec-001-scan", target_uploads_status="not_observed", target_uploads_phys=0,
                target_db_logical=0, target_db_raw=2, target_chroma_meta=1,
                target_chroma_fts_content=1, target_chroma_queue=1, target_chroma_raw=3, file_count=4,
            )
            t0_s["scan_manifest_sha256"] = "1" * 64
            c2_s["scan_manifest_sha256"] = "2" * 64
            d1_s["scan_manifest_sha256"] = "3" * 64
            t0_s["measured_provenance"] = {"manifest_sha256": "4" * 64}
            c2_s["measured_provenance"] = {"manifest_sha256": "5" * 64}
            reg = {"canaries": [dict(c) for c in sf.SYNTH_CANARY_META]}
            smeta = {
                "replicate_id": "rep-dist-1", "baseline_seed_id": "seed-dist", "evidence_bundle_id": "eb-dist-1",
                "app_id": "open-webui", "app_version": "0.13.5",
                "deletion_path_id": "standalone-file-delete", "condition_id": "r3-v21",
            }
            eb = _make_synth_binding(
                pair_id="pair-dist", treatment_exec_run_id="d-exec-001", tag="dist", reg=reg, smeta=smeta,
                t0_scan_run_id="open-webui-p05f-r1-t0",
                control_scan_run_id="open-webui-p05f-r3-c-002-scan",
                treatment_scan_run_id="d-exec-001-scan",
                t0_manifest_sha256="1" * 64,
                control_manifest_sha256="2" * 64,
                treatment_manifest_sha256="3" * 64,
                t0_parent_manifest_sha256="4" * 64,
                control_parent_manifest_sha256="5" * 64,
            )
            p_ok = rt.evaluate_and_report_treatment_pair(
                pair_id="pair-dist", t0_bundle=t0_s, control_bundle=c2_s, d1_bundle=d1_s,
                expected_registry=reg, control_timing=c2_timing, treatment_exec_result=base_res,
                timing_policy_doc=pol, timing_policy_sha256=freeze_sha,
                evidence_binding=eb, attempt_state_dir=state_dir,
                t0_qualified=True, source_immutability_ok=True, clones_verified=True,
                statistical_unit_meta=smeta, allow_synthetic=True,
            )
            self.assertEqual(p_ok["evaluation"]["overall_status"], "valid_comparable")
            self.assertTrue(p_ok["evaluation"]["statistically_eligible"])

            # Wrong manifest hash, wrong registry hash, wrong unit metadata, tampered ledger all fail closed!
            d1_bad_man = copy.deepcopy(d1_s)
            d1_bad_man["scan_manifest_sha256"] = "9" * 64
            p_man = rt.evaluate_and_report_treatment_pair(
                pair_id="pair-dist", t0_bundle=t0_s, control_bundle=c2_s, d1_bundle=d1_bad_man,
                expected_registry=reg, control_timing=c2_timing, treatment_exec_result=base_res,
                timing_policy_doc=pol, timing_policy_sha256=freeze_sha,
                evidence_binding=eb, attempt_state_dir=state_dir,
                t0_qualified=True, source_immutability_ok=True, clones_verified=True,
                statistical_unit_meta=smeta, allow_synthetic=True,
            )
            self.assertIn("bundle_scan_manifest_sha256_mismatch:treatment", p_man["evidence_binding_errors"])
            self.assertEqual(p_man["evaluation"]["overall_status"], "invalidated_pair")

            eb_bad_reg = copy.deepcopy(eb)
            eb_bad_reg = rt.ExperimentEvidenceBinding(**{**eb_bad_reg.__dict__, "expected_registry_sha256": "8" * 64})
            p_reg = rt.evaluate_and_report_treatment_pair(
                pair_id="pair-dist", t0_bundle=t0_s, control_bundle=c2_s, d1_bundle=d1_s,
                expected_registry=reg, control_timing=c2_timing, treatment_exec_result=base_res,
                timing_policy_doc=pol, timing_policy_sha256=freeze_sha,
                evidence_binding=eb_bad_reg, attempt_state_dir=state_dir,
                t0_qualified=True, source_immutability_ok=True, clones_verified=True,
                statistical_unit_meta=smeta, allow_synthetic=True,
            )
            self.assertIn("binding_registry_sha256_mismatch", p_reg["evidence_binding_errors"])

            sm_bad = dict(smeta, replicate_id="wrong-rep")
            p_sm = rt.evaluate_and_report_treatment_pair(
                pair_id="pair-dist", t0_bundle=t0_s, control_bundle=c2_s, d1_bundle=d1_s,
                expected_registry=reg, control_timing=c2_timing, treatment_exec_result=base_res,
                timing_policy_doc=pol, timing_policy_sha256=freeze_sha,
                evidence_binding=eb, attempt_state_dir=state_dir,
                t0_qualified=True, source_immutability_ok=True, clones_verified=True,
                statistical_unit_meta=sm_bad, allow_synthetic=True,
            )
            self.assertIn("statistical_unit_mismatch:replicate_id", p_sm["evidence_binding_errors"])

            # Tamper durable ledger on disk -> caught when attempt_state_dir supplied!
            store = rt.TreatmentAttemptStore(state_dir)
            _, _, pair_json = store._pair_paths("pair-dist")
            ld = json.loads(pair_json.read_text(encoding="utf-8"))
            ld["delete_http_status"] = 500
            pair_json.write_text(json.dumps(ld), encoding="utf-8")
            os.chmod(pair_json, 0o600)
            p_led = rt.evaluate_and_report_treatment_pair(
                pair_id="pair-dist", t0_bundle=t0_s, control_bundle=c2_s, d1_bundle=d1_s,
                expected_registry=reg, control_timing=c2_timing, treatment_exec_result=base_res,
                timing_policy_doc=pol, timing_policy_sha256=freeze_sha,
                evidence_binding=eb, attempt_state_dir=state_dir,
                t0_qualified=True, source_immutability_ok=True, clones_verified=True,
                statistical_unit_meta=smeta, allow_synthetic=True,
            )
            self.assertIn("attempt_ledger_mismatch:delete_http_status", p_led["evidence_binding_errors"])
            self.assertEqual(p_led["evaluation"]["overall_status"], "invalidated_pair")

            # Measured mode refuses require_measured_fields=False!
            m_t0 = copy.deepcopy(t0_s); m_t0.update({"evidence_origin": "measured", "synthetic_only": False, "not_experimental_results": False})
            m_c2 = copy.deepcopy(c2_s); m_c2.update({"evidence_origin": "measured", "synthetic_only": False, "not_experimental_results": False})
            m_d1 = copy.deepcopy(d1_s); m_d1.update({"evidence_origin": "measured", "synthetic_only": False, "not_experimental_results": False})
            with self.assertRaises(rt.TreatmentRunError) as ctx_meas:
                rt.evaluate_and_report_treatment_pair(
                    pair_id="pair-dist", t0_bundle=m_t0, control_bundle=m_c2, d1_bundle=m_d1,
                    expected_registry=reg, control_timing=c2_timing, treatment_exec_result=base_res,
                    timing_policy_doc=pol, timing_policy_sha256=freeze_sha,
                    evidence_binding=eb, allow_synthetic=False,
                )
            self.assertEqual(ctx_meas.exception.code, "measured_binding_requirements_disabled")


class ControlProvenanceBindingTest(unittest.TestCase):
    """Correction 2 regressions: bound published C2 provenance + derived timing coherence."""

    def test_published_c2_loader_and_rejection_of_arbitrary_or_tampered_control(self) -> None:
        pol, freeze_sha, c2_timing = _load_real_frozen_v2_and_c2()
        binding = rt.load_published_r3_c2_binding(REPO_ROOT)
        self.assertEqual(binding.control_run_id, "open-webui-p05f-r3-c-002")
        self.assertEqual(binding.timing_policy_sha256, freeze_sha)
        self.assertEqual(binding.binding_mode, "published_r3_c2")

        self.assertEqual(
            rt.verify_control_provenance_for_treatment(
                control_run_id="open-webui-p05f-r3-c-002",
                control_storage_valid=True,
                control_timing=c2_timing,
                timing_policy_doc=pol,
                timing_policy_sha256=freeze_sha,
            ),
            [],
        )

        errs_arb = rt.verify_control_provenance_for_treatment(
            control_run_id="arbitrary-unverified-control-999",
            control_storage_valid=True,
            control_timing=c2_timing,
            timing_policy_doc=pol,
            timing_policy_sha256=freeze_sha,
        )
        self.assertIn("control_run_id_does_not_match_bound_control", errs_arb)

        tampered = copy.deepcopy(c2_timing)
        tampered["actual_W_s"] = 3.0
        errs_w = rt.verify_control_provenance_for_treatment(
            control_run_id="open-webui-p05f-r3-c-002",
            control_storage_valid=True,
            control_timing=tampered,
            timing_policy_doc=pol,
            timing_policy_sha256=freeze_sha,
        )
        self.assertIn("control_actual_w_inconsistent_with_timestamps", errs_w)
        self.assertIn("control_stopped_before_common_deadline", errs_w)
        self.assertIn("control_timing_mismatch_vs_bound:actual_W_s", errs_w)

        tampered_b = copy.deepcopy(c2_timing)
        tampered_b["numeric_consistency_tol_s"] = True
        errs_b = rt.verify_control_provenance_for_treatment(
            control_run_id="open-webui-p05f-r3-c-002",
            control_storage_valid=True,
            control_timing=tampered_b,
            timing_policy_doc=pol,
            timing_policy_sha256=freeze_sha,
        )
        self.assertIn("control_timing_numeric_tol_mismatch", errs_b)

        s_pol, s_sha, s_ctrl = _make_custom_synthetic_policy()
        custom = rt.ControlBindingSpec(
            control_run_id="future-control-003",
            control_volume_name="ml1-open-webui-future-c3_data",
            timing_policy_id="synth-future-policy-v2",
            timing_policy_sha256=s_sha,
            expected_control_timing=None,
        )
        self.assertEqual(
            rt.verify_control_provenance_for_treatment(
                control_run_id="future-control-003",
                control_storage_valid=True,
                control_timing=s_ctrl,
                timing_policy_doc=s_pol,
                timing_policy_sha256=s_sha,
                expected_control_binding=custom,
                allow_synthetic_policy=True,
            ),
            [],
        )
        bad_s_ctrl = copy.deepcopy(s_ctrl)
        bad_s_ctrl["actual_W_s"] = 3.0
        self.assertIn(
            "control_actual_w_inconsistent_with_timestamps",
            rt.verify_control_provenance_for_treatment(
                control_run_id="future-control-003",
                control_storage_valid=True,
                control_timing=bad_s_ctrl,
                timing_policy_doc=s_pol,
                timing_policy_sha256=s_sha,
                expected_control_binding=custom,
                allow_synthetic_policy=True,
            ),
        )
        c1_custom = rt.ControlBindingSpec(control_run_id="open-webui-p05f-r3-c-001")
        self.assertIn(
            "historical_descriptive_c1_refused_for_primary_treatment",
            rt.verify_control_provenance_for_treatment(
                control_run_id="open-webui-p05f-r3-c-001",
                control_storage_valid=True,
                control_timing=s_ctrl,
                timing_policy_doc=s_pol,
                timing_policy_sha256=s_sha,
                expected_control_binding=c1_custom,
                allow_synthetic_policy=True,
            ),
        )

    def test_malformed_policy_in_pipeline_raises_clean_error(self) -> None:
        t0_s, c2_s, d1_s, reg, _ = _synth_pair_bundles("mpol")
        eb = _make_synth_binding(pair_id="p-mpol", treatment_exec_run_id="d-mpol", tag="mpol", reg=reg)
        with self.assertRaises(rt.TreatmentRunError) as ctx:
            rt.evaluate_and_report_treatment_pair(
                pair_id="p-mpol", t0_bundle=t0_s, control_bundle=c2_s, d1_bundle=d1_s,
                expected_registry=reg, control_timing={}, treatment_exec_result={},
                timing_policy_doc={}, timing_policy_sha256="a" * 64,
                evidence_binding=eb, allow_synthetic=True,
            )
        self.assertEqual(ctx.exception.code, "control_or_policy_provenance_invalid")


class PersistentSingleAttemptProtectionTest(unittest.TestCase):
    """Correction 3 regressions: durable locks, intent-before-DELETE, zero retry, zero secrets."""

    def test_duplicate_execution_and_volume_reuse_blocked_with_zero_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as td1, tempfile.TemporaryDirectory() as td2, tempfile.TemporaryDirectory() as sd:
            state_dir = Path(sd)
            observed_during_delete: dict[str, Any] = {}

            def inspect_ledger_during_delete() -> None:
                store = rt.TreatmentAttemptStore(state_dir)
                observed_during_delete.update(store.read_attempt("pair-dup"))

            r1, op1 = _run_default_sim(
                Path(td1), pair_id="pair-dup", run_id="d-dup-1", state_dir=state_dir,
                on_delete=inspect_ledger_during_delete,
            )
            self.assertTrue(r1["completed"])
            self.assertEqual(op1.delete_calls, 1)
            self.assertEqual(observed_during_delete["state"], "intent_recorded")
            self.assertTrue(observed_during_delete["delete_attempted"])
            self.assertEqual(observed_during_delete["delete_requests_sent"], 1)
            self.assertTrue(observed_during_delete["reconciliation_required"])

            self.assertEqual(stat.S_IMODE(os.lstat(state_dir).st_mode), 0o700)
            all_ledger_text = ""
            for p in state_dir.iterdir():
                self.assertEqual(stat.S_IMODE(os.lstat(p).st_mode), 0o600)
                if p.suffix == ".json":
                    all_ledger_text += p.read_text(encoding="utf-8")
            for forbidden in (FAKE_SECRET, FAKE_JWT, FAKE_OWNER_AUTH, "t@e.invalid", "pw1", FAKE_TARGET_FID):
                self.assertNotIn(forbidden, all_ledger_text)

            with self.assertRaises(rt.TreatmentRunError) as ctx:
                _run_default_sim(Path(td2), pair_id="pair-dup", run_id="d-dup-2", state_dir=state_dir)
            self.assertEqual(ctx.exception.code, "duplicate_pair_attempt_refused")

            with self.assertRaises(rt.TreatmentRunError) as ctx_v:
                _run_default_sim(Path(td2), pair_id="pair-other", run_id="d-dup-3", state_dir=state_dir)
            self.assertEqual(ctx_v.exception.code, "duplicate_volume_attempt_refused")

    def test_cross_process_duplicate_and_concurrent_flock_refusal(self) -> None:
        with tempfile.TemporaryDirectory() as sd:
            state_dir = Path(sd)
            driver = (
                "import sys, tempfile\n"
                "from pathlib import Path\n"
                f"sys.path.insert(0, {str(HERE)!r})\n"
                f"sys.path.insert(0, {str(PREP_DIR)!r})\n"
                f"sys.path.insert(0, {str(DEPLOY_DIR)!r})\n"
                "import test_runtime_treatment as trt\n"
                "import runtime_treatment as rt\n"
                "try:\n"
                "    with tempfile.TemporaryDirectory() as td:\n"
                f"        r, op = trt._run_default_sim(Path(td), pair_id='pair-subproc', run_id=sys.argv[1], state_dir=Path({str(state_dir)!r}))\n"
                "    print(f'OK:{r[\"completed\"]}:{op.delete_calls}')\n"
                "except rt.TreatmentRunError as exc:\n"
                "    print(f'ERR:{exc.code}')\n"
                "    raise SystemExit(10)\n"
            )
            p1 = subprocess.run([sys.executable, "-B", "-c", driver, "d-sp-1"], capture_output=True, text=True, check=False)
            self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
            self.assertEqual(p1.stdout.strip(), "OK:True:1")

            p2 = subprocess.run([sys.executable, "-B", "-c", driver, "d-sp-2"], capture_output=True, text=True, check=False)
            self.assertEqual(p2.returncode, 10, p2.stdout + p2.stderr)
            self.assertEqual(p2.stdout.strip(), "ERR:duplicate_pair_attempt_refused")

        with tempfile.TemporaryDirectory() as sd_c, tempfile.TemporaryDirectory() as td_c:
            state_dir_c = Path(sd_c)
            entered = threading.Event()
            release = threading.Event()
            holder_out: dict[str, Any] = {}
            contender_err: list[str] = []

            def hold_during_delete() -> None:
                entered.set()
                release.wait(timeout=5.0)

            def worker() -> None:
                res, op = _run_default_sim(
                    Path(td_c), pair_id="pair-race", run_id="d-race-1",
                    state_dir=state_dir_c, on_delete=hold_during_delete,
                )
                holder_out["res"] = res
                holder_out["calls"] = op.delete_calls

            t = threading.Thread(target=worker)
            t.start()
            self.assertTrue(entered.wait(timeout=5.0))
            try:
                with tempfile.TemporaryDirectory() as td_c2:
                    with self.assertRaises(rt.TreatmentRunError) as ctx_r:
                        _run_default_sim(
                            Path(td_c2), pair_id="pair-race", run_id="d-race-2",
                            state_dir=state_dir_c,
                        )
                    contender_err.append(ctx_r.exception.code)
                p_race = subprocess.run(
                    [
                        sys.executable, "-B", "-c",
                        (
                            f"import sys, tempfile; from pathlib import Path; "
                            f"sys.path.insert(0, {str(HERE)!r}); sys.path.insert(0, {str(PREP_DIR)!r}); sys.path.insert(0, {str(DEPLOY_DIR)!r}); "
                            "import test_runtime_treatment as trt, runtime_treatment as rt\n"
                            "try:\n"
                            f"  with tempfile.TemporaryDirectory() as td: trt._run_default_sim(Path(td), pair_id='pair-race', run_id='d-race-sp', state_dir=Path({str(state_dir_c)!r}))\n"
                            "except rt.TreatmentRunError as e:\n"
                            "  print(e.code)"
                        ),
                    ],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(p_race.stdout.strip(), "concurrent_attempt_in_progress", p_race.stderr)
            finally:
                release.set()
                t.join(timeout=5.0)
            self.assertEqual(contender_err, ["concurrent_attempt_in_progress"])
            self.assertEqual(holder_out["calls"], 1)
            self.assertTrue(holder_out["res"]["completed"])

    def test_ambiguous_crash_reconciliation_still_forbids_retry(self) -> None:
        with tempfile.TemporaryDirectory() as td1, tempfile.TemporaryDirectory() as td2, tempfile.TemporaryDirectory() as sd:
            state_dir = Path(sd)
            r_crash, op_crash = _run_default_sim(
                Path(td1), pair_id="pair-crash", run_id="d-crash-1", state_dir=state_dir,
                delete_mode="crash_runtime",
            )
            self.assertTrue(r_crash["interrupted"])
            self.assertTrue(r_crash["reconciliation_required"])
            self.assertEqual(op_crash.delete_calls, 1)
            self.assertEqual(r_crash["attempt_ledger_state"], "unresolved_ambiguous")

            with self.assertRaises(rt.TreatmentRunError) as ctx_u:
                _run_default_sim(Path(td2), pair_id="pair-crash", run_id="d-crash-2", state_dir=state_dir)
            self.assertEqual(ctx_u.exception.code, "unresolved_attempt_requires_reconciliation")

            store = rt.TreatmentAttemptStore(state_dir)
            closed = store.reconcile_attempt(
                pair_id="pair-crash",
                disposition="closed_abandoned_unresolved",
                reconciled_by="ml1-owner-test",
                reconciliation_note="Synthetic reconciliation check; no retry allowed.",
            )
            self.assertEqual(closed["state"], "reconciled_closed_no_retry")
            self.assertFalse(closed["retry_permitted"])

            with self.assertRaises(rt.TreatmentRunError) as ctx_r:
                _run_default_sim(Path(td2), pair_id="pair-crash", run_id="d-crash-3", state_dir=state_dir)
            self.assertEqual(ctx_r.exception.code, "reconciled_attempt_retry_forbidden")

    def test_attempt_state_dir_and_corrupt_ledger_fail_closed(self) -> None:
        with self.assertRaises(rt.TreatmentRunError) as ctx_n:
            rt.validate_attempt_state_dir(None)
        self.assertEqual(ctx_n.exception.code, "attempt_state_dir_missing")

        with self.assertRaises(rt.TreatmentRunError) as ctx_t:
            rt.validate_attempt_state_dir(REPO_ROOT / "ml/apps-audit/pilot/should_not_exist_state")
        self.assertEqual(ctx_t.exception.code, "attempt_state_dir_in_tracked_repo")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            real_dir = root / "real"
            os.makedirs(real_dir, mode=0o700)
            link_dir = root / "link"
            link_dir.symlink_to(real_dir)
            with self.assertRaises(rt.TreatmentRunError) as ctx_l:
                rt.validate_attempt_state_dir(link_dir)
            self.assertEqual(ctx_l.exception.code, "attempt_state_dir_symlink_refused")

            open_dir = root / "open"
            os.makedirs(open_dir, mode=0o770)
            os.chmod(open_dir, 0o770)
            with self.assertRaises(rt.TreatmentRunError) as ctx_p:
                rt.validate_attempt_state_dir(open_dir)
            self.assertEqual(ctx_p.exception.code, "attempt_state_dir_insecure_permissions")

            store = rt.TreatmentAttemptStore(real_dir)
            _, _, pair_json = store._pair_paths("pair-corrupt")
            pair_json.write_text("{not valid json", encoding="utf-8")
            os.chmod(pair_json, 0o600)
            with self.assertRaises(rt.TreatmentRunError) as ctx_c:
                store.claim_attempt(
                    pair_id="pair-corrupt", run_id="r", control_run_id="c",
                    volume_name="v", target_canary_id="t", policy_id="p", policy_sha256="a" * 64,
                )
            self.assertEqual(ctx_c.exception.code, "attempt_ledger_corrupt")

            _, _, sym_json = store._pair_paths("pair-sym")
            sym_json.symlink_to(pair_json)
            with self.assertRaises(rt.TreatmentRunError) as ctx_sl:
                store.claim_attempt(
                    pair_id="pair-sym", run_id="r", control_run_id="c",
                    volume_name="v2", target_canary_id="t", policy_id="p", policy_sha256="a" * 64,
                )
            self.assertEqual(ctx_sl.exception.code, "attempt_ledger_corrupt")


class HttpRedirectAndSafetyTest(unittest.TestCase):
    """Audit extra: 3xx redirects are never followed during DELETE."""

    def test_no_redirect_blocks_307_during_delete(self) -> None:
        calls: list[str] = []

        class _Stub307Handler(urllib.request.BaseHandler):
            handler_order = 100

            def http_open(self, req: urllib.request.Request) -> Any:
                calls.append(req.full_url)
                import email.message
                msg = email.message.Message()
                msg["Location"] = "http://127.0.0.1:8319/evil"
                return urllib.response.addinfourl(io.BytesIO(b"redirect"), msg, req.full_url, code=307)

            def http_response(self, req: urllib.request.Request, response: Any) -> Any:
                return self.parent.error("http", req, response, response.code, "Temporary Redirect", response.headers)

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), rc._NoRedirect(), _Stub307Handler())
        st, body, err = rt._http_delete_json(
            f"http://127.0.0.1:8312/api/v1/files/{FAKE_TARGET_FID}",
            target_file_id=FAKE_TARGET_FID,
            token=FAKE_JWT,
            timeout_s=5.0,
            opener=opener,
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(st, 307)
        self.assertIsNone(body)
        self.assertEqual(err, "redirect_refused")
        outcome, recon, detail = rt.classify_delete_response(st, body, err)
        self.assertEqual(outcome, "uncertain")
        self.assertTrue(recon)
        self.assertEqual(detail, "transport_or_parse_redirect_refused")


class TestBaselineDirectoryAtimeVerification(unittest.TestCase):
    """Regression suite for narrow directory-atime-only original-baseline verification."""

    @staticmethod
    def _make_synth_manifests(*, dir_atime_bump_ns: int = 0, file_atime_bump_ns: int = 0, link_atime_bump_ns: int = 0) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        pres_dir = str(HERE.parent / "preservation")
        added = pres_dir not in sys.path
        if added:
            sys.path.insert(0, pres_dir)
        try:
            import compare as cmp_mod
            import manifest as mf_mod

            def _build(d_bump: int, f_bump: int, l_bump: int, label: str) -> dict[str, Any]:
                entries = [
                    {
                        "path": "cache", "type": "dir", "size": None, "sha256": None,
                        "mode": "0755", "uid": 0, "gid": 0, "link_target": None,
                        "mtime_s": 1700000000, "mtime_ns": 1700000000000000000, "mtime_precision": "ns",
                        "fs_info": {"ino": 10, "atime_ns": 1700000000000000000 + d_bump, "ctime_ns": 1700000000000000000, "dir_size": 4096, "nlink": 2},
                    },
                    {
                        "path": "cache/a.bin", "type": "file", "size": 3, "sha256": hashlib.sha256(b"abc").hexdigest(),
                        "mode": "0644", "uid": 0, "gid": 0, "link_target": None,
                        "mtime_s": 1700000000, "mtime_ns": 1700000000000000000, "mtime_precision": "ns",
                        "fs_info": {"ino": 11, "atime_ns": 1700000000000000000 + f_bump, "ctime_ns": 1700000000000000000, "dir_size": None, "nlink": 1},
                    },
                    {
                        "path": "cache/link", "type": "symlink", "size": None, "sha256": None,
                        "mode": "0777", "uid": 0, "gid": 0, "link_target": "a.bin",
                        "mtime_s": 1700000000, "mtime_ns": 1700000000000000000, "mtime_precision": "ns",
                        "fs_info": {"ino": 12, "atime_ns": 1700000000000000000 + l_bump, "ctime_ns": 1700000000000000000, "dir_size": None, "nlink": 1},
                    },
                ]
                root_meta = {
                    "mode": "0755", "uid": 0, "gid": 0,
                    "mtime_s": 1700000000, "mtime_ns": 1700000000000000000, "mtime_precision": "ns",
                    "fs_info": {"ino": 2, "atime_ns": 1700000000000000000 + d_bump, "ctime_ns": 1700000000000000000, "dir_size": 4096, "nlink": 3},
                }
                e_sha = mf_mod.compute_entries_sha256(entries)
                r_sha = mf_mod.compute_root_metadata_sha256(root_meta)
                return {
                    "format": "ml1-fs-manifest",
                    "schema_version": 2,
                    "manifest_mode": "operational",
                    "paths_redacted": False,
                    "restorable": True,
                    "source_kind": "filesystem",
                    "source_label": label,
                    "archive_format": None,
                    "ownership_supported": True,
                    "mtime_precision": "ns",
                    "created_at": "2026-12-30T09:00:00Z",
                    "complete": True,
                    "root_metadata": root_meta,
                    "root_metadata_sha256": r_sha,
                    "entries_sha256": e_sha,
                    "summary": {"files": 1, "dirs": 1, "symlinks": 1, "total_file_bytes": 3, "unsupported": 0, "unreadable": 0, "changed_during_inventory": 0, "issue_count": 0},
                    "issues": [],
                    "entries": entries,
                }

            left = _build(0, 0, 0, "m0")
            right = _build(dir_atime_bump_ns, file_atime_bump_ns, link_atime_bump_ns, "baseline-pre")
            cmp_doc = cmp_mod.compare_manifests(left, right, redact_paths=True, left_label="m0", right_label="baseline-pre")
            return left, right, cmp_doc
        finally:
            if added and pres_dir in sys.path:
                sys.path.remove(pres_dir)

    def test_exact_equal_and_dir_atime_only_accepted_without_mutating_comparison(self) -> None:
        left0, right0, cmp0 = self._make_synth_manifests()
        st0, e0, r0 = rt.verify_original_baseline_comparison(cmp0, left_manifest=left0, right_manifest=right0)
        self.assertEqual(st0, "exact_equal")
        self.assertEqual(e0, [])
        self.assertIn("exact_mandatory_and_informational_equality", r0)

        left, right, cmp_d = self._make_synth_manifests(dir_atime_bump_ns=87320_000_000_000)
        snap = copy.deepcopy(cmp_d)
        self.assertEqual(cmp_d["classification"], "informational_metadata_difference")
        st_pre, e_pre, r_pre = rt.verify_original_baseline_comparison(cmp_d, left_manifest=left, right_manifest=right, label="baseline_pre")
        st_post, e_post, r_post = rt.verify_post_treatment_baseline(cmp_d, left_manifest=left, right_manifest=right)
        self.assertEqual(st_pre, "accepted_directory_atime_only")
        self.assertEqual(st_post, "accepted_directory_atime_only")
        self.assertEqual((e_pre, e_post), ([], []))
        self.assertEqual(r_pre, r_post)
        self.assertIn("all_affected_entries_verified_directories_via_manifests", r_pre)
        # Original comparison dict must remain completely unmodified!
        self.assertEqual(cmp_d, snap)

        # verify_baseline_and_clone_ready() accepts too when manifests are supplied.
        errs = rt.verify_baseline_and_clone_ready(
            baseline_pre_comparison=cmp_d,
            clone_d0_comparison=_clone_ok(),
            clone_root_ino=999999,
            baseline_pre_left_manifest=left,
            baseline_pre_right_manifest=right,
        )
        self.assertEqual(errs, [])

    def test_run_live_treatment_branch_records_dir_atime_acceptance_reason(self) -> None:
        left, right, cmp_d = self._make_synth_manifests(dir_atime_bump_ns=87320_000_000_000)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cp, mp, rp_f = _write_fixtures(root)
            pol, pol_sha, c2_timing = _load_real_frozen_v2_and_c2()
            branch = _treatment_branch()
            clk = _SimClock()
            with _patch_synth_disk_usage(12.0):
                res = rt.run_live_treatment_branch(
                    run_id="d-atime-test", pair_id="pair-atime-test", branch=branch,
                    control_run_id=rt.PRIMARY_R3_CONTROL_RUN_ID, control_storage_valid=True,
                    control_timing=c2_timing, baseline_pre_comparison=cmp_d,
                    clone_d0_comparison=_clone_ok(), clone_root_ino=999999,
                    baseline_pre_left_manifest=left, baseline_pre_right_manifest=right,
                    timing_policy_doc=pol, timing_policy_sha256=pol_sha,
                    compose_file=root / "c.yaml", override_file=root / "o.yaml", env_file=root / ".env",
                    credentials_path=cp, mappings_path=mp, registry_path=rp_f, disk_path=root,
                    expected_baseline_secret_sha256=FAKE_SECRET_SHA256,
                    attempt_state_dir=root / "ledger", execution_enabled=True,
                    owner_authorization_token=FAKE_OWNER_AUTH, authorized_pair_id="pair-atime-test",
                    authorized_target_file_id=FAKE_TARGET_FID, expected_architecture="arm64",
                    runner=_make_runner(branch, clk), opener=_FakeOpener(clk=clk), clock=clk, sleeper=clk.sleep,
                )
            self.assertTrue(res["completed"])
            bpv = res["baseline_pre_verification"]
            self.assertEqual(bpv["status"], "accepted_directory_atime_only")
            self.assertEqual(bpv["comparison_classification"], "informational_metadata_difference")
            self.assertIn("all_affected_entries_verified_directories_via_manifests", bpv["acceptance_reasons"])

    def test_rejects_all_unsafe_or_non_directory_atime_variants(self) -> None:
        # 1. File atime change rejected.
        lf, rf, cmp_f = self._make_synth_manifests(file_atime_bump_ns=87320_000_000_000)
        st, errs, _ = rt.verify_original_baseline_comparison(cmp_f, left_manifest=lf, right_manifest=rf)
        self.assertEqual(st, "rejected")
        self.assertTrue(any("non_directory_atime_change_refused" in e for e in errs))

        # 2. Symlink atime change rejected.
        ls, rs, cmp_s = self._make_synth_manifests(link_atime_bump_ns=87320_000_000_000)
        st, errs, _ = rt.verify_original_baseline_comparison(cmp_s, left_manifest=ls, right_manifest=rs)
        self.assertEqual(st, "rejected")
        self.assertTrue(any("non_directory_atime_change_refused" in e for e in errs))

        # Base valid dir-atime-only fixture for single-mutation rejection checks.
        left, right, base_cmp = self._make_synth_manifests(dir_atime_bump_ns=87320_000_000_000)

        # 3. Missing manifest entry-type evidence rejected.
        st, errs, _ = rt.verify_original_baseline_comparison(base_cmp)
        self.assertEqual(st, "rejected")
        self.assertTrue(any("manifest_missing" in e for e in errs))

        # 4. Mixed informational difference (dir atime + ctime_ns / ino).
        mixed = copy.deepcopy(base_cmp)
        mixed["differences"]["informational"].append({"path_ref": base_cmp["differences"]["informational"][0]["path_ref"], "kind": "informational_diff", "field": "ctime_ns", "left": 1, "right": 2})
        mixed["counts"]["informational_metadata_differences"] = len(mixed["differences"]["informational"])
        st, errs, _ = rt.verify_original_baseline_comparison(mixed, left_manifest=left, right_manifest=right)
        self.assertEqual(st, "rejected")
        self.assertTrue(any("non_atime_informational_diff_refused" in e for e in errs))

        # 5. Root non-atime difference & root mtime change rejected.
        rm = copy.deepcopy(base_cmp)
        rm["root_differences"]["informational"][0]["field"] = "ino"
        self.assertEqual(rt.verify_original_baseline_comparison(rm, left_manifest=left, right_manifest=right)[0], "rejected")
        rm2 = copy.deepcopy(base_cmp)
        rm2["root_mtime_status"] = "different"
        self.assertEqual(rt.verify_original_baseline_comparison(rm2, left_manifest=left, right_manifest=right)[0], "rejected")

        # 6. Mandatory difference / precision loss / ownership / changed hashes rejected.
        for mutator in (
            lambda d: d.update({"mandatory_equal": False}),
            lambda d: (d["differences"]["confirmed"].append({"field": "sha256"}), d["counts"].update({"confirmed_differences": 1})),
            lambda d: (d["differences"]["expected_archive_precision_loss"].append({"field": "mtime_ns"}), d["counts"].update({"expected_archive_precision_loss": 1})),
            lambda d: d.update({"ownership_verification": "unverified"}),
            lambda d: d["checked"].update({"right_entries_sha256": "f" * 64}),
            lambda d: d["counts"].update({"informational_metadata_differences": 99}),
            lambda d: d.update({"classification": "verified_equal"}),
            lambda d: d.update({"classification": "verified_different"}),
            lambda d: d["checked"].update({"right_complete": False}),
            lambda d: d.pop("counts"),
            lambda d: d["differences"]["informational"][0].update({"path_ref": "sha256:" + "0" * 16}),
        ):
            bad = copy.deepcopy(base_cmp)
            mutator(bad)
            self.assertEqual(rt.verify_original_baseline_comparison(bad, left_manifest=left, right_manifest=right)[0], "rejected")

        # 7. Incomplete spoofed verified_equal dict rejected.
        self.assertEqual(
            rt.verify_original_baseline_comparison({"classification": "verified_equal", "archive_content_equal": True, "full_volume_equivalence_eligible": True})[0],
            "rejected",
        )

        # 8. Post-treatment wrapper rejects file atime too.
        self.assertEqual(rt.verify_post_treatment_baseline(cmp_f, left_manifest=lf, right_manifest=rf)[0], "rejected")

        # 9. Manifest hash mismatch rejected even if comparison claims equal.
        bad_left = copy.deepcopy(left)
        bad_left["entries_sha256"] = "0" * 64
        self.assertEqual(rt.verify_original_baseline_comparison(base_cmp, left_manifest=bad_left, right_manifest=right)[0], "rejected")


if __name__ == "__main__":
    unittest.main()
