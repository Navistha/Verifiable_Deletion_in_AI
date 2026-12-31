"""Single-read, byte-verified measured-evidence loader and integrated evaluation path (ML1 P05 R3, M1-M6).

Python 3.11+ standard library only (zero PyYAML). Eliminates read-before-verify TOCTOU (M1),
self-referential scan manifests and uncovered files (M2), unhashed supplemental observation
dicts (M3), post-verification in-memory dict mutation between load and evaluation (M4),
optional attempt-ledger checks in measured mode (M5), and unverified nested scan manifests (M6).

HARD BOUNDARIES:
- Never modifies historical evidence files or manifests.
- Never fabricates historical `observation_id`, `branch_instance_id`, or `files_sha256` maps.
- Streams multi-hundred-MB / multi-GB archives in 1 MiB chunks (never loaded into RAM).
- Reads every consumed JSON file ONCE into a bounded byte buffer, verifies SHA-256 on that
  exact buffer against an independently supplied manifest digest, rejects duplicate JSON keys,
  and parses strictly from the verified buffer into deep-immutable `MappingProxyType` views.
- Rejects symlinks (`O_NOFOLLOW`), unsafe relative paths, duplicate manifest entries, and
  uncovered files in scan or parent directories (outside explicit declared exclusions).
- Never promotes synthetic evidence into measured results and never writes `survival.csv`.
"""
from __future__ import annotations

import dataclasses
import errno
import hashlib
import json
import os
import posixpath
import re
import stat
import sys
import types
from collections.abc import Mapping, Sequence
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

import cache_inventory as ci
import calibration as cal
import evaluation as ev
import reporting as rep
import runtime_treatment as rt
import timing_policy as tp

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)

MAX_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_JSON_BYTES = 16 * 1024 * 1024
STREAM_CHUNK_BYTES = 1024 * 1024
REQUIRED_SCAN_FILES = frozenset({"summary.json", "observations.json", "details.json"})
VALID_WRAPPER_MODES = frozenset({"historical_prospective_wrapper", "live_capture_assigned"})
VALID_ROLES = frozenset({"baseline_t0", "control", "treatment"})

# Authoritative field provenance map documenting which verified file supplies each field.
FIELD_SOURCE_MAP: dict[str, str] = {
    "scan.summary": "<scan_dir>/summary.json (verified via external expected_scan_manifest_sha256)",
    "scan.observations": "<scan_dir>/observations.json (verified via external expected_scan_manifest_sha256)",
    "scan.details": "<scan_dir>/details.json (verified via external expected_scan_manifest_sha256)",
    "supplemental.uploads_files": "<parent_dir>/<supplemental_details_rel> (verified via external expected_parent_manifest_sha256)",
    "supplemental.ownership_mappings_ok": "<parent_dir>/<supplemental_details_rel> (verified via external expected_parent_manifest_sha256)",
    "supplemental.webui_db_row_counts": "<parent_dir>/<supplemental_details_rel> (verified via external expected_parent_manifest_sha256)",
    "supplemental.chroma_components": "<parent_dir>/<supplemental_details_rel> (verified via external expected_parent_manifest_sha256)",
    "supplemental.hot_journal_present": "<parent_dir>/<supplemental_details_rel> (verified via external expected_parent_manifest_sha256)",
    "cache_audit": "<parent_dir>/<cache_audit_rel> (verified via external expected_parent_manifest_sha256; historical summaries keep files_sha256=None)",
    "derived_cache_inventory": "<derived_dir>/<inventory_rel> (verified via separate external expected_manifest_sha256 + source_archive_sha256 parity)",
    "control.execution_and_timing": "<parent_dir>/<control.execution_record_rel> (verified via external expected_parent_manifest_sha256)",
    "treatment.execution_and_timing": "<parent_dir>/<treatment.execution_record_rel> (verified via external expected_parent_manifest_sha256 + on-disk attempt ledger)",
    "timing_policy": "<timing_policy_path> (verified via external expected_timing_policy_sha256)",
    "registry": "<expected_registry_path> (verified via external file + canonical SHA-256)",
    "large_archive": "<parent_dir>/<large_archive_rel> (streamed in 1 MiB chunks against parent manifest SHA-256)",
    "attempt_ledger": "<attempt_state_dir>/<pair_key>.json (mandatory 0700/0600 persistent ledger for measured mode; never auto-created during evaluation)",
    "wrapper_identity": "ProspectiveWrapperIdentity (explicitly flags historical_prospective_wrapper vs live_capture_assigned)",
}

_REQUIRED_CONTROL_EXEC_TRUE = (
    "compose_config_ok",
    "runtime_identity_verified",
    "runtime_mounts_verified",
    "health_checks_ok",
    "target_get_verified",
    "stop_attempted",
    "stop_succeeded",
    "post_stop_inspect_ok",
)

_REQUIRED_SUPPLEMENTAL_KEYS = frozenset({
    "uploads_files",
    "ownership_mappings_ok",
    "webui_db_row_counts",
    "chroma_components",
    "hot_journal_present",
})


class MeasuredEvidenceError(Exception):
    """Sanitized fail-closed error for measured-evidence loading and verification."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclasses.dataclass(frozen=True)
class ProspectiveWrapperIdentity:
    """Explicit wrapper identity separating historical evidence from newly assigned IDs."""

    observation_id: str
    branch_instance_id: str
    assignment_mode: str  # "historical_prospective_wrapper" | "live_capture_assigned"
    assigned_utc: str
    note: str = ""


@dataclasses.dataclass(frozen=True)
class DerivedCacheSource:
    """Separate private manifest-pinned `ml1-cache-inventory` v1 source (never modifies historical dirs)."""

    derived_dir: Path
    expected_manifest_sha256: str
    inventory_rel: str
    excluded_derived_subdirs: tuple[str, ...] = ()
    excluded_derived_files: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True)
class SeparateArchiveSource:
    """Optional separate manifest-pinned parent directory holding a branch tar archive (e.g. R1 T0 tar)."""

    parent_dir: Path
    expected_manifest_sha256: str
    archive_rel: str
    expected_archive_sha256: str | None = None
    excluded_subdirs: tuple[str, ...] = ()
    excluded_files: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True)
class VerifiedBranchSource:
    """Independent source pointers and external manifest digests for one measured branch."""

    role: str  # "baseline_t0" | "control" | "treatment"
    parent_dir: Path
    expected_parent_manifest_sha256: str
    scan_dir: Path
    expected_scan_manifest_sha256: str
    supplemental_details_rel: str
    cache_audit_rel: str
    wrapper_identity: ProspectiveWrapperIdentity
    execution_record_rel: str | None = None
    large_archive_rel: str | None = None
    expected_large_archive_sha256: str | None = None
    separate_archive: SeparateArchiveSource | None = None
    derived_cache: DerivedCacheSource | None = None
    excluded_parent_subdirs: tuple[str, ...] = ()
    excluded_parent_files: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True)
class MeasuredPairSpec:
    """Complete independent specification for combined load-verify-evaluate measured workflow."""

    pair_id: str
    t0: VerifiedBranchSource
    control: VerifiedBranchSource
    treatment: VerifiedBranchSource
    timing_policy_path: Path
    expected_timing_policy_sha256: str
    expected_registry_path: Path
    expected_registry_file_sha256: str
    expected_registry_canonical_sha256: str
    attempt_state_dir: Path
    evidence_binding: rt.ExperimentEvidenceBinding
    control_binding: rt.ControlBindingSpec | None = None
    t0_qualified: bool = False
    source_immutability_ok: bool = False
    clones_verified: bool = False
    statistical_unit_meta: Mapping[str, Any] | None = None
    over_deletion_evidence: Mapping[str, Any] | None = None
    prior_root_inos: frozenset[int] = rt.KNOWN_PRIOR_ROOT_INOS


def _is_hex64(val: Any) -> bool:
    return isinstance(val, str) and bool(_HEX64_RE.fullmatch(val))


def _is_nonempty_str(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


def _no_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise MeasuredEvidenceError("duplicate_json_key", f"duplicate JSON key detected: {k}")
        out[k] = v
    return out


def _freeze_value(val: Any) -> Any:
    """Recursively freeze parsed JSON structures so public-loader callers cannot mutate verified evidence."""
    if isinstance(val, Mapping):
        return types.MappingProxyType({k: _freeze_value(v) for k, v in val.items()})
    if isinstance(val, list):
        return tuple(_freeze_value(v) for v in val)
    return val


def _json_snapshot(val: Any, *, label: str) -> Any:
    """Copy caller-supplied mapping into an unshared pure JSON-compatible object (rejects NaN/Inf)."""
    if not isinstance(val, Mapping):
        raise MeasuredEvidenceError(f"{label}_not_mapping", f"{label} must be a mapping")
    try:
        raw = json.dumps(val, ensure_ascii=True, allow_nan=False, default=_reject_non_json)
        return json.loads(raw, object_pairs_hook=_no_duplicate_json_keys)
    except MeasuredEvidenceError:
        raise
    except (TypeError, ValueError) as exc:
        raise MeasuredEvidenceError(f"{label}_not_json", f"{label} contains non-JSON or non-finite values") from exc


def _reject_non_json(obj: Any) -> Any:
    raise TypeError(f"non-JSON type: {type(obj).__name__}")


def _validate_rel_posix_path(raw: str) -> str:
    if not isinstance(raw, str) or not raw:
        raise MeasuredEvidenceError("unsafe_manifest_path", "empty manifest path")
    if "\x00" in raw or "\\" in raw or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise MeasuredEvidenceError("unsafe_manifest_path", "control character or backslash in manifest path")
    if raw.startswith("/") or raw.endswith("/"):
        raise MeasuredEvidenceError("unsafe_manifest_path", "absolute or trailing-slash manifest path refused")
    if re.match(r"^[A-Za-z]:", raw):
        raise MeasuredEvidenceError("unsafe_manifest_path", "drive-prefixed manifest path refused")
    parts = raw.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise MeasuredEvidenceError("unsafe_manifest_path", "dot or empty segment in manifest path refused")
    norm = posixpath.normpath(raw)
    if norm != raw or norm == "MANIFEST.sha256" or norm.endswith("/MANIFEST.sha256"):
        raise MeasuredEvidenceError("unsafe_manifest_path", "non-canonical or self-referential manifest path refused")
    return norm


def parse_manifest_text(text: str) -> dict[str, str]:
    """Strictly parse SHA-256 manifest text; reject malformed, unsafe, or duplicate entries."""
    entries: dict[str, str] = {}
    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        if not raw_line:
            continue
        if raw_line.strip() != raw_line:
            raise MeasuredEvidenceError("manifest_malformed_line", f"line {lineno} has leading/trailing whitespace")
        m = re.fullmatch(r"([0-9a-f]{64})  (.+)", raw_line)
        if m is None:
            m = re.fullmatch(r"([0-9a-f]{64}) (\S.+)", raw_line)
        if m is None:
            raise MeasuredEvidenceError("manifest_malformed_line", f"line {lineno} does not match '<64-hex>  <path>'")
        digest, raw_path = m.group(1), m.group(2)
        rel = _validate_rel_posix_path(raw_path)
        if rel in entries:
            raise MeasuredEvidenceError("manifest_duplicate_entry", f"duplicate manifest entry: {rel}")
        entries[rel] = digest
    if not entries:
        raise MeasuredEvidenceError("manifest_empty", "manifest contains zero entries")
    return entries


def _check_real_dir(directory: Path, *, code_prefix: str) -> Path:
    if not isinstance(directory, Path):
        raise MeasuredEvidenceError(f"{code_prefix}_invalid", "expected Path instance")
    if directory.is_symlink():
        raise MeasuredEvidenceError(f"{code_prefix}_symlink_refused", "directory must not be a symlink")
    try:
        st = os.lstat(directory)
    except OSError as exc:
        raise MeasuredEvidenceError(f"{code_prefix}_missing", f"directory unavailable ({exc.errno})") from exc
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise MeasuredEvidenceError(f"{code_prefix}_not_directory", "path is not a real directory")
    return directory.resolve()


def _open_verified_regular_nofollow(root_resolved: Path, rel_path: str) -> int:
    """Open `root_resolved/rel_path` rejecting symlinks in any component beneath `root_resolved`."""
    norm = _validate_rel_posix_path(rel_path)
    cur = root_resolved
    parts = norm.split("/")
    for seg in parts[:-1]:
        cur = cur / seg
        try:
            st = os.lstat(cur)
        except OSError as exc:
            raise MeasuredEvidenceError("evidence_file_missing", f"missing directory component for {norm}") from exc
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise MeasuredEvidenceError("evidence_symlink_refused", f"non-directory or symlink component in {norm}")
    leaf = cur / parts[-1]
    try:
        fd = os.open(str(leaf), os.O_RDONLY | _O_NOFOLLOW)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise MeasuredEvidenceError("evidence_symlink_refused", f"symlink leaf refused: {norm}") from exc
        raise MeasuredEvidenceError("evidence_file_missing", f"cannot open evidence file: {norm}") from exc
    st_f = os.fstat(fd)
    if not stat.S_ISREG(st_f.st_mode):
        os.close(fd)
        raise MeasuredEvidenceError("evidence_not_regular_file", f"evidence entry is not a regular file: {norm}")
    return fd


def _read_fd_bounded(fd: int, *, max_bytes: int, label: str) -> bytes:
    chunks: list[bytes] = []
    total = 0
    try:
        while True:
            chunk = os.read(fd, min(STREAM_CHUNK_BYTES, max_bytes - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise MeasuredEvidenceError("evidence_file_too_large", f"{label} exceeds {max_bytes} byte limit")
            chunks.append(chunk)
    finally:
        os.close(fd)
    return b"".join(chunks)


def read_and_verify_single_file(
    file_path: Path,
    *,
    expected_sha256: str,
    max_bytes: int = MAX_JSON_BYTES,
    label: str = "file",
) -> bytes:
    """Read a standalone file once (no symlink), verify SHA-256 on exact bytes, return buffer."""
    if not _is_hex64(expected_sha256):
        raise MeasuredEvidenceError("expected_sha256_invalid", f"expected SHA-256 invalid for {label}")
    if file_path.is_symlink():
        raise MeasuredEvidenceError("evidence_symlink_refused", f"symlink refused for {label}")
    try:
        fd = os.open(str(file_path), os.O_RDONLY | _O_NOFOLLOW)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise MeasuredEvidenceError("evidence_symlink_refused", f"symlink refused for {label}") from exc
        raise MeasuredEvidenceError("evidence_file_missing", f"cannot open {label}") from exc
    st_f = os.fstat(fd)
    if not stat.S_ISREG(st_f.st_mode):
        os.close(fd)
        raise MeasuredEvidenceError("evidence_not_regular_file", f"{label} is not a regular file")
    raw = _read_fd_bounded(fd, max_bytes=max_bytes, label=label)
    actual = hashlib.sha256(raw).hexdigest()
    if actual != expected_sha256:
        raise MeasuredEvidenceError("evidence_sha256_mismatch", f"SHA-256 mismatch for {label}")
    return raw


def verify_manifest_raw_bytes(
    manifest_path: Path,
    *,
    expected_manifest_sha256: str,
) -> tuple[bytes, dict[str, str]]:
    """Read MANIFEST.sha256 once, verify against external expected SHA-256, and parse strictly."""
    if not _is_hex64(expected_manifest_sha256):
        raise MeasuredEvidenceError("expected_manifest_sha256_missing_or_invalid", "external lowercase 64-hex manifest digest required")
    raw = read_and_verify_single_file(
        manifest_path,
        expected_sha256=expected_manifest_sha256,
        max_bytes=MAX_MANIFEST_BYTES,
        label="MANIFEST.sha256",
    )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MeasuredEvidenceError("manifest_not_utf8", "MANIFEST.sha256 is not valid UTF-8") from exc
    return raw, parse_manifest_text(text)


def read_verified_json_once(
    root_resolved: Path,
    rel_path: str,
    manifest_entries: Mapping[str, str],
    *,
    max_bytes: int = MAX_JSON_BYTES,
) -> tuple[dict[str, Any], str]:
    """Single-read JSON loader: read bytes once -> verify SHA-256 -> parse ONLY verified bytes."""
    norm = _validate_rel_posix_path(rel_path)
    if norm not in manifest_entries:
        raise MeasuredEvidenceError("uncovered_manifest_file", f"file not listed in manifest: {norm}")
    fd = _open_verified_regular_nofollow(root_resolved, norm)
    raw = _read_fd_bounded(fd, max_bytes=max_bytes, label=norm)
    actual = hashlib.sha256(raw).hexdigest()
    if actual != manifest_entries[norm]:
        raise MeasuredEvidenceError("file_sha256_mismatch", f"verified byte buffer digest mismatch for {norm}")
    try:
        parsed = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicate_json_keys)
    except MeasuredEvidenceError:
        raise
    except (ValueError, UnicodeDecodeError) as exc:
        raise MeasuredEvidenceError("evidence_json_invalid", f"invalid JSON in {norm}") from exc
    if not isinstance(parsed, dict):
        raise MeasuredEvidenceError("evidence_json_not_object", f"expected JSON object in {norm}")
    return parsed, actual


def verify_large_file_stream(
    root_resolved: Path,
    rel_path: str,
    manifest_entries: Mapping[str, str],
    *,
    expected_sha256: str | None = None,
) -> tuple[int, str]:
    """Stream a large archive in 1 MiB chunks without loading it into RAM."""
    norm = _validate_rel_posix_path(rel_path)
    if norm not in manifest_entries:
        raise MeasuredEvidenceError("uncovered_manifest_file", f"archive not listed in manifest: {norm}")
    if expected_sha256 is not None and (not _is_hex64(expected_sha256) or expected_sha256 != manifest_entries[norm]):
        raise MeasuredEvidenceError("archive_expected_sha256_mismatch", f"archive digest mismatch vs external pin: {norm}")
    fd = _open_verified_regular_nofollow(root_resolved, norm)
    h = hashlib.sha256()
    total = 0
    try:
        while True:
            chunk = os.read(fd, STREAM_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            h.update(chunk)
    finally:
        os.close(fd)
    actual = h.hexdigest()
    if actual != manifest_entries[norm]:
        raise MeasuredEvidenceError("archive_sha256_mismatch", f"streamed archive SHA-256 mismatch: {norm}")
    return total, actual


def load_and_verify_scan_dir(
    scan_dir: Path,
    *,
    expected_scan_manifest_sha256: str,
) -> dict[str, Any]:
    """Verify nested scan MANIFEST.sha256 against external pin, reject uncovered files, parse verified bytes once."""
    resolved = _check_real_dir(scan_dir, code_prefix="scan_dir")
    _m_raw, entries = verify_manifest_raw_bytes(
        scan_dir / "MANIFEST.sha256",
        expected_manifest_sha256=expected_scan_manifest_sha256,
    )
    if set(entries.keys()) != REQUIRED_SCAN_FILES:
        raise MeasuredEvidenceError(
            "scan_manifest_coverage_mismatch",
            f"expected exactly {sorted(REQUIRED_SCAN_FILES)} in scan manifest, got {sorted(entries.keys())}",
        )
    # Check physical directory contents: zero symlinks, zero subdirs, zero uncovered files.
    on_disk: set[str] = set()
    for child in sorted(resolved.iterdir()):
        st = os.lstat(child)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise MeasuredEvidenceError("scan_dir_unexpected_entry_type", f"unexpected non-regular entry in scan_dir: {child.name}")
        if child.name == "MANIFEST.sha256":
            continue
        on_disk.add(child.name)
    uncovered = sorted(on_disk - set(entries.keys()))
    missing = sorted(set(entries.keys()) - on_disk)
    if uncovered:
        raise MeasuredEvidenceError("scan_dir_uncovered_files", f"uncovered files in scan_dir: {','.join(uncovered)}")
    if missing:
        raise MeasuredEvidenceError("scan_dir_missing_files", f"missing files in scan_dir: {','.join(missing)}")

    summary, sum_sha = read_verified_json_once(resolved, "summary.json", entries)
    observations, obs_sha = read_verified_json_once(resolved, "observations.json", entries)
    details, det_sha = read_verified_json_once(resolved, "details.json", entries)
    return {
        "scan_manifest_sha256": expected_scan_manifest_sha256,
        "summary": summary,
        "observations": observations,
        "details": details,
        "verified_file_sha256s": {
            "summary.json": sum_sha,
            "observations.json": obs_sha,
            "details.json": det_sha,
        },
    }


def verify_parent_manifest_inventory(
    parent_dir: Path,
    *,
    expected_parent_manifest_sha256: str,
    required_files: Sequence[str],
    excluded_subdirs: Sequence[str] = (),
    excluded_files: Sequence[str] = (),
) -> tuple[Path, dict[str, str]]:
    """Verify parent MANIFEST.sha256 against external pin and check coverage with explicit exclusions only."""
    resolved = _check_real_dir(parent_dir, code_prefix="parent_dir")
    _m_raw, entries = verify_manifest_raw_bytes(
        parent_dir / "MANIFEST.sha256",
        expected_manifest_sha256=expected_parent_manifest_sha256,
    )
    norm_required = [_validate_rel_posix_path(r) for r in required_files]
    missing_req = sorted(r for r in norm_required if r not in entries)
    if missing_req:
        raise MeasuredEvidenceError("parent_manifest_missing_required", f"required files absent from parent manifest: {','.join(missing_req)}")

    excl_dirs = {_validate_rel_posix_path(d) for d in excluded_subdirs}
    excl_files = {_validate_rel_posix_path(f) for f in excluded_files}

    # Walk parent_dir top-level and subdirs (without following symlinks) to catch unexpected uncovered files.
    uncovered: list[str] = []
    for root_str, dirnames, filenames in os.walk(str(resolved), followlinks=False):
        rel_root = os.path.relpath(root_str, str(resolved))
        rel_root_posix = "" if rel_root == "." else rel_root.replace(os.sep, "/")
        # Prune explicitly excluded subdirs (e.g., nested scan dirs verified separately & noncache copies).
        kept_dirs: list[str] = []
        for dn in sorted(dirnames):
            cand = f"{rel_root_posix}/{dn}" if rel_root_posix else dn
            st = os.lstat(os.path.join(root_str, dn))
            if stat.S_ISLNK(st.st_mode):
                if cand not in excl_dirs:
                    raise MeasuredEvidenceError("parent_dir_symlink_refused", f"unexpected symlink directory: {cand}")
                continue
            if cand in excl_dirs:
                continue
            kept_dirs.append(dn)
        dirnames[:] = kept_dirs
        for fn in sorted(filenames):
            cand = f"{rel_root_posix}/{fn}" if rel_root_posix else fn
            if cand == "MANIFEST.sha256" or cand in excl_files:
                continue
            st_f = os.lstat(os.path.join(root_str, fn))
            if stat.S_ISLNK(st_f.st_mode):
                raise MeasuredEvidenceError("parent_dir_symlink_refused", f"unexpected symlink file: {cand}")
            if not stat.S_ISREG(st_f.st_mode):
                raise MeasuredEvidenceError("parent_dir_unexpected_entry_type", f"non-regular file in parent_dir: {cand}")
            if cand not in entries:
                uncovered.append(cand)
    if uncovered:
        raise MeasuredEvidenceError("parent_dir_uncovered_files", f"uncovered files in parent_dir: {','.join(sorted(uncovered))}")
    return resolved, entries


def _validate_wrapper_identity(w: Any, *, expected_role: str) -> None:
    if not isinstance(w, ProspectiveWrapperIdentity):
        raise MeasuredEvidenceError("wrapper_identity_missing", f"ProspectiveWrapperIdentity required for {expected_role}")
    if not _is_nonempty_str(w.observation_id) or not _is_nonempty_str(w.branch_instance_id):
        raise MeasuredEvidenceError("wrapper_identity_incomplete", f"missing observation_id or branch_instance_id for {expected_role}")
    if w.assignment_mode not in VALID_WRAPPER_MODES:
        raise MeasuredEvidenceError("wrapper_identity_invalid_mode", f"invalid assignment_mode for {expected_role}")
    if not _is_nonempty_str(w.assigned_utc):
        raise MeasuredEvidenceError("wrapper_identity_missing_utc", f"missing assigned_utc for {expected_role}")


def _validate_supplemental_dict(supp: Mapping[str, Any], *, role: str) -> None:
    missing = sorted(_REQUIRED_SUPPLEMENTAL_KEYS - set(supp.keys()))
    if missing:
        raise MeasuredEvidenceError("supplemental_missing_keys", f"{role} supplemental JSON missing keys: {','.join(missing)}")
    if not isinstance(supp["hot_journal_present"], bool):
        raise MeasuredEvidenceError("supplemental_invalid_hot_journal", f"{role} hot_journal_present must be bool")
    for k in ("uploads_files", "ownership_mappings_ok", "webui_db_row_counts", "chroma_components"):
        if not isinstance(supp[k], Mapping):
            raise MeasuredEvidenceError("supplemental_invalid_section", f"{role} supplemental {k} must be mapping")


def _is_nonneg_int(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, int) and val >= 0


def _reject_synthetic_or_non_measured_declarations(doc: Any, *, doc_label: str) -> None:
    """Recursively reject explicit synthetic/non-experimental declarations without blocking absent legacy keys.

    Does NOT reject canary registry identity fields such as `synthetic_user_id` or
    `synthetic_document_id`, because real Open WebUI experiments use synthetic canaries.
    """
    bool_must_be_false = frozenset({
        "synthetic_only",
        "not_experimental_results",
        "simulated_only",
        "allow_synthetic",
        "allow_synthetic_policy",
    })

    def _walk(node: Any) -> None:
        if isinstance(node, Mapping):
            for k, v in node.items():
                if k in bool_must_be_false:
                    if v is not False:
                        raise MeasuredEvidenceError(
                            "synthetic_declaration_refused",
                            f"{doc_label} declares non-measured flag '{k}'={v!r}",
                        )
                elif k == "evidence_origin":
                    if v != "measured":
                        raise MeasuredEvidenceError(
                            "synthetic_declaration_refused",
                            f"{doc_label} declares non-measured evidence_origin={v!r}",
                        )
                elif k == "source_kind" and isinstance(v, str) and "synthetic" in v.lower():
                    raise MeasuredEvidenceError(
                        "synthetic_declaration_refused",
                        f"{doc_label} declares synthetic source_kind={v!r}",
                    )
                else:
                    _walk(v)
        elif isinstance(node, (list, tuple)):
            for item in node:
                _walk(item)

    _walk(doc)


def _normalize_cache_audit(raw_cache: Mapping[str, Any], *, role: str) -> tuple[dict[str, Any], list[str]]:
    """Strictly validate cache evidence; fail closed on malformed/contradictory data, keep missing maps honest."""
    warnings: list[str] = []
    if not isinstance(raw_cache, Mapping):
        raise MeasuredEvidenceError("cache_audit_malformed", f"{role} cache audit must be a mapping")
    if "status" not in raw_cache or "marker_hits" not in raw_cache:
        raise MeasuredEvidenceError("cache_audit_missing_keys", f"{role} cache audit missing status or marker_hits")
    status = raw_cache.get("status")
    hits = raw_cache.get("marker_hits")
    if status not in ("clean", "contaminated", "inconclusive"):
        raise MeasuredEvidenceError("cache_audit_invalid_status", f"{role} cache audit status invalid")
    if hits is None:
        if status == "clean":
            raise MeasuredEvidenceError("cache_audit_missing_marker_hits_for_clean", f"{role} clean cache audit requires integer marker_hits")
    elif not _is_nonneg_int(hits):
        raise MeasuredEvidenceError("cache_audit_invalid_marker_hits", f"{role} cache audit marker_hits invalid")
    elif hits > 0 and status == "clean":
        raise MeasuredEvidenceError("cache_audit_contradictory", f"{role} cache audit reports clean with marker_hits > 0")

    rhbk = raw_cache.get("raw_hits_by_kind")
    if rhbk is not None:
        if not isinstance(rhbk, Mapping) or any(not isinstance(rk, str) or not _is_nonneg_int(rv) for rk, rv in rhbk.items()):
            raise MeasuredEvidenceError("cache_audit_invalid_raw_hits", f"{role} cache audit raw_hits_by_kind malformed")
        neg_hits = int(rhbk.get("negative_control", 0))
        total_raw = sum(int(rv) for rv in rhbk.values())
        if neg_hits > 0 and status == "clean":
            raise MeasuredEvidenceError("cache_audit_contradictory", f"{role} cache audit reports clean with negative_control hits")
        if total_raw > 0 and status == "clean":
            raise MeasuredEvidenceError("cache_audit_contradictory", f"{role} cache audit reports clean with nonzero raw_hits_by_kind")
        if hits is not None and total_raw != int(hits):
            raise MeasuredEvidenceError(
                "cache_audit_raw_hits_sum_mismatch",
                f"{role} cache audit sum(raw_hits_by_kind)={total_raw} != marker_hits={hits}",
            )

    neg_clean_raw = raw_cache.get("negative_control_clean")
    if neg_clean_raw is not None:
        if not isinstance(neg_clean_raw, bool):
            raise MeasuredEvidenceError("cache_audit_invalid_negative_control_clean", f"{role} cache audit negative_control_clean must be bool or null")
        if neg_clean_raw is True and isinstance(rhbk, Mapping) and int(rhbk.get("negative_control", 0)) > 0:
            raise MeasuredEvidenceError("cache_audit_contradictory", f"{role} cache audit negative_control_clean=True contradicts negative_control hits")
        if neg_clean_raw is False and status == "clean":
            raise MeasuredEvidenceError("cache_audit_contradictory", f"{role} cache audit reports clean with negative_control_clean=False")

    declared_fc: int | None = None
    for ck in ("files_count", "cache_files_audited"):
        if ck in raw_cache and raw_cache.get(ck) is not None:
            cv = raw_cache.get(ck)
            if not _is_nonneg_int(cv):
                raise MeasuredEvidenceError("cache_audit_invalid_count", f"{role} cache audit {ck} invalid")
            if declared_fc is not None and declared_fc != int(cv):
                raise MeasuredEvidenceError("cache_audit_conflicting_counts", f"{role} cache audit has conflicting file counts")
            declared_fc = int(cv)

    declared_sc: int | None = None
    for ck in ("symlinks_count", "cache_symlinks_audited"):
        if ck in raw_cache and raw_cache.get(ck) is not None:
            cv = raw_cache.get(ck)
            if not _is_nonneg_int(cv):
                raise MeasuredEvidenceError("cache_audit_invalid_count", f"{role} cache audit {ck} invalid")
            if declared_sc is not None and declared_sc != int(cv):
                raise MeasuredEvidenceError("cache_audit_conflicting_counts", f"{role} cache audit has conflicting symlink counts")
            declared_sc = int(cv)

    declared_bytes: int | None = None
    for ck in ("total_bytes", "cache_bytes_audited"):
        if ck in raw_cache and raw_cache.get(ck) is not None:
            cv = raw_cache.get(ck)
            if not _is_nonneg_int(cv):
                raise MeasuredEvidenceError("cache_audit_invalid_count", f"{role} cache audit {ck} invalid")
            if declared_bytes is not None and declared_bytes != int(cv):
                raise MeasuredEvidenceError("cache_audit_conflicting_counts", f"{role} cache audit has conflicting total bytes")
            declared_bytes = int(cv)

    for ak in (
        "missing_files", "missing_files_count",
        "extra_files", "extra_files_count",
        "missing_links", "missing_links_count",
        "extra_links", "extra_links_count",
        "escaping_symlinks",
        "mismatches", "sha256_mismatches", "symlink_target_mismatches",
        "unsupported_entries",
    ):
        if ak in raw_cache and raw_cache.get(ak) is not None:
            av = raw_cache.get(ak)
            if not _is_nonneg_int(av):
                raise MeasuredEvidenceError("cache_audit_invalid_count", f"{role} cache audit {ak} invalid")
            if int(av) > 0 and status == "clean":
                raise MeasuredEvidenceError("cache_audit_contradictory", f"{role} cache audit reports clean with {ak} > 0")

    if "coverage_complete" in raw_cache and not isinstance(raw_cache.get("coverage_complete"), bool):
        raise MeasuredEvidenceError("cache_audit_invalid_coverage_flag", f"{role} cache audit coverage_complete must be bool")

    files_raw = raw_cache.get("files_sha256")
    if files_raw is not None:
        if not isinstance(files_raw, Mapping):
            raise MeasuredEvidenceError("cache_audit_invalid_files_map", f"{role} cache audit files_sha256 must be mapping")
        for fk, fv in files_raw.items():
            if not ci._is_safe_rel_path(fk):
                raise MeasuredEvidenceError("cache_audit_unsafe_path", f"{role} cache audit files_sha256 contains unsafe key")
            if not _is_hex64(fv):
                raise MeasuredEvidenceError("cache_audit_invalid_sha256", f"{role} cache audit files_sha256 has non-SHA-256 value")
        if declared_fc is not None and len(files_raw) != declared_fc:
            raise MeasuredEvidenceError("cache_audit_count_mismatch", f"{role} cache audit files_sha256 count != declared files_count")
        if declared_bytes is not None and len(files_raw) == 0 and declared_bytes > 0:
            raise MeasuredEvidenceError("cache_audit_count_mismatch", f"{role} cache audit empty files_sha256 contradicts total_bytes > 0")

    sym_raw = raw_cache.get("symlinks")
    if sym_raw is not None:
        if not isinstance(sym_raw, Mapping):
            raise MeasuredEvidenceError("cache_audit_invalid_symlinks_map", f"{role} cache audit symlinks must be mapping")
        for sk, sv in sym_raw.items():
            if not ci._is_safe_rel_path(sk):
                raise MeasuredEvidenceError("cache_audit_unsafe_path", f"{role} cache audit symlinks contains unsafe key")
            if not isinstance(sv, str) or not sv or "\x00" in sv:
                raise MeasuredEvidenceError("cache_audit_invalid_symlink_target", f"{role} cache audit symlinks target invalid")
        if declared_sc is not None and len(sym_raw) != declared_sc:
            raise MeasuredEvidenceError("cache_audit_count_mismatch", f"{role} cache audit symlinks count != declared symlinks_count")

    if files_raw is not None and sym_raw is not None and (set(files_raw) & set(sym_raw)):
        raise MeasuredEvidenceError("cache_audit_path_type_collision", f"{role} cache audit path listed as both file and symlink")

    out: dict[str, Any] = dict(raw_cache)
    if out.get("files_sha256") is None:
        warnings.append(f"{role}:cache_per_file_map_unavailable_historical_summary")
        out["files_sha256"] = None
    elif len(out["files_sha256"]) == 0 and declared_fc is None:
        warnings.append(f"{role}:cache_empty_files_map_unconfirmed_without_count")
    if out.get("symlinks") is None:
        warnings.append(f"{role}:cache_symlinks_map_unavailable_historical_summary")
        out["symlinks"] = None
    elif len(out["symlinks"]) == 0 and declared_sc is None:
        warnings.append(f"{role}:cache_empty_symlinks_map_unconfirmed_without_count")
    return out, warnings


def _reconcile_marker_observations(
    historical_cache_raw: Mapping[str, Any],
    inv_doc: Mapping[str, Any],
    *,
    role: str,
) -> dict[str, Any]:
    """Preserve historical and derived marker observations separately and classify agreement fail-closed."""
    h_status = historical_cache_raw.get("status")
    h_hits = historical_cache_raw.get("marker_hits")
    h_rhbk = historical_cache_raw.get("raw_hits_by_kind")
    h_neg_clean = historical_cache_raw.get("negative_control_clean")
    h_cov = historical_cache_raw.get("coverage_complete")
    h_prefix = historical_cache_raw.get("cache_prefix")

    d_performed = bool(inv_doc.get("marker_scan_performed"))
    d_status = inv_doc.get("status")
    d_hits = inv_doc.get("marker_hits")
    d_rhbk = inv_doc.get("raw_hits_by_kind")
    d_neg_clean = inv_doc.get("negative_control_clean")
    d_prefix = inv_doc.get("cache_prefix")
    d_excl = list(inv_doc.get("excluded_areas") or [])

    hist_obs: dict[str, Any] = {
        "source": "verified_historical_summary",
        "status": h_status,
        "marker_hits": h_hits,
        "raw_hits_by_kind": dict(h_rhbk) if isinstance(h_rhbk, Mapping) else None,
        "negative_control_clean": h_neg_clean,
        "coverage_complete": h_cov,
        "cache_prefix": h_prefix,
    }
    der_obs: dict[str, Any] = {
        "source": inv_doc.get("derivation_mode"),
        "marker_scan_performed": d_performed,
        "status": d_status,
        "marker_hits": d_hits,
        "raw_hits_by_kind": dict(d_rhbk) if isinstance(d_rhbk, Mapping) else None,
        "negative_control_clean": d_neg_clean,
        "coverage_complete": inv_doc.get("coverage_complete"),
        "cache_prefix": d_prefix,
        "excluded_areas": d_excl,
        "registry_file_sha256": inv_doc.get("registry_file_sha256"),
        "registry_canonical_sha256": inv_doc.get("registry_canonical_sha256"),
        "scanner_code_sha256": inv_doc.get("scanner_code_sha256"),
        "scanner_module_name": inv_doc.get("scanner_module_name"),
        "derived_utc": inv_doc.get("derived_utc"),
    }

    h_neg_pos = isinstance(h_rhbk, Mapping) and int(h_rhbk.get("negative_control", 0)) > 0
    d_neg_pos = isinstance(d_rhbk, Mapping) and int(d_rhbk.get("negative_control", 0)) > 0
    h_untyped_contam = (h_status == "contaminated" and h_rhbk is None and h_neg_clean is not True)
    warnings: list[str] = []

    # Case 1: Derived inventory did NOT perform marker scanning (keep historical honestly).
    if not d_performed:
        if h_neg_pos or h_neg_clean is False or h_untyped_contam:
            recon = "contaminated_negative_control"
            warnings.append(f"{role}:cache_marker_negative_control_contamination")
        else:
            recon = "derived_not_scanned_markers_from_historical"
            warnings.append(f"{role}:cache_map_derived_retrospectively_markers_from_historical_summary")
        return {
            "reconciliation": recon,
            "effective_status": h_status,
            "effective_marker_hits": h_hits,
            "effective_raw_hits_by_kind": dict(h_rhbk) if isinstance(h_rhbk, Mapping) else None,
            "effective_negative_control_clean": h_neg_clean,
            "hits_source": "verified_historical_summary",
            "historical_marker_observation": hist_obs,
            "derived_marker_observation": der_obs,
            "warnings": warnings,
        }

    h_rhbk_cmp = dict(h_rhbk) if isinstance(h_rhbk, Mapping) else None
    d_rhbk_cmp = dict(d_rhbk) if isinstance(d_rhbk, Mapping) else None
    exact_match = (
        h_status == d_status
        and h_hits == d_hits
        and (
            h_rhbk_cmp == d_rhbk_cmp
            or (h_hits == 0 and d_hits == 0 and h_rhbk_cmp is None)
        )
    )

    # Case 2: Negative-control contamination takes highest precedence (never masked!).
    if h_neg_pos or d_neg_pos or h_neg_clean is False or d_neg_clean is False or h_untyped_contam:
        warnings.append(f"{role}:cache_marker_negative_control_contamination")
        if not exact_match:
            warnings.append(f"{role}:cache_marker_disagreement_historical_vs_derived")
        return {
            "reconciliation": "contaminated_negative_control",
            "effective_status": "contaminated",
            "effective_marker_hits": d_hits if exact_match else None,
            "effective_raw_hits_by_kind": d_rhbk_cmp if exact_match else None,
            "effective_negative_control_clean": False,
            "hits_source": "reconciled_negative_control_precedence",
            "historical_marker_observation": hist_obs,
            "derived_marker_observation": der_obs,
            "warnings": warnings,
        }

    # Case 3: Declared methodology or coverage difference (partial cache scan or prefix mismatch).
    if h_cov is False or (h_prefix is not None and h_prefix != d_prefix) or bool(d_excl):
        warnings.append(f"{role}:cache_marker_methodology_or_coverage_difference")
        any_pos = (
            h_status == "contaminated"
            or d_status == "contaminated"
            or (isinstance(h_hits, int) and h_hits > 0)
            or (isinstance(d_hits, int) and d_hits > 0)
        )
        return {
            "reconciliation": "methodology_or_coverage_difference",
            "effective_status": "contaminated" if any_pos else "inconclusive",
            "effective_marker_hits": None,
            "effective_raw_hits_by_kind": None,
            "effective_negative_control_clean": None,
            "hits_source": "unresolved_methodology_or_coverage_difference",
            "historical_marker_observation": hist_obs,
            "derived_marker_observation": der_obs,
            "warnings": warnings,
        }

    # Case 4: Historical observation missing/incomplete (never silently overwritten as eligible).
    if h_status == "inconclusive" or h_hits is None:
        warnings.append(f"{role}:cache_marker_historical_incomplete_not_overwritten")
        d_pos = d_status == "contaminated" or (isinstance(d_hits, int) and d_hits > 0)
        return {
            "reconciliation": "incomplete_historical",
            "effective_status": "contaminated" if d_pos else "inconclusive",
            "effective_marker_hits": None,
            "effective_raw_hits_by_kind": None,
            "effective_negative_control_clean": None,
            "hits_source": "incomplete_historical_preserved_with_derived",
            "historical_marker_observation": hist_obs,
            "derived_marker_observation": der_obs,
            "warnings": warnings,
        }

    # Case 5: Two complete observations disagree -> fail closed (inconclusive, never silent overwrite).
    if not exact_match:
        warnings.append(f"{role}:cache_marker_disagreement_historical_vs_derived")
        return {
            "reconciliation": "disagreement",
            "effective_status": "inconclusive",
            "effective_marker_hits": None,
            "effective_raw_hits_by_kind": None,
            "effective_negative_control_clean": None,
            "hits_source": "unresolved_disagreement_historical_vs_derived",
            "historical_marker_observation": hist_obs,
            "derived_marker_observation": der_obs,
            "warnings": warnings,
        }

    # Case 6: Exact clean agreement (0 == 0).
    if h_status == "clean" and d_status == "clean" and h_hits == 0 and d_hits == 0:
        return {
            "reconciliation": "matched_clean",
            "effective_status": "clean",
            "effective_marker_hits": 0,
            "effective_raw_hits_by_kind": d_rhbk_cmp,
            "effective_negative_control_clean": True,
            "hits_source": "matched_historical_and_derived",
            "historical_marker_observation": hist_obs,
            "derived_marker_observation": der_obs,
            "warnings": warnings,
        }

    # Case 7: Exact positive agreement (k == k > 0, non-negative-control kinds).
    warnings.append(f"{role}:cache_marker_matched_positive_hits")
    return {
        "reconciliation": "matched_positive",
        "effective_status": "contaminated",
        "effective_marker_hits": d_hits,
        "effective_raw_hits_by_kind": d_rhbk_cmp,
        "effective_negative_control_clean": True,
        "hits_source": "matched_historical_and_derived",
        "historical_marker_observation": hist_obs,
        "derived_marker_observation": der_obs,
        "warnings": warnings,
    }


def _load_and_merge_derived_cache(
    derived_src: DerivedCacheSource,
    *,
    role: str,
    branch_archive_sha256: str | None,
    historical_cache_raw: Mapping[str, Any],
    expected_registry_file_sha256: str | None = None,
    expected_registry_canonical_sha256: str | None = None,
) -> tuple[dict[str, Any], dict[str, str], list[str]]:
    """Verify a separate manifest-pinned `ml1-cache-inventory` v1 and reconcile with summary metadata."""
    if not isinstance(derived_src, DerivedCacheSource):
        raise MeasuredEvidenceError("derived_cache_source_invalid", f"{role} invalid DerivedCacheSource")
    if branch_archive_sha256 is None:
        raise MeasuredEvidenceError("derived_cache_missing_branch_archive", f"{role} derived cache requires streamed branch archive verification")
    d_resolved, d_entries = verify_parent_manifest_inventory(
        derived_src.derived_dir,
        expected_parent_manifest_sha256=derived_src.expected_manifest_sha256,
        required_files=[derived_src.inventory_rel],
        excluded_subdirs=derived_src.excluded_derived_subdirs,
        excluded_files=derived_src.excluded_derived_files,
    )
    inv_doc, inv_sha = read_verified_json_once(d_resolved, derived_src.inventory_rel, d_entries, max_bytes=MAX_JSON_BYTES * 2)
    _reject_synthetic_or_non_measured_declarations(inv_doc, doc_label=f"{role}:derived_cache_inventory")

    # Require independent registry pins whenever the derived inventory performed marker scanning.
    if inv_doc.get("marker_scan_performed") is True:
        if not _is_hex64(expected_registry_file_sha256) or not _is_hex64(expected_registry_canonical_sha256):
            raise MeasuredEvidenceError(
                "derived_cache_registry_provenance_missing",
                f"{role} marker-scanned derived cache requires independent registry file and canonical SHA-256 pins",
            )

    inv_ok, inv_errs = ci.validate_cache_inventory_doc(
        inv_doc,
        expected_archive_sha256=branch_archive_sha256,
        expected_role=role,
        expected_registry_file_sha256=expected_registry_file_sha256,
        expected_registry_canonical_sha256=expected_registry_canonical_sha256,
        require_unredacted=True,
    )
    if not inv_ok:
        raise MeasuredEvidenceError("derived_cache_inventory_invalid", f"{role} derived cache inventory invalid: {','.join(inv_errs)}")
    if inv_doc.get("coverage_complete") is not True:
        raise MeasuredEvidenceError("derived_cache_inventory_incomplete", f"{role} derived cache inventory coverage_complete is not True")

    # Cross-check counts and bytes against the verified historical cache summary when present.
    for ck in ("files_count", "symlinks_count", "total_bytes"):
        if ck in historical_cache_raw and historical_cache_raw.get(ck) is not None:
            hv = historical_cache_raw.get(ck)
            if not _is_nonneg_int(hv) or int(hv) != int(inv_doc[ck]):
                raise MeasuredEvidenceError(
                    "derived_cache_summary_mismatch",
                    f"{role} derived cache {ck}={inv_doc[ck]} disagrees with verified summary {hv}",
                )

    recon = _reconcile_marker_observations(historical_cache_raw, inv_doc, role=role)
    warnings = list(recon["warnings"])

    merged: dict[str, Any] = {
        "status": recon["effective_status"],
        "marker_hits": recon["effective_marker_hits"],
        "raw_hits_by_kind": recon["effective_raw_hits_by_kind"],
        "negative_control_clean": recon["effective_negative_control_clean"],
        "marker_observation_reconciliation": recon["reconciliation"],
        "historical_marker_observation": recon["historical_marker_observation"],
        "derived_marker_observation": recon["derived_marker_observation"],
        "files_count": inv_doc["files_count"],
        "symlinks_count": inv_doc["symlinks_count"],
        "total_bytes": inv_doc["total_bytes"],
        "escaping_symlinks": inv_doc["escaping_symlinks"],
        "unsupported_entries": inv_doc["unsupported_entries"],
        "coverage_complete": inv_doc["coverage_complete"],
        "files_sha256": dict(inv_doc["files_sha256"]),
        "symlinks": dict(inv_doc["symlinks"]),
        "cache_map_source": inv_doc["derivation_mode"],
        "cache_map_derived_utc": inv_doc["derived_utc"],
        "cache_source_archive_sha256": inv_doc["source_archive_sha256"],
        "cache_prefix": inv_doc.get("cache_prefix"),
        "excluded_areas": list(inv_doc.get("excluded_areas") or []),
        "registry_file_sha256": inv_doc.get("registry_file_sha256"),
        "registry_canonical_sha256": inv_doc.get("registry_canonical_sha256"),
        "scanner_code_sha256": inv_doc.get("scanner_code_sha256"),
        "scanner_module_name": inv_doc.get("scanner_module_name"),
        "marker_hits_source": recon["hits_source"],
        "marker_scan_performed_during_derivation": bool(inv_doc.get("marker_scan_performed")),
        "derived_cache_manifest_sha256": derived_src.expected_manifest_sha256,
        "derived_cache_inventory_sha256": inv_sha,
    }
    norm, norm_warnings = _normalize_cache_audit(merged, role=role)
    digests = {
        "derived_cache_manifest_sha256": derived_src.expected_manifest_sha256,
        "derived_cache_inventory_sha256": inv_sha,
    }
    return norm, digests, warnings + norm_warnings


def _validate_control_execution_record(ctrl_exec: Any) -> None:
    """Fail-closed sanity validation for a verified control branch execution JSON."""
    if not isinstance(ctrl_exec, Mapping):
        raise MeasuredEvidenceError("control_execution_record_invalid", "control execution record must be an object")
    if not _is_nonempty_str(ctrl_exec.get("run_id")):
        raise MeasuredEvidenceError("control_execution_record_invalid", "control execution record missing run_id")
    if ctrl_exec.get("branch_role") != "control":
        raise MeasuredEvidenceError("control_execution_record_invalid", "control execution branch_role must be 'control'")
    if ctrl_exec.get("completed") is not True or ctrl_exec.get("interrupted") is not False:
        raise MeasuredEvidenceError("control_execution_record_invalid", "control execution must be completed and not interrupted")
    d_sent = ctrl_exec.get("delete_requests_sent")
    if isinstance(d_sent, bool) or not isinstance(d_sent, int) or d_sent != 0:
        raise MeasuredEvidenceError("control_execution_record_invalid", "control execution delete_requests_sent must be 0")
    rd = ctrl_exec.get("rejection_details")
    if ctrl_exec.get("rejection_reason") is not None or not isinstance(rd, (list, tuple)) or len(rd) != 0:
        raise MeasuredEvidenceError("control_execution_record_invalid", "control execution has rejection metadata")
    us = ctrl_exec.get("unclosed_spans")
    if not isinstance(us, (list, tuple)) or len(us) != 0:
        raise MeasuredEvidenceError("control_execution_record_invalid", "control execution has unclosed timing spans")
    for bf in _REQUIRED_CONTROL_EXEC_TRUE:
        if ctrl_exec.get(bf) is not True:
            raise MeasuredEvidenceError("control_execution_record_invalid", f"control execution safety check failed: {bf}")
    if ctrl_exec.get("version_verified") != "0.13.5":
        raise MeasuredEvidenceError("control_execution_record_invalid", "control execution version_verified mismatch")
    if ctrl_exec.get("state_after_stop") != "exited" or ctrl_exec.get("running_after_stop") is not False:
        raise MeasuredEvidenceError("control_execution_record_invalid", "control execution not cleanly exited after stop")
    ec = ctrl_exec.get("exit_code_after_stop")
    if isinstance(ec, bool) or not isinstance(ec, int) or ec != 0:
        raise MeasuredEvidenceError("control_execution_record_invalid", "control execution exit_code_after_stop must be 0")
    if ctrl_exec.get("oom_killed") is not False or ctrl_exec.get("cleanup_status") != "stopped_cleanly":
        raise MeasuredEvidenceError("control_execution_record_invalid", "control execution OOMKilled or cleanup invalid")
    if ctrl_exec.get("below_hard_floor_after_op") is not False:
        raise MeasuredEvidenceError("control_execution_record_invalid", "control execution fell below hard disk floor")
    if not isinstance(ctrl_exec.get("timing"), Mapping):
        raise MeasuredEvidenceError("control_execution_record_invalid", "control execution record missing timing")


def _load_verified_branch_internal(
    src: VerifiedBranchSource,
    *,
    expected_registry_file_sha256: str | None = None,
    expected_registry_canonical_sha256: str | None = None,
) -> dict[str, Any]:
    """Internal single-read branch loader returning unshared mutable dicts strictly for local evaluation."""
    if not isinstance(src, VerifiedBranchSource) or src.role not in VALID_ROLES:
        raise MeasuredEvidenceError("branch_source_invalid", "invalid VerifiedBranchSource or role")
    _validate_wrapper_identity(src.wrapper_identity, expected_role=src.role)

    # Ensure scan_dir is explicitly excluded from parent walk only when nested inside parent_dir.
    p_res = _check_real_dir(src.parent_dir, code_prefix="parent_dir")
    s_res = _check_real_dir(src.scan_dir, code_prefix="scan_dir")
    excl_dirs = list(src.excluded_parent_subdirs)
    try:
        nested_rel = s_res.relative_to(p_res).as_posix()
        if nested_rel not in excl_dirs and nested_rel != ".":
            excl_dirs.append(nested_rel)
    except ValueError:
        pass

    required_parent = [src.supplemental_details_rel, src.cache_audit_rel]
    if src.execution_record_rel is not None:
        required_parent.append(src.execution_record_rel)
    if src.large_archive_rel is not None:
        required_parent.append(src.large_archive_rel)

    p_resolved, p_entries = verify_parent_manifest_inventory(
        src.parent_dir,
        expected_parent_manifest_sha256=src.expected_parent_manifest_sha256,
        required_files=required_parent,
        excluded_subdirs=excl_dirs,
        excluded_files=src.excluded_parent_files,
    )
    # Verify nested scan manifest independently against external expected_scan_manifest_sha256 (M2, M6).
    scan_loaded = load_and_verify_scan_dir(
        src.scan_dir,
        expected_scan_manifest_sha256=src.expected_scan_manifest_sha256,
    )
    # Verify exact single-read supplemental, cache, and execution JSON bytes from parent manifest (M1, M3).
    supp, supp_sha = read_verified_json_once(p_resolved, src.supplemental_details_rel, p_entries)
    cache_raw, cache_sha = read_verified_json_once(p_resolved, src.cache_audit_rel, p_entries)
    exec_doc: dict[str, Any] | None = None
    exec_sha: str | None = None
    if src.execution_record_rel is not None:
        exec_doc, exec_sha = read_verified_json_once(p_resolved, src.execution_record_rel, p_entries)

    # Schema-aware rejection of explicit synthetic/non-experimental provenance in ALL source JSONs (Part 2).
    for d_label, d_obj in (
        (f"{src.role}:summary.json", scan_loaded["summary"]),
        (f"{src.role}:observations.json", scan_loaded["observations"]),
        (f"{src.role}:details.json", scan_loaded["details"]),
        (f"{src.role}:supplemental", supp),
        (f"{src.role}:cache_audit", cache_raw),
        (f"{src.role}:execution_record", exec_doc),
    ):
        if d_obj is not None:
            _reject_synthetic_or_non_measured_declarations(d_obj, doc_label=d_label)

    _validate_supplemental_dict(supp, role=src.role)

    archive_bytes: int | None = None
    archive_sha: str | None = None
    separate_archive_manifest_sha: str | None = None
    if src.large_archive_rel is not None and src.separate_archive is not None:
        raise MeasuredEvidenceError("ambiguous_archive_source", f"{src.role} cannot set both large_archive_rel and separate_archive")
    if src.large_archive_rel is not None:
        archive_bytes, archive_sha = verify_large_file_stream(
            p_resolved,
            src.large_archive_rel,
            p_entries,
            expected_sha256=src.expected_large_archive_sha256,
        )
    elif src.separate_archive is not None:
        sa = src.separate_archive
        sa_resolved, sa_entries = verify_parent_manifest_inventory(
            sa.parent_dir,
            expected_parent_manifest_sha256=sa.expected_manifest_sha256,
            required_files=[sa.archive_rel],
            excluded_subdirs=sa.excluded_subdirs,
            excluded_files=sa.excluded_files,
        )
        archive_bytes, archive_sha = verify_large_file_stream(
            sa_resolved,
            sa.archive_rel,
            sa_entries,
            expected_sha256=sa.expected_archive_sha256,
        )
        separate_archive_manifest_sha = sa.expected_manifest_sha256

    derived_digests: dict[str, str | None] = {
        "derived_cache_manifest_sha256": None,
        "derived_cache_inventory_sha256": None,
    }
    if src.derived_cache is not None:
        # Validate historical summary independently too (rejects malformed/contradictory summaries even when derived map exists).
        _normalize_cache_audit(cache_raw, role=src.role)
        cache_norm, d_dig, cache_warnings = _load_and_merge_derived_cache(
            src.derived_cache,
            role=src.role,
            branch_archive_sha256=archive_sha,
            historical_cache_raw=cache_raw,
            expected_registry_file_sha256=expected_registry_file_sha256,
            expected_registry_canonical_sha256=expected_registry_canonical_sha256,
        )
        derived_digests.update(d_dig)
    elif cache_raw.get("format") == ci.CACHE_INVENTORY_FORMAT:
        if cache_raw.get("marker_scan_performed") is True and (
            not _is_hex64(expected_registry_file_sha256) or not _is_hex64(expected_registry_canonical_sha256)
        ):
            raise MeasuredEvidenceError(
                "derived_cache_registry_provenance_missing",
                f"{src.role} marker-scanned cache inventory requires independent registry file and canonical SHA-256 pins",
            )
        inv_ok, inv_errs = ci.validate_cache_inventory_doc(
            cache_raw,
            expected_archive_sha256=archive_sha,
            expected_role=src.role,
            expected_registry_file_sha256=expected_registry_file_sha256,
            expected_registry_canonical_sha256=expected_registry_canonical_sha256,
            require_unredacted=True,
        )
        if not inv_ok:
            raise MeasuredEvidenceError("cache_inventory_invalid", f"{src.role} cache inventory invalid: {','.join(inv_errs)}")
        cache_norm, cache_warnings = _normalize_cache_audit(cache_raw, role=src.role)
    else:
        cache_norm, cache_warnings = _normalize_cache_audit(cache_raw, role=src.role)

    # Guard against parent/scan manifest confusion (cannot declare identical digest for nested vs parent).
    if src.expected_parent_manifest_sha256 == src.expected_scan_manifest_sha256:
        raise MeasuredEvidenceError("parent_and_scan_manifest_identical", f"{src.role} parent and scan manifests must be distinct")

    details_aug = dict(scan_loaded["details"])
    details_aug["hot_journal_present"] = supp["hot_journal_present"]
    details_aug["uploads_files"] = dict(supp["uploads_files"])
    details_aug["ownership_mappings_ok"] = dict(supp["ownership_mappings_ok"])
    details_aug["webui_db_row_counts"] = dict(supp["webui_db_row_counts"])
    details_aug["chroma_components"] = dict(supp["chroma_components"])

    mprov = {
        "source_kind": "verified_local_manifests",
        "evidence_ref": f"{src.role}:{src.expected_parent_manifest_sha256[:12]}:{src.expected_scan_manifest_sha256[:12]}",
        "capture_utc": src.wrapper_identity.assigned_utc,
        "manifest_sha256": src.expected_parent_manifest_sha256,
        "scan_manifest_sha256": src.expected_scan_manifest_sha256,
        "wrapper_assignment_mode": src.wrapper_identity.assignment_mode,
        **({"t0_archive_sha256": archive_sha} if (src.role == "baseline_t0" and archive_sha is not None) else {}),
    }

    bundle = {
        "evidence_origin": "measured",
        "synthetic_only": False,
        "not_experimental_results": False,
        "branch_role": src.role,
        "observation_id": src.wrapper_identity.observation_id,
        "branch_instance_id": src.wrapper_identity.branch_instance_id,
        "scan_manifest_sha256": src.expected_scan_manifest_sha256,
        "parent_manifest_sha256": src.expected_parent_manifest_sha256,
        "measured_provenance": mprov,
        "summary": scan_loaded["summary"],
        "observations": scan_loaded["observations"],
        "details": details_aug,
        "cache_audit": cache_norm,
    }

    return {
        "role": src.role,
        "bundle": bundle,
        "execution_record": exec_doc,
        "wrapper_identity": {
            "observation_id": src.wrapper_identity.observation_id,
            "branch_instance_id": src.wrapper_identity.branch_instance_id,
            "assignment_mode": src.wrapper_identity.assignment_mode,
            "assigned_utc": src.wrapper_identity.assigned_utc,
            "note": src.wrapper_identity.note,
        },
        "verified_digests": {
            "parent_manifest_sha256": src.expected_parent_manifest_sha256,
            "scan_manifest_sha256": src.expected_scan_manifest_sha256,
            "supplemental_details_sha256": supp_sha,
            "cache_audit_sha256": cache_sha,
            "execution_record_sha256": exec_sha,
            "large_archive_sha256": archive_sha,
            "large_archive_bytes": archive_bytes,
            "separate_archive_manifest_sha256": separate_archive_manifest_sha,
            **derived_digests,
            **scan_loaded["verified_file_sha256s"],
        },
        "warnings": cache_warnings,
    }


def load_verified_branch_evidence(
    src: VerifiedBranchSource,
    *,
    expected_registry_file_sha256: str | None = None,
    expected_registry_canonical_sha256: str | None = None,
) -> dict[str, Any]:
    """Public single-read branch loader returning deep-immutable views (`MappingProxyType` + `tuple`)."""
    loaded = _load_verified_branch_internal(
        src,
        expected_registry_file_sha256=expected_registry_file_sha256,
        expected_registry_canonical_sha256=expected_registry_canonical_sha256,
    )
    return {
        "role": loaded["role"],
        "bundle": _freeze_value(loaded["bundle"]),
        "execution_record": _freeze_value(loaded["execution_record"]) if loaded["execution_record"] is not None else None,
        "wrapper_identity": _freeze_value(loaded["wrapper_identity"]),
        "verified_digests": _freeze_value(loaded["verified_digests"]),
        "warnings": tuple(loaded["warnings"]),
    }


def _check_synthetic_not_present(bundle: Mapping[str, Any], role: str) -> None:
    if bundle.get("evidence_origin") != "measured" or bundle.get("synthetic_only") is not False:
        raise MeasuredEvidenceError("synthetic_promotion_refused", f"{role} evidence is not measured")
    if bundle.get("not_experimental_results") is not False:
        raise MeasuredEvidenceError("synthetic_promotion_refused", f"{role} evidence flagged not_experimental_results")
    for k in ("observation_id", "branch_instance_id"):
        if str(bundle.get(k, "")).startswith("synth-"):
            raise MeasuredEvidenceError("synthetic_promotion_refused", f"{role} {k} carries synthetic prefix")
    summary = bundle.get("summary")
    if isinstance(summary, Mapping):
        if str(summary.get("run_id", "")).startswith("synth-"):
            raise MeasuredEvidenceError("synthetic_promotion_refused", f"{role} scan run_id carries synthetic prefix")
        _reject_synthetic_or_non_measured_declarations(summary, doc_label=f"{role}:summary.json")
    for sname in ("observations", "details", "cache_audit"):
        sub = bundle.get(sname)
        if isinstance(sub, Mapping):
            _reject_synthetic_or_non_measured_declarations(sub, doc_label=f"{role}:{sname}")


def load_and_evaluate_measured_pair(spec: MeasuredPairSpec) -> dict[str, Any]:
    """Combined single-read load, manifest verification, ledger validation, and evaluation (M1-M6).

    No mutable intermediate evidence dict crosses a caller boundary between verification
    and evaluation. Every file is read once into a bounded byte buffer, SHA-256 verified
    against an externally supplied expected digest, parsed strictly from verified bytes
    with duplicate-key rejection, frozen internally, and evaluated directly.
    """
    if not isinstance(spec, MeasuredPairSpec):
        raise MeasuredEvidenceError("pair_spec_invalid", "expected MeasuredPairSpec")
    if not spec.evidence_binding.require_measured_fields:
        raise MeasuredEvidenceError("measured_binding_requirements_disabled", "evidence_binding.require_measured_fields must be True")
    if spec.t0.role != "baseline_t0" or spec.control.role != "control" or spec.treatment.role != "treatment":
        raise MeasuredEvidenceError("branch_roles_invalid", "roles must be baseline_t0, control, treatment")
    if spec.control.execution_record_rel is None or spec.treatment.execution_record_rel is None:
        raise MeasuredEvidenceError("execution_record_source_missing", "control and treatment execution_record_rel are required")
    if spec.attempt_state_dir is None:
        raise MeasuredEvidenceError("measured_attempt_ledger_required", "persistent attempt_state_dir is mandatory for measured evaluation")

    # Snapshot optional caller-provided mappings immediately so external mutation cannot occur mid-call.
    unit_snap = _json_snapshot(spec.statistical_unit_meta, label="statistical_unit_meta") if spec.statistical_unit_meta is not None else None
    over_snap = _json_snapshot(spec.over_deletion_evidence, label="over_deletion_evidence") if spec.over_deletion_evidence is not None else None
    if unit_snap is not None:
        _reject_synthetic_or_non_measured_declarations(unit_snap, doc_label="statistical_unit_meta")
    if over_snap is not None:
        _reject_synthetic_or_non_measured_declarations(over_snap, doc_label="over_deletion_evidence")
    if str(spec.pair_id).startswith("synth-"):
        raise MeasuredEvidenceError("synthetic_promotion_refused", "pair_id carries synthetic prefix")

    # Validate persistent attempt_state_dir read-only (never creates a directory during evaluation!).
    try:
        validated_ledger_dir = rt.validate_attempt_state_dir(spec.attempt_state_dir, create=False)
    except rt.TreatmentRunError as exc:
        raise MeasuredEvidenceError(f"attempt_ledger_dir_invalid:{exc.code}", str(exc)) from exc

    # Verify timing policy once from raw bytes against external expected SHA-256.
    pol_raw = read_and_verify_single_file(
        spec.timing_policy_path,
        expected_sha256=spec.expected_timing_policy_sha256,
        max_bytes=MAX_MANIFEST_BYTES,
        label="timing_policy",
    )
    try:
        timing_policy_doc = json.loads(pol_raw.decode("utf-8"), object_pairs_hook=_no_duplicate_json_keys)
    except (ValueError, UnicodeDecodeError) as exc:
        raise MeasuredEvidenceError("timing_policy_json_invalid", "timing policy JSON invalid") from exc
    if not isinstance(timing_policy_doc, dict):
        raise MeasuredEvidenceError("timing_policy_not_object", "timing policy must be a JSON object")
    _reject_synthetic_or_non_measured_declarations(timing_policy_doc, doc_label="timing_policy")

    # Verify registry once from raw bytes against external file SHA-256 + canonical canary SHA-256.
    reg_raw = read_and_verify_single_file(
        spec.expected_registry_path,
        expected_sha256=spec.expected_registry_file_sha256,
        max_bytes=MAX_JSON_BYTES,
        label="registry",
    )
    try:
        reg_doc = json.loads(reg_raw.decode("utf-8"), object_pairs_hook=_no_duplicate_json_keys)
    except (ValueError, UnicodeDecodeError) as exc:
        raise MeasuredEvidenceError("registry_json_invalid", "registry JSON invalid") from exc
    if not isinstance(reg_doc, dict):
        raise MeasuredEvidenceError("registry_not_object", "registry must be a JSON object")
    _reject_synthetic_or_non_measured_declarations(reg_doc, doc_label="registry")
    norm_reg = (
        rt.rct.expected_registry_from_doc(reg_doc)
        if "records" in reg_doc and "canaries" not in reg_doc
        else reg_doc
    )
    actual_reg_canon = rt.canonical_registry_sha256(norm_reg)
    if actual_reg_canon != spec.expected_registry_canonical_sha256:
        raise MeasuredEvidenceError("registry_canonical_sha256_mismatch", "registry canonical digest mismatch")

    # Load and byte-verify all three branches independently (fresh private dicts stay inside this scope!).
    t0_loaded = _load_verified_branch_internal(
        spec.t0,
        expected_registry_file_sha256=spec.expected_registry_file_sha256,
        expected_registry_canonical_sha256=actual_reg_canon,
    )
    ctrl_loaded = _load_verified_branch_internal(
        spec.control,
        expected_registry_file_sha256=spec.expected_registry_file_sha256,
        expected_registry_canonical_sha256=actual_reg_canon,
    )
    treat_loaded = _load_verified_branch_internal(
        spec.treatment,
        expected_registry_file_sha256=spec.expected_registry_file_sha256,
        expected_registry_canonical_sha256=actual_reg_canon,
    )

    for loaded in (t0_loaded, ctrl_loaded, treat_loaded):
        _check_synthetic_not_present(loaded["bundle"], loaded["role"])

    ctrl_exec = ctrl_loaded["execution_record"]
    treat_exec = treat_loaded["execution_record"]
    _validate_control_execution_record(ctrl_exec)
    if ctrl_exec.get("policy_id") not in (None, timing_policy_doc.get("policy_id")) or (
        "policy_sha256" in ctrl_exec and ctrl_exec.get("policy_sha256") != spec.expected_timing_policy_sha256
    ):
        raise MeasuredEvidenceError("control_execution_policy_mismatch", "control execution top-level policy fields mismatch")
    if not isinstance(treat_exec, Mapping):
        raise MeasuredEvidenceError("treatment_execution_record_invalid", "treatment execution record missing")

    if (
        (spec.t0.large_archive_rel is not None or spec.t0.separate_archive is not None)
        and spec.evidence_binding.t0_archive_sha256 is not None
        and t0_loaded["verified_digests"]["large_archive_sha256"] != spec.evidence_binding.t0_archive_sha256
    ):
        raise MeasuredEvidenceError("t0_archive_binding_mismatch", "streamed T0 archive digest differs from evidence_binding")

    # Pass fresh unshared objects directly from verified byte buffers into the evaluator
    # (no caller-supplied or caller-reachable mutable bundle crosses verification -> evaluation).
    result = rt.evaluate_and_report_treatment_pair(
        pair_id=spec.pair_id,
        t0_bundle=t0_loaded["bundle"],
        control_bundle=ctrl_loaded["bundle"],
        d1_bundle=treat_loaded["bundle"],
        expected_registry=norm_reg,
        control_timing=ctrl_exec["timing"],
        treatment_exec_result=treat_exec,
        timing_policy_doc=timing_policy_doc,
        timing_policy_sha256=spec.expected_timing_policy_sha256,
        evidence_binding=spec.evidence_binding,
        attempt_state_dir=validated_ledger_dir,
        control_run_id=ctrl_exec.get("run_id"),
        expected_control_binding=spec.control_binding,
        t0_qualified=spec.t0_qualified,
        source_immutability_ok=spec.source_immutability_ok,
        clones_verified=spec.clones_verified,
        measured_provenance=t0_loaded["bundle"]["measured_provenance"],
        over_deletion_evidence=over_snap,
        statistical_unit_meta=unit_snap,
        prior_root_inos=spec.prior_root_inos,
        require_attempt_ledger=True,
        allow_synthetic=False,
        allow_synthetic_policy=False,
    )

    warnings = t0_loaded["warnings"] + ctrl_loaded["warnings"] + treat_loaded["warnings"]
    result["measured_verification"] = {
        "single_read_verified": True,
        "no_caller_mutable_bundle_boundary": True,
        "public_loader_returns_deep_immutable": True,
        "field_source_map_ref": "measured_evidence.FIELD_SOURCE_MAP",
        "timing_policy_sha256": spec.expected_timing_policy_sha256,
        "registry_file_sha256": spec.expected_registry_file_sha256,
        "registry_canonical_sha256": actual_reg_canon,
        "wrapper_identities": {
            "baseline_t0": t0_loaded["wrapper_identity"],
            "control": ctrl_loaded["wrapper_identity"],
            "treatment": treat_loaded["wrapper_identity"],
        },
        "verified_digests": {
            "baseline_t0": t0_loaded["verified_digests"],
            "control": ctrl_loaded["verified_digests"],
            "treatment": treat_loaded["verified_digests"],
        },
        "warnings": warnings,
    }
    return result
