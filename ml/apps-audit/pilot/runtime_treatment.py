"""Offline-prepared live single-DELETE treatment branch (Branch D) adapter for Open WebUI (ML1 P05 R3).

Python 3.11 standard library only. Connects the reviewed preservation (`compare`),
preparation (`compose_verify`, `prep_model`), calibration (`calibration`, `runtime_calibrate`),
control (`runtime_control`), timing policy (`timing_policy`), evaluation (`evaluation`),
and reporting (`reporting`) helpers into one fail-closed treatment adapter.

HARD SAFETY BOUNDARIES:
- **Execution is DISABLED by default** (`execution_enabled=False`). Running requires
  explicit `execution_enabled=True`, a non-empty `owner_authorization_token`, matching
  `authorized_pair_id == pair_id`, matching `authorized_target_file_id == target_file_id`,
  and an explicit safe durable `attempt_state_dir` outside tracked repository paths.
- **Persistent single-attempt protection (`TreatmentAttemptStore`):** acquires non-blocking
  exclusive `fcntl.flock` locks (per `pair_id` and per `volume_name`), writes an fsynced
  `O_CREAT|O_EXCL|O_NOFOLLOW` claim before container startup, durably records
  `intent_recorded` (`delete_attempted=True`, `reconciliation_required=True`) **strictly
  before** invoking `_http_delete_json`, never stores auth secrets/credentials/emails/file
  IDs, refuses duplicate or concurrent attempts across threads and processes, and never
  permits retrying a sent or uncertain mutation even after explicit reconciliation.
- **Published control provenance binding:** default primary R3 mode binds strictly to
  published `C2` (`open-webui-p05f-r3-c-002`, `timing-freeze-v2.json` SHA-256
  `a09484ed...36bf`, and exact `C2` monotonic timing fields) and independently verifies
  derived timing coherence via `calibration._check_branch_timing_coherence()`. Future
  experiments pass an explicit `ControlBindingSpec`. Historical descriptive `C1`
  (`open-webui-p05f-r3-c-001`) is always refused for primary treatment pairing.
- **Execution-record consistency:** `evaluate_and_report_treatment_pair()` runs
  `validate_treatment_execution_record()` before attribution or reporting; contradictory
  or incomplete records fail closed (`evidence_valid=False`, `overall_status="invalidated_pair"`,
  `statistically_eligible=False`) while preserving observed descriptive metadata.
- Refuses baseline (`ml1-open-webui`/`_data`/`:8310`), all calibration clones (`cal1`,
  `cal2`, `fcal1`..`fcal5`), historical descriptive `C1` (`ml1-open-webui-p05f-c`/`_data`/`:8311`),
  and matched-control candidate `C2` (`ml1-open-webui-p05f-c2`/`_data`/`:8318`).
- Permits ONLY loopback `GET` (`/health`, `/health/db`, `/ready`, `/api/version`,
  `/api/v1/files/{target_file_id}`), `POST /api/v1/auths/signin`, and **ONE** single-shot
  `DELETE /api/v1/files/{target_file_id}` matching the verified target canary mapping,
  using `runtime_calibrate._default_opener()` (no proxies, no 3xx redirect following).
- Uses prospective `v2` timing policy + **`v2.1-strict-action-deadline`** evaluation rules:
  `scheduling_tolerance_s` covers OS wake overshoot ONLY and never extends the predeclared
  action-completion horizon (`t_req_end + t_settle_min_s <= t_deadline + numeric_consistency_tol_s`),
  never shrinks `t_settle_min_s`, and never widens `delta_max_s`.
- Never writes `survival.csv` and never promotes synthetic fixtures to `"measured"`.
"""
from __future__ import annotations

import dataclasses
import errno
import fcntl
import hashlib
import http.client
import json
import math
import os
import platform
import re
import shutil
import socket
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
APPS_AUDIT_DIR = HERE.parent
REPO_ROOT_DEFAULT = HERE.parents[2]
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
import reporting as rep
import runtime_calibrate as rc
import runtime_control as rct
import timing_policy as tp

HISTORICAL_DESCRIPTIVE_CONTROL_RUN_IDS = frozenset({"open-webui-p05f-r3-c-001"})
HISTORICAL_DESCRIPTIVE_CONTROL_SCAN_RUN_IDS = frozenset({
    "open-webui-p05f-r3-c-001",
    "open-webui-p05f-r3-c-001-scan",
})
PRIMARY_R3_CONTROL_RUN_ID = "open-webui-p05f-r3-c-002"
PRIMARY_R3_CONTROL_PAIR_ID = "open-webui-p05f-r3-pair-002"
PRIMARY_R3_CONTROL_VOLUME = "ml1-open-webui-p05f-c2_data"
PRIMARY_R3_CONTROL_ROOT_INO = 142449
PRIMARY_R3_C2_SNAPSHOT_ID = "sha256:241260db8e2e57750231d4e36fb0692881883144eda3589a8079d2847c0326cf"
PRIMARY_R3_C2_MANIFEST_SHA256 = "70702d1cc6b432f9a4aea4b60b08af27c85554098c7f9c89a367ad3ba26ed481"
PRIMARY_R3_T0_SCAN_RUN_ID = "open-webui-p05f-r1-t0"
PRIMARY_R3_T0_SNAPSHOT_ID = "sha256:e451c56e4eb80b9c725da7e77ce62013bfc86d5474a93f065931c1afe45a06e2"
PRIMARY_R3_T0_ARCHIVE_SHA256 = "4c60a54815a5dd1c474f7ae6876e054432b001d72f0a03487f7011654d397cf5"
PRIMARY_R3_R1_MANIFEST_SHA256 = "05a07c8790269ab8644f802db3d3140dd20798c3fdfeac77d96ac0a44e2345d4"
PRIMARY_R3_T0_SCAN_MANIFEST_SHA256 = "517fe4aa54956ad35aaff6b414cfef10d89d017e452583d4a2382923cc779bc4"
PRIMARY_R3_POLICY_ID = "open-webui-r3-timing-freeze-002"
PRIMARY_R3_POLICY_SHA256 = "a09484ed1ac63f0ce74b4648cd330f4cfef7538f338d274f8d21173d30b136bf"
DEFAULT_LIVE_ATTEMPT_LEDGER_DIR_REL = Path("shared/ml1/open-webui/p05f-r3-attempt-ledger")
_SNAPSHOT_ID_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
VALID_EVIDENCE_ROLES = frozenset({"baseline_t0", "control", "treatment"})

FORBIDDEN_TREATMENT_VOLUMES = rct.FORBIDDEN_VOLUMES | frozenset({PRIMARY_R3_CONTROL_VOLUME})
FORBIDDEN_TREATMENT_PROJECTS = rct.FORBIDDEN_PROJECTS | frozenset({"ml1-open-webui-p05f-c2"})
FORBIDDEN_TREATMENT_PORTS = frozenset({8310, 8311, 8313, 8314, 8315, 8316, 8317, 8318})
KNOWN_PRIOR_ROOT_INOS = frozenset({
    108301, 108487, 110632, 117086, 121173, 127749, 129687, 136257, 138195, 142449,
})

EXPECTED_DELETE_SUCCESS_MESSAGE = "File deleted successfully"
DEFINITIVE_DELETE_REJECTION_STATUSES = frozenset({401, 403, 404, 405, 422})
DEFINITIVE_TRANSPORT_REJECTIONS = frozenset({"bad_url", "connection_refused"})
SUBMITTED_DELETE_OUTCOMES = frozenset({"accepted", "rejected", "partial_ambiguous", "uncertain"})

ATTEMPT_LEDGER_FORMAT = "ml1-p05-treatment-attempt"
ATTEMPT_LEDGER_SCHEMA_VERSION = 1
VOLUME_CLAIM_FORMAT = "ml1-p05-treatment-volume-claim"
UNRESOLVED_ATTEMPT_STATES = frozenset({
    "preflight_claimed",
    "intent_recorded",
    "completed_accepted_pending_stop",
    "completed_rejected_pending_stop",
    "unresolved_ambiguous",
    "interrupted_pre_delete",
    "interrupted_post_delete",
})
VALID_RECONCILIATION_DISPOSITIONS = frozenset({
    "closed_confirmed_no_mutation",
    "closed_confirmed_mutation_applied",
    "closed_abandoned_unresolved",
})

HARD_FLOOR_GIB = 5.0
MAX_JSON_BYTES = 256 * 1024
DEFAULT_COMPOSE_TIMEOUT_S = 180.0
DEFAULT_STOP_TIMEOUT_S = 60.0
DEFAULT_OBSERVATION_POLL_S = 0.25

_UNSAFE_FILE_ID_CHARS = set("/\\?# \t\r\n")
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


class TreatmentRunError(Exception):
    """Sanitized runtime treatment-branch failure without secrets, tokens, or PII."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclasses.dataclass(frozen=True)
class ControlBindingSpec:
    """Explicit control-run provenance binding (published C2 by default; reusable for future runs)."""

    control_run_id: str
    control_pair_id: str | None = None
    control_volume_name: str | None = None
    control_root_ino: int | None = None
    timing_policy_id: str | None = None
    timing_policy_sha256: str | None = None
    expected_control_timing: Mapping[str, Any] | None = None
    binding_mode: str = "explicit_custom_binding"


@dataclasses.dataclass(frozen=True)
class BranchEvidenceExpectation:
    """Independently established expected identity for one branch scan bundle.

    Allows execution ID and scanner `summary.run_id` to legitimately differ by
    representing both explicitly rather than deriving either from candidate evidence.
    """

    role: str  # "baseline_t0" | "control" | "treatment"
    scan_run_id: str
    execution_run_id: str | None = None
    snapshot_id: str | None = None
    observation_id: str | None = None
    branch_instance_id: str | None = None
    manifest_sha256: str | None = None
    parent_manifest_sha256: str | None = None


@dataclasses.dataclass(frozen=True)
class ExperimentEvidenceBinding:
    """Complete independently established binding across execution, baseline, scans, policy, and reporting."""

    pair_id: str
    treatment_execution_run_id: str
    control_execution_run_id: str
    timing_policy_id: str
    timing_policy_sha256: str
    expected_target_canary_id: str
    t0: BranchEvidenceExpectation
    control: BranchEvidenceExpectation
    treatment: BranchEvidenceExpectation
    expected_registry_sha256: str | None = None
    t0_archive_sha256: str | None = None
    expected_replicate_id: str | None = None
    expected_evidence_bundle_id: str | None = None
    expected_baseline_seed_id: str | None = None
    expected_app_id: str | None = None
    expected_app_version: str | None = None
    expected_deletion_path_id: str | None = None
    expected_condition_id: str | None = None
    binding_origin: str = "explicit_caller_binding"
    require_measured_fields: bool = False


def canonical_registry_sha256(norm_registry: Mapping[str, Any]) -> str:
    """Deterministic SHA-256 of normalized registry canary identities (sorted by canary_id)."""
    items = norm_registry.get("canaries") if isinstance(norm_registry, Mapping) else None
    if not isinstance(items, list):
        raise TreatmentRunError("registry_malformed", "normalized registry missing canaries list")
    canonical = sorted(
        (
            {
                "canary_id": str(c.get("canary_id")),
                "kind": str(c.get("kind", c.get("canary_kind"))),
                "marker_sha256": str(c.get("marker_sha256")),
            }
            for c in items
            if isinstance(c, Mapping)
        ),
        key=lambda r: r["canary_id"],
    )
    payload = json.dumps(canonical, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def load_published_r3_baseline_and_c2_refs(repo_root: Path | None = None) -> dict[str, Any]:
    """Load strictly PUBLISHED R1 T0 and R3 C2 binding fields (zero invented private values).

    Fields recorded only in ignored local `shared/ml1/` (e.g. `c2_scan_run_id`,
    `c2_scan/MANIFEST.sha256`, `observation_id`, `branch_instance_id`) are returned as
    `None` and listed explicitly under `unrecorded_in_published_yaml`.
    """
    root = REPO_ROOT_DEFAULT if repo_root is None else repo_root
    r1_yaml = (root / "experiments/ml1/open-webui-p05f-r1-r2-001/run.yaml").read_text(encoding="utf-8")
    c2_yaml = (root / "experiments/ml1/open-webui-p05f-r3-control-002/run.yaml").read_text(encoding="utf-8")
    c2_binding = load_published_r3_c2_binding(root)

    checks = [
        (PRIMARY_R3_T0_SCAN_RUN_ID in r1_yaml, "r1_t0_scan_run_id_mismatch"),
        (PRIMARY_R3_R1_MANIFEST_SHA256 in r1_yaml, "r1_manifest_sha256_mismatch"),
        (PRIMARY_R3_T0_SCAN_MANIFEST_SHA256 in r1_yaml, "r1_t0_scan_manifest_sha256_mismatch"),
        (PRIMARY_R3_T0_ARCHIVE_SHA256 in c2_yaml, "c2_t0_archive_sha256_mismatch"),
        (PRIMARY_R3_T0_SNAPSHOT_ID in c2_yaml, "c2_t0_snapshot_id_mismatch"),
        (PRIMARY_R3_C2_SNAPSHOT_ID in c2_yaml, "c2_snapshot_id_mismatch"),
        (PRIMARY_R3_C2_MANIFEST_SHA256 in c2_yaml, "c2_manifest_sha256_mismatch"),
    ]
    for ok, code in checks:
        if not ok:
            raise TreatmentRunError("published_provenance_pin_mismatch", code)

    return {
        "t0_scan_run_id": PRIMARY_R3_T0_SCAN_RUN_ID,
        "t0_snapshot_id": PRIMARY_R3_T0_SNAPSHOT_ID,
        "t0_archive_sha256": PRIMARY_R3_T0_ARCHIVE_SHA256,
        "r1_manifest_sha256": PRIMARY_R3_R1_MANIFEST_SHA256,
        "t0_scan_manifest_sha256": PRIMARY_R3_T0_SCAN_MANIFEST_SHA256,
        "c2_execution_run_id": c2_binding.control_run_id,
        "c2_pair_id": c2_binding.control_pair_id,
        "c2_volume_name": c2_binding.control_volume_name,
        "c2_root_ino": c2_binding.control_root_ino,
        "c2_snapshot_id": PRIMARY_R3_C2_SNAPSHOT_ID,
        "c2_manifest_sha256": PRIMARY_R3_C2_MANIFEST_SHA256,
        "timing_policy_id": c2_binding.timing_policy_id,
        "timing_policy_sha256": c2_binding.timing_policy_sha256,
        "c2_scan_run_id": None,
        "c2_scan_manifest_sha256": None,
        "observation_id": None,
        "branch_instance_id": None,
        "unrecorded_in_published_yaml": [
            "c2_scan_run_id",
            "c2_scan_manifest_sha256",
            "t0_observation_id",
            "t0_branch_instance_id",
            "c2_observation_id",
            "c2_branch_instance_id",
        ],
    }


def _is_strict_int(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, int)


def _is_nonempty_str(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


def _is_safe_target_file_id(value: Any) -> bool:
    if not isinstance(value, str) or not value or value != value.strip() or value in (".", ".."):
        return False
    if any(ch in _UNSAFE_FILE_ID_CHARS or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return False
    return True


def _fsync_dir(directory: Path) -> None:
    dir_fd = os.open(str(directory), os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def _slug_key(prefix: str, value: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "_", value.lower()).strip("_")[:40] or "id"
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}-{slug}-{digest}"


def _parse_yaml_scalar(raw_val: str) -> Any:
    v = raw_val.strip()
    if v == "true":
        return True
    if v == "false":
        return False
    if v == "null":
        return None
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    if re.fullmatch(r"-?\d+\.\d+", v):
        return float(v)
    return v.strip("\"'")


def _extract_yaml_block(text: str, header_regex: str) -> dict[str, Any]:
    m = re.search(header_regex, text)
    if m is None:
        raise TreatmentRunError("published_c2_record_malformed", f"missing YAML section matching {header_regex}")
    parsed: dict[str, Any] = {}
    for ln in m.group(1).splitlines():
        k, sep, raw_v = ln.strip().partition(":")
        if not sep:
            continue
        parsed[k.strip()] = _parse_yaml_scalar(raw_v)
    return parsed


def load_published_r3_c2_binding(repo_root: Path | None = None) -> ControlBindingSpec:
    """Load and self-verify published R3 C2 binding using pure stdlib (zero PyYAML)."""
    root = REPO_ROOT_DEFAULT if repo_root is None else repo_root
    c2_dir = root / "experiments/ml1/open-webui-p05f-r3-control-002"
    freeze_path = c2_dir / "timing-freeze-v2.json"
    run_yaml_path = c2_dir / "run.yaml"
    if not freeze_path.is_file() or not run_yaml_path.is_file():
        raise TreatmentRunError("published_c2_record_missing", "published C2 run.yaml or timing-freeze-v2.json missing")
    freeze_bytes = freeze_path.read_bytes()
    freeze_sha = hashlib.sha256(freeze_bytes).hexdigest()
    if freeze_sha != PRIMARY_R3_POLICY_SHA256:
        raise TreatmentRunError("published_c2_policy_sha256_mismatch", "timing-freeze-v2.json SHA-256 differs from published C2 pin")
    pol = json.loads(freeze_bytes.decode("utf-8"))
    pol_ok, pol_errs = tp.validate_timing_policy(
        pol,
        expected_schema_version=tp.POLICY_SCHEMA_VERSION_V2,
        expected_policy_id=PRIMARY_R3_POLICY_ID,
        require_frozen_measured=True,
        allow_synthetic_source=False,
    )
    if not pol_ok:
        raise TreatmentRunError("published_c2_policy_invalid", ",".join(pol_errs))

    yaml_text = run_yaml_path.read_text(encoding="utf-8")
    m_run = re.search(r"^run_id:\s*(\S+)\s*$", yaml_text, flags=re.MULTILINE)
    m_pair = re.search(r"^pair_id:\s*(\S+)\s*$", yaml_text, flags=re.MULTILINE)
    if m_run is None or m_run.group(1) != PRIMARY_R3_CONTROL_RUN_ID:
        raise TreatmentRunError("published_c2_run_id_mismatch", "C2 run.yaml run_id mismatch")
    if m_pair is None or m_pair.group(1) != PRIMARY_R3_CONTROL_PAIR_ID:
        raise TreatmentRunError("published_c2_pair_id_mismatch", "C2 run.yaml pair_id mismatch")

    c2_cfg = _extract_yaml_block(yaml_text, r"  control_branch_c2:\n((?:    [^\n]+\n)+)")
    if c2_cfg.get("volume") != PRIMARY_R3_CONTROL_VOLUME or c2_cfg.get("root_ino") != PRIMARY_R3_CONTROL_ROOT_INO:
        raise TreatmentRunError("published_c2_volume_or_ino_mismatch", "C2 run.yaml volume or root_ino mismatch")

    gate_blk = _extract_yaml_block(yaml_text, r"  storage_control_gate:\n((?:    [^\n]+\n)+)")
    elig_blk = _extract_yaml_block(yaml_text, r"  timing_eligibility_under_v2:\n((?:    [^\n]+\n)+)")
    m_del = re.search(r"^  delete_requests_sent:\s*(\d+)\s*$", yaml_text, flags=re.MULTILINE)
    if m_del is None or int(m_del.group(1)) != 0:
        raise TreatmentRunError("published_c2_delete_count_nonzero", "published C2 must have delete_requests_sent=0")
    if gate_blk.get("control_valid") is not True or elig_blk.get("eligible") is not True:
        raise TreatmentRunError("published_c2_not_eligible", "published C2 storage gate or v2 timing eligibility is not true")

    c2_timing = _extract_yaml_block(yaml_text, r"    monotonic_timing:\n((?:      [^\n]+\n)+)")
    sel = pol["selected_parameters"]
    ct = pol["clock_tolerances"]
    wc, c_exc, c_over, _c_dev, c_errs = cal._check_branch_timing_coherence(
        c2_timing,
        "control",
        float(sel["W_obs_s"]),
        float(sel["t_settle_min_s"]),
        float(ct["numeric_consistency_tol_s"]),
        float(ct["scheduling_tolerance_s"]),
        policy_version=2,
    )
    if c_errs or wc is None or c_exc is not False or c_over is not False:
        raise TreatmentRunError("published_c2_timing_incoherent", ",".join(c_errs or ["c2_timing_exceeded"]))
    if c2_timing.get("policy_id") != PRIMARY_R3_POLICY_ID or c2_timing.get("policy_sha256") != PRIMARY_R3_POLICY_SHA256:
        raise TreatmentRunError("published_c2_timing_policy_mismatch", "C2 monotonic_timing policy provenance mismatch")

    return ControlBindingSpec(
        control_run_id=PRIMARY_R3_CONTROL_RUN_ID,
        control_pair_id=PRIMARY_R3_CONTROL_PAIR_ID,
        control_volume_name=PRIMARY_R3_CONTROL_VOLUME,
        control_root_ino=PRIMARY_R3_CONTROL_ROOT_INO,
        timing_policy_id=PRIMARY_R3_POLICY_ID,
        timing_policy_sha256=PRIMARY_R3_POLICY_SHA256,
        expected_control_timing=dict(c2_timing),
        binding_mode="published_r3_c2",
    )


def validate_attempt_state_dir(attempt_state_dir: Any, *, create: bool = True) -> Path:
    """Validate durable private attempt-tracking directory (fail-closed; outside tracked repo)."""
    if not isinstance(attempt_state_dir, (str, Path)) or (isinstance(attempt_state_dir, str) and not attempt_state_dir.strip()):
        raise TreatmentRunError("attempt_state_dir_missing", "explicit durable attempt_state_dir is required")
    raw_path = Path(attempt_state_dir).expanduser()
    if raw_path.is_symlink():
        raise TreatmentRunError("attempt_state_dir_symlink_refused", "attempt_state_dir must not be a symlink")
    abs_path = Path(os.path.abspath(raw_path))
    resolved = abs_path.resolve()
    repo_root = dc.find_repo_root(resolved)
    if repo_root is not None:
        rr = repo_root.resolve()
        inside = resolved == rr or rr in resolved.parents
        shared = rr / "shared"
        if inside and not (shared == resolved or shared in resolved.parents):
            raise TreatmentRunError(
                "attempt_state_dir_in_tracked_repo",
                "attempt_state_dir must lie outside tracked repository paths (or under ignored shared/)",
            )
    try:
        if resolved.exists():
            st = os.lstat(abs_path)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                raise TreatmentRunError("attempt_state_dir_not_directory", "attempt_state_dir must be a real directory")
            if st.st_mode & 0o077 != 0:
                raise TreatmentRunError(
                    "attempt_state_dir_insecure_permissions",
                    "existing attempt_state_dir must have private mode 0700 (no group/other access)",
                )
        elif not create:
            raise TreatmentRunError("attempt_state_dir_missing", "durable attempt_state_dir does not exist")
        else:
            os.makedirs(abs_path, mode=0o700, exist_ok=False)
            os.chmod(abs_path, 0o700)
            _fsync_dir(abs_path.parent)
    except TreatmentRunError:
        raise
    except OSError as exc:
        raise TreatmentRunError("attempt_state_dir_unavailable", f"cannot prepare durable attempt_state_dir ({exc.errno})") from exc
    return abs_path


class TreatmentAttemptStore:
    """Durable, single-host POSIX attempt ledger + non-blocking flock guard.

    Prevents concurrent execution (threads/processes) and accidental duplicate treatment
    execution for the same `pair_id` or `volume_name`, records `intent_recorded` durably
    **before** sending `DELETE`, and refuses automatic retry of sent/uncertain mutations
    even after explicit reconciliation. Stores zero credentials, tokens, emails, or file IDs.
    """

    def __init__(self, state_dir: Path | str, *, create: bool = True) -> None:
        self.state_dir = validate_attempt_state_dir(state_dir, create=create)

    def _pair_paths(self, pair_id: str) -> tuple[str, Path, Path]:
        key = _slug_key("pair", pair_id)
        return key, self.state_dir / f"{key}.lock", self.state_dir / f"{key}.json"

    def _volume_paths(self, volume_name: str) -> tuple[str, Path, Path]:
        key = _slug_key("vol", volume_name.strip().lower())
        return key, self.state_dir / f"{key}.lock", self.state_dir / f"{key}.json"

    @staticmethod
    def _acquire_lock(lock_path: Path, *, busy_code: str) -> int:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR | _O_NOFOLLOW, 0o600)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise TreatmentRunError("attempt_lock_symlink_refused", "attempt lock file must not be a symlink") from exc
            raise TreatmentRunError("attempt_ledger_unavailable", f"cannot open attempt lock ({exc.errno})") from exc
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                raise TreatmentRunError(busy_code, "concurrent treatment attempt already holds exclusive lock") from exc
            raise TreatmentRunError("attempt_ledger_unavailable", f"cannot acquire exclusive lock ({exc.errno})") from exc
        return fd

    @staticmethod
    def _read_ledger(path: Path, *, expected_format: str) -> dict[str, Any]:
        try:
            st = os.lstat(path)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
                raise TreatmentRunError("attempt_ledger_corrupt", "attempt ledger must be a regular non-symlink file")
            if st.st_mode & 0o077 != 0:
                raise TreatmentRunError("attempt_ledger_insecure_permissions", "attempt ledger must have mode 0600")
            fd = os.open(str(path), os.O_RDONLY | _O_NOFOLLOW)
            try:
                chunks: list[bytes] = []
                total = 0
                while True:
                    chunk = os.read(fd, 65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_JSON_BYTES:
                        raise TreatmentRunError("attempt_ledger_corrupt", "attempt ledger exceeds maximum allowed size")
                    chunks.append(chunk)
                raw = b"".join(chunks)
            finally:
                os.close(fd)
            data = json.loads(raw.decode("utf-8"))
        except TreatmentRunError:
            raise
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            raise TreatmentRunError("attempt_ledger_corrupt", "cannot read or parse existing attempt ledger") from exc
        if not isinstance(data, dict) or data.get("format") != expected_format:
            raise TreatmentRunError("attempt_ledger_corrupt", "existing attempt ledger has unexpected format")
        return data

    def _write_new_exclusive(self, path: Path, payload: Mapping[str, Any]) -> None:
        encoded = (json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n").encode("utf-8")
        try:
            fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW, 0o600)
        except FileExistsError as exc:
            raise TreatmentRunError("duplicate_pair_attempt_refused", "durable attempt claim already exists") from exc
        except OSError as exc:
            raise TreatmentRunError("attempt_ledger_write_failed", f"cannot create durable attempt ledger ({exc.errno})") from exc
        try:
            os.write(fd, encoded)
            os.fsync(fd)
        except OSError as exc:
            raise TreatmentRunError("attempt_ledger_write_failed", f"cannot fsync durable attempt ledger ({exc.errno})") from exc
        finally:
            os.close(fd)
        _fsync_dir(self.state_dir)

    def _write_atomic_replace(self, path: Path, payload: Mapping[str, Any]) -> None:
        encoded = (json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False) + "\n").encode("utf-8")
        tmp_path = self.state_dir / f".{path.name}.tmp.{os.getpid()}.{time.monotonic_ns()}"
        try:
            fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW, 0o600)
        except OSError as exc:
            raise TreatmentRunError("attempt_ledger_write_failed", f"cannot create temp ledger ({exc.errno})") from exc
        try:
            os.write(fd, encoded)
            os.fsync(fd)
        except OSError as exc:
            os.close(fd)
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise TreatmentRunError("attempt_ledger_write_failed", f"cannot fsync temp ledger ({exc.errno})") from exc
        os.close(fd)
        try:
            os.replace(tmp_path, path)
            _fsync_dir(self.state_dir)
        except OSError as exc:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise TreatmentRunError("attempt_ledger_write_failed", f"cannot atomically replace ledger ({exc.errno})") from exc

    @staticmethod
    def _refusal_code_for_state(state: Any) -> str:
        if state in ("preflight_claimed", "intent_recorded", "completed_accepted_pending_stop", "completed_rejected_pending_stop", "unresolved_ambiguous", "interrupted_post_delete"):
            return "unresolved_attempt_requires_reconciliation"
        if state == "reconciled_closed_no_retry":
            return "reconciled_attempt_retry_forbidden"
        if state == "interrupted_pre_delete":
            return "prior_attempt_exists_new_pair_or_reconciliation_required"
        return "duplicate_pair_attempt_refused"

    def claim_attempt(
        self,
        *,
        pair_id: str,
        run_id: str,
        control_run_id: str,
        volume_name: str,
        target_canary_id: str,
        policy_id: str,
        policy_sha256: str,
    ) -> "AttemptHandle":
        pair_key, pair_lock, pair_json = self._pair_paths(pair_id)
        vol_key, vol_lock, vol_json = self._volume_paths(volume_name)
        p_fd = self._acquire_lock(pair_lock, busy_code="concurrent_attempt_in_progress")
        v_fd: int | None = None
        try:
            v_fd = self._acquire_lock(vol_lock, busy_code="concurrent_volume_attempt_in_progress")
            if os.path.lexists(pair_json):
                existing = self._read_ledger(pair_json, expected_format=ATTEMPT_LEDGER_FORMAT)
                code = self._refusal_code_for_state(existing.get("state"))
                raise TreatmentRunError(code, f"existing attempt for pair_id is in state={existing.get('state')}; re-execution refused")
            if os.path.lexists(vol_json):
                v_existing = self._read_ledger(vol_json, expected_format=VOLUME_CLAIM_FORMAT)
                raise TreatmentRunError(
                    "duplicate_volume_attempt_refused",
                    f"volume already claimed by pair_id={v_existing.get('pair_id')}; re-execution refused",
                )
            now = dc.utc_now()
            record: dict[str, Any] = {
                "format": ATTEMPT_LEDGER_FORMAT,
                "schema_version": ATTEMPT_LEDGER_SCHEMA_VERSION,
                "attempt_key": pair_key,
                "pair_id": pair_id,
                "run_id": run_id,
                "control_run_id": control_run_id,
                "volume_name": volume_name,
                "target_canary_id": target_canary_id,
                "policy_id": policy_id,
                "policy_sha256": policy_sha256,
                "authorized": True,
                "state": "preflight_claimed",
                "delete_attempted": False,
                "delete_requests_sent": 0,
                "delete_http_status": None,
                "delete_outcome": "not_submitted",
                "delete_classification_detail": None,
                "reconciliation_required": False,
                "reconciled": False,
                "reconciliation_disposition": None,
                "retry_permitted": False,
                "rejection_reason": None,
                "created_utc": now,
                "updated_utc": now,
                "delete_intent_recorded_utc": None,
                "history": [{"utc": now, "state": "preflight_claimed"}],
            }
            vol_claim: dict[str, Any] = {
                "format": VOLUME_CLAIM_FORMAT,
                "schema_version": ATTEMPT_LEDGER_SCHEMA_VERSION,
                "volume_key": vol_key,
                "volume_name": volume_name,
                "pair_id": pair_id,
                "run_id": run_id,
                "claimed_utc": now,
                "retry_permitted": False,
            }
            self._write_new_exclusive(pair_json, record)
            self._write_new_exclusive(vol_json, vol_claim)
            return AttemptHandle(store=self, pair_key=pair_key, pair_json=pair_json, pair_lock_fd=p_fd, vol_lock_fd=v_fd, record=record)
        except Exception:
            if v_fd is not None:
                os.close(v_fd)
            os.close(p_fd)
            raise

    def read_attempt(self, pair_id: str) -> dict[str, Any]:
        _key, _lock, pair_json = self._pair_paths(pair_id)
        if not os.path.lexists(pair_json):
            raise TreatmentRunError("attempt_not_found", "no durable attempt record found for pair_id")
        return self._read_ledger(pair_json, expected_format=ATTEMPT_LEDGER_FORMAT)

    def reconcile_attempt(
        self,
        *,
        pair_id: str,
        disposition: str,
        reconciled_by: str,
        reconciliation_note: str,
    ) -> dict[str, Any]:
        """Explicitly close an unresolved attempt WITHOUT ever enabling mutation retry."""
        if not _is_nonempty_str(pair_id):
            raise TreatmentRunError("invalid_pair_id", "pair_id must be non-empty")
        if disposition not in VALID_RECONCILIATION_DISPOSITIONS:
            raise TreatmentRunError("invalid_reconciliation_disposition", f"unsupported disposition: {disposition}")
        if not _is_nonempty_str(reconciled_by) or not _is_nonempty_str(reconciliation_note):
            raise TreatmentRunError("reconciliation_metadata_missing", "reconciled_by and reconciliation_note are required")
        _key, pair_lock, pair_json = self._pair_paths(pair_id)
        p_fd = self._acquire_lock(pair_lock, busy_code="concurrent_attempt_in_progress")
        try:
            if not os.path.lexists(pair_json):
                raise TreatmentRunError("attempt_not_found", "no durable attempt record found for pair_id")
            rec = self._read_ledger(pair_json, expected_format=ATTEMPT_LEDGER_FORMAT)
            cur = rec.get("state")
            if cur not in UNRESOLVED_ATTEMPT_STATES:
                raise TreatmentRunError("attempt_not_reconcilable", f"attempt state={cur} does not accept reconciliation")
            now = dc.utc_now()
            rec["state"] = "reconciled_closed_no_retry"
            rec["reconciliation_required"] = False
            rec["reconciled"] = True
            rec["reconciliation_disposition"] = disposition
            rec["reconciled_by"] = reconciled_by.strip()
            rec["reconciliation_note"] = reconciliation_note.strip()
            rec["reconciled_utc"] = now
            rec["retry_permitted"] = False
            rec["updated_utc"] = now
            hist = list(rec.get("history") or [])
            hist.append({"utc": now, "state": "reconciled_closed_no_retry", "disposition": disposition})
            rec["history"] = hist
            self._write_atomic_replace(pair_json, rec)
            return json.loads(json.dumps(rec))
        finally:
            os.close(p_fd)


class AttemptHandle:
    """Held exclusive lock + durable state updater for one claimed treatment attempt."""

    def __init__(
        self,
        *,
        store: TreatmentAttemptStore,
        pair_key: str,
        pair_json: Path,
        pair_lock_fd: int,
        vol_lock_fd: int,
        record: dict[str, Any],
    ) -> None:
        self._store = store
        self.pair_key = pair_key
        self._pair_json = pair_json
        self._pair_lock_fd = pair_lock_fd
        self._vol_lock_fd = vol_lock_fd
        self.record = record
        self._closed = False

    def _transition(self, new_state: str, updates: Mapping[str, Any]) -> None:
        if self._closed:
            raise TreatmentRunError("attempt_handle_closed", "cannot update closed attempt handle")
        now = dc.utc_now()
        self.record.update(updates)
        self.record["state"] = new_state
        self.record["updated_utc"] = now
        self.record["retry_permitted"] = False
        hist = list(self.record.get("history") or [])
        hist.append({"utc": now, "state": new_state})
        self.record["history"] = hist
        self._store._write_atomic_replace(self._pair_json, self.record)

    def record_delete_intent(self) -> None:
        """Persist pessimistic intent BEFORE sending any DELETE byte over the socket."""
        now = dc.utc_now()
        self._transition(
            "intent_recorded",
            {
                "delete_intent_recorded_utc": now,
                "delete_attempted": True,
                "delete_requests_sent": 1,
                "reconciliation_required": True,
            },
        )

    def record_delete_outcome(
        self,
        *,
        http_status: int | None,
        delete_outcome: str,
        detail: str,
        reconciliation_required: bool,
    ) -> None:
        if reconciliation_required:
            next_state = "unresolved_ambiguous"
        elif delete_outcome == "accepted":
            next_state = "completed_accepted_pending_stop"
        elif delete_outcome == "rejected":
            next_state = "completed_rejected_pending_stop"
        else:
            next_state = "unresolved_ambiguous"
        self._transition(
            next_state,
            {
                "delete_http_status": http_status,
                "delete_outcome": delete_outcome,
                "delete_classification_detail": detail,
                "reconciliation_required": reconciliation_required,
            },
        )

    def finalize(
        self,
        *,
        completed: bool,
        interrupted: bool,
        delete_attempted: bool,
        delete_outcome: str,
        reconciliation_required: bool,
        rejection_reason: str | None,
    ) -> str:
        if not delete_attempted:
            final_state = "interrupted_pre_delete"
            eff_recon = False
        elif delete_outcome in ("partial_ambiguous", "uncertain"):
            final_state = "unresolved_ambiguous"
            eff_recon = True
        elif interrupted or not completed:
            final_state = "interrupted_post_delete"
            eff_recon = True
        elif reconciliation_required:
            final_state = "unresolved_ambiguous"
            eff_recon = True
        elif delete_outcome == "accepted":
            final_state = "completed_accepted"
            eff_recon = False
        elif delete_outcome == "rejected":
            final_state = "completed_rejected"
            eff_recon = False
        else:
            final_state = "unresolved_ambiguous"
            eff_recon = True
        self._transition(
            final_state,
            {
                "reconciliation_required": eff_recon,
                "rejection_reason": rejection_reason,
            },
        )
        return final_state

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                os.close(self._vol_lock_fd)
            finally:
                os.close(self._pair_lock_fd)


def refuse_forbidden_treatment_target(
    *,
    project_name: str,
    volume_name: str,
    port: int,
    expected_control_binding: ControlBindingSpec | None = None,
) -> None:
    """Refuse baseline, calibration clones, descriptive C1, matched control C2, and out-of-block ports."""
    if not _is_strict_int(port) or port < 8300 or port > 8399:
        raise TreatmentRunError("port_out_of_ml1_block", f"port {port} outside ML1 block 8300-8399")
    if port in FORBIDDEN_TREATMENT_PORTS:
        raise TreatmentRunError("reused_reserved_port_refused", f"port {port} is reserved/historical")
    p_low = project_name.strip().lower()
    v_low = volume_name.strip().lower()
    if p_low in FORBIDDEN_TREATMENT_PROJECTS:
        raise TreatmentRunError("reused_reserved_project_refused", f"project {project_name} is reserved/historical")
    if v_low in FORBIDDEN_TREATMENT_VOLUMES:
        raise TreatmentRunError("reused_reserved_volume_refused", f"volume {volume_name} is reserved/historical")
    if expected_control_binding is not None and expected_control_binding.control_volume_name:
        if v_low == expected_control_binding.control_volume_name.strip().lower():
            raise TreatmentRunError("reused_control_volume_refused", "treatment volume matches bound control volume")


def validate_treatment_http_target(method: str, url: str, *, target_file_id: str) -> None:
    """Strict loopback allowlist permitting ONLY matched reads, signin, and one exact target DELETE."""
    if not _is_safe_target_file_id(target_file_id):
        raise TreatmentRunError("invalid_target_file_id", "target_file_id must be a single safe path segment")
    m = method.upper()
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or parsed.username or parsed.password:
        raise TreatmentRunError("non_loopback_http_refused", "treatment HTTP calls must target loopback http://127.0.0.1")
    if parsed.port is None or parsed.port < 8300 or parsed.port > 8399 or parsed.port in FORBIDDEN_TREATMENT_PORTS:
        raise TreatmentRunError("http_port_refused", "treatment HTTP port outside allowed non-reserved ML1 block")
    if parsed.query or parsed.fragment:
        raise TreatmentRunError("http_query_or_fragment_refused", "query strings and fragments are forbidden")
    path = parsed.path
    exact_file_path = f"/api/v1/files/{target_file_id}"
    if m == "GET" and path in ("/health", "/health/db", "/ready", "/api/version", exact_file_path):
        return
    if m == "POST" and path == "/api/v1/auths/signin":
        return
    if m == "DELETE" and path == exact_file_path:
        return
    raise TreatmentRunError("http_method_or_path_refused", f"forbidden treatment HTTP call: {m} {path}")


def _http_delete_json(
    url: str,
    *,
    target_file_id: str,
    token: str,
    timeout_s: float,
    opener: Any = None,
) -> tuple[int | None, Any, str | None]:
    """Send ONE allowlisted loopback DELETE without proxies, redirects, retries, or leaked credentials."""
    validate_treatment_http_target("DELETE", url, target_file_id=target_file_id)
    req = urllib.request.Request(url, method="DELETE", headers={"Authorization": f"Bearer {token}"})
    # Reuse runtime_calibrate._default_opener() (empty ProxyHandler + _NoRedirect)!
    client = opener if opener is not None else rc._default_opener()
    try:
        with client.open(req, timeout=timeout_s) as resp:
            status = getattr(resp, "status", None)
            raw = resp.read(MAX_JSON_BYTES + 1)
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            raw = exc.read(MAX_JSON_BYTES + 1)
        except Exception:
            raw = b""
        finally:
            try:
                exc.close()
            except Exception:
                pass
        if len(raw) > MAX_JSON_BYTES:
            return status, None, "too_large"
        if status is not None and 300 <= status < 400:
            return status, None, "redirect_refused"
        try:
            return status, json.loads(raw.decode("utf-8")) if raw else None, None
        except Exception:
            return status, None, "not_json"
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, ConnectionRefusedError):
            return None, None, "connection_refused"
        if isinstance(exc.reason, (socket.timeout, TimeoutError)):
            return None, None, "timeout"
        return None, None, "connection_error"
    except (socket.timeout, TimeoutError):
        return None, None, "timeout"
    except ConnectionRefusedError:
        return None, None, "connection_refused"
    except (http.client.HTTPException, OSError):
        return None, None, "connection_error"
    except ValueError:
        return None, None, "bad_url"

    if len(raw) > MAX_JSON_BYTES:
        return status, None, "too_large"
    if isinstance(status, int) and 300 <= status < 400:
        return status, None, "redirect_refused"
    try:
        return status, json.loads(raw.decode("utf-8")) if raw else None, None
    except Exception:
        return status, None, "not_json"


def classify_delete_response(
    status_code: int | None,
    body: Any,
    err: str | None,
) -> tuple[str, bool, str]:
    """Fail-closed 3-tier classification aligned with Open WebUI v0.13.5 Step E §5."""
    if err in DEFINITIVE_TRANSPORT_REJECTIONS and status_code is None:
        return "rejected", False, f"pre_send_{err}"
    if err is not None:
        if status_code == 400:
            return "partial_ambiguous", True, "http_400_unparsed_body"
        if status_code in DEFINITIVE_DELETE_REJECTION_STATUSES:
            return "rejected", False, f"http_{status_code}_unparsed_body"
        return "uncertain", True, f"transport_or_parse_{err}"
    if status_code == 200:
        if (
            isinstance(body, Mapping)
            and body.get("message") == EXPECTED_DELETE_SUCCESS_MESSAGE
            and not body.get("error")
            and not body.get("detail")
        ):
            return "accepted", False, "http_200_expected_message"
        return "uncertain", True, "http_200_unexpected_payload"
    if status_code in DEFINITIVE_DELETE_REJECTION_STATUSES:
        return "rejected", False, f"http_{status_code}_rejected"
    if status_code == 400:
        return "partial_ambiguous", True, "http_400_post_db_commit_possible"
    if status_code is None:
        return "uncertain", True, "missing_http_status"
    return "uncertain", True, f"http_{status_code}_uncertain"


def load_verified_target_mapping(
    credentials_path: Path,
    mappings_path: Path,
    registry_path: Path,
) -> tuple[str, str, str, str, str]:
    """Load synthetic target credentials & verify mappings.json target role against registry.

    Returns (email, password, expected_app_user_id, expected_app_file_id, canary_id).
    Never permits deleting a retained or negative_control canary.
    """
    creds = json.loads(credentials_path.read_text(encoding="utf-8"))
    mappings = json.loads(mappings_path.read_text(encoding="utf-8"))
    reg = json.loads(registry_path.read_text(encoding="utf-8"))
    records = reg.get("records")
    if not isinstance(records, list) or not records:
        raise TreatmentRunError("registry_missing_records", "canary registry missing records list")
    kind_by_cid = {str(r["canary_id"]): str(r["kind"]) for r in records if isinstance(r, Mapping) and "canary_id" in r and "kind" in r}
    target_cids = [cid for cid, kind in kind_by_cid.items() if kind == "target"]
    if len(target_cids) != 1:
        raise TreatmentRunError("target_canary_cardinality_invalid", "expected exactly one target canary in registry")
    target_cid = target_cids[0]
    files_map = mappings.get("files") if isinstance(mappings, Mapping) else None
    if not isinstance(files_map, Mapping) or target_cid not in files_map:
        raise TreatmentRunError("target_mapping_missing", "mappings.json missing target canary file entry")
    fentry = files_map[target_cid]
    if not isinstance(fentry, Mapping):
        raise TreatmentRunError("target_mapping_malformed", "target file mapping malformed")
    expected_uid = fentry.get("app_user_id")
    expected_fid = fentry.get("app_file_id")
    if not all(isinstance(v, str) and v.strip() for v in (expected_uid, expected_fid)):
        raise TreatmentRunError("target_mapping_incomplete", "target mapping missing app_user_id or app_file_id")
    if not _is_safe_target_file_id(expected_fid):
        raise TreatmentRunError("target_file_id_unsafe", "target app_file_id contains unsafe path characters")

    users = creds.get("users") if isinstance(creds, Mapping) else None
    if not isinstance(users, Mapping):
        raise TreatmentRunError("credentials_malformed", "credentials.json missing users map")
    target_users = [u for u in users.values() if isinstance(u, Mapping) and u.get("kind") == "target"]
    if len(target_users) != 1:
        raise TreatmentRunError("target_credentials_cardinality_invalid", "expected exactly one target user in credentials.json")
    email = target_users[0].get("email")
    password = target_users[0].get("password")
    if not all(isinstance(v, str) and v for v in (email, password)):
        raise TreatmentRunError("target_credentials_incomplete", "target credentials missing email or password")
    return email, password, expected_uid, expected_fid, target_cid


def _resolve_control_binding(expected_control_binding: ControlBindingSpec | None) -> tuple[ControlBindingSpec | None, list[str]]:
    if expected_control_binding is None:
        try:
            return load_published_r3_c2_binding(), []
        except TreatmentRunError as exc:
            return None, [f"published_c2_binding_unavailable:{exc.code}"]
    if not isinstance(expected_control_binding, ControlBindingSpec):
        return None, ["control_binding_spec_invalid"]
    if not _is_nonempty_str(expected_control_binding.control_run_id):
        return None, ["control_binding_run_id_missing"]
    if expected_control_binding.control_run_id in HISTORICAL_DESCRIPTIVE_CONTROL_RUN_IDS:
        return None, ["historical_descriptive_c1_refused_for_primary_treatment"]
    return expected_control_binding, []


def verify_control_provenance_for_treatment(
    *,
    control_run_id: str,
    control_storage_valid: bool,
    control_timing: Mapping[str, Any],
    timing_policy_doc: Mapping[str, Any],
    timing_policy_sha256: str,
    expected_control_binding: ControlBindingSpec | None = None,
    allow_synthetic_policy: bool = False,
) -> list[str]:
    """Validate that Branch D is paired strictly with a verified v2 control (published C2 by default)."""
    errs: list[str] = []
    binding, bind_errs = _resolve_control_binding(expected_control_binding)
    errs.extend(bind_errs)

    if not _is_nonempty_str(control_run_id):
        errs.append("control_run_id_missing")
    elif control_run_id in HISTORICAL_DESCRIPTIVE_CONTROL_RUN_IDS:
        errs.append("historical_descriptive_c1_refused_for_primary_treatment")
    elif binding is not None and control_run_id != binding.control_run_id:
        errs.append("control_run_id_does_not_match_bound_control")

    if control_storage_valid is not True:
        errs.append("control_storage_gate_not_valid")
    if not isinstance(timing_policy_sha256, str) or not rc._FULL_HEX64_RE.fullmatch(timing_policy_sha256):
        errs.append("timing_policy_sha256_invalid")
    elif binding is not None and binding.timing_policy_sha256 is not None and timing_policy_sha256 != binding.timing_policy_sha256:
        errs.append("timing_policy_sha256_does_not_match_bound_control")

    pol_ok, pol_errs = tp.validate_timing_policy(
        timing_policy_doc,
        expected_schema_version=tp.POLICY_SCHEMA_VERSION_V2,
        expected_policy_id=binding.timing_policy_id if (binding is not None and binding.timing_policy_id is not None) else None,
        require_frozen_measured=not allow_synthetic_policy,
        allow_synthetic_source=allow_synthetic_policy,
    )
    if not pol_ok:
        errs.extend([f"policy:{e}" for e in pol_errs])
        return sorted(set(errs))
    if not isinstance(control_timing, Mapping):
        errs.append("control_timing_missing")
        return sorted(set(errs))
    if control_timing.get("policy_schema_version") != tp.POLICY_SCHEMA_VERSION_V2 or isinstance(control_timing.get("policy_schema_version"), bool):
        errs.append("control_timing_not_v2")
    if control_timing.get("policy_id") != timing_policy_doc.get("policy_id"):
        errs.append("control_timing_policy_id_mismatch")
    if control_timing.get("policy_sha256") != timing_policy_sha256:
        errs.append("control_timing_policy_sha256_mismatch")
    if control_timing.get("completed") is not True or control_timing.get("interrupted") is not False:
        errs.append("control_timing_incomplete_or_interrupted")
    if control_timing.get("window_exceeded") is not False or control_timing.get("scheduling_oversleep_exceeded") is not False:
        errs.append("control_timing_exceeded_tolerance")

    sel = timing_policy_doc["selected_parameters"]
    ct = timing_policy_doc["clock_tolerances"]
    num_tol = float(ct["numeric_consistency_tol_s"])
    sched_tol = float(ct["scheduling_tolerance_s"])
    c_num = control_timing.get("numeric_consistency_tol_s")
    c_sched = control_timing.get("scheduling_tolerance_s")
    if isinstance(c_num, bool) or not isinstance(c_num, (int, float)) or abs(float(c_num) - num_tol) > 1e-12:
        errs.append("control_timing_numeric_tol_mismatch")
    if isinstance(c_sched, bool) or not isinstance(c_sched, (int, float)) or abs(float(c_sched) - sched_tol) > 1e-12:
        errs.append("control_timing_scheduling_tol_mismatch")

    # Independently recompute and verify derived control timing coherence!
    wc, c_exc, c_over, _c_dev, c_errs = cal._check_branch_timing_coherence(
        control_timing,
        "control",
        float(sel["W_obs_s"]),
        float(sel["t_settle_min_s"]),
        num_tol,
        sched_tol,
        policy_version=2,
    )
    errs.extend(c_errs)
    if wc is None:
        errs.append("control_timing_coherence_failed")
    if c_exc is not False:
        errs.append("control_timing_window_exceeded_recomputed")
    if c_over is not False:
        errs.append("control_timing_oversleep_recomputed")

    # Compare every timing field against bound published/expected control record when provided.
    if binding is not None and binding.expected_control_timing is not None:
        for fk, exp_v in binding.expected_control_timing.items():
            obs_v = control_timing.get(fk)
            if isinstance(exp_v, bool):
                if obs_v is not exp_v:
                    errs.append(f"control_timing_mismatch_vs_bound:{fk}")
            elif isinstance(exp_v, (int, float)):
                if isinstance(obs_v, bool) or not isinstance(obs_v, (int, float)) or not math.isfinite(float(obs_v)) or abs(float(obs_v) - float(exp_v)) > 1e-9:
                    errs.append(f"control_timing_mismatch_vs_bound:{fk}")
            elif obs_v != exp_v:
                errs.append(f"control_timing_mismatch_vs_bound:{fk}")

    return sorted(set(errs))


def _index_manifest_entry_types(
    manifest_doc: Any,
    *,
    redacted: bool,
    checked_entries_sha: str,
    checked_root_sha: str,
    checked_entries_count: int,
    label: str,
    side: str,
) -> tuple[dict[str, str] | None, list[str]]:
    """Index manifest path_ref -> entry type after verifying manifest integrity against comparison."""
    if not isinstance(manifest_doc, Mapping):
        return None, [f"{label}_dir_atime_{side}_manifest_missing"]
    if manifest_doc.get("format") != "ml1-fs-manifest" or manifest_doc.get("schema_version") != 2:
        return None, [f"{label}_dir_atime_{side}_manifest_unsupported_schema"]
    if manifest_doc.get("complete") is not True:
        return None, [f"{label}_dir_atime_{side}_manifest_incomplete"]
    if manifest_doc.get("entries_sha256") != checked_entries_sha:
        return None, [f"{label}_dir_atime_{side}_entries_sha256_mismatch"]
    if manifest_doc.get("root_metadata_sha256") != checked_root_sha:
        return None, [f"{label}_dir_atime_{side}_root_sha256_mismatch"]
    entries = manifest_doc.get("entries")
    if not isinstance(entries, list) or len(entries) != checked_entries_count:
        return None, [f"{label}_dir_atime_{side}_entries_count_mismatch"]
    out: dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, Mapping):
            return None, [f"{label}_dir_atime_{side}_entry_malformed"]
        rel = entry.get("path")
        etype = entry.get("type")
        if not isinstance(rel, str) or not rel or not isinstance(etype, str) or not etype:
            return None, [f"{label}_dir_atime_{side}_entry_missing_path_or_type"]
        key = f"sha256:{hashlib.sha256(rel.encode('utf-8', 'surrogateescape')).hexdigest()[:16]}" if redacted else rel
        if key in out:
            return None, [f"{label}_dir_atime_{side}_path_ref_ambiguous"]
        out[key] = etype
    return out, []


def verify_original_baseline_comparison(
    comparison: Any,
    *,
    left_manifest: Mapping[str, Any] | None = None,
    right_manifest: Mapping[str, Any] | None = None,
    label: str = "baseline",
) -> tuple[str, list[str], list[str]]:
    """Verify original baseline immutability without rewriting comparison classifications.

    Returns `(status, errors, acceptance_reasons)` where `status` is one of:
    - `"exact_equal"` (`classification == "verified_equal"`, zero diffs)
    - `"accepted_directory_atime_only"` (`classification == "informational_metadata_difference"`,
      every non-root diff is strictly `atime_ns` on a manifest-verified directory, and every root
      diff is strictly `atime_ns`)
    - `"rejected"` (any mandatory, precision-loss, missing-evidence, count-mismatch, or
      non-directory / non-`atime_ns` difference)
    """
    if not isinstance(comparison, Mapping):
        return "rejected", [f"{label}_comparison_not_mapping"], []

    errs: list[str] = []
    if comparison.get("format") != "ml1-preservation-comparison" or comparison.get("schema_version") != 2:
        errs.append(f"{label}_comparison_unsupported_schema")
    if comparison.get("mandatory_equal") is not True:
        errs.append(f"{label}_mandatory_equal_not_true")
    if comparison.get("archive_content_equal") is not True:
        errs.append(f"{label}_archive_content_equal_not_true")
    if comparison.get("full_volume_equivalence_eligible") is not True:
        errs.append(f"{label}_not_full_volume_equivalence_eligible")
    if comparison.get("ownership_verification") != "verified_equal":
        errs.append(f"{label}_ownership_not_verified_equal")
    if comparison.get("root_equivalence") != "verified_equal":
        errs.append(f"{label}_root_equivalence_not_verified_equal")
    if comparison.get("root_mtime_status") != "matched":
        errs.append(f"{label}_root_mtime_not_matched")
    paths_redacted = comparison.get("paths_redacted")
    if not isinstance(paths_redacted, bool):
        errs.append(f"{label}_paths_redacted_invalid")

    checked = comparison.get("checked")
    if not isinstance(checked, Mapping):
        errs.append(f"{label}_checked_section_missing")
        checked = {}
    else:
        if checked.get("sides_compared") is not True:
            errs.append(f"{label}_sides_not_compared")
        if checked.get("left_complete") is not True or checked.get("right_complete") is not True:
            errs.append(f"{label}_manifest_side_incomplete")
        if checked.get("ownership_verification") != "verified_equal":
            errs.append(f"{label}_checked_ownership_mismatch")
        if checked.get("root_equivalence") != "verified_equal":
            errs.append(f"{label}_checked_root_equivalence_mismatch")
        if checked.get("root_mtime_status") != "matched":
            errs.append(f"{label}_checked_root_mtime_mismatch")
        for hk in ("left_entries_sha256", "right_entries_sha256", "left_root_metadata_sha256", "right_root_metadata_sha256"):
            hv = checked.get(hk)
            if not isinstance(hv, str) or not rc._FULL_HEX64_RE.fullmatch(hv):
                errs.append(f"{label}_checked_hash_invalid:{hk}")
        if (
            isinstance(checked.get("left_entries_sha256"), str)
            and isinstance(checked.get("right_entries_sha256"), str)
            and checked["left_entries_sha256"] != checked["right_entries_sha256"]
        ):
            errs.append(f"{label}_entries_sha256_mismatch")
        if (
            isinstance(checked.get("left_root_metadata_sha256"), str)
            and isinstance(checked.get("right_root_metadata_sha256"), str)
            and checked["left_root_metadata_sha256"] != checked["right_root_metadata_sha256"]
        ):
            errs.append(f"{label}_root_metadata_sha256_mismatch")
        for ck in ("entries_left", "entries_right", "paths_compared"):
            cv = checked.get(ck)
            if not _is_strict_int(cv) or cv < 0:
                errs.append(f"{label}_checked_count_invalid:{ck}")
        if (
            _is_strict_int(checked.get("entries_left"))
            and _is_strict_int(checked.get("entries_right"))
            and _is_strict_int(checked.get("paths_compared"))
            and not (checked["entries_left"] == checked["entries_right"] == checked["paths_compared"])
        ):
            errs.append(f"{label}_checked_counts_inconsistent")

    counts = comparison.get("counts")
    diffs = comparison.get("differences")
    rdiffs = comparison.get("root_differences")
    if not isinstance(counts, Mapping):
        errs.append(f"{label}_counts_section_missing")
        counts = {}
    if not isinstance(diffs, Mapping):
        errs.append(f"{label}_differences_section_missing")
        diffs = {}
    if not isinstance(rdiffs, Mapping):
        errs.append(f"{label}_root_differences_section_missing")
        rdiffs = {}

    confirmed = diffs.get("confirmed")
    prec_loss = diffs.get("expected_archive_precision_loss")
    info_list = diffs.get("informational")
    rmand = rdiffs.get("mandatory")
    rinfo = rdiffs.get("informational")
    for lname, lval in (
        ("confirmed", confirmed),
        ("expected_archive_precision_loss", prec_loss),
        ("informational", info_list),
        ("root_mandatory", rmand),
        ("root_informational", rinfo),
    ):
        if not isinstance(lval, list):
            errs.append(f"{label}_difference_array_invalid:{lname}")

    req_count_keys = (
        "confirmed_differences",
        "expected_archive_precision_loss",
        "informational_metadata_differences",
        "root_mandatory_differences",
        "root_informational_differences",
    )
    for ck in req_count_keys:
        cv = counts.get(ck)
        if not _is_strict_int(cv) or cv < 0:
            errs.append(f"{label}_count_invalid:{ck}")

    if isinstance(confirmed, list) and _is_strict_int(counts.get("confirmed_differences")):
        if len(confirmed) != counts["confirmed_differences"]:
            errs.append(f"{label}_count_mismatch:confirmed")
        if len(confirmed) > 0:
            errs.append(f"{label}_confirmed_differences_present")
    if isinstance(prec_loss, list) and _is_strict_int(counts.get("expected_archive_precision_loss")):
        if len(prec_loss) != counts["expected_archive_precision_loss"]:
            errs.append(f"{label}_count_mismatch:precision_loss")
        if len(prec_loss) > 0:
            errs.append(f"{label}_archive_precision_loss_present")
    if isinstance(rmand, list) and _is_strict_int(counts.get("root_mandatory_differences")):
        if len(rmand) != counts["root_mandatory_differences"]:
            errs.append(f"{label}_count_mismatch:root_mandatory")
        if len(rmand) > 0:
            errs.append(f"{label}_root_mandatory_differences_present")
    if isinstance(info_list, list) and _is_strict_int(counts.get("informational_metadata_differences")):
        if len(info_list) != counts["informational_metadata_differences"]:
            errs.append(f"{label}_count_mismatch:informational")
    if isinstance(rinfo, list) and _is_strict_int(counts.get("root_informational_differences")):
        if len(rinfo) != counts["root_informational_differences"]:
            errs.append(f"{label}_count_mismatch:root_informational")

    classification = comparison.get("classification")
    if errs:
        return "rejected", errs, []

    assert isinstance(info_list, list) and isinstance(rinfo, list) and isinstance(paths_redacted, bool)
    if classification == "verified_equal":
        if len(info_list) != 0 or len(rinfo) != 0:
            return "rejected", [f"{label}_verified_equal_contradicts_informational_diffs"], []
        return "exact_equal", [], ["exact_mandatory_and_informational_equality"]

    if classification != "informational_metadata_difference":
        return "rejected", [f"{label}_unsupported_classification:{classification}"], []

    if len(info_list) == 0 and len(rinfo) == 0:
        return "rejected", [f"{label}_informational_classification_without_diffs"], []

    # Validate every root informational difference is strictly atime_ns.
    for rd in rinfo:
        if not isinstance(rd, Mapping) or rd.get("field") != "atime_ns":
            return "rejected", [f"{label}_root_non_atime_difference_refused"], []

    # Validate every entry informational difference is strictly atime_ns on a verified directory.
    if len(info_list) > 0:
        l_idx, l_errs = _index_manifest_entry_types(
            left_manifest,
            redacted=paths_redacted,
            checked_entries_sha=str(checked["left_entries_sha256"]),
            checked_root_sha=str(checked["left_root_metadata_sha256"]),
            checked_entries_count=int(checked["entries_left"]),
            label=label,
            side="left",
        )
        r_idx, r_errs = _index_manifest_entry_types(
            right_manifest,
            redacted=paths_redacted,
            checked_entries_sha=str(checked["right_entries_sha256"]),
            checked_root_sha=str(checked["right_root_metadata_sha256"]),
            checked_entries_count=int(checked["entries_right"]),
            label=label,
            side="right",
        )
        if l_errs or r_idx is None or l_idx is None or r_errs:
            return "rejected", l_errs + r_errs, []
        for item in info_list:
            if not isinstance(item, Mapping):
                return "rejected", [f"{label}_informational_diff_malformed"], []
            if item.get("field") != "atime_ns" or item.get("kind") != "informational_diff":
                return "rejected", [f"{label}_non_atime_informational_diff_refused"], []
            pref = item.get("path_ref")
            if not isinstance(pref, str) or not pref:
                return "rejected", [f"{label}_informational_diff_missing_path_ref"], []
            if pref not in l_idx or pref not in r_idx:
                return "rejected", [f"{label}_dir_atime_entry_missing_from_manifest"], []
            if l_idx[pref] != "dir" or r_idx[pref] != "dir":
                return "rejected", [f"{label}_non_directory_atime_change_refused"], []

    reasons_out = [
        "mandatory_and_root_hashes_equal",
        "informational_differences_exclusively_atime_ns",
    ]
    if len(info_list) > 0:
        reasons_out.append("all_affected_entries_verified_directories_via_manifests")
    if len(rinfo) > 0:
        reasons_out.append("root_difference_exclusively_atime_ns")
    return "accepted_directory_atime_only", [], reasons_out


def verify_post_treatment_baseline(
    baseline_post_comparison: Any,
    *,
    left_manifest: Mapping[str, Any] | None = None,
    right_manifest: Mapping[str, Any] | None = None,
) -> tuple[str, list[str], list[str]]:
    """Apply the identical original-baseline verification policy after treatment finishes."""
    return verify_original_baseline_comparison(
        baseline_post_comparison,
        left_manifest=left_manifest,
        right_manifest=right_manifest,
        label="baseline_post",
    )


def verify_baseline_and_clone_ready(
    *,
    baseline_pre_comparison: Mapping[str, Any],
    clone_d0_comparison: Mapping[str, Any],
    clone_root_ino: int,
    baseline_pre_left_manifest: Mapping[str, Any] | None = None,
    baseline_pre_right_manifest: Mapping[str, Any] | None = None,
    prior_root_inos: frozenset[int] = KNOWN_PRIOR_ROOT_INOS,
) -> list[str]:
    """Verify original baseline immutability and fresh isolated treatment clone readiness."""
    _status, base_errs, _reasons = verify_original_baseline_comparison(
        baseline_pre_comparison,
        left_manifest=baseline_pre_left_manifest,
        right_manifest=baseline_pre_right_manifest,
        label="baseline_pre",
    )
    errs = list(base_errs)
    if (
        not isinstance(clone_d0_comparison, Mapping)
        or clone_d0_comparison.get("archive_content_equal") is not True
        or clone_d0_comparison.get("full_volume_equivalence_eligible") is not True
    ):
        errs.append("treatment_clone_d0_not_equivalent_to_m0")
    if not _is_strict_int(clone_root_ino) or clone_root_ino <= 0:
        errs.append("treatment_clone_root_ino_invalid")
    elif clone_root_ino in prior_root_inos:
        errs.append("treatment_clone_root_ino_reused")
    return errs


def validate_treatment_execution_record(
    exec_result: Any,
    *,
    expected_pair_id: str,
    expected_control_run_id: str,
    timing_policy_doc: Mapping[str, Any],
    timing_policy_sha256: str,
    expected_target_canary_id: str | None = None,
    expected_run_id: str | None = None,
    prior_root_inos: frozenset[int] = KNOWN_PRIOR_ROOT_INOS,
    require_attempt_ledger: bool = True,
    allow_synthetic_policy: bool = False,
) -> tuple[bool, list[str]]:
    """Fail-closed validation of a Branch D execution record before attribution or reporting."""
    errs: list[str] = []
    if not isinstance(exec_result, Mapping):
        return False, ["exec_result_not_mapping"]

    # Identity & branch isolation.
    run_id = exec_result.get("run_id")
    pair_id = exec_result.get("pair_id")
    ctrl_id = exec_result.get("control_run_id")
    target_cid = exec_result.get("target_canary_id")
    if not _is_nonempty_str(run_id):
        errs.append("exec_run_id_missing")
    elif expected_run_id is not None and run_id != expected_run_id:
        errs.append("exec_run_id_mismatch")
    elif run_id == expected_control_run_id:
        errs.append("exec_run_id_reuses_control_run_id")
    if not _is_nonempty_str(pair_id) or pair_id != expected_pair_id:
        errs.append("exec_pair_id_mismatch")
    if exec_result.get("branch_role") != "treatment":
        errs.append("exec_branch_role_not_treatment")
    if not _is_nonempty_str(ctrl_id) or ctrl_id != expected_control_run_id:
        errs.append("exec_control_run_id_mismatch")
    elif ctrl_id in HISTORICAL_DESCRIPTIVE_CONTROL_RUN_IDS:
        errs.append("exec_control_run_id_is_historical_c1")
    if not _is_nonempty_str(target_cid):
        errs.append("exec_target_canary_id_missing")
    elif expected_target_canary_id is not None and target_cid != expected_target_canary_id:
        errs.append("exec_target_canary_id_mismatch")

    proj = exec_result.get("project_name")
    vol = exec_result.get("volume_name")
    port = exec_result.get("port")
    if not _is_nonempty_str(proj) or not _is_nonempty_str(vol):
        errs.append("exec_project_or_volume_missing")
    else:
        try:
            refuse_forbidden_treatment_target(project_name=proj, volume_name=vol, port=port)
        except TreatmentRunError as exc:
            errs.append(f"exec_target_forbidden:{exc.code}")
    ino = exec_result.get("clone_root_ino")
    if not _is_strict_int(ino) or ino <= 0 or ino in prior_root_inos:
        errs.append("exec_clone_root_ino_invalid_or_reused")

    # Policy provenance.
    pol_ok, pol_errs = tp.validate_timing_policy(
        timing_policy_doc,
        expected_schema_version=tp.POLICY_SCHEMA_VERSION_V2,
        require_frozen_measured=not allow_synthetic_policy,
        allow_synthetic_source=allow_synthetic_policy,
    )
    if not pol_ok:
        errs.extend([f"exec_policy_invalid:{e}" for e in pol_errs])
    else:
        sel = timing_policy_doc["selected_parameters"]
        ct = timing_policy_doc["clock_tolerances"]
        if exec_result.get("policy_id") != timing_policy_doc.get("policy_id"):
            errs.append("exec_policy_id_mismatch")
        if exec_result.get("policy_schema_version") != tp.POLICY_SCHEMA_VERSION_V2 or isinstance(exec_result.get("policy_schema_version"), bool):
            errs.append("exec_policy_schema_version_mismatch")
        if not isinstance(timing_policy_sha256, str) or exec_result.get("policy_sha256") != timing_policy_sha256:
            errs.append("exec_policy_sha256_mismatch")
        if exec_result.get("evaluation_rule_revision") != cal.EVALUATION_RULE_REVISION:
            errs.append("exec_evaluation_rule_revision_mismatch")
        fp = exec_result.get("frozen_parameters")
        if not isinstance(fp, Mapping):
            errs.append("exec_frozen_parameters_missing")
        else:
            exp_fp = {
                "W_obs_s": float(sel["W_obs_s"]),
                "t_settle_min_s": float(sel["t_settle_min_s"]),
                "delta_max_s": float(sel["delta_max_s"]),
                "http_timeout_s": float(sel["http_timeout_s"]),
                "numeric_consistency_tol_s": float(ct["numeric_consistency_tol_s"]),
                "scheduling_tolerance_s": float(ct["scheduling_tolerance_s"]),
            }
            for fk, fv in exp_fp.items():
                ov = fp.get(fk)
                if isinstance(ov, bool) or not isinstance(ov, (int, float)) or abs(float(ov) - fv) > 1e-12:
                    errs.append(f"exec_frozen_param_mismatch:{fk}")

    # Execution completion, safety, and clean shutdown checks.
    if exec_result.get("completed") is not True:
        errs.append("exec_not_completed")
    if exec_result.get("interrupted") is not False:
        errs.append("exec_interrupted")
    if exec_result.get("rejection_reason") is not None:
        errs.append("exec_rejection_reason_present")
    if exec_result.get("rejection_details") != []:
        errs.append("exec_rejection_details_nonempty")
    if exec_result.get("unclosed_spans") != []:
        errs.append("exec_unclosed_spans_nonempty")
    for bf in (
        "compose_config_ok",
        "runtime_identity_verified",
        "runtime_mounts_verified",
        "health_checks_ok",
        "target_get_verified",
        "target_ownership_verified_before_delete",
        "stop_attempted",
        "stop_succeeded",
        "post_stop_inspect_ok",
    ):
        if exec_result.get(bf) is not True:
            errs.append(f"exec_safety_check_failed:{bf}")
    if exec_result.get("version_verified") != "0.13.5":
        errs.append("exec_version_unverified")
    if exec_result.get("state_after_stop") != "exited":
        errs.append("exec_state_after_stop_not_exited")
    if exec_result.get("running_after_stop") is not False:
        errs.append("exec_running_after_stop_not_false")
    ec_stop = exec_result.get("exit_code_after_stop")
    if not _is_strict_int(ec_stop) or ec_stop != 0:
        errs.append("exec_exit_code_after_stop_nonzero")
    if exec_result.get("oom_killed") is not False:
        errs.append("exec_oom_killed_not_false")
    if exec_result.get("cleanup_status") != "stopped_cleanly":
        errs.append("exec_cleanup_status_not_stopped_cleanly")
    if exec_result.get("below_hard_floor_after_op") is not False:
        errs.append("exec_below_hard_floor_after_op")

    # Mutation accounting & reconciliation coherence.
    del_att = exec_result.get("delete_attempted")
    del_sent = exec_result.get("delete_requests_sent")
    retries = exec_result.get("retries_attempted")
    del_out = exec_result.get("delete_outcome")
    del_status = exec_result.get("delete_http_status")
    del_detail = exec_result.get("delete_classification_detail")
    recon = exec_result.get("reconciliation_required")

    if del_att is not True:
        errs.append("exec_delete_not_attempted")
    if not _is_strict_int(del_sent) or del_sent != 1:
        errs.append("exec_delete_requests_sent_not_one")
    if not _is_strict_int(retries) or retries != 0:
        errs.append("exec_retries_attempted_nonzero")
    if del_out not in SUBMITTED_DELETE_OUTCOMES:
        errs.append("exec_delete_outcome_invalid_for_submitted_treatment")
    if not isinstance(recon, bool):
        errs.append("exec_reconciliation_required_not_bool")
    elif del_out in ("accepted", "rejected") and recon is not False:
        errs.append("exec_reconciliation_required_contradicts_definitive_outcome")
    elif del_out in ("partial_ambiguous", "uncertain") and recon is not True:
        errs.append("exec_reconciliation_required_missing_for_ambiguous_outcome")

    if del_out == "accepted":
        if not _is_strict_int(del_status) or del_status != 200 or del_detail != "http_200_expected_message":
            errs.append("exec_accepted_outcome_contradicts_http_status_or_detail")
    elif del_out == "rejected":
        ok_http = _is_strict_int(del_status) and del_status in DEFINITIVE_DELETE_REJECTION_STATUSES
        ok_presend = del_status is None and isinstance(del_detail, str) and del_detail.startswith("pre_send_")
        if not (ok_http or ok_presend):
            errs.append("exec_rejected_outcome_contradicts_http_status_or_detail")
    elif del_out == "partial_ambiguous":
        if not _is_strict_int(del_status) or del_status != 400:
            errs.append("exec_partial_ambiguous_contradicts_http_status")

    # Durable single-attempt ledger confirmation.
    if require_attempt_ledger:
        if exec_result.get("attempt_ledger_recorded") is not True:
            errs.append("exec_attempt_ledger_not_recorded")
        if exec_result.get("attempt_key") != _slug_key("pair", expected_pair_id):
            errs.append("exec_attempt_key_mismatch")
        l_state = exec_result.get("attempt_ledger_state")
        exp_state = (
            "completed_accepted" if (del_out == "accepted" and recon is False)
            else "completed_rejected" if (del_out == "rejected" and recon is False)
            else "unresolved_ambiguous" if (del_out in ("partial_ambiguous", "uncertain") and recon is True)
            else None
        )
        if exp_state is None or l_state != exp_state:
            errs.append("exec_attempt_ledger_state_mismatch")

    # Treatment timing provenance & timestamp coherence (honest exceedances are valid descriptive records!).
    t_timing = exec_result.get("timing")
    if not isinstance(t_timing, Mapping):
        errs.append("exec_timing_missing_or_invalid")
    elif pol_ok:
        sel = timing_policy_doc["selected_parameters"]
        ct = timing_policy_doc["clock_tolerances"]
        num_tol = float(ct["numeric_consistency_tol_s"])
        sched_tol = float(ct["scheduling_tolerance_s"])
        if t_timing.get("policy_schema_version") != tp.POLICY_SCHEMA_VERSION_V2 or isinstance(t_timing.get("policy_schema_version"), bool):
            errs.append("exec_timing_policy_version_mismatch")
        if t_timing.get("policy_id") != timing_policy_doc.get("policy_id"):
            errs.append("exec_timing_policy_id_mismatch")
        if t_timing.get("policy_sha256") != timing_policy_sha256:
            errs.append("exec_timing_policy_sha256_mismatch")
        t_num = t_timing.get("numeric_consistency_tol_s")
        t_sched = t_timing.get("scheduling_tolerance_s")
        if isinstance(t_num, bool) or not isinstance(t_num, (int, float)) or abs(float(t_num) - num_tol) > 1e-12:
            errs.append("exec_timing_numeric_tol_mismatch")
        if isinstance(t_sched, bool) or not isinstance(t_sched, (int, float)) or abs(float(t_sched) - sched_tol) > 1e-12:
            errs.append("exec_timing_scheduling_tol_mismatch")
        _wd, _d_exc, _d_over, _d_dev, t_errs = cal._check_branch_timing_coherence(
            t_timing,
            "treatment",
            float(sel["W_obs_s"]),
            float(sel["t_settle_min_s"]),
            num_tol,
            sched_tol,
            policy_version=2,
        )
        errs.extend([f"exec_timing:{e}" for e in t_errs])

    return len(errs) == 0, sorted(set(errs))


def run_live_treatment_branch(
    *,
    run_id: str,
    pair_id: str,
    branch: pm.BranchSpec,
    control_run_id: str,
    control_storage_valid: bool,
    control_timing: Mapping[str, Any],
    baseline_pre_comparison: Mapping[str, Any],
    clone_d0_comparison: Mapping[str, Any],
    clone_root_ino: int,
    baseline_pre_left_manifest: Mapping[str, Any] | None = None,
    baseline_pre_right_manifest: Mapping[str, Any] | None = None,
    timing_policy_doc: Mapping[str, Any],
    timing_policy_sha256: str,
    compose_file: Path,
    override_file: Path,
    env_file: Path,
    credentials_path: Path,
    mappings_path: Path,
    registry_path: Path,
    disk_path: Path,
    expected_baseline_secret_sha256: str,
    attempt_state_dir: Path | str | None = None,
    expected_control_binding: ControlBindingSpec | None = None,
    execution_enabled: bool = False,
    owner_authorization_token: str | None = None,
    authorized_pair_id: str | None = None,
    authorized_target_file_id: str | None = None,
    expected_architecture: str | None = None,
    prior_root_inos: frozenset[int] = KNOWN_PRIOR_ROOT_INOS,
    runner: rc.Runner = rc.default_runner,
    opener: Any = None,
    clock: Callable[[], float] = time.monotonic,
    sleeper: Callable[[float], None] = time.sleep,
    on_stage_record: Callable[[str, Mapping[str, Any]], None] | None = None,
    compose_timeout_s: float = DEFAULT_COMPOSE_TIMEOUT_S,
    stop_timeout_s: float = DEFAULT_STOP_TIMEOUT_S,
    allow_synthetic_policy: bool = False,
) -> dict[str, Any]:
    """Execute ONE authorized single-DELETE Branch D lifecycle (DISABLED by default).

    Acquires durable cross-process/thread locks + fsynced ledger claim before startup,
    records `intent_recorded` durably **before** `_http_delete_json`, never retries DELETE,
    and persists intermediate stage records via `on_stage_record`.
    """
    # 0. Explicit owner authorization gate — execution is disabled by default!
    if (
        execution_enabled is not True
        or not isinstance(owner_authorization_token, str)
        or not owner_authorization_token.strip()
        or not _is_nonempty_str(pair_id)
        or pair_id != pair_id.strip()
        or authorized_pair_id != pair_id
        or not _is_safe_target_file_id(authorized_target_file_id)
    ):
        raise TreatmentRunError(
            "treatment_execution_disabled_or_unauthorized",
            "Branch D is disabled by default and requires explicit owner authorization matching pair_id and safe target_file_id",
        )
    if not _is_nonempty_str(run_id) or run_id == control_run_id:
        raise TreatmentRunError("invalid_treatment_run_id", "treatment run_id must be non-empty and distinct from control_run_id")
    if branch.role != "treatment":
        raise TreatmentRunError("branch_role_not_treatment", "Branch D adapter accepts role='treatment' only")

    binding, bind_errs = _resolve_control_binding(expected_control_binding)
    if bind_errs or binding is None:
        raise TreatmentRunError("control_or_policy_provenance_invalid", ",".join(bind_errs))

    refuse_forbidden_treatment_target(
        project_name=branch.project_name,
        volume_name=branch.volume_name,
        port=branch.port,
        expected_control_binding=binding,
    )
    if not isinstance(expected_baseline_secret_sha256, str) or not rc._FULL_HEX64_RE.fullmatch(expected_baseline_secret_sha256):
        raise TreatmentRunError("baseline_secret_digest_invalid", "expected_baseline_secret_sha256 must be lowercase 64-hex")

    prov_errs = verify_control_provenance_for_treatment(
        control_run_id=control_run_id,
        control_storage_valid=control_storage_valid,
        control_timing=control_timing,
        timing_policy_doc=timing_policy_doc,
        timing_policy_sha256=timing_policy_sha256,
        expected_control_binding=binding,
        allow_synthetic_policy=allow_synthetic_policy,
    )
    if prov_errs:
        raise TreatmentRunError("control_or_policy_provenance_invalid", ",".join(prov_errs))

    base_pre_status, base_pre_errs, base_pre_reasons = verify_original_baseline_comparison(
        baseline_pre_comparison,
        left_manifest=baseline_pre_left_manifest,
        right_manifest=baseline_pre_right_manifest,
        label="baseline_pre",
    )
    clone_errs = verify_baseline_and_clone_ready(
        baseline_pre_comparison=baseline_pre_comparison,
        clone_d0_comparison=clone_d0_comparison,
        clone_root_ino=clone_root_ino,
        baseline_pre_left_manifest=baseline_pre_left_manifest,
        baseline_pre_right_manifest=baseline_pre_right_manifest,
        prior_root_inos=prior_root_inos,
    )
    if clone_errs:
        raise TreatmentRunError("baseline_or_clone_not_ready", ",".join(clone_errs))

    email, password, expected_uid, file_id, target_cid = load_verified_target_mapping(
        credentials_path, mappings_path, registry_path
    )
    if file_id != authorized_target_file_id:
        raise TreatmentRunError("authorized_target_file_id_mismatch", "authorized target file ID does not match registry target mapping")

    sel = timing_policy_doc["selected_parameters"]
    ct = timing_policy_doc["clock_tolerances"]
    w_obs_s = float(sel["W_obs_s"])
    t_settle_min_s = float(sel["t_settle_min_s"])
    delta_max_s = float(sel["delta_max_s"])
    http_timeout_s = float(sel["http_timeout_s"])
    num_tol_s = float(ct["numeric_consistency_tol_s"])
    sched_tol_s = float(ct["scheduling_tolerance_s"])

    arch = expected_architecture if expected_architecture is not None else ow.native_architecture(platform.machine())
    if arch not in rc.SUPPORTED_ARCHITECTURES:
        raise TreatmentRunError("unsupported_architecture", f"unsupported architecture: {arch}")

    free_before = round(shutil.disk_usage(disk_path).free / float(1024**3), 4)
    if free_before < HARD_FLOOR_GIB:
        raise TreatmentRunError("below_hard_floor", f"host free disk {free_before:.2f} GiB below {HARD_FLOOR_GIB:.2f} GiB floor")

    # Durable single-attempt guard — MUST succeed before Docker startup or HTTP activity!
    store = TreatmentAttemptStore(attempt_state_dir)  # type: ignore[arg-type]
    attempt = store.claim_attempt(
        pair_id=pair_id,
        run_id=run_id,
        control_run_id=control_run_id,
        volume_name=branch.volume_name,
        target_canary_id=target_cid,
        policy_id=str(timing_policy_doc["policy_id"]),
        policy_sha256=timing_policy_sha256,
    )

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
        "branch_role": "treatment",
        "control_run_id": control_run_id,
        "control_binding_mode": binding.binding_mode,
        "target_canary_id": target_cid,
        "project_name": branch.project_name,
        "volume_name": branch.volume_name,
        "clone_root_ino": clone_root_ino,
        "port": branch.port,
        "baseline_pre_verification": {
            "status": base_pre_status,
            "comparison_classification": baseline_pre_comparison.get("classification"),
            "acceptance_reasons": list(base_pre_reasons),
        },
        "policy_id": timing_policy_doc["policy_id"],
        "policy_schema_version": 2,
        "policy_sha256": timing_policy_sha256,
        "evaluation_rule_revision": cal.EVALUATION_RULE_REVISION,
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
        "attempt_key": attempt.pair_key,
        "attempt_ledger_recorded": False,
        "attempt_ledger_state": "preflight_claimed",
        "delete_requests_sent": 0,
        "delete_attempted": False,
        "delete_http_status": None,
        "delete_outcome": "not_submitted",
        "delete_classification_detail": None,
        "reconciliation_required": False,
        "retries_attempted": 0,
        "compose_config_ok": False,
        "runtime_identity_verified": False,
        "runtime_mounts_verified": False,
        "container_id_short": None,
        "health_checks_ok": False,
        "version_verified": None,
        "target_get_verified": False,
        "target_ownership_verified_before_delete": False,
        "healthcheck_intervals_s": [],
        "docker_stats": None,
        "spans_s": {},
        "unclosed_spans": [],
        "timing": {
            "completed": False,
            "interrupted": False,
            "policy_schema_version": 2,
            "policy_id": timing_policy_doc["policy_id"],
            "policy_sha256": timing_policy_sha256,
            "numeric_consistency_tol_s": num_tol_s,
            "scheduling_tolerance_s": sched_tol_s,
            "t_act0_s": None,
            "t_deadline_s": None,
            "t_req_start_s": None,
            "t_req_end_s": None,
            "t_stop_start_s": None,
            "actual_W_s": None,
            "post_response_settle_s": None,
            "scheduling_deviation_s": None,
            "action_deadline_exceeded": None,
            "window_exceeded": None,
            "scheduling_oversleep_exceeded": None,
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

    def _emit_stage(stage_name: str) -> None:
        if on_stage_record is not None:
            on_stage_record(stage_name, json.loads(json.dumps(result)))

    _emit_stage("preflight_verified")
    container_may_be_running = False
    ledger_write_failed = False
    try:
        cfg_out = runner(compose_base + ["config", "--format", "json"], 30.0)
        if cfg_out.timed_out:
            raise TreatmentRunError("compose_config_timeout", "docker compose config timed out")
        if cfg_out.returncode != 0:
            raise TreatmentRunError("compose_config_failed", "docker compose config failed")
        try:
            cfg = json.loads(cfg_out.stdout)
        except ValueError as exc:
            raise TreatmentRunError("compose_config_invalid_json", "docker compose config invalid JSON") from exc
        c_res, sec_fp, _ = cv._verify_branch_compose_internal(
            cfg,
            branch,
            baseline_volume_name=rc.BASELINE_VOLUME,
            expect_read_only=False,
            compose_cli_json_defaults=True,
        )
        if not c_res["config_ok"]:
            raise TreatmentRunError("compose_verify_failed", ",".join(c_res["reasons"]))
        if sec_fp != expected_baseline_secret_sha256:
            raise TreatmentRunError("secret_mismatch_vs_baseline", "branch secret digest does not match baseline")
        result["compose_config_ok"] = True

        rec.start("startup_s")
        container_may_be_running = True
        up_out = runner(compose_base + ["up", "-d", "--wait", "--pull", "never", "--no-build"], compose_timeout_s)
        rec.stop("startup_s")
        if up_out.timed_out:
            raise TreatmentRunError("compose_up_timeout", "docker compose up --wait timed out")
        if up_out.returncode != 0:
            raise TreatmentRunError("compose_up_failed", "docker compose up --wait failed")

        ps_out = runner(compose_base + ["ps", "-q", branch.service_name], 30.0)
        if ps_out.timed_out:
            raise TreatmentRunError("container_ps_timeout", "docker compose ps timed out")
        ps_lines = [ln.strip() for ln in ps_out.stdout.splitlines() if ln.strip()] if ps_out.returncode == 0 else []
        if len(ps_lines) != 1 or not dc.CONTAINER_ID_RE.fullmatch(ps_lines[0]):
            raise TreatmentRunError("container_id_missing", "could not resolve unique container id")
        cid = ps_lines[0]

        ins_out = runner(["docker", "inspect", "--type", "container", cid], 30.0)
        if ins_out.timed_out or ins_out.returncode != 0:
            raise TreatmentRunError("container_inspect_failed", "docker inspect failed")
        ins = rc._parse_single_inspect_object(ins_out.stdout, err_code="container_inspect_malformed")
        image_id = dc.allowed(ins.get("Image"), dc.DIGEST_RE)
        if image_id is None:
            raise TreatmentRunError("image_id_missing", "container inspect missing image digest")
        img_out = runner(["docker", "image", "inspect", image_id], 30.0)
        if img_out.timed_out or img_out.returncode != 0:
            raise TreatmentRunError("image_inspect_failed", "docker image inspect failed")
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
            raise TreatmentRunError("runtime_identity_or_mount_mismatch", ",".join(id_reasons))
        result["runtime_mounts_verified"] = True
        result["runtime_identity_verified"] = True
        result["container_id_short"] = live_full_id[:12]

        for ep in ("/health", "/health/db", "/ready"):
            validate_treatment_http_target("GET", f"{base_url}{ep}", target_file_id=file_id)
            st_code, body, err = rc._http_json("GET", f"{base_url}{ep}", timeout_s=http_timeout_s, opener=opener)
            if err is not None or st_code != 200 or not isinstance(body, dict) or body.get("status") is not True:
                raise TreatmentRunError("health_endpoint_failed", f"endpoint {ep} failed (status={st_code}, err={err})")
        result["health_checks_ok"] = True
        validate_treatment_http_target("GET", f"{base_url}/api/version", target_file_id=file_id)
        vst, vbody, verr = rc._http_json("GET", f"{base_url}/api/version", timeout_s=http_timeout_s, opener=opener)
        if verr is not None or vst != 200 or not isinstance(vbody, dict) or vbody.get("version") != "0.13.5":
            raise TreatmentRunError("version_check_failed", "unexpected /api/version response")
        result["version_verified"] = "0.13.5"

        rec.start("signin_s")
        validate_treatment_http_target("POST", f"{base_url}/api/v1/auths/signin", target_file_id=file_id)
        sst, sbody, serr = rc._http_json(
            "POST", f"{base_url}/api/v1/auths/signin",
            payload={"email": email, "password": password},
            timeout_s=http_timeout_s, opener=opener,
        )
        rec.stop("signin_s")
        token = sbody.get("token") if (serr is None and sst == 200 and isinstance(sbody, dict)) else None
        if not isinstance(token, str) or not token:
            raise TreatmentRunError("signin_failed", f"synthetic signin failed (status={sst}, err={serr})")

        rec.start("get_file_s")
        validate_treatment_http_target("GET", f"{base_url}/api/v1/files/{file_id}", target_file_id=file_id)
        fst, fbody, ferr = rc._http_json(
            "GET", f"{base_url}/api/v1/files/{file_id}",
            headers={"Authorization": f"Bearer {token}"},
            timeout_s=http_timeout_s, opener=opener,
        )
        rec.stop("get_file_s")
        if (
            ferr is not None
            or fst != 200
            or not isinstance(fbody, dict)
            or fbody.get("id") != file_id
            or fbody.get("user_id") != expected_uid
        ):
            token = ""
            raise TreatmentRunError("target_ownership_check_failed", f"file ownership check failed (status={fst}, err={ferr})")
        result["target_get_verified"] = True
        result["target_ownership_verified_before_delete"] = True

        # Predeclared monotonic observation window — single-shot DELETE with durable intent FIRST!
        t_act0 = float(clock())
        t_deadline = t_act0 + w_obs_s
        result["timing"]["t_act0_s"] = round(t_act0, 6)
        result["timing"]["t_deadline_s"] = round(t_deadline, 6)

        if result["delete_requests_sent"] >= 1:
            token = ""
            raise TreatmentRunError("duplicate_delete_forbidden", "DELETE may never be submitted more than once")

        # DURABLE INTENT RECORD: fsynced BEFORE any DELETE byte leaves this process!
        attempt.record_delete_intent()
        result["attempt_ledger_state"] = "intent_recorded"
        result["reconciliation_required"] = True
        _emit_stage("delete_intent_recorded")

        t_req_start = float(clock())
        t_req_end = t_req_start
        result["timing"]["t_req_start_s"] = round(t_req_start, 6)
        result["delete_attempted"] = True
        result["delete_requests_sent"] = 1
        rec.start("delete_s")
        try:
            del_st, del_body, del_err = _http_delete_json(
                f"{base_url}/api/v1/files/{file_id}",
                target_file_id=file_id,
                token=token,
                timeout_s=http_timeout_s,
                opener=opener,
            )
        finally:
            token = ""
            t_req_end = float(clock())
            rec.stop("delete_s")

        delete_outcome, recon_req, detail = classify_delete_response(del_st, del_body, del_err)
        result["delete_http_status"] = del_st
        result["delete_outcome"] = delete_outcome
        result["delete_classification_detail"] = detail
        result["reconciliation_required"] = recon_req
        result["timing"]["t_req_end_s"] = round(t_req_end, 6)
        try:
            attempt.record_delete_outcome(
                http_status=del_st,
                delete_outcome=delete_outcome,
                detail=detail,
                reconciliation_required=recon_req,
            )
            result["attempt_ledger_state"] = attempt.record["state"]
        except TreatmentRunError:
            ledger_write_failed = True
            result["reconciliation_required"] = True
            raise
        _emit_stage("post_delete_response")

        # Hold until max(t_deadline, t_req_end + t_settle_min_s) regardless of DELETE outcome.
        target_stop = max(t_deadline, t_req_end + t_settle_min_s)
        mid_target = min(target_stop, max(t_req_end, t_act0 + min(10.0, w_obs_s * 0.25)))
        if mid_target > clock():
            rct._wait_until_deadline(deadline_s=mid_target, clock=clock, sleeper=sleeper)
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

        rct._wait_until_deadline(deadline_s=target_stop, clock=clock, sleeper=sleeper)
        t_stop_start = float(clock())
        actual_w = round(t_stop_start - t_act0, 6)
        settle = round(t_stop_start - t_req_end, 6)
        sched_dev = round(t_stop_start - target_stop, 6)
        # Prospective v2.1 rule: action-completion horizon strictly uses numeric_consistency_tol_s!
        action_deadline_exceeded = (t_req_end + t_settle_min_s) > (t_deadline + num_tol_s)
        oversleep_exceeded = (t_stop_start - target_stop) > sched_tol_s

        result["timing"].update({
            "t_stop_start_s": round(t_stop_start, 6),
            "actual_W_s": actual_w,
            "post_response_settle_s": settle,
            "scheduling_deviation_s": sched_dev,
            "action_deadline_exceeded": action_deadline_exceeded,
            "window_exceeded": action_deadline_exceeded,
            "scheduling_oversleep_exceeded": oversleep_exceeded,
        })
        _emit_stage("post_timing")

        rec.start("shutdown_s")
        result["stop_attempted"] = True
        stop_out = runner(compose_base + ["stop"], stop_timeout_s)
        rec.stop("shutdown_s")
        if stop_out.timed_out:
            result["stop_succeeded"] = False
            result["cleanup_status"] = "stop_timeout_manual_check_required"
            raise TreatmentRunError("compose_stop_timeout", "docker compose stop timed out")
        if stop_out.returncode != 0:
            result["stop_succeeded"] = False
            result["cleanup_status"] = "stop_failed_manual_check_required"
            raise TreatmentRunError("compose_stop_failed", "docker compose stop failed")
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
            raise TreatmentRunError(post_reasons[0], ",".join(post_reasons))

        result["post_stop_inspect_ok"] = True
        result["cleanup_status"] = "stopped_cleanly"
        container_may_be_running = False
        _emit_stage("post_stop")

        if actual_w + num_tol_s < w_obs_s:
            raise TreatmentRunError("stopped_before_common_deadline", "treatment stopped before t_deadline")
        if settle + num_tol_s < t_settle_min_s:
            raise TreatmentRunError("insufficient_post_response_settle", "treatment stopped before t_settle_min_s")

        free_after = round(shutil.disk_usage(disk_path).free / float(1024**3), 4)
        result["free_disk_gib_after"] = free_after
        if free_after < HARD_FLOOR_GIB:
            result["below_hard_floor_after_op"] = True
            raise TreatmentRunError("below_hard_floor_after_op", f"host free disk {free_after:.2f} GiB fell below {HARD_FLOOR_GIB:.2f} GiB floor")

        summary = rec.summary()
        result["spans_s"] = summary["spans_s"]
        result["unclosed_spans"] = summary["unclosed_spans"]
        result["timing"]["completed"] = True
        result["timing"]["interrupted"] = False
        result["finished_utc"] = dc.utc_now()
        result["completed"] = True
        result["interrupted"] = False
        final_state = attempt.finalize(
            completed=True,
            interrupted=False,
            delete_attempted=result["delete_attempted"],
            delete_outcome=result["delete_outcome"],
            reconciliation_required=result["reconciliation_required"],
            rejection_reason=None,
        )
        result["attempt_ledger_recorded"] = True
        result["attempt_ledger_state"] = final_state
        _emit_stage("final")
        return result
    except Exception as exc:
        result["interrupted"] = True
        result["completed"] = False
        result["timing"]["completed"] = False
        result["timing"]["interrupted"] = True
        result["rejection_reason"] = exc.code if isinstance(exc, TreatmentRunError) else type(exc).__name__
        if result["delete_attempted"]:
            if result["delete_outcome"] == "not_submitted":
                result["delete_outcome"] = "uncertain"
                result["delete_classification_detail"] = "exception_during_delete"
            result["reconciliation_required"] = True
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
        if not ledger_write_failed:
            try:
                final_state = attempt.finalize(
                    completed=False,
                    interrupted=True,
                    delete_attempted=result["delete_attempted"],
                    delete_outcome=result["delete_outcome"],
                    reconciliation_required=result["reconciliation_required"],
                    rejection_reason=result["rejection_reason"],
                )
                result["attempt_ledger_recorded"] = True
                result["attempt_ledger_state"] = final_state
            except TreatmentRunError:
                result["attempt_ledger_recorded"] = False
                if result["delete_attempted"]:
                    result["reconciliation_required"] = True
        else:
            result["attempt_ledger_recorded"] = False
        _emit_stage("final")
        return result
    finally:
        attempt.close()


def _verify_exec_against_attempt_ledger(
    *,
    attempt_state_dir: Path | str,
    pair_id: str,
    exec_result: Mapping[str, Any],
    binding: ExperimentEvidenceBinding,
) -> list[str]:
    errs: list[str] = []
    try:
        ledger = TreatmentAttemptStore(attempt_state_dir, create=False).read_attempt(pair_id)
    except TreatmentRunError as exc:
        return [f"attempt_ledger_unreadable:{exc.code}"]
    pairs = [
        ("pair_id", ledger.get("pair_id"), binding.pair_id),
        ("run_id", ledger.get("run_id"), binding.treatment_execution_run_id),
        ("exec_run_id", ledger.get("run_id"), exec_result.get("run_id")),
        ("control_run_id", ledger.get("control_run_id"), binding.control_execution_run_id),
        ("volume_name", ledger.get("volume_name"), exec_result.get("volume_name")),
        ("target_canary_id", ledger.get("target_canary_id"), binding.expected_target_canary_id),
        ("policy_id", ledger.get("policy_id"), binding.timing_policy_id),
        ("policy_sha256", ledger.get("policy_sha256"), binding.timing_policy_sha256),
        ("attempt_key", ledger.get("attempt_key"), exec_result.get("attempt_key")),
        ("state", ledger.get("state"), exec_result.get("attempt_ledger_state")),
        ("delete_attempted", ledger.get("delete_attempted"), exec_result.get("delete_attempted")),
        ("delete_requests_sent", ledger.get("delete_requests_sent"), exec_result.get("delete_requests_sent")),
        ("delete_http_status", ledger.get("delete_http_status"), exec_result.get("delete_http_status")),
        ("delete_outcome", ledger.get("delete_outcome"), exec_result.get("delete_outcome")),
        ("reconciliation_required", ledger.get("reconciliation_required"), exec_result.get("reconciliation_required")),
    ]
    for label, left, right in pairs:
        if type(left) is not type(right) or left != right:
            errs.append(f"attempt_ledger_mismatch:{label}")
    return errs


def verify_experiment_evidence_binding(
    *,
    binding: ExperimentEvidenceBinding,
    pair_id: str,
    t0_bundle: Mapping[str, Any],
    control_bundle: Mapping[str, Any],
    d1_bundle: Mapping[str, Any],
    norm_registry: Mapping[str, Any],
    control_run_id: str,
    timing_policy_doc: Mapping[str, Any],
    timing_policy_sha256: str,
    treatment_exec_result: Mapping[str, Any],
    measured_provenance: Any = None,
    statistical_unit_meta: Any = None,
    attempt_state_dir: Path | str | None = None,
) -> tuple[list[str], dict[str, Any]]:
    """Independently verify complete binding between plan, execution, scans, manifests, ledger, and unit metadata."""
    errs: list[str] = []
    if not _is_nonempty_str(binding.pair_id) or binding.pair_id != pair_id:
        errs.append("binding_pair_id_mismatch")
    if not _is_nonempty_str(binding.control_execution_run_id):
        errs.append("binding_control_exec_id_missing")
    elif binding.control_execution_run_id in HISTORICAL_DESCRIPTIVE_CONTROL_RUN_IDS:
        errs.append("binding_control_is_historical_c1")
    elif binding.control_execution_run_id != control_run_id:
        errs.append("binding_control_exec_id_mismatch")
    if not _is_nonempty_str(binding.treatment_execution_run_id):
        errs.append("binding_treatment_exec_id_missing")
    elif binding.treatment_execution_run_id == binding.control_execution_run_id:
        errs.append("binding_treatment_reuses_control_exec_id")

    if isinstance(treatment_exec_result, Mapping):
        if treatment_exec_result.get("run_id") != binding.treatment_execution_run_id:
            errs.append("binding_exec_run_id_mismatch")
        if treatment_exec_result.get("control_run_id") != binding.control_execution_run_id:
            errs.append("binding_exec_control_run_id_mismatch")
        if treatment_exec_result.get("pair_id") != binding.pair_id:
            errs.append("binding_exec_pair_id_mismatch")
        if treatment_exec_result.get("target_canary_id") != binding.expected_target_canary_id:
            errs.append("binding_exec_target_canary_mismatch")

    if not _is_nonempty_str(binding.timing_policy_id) or timing_policy_doc.get("policy_id") != binding.timing_policy_id:
        errs.append("binding_timing_policy_id_mismatch")
    if not isinstance(binding.timing_policy_sha256, str) or not rc._FULL_HEX64_RE.fullmatch(binding.timing_policy_sha256):
        errs.append("binding_timing_policy_sha256_invalid")
    elif timing_policy_sha256 != binding.timing_policy_sha256:
        errs.append("binding_timing_policy_sha256_mismatch")

    # Validate branch expectation roles & cross-branch uniqueness.
    branch_specs = [("baseline_t0", binding.t0, t0_bundle), ("control", binding.control, control_bundle), ("treatment", binding.treatment, d1_bundle)]
    seen_scan_ids: set[str] = set()
    seen_exec_ids: set[str] = set()
    seen_obs_ids: set[str] = set()
    seen_inst_ids: set[str] = set()
    scan_id_to_role: dict[str, str] = {}
    for exp_role, spec, _b in branch_specs:
        if not isinstance(spec, BranchEvidenceExpectation):
            errs.append(f"binding_branch_spec_invalid:{exp_role}")
            continue
        if spec.role != exp_role:
            errs.append(f"binding_branch_role_mismatch:{exp_role}")
        if not _is_nonempty_str(spec.scan_run_id):
            errs.append(f"binding_scan_run_id_missing:{exp_role}")
        else:
            if spec.scan_run_id in HISTORICAL_DESCRIPTIVE_CONTROL_SCAN_RUN_IDS:
                errs.append(f"binding_scan_run_id_is_historical_c1:{exp_role}")
            if spec.scan_run_id in seen_scan_ids:
                errs.append(f"binding_duplicate_scan_run_id:{exp_role}")
            seen_scan_ids.add(spec.scan_run_id)
            scan_id_to_role[spec.scan_run_id] = exp_role
        if spec.execution_run_id is not None:
            if not _is_nonempty_str(spec.execution_run_id):
                errs.append(f"binding_exec_run_id_invalid:{exp_role}")
            elif spec.execution_run_id in seen_exec_ids:
                errs.append(f"binding_duplicate_exec_run_id:{exp_role}")
            else:
                seen_exec_ids.add(spec.execution_run_id)
        if spec.observation_id is not None:
            if not _is_nonempty_str(spec.observation_id) or spec.observation_id in seen_obs_ids:
                errs.append(f"binding_invalid_or_duplicate_observation_id:{exp_role}")
            else:
                seen_obs_ids.add(spec.observation_id)
        if spec.branch_instance_id is not None:
            if not _is_nonempty_str(spec.branch_instance_id) or spec.branch_instance_id in seen_inst_ids:
                errs.append(f"binding_invalid_or_duplicate_branch_instance_id:{exp_role}")
            else:
                seen_inst_ids.add(spec.branch_instance_id)
        if spec.snapshot_id is not None and (not isinstance(spec.snapshot_id, str) or not _SNAPSHOT_ID_RE.fullmatch(spec.snapshot_id)):
            errs.append(f"binding_snapshot_id_invalid:{exp_role}")
        for hname, hval in (("manifest_sha256", spec.manifest_sha256), ("parent_manifest_sha256", spec.parent_manifest_sha256)):
            if hval is not None and (not isinstance(hval, str) or not rc._FULL_HEX64_RE.fullmatch(hval)):
                errs.append(f"binding_{hname}_invalid:{exp_role}")
        if binding.require_measured_fields:
            for req_f in ("snapshot_id", "observation_id", "branch_instance_id", "manifest_sha256"):
                if getattr(spec, req_f) is None:
                    errs.append(f"binding_measured_field_missing:{exp_role}:{req_f}")
            if exp_role in ("baseline_t0", "control") and spec.parent_manifest_sha256 is None:
                errs.append(f"binding_measured_field_missing:{exp_role}:parent_manifest_sha256")

    if isinstance(binding.control, BranchEvidenceExpectation) and binding.control.execution_run_id != binding.control_execution_run_id:
        errs.append("binding_control_branch_exec_id_mismatch")
    if isinstance(binding.treatment, BranchEvidenceExpectation) and binding.treatment.execution_run_id != binding.treatment_execution_run_id:
        errs.append("binding_treatment_branch_exec_id_mismatch")

    if binding.t0_archive_sha256 is not None and (not isinstance(binding.t0_archive_sha256, str) or not rc._FULL_HEX64_RE.fullmatch(binding.t0_archive_sha256)):
        errs.append("binding_t0_archive_sha256_invalid")
    if binding.expected_registry_sha256 is not None and (not isinstance(binding.expected_registry_sha256, str) or not rc._FULL_HEX64_RE.fullmatch(binding.expected_registry_sha256)):
        errs.append("binding_registry_sha256_invalid")
    if binding.require_measured_fields:
        if binding.t0_archive_sha256 is None:
            errs.append("binding_measured_t0_archive_sha256_missing")
        if binding.expected_registry_sha256 is None:
            errs.append("binding_measured_registry_sha256_missing")

    # Registry hash check (prevents substituting another canary registry!).
    if binding.expected_registry_sha256 is not None and isinstance(norm_registry, Mapping) and isinstance(norm_registry.get("canaries"), list):
        try:
            actual_reg_sha = canonical_registry_sha256(norm_registry)
            if actual_reg_sha != binding.expected_registry_sha256:
                errs.append("binding_registry_sha256_mismatch")
        except TreatmentRunError:
            errs.append("binding_registry_malformed")

    # Verify every candidate bundle against its independent expectation (including swaps & historical C1!).
    for exp_role, spec, bundle in branch_specs:
        if not isinstance(spec, BranchEvidenceExpectation):
            continue
        if not isinstance(bundle, Mapping):
            errs.append(f"bundle_missing:{exp_role}")
            continue
        summary = bundle.get("summary")
        obs_doc = bundle.get("observations")
        details = bundle.get("details")
        if not isinstance(summary, Mapping) or not isinstance(obs_doc, Mapping) or not isinstance(details, Mapping):
            errs.append(f"bundle_incomplete:{exp_role}")
            continue
        b_run = summary.get("run_id")
        if b_run in HISTORICAL_DESCRIPTIVE_CONTROL_SCAN_RUN_IDS:
            errs.append(f"bundle_is_historical_c1:{exp_role}")
        if b_run != spec.scan_run_id:
            if isinstance(b_run, str) and b_run in scan_id_to_role and scan_id_to_role[b_run] != exp_role:
                errs.append(f"swapped_evidence_bundle:{exp_role}_got_{scan_id_to_role[b_run]}")
            else:
                errs.append(f"bundle_scan_run_id_mismatch:{exp_role}")
        if obs_doc.get("run_id") != spec.scan_run_id or details.get("run_id") != spec.scan_run_id:
            errs.append(f"bundle_nested_run_id_mismatch:{exp_role}")
        if bundle.get("branch_role") is not None and bundle.get("branch_role") != exp_role:
            errs.append(f"bundle_branch_role_mismatch:{exp_role}")
        if bundle.get("pair_id") is not None and bundle.get("pair_id") != binding.pair_id:
            errs.append(f"bundle_pair_id_mismatch:{exp_role}")
        if spec.snapshot_id is not None and summary.get("snapshot_id") != spec.snapshot_id:
            errs.append(f"bundle_snapshot_id_mismatch:{exp_role}")
        if spec.observation_id is not None and bundle.get("observation_id") != spec.observation_id:
            errs.append(f"bundle_observation_id_mismatch:{exp_role}")
        if spec.branch_instance_id is not None and bundle.get("branch_instance_id") != spec.branch_instance_id:
            errs.append(f"bundle_branch_instance_id_mismatch:{exp_role}")
        if spec.manifest_sha256 is not None and bundle.get("scan_manifest_sha256") != spec.manifest_sha256:
            errs.append(f"bundle_scan_manifest_sha256_mismatch:{exp_role}")
        b_mprov = bundle.get("measured_provenance")
        if spec.parent_manifest_sha256 is not None:
            if not isinstance(b_mprov, Mapping) or b_mprov.get("manifest_sha256") != spec.parent_manifest_sha256:
                errs.append(f"bundle_parent_manifest_sha256_mismatch:{exp_role}")

    if binding.t0_archive_sha256 is not None and isinstance(measured_provenance, Mapping):
        if measured_provenance.get("t0_archive_sha256") is not None and measured_provenance.get("t0_archive_sha256") != binding.t0_archive_sha256:
            errs.append("measured_provenance_t0_archive_mismatch")

    # Statistical unit metadata binding (optional per-field checks).
    if isinstance(statistical_unit_meta, Mapping):
        for bfield, mfield in (
            ("expected_replicate_id", "replicate_id"),
            ("expected_evidence_bundle_id", "evidence_bundle_id"),
            ("expected_baseline_seed_id", "baseline_seed_id"),
            ("expected_app_id", "app_id"),
            ("expected_app_version", "app_version"),
            ("expected_deletion_path_id", "deletion_path_id"),
            ("expected_condition_id", "condition_id"),
        ):
            exp_v = getattr(binding, bfield)
            if exp_v is not None and statistical_unit_meta.get(mfield) != exp_v:
                errs.append(f"statistical_unit_mismatch:{mfield}")
    elif any(
        getattr(binding, bf) is not None
        for bf in (
            "expected_replicate_id", "expected_evidence_bundle_id", "expected_baseline_seed_id",
            "expected_app_id", "expected_app_version", "expected_deletion_path_id", "expected_condition_id",
        )
    ):
        errs.append("statistical_unit_meta_missing_for_binding")

    # Cross-check durable on-disk attempt ledger when state dir is supplied.
    if attempt_state_dir is not None and isinstance(treatment_exec_result, Mapping):
        errs.extend(
            _verify_exec_against_attempt_ledger(
                attempt_state_dir=attempt_state_dir,
                pair_id=pair_id,
                exec_result=treatment_exec_result,
                binding=binding,
            )
        )

    summary_out = {
        "pair_id": binding.pair_id,
        "binding_origin": binding.binding_origin,
        "control_execution_run_id": binding.control_execution_run_id,
        "treatment_execution_run_id": binding.treatment_execution_run_id,
        "t0_scan_run_id": binding.t0.scan_run_id if isinstance(binding.t0, BranchEvidenceExpectation) else None,
        "control_scan_run_id": binding.control.scan_run_id if isinstance(binding.control, BranchEvidenceExpectation) else None,
        "treatment_scan_run_id": binding.treatment.scan_run_id if isinstance(binding.treatment, BranchEvidenceExpectation) else None,
        "t0_snapshot_id": binding.t0.snapshot_id if isinstance(binding.t0, BranchEvidenceExpectation) else None,
        "control_snapshot_id": binding.control.snapshot_id if isinstance(binding.control, BranchEvidenceExpectation) else None,
        "treatment_snapshot_id": binding.treatment.snapshot_id if isinstance(binding.treatment, BranchEvidenceExpectation) else None,
        "timing_policy_id": binding.timing_policy_id,
        "timing_policy_sha256": binding.timing_policy_sha256,
        "t0_archive_sha256": binding.t0_archive_sha256,
        "expected_registry_sha256": binding.expected_registry_sha256,
        "expected_target_canary_id": binding.expected_target_canary_id,
        "expected_replicate_id": binding.expected_replicate_id,
        "expected_evidence_bundle_id": binding.expected_evidence_bundle_id,
    }
    return sorted(set(errs)), summary_out


def evaluate_and_report_treatment_pair(
    *,
    pair_id: str,
    t0_bundle: Mapping[str, Any],
    control_bundle: Mapping[str, Any],
    d1_bundle: Mapping[str, Any],
    expected_registry: Mapping[str, Any],
    control_timing: Mapping[str, Any],
    treatment_exec_result: Mapping[str, Any],
    timing_policy_doc: Mapping[str, Any],
    timing_policy_sha256: str,
    evidence_binding: ExperimentEvidenceBinding | None = None,
    attempt_state_dir: Path | str | None = None,
    control_run_id: str | None = None,
    expected_control_binding: ControlBindingSpec | None = None,
    t0_qualified: bool = False,
    source_immutability_ok: bool = False,
    clones_verified: bool = False,
    measured_provenance: Any = None,
    over_deletion_evidence: Any = None,
    statistical_unit_meta: Any = None,
    prior_root_inos: frozenset[int] = KNOWN_PRIOR_ROOT_INOS,
    require_attempt_ledger: bool = True,
    allow_synthetic: bool = False,
    allow_synthetic_policy: bool = False,
) -> dict[str, Any]:
    """Connect explicit evidence binding, control provenance, execution validation, F4 evaluation, and F7 reporting."""
    if not isinstance(evidence_binding, ExperimentEvidenceBinding):
        raise TreatmentRunError(
            "evidence_binding_missing",
            "explicit independently established ExperimentEvidenceBinding is required before evaluation",
        )
    if not allow_synthetic:
        for lbl, b in (("t0", t0_bundle), ("control", control_bundle), ("d1", d1_bundle)):
            if b.get("evidence_origin") != "measured" or b.get("synthetic_only") is not False:
                raise TreatmentRunError("synthetic_bundle_refused", f"{lbl} bundle is not verified measured evidence")
        if not evidence_binding.require_measured_fields:
            raise TreatmentRunError(
                "measured_binding_requirements_disabled",
                "require_measured_fields must be True when allow_synthetic=False",
            )
        if attempt_state_dir is None:
            raise TreatmentRunError(
                "measured_attempt_ledger_required",
                "persistent attempt_state_dir is mandatory when allow_synthetic=False",
            )
        if not require_attempt_ledger:
            raise TreatmentRunError(
                "measured_attempt_ledger_required",
                "require_attempt_ledger cannot be disabled when allow_synthetic=False",
            )

    binding, bind_errs = _resolve_control_binding(expected_control_binding)
    eff_control_run_id = (
        control_run_id
        if control_run_id is not None
        else (binding.control_run_id if binding is not None else "")
    )

    norm_reg = (
        rct.expected_registry_from_doc(expected_registry)
        if "records" in expected_registry and "canaries" not in expected_registry
        else expected_registry
    )
    expected_target_cid: str | None = None
    if isinstance(norm_reg, Mapping) and isinstance(norm_reg.get("canaries"), list):
        t_cids = [
            c.get("canary_id")
            for c in norm_reg["canaries"]
            if isinstance(c, Mapping) and c.get("kind", c.get("canary_kind")) == "target" and _is_nonempty_str(c.get("canary_id"))
        ]
        if len(t_cids) == 1:
            expected_target_cid = str(t_cids[0])

    control_gate = ev.validate_control_gate(t0_bundle, control_bundle, expected_registry=norm_reg)
    ctrl_prov_errs = list(bind_errs)
    if binding is not None:
        ctrl_prov_errs.extend(
            verify_control_provenance_for_treatment(
                control_run_id=eff_control_run_id,
                control_storage_valid=bool(control_gate["control_valid"]),
                control_timing=control_timing,
                timing_policy_doc=timing_policy_doc,
                timing_policy_sha256=timing_policy_sha256,
                expected_control_binding=binding,
                allow_synthetic_policy=allow_synthetic_policy,
            )
        )
    ctrl_prov_errs = sorted(set(ctrl_prov_errs))

    ev_bind_errs, ev_bind_summary = verify_experiment_evidence_binding(
        binding=evidence_binding,
        pair_id=pair_id,
        t0_bundle=t0_bundle,
        control_bundle=control_bundle,
        d1_bundle=d1_bundle,
        norm_registry=norm_reg,
        control_run_id=eff_control_run_id,
        timing_policy_doc=timing_policy_doc,
        timing_policy_sha256=timing_policy_sha256,
        treatment_exec_result=treatment_exec_result,
        measured_provenance=measured_provenance,
        statistical_unit_meta=statistical_unit_meta,
        attempt_state_dir=attempt_state_dir,
    )
    if expected_target_cid is not None and evidence_binding.expected_target_canary_id != expected_target_cid:
        ev_bind_errs = sorted(set(ev_bind_errs + ["binding_registry_target_canary_mismatch"]))

    exec_ok, exec_errs = validate_treatment_execution_record(
        treatment_exec_result,
        expected_pair_id=pair_id,
        expected_control_run_id=eff_control_run_id,
        timing_policy_doc=timing_policy_doc,
        timing_policy_sha256=timing_policy_sha256,
        expected_target_canary_id=expected_target_cid,
        expected_run_id=evidence_binding.treatment_execution_run_id,
        prior_root_inos=prior_root_inos,
        require_attempt_ledger=require_attempt_ledger,
        allow_synthetic_policy=allow_synthetic_policy,
    )

    combined_exec_ok = bool(exec_ok and len(ctrl_prov_errs) == 0)
    combined_exec_errs = list(exec_errs) + [f"control_provenance:{e}" for e in ctrl_prov_errs]
    ev_bind_ok = len(ev_bind_errs) == 0

    raw_outcome = treatment_exec_result.get("delete_outcome") if isinstance(treatment_exec_result, Mapping) else None
    eval_delete_outcome = raw_outcome if (isinstance(raw_outcome, str) and raw_outcome in ev.VALID_DELETE_OUTCOMES) else "unknown"
    raw_recon = treatment_exec_result.get("reconciliation_required") if isinstance(treatment_exec_result, Mapping) else None
    eff_recon = (
        True
        if (raw_recon is True or eval_delete_outcome in ("uncertain", "partial_ambiguous"))
        else (False if raw_recon is False else None)
    )

    sel = timing_policy_doc.get("selected_parameters") if isinstance(timing_policy_doc, Mapping) else None
    ct = timing_policy_doc.get("clock_tolerances") if isinstance(timing_policy_doc, Mapping) else None
    if not isinstance(sel, Mapping) or not isinstance(ct, Mapping):
        raise TreatmentRunError("control_or_policy_provenance_invalid", ",".join(ctrl_prov_errs or ["policy_nested_section_missing"]))

    eval_rec = ev.evaluate_matched_pair(
        pair_id,
        t0_bundle,
        control_bundle,
        d1_bundle,
        t0_qualified=t0_qualified,
        source_immutability_ok=source_immutability_ok,
        clones_verified=clones_verified,
        expected_registry=norm_reg,
        forced_evidence_origin="synthetic" if allow_synthetic else None,
        measured_provenance=measured_provenance,
        control_timing=control_timing,
        treatment_timing=treatment_exec_result.get("timing") if isinstance(treatment_exec_result, Mapping) else None,
        w_obs_s=float(sel["W_obs_s"]),
        t_settle_min_s=float(sel["t_settle_min_s"]),
        delta_max_s=float(sel["delta_max_s"]),
        clock_tolerance_s=float(ct["numeric_consistency_tol_s"]),
        numeric_consistency_tol_s=float(ct["numeric_consistency_tol_s"]),
        scheduling_tolerance_s=float(ct["scheduling_tolerance_s"]),
        expected_policy_schema_version=tp.POLICY_SCHEMA_VERSION_V2,
        expected_policy_id=str(timing_policy_doc["policy_id"]),
        expected_policy_sha256=timing_policy_sha256,
        delete_outcome=eval_delete_outcome,
        over_deletion_evidence=over_deletion_evidence,
        statistical_unit_meta=statistical_unit_meta,
        execution_record_valid=combined_exec_ok,
        execution_record_errors=combined_exec_errs,
        reconciliation_required=eff_recon,
        evidence_binding_valid=ev_bind_ok,
        evidence_binding_errors=ev_bind_errs,
        evidence_binding_summary=ev_bind_summary,
    )
    rec_valid, rec_errs = ev.validate_evaluation_record(eval_rec)
    report = rep.aggregate_evaluations([eval_rec]) if rec_valid else None
    return {
        "writes_survival_csv": False,
        "evidence_origin": eval_rec["evidence_origin"],
        "synthetic_only": eval_rec["synthetic_only"],
        "storage_control_gate": control_gate,
        "control_binding_mode": binding.binding_mode if binding is not None else None,
        "control_provenance_errors": ctrl_prov_errs,
        "evidence_binding_valid": ev_bind_ok,
        "evidence_binding_errors": ev_bind_errs,
        "execution_record_valid": combined_exec_ok,
        "execution_record_errors": combined_exec_errs,
        "treatment_delete_outcome": raw_outcome,
        "reconciliation_required": eff_recon is True,
        "evaluation_record_valid": rec_valid,
        "evaluation_record_errors": rec_errs,
        "evaluation": eval_rec,
        "reporting_summary": report,
    }
