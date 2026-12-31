"""Live non-deletion matched control branch (Branch C) adapter for Open WebUI (ML1 P05 R3).

Python 3.11 standard library only. Connects the reviewed preservation (`compare`),
preparation (`runtime_prepare`, `compose_verify`), calibration (`runtime_calibrate`),
timing freeze (`timing_policy`), and evaluation (`evaluation.validate_control_gate`)
helpers to execute **one** non-deletion control run strictly against a brand-new clone
restored from the verified golden `T0` archive.

Hard safety boundaries:
- Refuses baseline `ml1-open-webui` / `ml1-open-webui_data` / port `8310`.
- Refuses reusing calibration volumes/projects (`cal1`, `cal2`, `fcal1`..`fcal5`).
- Reuses `runtime_calibrate.validate_calibration_http_target()`: permits ONLY loopback
  `GET` (`/health`, `/health/db`, `/ready`, `/api/version`, `/api/v1/files/{id}`) and
  `POST /api/v1/auths/signin`. **Never** sends `DELETE`, `PUT`, `PATCH`, or any other
  mutating request.
- Requires a validated, frozen, `"measured"` derived `timing_policy` (`W_obs_s`,
  `t_settle_min_s`, `delta_max_s`, `http_timeout_s` exact parity).
- Never fabricates or promotes `"synthetic"` evidence to `"measured"`.
- Zero silent retries of failed controls; preserves partial spans and failure reasons.
"""
from __future__ import annotations

import hashlib
import json
import platform
import shutil
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
APPS_AUDIT_DIR = HERE.parent
PREP_DIR = APPS_AUDIT_DIR / "preparation"
PRES_DIR = APPS_AUDIT_DIR / "preservation"
DEPLOY_DIR = APPS_AUDIT_DIR / "deployments"

for _d in (str(HERE), str(PREP_DIR), str(PRES_DIR), str(DEPLOY_DIR)):
    if _d not in sys.path:
        sys.path.insert(0, _d)

import calibration as cal
import compose_verify as cv
import deploycheck as dc
import evaluation as ev
import openwebui_check as ow
import prep_model as pm
import runtime_calibrate as rc
import timing_policy as tp

FORBIDDEN_VOLUMES = frozenset({
    "ml1-open-webui_data",
    "ml1-open-webui-p05f-cal1_data",
    "ml1-open-webui-p05f-cal2_data",
    "ml1-open-webui-p05f-fcal1_data",
    "ml1-open-webui-p05f-fcal2_data",
    "ml1-open-webui-p05f-fcal3_data",
    "ml1-open-webui-p05f-fcal4_data",
    "ml1-open-webui-p05f-fcal5_data",
    "ml1-open-webui-p05f-c_data",
})
FORBIDDEN_PROJECTS = frozenset({
    "ml1-open-webui",
    "ml1-open-webui-p05f-cal1",
    "ml1-open-webui-p05f-cal2",
    "ml1-open-webui-p05f-fcal1",
    "ml1-open-webui-p05f-fcal2",
    "ml1-open-webui-p05f-fcal3",
    "ml1-open-webui-p05f-fcal4",
    "ml1-open-webui-p05f-fcal5",
    "ml1-open-webui-p05f-c",
})
HARD_FLOOR_GIB = 5.0
DEFAULT_COMPOSE_TIMEOUT_S = 180.0
DEFAULT_STOP_TIMEOUT_S = 60.0
DEFAULT_OBSERVATION_POLL_S = 0.25


class ControlRunError(Exception):
    """Sanitized runtime control-branch failure without secrets or credentials."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def refuse_forbidden_control_target(*, project_name: str, volume_name: str, port: int) -> None:
    """Refuse baseline and previously used calibration projects/volumes unconditionally."""
    try:
        rc.refuse_baseline_target(project_name=project_name, volume_name=volume_name, port=port)
    except rc.CalibrationRunError as exc:
        raise ControlRunError(exc.code, str(exc)) from exc
    if project_name.strip().lower() in FORBIDDEN_PROJECTS:
        raise ControlRunError("reused_calibration_project_refused", f"project {project_name} is reserved/historical")
    if volume_name.strip().lower() in FORBIDDEN_VOLUMES:
        raise ControlRunError("reused_calibration_volume_refused", f"volume {volume_name} is reserved/historical")


def _wait_until_deadline(
    *,
    deadline_s: float,
    clock: Callable[[], float],
    sleeper: Callable[[float], None],
    max_chunk_s: float = DEFAULT_OBSERVATION_POLL_S,
) -> None:
    while True:
        remaining = deadline_s - clock()
        if remaining <= 0.0:
            return
        sleeper(min(remaining, max_chunk_s))


def run_live_control_branch(
    *,
    run_id: str,
    pair_id: str,
    branch: pm.BranchSpec,
    timing_policy_doc: Mapping[str, Any],
    timing_policy_sha256: str | None = None,
    compose_file: Path,
    override_file: Path,
    env_file: Path,
    credentials_path: Path,
    mappings_path: Path,
    disk_path: Path,
    expected_baseline_secret_sha256: str,
    expected_architecture: str | None = None,
    runner: rc.Runner = rc.default_runner,
    opener: Any = None,
    clock: Callable[[], float] = time.monotonic,
    sleeper: Callable[[float], None] = time.sleep,
    compose_timeout_s: float = DEFAULT_COMPOSE_TIMEOUT_S,
    stop_timeout_s: float = DEFAULT_STOP_TIMEOUT_S,
    allow_synthetic_policy: bool = False,
) -> dict[str, Any]:
    """Execute one non-deletion Branch C lifecycle enforcing the frozen timing policy."""
    if branch.role != "control":
        raise ControlRunError("branch_role_not_control", "Branch C adapter accepts role='control' only")
    refuse_forbidden_control_target(
        project_name=branch.project_name,
        volume_name=branch.volume_name,
        port=branch.port,
    )
    if not isinstance(expected_baseline_secret_sha256, str) or not rc._FULL_HEX64_RE.fullmatch(expected_baseline_secret_sha256):
        raise ControlRunError("baseline_secret_digest_invalid", "expected_baseline_secret_sha256 must be lowercase 64-hex")

    pol_ok, pol_errs = tp.validate_timing_policy(
        timing_policy_doc,
        require_frozen_measured=not allow_synthetic_policy,
        allow_synthetic_source=allow_synthetic_policy,
    )
    if not pol_ok:
        raise ControlRunError("timing_policy_invalid", ",".join(pol_errs))

    sel = timing_policy_doc["selected_parameters"]
    policy_ver = int(timing_policy_doc["schema_version"])
    w_obs_s = float(sel["W_obs_s"])
    t_settle_min_s = float(sel["t_settle_min_s"])
    delta_max_s = float(sel["delta_max_s"])
    http_timeout_s = float(sel["http_timeout_s"])
    if policy_ver == tp.POLICY_SCHEMA_VERSION_V2:
        ct = timing_policy_doc["clock_tolerances"]
        num_tol_s = float(ct["numeric_consistency_tol_s"])
        sched_tol_s = float(ct["scheduling_tolerance_s"])
        if timing_policy_sha256 is not None and not rc._FULL_HEX64_RE.fullmatch(timing_policy_sha256):
            raise ControlRunError("timing_policy_sha256_invalid", "timing_policy_sha256 must be lowercase 64-hex")
    else:
        num_tol_s = cal.DEFAULT_CLOCK_TOLERANCE_S
        sched_tol_s = cal.DEFAULT_CLOCK_TOLERANCE_S

    arch = expected_architecture if expected_architecture is not None else ow.native_architecture(platform.machine())
    if arch not in rc.SUPPORTED_ARCHITECTURES:
        raise ControlRunError("unsupported_architecture", f"unsupported architecture: {arch}")

    free_before = round(shutil.disk_usage(disk_path).free / float(1024**3), 4)
    if free_before < HARD_FLOOR_GIB:
        raise ControlRunError("below_hard_floor", f"host free disk {free_before:.2f} GiB below {HARD_FLOOR_GIB:.2f} GiB floor")

    rec = cal.MonotonicRecorder(clock=clock)
    base_url = f"http://127.0.0.1:{branch.port}"
    compose_base = [
        "docker", "compose", "-p", branch.project_name,
        "--env-file", str(env_file),
        "-f", str(compose_file),
        "-f", str(override_file),
    ]

    result: dict[str, Any] = {
        "run_id": run_id,
        "pair_id": pair_id,
        "branch_role": "control",
        "project_name": branch.project_name,
        "volume_name": branch.volume_name,
        "port": branch.port,
        "policy_id": timing_policy_doc.get("policy_id"),
        "policy_schema_version": policy_ver,
        "policy_sha256": timing_policy_sha256,
        "frozen_parameters": {
            "W_obs_s": w_obs_s,
            "t_settle_min_s": t_settle_min_s,
            "delta_max_s": delta_max_s,
            "http_timeout_s": http_timeout_s,
            "numeric_consistency_tol_s": num_tol_s,
            "scheduling_tolerance_s": sched_tol_s,
        },
        "started_utc": dc.utc_now(),
        "finished_utc": None,
        "free_disk_gib_before": free_before,
        "free_disk_gib_after": None,
        "below_hard_floor_after_op": False,
        "completed": False,
        "interrupted": False,
        "rejection_reason": None,
        "rejection_details": [],
        "delete_requests_sent": 0,
        "mutating_requests_sent_other_than_signin": 0,
        "compose_config_ok": False,
        "runtime_identity_verified": False,
        "runtime_mounts_verified": False,
        "container_id_short": None,
        "health_checks_ok": False,
        "version_verified": None,
        "target_get_verified": False,
        "healthcheck_intervals_s": [],
        "docker_stats": None,
        "spans_s": {},
        "unclosed_spans": [],
        "timing": {
            "completed": False,
            "interrupted": False,
            "policy_schema_version": policy_ver,
            "policy_id": timing_policy_doc.get("policy_id"),
            **({"policy_sha256": timing_policy_sha256} if timing_policy_sha256 is not None else {}),
            **(
                {
                    "numeric_consistency_tol_s": num_tol_s,
                    "scheduling_tolerance_s": sched_tol_s,
                    "scheduling_oversleep_exceeded": None,
                }
                if policy_ver == tp.POLICY_SCHEMA_VERSION_V2
                else {}
            ),
            "t_act0_s": None,
            "t_deadline_s": None,
            "t_stop_start_s": None,
            "actual_W_s": None,
            "post_response_settle_s": None,
            "scheduling_deviation_s": None,
            "window_exceeded": None,
        },
        "stop_attempted": False,
        "stop_succeeded": None,
        "post_stop_inspect_ok": False,
        "state_after_stop": None,
        "running_after_stop": None,
        "exit_code_after_stop": None,
        "oom_killed": None,
        "cleanup_status": "not_needed",
    }

    container_may_be_running = False
    try:
        # 1. Verify rendered Compose config in memory (secret SHA-256 never logged/returned).
        cfg_out = runner(compose_base + ["config", "--format", "json"], 30.0)
        if cfg_out.timed_out:
            raise ControlRunError("compose_config_timeout", "docker compose config timed out")
        if cfg_out.returncode != 0:
            raise ControlRunError("compose_config_failed", "docker compose config failed")
        try:
            cfg = json.loads(cfg_out.stdout)
        except ValueError as exc:
            raise ControlRunError("compose_config_invalid_json", "docker compose config invalid JSON") from exc
        c_res, sec_fp, _ = cv._verify_branch_compose_internal(
            cfg,
            branch,
            baseline_volume_name=rc.BASELINE_VOLUME,
            expect_read_only=False,
            compose_cli_json_defaults=True,
        )
        if not c_res["config_ok"]:
            raise ControlRunError("compose_verify_failed", ",".join(c_res["reasons"]))
        if sec_fp != expected_baseline_secret_sha256:
            raise ControlRunError("secret_mismatch_vs_baseline", "branch secret digest does not match baseline")
        result["compose_config_ok"] = True

        # 2. Load synthetic target credentials & file ID strictly in memory.
        email, password, expected_uid, file_id = rc.load_target_credentials_and_file_id(credentials_path, mappings_path)

        # 3. Start container and wait until healthy.
        rec.start("startup_s")
        container_may_be_running = True
        up_out = runner(compose_base + ["up", "-d", "--wait", "--pull", "never", "--no-build"], compose_timeout_s)
        rec.stop("startup_s")
        if up_out.timed_out:
            raise ControlRunError("compose_up_timeout", "docker compose up --wait timed out")
        if up_out.returncode != 0:
            raise ControlRunError("compose_up_failed", "docker compose up --wait failed")

        # 4. Verify live container identity, single writable mount, and Compose parity BEFORE HTTP.
        ps_out = runner(compose_base + ["ps", "-q", branch.service_name], 30.0)
        if ps_out.timed_out:
            raise ControlRunError("container_ps_timeout", "docker compose ps timed out")
        ps_lines = [ln.strip() for ln in ps_out.stdout.splitlines() if ln.strip()] if ps_out.returncode == 0 else []
        if len(ps_lines) != 1 or not dc.CONTAINER_ID_RE.fullmatch(ps_lines[0]):
            raise ControlRunError("container_id_missing", "could not resolve unique container id")
        cid = ps_lines[0]

        ins_out = runner(["docker", "inspect", "--type", "container", cid], 30.0)
        if ins_out.timed_out:
            raise ControlRunError("container_inspect_timeout", "docker inspect timed out")
        if ins_out.returncode != 0:
            raise ControlRunError("container_inspect_failed", "docker inspect failed")
        ins = rc._parse_single_inspect_object(ins_out.stdout, err_code="container_inspect_malformed")

        image_id = dc.allowed(ins.get("Image"), dc.DIGEST_RE)
        if image_id is None:
            raise ControlRunError("image_id_missing", "container inspect missing image digest")
        img_out = runner(["docker", "image", "inspect", image_id], 30.0)
        if img_out.timed_out:
            raise ControlRunError("image_inspect_timeout", "docker image inspect timed out")
        if img_out.returncode != 0:
            raise ControlRunError("image_inspect_failed", "docker image inspect failed")
        img_ins = rc._parse_single_inspect_object(img_out.stdout, err_code="image_inspect_malformed")

        live_full_id, id_reasons = rc.verify_live_container_identity_and_mounts(
            requested_cid=cid,
            container=ins,
            image=img_ins,
            branch=branch,
            approved_compose_cfg=cfg,
            expected_architecture=arch,
            expected_baseline_secret_sha256=expected_baseline_secret_sha256,
        )
        if id_reasons:
            result["rejection_details"] = id_reasons
            raise ControlRunError("runtime_identity_or_mount_mismatch", ",".join(id_reasons))
        result["runtime_mounts_verified"] = True
        result["runtime_identity_verified"] = True
        result["container_id_short"] = live_full_id[:12]

        # 5. Health, db health, ready, version (GET allowlist only).
        for ep in ("/health", "/health/db", "/ready"):
            st_code, body, err = rc._http_json("GET", f"{base_url}{ep}", timeout_s=http_timeout_s, opener=opener)
            if err is not None or st_code != 200 or not isinstance(body, dict) or body.get("status") is not True:
                raise ControlRunError("health_endpoint_failed", f"endpoint {ep} failed (status={st_code}, err={err})")
        result["health_checks_ok"] = True
        vst, vbody, verr = rc._http_json("GET", f"{base_url}/api/version", timeout_s=http_timeout_s, opener=opener)
        if verr is not None or vst != 200 or not isinstance(vbody, dict) or vbody.get("version") != "0.13.5":
            raise ControlRunError("version_check_failed", "unexpected /api/version response")
        result["version_verified"] = "0.13.5"

        # 6. Matched pre-action sequence: signin + GET target file (ZERO DELETE).
        rec.start("signin_s")
        sst, sbody, serr = rc._http_json(
            "POST",
            f"{base_url}/api/v1/auths/signin",
            payload={"email": email, "password": password},
            timeout_s=http_timeout_s,
            opener=opener,
        )
        rec.stop("signin_s")
        token = sbody.get("token") if (serr is None and sst == 200 and isinstance(sbody, dict)) else None
        if not isinstance(token, str) or not token:
            raise ControlRunError("signin_failed", f"synthetic signin failed (status={sst}, err={serr})")

        rec.start("get_file_s")
        fst, fbody, ferr = rc._http_json(
            "GET",
            f"{base_url}/api/v1/files/{file_id}",
            headers={"Authorization": f"Bearer {token}"},
            timeout_s=http_timeout_s,
            opener=opener,
        )
        rec.stop("get_file_s")
        token = ""  # discard immediately
        if (
            ferr is not None
            or fst != 200
            or not isinstance(fbody, dict)
            or fbody.get("id") != file_id
            or fbody.get("user_id") != expected_uid
        ):
            raise ControlRunError("get_file_failed", f"file retrieval failed (status={fst}, err={ferr})")
        result["target_get_verified"] = True

        # 7. Predeclared monotonic observation window (NO DELETE).
        t_act0 = float(clock())
        t_deadline = t_act0 + w_obs_s
        result["timing"]["t_act0_s"] = round(t_act0, 6)
        result["timing"]["t_deadline_s"] = round(t_deadline, 6)

        # Sample docker stats and healthcheck log mid-window (well before t_deadline).
        mid_target = t_act0 + min(10.0, w_obs_s * 0.25)
        _wait_until_deadline(deadline_s=mid_target, clock=clock, sleeper=sleeper)
        stats_out = runner(
            ["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}|{{.MemPerc}}|{{.CPUPerc}}|{{.NetIO}}|{{.BlockIO}}", live_full_id],
            30.0,
        )
        if not stats_out.timed_out and stats_out.returncode == 0:
            result["docker_stats"] = rc._parse_docker_stats_mem_cpu(stats_out.stdout)
        ins_hc_out = runner(["docker", "inspect", "--type", "container", "--format", "{{json .State.Health.Log}}", live_full_id], 30.0)
        if not ins_hc_out.timed_out and ins_hc_out.returncode == 0 and ins_hc_out.stdout.strip():
            try:
                result["healthcheck_intervals_s"] = rc.compute_healthcheck_intervals(json.loads(ins_hc_out.stdout))
            except ValueError:
                result["healthcheck_intervals_s"] = []

        # Hold quietly until common deadline t_deadline.
        _wait_until_deadline(deadline_s=t_deadline, clock=clock, sleeper=sleeper)
        t_stop_start = float(clock())
        actual_w = round(t_stop_start - t_act0, 6)
        sched_dev = round(t_stop_start - t_deadline, 6)
        win_exceeded = actual_w > (w_obs_s + sched_tol_s)
        oversleep_exceeded = (t_stop_start - t_deadline) > sched_tol_s

        timing_update: dict[str, Any] = {
            "t_stop_start_s": round(t_stop_start, 6),
            "actual_W_s": actual_w,
            "post_response_settle_s": actual_w,
            "scheduling_deviation_s": sched_dev,
            "window_exceeded": win_exceeded,
        }
        if policy_ver == tp.POLICY_SCHEMA_VERSION_V2:
            timing_update["scheduling_oversleep_exceeded"] = oversleep_exceeded
        result["timing"].update(timing_update)

        # 8. Clean shutdown + fail-closed post-stop verification.
        rec.start("shutdown_s")
        result["stop_attempted"] = True
        stop_out = runner(compose_base + ["stop"], stop_timeout_s)
        rec.stop("shutdown_s")
        if stop_out.timed_out:
            result["stop_succeeded"] = False
            result["cleanup_status"] = "stop_timeout_manual_check_required"
            raise ControlRunError("compose_stop_timeout", "docker compose stop timed out")
        if stop_out.returncode != 0:
            result["stop_succeeded"] = False
            result["cleanup_status"] = "stop_failed_manual_check_required"
            raise ControlRunError("compose_stop_failed", "docker compose stop failed")
        result["stop_succeeded"] = True

        post_ins = runner(["docker", "inspect", "--type", "container", live_full_id], 30.0)
        post_obs, post_reasons = rc.verify_post_stop_state(expected_cid=live_full_id, inspect_outcome=post_ins)
        result.update(post_obs)
        if post_reasons:
            result["rejection_details"] = post_reasons
            if "post_stop_not_stopped" in post_reasons or "post_stop_status_not_exited" in post_reasons:
                result["cleanup_status"] = "post_stop_state_not_clean_exited"
            elif post_reasons[0] in ("post_stop_inspect_timeout", "post_stop_inspect_failed", "post_stop_inspect_malformed"):
                result["cleanup_status"] = "stop_command_ok_post_state_unverified"
            else:
                result["cleanup_status"] = "stopped_with_abnormal_exit"
                container_may_be_running = False
            raise ControlRunError(post_reasons[0], ",".join(post_reasons))

        result["post_stop_inspect_ok"] = True
        result["cleanup_status"] = "stopped_cleanly"
        container_may_be_running = False

        if actual_w + num_tol_s < w_obs_s:
            raise ControlRunError("stopped_before_common_deadline", "control stopped before t_deadline")

        free_after = round(shutil.disk_usage(disk_path).free / float(1024**3), 4)
        result["free_disk_gib_after"] = free_after
        if free_after < HARD_FLOOR_GIB:
            result["below_hard_floor_after_op"] = True
            raise ControlRunError("below_hard_floor_after_op", f"host free disk {free_after:.2f} GiB fell below {HARD_FLOOR_GIB:.2f} GiB floor")

        summary = rec.summary()
        result["spans_s"] = summary["spans_s"]
        result["unclosed_spans"] = summary["unclosed_spans"]
        result["timing"]["completed"] = True
        result["timing"]["interrupted"] = False
        result["finished_utc"] = dc.utc_now()
        result["completed"] = True
        result["interrupted"] = False
        return result
    except Exception as exc:
        result["interrupted"] = True
        result["completed"] = False
        result["timing"]["completed"] = False
        result["timing"]["interrupted"] = True
        result["rejection_reason"] = exc.code if isinstance(exc, ControlRunError) else type(exc).__name__
        summary = rec.summary()
        result["spans_s"] = summary["spans_s"]
        result["unclosed_spans"] = summary["unclosed_spans"]
        if container_may_be_running and not result["stop_attempted"]:
            result["stop_attempted"] = True
            cleanup_out = runner(compose_base + ["stop"], stop_timeout_s)
            if cleanup_out.timed_out:
                result["stop_succeeded"] = False
                result["cleanup_status"] = "stop_timeout_manual_check_required"
            elif cleanup_out.returncode != 0:
                result["stop_succeeded"] = False
                result["cleanup_status"] = "stop_failed_manual_check_required"
            else:
                result["stop_succeeded"] = True
                result["cleanup_status"] = "emergency_stop_command_ok_state_unverified"
        result["finished_utc"] = dc.utc_now()
        free_after = round(shutil.disk_usage(disk_path).free / float(1024**3), 4)
        result["free_disk_gib_after"] = free_after
        if free_after < HARD_FLOOR_GIB:
            result["below_hard_floor_after_op"] = True
        return result


def build_measured_scan_bundle(
    *,
    scan_dir: Path,
    observation_id: str,
    branch_instance_id: str,
    measured_provenance: Mapping[str, Any],
    uploads_files: Mapping[str, Mapping[str, Any]],
    ownership_mappings_ok: Mapping[str, bool],
    webui_db_row_counts: Mapping[str, int],
    chroma_components: Mapping[str, Any],
    cache_audit: Mapping[str, Any],
    hot_journal_present: bool = False,
    expected_scan_manifest_sha256: str | None = None,
) -> dict[str, Any]:
    """Assemble a real measured `ml1-scan-evidence` bundle using single-read manifest verification.

    Fixes M1 (read-before-verify TOCTOU) and M2 (uncovered files & external manifest pin when
    `expected_scan_manifest_sha256` is supplied). For full M1-M6 end-to-end byte verification
    (including supplemental JSONs and ledger), prefer `measured_evidence.load_and_evaluate_measured_pair()`.
    """
    import os
    import re
    import stat

    def _no_dup_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in pairs:
            if k in out:
                raise ControlRunError("scan_json_duplicate_key", f"duplicate JSON key in scan output: {k}")
            out[k] = v
        return out

    max_manifest_bytes = 4 * 1024 * 1024
    max_json_bytes = 16 * 1024 * 1024
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)

    if scan_dir.is_symlink() or not scan_dir.is_dir():
        raise ControlRunError("scan_dir_invalid", "scan_dir must be a real non-symlink directory")
    manifest_path = scan_dir / "MANIFEST.sha256"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise ControlRunError("scan_manifest_missing", "scan MANIFEST.sha256 missing or symlink")
    m_fd = os.open(str(manifest_path), os.O_RDONLY | o_nofollow)
    try:
        m_chunks: list[bytes] = []
        m_total = 0
        while True:
            ch = os.read(m_fd, 65536)
            if not ch:
                break
            m_total += len(ch)
            if m_total > max_manifest_bytes:
                raise ControlRunError("scan_manifest_too_large", "scan MANIFEST.sha256 exceeds size limit")
            m_chunks.append(ch)
        manifest_bytes = b"".join(m_chunks)
    finally:
        os.close(m_fd)
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
    if expected_scan_manifest_sha256 is not None:
        if not rc._FULL_HEX64_RE.fullmatch(expected_scan_manifest_sha256) or manifest_sha != expected_scan_manifest_sha256:
            raise ControlRunError("scan_manifest_mismatch", "scan MANIFEST.sha256 differs from external expected digest")

    entries: dict[str, str] = {}
    for line in manifest_bytes.decode("utf-8").splitlines():
        if not line:
            continue
        if line.strip() != line:
            raise ControlRunError("scan_manifest_malformed", "manifest line has unexpected surrounding whitespace")
        m = re.fullmatch(r"([0-9a-f]{64})  (.+)", line) or re.fullmatch(r"([0-9a-f]{64}) (\S.+)", line)
        if m is None:
            raise ControlRunError("scan_manifest_malformed", "malformed scan MANIFEST.sha256 entry")
        exp_h, rel = m.group(1), m.group(2)
        if (
            rel in entries
            or rel.startswith("/")
            or rel.endswith("/")
            or "\\" in rel
            or any(seg in ("", ".", "..") for seg in rel.split("/"))
            or rel == "MANIFEST.sha256"
        ):
            raise ControlRunError("scan_manifest_malformed", f"unsafe or duplicate manifest entry: {rel}")
        entries[rel] = exp_h
    required_files = {"summary.json", "observations.json", "details.json"}
    if set(entries.keys()) != required_files:
        raise ControlRunError("scan_manifest_coverage_invalid", "scan manifest must cover exactly summary/observations/details JSON")
    on_disk = set()
    for child in sorted(scan_dir.iterdir()):
        st = os.lstat(child)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise ControlRunError("scan_dir_unexpected_entry", f"unexpected non-regular entry in scan_dir: {child.name}")
        if child.name != "MANIFEST.sha256":
            on_disk.add(child.name)
    if on_disk != required_files:
        raise ControlRunError("scan_dir_uncovered_or_missing_files", "scan_dir contents do not match manifest coverage")

    # Single-read verify-before-parse: read exact bytes once, hash them, then parse ONLY verified bytes!
    verified_docs: dict[str, Any] = {}
    for fname in sorted(required_files):
        fd = os.open(str(scan_dir / fname), os.O_RDONLY | o_nofollow)
        try:
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_json_bytes:
                    raise ControlRunError("scan_file_too_large", f"scan file exceeds size limit: {fname}")
                chunks.append(chunk)
            raw = b"".join(chunks)
        finally:
            os.close(fd)
        if hashlib.sha256(raw).hexdigest() != entries[fname]:
            raise ControlRunError("scan_manifest_mismatch", f"scan file digest mismatch: {fname}")
        try:
            parsed = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_dup_pairs)
        except ControlRunError:
            raise
        except (ValueError, UnicodeDecodeError) as exc:
            raise ControlRunError("scan_json_invalid", f"invalid JSON in {fname}") from exc
        if not isinstance(parsed, dict):
            raise ControlRunError("scan_json_not_object", f"expected JSON object in {fname}")
        verified_docs[fname] = parsed

    summary = verified_docs["summary.json"]
    observations = verified_docs["observations.json"]
    details = verified_docs["details.json"]

    if not isinstance(measured_provenance, Mapping) or not all(
        isinstance(measured_provenance.get(k), str) and measured_provenance[k].strip()
        for k in ("source_kind", "evidence_ref", "capture_utc", "manifest_sha256")
    ):
        raise ControlRunError("measured_provenance_incomplete", "measured_provenance missing required fields")
    if measured_provenance["source_kind"] == "synthetic":
        raise ControlRunError("synthetic_promotion_refused", "cannot promote synthetic evidence into measured bundle")
    if not rc._FULL_HEX64_RE.fullmatch(measured_provenance["manifest_sha256"]):
        raise ControlRunError("measured_provenance_sha_invalid", "manifest_sha256 must be lowercase 64-hex")

    def _reject_synthetic_decl(obj: Any, doc_label: str) -> None:
        if isinstance(obj, Mapping):
            for k, v in obj.items():
                if k in ("synthetic_only", "not_experimental_results", "simulated_only", "allow_synthetic", "allow_synthetic_policy"):
                    if v is not False:
                        raise ControlRunError("synthetic_promotion_refused", f"{doc_label} declares non-measured flag: {k}")
                elif k == "evidence_origin" and v != "measured":
                    raise ControlRunError("synthetic_promotion_refused", f"{doc_label} declares non-measured evidence_origin")
                elif k == "source_kind" and isinstance(v, str) and "synthetic" in v.lower():
                    raise ControlRunError("synthetic_promotion_refused", f"{doc_label} declares synthetic source_kind")
                else:
                    _reject_synthetic_decl(v, doc_label)
        elif isinstance(obj, list):
            for item in obj:
                _reject_synthetic_decl(item, doc_label)

    for d_label, d_obj in (
        ("summary.json", summary),
        ("observations.json", observations),
        ("details.json", details),
        ("cache_audit", cache_audit),
    ):
        _reject_synthetic_decl(d_obj, d_label)

    # Augment details copy with verified supplemental observations (never mutating scan output on disk).
    details_aug = dict(details)
    details_aug["hot_journal_present"] = bool(hot_journal_present)
    details_aug["uploads_files"] = {k: dict(v) for k, v in uploads_files.items()}
    details_aug["ownership_mappings_ok"] = {k: bool(v) for k, v in ownership_mappings_ok.items()}
    details_aug["webui_db_row_counts"] = {k: int(v) for k, v in webui_db_row_counts.items()}
    details_aug["chroma_components"] = dict(chroma_components)

    # Preserve raw scanner summary and observations policy agreement verbatim; full cache/
    # tar-stream SHA-256, symlink, and marker verification is attached separately via cache_audit.
    return {
        "evidence_origin": "measured",
        "synthetic_only": False,
        "not_experimental_results": False,
        "observation_id": observation_id,
        "branch_instance_id": branch_instance_id,
        "scan_manifest_sha256": manifest_sha,
        "measured_provenance": dict(measured_provenance),
        "summary": dict(summary),
        "observations": observations,
        "details": details_aug,
        "cache_audit": dict(cache_audit),
    }


def expected_registry_from_doc(reg_doc: Mapping[str, Any]) -> dict[str, Any]:
    """Convert an on-disk `canaries/registry.py` document into `evaluation.validate_control_gate` shape."""
    records = reg_doc.get("records")
    if not isinstance(records, list) or not records:
        raise ControlRunError("registry_records_missing", "registry document missing non-empty records list")
    canaries: list[dict[str, str]] = []
    for rec in records:
        if not isinstance(rec, Mapping):
            raise ControlRunError("registry_record_malformed", "registry record must be an object")
        cid = rec.get("canary_id")
        kind = rec.get("kind")
        marker = rec.get("marker")
        if not all(isinstance(v, str) and v for v in (cid, kind, marker)):
            raise ControlRunError("registry_record_incomplete", "registry record missing canary_id/kind/marker")
        canaries.append({
            "canary_id": cid,
            "kind": kind,
            "marker_sha256": hashlib.sha256(marker.encode("utf-8")).hexdigest(),
        })
    return {"canaries": canaries}


def evaluate_live_control_gate(
    *,
    t0_bundle: Mapping[str, Any],
    c1_bundle: Mapping[str, Any],
    expected_registry: Mapping[str, Any],
) -> dict[str, Any]:
    """Run unmodified `evaluation.validate_control_gate()` while refusing synthetic bundles."""
    for label, b in (("t0", t0_bundle), ("c1", c1_bundle)):
        if b.get("evidence_origin") != "measured" or b.get("synthetic_only") is not False:
            raise ControlRunError("synthetic_bundle_refused", f"{label} bundle is not verified measured evidence")
    norm_reg = (
        expected_registry_from_doc(expected_registry)
        if "records" in expected_registry and "canaries" not in expected_registry
        else expected_registry
    )
    return ev.validate_control_gate(t0_bundle, c1_bundle, expected_registry=norm_reg)
