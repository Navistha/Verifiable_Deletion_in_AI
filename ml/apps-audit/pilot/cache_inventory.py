"""Reusable offline streaming archive cache-inventory helper (ML1 P05 R3).

Python 3.11+ standard library only (zero PyYAML, zero Docker, zero live volume operations).
Reuses `preservation/archive.py:{_normalize_member_path,_parse_pax_mtime_ns}` and computes
a full-archive SHA-256 in a SINGLE bounded-memory streaming pass while inventorying every
regular file and symbolic link under `cache/` without extracting a single file to disk.

HARD BOUNDARIES:
- Never modifies source archives, historical manifests, scan outputs, or summaries.
- Never extracts archive members and never follows symbolic links (`O_NOFOLLOW`).
- Never stores or prints raw canary marker strings, credentials, or file contents.
- Explicitly distinguishes `retrospective_archive_derivation` from `post_run_archive_derivation`.
- When `marker_scan_registry_path` is omitted, sets `marker_scan_performed=False` and
  `marker_hits=None` honestly (never fabricates zero hits!).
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
import tarfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
APPS_AUDIT_DIR = HERE.parent
PRESERVATION_DIR = APPS_AUDIT_DIR / "preservation"
CANARIES_DIR = APPS_AUDIT_DIR / "canaries"

if str(PRESERVATION_DIR) not in sys.path:
    sys.path.insert(0, str(PRESERVATION_DIR))

import archive as ar

CACHE_INVENTORY_FORMAT = "ml1-cache-inventory"
CACHE_INVENTORY_SCHEMA_VERSION = 1
SCANNER_MODULE_NAME = "ml/apps-audit/pilot/cache_inventory.py"
MAX_REGISTRY_BYTES = 8 * 1024 * 1024
VALID_SOURCE_ROLES = frozenset({"baseline_t0", "control", "treatment"})
VALID_DERIVATION_MODES = frozenset({"retrospective_archive_derivation", "post_run_archive_derivation"})
DEFAULT_CHUNK_BYTES = 1024 * 1024
DEFAULT_MAX_MEMBERS = 20_000
DEFAULT_MAX_TOTAL_BYTES = 2 * 1024**3
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_ALLOWED_SPECIAL_HEADERS = frozenset({tarfile.XHDTYPE, tarfile.XGLTYPE})


class CacheInventoryError(Exception):
    """Sanitized fail-closed error for offline archive cache inventory construction."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class _HashingStreamReader:
    """Bounded-memory single-pass wrapper hashing every raw byte read from an archive fd."""

    def __init__(self, fh: Any) -> None:
        self._fh = fh
        self.hasher = hashlib.sha256()
        self.bytes_read = 0

    def read(self, size: int = -1) -> bytes:
        data = self._fh.read(size)
        if data:
            self.hasher.update(data)
            self.bytes_read += len(data)
        return data

    def drain_remaining(self, chunk_size: int = DEFAULT_CHUNK_BYTES) -> None:
        while True:
            chunk = self._fh.read(chunk_size)
            if not chunk:
                break
            self.hasher.update(chunk)
            self.bytes_read += len(chunk)


def _redact_id(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _is_safe_rel_path(value: Any) -> bool:
    if not isinstance(value, str) or not value or value.strip() != value:
        return False
    if "\x00" in value or "\\" in value or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return False
    if value.startswith("/") or value.endswith("/"):
        return False
    if re.match(r"^[A-Za-z]:", value):
        return False
    parts = value.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False
    return posixpath.normpath(value) == value


def _is_nonneg_int(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, int) and val >= 0


def _no_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise CacheInventoryError("registry_duplicate_json_key", "duplicate JSON key in registry")
        out[k] = v
    return out


def _reject_json_constant(token: str) -> None:
    raise ValueError(f"non-finite number {token}")


def _canonical_registry_records_sha256(doc: Mapping[str, Any]) -> str:
    """Match `runtime_treatment.canonical_registry_sha256()` byte-for-byte without raw markers."""
    records = doc.get("records")
    if not isinstance(records, list):
        raise CacheInventoryError("registry_malformed", "registry missing records list")
    canonical = sorted(
        (
            {
                "canary_id": str(r["canary_id"]),
                "kind": str(r["kind"]),
                "marker_sha256": str(r["marker_sha256"]),
            }
            for r in records
        ),
        key=lambda r: r["canary_id"],
    )
    payload = json.dumps(canonical, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _load_and_verify_registry_safe(
    registry_path: Path,
    *,
    expected_registry_file_sha256: str,
    expected_registry_canonical_sha256: str,
) -> tuple[list[tuple[str, bytes]], str, str]:
    """Single-read `O_NOFOLLOW` registry loader pinned by file and canonical SHA-256."""
    if not isinstance(expected_registry_file_sha256, str) or not _HEX64_RE.fullmatch(expected_registry_file_sha256):
        raise CacheInventoryError("registry_provenance_missing", "expected_registry_file_sha256 (64-hex) is required for marker scanning")
    if not isinstance(expected_registry_canonical_sha256, str) or not _HEX64_RE.fullmatch(expected_registry_canonical_sha256):
        raise CacheInventoryError("registry_provenance_missing", "expected_registry_canonical_sha256 (64-hex) is required for marker scanning")
    if registry_path.is_symlink():
        raise CacheInventoryError("registry_symlink_refused", "registry path must not be a symlink")
    try:
        fd = os.open(str(registry_path), os.O_RDONLY | _O_NOFOLLOW)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise CacheInventoryError("registry_symlink_refused", "registry path must not be a symlink") from exc
        raise CacheInventoryError("registry_missing_or_unreadable", f"cannot open registry ({exc.errno})") from exc
    st_f = os.fstat(fd)
    if not stat.S_ISREG(st_f.st_mode):
        os.close(fd)
        raise CacheInventoryError("registry_not_regular_file", "registry path is not a regular file")
    chunks: list[bytes] = []
    total = 0
    try:
        while True:
            chunk = os.read(fd, min(DEFAULT_CHUNK_BYTES, MAX_REGISTRY_BYTES - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_REGISTRY_BYTES:
                raise CacheInventoryError("registry_too_large", "registry exceeds maximum allowed size")
            chunks.append(chunk)
    finally:
        os.close(fd)
    raw = b"".join(chunks)
    actual_file_sha = hashlib.sha256(raw).hexdigest()
    if actual_file_sha != expected_registry_file_sha256:
        raise CacheInventoryError("registry_file_sha256_mismatch", "registry file SHA-256 differs from expected pin")
    try:
        doc = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_no_duplicate_json_keys,
            parse_constant=_reject_json_constant,
        )
    except CacheInventoryError:
        raise
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        raise CacheInventoryError("registry_json_invalid", "registry is not valid UTF-8 JSON") from exc
    if not isinstance(doc, dict):
        raise CacheInventoryError("registry_not_object", "registry must be a JSON object")

    added = str(CANARIES_DIR) not in sys.path
    if added:
        sys.path.insert(0, str(CANARIES_DIR))
    try:
        import registry as reg
        try:
            reg.verify_registry(doc)
        except Exception as exc:
            raise CacheInventoryError("registry_verification_failed", f"registry verification failed ({type(exc).__name__})") from exc
        actual_canon_sha = _canonical_registry_records_sha256(doc)
        if actual_canon_sha != expected_registry_canonical_sha256:
            raise CacheInventoryError("registry_canonical_sha256_mismatch", "registry canonical digest differs from expected pin")
        markers = [(str(r["kind"]), str(r["marker"]).encode("utf-8")) for r in doc["records"]]
        return markers, actual_file_sha, actual_canon_sha
    finally:
        if added and str(CANARIES_DIR) in sys.path:
            sys.path.remove(str(CANARIES_DIR))


def _scanner_code_sha256() -> str:
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def _normalize_excluded_areas(excluded_areas: Sequence[str]) -> list[str]:
    if isinstance(excluded_areas, (str, bytes)) or not isinstance(excluded_areas, Sequence):
        raise CacheInventoryError("invalid_excluded_areas", "excluded_areas must be a sequence of safe strings")
    out: set[str] = set()
    for item in excluded_areas:
        if not _is_safe_rel_path(item):
            raise CacheInventoryError("invalid_excluded_areas", "excluded_areas entry must be a safe relative POSIX path")
        out.add(item)
    return sorted(out)


def _check_escaping_symlink(norm_path: str, link_target: str, cache_prefix: str) -> bool:
    if not isinstance(link_target, str) or not link_target or "\x00" in link_target:
        return True
    if link_target.startswith("/") or "\\" in link_target or re.match(r"^[A-Za-z]:", link_target):
        return True
    joined = posixpath.normpath(posixpath.join(posixpath.dirname(norm_path), link_target))
    return not (joined == cache_prefix or joined.startswith(f"{cache_prefix}/"))


def _extract_mtime(member: tarfile.TarInfo) -> tuple[int, int | None, str]:
    if "mtime" in member.pax_headers:
        parsed = ar._parse_pax_mtime_ns(member.pax_headers["mtime"])
        if parsed is not None:
            return parsed[0], parsed[1], "ns"
    return int(member.mtime), None, "s"


def _reference_cache_entries(reference_manifest: Mapping[str, Any] | None, cache_prefix: str) -> tuple[dict[str, Mapping[str, Any]], dict[str, Mapping[str, Any]], set[str]] | None:
    if reference_manifest is None:
        return None
    if reference_manifest.get("format") != "ml1-fs-manifest" or reference_manifest.get("schema_version") != 2:
        raise CacheInventoryError("reference_manifest_unsupported", "reference_manifest must be ml1-fs-manifest schema_version 2")
    entries = reference_manifest.get("entries")
    if not isinstance(entries, list):
        raise CacheInventoryError("reference_manifest_malformed", "reference_manifest missing entries list")
    prefix = f"{cache_prefix}/"
    ref_files: dict[str, Mapping[str, Any]] = {}
    ref_links: dict[str, Mapping[str, Any]] = {}
    ref_dirs: set[str] = set()
    for e in entries:
        if not isinstance(e, Mapping):
            raise CacheInventoryError("reference_manifest_malformed", "reference_manifest entry must be object")
        p = e.get("path")
        if not isinstance(p, str) or (p != cache_prefix and not p.startswith(prefix)):
            continue
        if p == cache_prefix:
            continue
        etype = e.get("type")
        if etype == "file":
            ref_files[p] = e
        elif etype == "symlink":
            ref_links[p] = e
        elif etype == "dir":
            ref_dirs.add(p)
        else:
            raise CacheInventoryError("reference_manifest_unsupported_type", f"unsupported reference cache type: {etype}")
    return ref_files, ref_links, ref_dirs


def build_cache_inventory_from_archive(
    *,
    tar_path: Path,
    expected_archive_sha256: str,
    source_role: str,
    source_run_id: str,
    source_archive_label: str,
    derivation_mode: str,
    derived_utc: str,
    cache_prefix: str = "cache",
    expected_counts: Mapping[str, int] | None = None,
    reference_manifest: Mapping[str, Any] | None = None,
    marker_scan_registry_path: Path | None = None,
    expected_registry_file_sha256: str | None = None,
    expected_registry_canonical_sha256: str | None = None,
    excluded_areas: Sequence[str] = (),
    redact_paths: bool = False,
    max_members: int = DEFAULT_MAX_MEMBERS,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    chunk_size: int = DEFAULT_CHUNK_BYTES,
) -> dict[str, Any]:
    """Stream `tar_path` once (no extraction, bounded RAM), verify SHA-256, and inventory `cache/`."""
    if not isinstance(expected_archive_sha256, str) or not _HEX64_RE.fullmatch(expected_archive_sha256):
        raise CacheInventoryError("expected_archive_sha256_invalid", "expected_archive_sha256 must be lowercase 64-hex")
    if source_role not in VALID_SOURCE_ROLES:
        raise CacheInventoryError("invalid_source_role", f"unsupported source_role: {source_role}")
    if derivation_mode not in VALID_DERIVATION_MODES:
        raise CacheInventoryError("invalid_derivation_mode", f"unsupported derivation_mode: {derivation_mode}")
    if not isinstance(source_run_id, str) or not source_run_id.strip():
        raise CacheInventoryError("invalid_source_run_id", "source_run_id must be non-empty")
    if not isinstance(source_archive_label, str) or not source_archive_label.strip():
        raise CacheInventoryError("invalid_source_archive_label", "source_archive_label must be non-empty")
    if not isinstance(derived_utc, str) or not derived_utc.strip():
        raise CacheInventoryError("invalid_derived_utc", "derived_utc must be non-empty ISO-8601 UTC string")
    if not _is_safe_rel_path(cache_prefix):
        raise CacheInventoryError("invalid_cache_prefix", "cache_prefix must be a safe relative POSIX path")
    if not _is_nonneg_int(max_members) or max_members == 0 or not _is_nonneg_int(max_total_bytes) or not _is_nonneg_int(chunk_size) or chunk_size == 0:
        raise CacheInventoryError("invalid_limits", "limits must be positive integers")

    if expected_counts is not None:
        if not isinstance(expected_counts, Mapping):
            raise CacheInventoryError("expected_counts_malformed", "expected_counts must be a mapping")
        for ck, cv in expected_counts.items():
            if ck not in ("files_count", "symlinks_count", "dirs_count", "total_bytes") or not _is_nonneg_int(cv):
                raise CacheInventoryError("expected_counts_invalid", f"invalid expected_counts entry: {ck}")

    excl_areas = _normalize_excluded_areas(excluded_areas)
    ref_idx = _reference_cache_entries(reference_manifest, cache_prefix)

    markers: list[tuple[str, bytes]] | None = None
    reg_file_sha: str | None = None
    reg_canon_sha: str | None = None
    overlap_len = 0
    hits_by_kind: dict[str, int] = {"target": 0, "retained": 0, "negative_control": 0}
    if marker_scan_registry_path is not None:
        if expected_registry_file_sha256 is None or expected_registry_canonical_sha256 is None:
            raise CacheInventoryError(
                "registry_provenance_missing",
                "expected_registry_file_sha256 and expected_registry_canonical_sha256 are mandatory when marker scanning",
            )
        markers, reg_file_sha, reg_canon_sha = _load_and_verify_registry_safe(
            marker_scan_registry_path,
            expected_registry_file_sha256=expected_registry_file_sha256,
            expected_registry_canonical_sha256=expected_registry_canonical_sha256,
        )
        max_len = max((len(mb) for _, mb in markers), default=1)
        overlap_len = max(0, max_len - 1)
    elif expected_registry_file_sha256 is not None or expected_registry_canonical_sha256 is not None:
        raise CacheInventoryError(
            "registry_provenance_without_registry",
            "expected registry pins supplied without marker_scan_registry_path",
        )
    scanner_sha = _scanner_code_sha256()

    if tar_path.is_symlink():
        raise CacheInventoryError("archive_symlink_refused", "archive path must not be a symlink")
    try:
        fd = os.open(str(tar_path), os.O_RDONLY | _O_NOFOLLOW)
    except OSError as exc:
        raise CacheInventoryError("archive_missing_or_unreadable", f"cannot open archive ({exc.errno})") from exc

    st_before = os.fstat(fd)
    if not stat.S_ISREG(st_before.st_mode):
        os.close(fd)
        raise CacheInventoryError("archive_not_regular_file", "archive path is not a regular file")
    if st_before.st_size % 512 != 0:
        os.close(fd)
        raise CacheInventoryError("archive_size_not_tar_block_multiple", "archive size is not a multiple of 512 bytes")

    seen_all_paths: set[str] = set()
    seen_all_lower: dict[str, str] = {}
    files_sha256: dict[str, str] = {}
    symlinks: dict[str, str] = {}
    file_metadata: dict[str, dict[str, Any]] = {}
    symlink_metadata: dict[str, dict[str, Any]] = {}
    dirs_seen: set[str] = set()
    issues: list[dict[str, str]] = []
    cache_root_dir_seen = False
    total_members = 0
    total_cache_bytes = 0
    escaping_symlinks = 0
    unsupported_cache_entries = 0
    sha256_mismatches_vs_ref = 0
    size_mismatches_vs_ref = 0
    symlink_target_mismatches_vs_ref = 0
    prefix = f"{cache_prefix}/"

    with os.fdopen(fd, "rb") as raw_fh:
        hreader = _HashingStreamReader(raw_fh)
        try:
            with tarfile.open(fileobj=hreader, mode="r|") as tf:
                for member in tf:
                    if member.type in _ALLOWED_SPECIAL_HEADERS:
                        continue
                    total_members += 1
                    if total_members > max_members:
                        raise CacheInventoryError("archive_member_limit_exceeded", "archive exceeds max_members")
                    norm, err = ar._normalize_member_path(member.name)
                    if err is not None:
                        raise CacheInventoryError("unsafe_tar_member", f"unsafe archive member path ({err})")
                    if norm == "":
                        continue
                    assert norm is not None
                    if norm in seen_all_paths:
                        raise CacheInventoryError("duplicate_tar_member", f"duplicate archive member path: {norm if not redact_paths else _redact_id(norm)}")
                    seen_all_paths.add(norm)
                    low = norm.lower()
                    if low in seen_all_lower:
                        issues.append({"code": "case_collision", "path_ref": _redact_id(norm) if redact_paths else norm})
                    else:
                        seen_all_lower[low] = norm

                    if norm == cache_prefix:
                        if not member.isdir():
                            raise CacheInventoryError("cache_root_not_directory", "cache root member is not a directory")
                        cache_root_dir_seen = True
                        continue
                    if not norm.startswith(prefix):
                        continue

                    out_key = _redact_id(norm) if redact_paths else norm
                    mtime_s, mtime_ns, mtime_prec = _extract_mtime(member)
                    mode_str = f"{stat.S_IMODE(member.mode):04o}"

                    if member.isdir():
                        dirs_seen.add(norm)
                    elif member.issym():
                        tgt = member.linkname
                        escapes = _check_escaping_symlink(norm, tgt, cache_prefix)
                        if escapes:
                            escaping_symlinks += 1
                            issues.append({"code": "escaping_symlink", "path_ref": out_key})
                        symlinks[out_key] = _redact_id(tgt) if redact_paths else tgt
                        symlink_metadata[out_key] = {
                            "mode": mode_str,
                            "uid": int(member.uid),
                            "gid": int(member.gid),
                            "mtime_s": mtime_s,
                            "mtime_ns": mtime_ns,
                            "mtime_precision": mtime_prec,
                            "escaping": escapes,
                        }
                        if ref_idx is not None:
                            ref_l = ref_idx[1].get(norm)
                            if ref_l is None or ref_l.get("link_target") != tgt:
                                symlink_target_mismatches_vs_ref += 1
                                issues.append({"code": "ref_symlink_mismatch", "path_ref": out_key})
                    elif member.isreg():
                        src_fh = tf.extractfile(member)
                        if src_fh is None:
                            raise CacheInventoryError("archive_member_unreadable", "could not open regular cache member")
                        mh = hashlib.sha256()
                        fbytes = 0
                        tail = b""
                        with src_fh:
                            while True:
                                chunk = src_fh.read(chunk_size)
                                if not chunk:
                                    break
                                fbytes += len(chunk)
                                total_cache_bytes += len(chunk)
                                if total_cache_bytes > max_total_bytes:
                                    raise CacheInventoryError("cache_total_bytes_limit_exceeded", "cache bytes exceed limit")
                                mh.update(chunk)
                                if markers is not None:
                                    buf = tail + chunk
                                    for kind, mb in markers:
                                        cnt = buf.count(mb)
                                        if cnt:
                                            hits_by_kind[kind] = hits_by_kind.get(kind, 0) + cnt
                                    tail = buf[-overlap_len:] if overlap_len > 0 else b""
                        digest = mh.hexdigest()
                        if fbytes != int(member.size):
                            raise CacheInventoryError("archive_member_size_mismatch", "member read size differed from header")
                        files_sha256[out_key] = digest
                        file_metadata[out_key] = {
                            "size": fbytes,
                            "mode": mode_str,
                            "uid": int(member.uid),
                            "gid": int(member.gid),
                            "mtime_s": mtime_s,
                            "mtime_ns": mtime_ns,
                            "mtime_precision": mtime_prec,
                        }
                        if ref_idx is not None:
                            ref_f = ref_idx[0].get(norm)
                            if ref_f is None or ref_f.get("sha256") != digest:
                                sha256_mismatches_vs_ref += 1
                                issues.append({"code": "ref_file_sha256_mismatch", "path_ref": out_key})
                            elif ref_f.get("size") != fbytes:
                                size_mismatches_vs_ref += 1
                                issues.append({"code": "ref_file_size_mismatch", "path_ref": out_key})
                    else:
                        unsupported_cache_entries += 1
                        issues.append({"code": "unsupported_cache_member_type", "path_ref": out_key})
        except tarfile.TarError as exc:
            raise CacheInventoryError("archive_tar_corrupt", f"corrupt or truncated tar stream ({type(exc).__name__})") from exc

        hreader.drain_remaining(chunk_size=chunk_size)
        st_after = os.fstat(raw_fh.fileno())

    if (st_before.st_size, st_before.st_mtime_ns) != (st_after.st_size, st_after.st_mtime_ns) or hreader.bytes_read != st_before.st_size:
        raise CacheInventoryError("archive_changed_during_read", "archive size or mtime changed while streaming")
    actual_archive_sha = hreader.hasher.hexdigest()
    if actual_archive_sha != expected_archive_sha256:
        raise CacheInventoryError("archive_sha256_mismatch", "streamed archive SHA-256 differs from expected pin")

    if not redact_paths:
        overlap_keys = set(files_sha256) & set(symlinks)
        if overlap_keys:
            raise CacheInventoryError("path_type_collision", "same path recorded as both file and symlink")

    missing_files_vs_ref = 0
    extra_files_vs_ref = 0
    missing_links_vs_ref = 0
    extra_links_vs_ref = 0
    missing_dirs_vs_ref = 0
    extra_dirs_vs_ref = 0
    if ref_idx is not None:
        ref_files, ref_links, ref_dirs = ref_idx
        actual_f_paths = set(files_sha256) if not redact_paths else set()
        actual_l_paths = set(symlinks) if not redact_paths else set()
        if not redact_paths:
            missing_files_vs_ref = len(set(ref_files) - actual_f_paths)
            extra_files_vs_ref = len(actual_f_paths - set(ref_files))
            missing_links_vs_ref = len(set(ref_links) - actual_l_paths)
            extra_links_vs_ref = len(actual_l_paths - set(ref_links))
            missing_dirs_vs_ref = len(ref_dirs - dirs_seen)
            extra_dirs_vs_ref = len(dirs_seen - ref_dirs)
        else:
            missing_files_vs_ref = max(0, len(ref_files) - len(files_sha256))
            extra_files_vs_ref = max(0, len(files_sha256) - len(ref_files))
            missing_links_vs_ref = max(0, len(ref_links) - len(symlinks))
            extra_links_vs_ref = max(0, len(symlinks) - len(ref_links))
            missing_dirs_vs_ref = max(0, len(ref_dirs) - len(dirs_seen))
            extra_dirs_vs_ref = max(0, len(dirs_seen) - len(ref_dirs))

    count_mismatches: list[str] = []
    if expected_counts is not None:
        actual_map = {
            "files_count": len(files_sha256),
            "symlinks_count": len(symlinks),
            "dirs_count": len(dirs_seen),
            "total_bytes": total_cache_bytes,
        }
        for ck, exp_v in expected_counts.items():
            if actual_map[ck] != exp_v:
                count_mismatches.append(f"{ck}:expected={exp_v},actual={actual_map[ck]}")

    # Explicitly separate derivation-time completeness vs marker-scan status.
    marker_hits_total = sum(hits_by_kind.values()) if markers is not None else None
    ref_ok = (
        sha256_mismatches_vs_ref == 0
        and size_mismatches_vs_ref == 0
        and symlink_target_mismatches_vs_ref == 0
        and missing_files_vs_ref == 0
        and extra_files_vs_ref == 0
        and missing_links_vs_ref == 0
        and extra_links_vs_ref == 0
        and missing_dirs_vs_ref == 0
        and extra_dirs_vs_ref == 0
    )
    coverage_complete = (
        cache_root_dir_seen
        and unsupported_cache_entries == 0
        and escaping_symlinks == 0
        and not count_mismatches
        and ref_ok
        and all(i["code"] not in ("escaping_symlink", "unsupported_cache_member_type", "ref_file_sha256_mismatch", "ref_file_size_mismatch", "ref_symlink_mismatch") for i in issues)
    )
    if markers is not None:
        status = "contaminated" if hits_by_kind.get("negative_control", 0) > 0 or marker_hits_total > 0 else ("clean" if coverage_complete else "inconclusive")
        neg_clean: bool | None = hits_by_kind.get("negative_control", 0) == 0
    else:
        status = "inconclusive"
        neg_clean = None

    return {
        "format": CACHE_INVENTORY_FORMAT,
        "schema_version": CACHE_INVENTORY_SCHEMA_VERSION,
        "internal_format_only": True,
        "not_shared_contract_5_or_6": True,
        "paths_redacted": redact_paths,
        "derivation_mode": derivation_mode,
        "derived_utc": derived_utc,
        "source_role": source_role,
        "source_run_id": source_run_id,
        "source_archive_label": source_archive_label,
        "source_archive_sha256": actual_archive_sha,
        "source_archive_bytes": hreader.bytes_read,
        "cache_prefix": cache_prefix,
        "cache_root_dir_seen": cache_root_dir_seen,
        "coverage_complete": coverage_complete,
        "status": status,
        "marker_scan_performed": markers is not None,
        "marker_hits": marker_hits_total,
        "raw_hits_by_kind": hits_by_kind if markers is not None else None,
        "negative_control_clean": neg_clean,
        "registry_file_sha256": reg_file_sha,
        "registry_canonical_sha256": reg_canon_sha,
        "scanner_code_sha256": scanner_sha,
        "scanner_module_name": SCANNER_MODULE_NAME,
        "excluded_areas": excl_areas,
        "files_count": len(files_sha256),
        "symlinks_count": len(symlinks),
        "dirs_count": len(dirs_seen),
        "total_bytes": total_cache_bytes,
        "escaping_symlinks": escaping_symlinks,
        "unsupported_entries": unsupported_cache_entries,
        "reference_manifest_checked": ref_idx is not None,
        "reference_comparison": {
            "all_matched": ref_ok if ref_idx is not None else None,
            "sha256_mismatches": sha256_mismatches_vs_ref,
            "size_mismatches": size_mismatches_vs_ref,
            "symlink_target_mismatches": symlink_target_mismatches_vs_ref,
            "missing_files": missing_files_vs_ref,
            "extra_files": extra_files_vs_ref,
            "missing_links": missing_links_vs_ref,
            "extra_links": extra_links_vs_ref,
            "missing_dirs": missing_dirs_vs_ref,
            "extra_dirs": extra_dirs_vs_ref,
        },
        "expected_count_mismatches": count_mismatches,
        "issues": issues,
        "files_sha256": dict(sorted(files_sha256.items())),
        "symlinks": dict(sorted(symlinks.items())),
        "file_metadata": dict(sorted(file_metadata.items())),
        "symlink_metadata": dict(sorted(symlink_metadata.items())),
    }


def validate_cache_inventory_doc(
    doc: Any,
    *,
    expected_archive_sha256: str | None = None,
    expected_role: str | None = None,
    expected_registry_file_sha256: str | None = None,
    expected_registry_canonical_sha256: str | None = None,
    require_unredacted: bool = True,
) -> tuple[bool, list[str]]:
    """Fail-closed semantic validator for `ml1-cache-inventory` schema v1 documents."""
    errs: list[str] = []
    if not isinstance(doc, Mapping):
        return False, ["cache_inventory_not_mapping"]
    if doc.get("format") != CACHE_INVENTORY_FORMAT or doc.get("schema_version") != CACHE_INVENTORY_SCHEMA_VERSION:
        errs.append("cache_inventory_unsupported_schema")
    if require_unredacted and doc.get("paths_redacted") is not False:
        errs.append("cache_inventory_paths_redacted_refused")
    if doc.get("derivation_mode") not in VALID_DERIVATION_MODES:
        errs.append("cache_inventory_invalid_derivation_mode")
    if not isinstance(doc.get("derived_utc"), str) or not doc["derived_utc"].strip():
        errs.append("cache_inventory_missing_derived_utc")
    role = doc.get("source_role")
    if role not in VALID_SOURCE_ROLES:
        errs.append("cache_inventory_invalid_source_role")
    elif expected_role is not None and role != expected_role:
        errs.append("cache_inventory_source_role_mismatch")
    arch_sha = doc.get("source_archive_sha256")
    if not isinstance(arch_sha, str) or not _HEX64_RE.fullmatch(arch_sha):
        errs.append("cache_inventory_invalid_archive_sha256")
    elif expected_archive_sha256 is not None and arch_sha != expected_archive_sha256:
        errs.append("cache_inventory_archive_sha256_mismatch")

    files_map = doc.get("files_sha256")
    sym_map = doc.get("symlinks")
    if not isinstance(files_map, Mapping):
        errs.append("cache_inventory_files_map_missing")
        files_map = {}
    else:
        for k, v in files_map.items():
            if not _is_safe_rel_path(k) and not (doc.get("paths_redacted") is True and isinstance(k, str) and k.startswith("sha256:")):
                errs.append("cache_inventory_unsafe_file_key")
                break
            if not isinstance(v, str) or not _HEX64_RE.fullmatch(v):
                errs.append("cache_inventory_invalid_file_sha256")
                break
    if not isinstance(sym_map, Mapping):
        errs.append("cache_inventory_symlinks_map_missing")
        sym_map = {}
    else:
        for k, v in sym_map.items():
            if not _is_safe_rel_path(k) and not (doc.get("paths_redacted") is True and isinstance(k, str) and k.startswith("sha256:")):
                errs.append("cache_inventory_unsafe_symlink_key")
                break
            if not isinstance(v, str) or not v or "\x00" in v:
                errs.append("cache_inventory_invalid_symlink_target")
                break
    if doc.get("paths_redacted") is False and (set(files_map) & set(sym_map)):
        errs.append("cache_inventory_path_type_collision")

    fc = doc.get("files_count")
    sc = doc.get("symlinks_count")
    if not _is_nonneg_int(fc) or fc != len(files_map):
        errs.append("cache_inventory_files_count_mismatch")
    if not _is_nonneg_int(sc) or sc != len(sym_map):
        errs.append("cache_inventory_symlinks_count_mismatch")

    tb = doc.get("total_bytes")
    if not _is_nonneg_int(tb):
        errs.append("cache_inventory_total_bytes_invalid")
    elif tb > 0 and len(files_map) == 0:
        errs.append("cache_inventory_total_bytes_contradicts_empty_files")

    esc = doc.get("escaping_symlinks")
    unsup = doc.get("unsupported_entries")
    if not _is_nonneg_int(esc) or not _is_nonneg_int(unsup):
        errs.append("cache_inventory_counts_malformed")
    cov = doc.get("coverage_complete")
    if not isinstance(cov, bool):
        errs.append("cache_inventory_coverage_complete_not_bool")
    elif cov is True:
        if doc.get("cache_root_dir_seen") is not True or esc != 0 or unsup != 0 or doc.get("expected_count_mismatches") != []:
            errs.append("cache_inventory_coverage_complete_contradiction")
        ref_cmp = doc.get("reference_comparison")
        if doc.get("reference_manifest_checked") is True and (not isinstance(ref_cmp, Mapping) or ref_cmp.get("all_matched") is not True):
            errs.append("cache_inventory_reference_mismatch")

    cp = doc.get("cache_prefix")
    if cp is not None and not _is_safe_rel_path(cp):
        errs.append("cache_inventory_invalid_cache_prefix")
    ea = doc.get("excluded_areas")
    if ea is not None and (not isinstance(ea, list) or any(not _is_safe_rel_path(item) for item in ea)):
        errs.append("cache_inventory_invalid_excluded_areas")

    msp = doc.get("marker_scan_performed")
    if not isinstance(msp, bool):
        errs.append("cache_inventory_marker_scan_performed_not_bool")
    elif msp is True:
        mh = doc.get("marker_hits")
        rhbk = doc.get("raw_hits_by_kind")
        ncc = doc.get("negative_control_clean")
        st_val = doc.get("status")
        if not _is_nonneg_int(mh):
            errs.append("cache_inventory_marker_hits_invalid")
        if not isinstance(rhbk, Mapping) or any(not isinstance(rk, str) or not _is_nonneg_int(rv) for rk, rv in rhbk.items()):
            errs.append("cache_inventory_raw_hits_by_kind_invalid")
            rhbk_valid = False
        else:
            rhbk_valid = True
            if _is_nonneg_int(mh) and sum(int(rv) for rv in rhbk.values()) != int(mh):
                errs.append("cache_inventory_raw_hits_sum_mismatch")
        if not isinstance(ncc, bool):
            errs.append("cache_inventory_negative_control_clean_invalid")
        elif rhbk_valid and ncc is not (int(rhbk.get("negative_control", 0)) == 0):
            errs.append("cache_inventory_negative_control_clean_contradiction")
        if st_val not in ("clean", "contaminated", "inconclusive"):
            errs.append("cache_inventory_invalid_status")
        elif _is_nonneg_int(mh) and isinstance(ncc, bool) and isinstance(cov, bool):
            exp_st = "contaminated" if (int(mh) > 0 or not ncc) else ("clean" if cov else "inconclusive")
            if st_val != exp_st:
                errs.append("cache_inventory_status_contradiction")

        # Mandatory registry and scanner provenance for retrospective/post-run marker scans.
        rf_sha = doc.get("registry_file_sha256")
        rc_sha = doc.get("registry_canonical_sha256")
        sc_sha = doc.get("scanner_code_sha256")
        sc_mod = doc.get("scanner_module_name")
        if not isinstance(rf_sha, str) or not _HEX64_RE.fullmatch(rf_sha):
            errs.append("cache_inventory_registry_file_sha256_missing_or_invalid")
        elif expected_registry_file_sha256 is not None and rf_sha != expected_registry_file_sha256:
            errs.append("cache_inventory_registry_file_sha256_mismatch")
        if not isinstance(rc_sha, str) or not _HEX64_RE.fullmatch(rc_sha):
            errs.append("cache_inventory_registry_canonical_sha256_missing_or_invalid")
        elif expected_registry_canonical_sha256 is not None and rc_sha != expected_registry_canonical_sha256:
            errs.append("cache_inventory_registry_canonical_sha256_mismatch")
        if not isinstance(sc_sha, str) or not _HEX64_RE.fullmatch(sc_sha):
            errs.append("cache_inventory_scanner_code_sha256_missing_or_invalid")
        if not isinstance(sc_mod, str) or not sc_mod.strip():
            errs.append("cache_inventory_scanner_module_name_missing")
        if not _is_safe_rel_path(cp):
            errs.append("cache_inventory_cache_prefix_missing_or_invalid")
        if not isinstance(ea, list):
            errs.append("cache_inventory_excluded_areas_missing")
    else:
        if doc.get("marker_hits") is not None or doc.get("raw_hits_by_kind") is not None or doc.get("negative_control_clean") is not None:
            errs.append("cache_inventory_unscanned_claims_marker_results")
        if doc.get("status") != "inconclusive":
            errs.append("cache_inventory_unscanned_status_must_be_inconclusive")

    # Reject explicit synthetic flags if masquerading inside measured derivation.
    for sk in ("synthetic_only", "not_experimental_results", "simulated_only"):
        if sk in doc and doc.get(sk) is not False:
            errs.append(f"cache_inventory_non_measured_flag:{sk}")
    if "evidence_origin" in doc and doc.get("evidence_origin") != "measured":
        errs.append("cache_inventory_non_measured_origin")

    return len(errs) == 0, sorted(set(errs))
