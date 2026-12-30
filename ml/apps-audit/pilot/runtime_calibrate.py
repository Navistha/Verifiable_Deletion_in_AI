"""Runtime non-deletion timing calibration adapter for Open WebUI (ML1 P05 R2).

Python 3.11 standard library only. Runs controlled, repeatable **non-deletion** timing
calibration cycles strictly against isolated disposable clones derived from a verified T0
archive. Reuses `calibration.py` (`MonotonicRecorder`, `CalibrationSample`,
`evaluate_calibration`, `validate_calibration_report`) and `compose_verify.py`.

Hard safety boundaries:
- Refuses baseline project `ml1-open-webui`, baseline volume `ml1-open-webui_data`, and
  baseline port `8310` unconditionally.
- HTTP allowlist permits ONLY loopback `GET` (`/health`, `/health/db`, `/ready`,
  `/api/version`, `/api/v1/files/{id}`) and `POST /api/v1/auths/signin`.
- **Never** sends `DELETE`, `PUT`, `PATCH`, or any non-loopback request.
- Credentials and JWT bearer tokens stay strictly in memory and never reach stdout, stderr,
  logs, JSON outputs, or exception messages.
- Preserves interrupted/rejected attempts separately without selective discarding.
- Non-deletion calibration NEVER measures `DELETE` latency and NEVER proves asynchronous
  background completion.
"""
from __future__ import annotations

import dataclasses
import datetime
import hashlib
import http.client
import json
import math
import platform
import re
import shutil
import socket
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
APPS_AUDIT_DIR = HERE.parent
PREP_DIR = APPS_AUDIT_DIR / "preparation"
DEPLOY_DIR = APPS_AUDIT_DIR / "deployments"

for _d in (str(HERE), str(PREP_DIR), str(DEPLOY_DIR)):
    if _d not in sys.path:
        sys.path.insert(0, _d)

import calibration as cal
import compose_verify as cv
import deploycheck as dc
import openwebui_check as ow
import prep_model as pm

BASELINE_PROJECT = "ml1-open-webui"
BASELINE_VOLUME = "ml1-open-webui_data"
BASELINE_PORT = 8310
HARD_FLOOR_GIB = 5.0
MAX_HTTP_BYTES = 128 * 1024
DEFAULT_HTTP_TIMEOUT_S = 30.0
DEFAULT_COMPOSE_TIMEOUT_S = 180.0
DEFAULT_STOP_TIMEOUT_S = 60.0
DEFAULT_HEALTH_INTERVAL_S = 15.0
SUPPORTED_ARCHITECTURES = frozenset({"arm64", "amd64"})
_FULL_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

_ALLOWED_GET_EXACT = frozenset({"/health", "/health/db", "/ready", "/api/version"})
_ALLOWED_GET_FILE_RE = re.compile(r"^/api/v1/files/[A-Za-z0-9_-]{8,80}$")
_ALLOWED_POST_EXACT = frozenset({"/api/v1/auths/signin"})
_ALLOWED_METHODS = frozenset({"GET", "POST"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

_HOOK_COUNT_SCRIPT = r"""
import json, os, shutil, sqlite3, tempfile
src_dir = "/data"
with tempfile.TemporaryDirectory(prefix="ml1-hook-") as td:
    db_src = os.path.join(src_dir, "webui.db")
    if not os.path.isfile(db_src):
        print(json.dumps({"ok": False, "error": "webui_db_missing"}))
        raise SystemExit(0)
    shutil.copy2(db_src, os.path.join(td, "webui.db"))
    for suffix in ("-wal", "-shm", "-journal"):
        p = db_src + suffix
        if os.path.isfile(p):
            shutil.copy2(p, os.path.join(td, "webui.db" + suffix))
    conn = sqlite3.connect("file:" + os.path.join(td, "webui.db") + "?mode=ro", uri=True)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        out = {"ok": True, "functions_rows": None, "webhook_rows": None, "tables_checked": sorted(tables & {"function", "functions", "channel_webhook", "webhook", "webhooks"})}
        for key, cands in (("functions_rows", ("function", "functions")), ("webhook_rows", ("channel_webhook", "webhook", "webhooks"))):
            for t in cands:
                if t in tables:
                    out[key] = int(conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0])
                    break
        print(json.dumps(out))
    finally:
        conn.close()
"""


class CalibrationRunError(Exception):
    """Sanitized runtime calibration failure without secrets or credentials."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclasses.dataclass(frozen=True)
class CmdOutcome:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False


Runner = Callable[[Sequence[str], float], CmdOutcome]


def default_runner(argv: Sequence[str], timeout_s: float) -> CmdOutcome:
    try:
        proc = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        return CmdOutcome(proc.returncode, proc.stdout, proc.stderr, timed_out=False)
    except subprocess.TimeoutExpired:
        return CmdOutcome(-1, "", "command_timed_out", timed_out=True)
    except OSError:
        return CmdOutcome(-1, "", "cannot_run", timed_out=False)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401, N802
        return None


def _default_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def refuse_baseline_target(*, project_name: str, volume_name: str, port: int) -> None:
    """Hard-refuse executing calibration against the protected original baseline."""
    if project_name.strip().lower() == BASELINE_PROJECT.lower():
        raise CalibrationRunError("baseline_project_refused", "refusing calibration against baseline project")
    if volume_name.strip().lower() == BASELINE_VOLUME.lower():
        raise CalibrationRunError("baseline_volume_refused", "refusing calibration against baseline volume")
    if isinstance(port, bool) or not isinstance(port, int) or port == BASELINE_PORT:
        raise CalibrationRunError("baseline_port_refused", "refusing calibration against baseline port 8310")
    if not (pm.ML1_PORT_BLOCK_MIN <= port <= pm.ML1_PORT_BLOCK_MAX):
        raise CalibrationRunError("port_outside_ml1_block", "calibration port must lie in 8300-8399")


def validate_calibration_http_target(method: str, url: str) -> None:
    """Enforce strict loopback GET/POST allowlist; DELETE/PUT/PATCH are always refused."""
    if method not in _ALLOWED_METHODS:
        raise CalibrationRunError("http_method_refused", f"HTTP method {method} is forbidden during calibration")
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname not in _LOOPBACK_HOSTS or parsed.username is not None:
        raise CalibrationRunError("http_non_loopback_refused", "only http loopback URLs are permitted")
    if parsed.query or parsed.fragment:
        raise CalibrationRunError("http_query_refused", "unexpected query or fragment on calibration URL")
    path = parsed.path
    if method == "GET":
        if path in _ALLOWED_GET_EXACT or _ALLOWED_GET_FILE_RE.fullmatch(path):
            return
        raise CalibrationRunError("http_path_refused", "GET path outside calibration allowlist")
    if method == "POST":
        if path in _ALLOWED_POST_EXACT:
            return
        raise CalibrationRunError("http_path_refused", "POST path outside calibration allowlist")


def _http_json(
    method: str,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    payload: Mapping[str, Any] | None = None,
    timeout_s: float = DEFAULT_HTTP_TIMEOUT_S,
    opener: Any = None,
) -> tuple[int | None, dict[str, Any] | None, str | None]:
    validate_calibration_http_target(method, url)
    data = json.dumps(payload, ensure_ascii=True, allow_nan=False).encode("utf-8") if payload is not None else None
    req_headers = {"Accept": "application/json"}
    if data is not None:
        req_headers["Content-Type"] = "application/json"
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    client = opener or _default_opener()
    try:
        with client.open(req, timeout=timeout_s) as resp:
            status = getattr(resp, "status", None)
            raw = resp.read(MAX_HTTP_BYTES + 1)
    except urllib.error.HTTPError as exc:
        exc.close()
        return exc.code, None, "http_error"
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (socket.timeout, TimeoutError)):
            return None, None, "timeout"
        return None, None, "connection_error"
    except (socket.timeout, TimeoutError):
        return None, None, "timeout"
    except http.client.HTTPException:
        return None, None, "bad_response"
    except OSError:
        return None, None, "connection_error"
    if len(raw) > MAX_HTTP_BYTES:
        return status, None, "too_large"
    try:
        body = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return status, None, "not_json"
    if not isinstance(body, dict):
        return status, None, "not_object"
    return status, body, None


def _parse_iso_utc(raw: str) -> datetime.datetime | None:
    try:
        # Docker emits RFC3339Nano (e.g. 2026-12-27T08:18:11.022122424Z). Truncate >6 fractional digits.
        text = raw.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        if "." in text:
            head, rest = text.split(".", 1)
            tz_pos = max(rest.find("+"), rest.find("-"))
            frac, tz = (rest[:tz_pos], rest[tz_pos:]) if tz_pos >= 0 else (rest, "")
            text = f"{head}.{frac[:6].ljust(6, '0')}{tz}"
        dt = datetime.datetime.fromisoformat(text)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return None


def compute_healthcheck_intervals(health_log: Any) -> list[float]:
    """Compute observed start-to-start healthcheck intervals (seconds) from State.Health.Log."""
    if not isinstance(health_log, list) or len(health_log) < 2:
        return []
    starts: list[datetime.datetime] = []
    for entry in health_log:
        if isinstance(entry, Mapping) and isinstance(entry.get("Start"), str):
            dt = _parse_iso_utc(entry["Start"])
            if dt is not None:
                starts.append(dt)
    intervals: list[float] = []
    for a, b in zip(starts, starts[1:]):
        diff = (b - a).total_seconds()
        if math.isfinite(diff) and diff >= 0.0:
            intervals.append(round(diff, 4))
    return intervals


def _parse_docker_stats_mem_cpu(raw: str) -> dict[str, str | None]:
    parts = [p.strip() for p in raw.strip().split("|")]
    if len(parts) < 4:
        return {"mem_usage": None, "mem_pct": None, "cpu_pct": None, "net_io": None, "block_io": None}
    return {
        "mem_usage": parts[0],
        "mem_pct": parts[1],
        "cpu_pct": parts[2],
        "net_io": parts[3],
        "block_io": parts[4] if len(parts) > 4 else None,
    }


def _check_disk_free_gib(disk_path: Path, floor_gib: float = HARD_FLOOR_GIB) -> float:
    free_gib = shutil.disk_usage(disk_path).free / float(1024**3)
    if free_gib < floor_gib:
        raise CalibrationRunError("below_hard_floor", f"host free disk {free_gib:.2f} GiB is below {floor_gib:.2f} GiB floor")
    return round(free_gib, 4)


def inspect_hook_table_rows(
    volume_name: str,
    image_ref: str,
    *,
    runner: Runner = default_runner,
    timeout_s: float = 60.0,
) -> dict[str, Any]:
    """Read-only SQLite check for Open WebUI `function(s)` and `webhook(s)` row counts on a stopped clone."""
    if volume_name.strip().lower() == BASELINE_VOLUME.lower():
        raise CalibrationRunError("baseline_volume_refused", "use a disposable clone for hook inspection")
    cmd = [
        "docker", "run", "--rm", "--pull", "never", "--network", "none",
        "--read-only", "--tmpfs", "/tmp:rw,mode=1777",
        "--mount", f"type=volume,source={volume_name},target=/data,readonly,volume-nocopy",
        "--entrypoint", "python3", image_ref, "-c", _HOOK_COUNT_SCRIPT,
    ]
    out = runner(cmd, timeout_s)
    if out.timed_out:
        return {"ok": False, "functions_rows": None, "webhook_rows": None, "error": "docker_hook_check_timeout"}
    if out.returncode != 0:
        return {"ok": False, "functions_rows": None, "webhook_rows": None, "error": "docker_hook_check_failed"}
    try:
        parsed = json.loads(out.stdout)
    except ValueError:
        return {"ok": False, "functions_rows": None, "webhook_rows": None, "error": "hook_json_invalid"}
    if not isinstance(parsed, dict) or parsed.get("ok") is not True:
        return {"ok": False, "functions_rows": None, "webhook_rows": None, "error": "hook_check_error"}
    for key in ("functions_rows", "webhook_rows"):
        val = parsed.get(key)
        if val is not None and (isinstance(val, bool) or not isinstance(val, int) or val < 0):
            return {"ok": False, "functions_rows": None, "webhook_rows": None, "error": "hook_count_invalid"}
    return parsed


def _parse_single_inspect_object(raw_stdout: str, *, err_code: str) -> dict[str, Any]:
    """Parse `docker inspect` JSON strictly as a 1-element list containing a dict."""
    try:
        parsed = json.loads(raw_stdout)
    except ValueError as exc:
        raise CalibrationRunError(err_code, "docker inspect returned invalid JSON") from exc
    if not isinstance(parsed, list) or len(parsed) != 1 or not isinstance(parsed[0], dict):
        raise CalibrationRunError(err_code, "docker inspect output must be a single-object JSON array")
    return parsed[0]


def _container_id_matches(observed_id: Any, requested_id: str) -> bool:
    if not isinstance(observed_id, str) or not dc.CONTAINER_ID_RE.fullmatch(observed_id):
        return False
    req = requested_id.strip().lower()
    obs = observed_id.lower()
    if obs == req:
        return True
    return len(req) >= 12 and obs.startswith(req)


def _strict_live_env_map(container: Mapping[str, Any]) -> tuple[dict[str, str], list[str]]:
    """Parse Container Config.Env, flagging duplicate keys or malformed entries."""
    cfg = container.get("Config")
    if not isinstance(cfg, Mapping):
        return {}, ["container_config_missing"]
    raw_env = cfg.get("Env")
    if not isinstance(raw_env, list):
        return {}, ["container_env_missing"]
    env: dict[str, str] = {}
    dupes: list[str] = []
    for item in raw_env:
        if not isinstance(item, str) or "=" not in item:
            return {}, ["container_env_malformed"]
        key, _, value = item.partition("=")
        if key in env:
            dupes.append(key)
        env[key] = value
    if dupes:
        return {}, ["container_env_duplicate_key"]
    return env, []


def verify_live_container_identity_and_mounts(
    *,
    requested_cid: str,
    container: Mapping[str, Any],
    image: Mapping[str, Any],
    branch: pm.BranchSpec,
    approved_compose_cfg: Mapping[str, Any],
    expected_architecture: str,
    expected_baseline_secret_sha256: str,
) -> tuple[str, list[str]]:
    """Verify full live container identity, mounts, and parity with approved Compose config.

    Reuses `deploycheck.verify_identity()` against `openwebui_check.expected_identity()`
    and adds stricter checks required for disposable calibration clones: exact single
    writable volume mount at `/app/backend/data`, zero extra/bind/tmpfs mounts, baseline
    volume exclusion, live running state, duplicate-env rejection, and in-memory secret
    SHA-256 parity (never returned, logged, or stored).
    """
    reasons: list[str] = []
    live_id = container.get("Id")
    if not _container_id_matches(live_id, requested_cid):
        reasons.append("container_id_mismatch")
        return "", reasons
    assert isinstance(live_id, str)

    if expected_architecture not in SUPPORTED_ARCHITECTURES:
        reasons.append("unsupported_architecture")
        return live_id, reasons

    state = container.get("State")
    if dc.container_activity(state) != "live" or not isinstance(state, Mapping) or state.get("Status") != "running":
        reasons.append("container_not_running")

    # Strict full mount verification (must be exactly one writable volume mount matching branch).
    raw_mounts = container.get("Mounts")
    if not isinstance(raw_mounts, list) or len(raw_mounts) == 0:
        reasons.append("runtime_mounts_missing")
    else:
        if any(not isinstance(m, Mapping) for m in raw_mounts):
            reasons.append("runtime_mounts_malformed")
        else:
            for m in raw_mounts:
                m_name = m.get("Name")
                if isinstance(m_name, str) and m_name.strip().lower() == BASELINE_VOLUME.lower():
                    reasons.append("baseline_volume_mounted")
            if len(raw_mounts) != 1:
                reasons.append("unexpected_extra_mount")
            else:
                m = raw_mounts[0]
                if m.get("Type") != "volume":
                    reasons.append("runtime_mount_not_volume")
                if m.get("Name") != branch.volume_name:
                    reasons.append("runtime_mount_volume_mismatch")
                if m.get("Destination") != ow.DATA_TARGET:
                    reasons.append("runtime_mount_destination_mismatch")
                if m.get("RW") is not True:
                    reasons.append("runtime_mount_not_writable")

    # Reuse published deploycheck.verify_identity() against openwebui_check.expected_identity().
    expected_id = ow.expected_identity(branch.project_name, branch.port, expected_architecture)
    id_check = dc.verify_identity("runtime_identity", container, image, expected_id)
    if id_check.status != dc.PASS:
        reasons.append("deploycheck_identity_mismatch")

    # Cross-check live container against the approved Compose config rendered earlier.
    svc = ((approved_compose_cfg.get("services") or {}).get(branch.service_name)) if isinstance(approved_compose_cfg.get("services"), Mapping) else None
    vols = approved_compose_cfg.get("volumes") if isinstance(approved_compose_cfg.get("volumes"), Mapping) else None
    if not isinstance(svc, Mapping) or not isinstance(vols, Mapping):
        reasons.append("approved_compose_structure_missing")
    else:
        cfg_cfg = container.get("Config") if isinstance(container.get("Config"), Mapping) else {}
        if cfg_cfg.get("Image") != svc.get("image") or svc.get("image") != branch.pinned_image:
            reasons.append("live_image_vs_compose_mismatch")
        vol_entry = vols.get("data")
        if not isinstance(vol_entry, Mapping) or vol_entry.get("name") != branch.volume_name:
            reasons.append("live_volume_vs_compose_mismatch")
        live_env, env_errs = _strict_live_env_map(container)
        reasons.extend(env_errs)
        if not env_errs:
            approved_env = svc.get("environment") if isinstance(svc.get("environment"), Mapping) else {}
            for k, v in ow.COMPOSE_ENV.items():
                if live_env.get(k) != v or approved_env.get(k) != v:
                    reasons.append("live_env_vs_compose_mismatch")
                    break
            live_secret = live_env.get("WEBUI_SECRET_KEY")
            if not isinstance(live_secret, str) or not live_secret:
                reasons.append("live_secret_missing")
            elif hashlib.sha256(live_secret.encode("utf-8")).hexdigest() != expected_baseline_secret_sha256:
                reasons.append("live_secret_mismatch_vs_baseline")

    return live_id, sorted(set(reasons))


def verify_post_stop_state(
    *,
    expected_cid: str,
    inspect_outcome: CmdOutcome,
) -> tuple[dict[str, Any], list[str]]:
    """Fail-closed post-stop container state verification.

    Requires successful non-timed-out inspect, well-formed single-object JSON matching
    `expected_cid`, `Status == "exited"`, strict int `ExitCode == 0`, strict bool
    `OOMKilled is False`, and `Running`/`Paused`/`Restarting` all strict bool `False`.
    """
    obs: dict[str, Any] = {
        "state_after_stop": None,
        "running_after_stop": None,
        "exit_code_after_stop": None,
        "oom_killed": None,
    }
    if inspect_outcome.timed_out:
        return obs, ["post_stop_inspect_timeout"]
    if inspect_outcome.returncode != 0:
        return obs, ["post_stop_inspect_failed"]
    try:
        post_obj = _parse_single_inspect_object(inspect_outcome.stdout, err_code="post_stop_inspect_malformed")
    except CalibrationRunError as exc:
        return obs, [exc.code]

    reasons: list[str] = []
    if not _container_id_matches(post_obj.get("Id"), expected_cid):
        reasons.append("post_stop_container_id_mismatch")
        return obs, reasons

    state = post_obj.get("State")
    if not isinstance(state, Mapping):
        reasons.append("post_stop_state_missing")
        return obs, reasons

    status = state.get("Status")
    running = state.get("Running")
    exit_code = state.get("ExitCode")
    oom_killed = state.get("OOMKilled")

    if isinstance(status, str):
        obs["state_after_stop"] = status
    if isinstance(running, bool):
        obs["running_after_stop"] = running
    if not isinstance(exit_code, bool) and isinstance(exit_code, int):
        obs["exit_code_after_stop"] = exit_code
    if isinstance(oom_killed, bool):
        obs["oom_killed"] = oom_killed

    if dc.container_activity(state) != "stopped":
        reasons.append("post_stop_not_stopped")
    if status != "exited":
        reasons.append("post_stop_status_not_exited")
    if isinstance(exit_code, bool) or not isinstance(exit_code, int):
        reasons.append("post_stop_exit_code_invalid")
    elif exit_code != 0:
        reasons.append("post_stop_exit_nonzero")
    if not isinstance(oom_killed, bool):
        reasons.append("post_stop_oom_flag_invalid")
    elif oom_killed is True:
        reasons.append("post_stop_oom_killed")

    return obs, sorted(set(reasons))


def load_target_credentials_and_file_id(
    credentials_path: Path,
    mappings_path: Path,
    *,
    canary_kind: str = "target",
) -> tuple[str, str, str, str]:
    """Read synthetic target (email, password, app_user_id, app_file_id) strictly in memory."""
    creds = json.loads(credentials_path.read_text(encoding="utf-8"))
    mappings = json.loads(mappings_path.read_text(encoding="utf-8"))
    if not isinstance(creds, Mapping) or not isinstance(mappings, Mapping):
        raise CalibrationRunError("creds_or_mappings_malformed", "credentials/mappings must be JSON objects")
    users_map = creds.get("users")
    files_map = mappings.get("files")
    if not isinstance(users_map, Mapping) or not isinstance(files_map, Mapping):
        raise CalibrationRunError("creds_or_mappings_malformed", "credentials/mappings missing users or files dict")
    for cid, entry in users_map.items():
        if isinstance(entry, Mapping) and entry.get("kind") == canary_kind:
            fentry = files_map.get(cid)
            if not isinstance(fentry, Mapping):
                raise CalibrationRunError("file_mapping_missing", f"no mapped file for canary kind {canary_kind}")
            email = entry.get("email")
            password = entry.get("password")
            app_uid = fentry.get("app_user_id")
            app_fid = fentry.get("app_file_id")
            if all(isinstance(v, str) and v for v in (email, password, app_uid, app_fid)):
                return email, password, app_uid, app_fid
            raise CalibrationRunError("creds_or_mappings_incomplete", "missing string field in synthetic creds/mappings")
    raise CalibrationRunError("canary_kind_not_found", f"no user found for canary kind {canary_kind}")


def run_single_calibration_sample(
    *,
    sample_id: str,
    run_id: str,
    branch: pm.BranchSpec,
    compose_file: Path,
    override_file: Path,
    env_file: Path,
    credentials_path: Path,
    mappings_path: Path,
    disk_path: Path,
    cycle_index: int,
    clone_id: str,
    warmup_note: str,
    expected_baseline_secret_sha256: str,
    expected_architecture: str | None = None,
    runner: Runner = default_runner,
    opener: Any = None,
    clock: Callable[[], float] = __import__("time").monotonic,
    http_timeout_s: float = DEFAULT_HTTP_TIMEOUT_S,
    compose_timeout_s: float = DEFAULT_COMPOSE_TIMEOUT_S,
    stop_timeout_s: float = DEFAULT_STOP_TIMEOUT_S,
) -> tuple[cal.CalibrationSample | None, dict[str, Any]]:
    """Run one non-deletion calibration cycle and fail closed on any unverified state."""
    refuse_baseline_target(project_name=branch.project_name, volume_name=branch.volume_name, port=branch.port)
    if not isinstance(expected_baseline_secret_sha256, str) or not _FULL_HEX64_RE.fullmatch(expected_baseline_secret_sha256):
        raise CalibrationRunError("baseline_secret_digest_invalid", "expected_baseline_secret_sha256 must be lowercase 64-hex")
    arch = expected_architecture if expected_architecture is not None else ow.native_architecture(platform.machine())
    if arch not in SUPPORTED_ARCHITECTURES:
        raise CalibrationRunError("unsupported_architecture", f"unsupported architecture: {arch}")

    free_before = _check_disk_free_gib(disk_path)
    started_utc = dc.utc_now()
    rec = cal.MonotonicRecorder(clock=clock)
    base_url = f"http://127.0.0.1:{branch.port}"
    compose_base = [
        "docker", "compose", "-p", branch.project_name,
        "--env-file", str(env_file),
        "-f", str(compose_file),
        "-f", str(override_file),
    ]

    record: dict[str, Any] = {
        "sample_id": sample_id,
        "run_id": run_id,
        "clone_id": clone_id,
        "project_name": branch.project_name,
        "volume_name": branch.volume_name,
        "port": branch.port,
        "cycle_index": cycle_index,
        "warmup_note": warmup_note,
        "started_utc": started_utc,
        "finished_utc": None,
        "free_disk_gib_before": free_before,
        "free_disk_gib_after": None,
        "below_hard_floor_after_op": False,
        "completed": False,
        "interrupted": False,
        "rejection_reason": None,
        "rejection_details": [],
        "delete_requests_sent": 0,
        "compose_config_ok": False,
        "runtime_identity_verified": False,
        "runtime_mounts_verified": False,
        "container_id_short": None,
        "health_checks_ok": False,
        "version_verified": None,
        "healthcheck_intervals_s": [],
        "healthcheck_interval_s_used": None,
        "healthcheck_interval_source": None,
        "docker_stats": None,
        "hook_counts": None,
        "hook_counts_incomplete": None,
        "spans_s": {},
        "unclosed_spans": [],
        "stop_attempted": False,
        "stop_succeeded": None,
        "post_stop_inspect_ok": False,
        "state_after_stop": None,
        "running_after_stop": None,
        "exit_code_after_stop": None,
        "oom_killed": None,
        "cleanup_status": "not_needed",
        "provenance_ref": f"{run_id}:{sample_id}",
    }

    container_may_be_running = False
    try:
        # 1. Verify rendered Compose config strictly in memory (never expose WEBUI_SECRET_KEY).
        cfg_out = runner(compose_base + ["config", "--format", "json"], 30.0)
        if cfg_out.timed_out:
            raise CalibrationRunError("compose_config_timeout", "docker compose config timed out")
        if cfg_out.returncode != 0:
            raise CalibrationRunError("compose_config_failed", "docker compose config failed")
        try:
            cfg = json.loads(cfg_out.stdout)
        except ValueError as exc:
            raise CalibrationRunError("compose_config_invalid_json", "docker compose config returned invalid JSON") from exc
        plan_stub_res, sec_fp, _ = cv._verify_branch_compose_internal(
            cfg,
            branch,
            baseline_volume_name=BASELINE_VOLUME,
            expect_read_only=False,
            compose_cli_json_defaults=True,
        )
        if not plan_stub_res["config_ok"]:
            raise CalibrationRunError("compose_verify_failed", ",".join(plan_stub_res["reasons"]))
        if sec_fp != expected_baseline_secret_sha256:
            raise CalibrationRunError("secret_mismatch_vs_baseline", "branch secret digest does not match baseline")
        record["compose_config_ok"] = True

        # 2. Load synthetic target user credentials & file ID strictly in memory.
        email, password, expected_uid, file_id = load_target_credentials_and_file_id(credentials_path, mappings_path)

        # 3. Start container and wait until healthy.
        rec.start("startup_s")
        container_may_be_running = True
        up_out = runner(compose_base + ["up", "-d", "--wait", "--pull", "never", "--no-build"], compose_timeout_s)
        startup_s = rec.stop("startup_s")
        if up_out.timed_out:
            raise CalibrationRunError("compose_up_timeout", "docker compose up --wait timed out")
        if up_out.returncode != 0:
            raise CalibrationRunError("compose_up_failed", "docker compose up --wait failed")

        # 4. Verify complete live container identity, mounts, and Compose parity BEFORE any HTTP call.
        ps_out = runner(compose_base + ["ps", "-q", branch.service_name], 30.0)
        if ps_out.timed_out:
            raise CalibrationRunError("container_ps_timeout", "docker compose ps timed out")
        ps_lines = [line.strip() for line in ps_out.stdout.splitlines() if line.strip()] if ps_out.returncode == 0 else []
        if len(ps_lines) != 1 or not dc.CONTAINER_ID_RE.fullmatch(ps_lines[0]):
            raise CalibrationRunError("container_id_missing", "could not resolve unique running container id")
        cid = ps_lines[0]

        ins_out = runner(["docker", "inspect", "--type", "container", cid], 30.0)
        if ins_out.timed_out:
            raise CalibrationRunError("container_inspect_timeout", "docker inspect timed out")
        if ins_out.returncode != 0:
            raise CalibrationRunError("container_inspect_failed", "docker inspect failed")
        ins = _parse_single_inspect_object(ins_out.stdout, err_code="container_inspect_malformed")

        image_id = dc.allowed(ins.get("Image"), dc.DIGEST_RE)
        if image_id is None:
            raise CalibrationRunError("image_id_missing", "container inspect missing image digest")
        img_out = runner(["docker", "image", "inspect", image_id], 30.0)
        if img_out.timed_out:
            raise CalibrationRunError("image_inspect_timeout", "docker image inspect timed out")
        if img_out.returncode != 0:
            raise CalibrationRunError("image_inspect_failed", "docker image inspect failed")
        img_ins = _parse_single_inspect_object(img_out.stdout, err_code="image_inspect_malformed")

        live_full_id, id_reasons = verify_live_container_identity_and_mounts(
            requested_cid=cid,
            container=ins,
            image=img_ins,
            branch=branch,
            approved_compose_cfg=cfg,
            expected_architecture=arch,
            expected_baseline_secret_sha256=expected_baseline_secret_sha256,
        )
        if id_reasons:
            record["rejection_details"] = id_reasons
            mount_fail_codes = {
                "runtime_mounts_missing",
                "runtime_mounts_malformed",
                "baseline_volume_mounted",
                "unexpected_extra_mount",
                "runtime_mount_not_volume",
                "runtime_mount_volume_mismatch",
                "runtime_mount_destination_mismatch",
                "runtime_mount_not_writable",
            }
            if any(r in mount_fail_codes for r in id_reasons):
                raise CalibrationRunError("runtime_mount_mismatch", ",".join(id_reasons))
            raise CalibrationRunError("runtime_identity_mismatch", ",".join(id_reasons))

        record["runtime_mounts_verified"] = True
        record["runtime_identity_verified"] = True
        record["container_id_short"] = live_full_id[:12]

        # Health, db health, ready, version checks (GET allowlist only).
        for ep in ("/health", "/health/db", "/ready"):
            st_code, body, err = _http_json("GET", f"{base_url}{ep}", timeout_s=http_timeout_s, opener=opener)
            if err is not None or st_code != 200 or not isinstance(body, dict) or body.get("status") is not True:
                raise CalibrationRunError("health_endpoint_failed", f"endpoint {ep} failed (status={st_code}, err={err})")
        record["health_checks_ok"] = True
        vst, vbody, verr = _http_json("GET", f"{base_url}/api/version", timeout_s=http_timeout_s, opener=opener)
        if verr is not None or vst != 200 or not isinstance(vbody, dict) or vbody.get("version") != "0.13.5":
            raise CalibrationRunError("version_check_failed", "unexpected /api/version response")
        record["version_verified"] = "0.13.5"

        # 5. Timed synthetic user sign-in (POST /api/v1/auths/signin; JWT kept strictly in memory).
        rec.start("signin_s")
        sst, sbody, serr = _http_json(
            "POST",
            f"{base_url}/api/v1/auths/signin",
            payload={"email": email, "password": password},
            timeout_s=http_timeout_s,
            opener=opener,
        )
        signin_s = rec.stop("signin_s")
        token = sbody.get("token") if (serr is None and sst == 200 and isinstance(sbody, dict)) else None
        if not isinstance(token, str) or not token:
            raise CalibrationRunError("signin_failed", f"synthetic signin failed (status={sst}, err={serr})")

        # 6. Timed permitted file retrieval (GET /api/v1/files/{id}; ZERO DELETE).
        rec.start("get_file_s")
        fst, fbody, ferr = _http_json(
            "GET",
            f"{base_url}/api/v1/files/{file_id}",
            headers={"Authorization": f"Bearer {token}"},
            timeout_s=http_timeout_s,
            opener=opener,
        )
        get_file_s = rec.stop("get_file_s")
        token = ""  # discard immediately
        if (
            ferr is not None
            or fst != 200
            or not isinstance(fbody, dict)
            or fbody.get("id") != file_id
            or fbody.get("user_id") != expected_uid
        ):
            raise CalibrationRunError("get_file_failed", f"file retrieval verification failed (status={fst}, err={ferr})")

        # 7. Capture live docker stats snapshot + healthcheck log.
        stats_out = runner(
            ["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}|{{.MemPerc}}|{{.CPUPerc}}|{{.NetIO}}|{{.BlockIO}}", live_full_id],
            30.0,
        )
        if not stats_out.timed_out and stats_out.returncode == 0:
            record["docker_stats"] = _parse_docker_stats_mem_cpu(stats_out.stdout)
        ins_hc_out = runner(["docker", "inspect", "--type", "container", "--format", "{{json .State.Health.Log}}", live_full_id], 30.0)
        if not ins_hc_out.timed_out and ins_hc_out.returncode == 0 and ins_hc_out.stdout.strip():
            try:
                hc_log = json.loads(ins_hc_out.stdout)
                record["healthcheck_intervals_s"] = compute_healthcheck_intervals(hc_log)
            except ValueError:
                record["healthcheck_intervals_s"] = []

        # 8. Timed clean shutdown (docker compose stop) + fail-closed post-stop verification.
        rec.start("shutdown_s")
        record["stop_attempted"] = True
        stop_out = runner(compose_base + ["stop"], stop_timeout_s)
        shutdown_s = rec.stop("shutdown_s")
        if stop_out.timed_out:
            record["stop_succeeded"] = False
            record["cleanup_status"] = "stop_timeout_manual_check_required"
            raise CalibrationRunError("compose_stop_timeout", "docker compose stop timed out")
        if stop_out.returncode != 0:
            record["stop_succeeded"] = False
            record["cleanup_status"] = "stop_failed_manual_check_required"
            raise CalibrationRunError("compose_stop_failed", "docker compose stop failed")
        record["stop_succeeded"] = True

        post_ins = runner(["docker", "inspect", "--type", "container", live_full_id], 30.0)
        post_obs, post_reasons = verify_post_stop_state(expected_cid=live_full_id, inspect_outcome=post_ins)
        record.update(post_obs)
        if post_reasons:
            record["rejection_details"] = post_reasons
            if "post_stop_not_stopped" in post_reasons or "post_stop_status_not_exited" in post_reasons:
                record["cleanup_status"] = "post_stop_state_not_clean_exited"
            elif post_reasons[0] in ("post_stop_inspect_timeout", "post_stop_inspect_failed", "post_stop_inspect_malformed"):
                record["cleanup_status"] = "stop_command_ok_post_state_unverified"
            else:
                record["cleanup_status"] = "stopped_with_abnormal_exit"
                container_may_be_running = False
            raise CalibrationRunError(post_reasons[0], ",".join(post_reasons))

        record["post_stop_inspect_ok"] = True
        record["cleanup_status"] = "stopped_cleanly"
        container_may_be_running = False

        # 9. Read-only hook table row counts on stopped clone.
        hooks = inspect_hook_table_rows(branch.volume_name, branch.pinned_image, runner=runner)
        record["hook_counts"] = hooks
        record["hook_counts_incomplete"] = (
            hooks.get("ok") is not True
            or hooks.get("functions_rows") is None
            or hooks.get("webhook_rows") is None
        )

        # Record exact healthcheck input provenance (observed vs configured fallback).
        if record["healthcheck_intervals_s"]:
            hc_interval = max(record["healthcheck_intervals_s"])
            hc_source = "observed_health_log_max"
        else:
            hc_interval = DEFAULT_HEALTH_INTERVAL_S
            hc_source = "configured_default_fallback"
        record["healthcheck_interval_s_used"] = hc_interval
        record["healthcheck_interval_source"] = hc_source

        free_after = round(shutil.disk_usage(disk_path).free / float(1024**3), 4)
        record["free_disk_gib_after"] = free_after
        if free_after < HARD_FLOOR_GIB:
            record["below_hard_floor_after_op"] = True
            raise CalibrationRunError("below_hard_floor_after_op", f"host free disk {free_after:.2f} GiB fell below {HARD_FLOOR_GIB:.2f} GiB floor")

        summary = rec.summary()
        record["spans_s"] = summary["spans_s"]
        record["unclosed_spans"] = summary["unclosed_spans"]
        record["finished_utc"] = dc.utc_now()
        record["completed"] = True
        record["interrupted"] = False
        sample = cal.CalibrationSample(
            sample_id=sample_id,
            branch_role="disposable_clone",
            startup_s=startup_s,
            signin_s=signin_s,
            get_file_s=get_file_s,
            shutdown_s=shutdown_s,
            healthcheck_interval_s=hc_interval,
            post_action_idle_s=0.0,
            completed=True,
            interrupted=False,
            evidence_origin="measured",
            provenance_ref=record["provenance_ref"],
            functions_table_rows=hooks.get("functions_rows"),
            webhook_table_rows=hooks.get("webhook_rows"),
        )
        return sample, record
    except Exception as exc:
        record["interrupted"] = True
        record["completed"] = False
        record["rejection_reason"] = exc.code if isinstance(exc, CalibrationRunError) else type(exc).__name__
        summary = rec.summary()
        record["spans_s"] = summary["spans_s"]
        record["unclosed_spans"] = summary["unclosed_spans"]
        if container_may_be_running and not record["stop_attempted"]:
            record["stop_attempted"] = True
            cleanup_out = runner(compose_base + ["stop"], stop_timeout_s)
            if cleanup_out.timed_out:
                record["stop_succeeded"] = False
                record["cleanup_status"] = "stop_timeout_manual_check_required"
            elif cleanup_out.returncode != 0:
                record["stop_succeeded"] = False
                record["cleanup_status"] = "stop_failed_manual_check_required"
            else:
                record["stop_succeeded"] = True
                record["cleanup_status"] = "emergency_stop_command_ok_state_unverified"
        record["finished_utc"] = dc.utc_now()
        free_after = round(shutil.disk_usage(disk_path).free / float(1024**3), 4)
        record["free_disk_gib_after"] = free_after
        if free_after < HARD_FLOOR_GIB:
            record["below_hard_floor_after_op"] = True
        return None, record


def sensitivity_analysis(
    samples: Sequence[cal.CalibrationSample],
    sample_records: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Compare candidate timing parameters across subsets to quantify warm-up & clone sensitivity."""
    by_id = {r["sample_id"]: r for r in sample_records if isinstance(r, Mapping) and "sample_id" in r}
    valid_completed = [s for s in samples if s.completed and not s.interrupted]
    cal1_only = [s for s in valid_completed if by_id.get(s.sample_id, {}).get("clone_id") == "cal1"]
    no_cold_warmup = [s for s in cal1_only if by_id.get(s.sample_id, {}).get("cycle_index", 0) >= 2]

    def _summarize(subset: Sequence[cal.CalibrationSample], min_n: int) -> dict[str, Any]:
        ev = cal.evaluate_calibration(subset, min_samples=min_n)
        return {
            "count": len(subset),
            "status": ev["status"],
            "candidate_parameters": ev["candidate_parameters"],
            "observed_stats_s": ev.get("observed_stats_s"),
        }

    return {
        "all_valid_min5": _summarize(valid_completed, 5),
        "cal1_shared_clone_min5": _summarize(cal1_only, 5) if len(cal1_only) >= 2 else None,
        "cal1_excluding_cycle1_warmup": _summarize(no_cold_warmup, 2) if len(no_cold_warmup) >= 2 else None,
        "floor_15s_healthcheck_sensitivity": (
            cal.evaluate_calibration(valid_completed, min_samples=5, min_settle_floor_s=15.0)["candidate_parameters"]
            if len(valid_completed) >= 5
            else None
        ),
        "floor_30s_conservative_sensitivity": (
            cal.evaluate_calibration(valid_completed, min_samples=5, min_settle_floor_s=30.0)["candidate_parameters"]
            if len(valid_completed) >= 5
            else None
        ),
        "note": (
            "Small-sample linear p95 is a pilot-sizing heuristic, not a validated tail bound. "
            "Shared-clone cycles exhibit temporal/cache dependence; compare against fresh-clone cycle."
        ),
    }
