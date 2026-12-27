"""Snapshot safety, input loading, path validation, scope policy and file discovery (ML 1 scanner v0).

Python 3.11 standard library only. Reuses canaries/registry.py, deployments/deploycheck.py
and deployments/store_probe.py without copying their validation logic.

Guarantees:
- Never modifies files inside the supplied snapshot directory.
- Never follows symlinks (lstat + followlinks=False + O_NOFOLLOW); refuses symlink roots.
- Refuses overlapping paths (snapshot, registry, optional mappings, output, temp workdir).
- Refuses scanning /, home, repository root, shared/, shared/ml1/, or canaries/.
- Enforces one authoritative InspectionScope (whole store units only; SQLite side files cannot
  be excluded independently from their main database).
- Hashes all untrusted filenames, directory names and labels; only recognized structural paths
  remain readable.
- Rejects duplicate app_user_id, app_file_id and expected_collection_name entries in mappings.
- Copies SQLite DB bundles (+ -wal, -shm, -journal) into an isolated 0700 temp directory before
  sqlite3 opens them, recording SHA-256 digests of copied files.

Limitations:
- Before/after lstat fingerprints and raw-vs-copy SHA-256 checks detect changes on local
  filesystems, but cannot prevent concurrent writes by external processes or detect torn writes
  already present in a live_copy snapshot.
"""
from __future__ import annotations

import contextlib
import dataclasses
import errno
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
APPS_AUDIT_DIR = HERE.parent
CANARIES_DIR = APPS_AUDIT_DIR / "canaries"
DEPLOYMENTS_DIR = APPS_AUDIT_DIR / "deployments"

RUN_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
STORE_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
UUID_LIKE_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
SIDE_FILE_SUFFIXES = ("-wal", "-shm", "-journal")
MAX_MAPPINGS_BYTES = 4 * 2**20
COPY_CHUNK_BYTES = 64 * 1024

EXIT_OK = 0
EXIT_FAIL_OR_CONTAMINATED = 1
EXIT_REFUSED = 2
EXIT_UNAVAILABLE = 3
EXIT_INCONCLUSIVE = 4

# Explicitly recognized safe structural paths (readable in evidence). Every other path or
# filename is replaced with a stable SHA-256 identifier so arbitrary names never leak.
KNOWN_ROOT_DB_FILES = frozenset({"webui.db", "webui.db-wal", "webui.db-shm", "webui.db-journal"})
KNOWN_CHROMA_DB_FILES = frozenset({
    "vector_db/chroma.sqlite3",
    "vector_db/chroma.sqlite3-wal",
    "vector_db/chroma.sqlite3-shm",
    "vector_db/chroma.sqlite3-journal",
})
KNOWN_SEGMENT_FILES = frozenset({"header.bin", "data_level0.bin", "length.bin", "link_lists.bin", "index_metadata.pickle"})
KNOWN_TOP_AREAS = frozenset({"uploads", "vector_db", "cache"})

# Supported whole-store exclusion units. Partial SQLite bundle exclusions (e.g. webui.db-wal)
# are refused so raw and logical inspection always share one authoritative scope.
SUPPORTED_EXCLUSION_UNITS = frozenset({"uploads", "webui_db", "vector_db", "cache"})


@dataclasses.dataclass(frozen=True)
class SnapshotProfile:
    name: str
    required_stores: tuple[str, ...]
    optional_stores: tuple[str, ...]


SNAPSHOT_PROFILES: dict[str, SnapshotProfile] = {
    "open-webui-pilot": SnapshotProfile(
        name="open-webui-pilot",
        required_stores=("uploads", "webui_db", "vector_db", "cache"),
        optional_stores=(),
    ),
}


@dataclasses.dataclass(frozen=True)
class InspectionScope:
    profile: SnapshotProfile
    excluded_stores: frozenset[str]

    def is_excluded(self, store_id: str) -> bool:
        return store_id in self.excluded_stores

    def is_excluded_top_dir(self, dirname: str) -> bool:
        return dirname in KNOWN_TOP_AREAS and dirname in self.excluded_stores

    def is_excluded_root_file(self, filename: str) -> bool:
        return filename in KNOWN_ROOT_DB_FILES and "webui_db" in self.excluded_stores


class ScanError(Exception):
    """Sanitized scanner refusal or fatal error. Messages never include marker or path content."""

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


def import_deploycheck() -> Any:
    with _temp_sys_path(DEPLOYMENTS_DIR):
        import deploycheck
    return deploycheck


def import_store_probe() -> Any:
    with _temp_sys_path(DEPLOYMENTS_DIR):
        import store_probe
    return store_probe


def import_canary_registry() -> Any:
    with _temp_sys_path(CANARIES_DIR):
        import registry
    return registry


def errno_code(exc: OSError) -> str:
    return errno.errorcode.get(exc.errno, type(exc).__name__) if exc.errno else type(exc).__name__


def short_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def validate_run_id(run_id: str) -> str:
    if not isinstance(run_id, str) or RUN_ID_RE.fullmatch(run_id) is None:
        raise ScanError("invalid_run_id", "run-id must be 1-63 lowercase letters, digits or hyphens", EXIT_REFUSED)
    return run_id


def build_inspection_scope(profile_name: str, exclude_areas: Sequence[str]) -> InspectionScope:
    """Build one authoritative scope shared by discovery, raw scanning and logical inspectors."""
    if profile_name not in SNAPSHOT_PROFILES:
        raise ScanError("invalid_profile", f"unsupported snapshot profile: {profile_name}", EXIT_REFUSED)
    excluded: set[str] = set()
    for raw in exclude_areas:
        if not isinstance(raw, str) or STORE_NAME_RE.fullmatch(raw) is None:
            raise ScanError(
                "unsupported_exclusion",
                "exclusions must name a whole supported store unit (uploads, webui_db, vector_db, cache)",
                EXIT_REFUSED,
            )
        if raw not in SUPPORTED_EXCLUSION_UNITS:
            raise ScanError(
                "unsupported_exclusion",
                "exclusions must name a whole supported store unit (uploads, webui_db, vector_db, cache); "
                "individual SQLite files and side files cannot be excluded separately",
                EXIT_REFUSED,
            )
        excluded.add(raw)
    profile = SNAPSHOT_PROFILES[profile_name]
    if not any(store not in excluded for store in profile.required_stores):
        raise ScanError(
            "empty_inspection_scope",
            "at least one supported required store must remain in scope; refusing an empty inspection scope",
            EXIT_REFUSED,
        )
    return InspectionScope(profile=profile, excluded_stores=frozenset(excluded))


def _is_overlapping(a: Path, b: Path) -> bool:
    return a == b or a in b.parents or b in a.parents


def _reject_symlink_path(raw: Path, label: str) -> None:
    try:
        info = os.lstat(raw)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise ScanError(f"{label}_unreadable", f"cannot inspect {label} ({errno_code(exc)})", EXIT_REFUSED) from None
    if stat.S_ISLNK(info.st_mode):
        raise ScanError(f"{label}_symlink_refused", f"{label} must not be a symlink", EXIT_REFUSED)


def validate_snapshot_dir(snapshot: Path, repo_root: Path | None) -> Path:
    """Resolve and validate the offline snapshot directory without modifying it."""
    raw = Path(os.path.abspath(snapshot.expanduser()))
    _reject_symlink_path(raw, "snapshot")
    if not raw.exists():
        raise ScanError("snapshot_missing", "snapshot directory does not exist", EXIT_UNAVAILABLE)
    if not raw.is_dir():
        raise ScanError("snapshot_not_dir", "snapshot path is not a directory", EXIT_REFUSED)
    resolved = raw.resolve()
    home = Path.home().resolve()
    if resolved == Path(resolved.anchor) or resolved == home:
        raise ScanError("snapshot_too_broad", "refusing to scan filesystem root or home directory", EXIT_REFUSED)
    if repo_root is not None:
        root = repo_root.resolve()
        if resolved == root:
            raise ScanError("snapshot_repo_root_refused", "refusing to scan the repository root", EXIT_REFUSED)
        if root in resolved.parents:
            shared = root / "shared"
            shared_ml1 = shared / "ml1"
            canaries_dir = shared_ml1 / "canaries"
            if resolved in (shared, shared_ml1) or resolved == canaries_dir or canaries_dir in resolved.parents:
                raise ScanError(
                    "snapshot_broad_shared_refused",
                    "refusing to scan shared/, shared/ml1/, or canaries/ directly; pass a specific snapshot copy",
                    EXIT_REFUSED,
                )
            if shared not in resolved.parents:
                raise ScanError(
                    "snapshot_tracked_repo_refused",
                    "inside the repository, snapshots must live in a specific folder under shared/",
                    EXIT_REFUSED,
                )
    return resolved


def validate_input_file(path: Path, label: str) -> Path:
    raw = Path(os.path.abspath(path.expanduser()))
    _reject_symlink_path(raw, label)
    if not raw.exists():
        raise ScanError(f"{label}_missing", f"{label} file does not exist", EXIT_REFUSED)
    if not raw.is_file():
        raise ScanError(f"{label}_not_file", f"{label} path is not a regular file", EXIT_REFUSED)
    return raw.resolve()


def validate_path_separation(
    *,
    snapshot_dir: Path,
    registry_path: Path,
    out_dir: Path,
    mappings_path: Path | None = None,
    temp_base: Path | None = None,
) -> None:
    """Reject any overlap between snapshot, registry, mappings, output, and temp directories."""
    if _is_overlapping(snapshot_dir, out_dir):
        raise ScanError("path_overlap_snapshot_out", "output directory must not overlap the snapshot directory", EXIT_REFUSED)
    if _is_overlapping(snapshot_dir, registry_path):
        raise ScanError("path_overlap_snapshot_registry", "canary registry must not reside inside the snapshot directory", EXIT_REFUSED)
    if _is_overlapping(out_dir, registry_path):
        raise ScanError("path_overlap_out_registry", "output directory must not overlap the canary registry", EXIT_REFUSED)
    if mappings_path is not None:
        if _is_overlapping(snapshot_dir, mappings_path):
            raise ScanError("path_overlap_snapshot_mappings", "mappings file must not reside inside the snapshot directory", EXIT_REFUSED)
        if _is_overlapping(out_dir, mappings_path):
            raise ScanError("path_overlap_out_mappings", "output directory must not overlap the mappings file", EXIT_REFUSED)
    if temp_base is not None:
        resolved_tmp = Path(os.path.abspath(temp_base.expanduser())).resolve()
        for label, other in (
            ("snapshot", snapshot_dir),
            ("registry", registry_path),
            ("output", out_dir),
            *( [("mappings", mappings_path)] if mappings_path is not None else [] ),
        ):
            if _is_overlapping(resolved_tmp, other):
                raise ScanError(
                    f"path_overlap_temp_{label}",
                    f"temporary working directory must not overlap the {label} path",
                    EXIT_REFUSED,
                )


def resolve_safe_output_dir(out_dir: Path, repo_root: Path | None) -> Path:
    dc = import_deploycheck()
    if repo_root is None:
        raise ScanError("repo_root_unknown", "cannot verify repository boundary for output directory", EXIT_REFUSED)
    raw = Path(os.path.abspath(out_dir.expanduser()))
    _reject_symlink_path(raw, "output")
    try:
        return dc.resolve_output_dir(out_dir, repo_root)
    except dc.OutputRefused as exc:
        raise ScanError("output_refused", f"output directory refused: {exc}", EXIT_REFUSED) from None


@dataclasses.dataclass(frozen=True)
class LoadedRegistry:
    name: str
    generator: str
    records_sha256: str
    counts: dict[str, int]
    canaries: tuple[Any, ...]  # ALL canaries, including negative_control
    forbidden_values: tuple[str, ...]


def load_all_canaries(registry_path: Path) -> LoadedRegistry:
    """Verify the canary registry and return ALL canaries (target, retained, negative_control).

    Unlike openwebui_seed.py, negative controls are intentionally included here so local
    independent scans detect contamination. They are never planted or sent over a network.
    """
    reg = import_canary_registry()
    try:
        document = reg.load_registry(registry_path)
        canaries = reg.verify_registry(document)
    except reg.RegistryError as exc:
        raise ScanError("registry_invalid", f"canary registry rejected: {exc}", EXIT_REFUSED) from None
    forbidden: list[str] = [c.marker for c in canaries]
    seed_val = document.get("seed")
    if seed_val is not None:
        seed_text = str(seed_val)
        if len(seed_text) >= 8:
            forbidden.append(seed_text)
    return LoadedRegistry(
        name=str(document["name"]),
        generator=str(document["generator"]),
        records_sha256=str(document["records_sha256"]),
        counts={str(k): int(v) for k, v in document["counts"].items()},
        canaries=tuple(canaries),
        forbidden_values=tuple(forbidden),
    )


def _reject_constant(token: str) -> None:
    raise ValueError(f"non-finite number {token}")


@dataclasses.dataclass(frozen=True)
class AppMappings:
    """Optional sanitized app-ID mapping (no credentials, markers or raw document text)."""

    run_id: str | None
    app_user_ids_to_canary: dict[str, str]
    app_file_ids_to_canary: dict[str, str]
    collection_names_to_canary: dict[str, str]
    known_canary_ids: frozenset[str]


def _check_safe_id(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 128 or not re.fullmatch(r"[A-Za-z0-9_.:-]+", value):
        raise ScanError("mappings_invalid", f"invalid {label} in mappings file", EXIT_REFUSED)
    return value


def _insert_unique(mapping: dict[str, str], key: str, canary_id: str, label: str) -> None:
    existing = mapping.get(key)
    if existing is not None and existing != canary_id:
        raise ScanError("mappings_duplicate_id", f"duplicate {label} maps to multiple canary IDs", EXIT_REFUSED)
    if existing == canary_id:
        raise ScanError("mappings_duplicate_id", f"duplicate {label} entry in mappings file", EXIT_REFUSED)
    mapping[key] = canary_id


def load_optional_mappings(mappings_path: Path | None, registry: LoadedRegistry) -> AppMappings | None:
    """Load and validate an optional mappings.json produced by openwebui_seed.py.

    Refuses credential-like fields, unknown canary IDs and duplicate app/collection IDs.
    """
    if mappings_path is None:
        return None
    try:
        if mappings_path.stat().st_size > MAX_MAPPINGS_BYTES:
            raise ScanError("mappings_too_large", "mappings file exceeds size bound", EXIT_REFUSED)
        data = json.loads(mappings_path.read_bytes().decode("utf-8"), parse_constant=_reject_constant)
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        raise ScanError("mappings_invalid", "mappings file could not be parsed as strict UTF-8 JSON", EXIT_REFUSED) from None
    if not isinstance(data, dict):
        raise ScanError("mappings_invalid", "mappings file must be a JSON object", EXIT_REFUSED)
    for forbidden_key in ("password", "passwords", "token", "tokens", "credentials", "secret", "seed", "marker", "markers"):
        if forbidden_key in data:
            raise ScanError("mappings_unsafe_field", f"mappings file must not contain '{forbidden_key}'", EXIT_REFUSED)
    reg_ids = {c.canary_id for c in registry.canaries}
    users_map: dict[str, str] = {}
    files_map: dict[str, str] = {}
    cols_map: dict[str, str] = {}
    referenced: set[str] = set()

    raw_users = data.get("users")
    if raw_users is not None:
        if not isinstance(raw_users, dict):
            raise ScanError("mappings_invalid", "mappings.users must be an object", EXIT_REFUSED)
        for canary_id, entry in raw_users.items():
            if canary_id not in reg_ids or not isinstance(entry, dict):
                raise ScanError("mappings_invalid", "mappings.users references an unknown canary_id or bad entry", EXIT_REFUSED)
            if "password" in entry or "token" in entry:
                raise ScanError("mappings_unsafe_field", "mappings.users entry must not hold credentials", EXIT_REFUSED)
            uid = entry.get("app_user_id")
            if uid is not None:
                _insert_unique(users_map, _check_safe_id(uid, "app_user_id"), canary_id, "app_user_id")
                referenced.add(canary_id)

    raw_files = data.get("files")
    if raw_files is not None:
        if not isinstance(raw_files, dict):
            raise ScanError("mappings_invalid", "mappings.files must be an object", EXIT_REFUSED)
        for canary_id, entry in raw_files.items():
            if canary_id not in reg_ids or not isinstance(entry, dict):
                raise ScanError("mappings_invalid", "mappings.files references an unknown canary_id or bad entry", EXIT_REFUSED)
            fid = entry.get("app_file_id")
            if fid is not None:
                _insert_unique(files_map, _check_safe_id(fid, "app_file_id"), canary_id, "app_file_id")
                referenced.add(canary_id)
            col = entry.get("expected_collection_name")
            if col is not None:
                _insert_unique(cols_map, _check_safe_id(col, "expected_collection_name"), canary_id, "expected_collection_name")
                referenced.add(canary_id)

    run_id = data.get("run_id")
    if run_id is not None and (not isinstance(run_id, str) or RUN_ID_RE.fullmatch(run_id) is None):
        raise ScanError("mappings_invalid", "mappings.run_id is invalid", EXIT_REFUSED)
    return AppMappings(
        run_id=run_id,
        app_user_ids_to_canary=users_map,
        app_file_ids_to_canary=files_map,
        collection_names_to_canary=cols_map,
        known_canary_ids=frozenset(referenced),
    )


def sanitize_display_path(relative: str) -> str:
    """Allowlist known structural paths and hash every arbitrary filename or directory name.

    Prevents emails, personal identifiers, markers and arbitrary filenames from reaching
    evidence files, stdout or stderr, regardless of which folder contains them.
    """
    if relative == ".":
        return "."
    if relative in KNOWN_ROOT_DB_FILES or relative in KNOWN_CHROMA_DB_FILES:
        return relative
    if relative in KNOWN_TOP_AREAS:
        return relative
    parts = relative.split("/")
    top = parts[0]
    if top == "uploads":
        return f"uploads/sha256:{short_sha256(relative)}"
    if top == "cache":
        return f"cache/sha256:{short_sha256(relative)}"
    if top == "vector_db":
        if len(parts) == 2:
            if UUID_LIKE_RE.fullmatch(parts[1]):
                return f"vector_db/{parts[1]}"
            return f"vector_db/sha256:{short_sha256(relative)}"
        if len(parts) == 3:
            seg = parts[1] if UUID_LIKE_RE.fullmatch(parts[1]) else f"dir_{short_sha256(parts[1])}"
            leaf = parts[2] if parts[2] in KNOWN_SEGMENT_FILES else f"sha256:{short_sha256(relative)}"
            return f"vector_db/{seg}/{leaf}"
        return f"vector_db/sha256:{short_sha256(relative)}"
    return f"artifact/sha256:{short_sha256(relative)}"


def _classify_symlink(full_path: Path, snapshot_root: Path) -> str:
    """Classify a symlink without reading its target contents or returning target paths."""
    try:
        raw_target = os.readlink(full_path)
    except OSError:
        return "unreadable_symlink"
    target_path = Path(raw_target)
    if not target_path.is_absolute():
        candidate = full_path.parent / target_path
    else:
        candidate = target_path
    try:
        resolved = candidate.resolve(strict=False)
    except OSError:
        return "unreadable_symlink"
    root = snapshot_root.resolve()
    inside = resolved == root or root in resolved.parents
    if not inside:
        return "external_symlink"
    try:
        os.lstat(resolved)
    except FileNotFoundError:
        return "dangling_symlink"
    except OSError:
        return "dangling_symlink"
    return "internal_symlink"


def _store_bucket_for_path(rel_posix: str, top_level: Mapping[str, str]) -> str:
    if rel_posix in KNOWN_ROOT_DB_FILES:
        return "webui_db"
    top = rel_posix.split("/", 1)[0]
    if top in KNOWN_TOP_AREAS and top_level.get(top) == "dir":
        return top
    return "other_artifacts"


@dataclasses.dataclass(frozen=True)
class SnapshotFile:
    relative_path: str
    display_path: str
    store_bucket: str  # "uploads", "webui_db", "vector_db", "cache", "other_artifacts"
    absolute_path: Path
    size: int
    ino: int
    mtime_ns: int
    ctime_ns: int
    mode: int


@dataclasses.dataclass(frozen=True)
class DiscoveryIssue:
    display_path: str
    store_bucket: str
    error_code: str
    kind: str  # "unreadable_dir", "unreadable_entry", "dangling_symlink", "external_symlink",
    #            "internal_symlink", "unreadable_symlink", "special_file_skipped"


@dataclasses.dataclass
class FileDiscovery:
    files: list[SnapshotFile]
    top_level_entries: dict[str, str]  # name -> "file" | "dir" | "link" | "other"
    issues: list[DiscoveryIssue]
    symlinks_skipped: int
    special_files_skipped: int
    excluded_stores: list[str]
    fingerprint: tuple[tuple[str, int, int, int, int, int], ...]


def discover_files(
    snapshot_dir: Path,
    *,
    scope: InspectionScope,
) -> FileDiscovery:
    """Walk snapshot_dir under scope without following symlinks; never reads excluded stores."""
    files: list[SnapshotFile] = []
    issues: list[DiscoveryIssue] = []
    top_level: dict[str, str] = {}
    symlinks_skipped = 0
    special_skipped = 0

    try:
        with os.scandir(snapshot_dir) as entries:
            for entry in sorted(entries, key=lambda e: e.name):
                try:
                    info = os.lstat(entry.path)
                except OSError as exc:
                    bucket = _store_bucket_for_path(entry.name, top_level)
                    issues.append(DiscoveryIssue(sanitize_display_path(entry.name), bucket, errno_code(exc), "unreadable_entry"))
                    continue
                if stat.S_ISLNK(info.st_mode):
                    top_level[entry.name] = "link"
                elif stat.S_ISDIR(info.st_mode):
                    top_level[entry.name] = "dir"
                elif stat.S_ISREG(info.st_mode):
                    top_level[entry.name] = "file"
                else:
                    top_level[entry.name] = "other"
    except OSError as exc:
        issues.append(DiscoveryIssue(".", "snapshot_root", errno_code(exc), "unreadable_dir"))

    def on_walk_error(exc: OSError) -> None:
        rel = os.path.relpath(exc.filename, snapshot_dir) if exc.filename else "."
        rel_posix = "." if rel == "." else Path(rel).as_posix()
        bucket = "snapshot_root" if rel_posix == "." else _store_bucket_for_path(rel_posix, top_level)
        issues.append(DiscoveryIssue(sanitize_display_path(rel_posix), bucket, errno_code(exc), "unreadable_dir"))

    for directory, dirnames, filenames in os.walk(snapshot_dir, onerror=on_walk_error, followlinks=False):
        dirnames.sort()
        kept_dirs: list[str] = []
        rel_dir = Path(directory).relative_to(snapshot_dir)
        at_root = rel_dir == Path(".")
        for dirname in dirnames:
            full_dir = Path(directory, dirname)
            rel_posix = (rel_dir / dirname).as_posix()
            # Enforce exclusion only when the top-level entry is truly a directory matching the store.
            if at_root and top_level.get(dirname) == "dir" and scope.is_excluded_top_dir(dirname):
                continue
            bucket = _store_bucket_for_path(rel_posix, top_level)
            try:
                dinfo = os.lstat(full_dir)
            except OSError as exc:
                issues.append(DiscoveryIssue(sanitize_display_path(rel_posix), bucket, errno_code(exc), "unreadable_entry"))
                continue
            if stat.S_ISLNK(dinfo.st_mode):
                symlinks_skipped += 1
                s_kind = _classify_symlink(full_dir, snapshot_dir)
                issues.append(DiscoveryIssue(sanitize_display_path(rel_posix), bucket, s_kind, s_kind))
                continue
            if not stat.S_ISDIR(dinfo.st_mode):
                special_skipped += 1
                issues.append(DiscoveryIssue(sanitize_display_path(rel_posix), bucket, "not_dir", "special_file_skipped"))
                continue
            kept_dirs.append(dirname)
        dirnames[:] = kept_dirs

        for filename in sorted(filenames):
            full_file = Path(directory, filename)
            rel_posix = (rel_dir / filename).as_posix()
            if at_root and scope.is_excluded_root_file(filename):
                continue
            bucket = _store_bucket_for_path(rel_posix, top_level)
            try:
                info = os.lstat(full_file)
            except OSError as exc:
                issues.append(DiscoveryIssue(sanitize_display_path(rel_posix), bucket, errno_code(exc), "unreadable_entry"))
                continue
            if stat.S_ISLNK(info.st_mode):
                symlinks_skipped += 1
                s_kind = _classify_symlink(full_file, snapshot_dir)
                issues.append(DiscoveryIssue(sanitize_display_path(rel_posix), bucket, s_kind, s_kind))
                continue
            if not stat.S_ISREG(info.st_mode):
                special_skipped += 1
                issues.append(DiscoveryIssue(sanitize_display_path(rel_posix), bucket, "special_file", "special_file_skipped"))
                continue
            files.append(SnapshotFile(
                relative_path=rel_posix,
                display_path=sanitize_display_path(rel_posix),
                store_bucket=bucket,
                absolute_path=full_file,
                size=info.st_size,
                ino=info.st_ino,
                mtime_ns=info.st_mtime_ns,
                ctime_ns=info.st_ctime_ns,
                mode=info.st_mode,
            ))

    files.sort(key=lambda item: item.relative_path)
    fingerprint = tuple((f.relative_path, f.ino, f.size, f.mtime_ns, f.ctime_ns, f.mode) for f in files)
    return FileDiscovery(
        files=files,
        top_level_entries=top_level,
        issues=issues,
        symlinks_skipped=symlinks_skipped,
        special_files_skipped=special_skipped,
        excluded_stores=sorted(scope.excluded_stores),
        fingerprint=fingerprint,
    )


def snapshot_changed(before: FileDiscovery, snapshot_dir: Path, *, scope: InspectionScope) -> tuple[bool, list[str]]:
    """Re-walk metadata under the same scope without following symlinks and detect changes."""
    after = discover_files(snapshot_dir, scope=scope)
    diffs: list[str] = []
    b_map = {item[0]: item for item in before.fingerprint}
    a_map = {item[0]: item for item in after.fingerprint}
    if set(b_map) != set(a_map):
        diffs.append("file_set_changed")
    else:
        for path, b_sig in b_map.items():
            if a_map[path] != b_sig:
                diffs.append("file_metadata_changed")
                break
    return bool(diffs), diffs


def open_regular_nofollow(path: Path) -> int:
    """Open a regular file read-only without following a final symlink component."""
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError(errno.EINVAL, "not a regular file")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _copy_file_verified(src: Path, dst: Path) -> tuple[str, int]:
    """Stream src (without following symlinks) to dst (0600, exclusive) and return (sha256, bytes)."""
    digest = hashlib.sha256()
    total = 0
    src_fd = open_regular_nofollow(src)
    dst_fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(src_fd, "rb") as src_h, os.fdopen(dst_fd, "wb") as dst_h:
            while True:
                chunk = src_h.read(COPY_CHUNK_BYTES)
                if not chunk:
                    break
                digest.update(chunk)
                dst_h.write(chunk)
                total += len(chunk)
            dst_h.flush()
    except BaseException:
        dst.unlink(missing_ok=True)
        raise
    return digest.hexdigest(), total


@dataclasses.dataclass(frozen=True)
class SqliteWorkingCopy:
    db_copy: Path
    side_files_copied: tuple[str, ...]
    side_file_errors: dict[str, str]
    sha256_by_name: dict[str, str]
    bytes_by_name: dict[str, int]


@contextlib.contextmanager
def make_temp_workdir(
    temp_base: Path | None = None,
    *,
    forbidden_overlap_paths: Sequence[Path] = (),
) -> Iterator[Path]:
    """Create a private 0700 working directory guaranteed not to overlap forbidden paths."""
    parent = str(temp_base.resolve()) if temp_base is not None else None
    raw = tempfile.mkdtemp(prefix="ml1-scan-", dir=parent)
    work = Path(raw).resolve()
    try:
        for other in forbidden_overlap_paths:
            if _is_overlapping(work, other):
                raise ScanError("path_overlap_temp_workdir", "temporary working directory overlaps scan path", EXIT_REFUSED)
        os.chmod(work, 0o700)
        yield work
    finally:
        shutil.rmtree(work, ignore_errors=True)


def copy_sqlite_bundle(source_db: Path, work_dir: Path, subdir_name: str) -> SqliteWorkingCopy:
    """Copy a SQLite DB and any present -wal/-shm/-journal side files into work_dir/subdir_name."""
    bundle_dir = work_dir / subdir_name
    bundle_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
    copied: list[str] = []
    side_errors: dict[str, str] = {}
    digests: dict[str, str] = {}
    sizes: dict[str, int] = {}

    db_dst = bundle_dir / source_db.name
    db_digest, db_size = _copy_file_verified(source_db, db_dst)
    digests["main"] = db_digest
    sizes["main"] = db_size

    for suffix in SIDE_FILE_SUFFIXES:
        side_src = Path(f"{source_db}{suffix}")
        try:
            info = os.lstat(side_src)
        except FileNotFoundError:
            continue
        except OSError as exc:
            side_errors[suffix] = errno_code(exc)
            continue
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            side_errors[suffix] = "not_regular_file"
            continue
        try:
            s_digest, s_size = _copy_file_verified(side_src, bundle_dir / f"{source_db.name}{suffix}")
        except OSError as exc:
            side_errors[suffix] = errno_code(exc)
            continue
        copied.append(suffix)
        digests[suffix] = s_digest
        sizes[suffix] = s_size

    return SqliteWorkingCopy(
        db_copy=db_dst,
        side_files_copied=tuple(sorted(copied)),
        side_file_errors=side_errors,
        sha256_by_name=digests,
        bytes_by_name=sizes,
    )
