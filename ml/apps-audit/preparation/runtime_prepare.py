"""Runtime Docker preparation and T0 golden-baseline preservation adapter (ML1 P05 R1).

Python 3.11 standard library only. Connects the reviewed offline P05F1 preservation
utilities (`preservation/{manifest,archive,compare}.py`) and P05F2 verification helpers
(`preparation/{prep_model,compose_verify,storage_gate,prep_qualify}.py`) to live Docker
operations against the stopped populated Open WebUI baseline and fresh disposable clones.

Hard safety boundaries:
- Original baseline project `ml1-open-webui`, volume `ml1-open-webui_data`, and port `8310`
  are strictly READ-ONLY (`readonly,volume-nocopy`) and hard-refused for any writable
  clone creation, extraction, or modification.
- Zero `docker system prune` / `volume prune`, zero `shell=True`, zero `tar.extractall()`.
- Real `docker compose ... config --format json` output is parsed and verified strictly in
  memory using `compose_cli_json_defaults=True`; `WEBUI_SECRET_KEY` is never printed, logged,
  or persisted.
- Enforces host free-space floor (`5.0 GiB` hard abort) before every major operation.
- All external Docker/Compose invocations go through an injectable `Runner` so unit tests
  run 100% offline with zero Docker or real data.
"""
from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import os
import posixpath
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
APPS_AUDIT_DIR = HERE.parent
PRESERVATION_DIR = APPS_AUDIT_DIR / "preservation"
CANARIES_DIR = APPS_AUDIT_DIR / "canaries"
DEPLOYMENTS_DIR = APPS_AUDIT_DIR / "deployments"

for _d in (str(HERE), str(PRESERVATION_DIR), str(DEPLOYMENTS_DIR)):
    if _d not in sys.path:
        sys.path.insert(0, _d)

import archive as ar
import compare as cmp
import compose_verify as cv
import deploycheck as dc
import manifest as mf
import prep_model as pm

BASELINE_PROJECT = "ml1-open-webui"
BASELINE_VOLUME = "ml1-open-webui_data"
BASELINE_PORT = 8310
HARD_FLOOR_GIB = 5.0
MAX_EXPORT_BYTES = 2 * 1024**3
STREAM_CHUNK_BYTES = 64 * 1024
EXPECTED_TOP_LEVEL_ENTRIES = frozenset({"cache", "uploads", "vector_db", "webui.db", "webui.db-shm", "webui.db-wal", "webui.db-journal"})
_MODE_OCTAL_RE = re.compile(r"^[0-7]{4}$")

_IN_CONTAINER_MANIFEST_SCRIPT = r"""
import datetime, hashlib, json, os, stat, sys

ROOT = "/data"
LABEL = sys.argv[1]
CHUNK = 65536

def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

def fs_info(st, etype):
    return {
        "ino": int(st.st_ino),
        "atime_ns": int(st.st_atime_ns),
        "ctime_ns": int(st.st_ctime_ns),
        "dir_size": int(st.st_size) if etype == "dir" else None,
        "nlink": int(st.st_nlink),
    }

def sha256_file(path, st_before):
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    h = hashlib.sha256()
    total = 0
    changed = False
    with os.fdopen(fd, "rb") as fh:
        st_open = os.fstat(fh.fileno())
        if (st_open.st_ino, st_open.st_size, st_open.st_mtime_ns, stat.S_IMODE(st_open.st_mode)) != (
            st_before.st_ino, st_before.st_size, st_before.st_mtime_ns, stat.S_IMODE(st_before.st_mode)
        ):
            changed = True
        while True:
            b = fh.read(CHUNK)
            if not b:
                break
            h.update(b)
            total += len(b)
        st_after = os.fstat(fh.fileno())
        if (st_after.st_ino, st_after.st_size, st_after.st_mtime_ns, stat.S_IMODE(st_after.st_mode), total) != (
            st_open.st_ino, st_open.st_size, st_open.st_mtime_ns, stat.S_IMODE(st_open.st_mode), st_open.st_size
        ):
            changed = True
    return h.hexdigest(), total, changed

rs = os.lstat(ROOT)
if not stat.S_ISDIR(rs.st_mode) or stat.S_ISLNK(rs.st_mode):
    raise SystemExit("root_not_dir")

root_meta = {
    "mode": f"{stat.S_IMODE(rs.st_mode):04o}",
    "uid": int(rs.st_uid),
    "gid": int(rs.st_gid),
    "mtime_s": int(rs.st_mtime_ns // 1_000_000_000),
    "mtime_ns": int(rs.st_mtime_ns),
    "mtime_precision": "ns",
    "fs_info": fs_info(rs, "dir"),
}

entries = []
issues = []
files = dirs = symlinks = unsupported = unreadable = changed_count = total_bytes = 0

for cur, dnames, fnames in os.walk(ROOT, followlinks=False):
    dnames.sort()
    fnames.sort()
    kept_dirs = []
    for name in dnames:
        full = os.path.join(cur, name)
        rel = os.path.relpath(full, ROOT).replace(os.sep, "/")
        try:
            st = os.lstat(full)
        except OSError as exc:
            unreadable += 1
            issues.append({"code": "unreadable_entry", "kind": "unreadable", "path_ref": rel, "error": str(exc.errno)})
            continue
        if stat.S_ISLNK(st.st_mode):
            tgt = os.readlink(full)
            symlinks += 1
            entries.append({
                "path": rel, "type": "symlink", "size": None, "sha256": None,
                "mode": f"{stat.S_IMODE(st.st_mode):04o}", "uid": int(st.st_uid), "gid": int(st.st_gid),
                "link_target": tgt, "mtime_s": int(st.st_mtime_ns // 1_000_000_000),
                "mtime_ns": int(st.st_mtime_ns), "mtime_precision": "ns", "fs_info": fs_info(st, "symlink"),
            })
        elif stat.S_ISDIR(st.st_mode):
            dirs += 1
            entries.append({
                "path": rel, "type": "dir", "size": None, "sha256": None,
                "mode": f"{stat.S_IMODE(st.st_mode):04o}", "uid": int(st.st_uid), "gid": int(st.st_gid),
                "link_target": None, "mtime_s": int(st.st_mtime_ns // 1_000_000_000),
                "mtime_ns": int(st.st_mtime_ns), "mtime_precision": "ns", "fs_info": fs_info(st, "dir"),
            })
            kept_dirs.append(name)
        else:
            unsupported += 1
            issues.append({"code": "unsupported_type", "kind": "unsupported_type", "path_ref": rel, "error": "special"})
    dnames[:] = kept_dirs
    for name in fnames:
        full = os.path.join(cur, name)
        rel = os.path.relpath(full, ROOT).replace(os.sep, "/")
        try:
            st = os.lstat(full)
        except OSError as exc:
            unreadable += 1
            issues.append({"code": "unreadable_entry", "kind": "unreadable", "path_ref": rel, "error": str(exc.errno)})
            continue
        if stat.S_ISLNK(st.st_mode):
            tgt = os.readlink(full)
            symlinks += 1
            entries.append({
                "path": rel, "type": "symlink", "size": None, "sha256": None,
                "mode": f"{stat.S_IMODE(st.st_mode):04o}", "uid": int(st.st_uid), "gid": int(st.st_gid),
                "link_target": tgt, "mtime_s": int(st.st_mtime_ns // 1_000_000_000),
                "mtime_ns": int(st.st_mtime_ns), "mtime_precision": "ns", "fs_info": fs_info(st, "symlink"),
            })
        elif stat.S_ISREG(st.st_mode):
            try:
                digest, size_read, chg = sha256_file(full, st)
            except OSError as exc:
                unreadable += 1
                issues.append({"code": "unreadable_file", "kind": "unreadable", "path_ref": rel, "error": str(exc.errno)})
                continue
            if chg:
                changed_count += 1
                issues.append({"code": "changed_during_read", "kind": "changed_during_inventory", "path_ref": rel, "error": "changed"})
            files += 1
            total_bytes += size_read
            entries.append({
                "path": rel, "type": "file", "size": int(size_read), "sha256": digest,
                "mode": f"{stat.S_IMODE(st.st_mode):04o}", "uid": int(st.st_uid), "gid": int(st.st_gid),
                "link_target": None, "mtime_s": int(st.st_mtime_ns // 1_000_000_000),
                "mtime_ns": int(st.st_mtime_ns), "mtime_precision": "ns", "fs_info": fs_info(st, "file"),
            })
        else:
            unsupported += 1
            issues.append({"code": "unsupported_type", "kind": "unsupported_type", "path_ref": rel, "error": "special"})

entries.sort(key=lambda e: e["path"])
proj = [
    {k: e[k] for k in ("path", "type", "size", "sha256", "mode", "uid", "gid", "link_target", "mtime_s", "mtime_ns", "mtime_precision")}
    for e in entries
]
entries_sha = hashlib.sha256(json.dumps(proj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()
rproj = {k: root_meta[k] for k in ("mode", "uid", "gid", "mtime_s", "mtime_ns", "mtime_precision")}
root_sha = hashlib.sha256(json.dumps(rproj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()
complete = (unsupported == 0 and unreadable == 0 and changed_count == 0 and len(issues) == 0)

doc = {
    "format": "ml1-fs-manifest",
    "schema_version": 2,
    "manifest_mode": "operational",
    "paths_redacted": False,
    "restorable": True,
    "source_kind": "filesystem",
    "source_label": LABEL,
    "archive_format": None,
    "ownership_supported": True,
    "mtime_precision": "ns",
    "created_at": utc_now(),
    "complete": complete,
    "root_metadata": root_meta,
    "root_metadata_sha256": root_sha,
    "entries_sha256": entries_sha,
    "summary": {
        "files": files,
        "dirs": dirs,
        "symlinks": symlinks,
        "total_file_bytes": total_bytes,
        "unsupported": unsupported,
        "unreadable": unreadable,
        "changed_during_inventory": changed_count,
        "issue_count": len(issues),
    },
    "issues": issues,
    "entries": entries,
}
sys.stdout.write(json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False))
"""


class RuntimePrepError(Exception):
    """Sanitized runtime preparation refusal or failure without secrets."""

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
        proc = subprocess.run(list(argv), capture_output=True, text=True, timeout=timeout_s, check=False)
        return CmdOutcome(proc.returncode, proc.stdout, proc.stderr, timed_out=False)
    except subprocess.TimeoutExpired:
        return CmdOutcome(-1, "", "command_timed_out", timed_out=True)
    except OSError:
        return CmdOutcome(-1, "", "cannot_run", timed_out=False)


def check_storage_floor(disk_path: Path, floor_gib: float = HARD_FLOOR_GIB) -> float:
    free_gib = shutil.disk_usage(disk_path).free / float(1024**3)
    if free_gib < floor_gib:
        raise RuntimePrepError("below_hard_floor", f"host free disk {free_gib:.2f} GiB is below {floor_gib:.2f} GiB floor")
    return round(free_gib, 4)


def refuse_baseline_mutation(*, volume_name: str | None = None, project_name: str | None = None, port: int | None = None) -> None:
    """Hard-refuse writable/destructive operations targeting the preserved baseline."""
    if volume_name is not None and volume_name.strip().lower() == BASELINE_VOLUME.lower():
        raise RuntimePrepError("baseline_volume_protected", "refusing writable operation on original ml1-open-webui_data")
    if project_name is not None and project_name.strip().lower() == BASELINE_PROJECT.lower():
        raise RuntimePrepError("baseline_project_protected", "refusing writable operation on original ml1-open-webui project")
    if port is not None and port == BASELINE_PORT:
        raise RuntimePrepError("baseline_port_protected", "refusing experimental binding on baseline port 8310")


def capture_volume_manifest(
    volume_name: str,
    image_ref: str,
    label: str,
    *,
    runner: Runner = default_runner,
    timeout_s: float = 180.0,
) -> dict[str, Any]:
    """Capture a validated Linux `ml1-fs-manifest` v2 from a Docker volume mounted strictly read-only."""
    cmd = [
        "docker", "run", "--rm", "--pull", "never", "--network", "none",
        "--read-only", "--tmpfs", "/tmp:rw,mode=1777",
        "--mount", f"type=volume,source={volume_name},target=/data,readonly,volume-nocopy",
        "--entrypoint", "python3", image_ref, "-c", _IN_CONTAINER_MANIFEST_SCRIPT, label,
    ]
    out = runner(cmd, timeout_s)
    if out.timed_out:
        raise RuntimePrepError("manifest_capture_timeout", f"read-only manifest capture timed out for {label}")
    if out.returncode != 0:
        raise RuntimePrepError("manifest_capture_failed", f"read-only manifest capture failed for {label}")
    try:
        raw = json.loads(out.stdout)
    except ValueError as exc:
        raise RuntimePrepError("manifest_json_invalid", f"invalid manifest JSON for {label}") from exc
    doc = mf.validate_manifest_document(raw)
    if doc["source_kind"] != "filesystem" or not doc["complete"]:
        raise RuntimePrepError("manifest_incomplete", f"captured manifest for {label} is incomplete")
    return doc


def export_volume_tar(
    volume_name: str,
    image_ref: str,
    out_tar_path: Path,
    *,
    disk_path: Path,
    max_bytes: int = MAX_EXPORT_BYTES,
) -> dict[str, Any]:
    """Stream POSIX PAX tar export from a read-only `volume-nocopy` mount atomically (no overwrite)."""
    free_before = check_storage_floor(disk_path)
    out_path = Path(os.path.abspath(out_tar_path.expanduser()))
    if os.path.lexists(out_path):
        raise RuntimePrepError("tar_output_exists", "refusing to overwrite existing archive")
    if not out_path.parent.is_dir():
        raise RuntimePrepError("tar_parent_missing", "archive output directory does not exist")

    cmd = [
        "docker", "run", "--rm", "--pull", "never", "--network", "none",
        "--read-only", "--tmpfs", "/tmp:rw,mode=1777",
        "--mount", f"type=volume,source={volume_name},target=/data,readonly,volume-nocopy",
        "--entrypoint", "tar", image_ref,
        "--format=posix", "--numeric-owner", "-cf", "-", "-C", "/data", ".",
    ]
    fd, tmp_name = tempfile.mkstemp(prefix=".ml1-t0-", dir=out_path.parent)
    tmp_path = Path(tmp_name)
    digest = hashlib.sha256()
    total_bytes = 0
    published = False
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            assert proc.stdout is not None
            try:
                while chunk := proc.stdout.read(STREAM_CHUNK_BYTES):
                    total_bytes += len(chunk)
                    if total_bytes > max_bytes:
                        proc.kill()
                        raise RuntimePrepError("tar_exceeds_max_bytes", "exported archive exceeded max_bytes limit")
                    handle.write(chunk)
                    digest.update(chunk)
            finally:
                try:
                    proc.communicate(timeout=60.0)
                except subprocess.TimeoutExpired as exc:
                    proc.kill()
                    proc.communicate()
                    raise RuntimePrepError("tar_export_timeout", "container tar export timed out") from exc
            if proc.returncode != 0:
                raise RuntimePrepError("tar_export_failed", f"container tar export exited {proc.returncode}")
            handle.flush()
            os.fsync(handle.fileno())
        os.link(tmp_path, out_path)
        published = True
    except OSError as exc:
        raise RuntimePrepError("tar_export_io_error", "archive export encountered an OS error") from exc
    finally:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
    if published:
        with contextlib.suppress(OSError):
            mf._fsync_dir(out_path.parent)

    free_after = round(shutil.disk_usage(disk_path).free / float(1024**3), 4)
    if free_after < HARD_FLOOR_GIB:
        raise RuntimePrepError("below_hard_floor_after_op", f"host free disk {free_after:.2f} GiB fell below {HARD_FLOOR_GIB:.2f} GiB floor")
    return {
        "archive_path_name": out_path.name,
        "archive_format": "pax",
        "archive_bytes": total_bytes,
        "archive_sha256": digest.hexdigest(),
        "free_disk_gib_before": free_before,
        "free_disk_gib_after": free_after,
        "below_hard_floor_after_op": False,
    }


def _stream_sha256(path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        while chunk := fh.read(STREAM_CHUNK_BYTES):
            h.update(chunk)
            total += len(chunk)
    return h.hexdigest(), total


def check_compose_config_in_memory(
    *,
    project_name: str,
    env_file: Path,
    compose_file: Path,
    override_file: Path,
    branch: pm.BranchSpec,
    baseline_volume_name: str = BASELINE_VOLUME,
    runner: Runner = default_runner,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run `docker compose config --format json` in memory and validate with Compose v5 CLI defaults."""
    refuse_baseline_mutation(project_name=branch.project_name, volume_name=branch.volume_name, port=branch.port)
    if project_name != branch.project_name:
        raise RuntimePrepError("project_name_mismatch", "project_name does not match branch.project_name")
    cmd = [
        "docker", "compose", "-p", project_name,
        "--env-file", str(env_file),
        "-f", str(compose_file),
        "-f", str(override_file),
        "config", "--format", "json",
    ]
    out = runner(cmd, 30.0)
    if out.timed_out:
        raise RuntimePrepError("compose_config_timeout", "docker compose config timed out")
    if out.returncode != 0:
        raise RuntimePrepError("compose_config_failed", "docker compose config failed")
    try:
        cfg = json.loads(out.stdout)
    except ValueError as exc:
        raise RuntimePrepError("compose_config_json_invalid", "invalid JSON from docker compose config") from exc
    res = cv.verify_branch_compose_config(
        cfg,
        branch,
        baseline_volume_name=baseline_volume_name,
        expect_read_only=False,
        compose_cli_json_defaults=True,
    )
    return cfg, res


def create_and_populate_clone_volume(
    *,
    tar_path: Path,
    expected_archive_sha256: str,
    volume_name: str,
    image_ref: str,
    expected_root_mode: str,
    expected_root_uid: int,
    expected_root_gid: int,
    disk_path: Path,
    runner: Runner = default_runner,
) -> dict[str, Any]:
    """Create a fresh named clone volume and extract `tar_path` via `volume-nocopy` without overwriting.

    Fail-closed volume absence verification: only an explicit Docker `volume_missing` (or
    `not_found` without `no such container`) confirms that `volume_name` does not exist.
    Timeouts, unreachable daemon, permission errors, malformed output, and unrecognized
    errors refuse creation before `docker volume create` is called.

    Residual concurrency limitation: Docker CLI does not offer an atomic label-gated
    create-if-absent operation across separate `volume inspect` and `volume create` calls;
    single-operator sequential execution is assumed, and an immediate post-create emptiness
    check plus subsequent full `M0` comparison guard against unexpected contents.
    """
    refuse_baseline_mutation(volume_name=volume_name)
    if not isinstance(volume_name, str) or not volume_name.strip():
        raise RuntimePrepError("volume_name_invalid", "volume_name must be a non-empty string")
    if not isinstance(expected_archive_sha256, str) or not pm.is_hex64(expected_archive_sha256):
        raise RuntimePrepError("archive_sha256_invalid", "expected_archive_sha256 must be lowercase 64-hex")
    if not isinstance(expected_root_mode, str) or not _MODE_OCTAL_RE.fullmatch(expected_root_mode):
        raise RuntimePrepError("root_mode_invalid", "expected_root_mode must be a 4-digit octal string")
    if isinstance(expected_root_uid, bool) or not isinstance(expected_root_uid, int) or expected_root_uid < 0:
        raise RuntimePrepError("root_uid_invalid", "expected_root_uid must be a non-negative integer")
    if isinstance(expected_root_gid, bool) or not isinstance(expected_root_gid, int) or expected_root_gid < 0:
        raise RuntimePrepError("root_gid_invalid", "expected_root_gid must be a non-negative integer")

    free_before = check_storage_floor(disk_path)
    actual_sha, actual_bytes = _stream_sha256(tar_path)
    if actual_sha != expected_archive_sha256:
        raise RuntimePrepError("archive_sha256_mismatch", "tar SHA-256 does not match expected golden T0")

    exists = runner(["docker", "volume", "inspect", "--format", "{{.Name}}", volume_name], 30.0)
    if exists.timed_out:
        raise RuntimePrepError("volume_inspect_timeout", f"volume inspection timed out for {volume_name}")
    if exists.returncode == 0:
        raise RuntimePrepError("clone_volume_exists", f"clone volume {volume_name} already exists")
    err_kind = dc.classify_docker_error(exists.stderr)
    confirmed_absent = (
        err_kind == "volume_missing"
        or (err_kind == "not_found" and "no such container" not in exists.stderr.lower())
    )
    if not confirmed_absent:
        raise RuntimePrepError(
            "volume_inspect_failed",
            f"cannot confirm absence of volume {volume_name} ({err_kind}); refusing creation",
        )

    created = runner(["docker", "volume", "create", volume_name], 30.0)
    if created.timed_out:
        raise RuntimePrepError("volume_create_timeout", f"volume create timed out for {volume_name}")
    if created.returncode != 0:
        raise RuntimePrepError("volume_create_failed", f"failed creating volume {volume_name}")

    # Confirm empty target before extraction (guards against concurrent volume creation).
    empty_check = runner([
        "docker", "run", "--rm", "--pull", "never", "--network", "none",
        "--read-only", "--mount", f"type=volume,source={volume_name},target=/dst,readonly,volume-nocopy",
        "--entrypoint", "python3", image_ref, "-c",
        "import os, sys; sys.exit(0 if os.listdir('/dst') == [] else 9)",
    ], 60.0)
    if empty_check.timed_out:
        raise RuntimePrepError("clone_empty_check_timeout", "empty-volume check timed out")
    if empty_check.returncode != 0:
        raise RuntimePrepError("clone_volume_not_empty", "newly created clone volume was not empty")

    # Stream tar into isolated clone with --numeric-owner and restore explicit root mode/uid/gid.
    mode_oct = int(expected_root_mode, 8)
    extract_cmd = [
        "docker", "run", "--rm", "-i", "--pull", "never", "--network", "none",
        "--mount", f"type=volume,source={volume_name},target=/dst,volume-nocopy",
        "--entrypoint", "/bin/sh", image_ref, "-c",
        f"set -eu; tar --numeric-owner -xpf - -C /dst; chown {int(expected_root_uid)}:{int(expected_root_gid)} /dst; chmod {mode_oct:04o} /dst",
    ]
    try:
        with tar_path.open("rb") as tfh:
            proc = subprocess.run(extract_cmd, stdin=tfh, capture_output=True, timeout=180.0, check=False)
    except subprocess.TimeoutExpired as exc:
        raise RuntimePrepError("clone_extract_timeout", "clone tar extract timed out") from exc
    except OSError as exc:
        raise RuntimePrepError("clone_extract_io_error", "clone tar extract encountered an OS error") from exc
    if proc.returncode != 0:
        raise RuntimePrepError("clone_extract_failed", f"clone tar extract exited {proc.returncode}")

    free_after = round(shutil.disk_usage(disk_path).free / float(1024**3), 4)
    if free_after < HARD_FLOOR_GIB:
        raise RuntimePrepError("below_hard_floor_after_op", f"host free disk {free_after:.2f} GiB fell below {HARD_FLOOR_GIB:.2f} GiB floor")
    return {
        "volume_name": volume_name,
        "archive_bytes": actual_bytes,
        "archive_sha256": actual_sha,
        "free_disk_gib_before": free_before,
        "free_disk_gib_after": free_after,
        "below_hard_floor_after_op": False,
        "volume_absence_confirmed_code": err_kind,
        "creation_isolation_note": (
            "docker volume inspect -> create is non-atomic outside sequential single-operator use; "
            "post-create emptiness check passed, and full M0 comparison is still required."
        ),
    }


def extract_noncache_scan_copy(
    *,
    tar_path: Path,
    expected_archive_sha256: str,
    out_dir: Path,
) -> dict[str, Any]:
    """Safely extract ONLY non-`cache/` regular files and dirs into a new 0700 host scan directory."""
    actual_sha, _ = _stream_sha256(tar_path)
    if actual_sha != expected_archive_sha256:
        raise RuntimePrepError("archive_sha256_mismatch", "archive digest mismatch before non-cache extract")

    target_dir = Path(os.path.abspath(out_dir.expanduser()))
    if os.path.lexists(target_dir):
        raise RuntimePrepError("scan_copy_exists", "refusing to overwrite existing scan copy directory")
    target_dir.mkdir(mode=0o700, parents=False)

    extracted_files = 0
    extracted_dirs = 0
    extracted_bytes = 0
    skipped_cache_entries = 0
    with tarfile.open(tar_path, mode="r:") as tf:
        for member in tf.getmembers():
            if member.type in (tarfile.XHDTYPE, tarfile.XGLTYPE):
                continue
            norm, err = ar._normalize_member_path(member.name)
            if err is not None:
                raise RuntimePrepError("unsafe_tar_member", f"refused unsafe tar member ({err})")
            if norm == "":
                continue
            assert norm is not None
            top = norm.split("/", 1)[0]
            if top == "cache":
                skipped_cache_entries += 1
                continue
            if top not in EXPECTED_TOP_LEVEL_ENTRIES:
                raise RuntimePrepError("unexpected_top_level_entry", f"unexpected top-level entry: {top}")
            if member.issym() or member.islnk():
                raise RuntimePrepError("unexpected_noncache_link", "refusing symlink/hardlink outside cache/")
            dest = target_dir / norm
            if target_dir not in dest.parents:
                raise RuntimePrepError("extract_escape", "normalized member escapes scan copy root")
            if member.isdir():
                dest.mkdir(mode=0o700, parents=True, exist_ok=True)
                extracted_dirs += 1
            elif member.isreg():
                dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                src_fh = tf.extractfile(member)
                if src_fh is None:
                    raise RuntimePrepError("extract_stream_missing", "could not read regular tar member")
                with src_fh:
                    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, "wb") as dst_fh:
                        while chunk := src_fh.read(STREAM_CHUNK_BYTES):
                            dst_fh.write(chunk)
                            extracted_bytes += len(chunk)
                        dst_fh.flush()
                        os.fsync(dst_fh.fileno())
                parsed_ns: int | None = None
                if "mtime" in member.pax_headers:
                    parsed = ar._parse_pax_mtime_ns(member.pax_headers["mtime"])
                    if parsed is not None:
                        parsed_ns = parsed[1]
                if parsed_ns is None:
                    parsed_ns = int(member.mtime) * 1_000_000_000
                os.utime(dest, ns=(parsed_ns, parsed_ns))
                extracted_files += 1
            else:
                raise RuntimePrepError("unsupported_tar_member", "refusing special device/fifo/socket tar member")
    return {
        "extracted_files": extracted_files,
        "extracted_dirs": extracted_dirs,
        "extracted_bytes": extracted_bytes,
        "skipped_cache_entries": skipped_cache_entries,
    }


def _load_registry_markers(registry_path: Path) -> list[tuple[str, str, bytes]]:
    added = str(CANARIES_DIR) not in sys.path
    if added:
        sys.path.insert(0, str(CANARIES_DIR))
    try:
        import registry as reg
        doc = reg.load_registry(registry_path)
        reg.verify_registry(doc)
        return [(str(r["canary_id"]), str(r["kind"]), str(r["marker"]).encode("utf-8")) for r in doc["records"]]
    finally:
        if added and str(CANARIES_DIR) in sys.path:
            sys.path.remove(str(CANARIES_DIR))


def audit_cache_in_tar(
    *,
    tar_path: Path,
    m0_manifest: dict[str, Any],
    registry_path: Path,
) -> dict[str, Any]:
    """Stream-audit ALL `cache/` files and symlinks inside `tar_path` without extracting `cache/` to host."""
    markers = _load_registry_markers(registry_path)
    max_len = max((len(mb) for _, _, mb in markers), default=1)
    overlap_len = max(0, max_len - 1)

    m0_cache_files = {
        e["path"]: e for e in m0_manifest["entries"] if e["path"].startswith("cache/") and e["type"] == "file"
    }
    m0_cache_links = {
        e["path"]: e for e in m0_manifest["entries"] if e["path"].startswith("cache/") and e["type"] == "symlink"
    }

    seen_files: set[str] = set()
    seen_links: set[str] = set()
    hash_mismatches = 0
    link_mismatches = 0
    escaping_links = 0
    total_bytes = 0
    hits_by_kind: dict[str, int] = {"target": 0, "retained": 0, "negative_control": 0}

    with tarfile.open(tar_path, mode="r:") as tf:
        for member in tf.getmembers():
            if member.type in (tarfile.XHDTYPE, tarfile.XGLTYPE):
                continue
            norm, err = ar._normalize_member_path(member.name)
            if err is not None or not norm or not norm.startswith("cache/"):
                continue
            if member.issym():
                seen_links.add(norm)
                tgt = member.linkname
                if tgt.startswith("/") or "\\" in tgt:
                    escaping_links += 1
                else:
                    joined = posixpath.normpath(posixpath.join(posixpath.dirname(norm), tgt))
                    if not (joined == "cache" or joined.startswith("cache/")):
                        escaping_links += 1
                expected = m0_cache_links.get(norm)
                if expected is None or expected["link_target"] != tgt:
                    link_mismatches += 1
            elif member.isreg():
                seen_files.add(norm)
                src_fh = tf.extractfile(member)
                if src_fh is None:
                    hash_mismatches += 1
                    continue
                h = hashlib.sha256()
                tail = b""
                fbytes = 0
                with src_fh:
                    while chunk := src_fh.read(STREAM_CHUNK_BYTES):
                        h.update(chunk)
                        fbytes += len(chunk)
                        buf = tail + chunk
                        for _cid, kind, mb in markers:
                            cnt = buf.count(mb)
                            if cnt:
                                hits_by_kind[kind] = hits_by_kind.get(kind, 0) + cnt
                        tail = buf[-overlap_len:] if overlap_len > 0 else b""
                total_bytes += fbytes
                expected = m0_cache_files.get(norm)
                if expected is None or expected["sha256"] != h.hexdigest() or expected["size"] != fbytes:
                    hash_mismatches += 1

    missing_files = sorted(set(m0_cache_files) - seen_files)
    extra_files = sorted(seen_files - set(m0_cache_files))
    missing_links = sorted(set(m0_cache_links) - seen_links)
    extra_links = sorted(seen_links - set(m0_cache_links))
    clean = (
        hash_mismatches == 0
        and link_mismatches == 0
        and escaping_links == 0
        and not missing_files
        and not extra_files
        and not missing_links
        and not extra_links
        and sum(hits_by_kind.values()) == 0
    )
    return {
        "status": "clean_and_hash_verified" if clean else "mismatch_or_hit_detected",
        "cache_files_audited": len(seen_files),
        "cache_bytes_audited": total_bytes,
        "cache_symlinks_audited": len(seen_links),
        "sha256_mismatches": hash_mismatches,
        "symlink_target_mismatches": link_mismatches,
        "escaping_symlinks": escaping_links,
        "missing_files_count": len(missing_files),
        "extra_files_count": len(extra_files),
        "missing_links_count": len(missing_links),
        "extra_links_count": len(extra_links),
        "raw_hits_by_kind": hits_by_kind,
        "negative_control_clean": hits_by_kind.get("negative_control", 0) == 0,
    }
