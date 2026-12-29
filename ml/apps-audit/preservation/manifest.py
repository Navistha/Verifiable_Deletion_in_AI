"""Deterministic filesystem inventory and versioned manifest generation (ML1 P05F1).

Python 3.11 standard library only. Reuses tested local primitives from
scanners/snapshot_io.py and deployments/deploycheck.py without duplicating them.

Manifest format: `ml1-fs-manifest`, schema_version 2 (internal utility format;
NOT shared Contract 5 or Contract 6). Schema v2 adds a separate mandatory
`root_metadata` object (and `root_metadata_sha256`) for filesystem manifests so
volume/directory root permissions and numeric ownership are tracked independently
of interior archive entries (`entries_sha256`). Archive manifests carry
`root_metadata: null` because `create_archive` archives interior members only.

Separates:
- Mandatory interior archive-preservable fields (relative path, type, size, streamed
  SHA-256, POSIX permission mode, numeric uid/gid where supported, raw symlink target,
  mtime_s, mtime_ns, and mtime_precision), hashed into `entries_sha256`.
- Separate filesystem `root_metadata` (root mode, numeric uid/gid, root mtime_s,
  mtime_ns, mtime_precision, and informational `fs_info`), with mandatory fields
  hashed into `root_metadata_sha256`.
- Informational filesystem-dependent metadata (`fs_info`: inode, atime_ns, ctime_ns,
  dir_size, nlink), which never determines mandatory equality.

Never follows symlinks (lstat + O_NOFOLLOW). Detects unreadable entries, special
unsupported filesystem types, incomplete reads, and mid-inventory modifications.
Never silently reports incomplete evidence as complete.
"""
from __future__ import annotations

import contextlib
import dataclasses
import datetime
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
APPS_AUDIT_DIR = HERE.parent
SCANNERS_DIR = APPS_AUDIT_DIR / "scanners"
DEPLOYMENTS_DIR = APPS_AUDIT_DIR / "deployments"

MANIFEST_FORMAT = "ml1-fs-manifest"
SCHEMA_VERSION = 2
MANIFEST_MODE_OPERATIONAL = "operational"
MANIFEST_MODE_SANITIZED = "sanitized_report"
DEFAULT_CHUNK_BYTES = 64 * 1024
MAX_MANIFEST_BYTES = 64 * 1024 * 1024

_MODE_RE = re.compile(r"^[0-7]{4}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_REDACTED_TOKEN_RE = re.compile(r"^sha256:[0-9a-f]{16}$")
_REQUIRED_TOP_KEYS = (
    "format",
    "schema_version",
    "manifest_mode",
    "paths_redacted",
    "restorable",
    "source_kind",
    "source_label",
    "archive_format",
    "ownership_supported",
    "mtime_precision",
    "created_at",
    "complete",
    "root_metadata",
    "root_metadata_sha256",
    "entries_sha256",
    "summary",
    "issues",
    "entries",
)
_REQUIRED_ROOT_KEYS = (
    "mode",
    "uid",
    "gid",
    "mtime_s",
    "mtime_ns",
    "mtime_precision",
    "fs_info",
)
_REQUIRED_SUMMARY_KEYS = (
    "files",
    "dirs",
    "symlinks",
    "total_file_bytes",
    "unsupported",
    "unreadable",
    "changed_during_inventory",
    "issue_count",
)
_REQUIRED_ENTRY_KEYS = (
    "path",
    "type",
    "size",
    "sha256",
    "mode",
    "uid",
    "gid",
    "link_target",
    "mtime_s",
    "mtime_ns",
    "mtime_precision",
    "fs_info",
)
_REQUIRED_FS_INFO_KEYS = ("ino", "atime_ns", "ctime_ns", "dir_size", "nlink")
_FS_ISSUE_KEYS = frozenset({"code", "kind", "path_ref", "error"})
_ARCHIVE_ISSUE_KEYS = frozenset({"code", "category", "path_ref", "detail"})

EXIT_OK = 0
EXIT_DIFF_OR_INVALID = 1
EXIT_REFUSED = 2
EXIT_INCOMPLETE = 3
EXIT_PRECISION_OR_UNSUPPORTED = 4


class PreservationError(Exception):
    """Sanitized refusal or operational failure with an explicit exit code."""

    def __init__(self, code: str, message: str, exit_code: int = EXIT_REFUSED) -> None:
        super().__init__(message)
        self.code = code
        self.exit_code = exit_code


@contextlib.contextmanager
def _temp_sys_path(directory: Path) -> Iterator[None]:
    entry = str(directory)
    inserted = False
    if entry not in sys.path:
        sys.path.insert(0, entry)
        inserted = True
    try:
        yield
    finally:
        if inserted and entry in sys.path:
            sys.path.remove(entry)


def import_snapshot_io() -> Any:
    with _temp_sys_path(SCANNERS_DIR):
        import snapshot_io
    return snapshot_io


def import_deploycheck() -> Any:
    with _temp_sys_path(DEPLOYMENTS_DIR):
        import deploycheck
    return deploycheck


def utc_now() -> str:
    return (
        datetime.datetime.now(datetime.timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def paths_overlap(a: Path, b: Path) -> bool:
    """Return True if path a and path b are equal or nested inside one another."""
    return a == b or a in b.parents or b in a.parents


def resolve_path_lexical(path: Path) -> Path:
    """Resolve the deepest existing ancestor without dereferencing a final symlink."""
    raw = Path(os.path.abspath(path.expanduser()))
    missing_parts: list[str] = []
    cur = raw
    while not os.path.lexists(cur) and cur != cur.parent:
        missing_parts.append(cur.name)
        cur = cur.parent
    if not missing_parts and os.path.lexists(cur) and stat.S_ISLNK(os.lstat(cur).st_mode):
        base = cur.parent.resolve() / cur.name
    else:
        base = cur.resolve()
    for part in reversed(missing_parts):
        base = base / part
    return base


def _is_non_neg_int(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, int) and val >= 0


def _collect_overlaps(
    forbidden_overlap: Path | None,
    forbidden_overlaps: Sequence[Path],
) -> list[Path]:
    items: list[Path] = []
    if forbidden_overlap is not None:
        items.append(resolve_path_lexical(forbidden_overlap))
    for p in forbidden_overlaps:
        items.append(resolve_path_lexical(p))
    return items


def path_ref(rel_path: str, *, redact: bool) -> str:
    """Return a SHA-256 display token when redacting, or the relative POSIX path."""
    if not redact:
        return rel_path
    sio = import_snapshot_io()
    return f"sha256:{sio.short_sha256(rel_path)}"


def _reject_constant(token: str) -> None:
    raise ValueError(f"non-finite JSON constant: {token}")


def validate_chunk_size(chunk_size: int) -> int:
    if isinstance(chunk_size, bool) or not isinstance(chunk_size, int) or chunk_size <= 0:
        raise PreservationError("invalid_chunk_size", "chunk_size must be a positive integer", EXIT_REFUSED)
    return chunk_size


def _fsync_dir(directory: Path) -> None:
    if not hasattr(os, "O_DIRECTORY"):
        return
    dfd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def atomic_write_exclusive(path: Path, payload: bytes, *, mode: int = 0o600) -> tuple[bool, str | None]:
    """Write payload to a new file atomically without overwriting any existing entry.

    Returns (dir_fsync_ok, dir_fsync_errno). Raises PreservationError if the target
    already exists or writing/linking fails before publication (leaving no temp file).
    """
    raw = Path(os.path.abspath(path.expanduser()))
    parent = raw.parent
    if not parent.exists() or not parent.is_dir():
        raise PreservationError("output_parent_missing", "output parent directory does not exist", EXIT_REFUSED)
    if os.path.lexists(raw):
        raise PreservationError("output_exists", "refusing to overwrite existing output file", EXIT_REFUSED)

    fd, tmp_name = tempfile.mkstemp(prefix=".ml1-tmp-", dir=parent)
    tmp_path = Path(tmp_name)
    published = False
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), mode)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(tmp_path, raw)
        published = True
    except FileExistsError:
        raise PreservationError("output_exists", "refusing to overwrite existing output file", EXIT_REFUSED) from None
    except OSError as exc:
        sio = import_snapshot_io()
        raise PreservationError(
            "output_write_failed",
            f"failed to save output file ({sio.errno_code(exc)})",
            EXIT_INCOMPLETE,
        ) from None
    finally:
        with contextlib.suppress(OSError):
            tmp_path.unlink()

    if published:
        try:
            _fsync_dir(parent)
        except OSError as exc:
            sio = import_snapshot_io()
            return False, sio.errno_code(exc)
    return True, None


def validate_source_dir(root: Path, *, allow_repo_shared: bool = True) -> Path:
    """Validate an offline source directory without modifying or dereferencing it."""
    sio = import_snapshot_io()
    dc = import_deploycheck()
    raw = Path(os.path.abspath(root.expanduser()))
    try:
        info = os.lstat(raw)
    except FileNotFoundError:
        raise PreservationError("source_missing", "source directory does not exist", EXIT_INCOMPLETE) from None
    except OSError as exc:
        raise PreservationError("source_unreadable", f"cannot inspect source directory ({sio.errno_code(exc)})", EXIT_INCOMPLETE) from None
    if stat.S_ISLNK(info.st_mode):
        raise PreservationError("source_symlink_refused", "source directory must not be a symlink", EXIT_REFUSED)
    if not stat.S_ISDIR(info.st_mode):
        raise PreservationError("source_not_dir", "source path is not a directory", EXIT_REFUSED)

    resolved = raw.resolve()
    home = Path.home().resolve()
    if resolved == Path(resolved.anchor) or resolved == home:
        raise PreservationError("source_too_broad", "refusing filesystem root or home directory", EXIT_REFUSED)

    repo_root = dc.find_repo_root(resolved)
    if repo_root is not None:
        rroot = repo_root.resolve()
        if resolved == rroot:
            raise PreservationError("source_repo_root_refused", "refusing repository root", EXIT_REFUSED)
        if rroot in resolved.parents:
            shared = rroot / "shared"
            if not allow_repo_shared or (resolved == shared) or (shared not in resolved.parents):
                raise PreservationError(
                    "source_tracked_repo_refused",
                    "refusing tracked repository directory; use an isolated synthetic temp directory",
                    EXIT_REFUSED,
                )
    return resolved


def validate_output_file_location(
    out_path: Path,
    *,
    forbidden_overlap: Path | None = None,
    forbidden_overlaps: Sequence[Path] = (),
) -> Path:
    """Refuse outputs that overwrite existing files, sit inside tracked repo paths, or overlap forbidden roots."""
    dc = import_deploycheck()
    raw = Path(os.path.abspath(out_path.expanduser()))
    if os.path.lexists(raw):
        raise PreservationError("output_exists", "refusing to overwrite existing output path", EXIT_REFUSED)
    if not raw.parent.exists() or not raw.parent.is_dir():
        raise PreservationError("output_parent_missing", "output parent directory does not exist", EXIT_REFUSED)
    resolved_parent = raw.parent.resolve()
    resolved = resolved_parent / raw.name
    for forbidden in _collect_overlaps(forbidden_overlap, forbidden_overlaps):
        if paths_overlap(resolved, forbidden):
            raise PreservationError("output_overlaps_source", "output path must not overlap a protected input or output path", EXIT_REFUSED)
    repo_root = dc.find_repo_root(resolved_parent)
    if repo_root is not None:
        rroot = repo_root.resolve()
        if resolved_parent == rroot or rroot in resolved_parent.parents:
            shared = rroot / "shared"
            if resolved_parent != shared and shared not in resolved_parent.parents:
                raise PreservationError(
                    "output_tracked_repo_refused",
                    "refusing to write output inside a tracked repository directory",
                    EXIT_REFUSED,
                )
    return resolved


def _mandatory_projection(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Extract only mandatory fields for deterministic hashing across machines/inodes."""
    projected: list[dict[str, Any]] = []
    for e in sorted(entries, key=lambda item: item["path"]):
        projected.append({
            "path": e["path"],
            "type": e["type"],
            "size": e["size"],
            "sha256": e["sha256"],
            "mode": e["mode"],
            "uid": e["uid"],
            "gid": e["gid"],
            "link_target": e["link_target"],
            "mtime_s": e["mtime_s"],
            "mtime_ns": e["mtime_ns"],
            "mtime_precision": e["mtime_precision"],
        })
    return projected


def compute_entries_sha256(entries: list[dict[str, Any]]) -> str:
    canonical = json.dumps(
        _mandatory_projection(entries),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def compute_root_metadata_sha256(root_metadata: Mapping[str, Any]) -> str:
    """Hash root mode, numeric uid/gid, and timestamps (excluding informational fs_info)."""
    projected = {
        "mode": root_metadata["mode"],
        "uid": root_metadata["uid"],
        "gid": root_metadata["gid"],
        "mtime_s": root_metadata["mtime_s"],
        "mtime_ns": root_metadata["mtime_ns"],
        "mtime_precision": root_metadata["mtime_precision"],
    }
    canonical = json.dumps(
        projected,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _stream_hash_regular(path: Path, expected_before: os.stat_result, chunk_size: int) -> tuple[str, int, bool, str | None]:
    """Stream-hash a regular file via O_NOFOLLOW, checking fstat before and after reading.

    Returns (sha256_hex, bytes_read, changed_during_read, error_code).
    """
    sio = import_snapshot_io()
    try:
        fd = sio.open_regular_nofollow(path)
    except OSError as exc:
        return "", 0, False, sio.errno_code(exc)

    digest = hashlib.sha256()
    total = 0
    changed = False
    try:
        with os.fdopen(fd, "rb") as handle:
            st_open = os.fstat(handle.fileno())
            if (
                st_open.st_ino != expected_before.st_ino
                or st_open.st_size != expected_before.st_size
                or st_open.st_mtime_ns != expected_before.st_mtime_ns
                or stat.S_IMODE(st_open.st_mode) != stat.S_IMODE(expected_before.st_mode)
            ):
                changed = True
            while True:
                chunk = handle.read(chunk_size)
                if not chunk:
                    break
                digest.update(chunk)
                total += len(chunk)
            st_after = os.fstat(handle.fileno())
            if (
                st_after.st_ino != st_open.st_ino
                or st_after.st_size != st_open.st_size
                or st_after.st_mtime_ns != st_open.st_mtime_ns
                or stat.S_IMODE(st_after.st_mode) != stat.S_IMODE(st_open.st_mode)
                or total != st_open.st_size
            ):
                changed = True
    except OSError as exc:
        return "", total, changed, sio.errno_code(exc)
    return digest.hexdigest(), total, changed, None


def _snapshot_tree_fingerprints(root: Path) -> tuple[dict[str, tuple[Any, ...]], list[str]]:
    """Lightweight second-pass lstat walk to detect tree changes during inventory."""
    fps: dict[str, tuple[Any, ...]] = {}
    errors: list[str] = []

    def on_err(exc: OSError) -> None:
        sio = import_snapshot_io()
        errors.append(sio.errno_code(exc))

    for directory, dirnames, filenames in os.walk(root, onerror=on_err, followlinks=False):
        dirnames.sort()
        rel_dir = Path(directory).relative_to(root)
        kept: list[str] = []
        for dirname in dirnames:
            full = Path(directory, dirname)
            rel_posix = (rel_dir / dirname).as_posix()
            try:
                info = os.lstat(full)
            except OSError as exc:
                sio = import_snapshot_io()
                errors.append(sio.errno_code(exc))
                continue
            if stat.S_ISLNK(info.st_mode):
                try:
                    tgt = os.readlink(full)
                except OSError:
                    tgt = None
                fps[rel_posix] = ("symlink", info.st_ino, stat.S_IMODE(info.st_mode), info.st_mtime_ns, tgt)
                continue
            if stat.S_ISDIR(info.st_mode):
                fps[rel_posix] = ("dir", info.st_ino, stat.S_IMODE(info.st_mode), info.st_mtime_ns)
                kept.append(dirname)
            else:
                fps[rel_posix] = ("other", info.st_ino, stat.S_IMODE(info.st_mode))
        dirnames[:] = kept

        for filename in sorted(filenames):
            full = Path(directory, filename)
            rel_posix = (rel_dir / filename).as_posix()
            try:
                info = os.lstat(full)
            except OSError as exc:
                sio = import_snapshot_io()
                errors.append(sio.errno_code(exc))
                continue
            if stat.S_ISLNK(info.st_mode):
                try:
                    tgt = os.readlink(full)
                except OSError:
                    tgt = None
                fps[rel_posix] = ("symlink", info.st_ino, stat.S_IMODE(info.st_mode), info.st_mtime_ns, tgt)
            elif stat.S_ISREG(info.st_mode):
                fps[rel_posix] = ("file", info.st_ino, info.st_size, stat.S_IMODE(info.st_mode), info.st_mtime_ns, info.st_ctime_ns)
            else:
                fps[rel_posix] = ("other", info.st_ino, stat.S_IMODE(info.st_mode))
    return fps, errors


def _build_entry_fs_info(info: os.stat_result, entry_type: str) -> dict[str, Any]:
    return {
        "ino": int(info.st_ino),
        "atime_ns": int(info.st_atime_ns),
        "ctime_ns": int(info.st_ctime_ns),
        "dir_size": int(info.st_size) if entry_type == "dir" else None,
        "nlink": int(info.st_nlink),
    }


def _stat_uid_gid(info: os.stat_result) -> tuple[int | None, int | None, bool]:
    uid = getattr(info, "st_uid", None)
    gid = getattr(info, "st_gid", None)
    ok = isinstance(uid, int) and isinstance(gid, int)
    return (int(uid) if ok else None, int(gid) if ok else None, ok)


def _kind_name(mode: int) -> str:
    if stat.S_ISFIFO(mode):
        return "fifo"
    if stat.S_ISSOCK(mode):
        return "socket"
    if stat.S_ISBLK(mode):
        return "block_device"
    if stat.S_ISCHR(mode):
        return "char_device"
    return "special"


@dataclasses.dataclass(frozen=True)
class InventoryIssue:
    code: str
    kind: str  # "unreadable", "changed_during_inventory", "unsupported_type", "incomplete_read"
    path: str
    error: str

    def to_dict(self, *, redact_paths: bool) -> dict[str, str]:
        return {
            "code": self.code,
            "kind": self.kind,
            "path_ref": path_ref(self.path, redact=redact_paths),
            "error": self.error,
        }


def build_manifest(
    root: Path,
    *,
    label: str = "synthetic",
    chunk_size: int = DEFAULT_CHUNK_BYTES,
    redact_paths: bool = False,
    allow_repo_shared: bool = True,
    _post_read_hook: Any = None,
) -> dict[str, Any]:
    """Build a deterministic `ml1-fs-manifest` v1 from a filesystem directory tree.

    Never modifies the source directory and never follows symlinks.
    `_post_read_hook` exists solely for deterministic synthetic concurrency tests.
    """
    validate_chunk_size(chunk_size)
    sio = import_snapshot_io()
    resolved_root = validate_source_dir(root, allow_repo_shared=allow_repo_shared)

    entries: list[dict[str, Any]] = []
    issues: list[InventoryIssue] = []
    before_fps: dict[str, tuple[Any, ...]] = {}
    try:
        root_info_before = os.lstat(resolved_root)
    except OSError as exc:
        raise PreservationError("source_unreadable", f"cannot inspect source directory ({sio.errno_code(exc)})", EXIT_INCOMPLETE) from None
    root_uid, root_gid, root_has_own = _stat_uid_gid(root_info_before)
    root_metadata: dict[str, Any] = {
        "mode": f"{stat.S_IMODE(root_info_before.st_mode):04o}",
        "uid": root_uid,
        "gid": root_gid,
        "mtime_s": int(root_info_before.st_mtime_ns // 1_000_000_000),
        "mtime_ns": int(root_info_before.st_mtime_ns),
        "mtime_precision": "ns",
        "fs_info": _build_entry_fs_info(root_info_before, "dir"),
    }
    root_fp_before = (
        root_info_before.st_ino,
        stat.S_IMODE(root_info_before.st_mode),
        root_uid,
        root_gid,
        root_info_before.st_mtime_ns,
    )
    ownership_supported = root_has_own
    file_bytes = 0
    files_count = 0
    dirs_count = 0
    symlinks_count = 0
    unsupported_count = 0
    unreadable_count = 0
    changed_count = 0

    def on_walk_error(exc: OSError) -> None:
        nonlocal unreadable_count
        rel = os.path.relpath(exc.filename, resolved_root) if exc.filename else "."
        rel_posix = "." if rel == "." else Path(rel).as_posix()
        unreadable_count += 1
        issues.append(InventoryIssue("dir_unreadable", "unreadable", rel_posix, sio.errno_code(exc)))

    for directory, dirnames, filenames in os.walk(resolved_root, onerror=on_walk_error, followlinks=False):
        dirnames.sort()
        rel_dir = Path(directory).relative_to(resolved_root)
        kept_dirs: list[str] = []

        for dirname in dirnames:
            full_dir = Path(directory, dirname)
            rel_posix = (rel_dir / dirname).as_posix()
            try:
                info = os.lstat(full_dir)
            except OSError as exc:
                unreadable_count += 1
                issues.append(InventoryIssue("entry_unreadable", "unreadable", rel_posix, sio.errno_code(exc)))
                continue

            if stat.S_ISLNK(info.st_mode):
                try:
                    target = os.readlink(full_dir)
                except OSError as exc:
                    unreadable_count += 1
                    issues.append(InventoryIssue("symlink_unreadable", "unreadable", rel_posix, sio.errno_code(exc)))
                    continue
                uid, gid, has_own = _stat_uid_gid(info)
                ownership_supported = ownership_supported and has_own
                symlinks_count += 1
                before_fps[rel_posix] = ("symlink", info.st_ino, stat.S_IMODE(info.st_mode), info.st_mtime_ns, target)
                entries.append({
                    "path": path_ref(rel_posix, redact=redact_paths),
                    "type": "symlink",
                    "size": None,
                    "sha256": None,
                    "mode": f"{stat.S_IMODE(info.st_mode):04o}",
                    "uid": uid,
                    "gid": gid,
                    "link_target": path_ref(target, redact=redact_paths),
                    "mtime_s": int(info.st_mtime_ns // 1_000_000_000),
                    "mtime_ns": int(info.st_mtime_ns),
                    "mtime_precision": "ns",
                    "fs_info": _build_entry_fs_info(info, "symlink"),
                })
                continue

            if not stat.S_ISDIR(info.st_mode):
                unsupported_count += 1
                before_fps[rel_posix] = ("other", info.st_ino, stat.S_IMODE(info.st_mode))
                issues.append(InventoryIssue("unsupported_entry_type", "unsupported_type", rel_posix, _kind_name(info.st_mode)))
                continue

            uid, gid, has_own = _stat_uid_gid(info)
            ownership_supported = ownership_supported and has_own
            dirs_count += 1
            before_fps[rel_posix] = ("dir", info.st_ino, stat.S_IMODE(info.st_mode), info.st_mtime_ns)
            entries.append({
                "path": path_ref(rel_posix, redact=redact_paths),
                "type": "dir",
                "size": None,
                "sha256": None,
                "mode": f"{stat.S_IMODE(info.st_mode):04o}",
                "uid": uid,
                "gid": gid,
                "link_target": None,
                "mtime_s": int(info.st_mtime_ns // 1_000_000_000),
                "mtime_ns": int(info.st_mtime_ns),
                "mtime_precision": "ns",
                "fs_info": _build_entry_fs_info(info, "dir"),
            })
            kept_dirs.append(dirname)
        dirnames[:] = kept_dirs

        for filename in sorted(filenames):
            full_file = Path(directory, filename)
            rel_posix = (rel_dir / filename).as_posix()
            try:
                info = os.lstat(full_file)
            except OSError as exc:
                unreadable_count += 1
                issues.append(InventoryIssue("entry_unreadable", "unreadable", rel_posix, sio.errno_code(exc)))
                continue

            if stat.S_ISLNK(info.st_mode):
                try:
                    target = os.readlink(full_file)
                except OSError as exc:
                    unreadable_count += 1
                    issues.append(InventoryIssue("symlink_unreadable", "unreadable", rel_posix, sio.errno_code(exc)))
                    continue
                uid, gid, has_own = _stat_uid_gid(info)
                ownership_supported = ownership_supported and has_own
                symlinks_count += 1
                before_fps[rel_posix] = ("symlink", info.st_ino, stat.S_IMODE(info.st_mode), info.st_mtime_ns, target)
                entries.append({
                    "path": path_ref(rel_posix, redact=redact_paths),
                    "type": "symlink",
                    "size": None,
                    "sha256": None,
                    "mode": f"{stat.S_IMODE(info.st_mode):04o}",
                    "uid": uid,
                    "gid": gid,
                    "link_target": path_ref(target, redact=redact_paths),
                    "mtime_s": int(info.st_mtime_ns // 1_000_000_000),
                    "mtime_ns": int(info.st_mtime_ns),
                    "mtime_precision": "ns",
                    "fs_info": _build_entry_fs_info(info, "symlink"),
                })
                continue

            if not stat.S_ISREG(info.st_mode):
                unsupported_count += 1
                before_fps[rel_posix] = ("other", info.st_ino, stat.S_IMODE(info.st_mode))
                issues.append(InventoryIssue("unsupported_entry_type", "unsupported_type", rel_posix, _kind_name(info.st_mode)))
                continue

            sha, read_bytes, changed, err = _stream_hash_regular(full_file, info, chunk_size)
            if err is not None:
                unreadable_count += 1
                issues.append(InventoryIssue("file_unreadable", "unreadable", rel_posix, err))
                continue
            if changed:
                changed_count += 1
                issues.append(InventoryIssue("file_changed_during_read", "changed_during_inventory", rel_posix, "fstat_mismatch"))
            uid, gid, has_own = _stat_uid_gid(info)
            ownership_supported = ownership_supported and has_own
            files_count += 1
            file_bytes += read_bytes
            before_fps[rel_posix] = ("file", info.st_ino, info.st_size, stat.S_IMODE(info.st_mode), info.st_mtime_ns, info.st_ctime_ns)
            entries.append({
                "path": path_ref(rel_posix, redact=redact_paths),
                "type": "file",
                "size": int(read_bytes),
                "sha256": sha,
                "mode": f"{stat.S_IMODE(info.st_mode):04o}",
                "uid": uid,
                "gid": gid,
                "link_target": None,
                "mtime_s": int(info.st_mtime_ns // 1_000_000_000),
                "mtime_ns": int(info.st_mtime_ns),
                "mtime_precision": "ns",
                "fs_info": _build_entry_fs_info(info, "file"),
            })

    if _post_read_hook is not None:
        _post_read_hook(resolved_root)

    try:
        root_info_after = os.lstat(resolved_root)
    except OSError as exc:
        unreadable_count += 1
        issues.append(InventoryIssue("root_recheck_unreadable", "unreadable", ".", sio.errno_code(exc)))
    else:
        after_uid, after_gid, _ = _stat_uid_gid(root_info_after)
        root_fp_after = (
            root_info_after.st_ino,
            stat.S_IMODE(root_info_after.st_mode),
            after_uid,
            after_gid,
            root_info_after.st_mtime_ns,
        )
        if root_fp_after != root_fp_before:
            changed_count += 1
            issues.append(InventoryIssue("root_changed_during_inventory", "changed_during_inventory", ".", "root_metadata_changed"))

    after_fps, after_errors = _snapshot_tree_fingerprints(resolved_root)
    if after_errors:
        for err in sorted(after_errors):
            unreadable_count += 1
            issues.append(InventoryIssue("recheck_unreadable", "unreadable", ".", err))
    if after_fps != before_fps:
        all_paths = sorted(set(before_fps) | set(after_fps))
        for p_key in all_paths:
            if before_fps.get(p_key) != after_fps.get(p_key):
                changed_count += 1
                issues.append(InventoryIssue("tree_changed_during_inventory", "changed_during_inventory", p_key, "fingerprint_changed"))

    entries.sort(key=lambda item: item["path"])
    complete = (unreadable_count == 0 and unsupported_count == 0 and changed_count == 0 and len(issues) == 0)
    manifest_mode = MANIFEST_MODE_SANITIZED if redact_paths else MANIFEST_MODE_OPERATIONAL
    return {
        "format": MANIFEST_FORMAT,
        "schema_version": SCHEMA_VERSION,
        "manifest_mode": manifest_mode,
        "paths_redacted": bool(redact_paths),
        "restorable": bool((not redact_paths) and complete),
        "source_kind": "filesystem",
        "source_label": str(label),
        "archive_format": None,
        "ownership_supported": ownership_supported,
        "mtime_precision": "ns",
        "created_at": utc_now(),
        "complete": complete,
        "root_metadata": root_metadata,
        "root_metadata_sha256": compute_root_metadata_sha256(root_metadata) if complete else None,
        "entries_sha256": compute_entries_sha256(entries) if complete else None,
        "summary": {
            "files": files_count,
            "dirs": dirs_count,
            "symlinks": symlinks_count,
            "total_file_bytes": file_bytes,
            "unsupported": unsupported_count,
            "unreadable": unreadable_count,
            "changed_during_inventory": changed_count,
            "issue_count": len(issues),
        },
        "issues": [issue.to_dict(redact_paths=redact_paths) for issue in issues],
        "entries": entries,
    }


def _fail_invalid(message: str, code: str = "manifest_invalid") -> None:
    raise PreservationError(code, message, EXIT_DIFF_OR_INVALID)


def _validate_entry_path(rel: Any, *, redacted: bool) -> str:
    if not isinstance(rel, str) or not rel or "\x00" in rel:
        _fail_invalid("manifest entry has invalid relative path")
    if redacted:
        if not _REDACTED_TOKEN_RE.match(rel):
            _fail_invalid("sanitized_report entry path must be a redacted sha256 token")
        return rel
    if rel.startswith("/") or rel.endswith("/") or "\\" in rel:
        _fail_invalid("manifest entry has invalid relative path")
    if any(part in ("", ".", "..") for part in rel.split("/")):
        _fail_invalid("manifest entry has invalid relative path")
    return rel


def validate_manifest_document(document: Any) -> dict[str, Any]:
    """Validate structural and semantic integrity of an `ml1-fs-manifest` v1 JSON object."""
    if not isinstance(document, dict):
        _fail_invalid("manifest must be a JSON object")
    if document.get("format") != MANIFEST_FORMAT:
        raise PreservationError("manifest_schema_unsupported", "unsupported manifest format", EXIT_REFUSED)
    sv = document.get("schema_version")
    if isinstance(sv, bool) or not isinstance(sv, int) or sv != SCHEMA_VERSION:
        raise PreservationError("manifest_schema_unsupported", "unsupported manifest schema_version", EXIT_REFUSED)

    for key in _REQUIRED_TOP_KEYS:
        if key not in document:
            _fail_invalid(f"manifest missing required field: {key}")

    manifest_mode = document["manifest_mode"]
    if manifest_mode not in (MANIFEST_MODE_OPERATIONAL, MANIFEST_MODE_SANITIZED):
        _fail_invalid("manifest_mode must be 'operational' or 'sanitized_report'")
    paths_redacted = document["paths_redacted"]
    restorable = document["restorable"]
    complete = document["complete"]
    ownership_supported = document["ownership_supported"]
    for bname, bval in (
        ("paths_redacted", paths_redacted),
        ("restorable", restorable),
        ("complete", complete),
        ("ownership_supported", ownership_supported),
    ):
        if not isinstance(bval, bool):
            _fail_invalid(f"manifest.{bname} must be boolean")

    if manifest_mode == MANIFEST_MODE_SANITIZED:
        if not paths_redacted or restorable:
            _fail_invalid("sanitized_report manifest must have paths_redacted=true and restorable=false")
    else:
        if paths_redacted:
            _fail_invalid("operational manifest must have paths_redacted=false")
        if restorable != complete:
            _fail_invalid("operational manifest restorable flag must match complete")

    source_kind = document["source_kind"]
    if source_kind not in ("filesystem", "archive"):
        _fail_invalid("manifest.source_kind must be 'filesystem' or 'archive'")
    if not isinstance(document["source_label"], str):
        _fail_invalid("manifest.source_label must be a string")
    if not isinstance(document["created_at"], str) or not document["created_at"]:
        _fail_invalid("manifest.created_at must be a non-empty string")
    archive_format = document["archive_format"]
    if source_kind == "filesystem":
        if archive_format is not None:
            _fail_invalid("filesystem manifest archive_format must be null")
    else:
        if archive_format not in ("pax", "ustar", "mixed", "empty"):
            _fail_invalid("archive manifest has invalid archive_format")

    top_prec = document["mtime_precision"]
    if top_prec not in ("ns", "s", "mixed"):
        _fail_invalid("manifest.mtime_precision must be 'ns', 's', or 'mixed'")

    issues = document["issues"]
    if not isinstance(issues, list):
        _fail_invalid("manifest.issues must be a list")
    expected_issue_keys = _FS_ISSUE_KEYS if source_kind == "filesystem" else _ARCHIVE_ISSUE_KEYS
    for iss in issues:
        if not isinstance(iss, dict) or set(iss.keys()) != expected_issue_keys:
            _fail_invalid("manifest issue record has invalid structure")
        for iv in iss.values():
            if not isinstance(iv, str):
                _fail_invalid("manifest issue fields must be strings")

    summary = document["summary"]
    if not isinstance(summary, dict):
        _fail_invalid("manifest.summary must be an object")
    for skey in _REQUIRED_SUMMARY_KEYS:
        if skey not in summary or not _is_non_neg_int(summary[skey]):
            _fail_invalid(f"manifest.summary.{skey} must be a non-negative integer")

    root_metadata = document["root_metadata"]
    root_sha = document["root_metadata_sha256"]
    if source_kind == "archive":
        if root_metadata is not None or root_sha is not None:
            _fail_invalid("archive manifest root_metadata and root_metadata_sha256 must be null")
    else:
        if not isinstance(root_metadata, dict) or set(root_metadata.keys()) != set(_REQUIRED_ROOT_KEYS):
            _fail_invalid("filesystem manifest root_metadata has invalid structure")
        rmode = root_metadata["mode"]
        if not isinstance(rmode, str) or not _MODE_RE.match(rmode):
            _fail_invalid("root_metadata.mode must be 4 octal digits")
        ruid, rgid = root_metadata["uid"], root_metadata["gid"]
        if (ruid is None) != (rgid is None):
            _fail_invalid("root_metadata uid and gid must both be integers or both null")
        if ruid is not None and not (_is_non_neg_int(ruid) and _is_non_neg_int(rgid)):
            _fail_invalid("root_metadata uid and gid must be non-negative integers or null")
        if ownership_supported and ruid is None:
            _fail_invalid("manifest claims ownership_supported=true while root_metadata uid/gid is null")
        rprec = root_metadata["mtime_precision"]
        if rprec not in ("ns", "s"):
            _fail_invalid("root_metadata.mtime_precision must be 'ns' or 's'")
        if top_prec in ("ns", "s") and rprec != top_prec:
            _fail_invalid("root_metadata.mtime_precision contradicts top-level mtime_precision")
        rms, rmns = root_metadata["mtime_s"], root_metadata["mtime_ns"]
        if not (_is_non_neg_int(rms) and _is_non_neg_int(rmns)):
            _fail_invalid("root_metadata mtime_s and mtime_ns must be non-negative integers")
        if rmns // 1_000_000_000 != rms:
            _fail_invalid("root_metadata.mtime_s is inconsistent with mtime_ns")
        if rprec == "s" and rmns % 1_000_000_000 != 0:
            _fail_invalid("second-precision root_metadata cannot have nonzero subsecond mtime_ns")
        rfs = root_metadata["fs_info"]
        if not isinstance(rfs, dict) or set(rfs.keys()) != set(_REQUIRED_FS_INFO_KEYS):
            _fail_invalid("root_metadata.fs_info has invalid structure")
        for fk in _REQUIRED_FS_INFO_KEYS:
            if not _is_non_neg_int(rfs[fk]):
                _fail_invalid(f"root_metadata.fs_info.{fk} must be a non-negative integer")
        if complete:
            if not isinstance(root_sha, str) or not _HEX64_RE.match(root_sha):
                _fail_invalid("complete filesystem manifest requires a 64-character lowercase hex root_metadata_sha256")
            if compute_root_metadata_sha256(root_metadata) != root_sha:
                _fail_invalid("manifest root_metadata_sha256 does not match root_metadata", code="manifest_hash_mismatch")
        elif root_sha is not None:
            _fail_invalid("incomplete filesystem manifest root_metadata_sha256 must be null")

    entries = document["entries"]
    if not isinstance(entries, list):
        _fail_invalid("manifest.entries must be a list")

    seen_paths: set[str] = set()
    files_cnt = 0
    dirs_cnt = 0
    symlinks_cnt = 0
    total_file_bytes = 0

    for entry in entries:
        if not isinstance(entry, dict):
            _fail_invalid("manifest entry must be an object")
        for ekey in _REQUIRED_ENTRY_KEYS:
            if ekey not in entry:
                _fail_invalid(f"manifest entry missing required field: {ekey}")
        rel = _validate_entry_path(entry["path"], redacted=paths_redacted)
        if rel in seen_paths:
            _fail_invalid("manifest contains duplicate entry path", code="manifest_duplicate_path")
        seen_paths.add(rel)

        etype = entry["type"]
        if etype not in ("file", "dir", "symlink"):
            _fail_invalid("manifest entry has unsupported type")

        mode_val = entry["mode"]
        if not isinstance(mode_val, str) or not _MODE_RE.match(mode_val):
            _fail_invalid("manifest entry mode must be 4 octal digits")

        uid, gid = entry["uid"], entry["gid"]
        if (uid is None) != (gid is None):
            _fail_invalid("manifest entry uid and gid must both be integers or both null")
        if uid is not None and not (_is_non_neg_int(uid) and _is_non_neg_int(gid)):
            _fail_invalid("manifest entry uid and gid must be non-negative integers or null")
        if ownership_supported and uid is None:
            _fail_invalid("manifest claims ownership_supported=true while entry uid/gid is null")

        size = entry["size"]
        sha = entry["sha256"]
        link_target = entry["link_target"]
        if etype == "file":
            if not _is_non_neg_int(size):
                _fail_invalid("file entry size must be a non-negative integer")
            if not isinstance(sha, str) or not _HEX64_RE.match(sha):
                _fail_invalid("file entry sha256 must be 64 lowercase hex characters")
            if link_target is not None:
                _fail_invalid("file entry link_target must be null")
            files_cnt += 1
            total_file_bytes += size
        elif etype == "dir":
            if size is not None or sha is not None or link_target is not None:
                _fail_invalid("dir entry size, sha256, and link_target must be null")
            dirs_cnt += 1
        else:
            if size is not None or sha is not None:
                _fail_invalid("symlink entry size and sha256 must be null")
            if not isinstance(link_target, str) or not link_target or "\x00" in link_target:
                _fail_invalid("symlink entry link_target must be a non-empty string")
            if paths_redacted and not _REDACTED_TOKEN_RE.match(link_target):
                _fail_invalid("sanitized_report symlink link_target must be a redacted sha256 token")
            symlinks_cnt += 1

        eprec = entry["mtime_precision"]
        if eprec not in ("ns", "s"):
            _fail_invalid("manifest entry mtime_precision must be 'ns' or 's'")
        if top_prec in ("ns", "s") and eprec != top_prec:
            _fail_invalid("manifest entry mtime_precision contradicts top-level mtime_precision")
        mtime_s = entry["mtime_s"]
        mtime_ns = entry["mtime_ns"]
        if not (_is_non_neg_int(mtime_s) and _is_non_neg_int(mtime_ns)):
            _fail_invalid("manifest entry mtime_s and mtime_ns must be non-negative integers")
        if mtime_ns // 1_000_000_000 != mtime_s:
            _fail_invalid("manifest entry mtime_s is inconsistent with mtime_ns")
        if eprec == "s" and mtime_ns % 1_000_000_000 != 0:
            _fail_invalid("second-precision entry cannot have nonzero subsecond mtime_ns")

        fs_info = entry["fs_info"]
        if not isinstance(fs_info, dict) or set(fs_info.keys()) != set(_REQUIRED_FS_INFO_KEYS):
            _fail_invalid("manifest entry fs_info has invalid structure")
        if source_kind == "archive":
            if any(v is not None for v in fs_info.values()):
                _fail_invalid("archive manifest fs_info fields must all be null")
        else:
            for fk in ("ino", "atime_ns", "ctime_ns", "nlink"):
                if not _is_non_neg_int(fs_info[fk]):
                    _fail_invalid(f"filesystem manifest fs_info.{fk} must be a non-negative integer")
            if etype == "dir":
                if not _is_non_neg_int(fs_info["dir_size"]):
                    _fail_invalid("filesystem dir entry fs_info.dir_size must be a non-negative integer")
            elif fs_info["dir_size"] is not None:
                _fail_invalid("filesystem non-dir entry fs_info.dir_size must be null")

    # Summary consistency checks against actual entries and issues.
    if (
        summary["files"] != files_cnt
        or summary["dirs"] != dirs_cnt
        or summary["symlinks"] != symlinks_cnt
        or summary["total_file_bytes"] != total_file_bytes
        or summary["issue_count"] != len(issues)
    ):
        _fail_invalid("manifest summary counts do not match actual entries or issues")

    failure_sum = summary["unreadable"] + summary["unsupported"] + summary["changed_during_inventory"]
    expected_sha = document["entries_sha256"]
    if complete:
        if failure_sum != 0 or len(issues) != 0:
            _fail_invalid("complete manifest cannot report failure counts or issues")
        if not isinstance(expected_sha, str) or not _HEX64_RE.match(expected_sha):
            _fail_invalid("complete manifest requires a 64-character lowercase hex entries_sha256")
        if compute_entries_sha256(entries) != expected_sha:
            _fail_invalid("manifest entries_sha256 does not match entries", code="manifest_hash_mismatch")
    else:
        if expected_sha is not None:
            _fail_invalid("incomplete manifest entries_sha256 must be null")
        if failure_sum == 0 and len(issues) == 0:
            _fail_invalid("incomplete manifest must report at least one failure count or issue")
    return document


def load_manifest(path: Path) -> dict[str, Any]:
    sio = import_snapshot_io()
    raw = Path(os.path.abspath(path.expanduser()))
    try:
        info = os.lstat(raw)
    except FileNotFoundError:
        raise PreservationError("manifest_missing", "manifest file does not exist", EXIT_INCOMPLETE) from None
    except OSError as exc:
        raise PreservationError("manifest_unreadable", f"cannot inspect manifest ({sio.errno_code(exc)})", EXIT_INCOMPLETE) from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise PreservationError("manifest_invalid_file", "manifest must be a regular non-symlink file", EXIT_REFUSED)
    if info.st_size > MAX_MANIFEST_BYTES:
        raise PreservationError("manifest_too_large", "manifest exceeds maximum size bound", EXIT_REFUSED)
    try:
        fd = sio.open_regular_nofollow(raw)
        with os.fdopen(fd, "rb") as handle:
            data = handle.read()
        doc = json.loads(data.decode("utf-8"), parse_constant=_reject_constant)
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        raise PreservationError("manifest_parse_failed", "manifest could not be parsed as strict UTF-8 JSON", EXIT_DIFF_OR_INVALID) from None
    return validate_manifest_document(doc)


def write_manifest_exclusive(
    manifest: Mapping[str, Any],
    out_path: Path,
    *,
    forbidden_overlap: Path | None = None,
    forbidden_overlaps: Sequence[Path] = (),
) -> tuple[str, bool]:
    dc = import_deploycheck()
    target = validate_output_file_location(
        out_path,
        forbidden_overlap=forbidden_overlap,
        forbidden_overlaps=forbidden_overlaps,
    )
    payload = dc.render_json(manifest).encode("utf-8")
    dir_ok, _ = atomic_write_exclusive(target, payload, mode=0o600)
    return hashlib.sha256(payload).hexdigest(), dir_ok
