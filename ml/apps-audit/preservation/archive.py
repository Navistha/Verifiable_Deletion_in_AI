"""Streaming tar archive creation, defensive validation, and isolated extraction (ML1 P05F1).

Python 3.11 standard library only. Defaults to uncompressed POSIX.1-2001 PAX (`tarfile.PAX_FORMAT`)
with explicit decimal nanosecond `mtime` extended headers so Python float64 rounding never loses
subsecond precision. Also supports `tarfile.USTAR_FORMAT` (`--format ustar`) so integer-second
timestamp precision loss can be tested and explicitly classified.

Never executes `tar.extractall()`. Every member is validated (path traversal, absolute paths,
duplicates, case collisions, unsupported types, hard links, escaping symlinks, unsafe mode bits,
metadata validity, resource limits, streamed SHA-256 and exact truncation checks) BEFORE a single
byte is written to an isolated empty destination directory.
"""
from __future__ import annotations

import contextlib
import dataclasses
import decimal
import hashlib
import os
import posixpath
import shutil
import stat
import tarfile
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import manifest as mf

SUPPORTED_ARCHIVE_FORMATS = {
    "pax": tarfile.PAX_FORMAT,
    "ustar": tarfile.USTAR_FORMAT,
}
TAR_BLOCK_SIZE = 512
_ALLOWED_SPECIAL_HEADERS = frozenset({tarfile.XHDTYPE, tarfile.XGLTYPE})


@dataclasses.dataclass(frozen=True)
class ArchiveLimits:
    max_members: int = 10_000
    max_total_bytes: int = 2 * 1024**3
    max_member_bytes: int = 1 * 1024**3
    max_path_length: int = 4096
    max_depth: int = 64
    chunk_size: int = mf.DEFAULT_CHUNK_BYTES
    allow_symlinks: bool = True
    allow_external_symlinks: bool = False

    def validate(self) -> None:
        mf.validate_chunk_size(self.chunk_size)
        for field_name in ("max_members", "max_total_bytes", "max_member_bytes", "max_path_length", "max_depth"):
            val = getattr(self, field_name)
            if isinstance(val, bool) or not isinstance(val, int) or val < 0:
                raise mf.PreservationError("invalid_limit", f"{field_name} must be a non-negative integer", mf.EXIT_REFUSED)


@dataclasses.dataclass(frozen=True)
class ArchiveIssue:
    code: str
    category: str  # "invalid_archive" | "unsupported_condition" | "incomplete_verification"
    path: str
    detail: str

    def to_dict(self, *, redact_paths: bool) -> dict[str, str]:
        return {
            "code": self.code,
            "category": self.category,
            "path_ref": mf.path_ref(self.path, redact=redact_paths) if self.path else "",
            "detail": self.detail,
        }


def _ns_to_pax_decimal(mtime_ns: int) -> str:
    sec, nsec = divmod(int(mtime_ns), 1_000_000_000)
    return f"{sec}.{nsec:09d}"


def _parse_pax_mtime_ns(raw_value: str) -> tuple[int, int] | None:
    try:
        dec = decimal.Decimal(raw_value.strip())
    except (decimal.InvalidOperation, ValueError):
        return None
    if not dec.is_finite() or dec < 0:
        return None
    ns_dec = (dec * decimal.Decimal(1_000_000_000)).to_integral_value(rounding=decimal.ROUND_HALF_UP)
    mtime_ns = int(ns_dec)
    return mtime_ns // 1_000_000_000, mtime_ns


def _stream_file_sha256(path: Path, chunk_size: int) -> tuple[str, int]:
    sio = mf.import_snapshot_io()
    fd = sio.open_regular_nofollow(path)
    digest = hashlib.sha256()
    total = 0
    with os.fdopen(fd, "rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
    return digest.hexdigest(), total


def _add_regular_streaming(
    tf: tarfile.TarFile,
    tarinfo: tarfile.TarInfo,
    full_path: Path,
    chunk_size: int,
) -> None:
    sio = mf.import_snapshot_io()
    fd = sio.open_regular_nofollow(full_path)
    try:
        with os.fdopen(fd, "rb") as handle:
            # TarFile.addfile copies in bounded buffers when given a fileobj.
            tf.addfile(tarinfo, fileobj=handle)
    except OSError as exc:
        raise mf.PreservationError(
            "archive_read_failed",
            f"failed reading regular file for archive ({sio.errno_code(exc)})",
            mf.EXIT_INCOMPLETE,
        ) from None


def _build_tarinfo(
    entry: dict[str, Any],
    fmt_name: str,
) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name=entry["path"])
    info.mode = int(entry["mode"], 8)
    info.uid = int(entry["uid"]) if entry["uid"] is not None else 0
    info.gid = int(entry["gid"]) if entry["gid"] is not None else 0
    info.uname = ""
    info.gname = ""
    info.mtime = int(entry["mtime_s"])
    if fmt_name == "pax":
        info.pax_headers = {"mtime": _ns_to_pax_decimal(entry["mtime_ns"])}
    if entry["type"] == "dir":
        info.type = tarfile.DIRTYPE
        info.size = 0
    elif entry["type"] == "symlink":
        info.type = tarfile.SYMTYPE
        info.size = 0
        info.linkname = entry["link_target"]
    else:
        info.type = tarfile.REGTYPE
        info.size = int(entry["size"])
    return info


def create_archive(
    source_dir: Path,
    archive_path: Path,
    *,
    archive_format: str = "pax",
    label: str = "synthetic",
    chunk_size: int = mf.DEFAULT_CHUNK_BYTES,
    allow_repo_shared: bool = True,
    forbidden_overlaps: Sequence[Path] = (),
) -> dict[str, Any]:
    """Create a deterministic uncompressed tar archive of interior members without modifying source_dir.

    Archives interior members only (root directory metadata is recorded separately in
    `source_manifest["root_metadata"]`). Refuses existing archive destinations, symlink
    roots, tracked repo paths, overlapping paths, unreadable entries, unsupported special
    file types, or mid-archival source changes (including root metadata changes).
    """
    if archive_format not in SUPPORTED_ARCHIVE_FORMATS:
        raise mf.PreservationError(
            "unsupported_archive_format",
            f"unsupported archive format (expected one of {sorted(SUPPORTED_ARCHIVE_FORMATS)})",
            mf.EXIT_REFUSED,
        )
    mf.validate_chunk_size(chunk_size)
    resolved_src = mf.validate_source_dir(source_dir, allow_repo_shared=allow_repo_shared)
    target_archive = mf.validate_output_file_location(
        archive_path,
        forbidden_overlap=resolved_src,
        forbidden_overlaps=forbidden_overlaps,
    )

    # First pass: complete deterministic inventory (also verifies readability & supported types).
    src_manifest = mf.build_manifest(
        resolved_src,
        label=label,
        chunk_size=chunk_size,
        redact_paths=False,
        allow_repo_shared=allow_repo_shared,
    )
    if not src_manifest["complete"]:
        kinds = {iss["kind"] for iss in src_manifest["issues"]}
        code = mf.EXIT_PRECISION_OR_UNSUPPORTED if "unsupported_type" in kinds else mf.EXIT_INCOMPLETE
        raise mf.PreservationError(
            "source_inventory_incomplete",
            "cannot archive incomplete or unsupported source directory",
            code,
        )

    # Write to a private temp file next to the destination, fsync, and publish via os.link.
    fd, tmp_name = tempfile.mkstemp(prefix=".ml1-tar-", dir=target_archive.parent)
    tmp_path = Path(tmp_name)
    tar_fmt = SUPPORTED_ARCHIVE_FORMATS[archive_format]
    sio = mf.import_snapshot_io()
    published = False
    try:
        with os.fdopen(fd, "wb") as raw_handle:
            os.fchmod(raw_handle.fileno(), 0o600)
            with tarfile.open(fileobj=raw_handle, mode="w|", format=tar_fmt, encoding="utf-8", errors="surrogateescape") as tf:
                for entry in src_manifest["entries"]:
                    tinfo = _build_tarinfo(entry, archive_format)
                    if entry["type"] == "file":
                        _add_regular_streaming(tf, tinfo, resolved_src / entry["path"], chunk_size)
                    else:
                        tf.addfile(tinfo)
            raw_handle.flush()
            os.fsync(raw_handle.fileno())
        os.link(tmp_path, target_archive)
        published = True
    except mf.PreservationError:
        raise
    except FileExistsError:
        raise mf.PreservationError("output_exists", "refusing to overwrite existing archive file", mf.EXIT_REFUSED) from None
    except (OSError, tarfile.TarError, UnicodeEncodeError, ValueError) as exc:
        raise mf.PreservationError(
            "archive_create_failed",
            f"failed to create archive ({type(exc).__name__})",
            mf.EXIT_INCOMPLETE if isinstance(exc, OSError) else mf.EXIT_REFUSED,
        ) from None
    finally:
        with contextlib.suppress(OSError):
            tmp_path.unlink()

    dir_fsync_ok = True
    if published:
        try:
            mf._fsync_dir(target_archive.parent)
        except OSError:
            dir_fsync_ok = False

    # Post-check: verify source tree remained unchanged across archive creation.
    after_manifest = mf.build_manifest(
        resolved_src,
        label=label,
        chunk_size=chunk_size,
        redact_paths=False,
        allow_repo_shared=allow_repo_shared,
    )
    if (
        not after_manifest["complete"]
        or after_manifest["entries_sha256"] != src_manifest["entries_sha256"]
        or after_manifest["root_metadata_sha256"] != src_manifest["root_metadata_sha256"]
    ):
        raise mf.PreservationError(
            "source_changed_during_archive",
            "source directory changed during archive creation; archive kept for inspection but unverified",
            mf.EXIT_INCOMPLETE,
        )

    archive_sha, archive_bytes = _stream_file_sha256(target_archive, chunk_size)
    return {
        "archive_format": archive_format,
        "archive_sha256": archive_sha,
        "archive_bytes": archive_bytes,
        "dir_fsync_ok": dir_fsync_ok,
        "source_manifest": src_manifest,
        "summary": {
            "files": src_manifest["summary"]["files"],
            "dirs": src_manifest["summary"]["dirs"],
            "symlinks": src_manifest["summary"]["symlinks"],
            "total_file_bytes": src_manifest["summary"]["total_file_bytes"],
            "entries_sha256": src_manifest["entries_sha256"],
            "root_metadata_sha256": src_manifest["root_metadata_sha256"],
        },
        "source_unchanged": True,
    }


def _normalize_member_path(raw_name: str) -> tuple[str | None, str | None]:
    """Validate and normalize a tar member path without permitting escapes."""
    if not raw_name or "\x00" in raw_name:
        return None, "invalid_path_chars"
    if "\\" in raw_name:
        return None, "backslash_in_path"
    if raw_name.startswith("/") or (len(raw_name) >= 2 and raw_name[0].isalpha() and raw_name[1] == ":"):
        return None, "absolute_path"
    stripped = raw_name
    while stripped.startswith("./"):
        stripped = stripped[2:]
    stripped = stripped.rstrip("/")
    if not stripped or stripped == ".":
        return "", None  # root directory entry (".", "./") skipped harmlessly
    parts = stripped.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None, "path_traversal"
    norm = posixpath.normpath(stripped)
    if norm.startswith("/") or norm == ".." or norm.startswith("../"):
        return None, "path_traversal"
    return norm, None


def _symlink_escapes_root(member_path: str, link_target: str) -> bool:
    """Return True if a symlink's target is absolute or resolves outside the archive root."""
    if link_target.startswith("/") or (len(link_target) >= 2 and link_target[0].isalpha() and link_target[1] == ":"):
        return True
    if "\\" in link_target:
        return True
    parent = posixpath.dirname(member_path)
    joined = posixpath.normpath(posixpath.join(parent, link_target))
    return joined == ".." or joined.startswith("../") or joined.startswith("/")


def _check_tar_trailer(raw_handle: Any, archive_size: int, last_end_offset: int) -> bool:
    """Confirm the open archive stream contains two zero EOF blocks at/after last_end_offset."""
    if last_end_offset > archive_size or archive_size < last_end_offset + 2 * TAR_BLOCK_SIZE:
        return False
    raw_handle.seek(last_end_offset)
    trailer = raw_handle.read(2 * TAR_BLOCK_SIZE)
    return len(trailer) == 2 * TAR_BLOCK_SIZE and trailer == b"\x00" * (2 * TAR_BLOCK_SIZE)


def validate_archive(
    archive_path: Path,
    *,
    limits: ArchiveLimits | None = None,
    redact_paths: bool = True,
    return_raw_manifest: bool = False,
) -> dict[str, Any]:
    """Defensively validate a tar archive and stream-hash every regular file member.

    Never writes or extracts anything to disk. Never raises for malformed/truncated
    archives; returns structured issues and an archive manifest (when valid).
    """
    lim = limits or ArchiveLimits()
    lim.validate()
    sio = mf.import_snapshot_io()
    raw_path = Path(os.path.abspath(archive_path.expanduser()))
    try:
        st = os.lstat(raw_path)
    except FileNotFoundError:
        return _invalid_result("archive_missing", "incomplete_verification", "archive file does not exist")
    except OSError as exc:
        return _invalid_result("archive_unreadable", "incomplete_verification", sio.errno_code(exc))
    if stat.S_ISLNK(st.st_mode):
        return _invalid_result("archive_symlink_refused", "invalid_archive", "archive path must not be a symlink")
    if not stat.S_ISREG(st.st_mode):
        return _invalid_result("archive_not_regular", "invalid_archive", "archive path is not a regular file")
    if st.st_size == 0:
        return _invalid_result("archive_empty", "invalid_archive", "archive file is empty")
    if st.st_size % TAR_BLOCK_SIZE != 0:
        return _invalid_result("archive_truncated", "invalid_archive", "archive size is not a multiple of 512 bytes")

    issues: list[ArchiveIssue] = []
    entries: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    seen_lower: dict[str, str] = {}
    formats_seen: set[str] = set()
    total_file_bytes = 0
    files_count = 0
    dirs_count = 0
    symlinks_count = 0
    last_end_offset = 0
    archive_sha_h = hashlib.sha256()

    try:
        fd = sio.open_regular_nofollow(raw_path)
        with os.fdopen(fd, "rb") as raw_handle:
            # Verify archive readability and compute SHA-256 while streaming tar members.
            while chunk := raw_handle.read(lim.chunk_size):
                archive_sha_h.update(chunk)
            raw_handle.seek(0)
            with tarfile.open(fileobj=raw_handle, mode="r:", encoding="utf-8", errors="surrogateescape") as tf:
                member_count = 0
                while True:
                    try:
                        member = tf.next()
                    except (tarfile.TarError, EOFError, OSError) as exc:
                        issues.append(ArchiveIssue("archive_corrupt_header", "invalid_archive", "", type(exc).__name__))
                        break
                    if member is None:
                        break
                    if member.type in _ALLOWED_SPECIAL_HEADERS:
                        continue

                    member_count += 1
                    if member_count > lim.max_members:
                        issues.append(ArchiveIssue("max_members_exceeded", "incomplete_verification", "", f">{lim.max_members}"))
                        break

                    norm_path, path_err = _normalize_member_path(member.name)
                    if path_err is not None:
                        issues.append(ArchiveIssue(path_err, "invalid_archive", member.name[:128], path_err))
                        continue
                    if norm_path == "":
                        # Skip root dir placeholder while still advancing trailer offset.
                        last_end_offset = max(last_end_offset, member.offset_data)
                        continue
                    assert norm_path is not None

                    if len(norm_path) > lim.max_path_length:
                        issues.append(ArchiveIssue("max_path_length_exceeded", "invalid_archive", norm_path[:64], "too_long"))
                        continue
                    depth = len(norm_path.split("/"))
                    if depth > lim.max_depth:
                        issues.append(ArchiveIssue("max_depth_exceeded", "invalid_archive", norm_path, f"depth={depth}"))
                        continue
                    if norm_path in seen_paths:
                        issues.append(ArchiveIssue("duplicate_member", "invalid_archive", norm_path, "duplicate_normalized_path"))
                        continue
                    low = norm_path.lower()
                    if low in seen_lower:
                        issues.append(ArchiveIssue("case_collision", "invalid_archive", norm_path, "case_insensitive_collision"))
                        continue
                    seen_paths.add(norm_path)
                    seen_lower[low] = norm_path

                    # Reject unsupported or unsafe types (incl. hard links, FIFOs, sockets, devices).
                    if member.islnk():
                        issues.append(ArchiveIssue("hardlink_refused", "unsupported_condition", norm_path, "hardlink"))
                        continue
                    if member.isdev() or member.isfifo() or member.isblk() or member.ischr():
                        issues.append(ArchiveIssue("unsupported_member_type", "unsupported_condition", norm_path, "special_file"))
                        continue
                    if not (member.isreg() or member.isdir() or member.issym()):
                        issues.append(ArchiveIssue("unsupported_member_type", "unsupported_condition", norm_path, "unknown_type"))
                        continue

                    # Metadata checks.
                    if member.mode < 0 or member.mode > 0o7777:
                        issues.append(ArchiveIssue("invalid_mode", "invalid_archive", norm_path, "mode_out_of_range"))
                        continue
                    if member.mode & 0o6000:
                        issues.append(ArchiveIssue("unsafe_mode_bits", "invalid_archive", norm_path, "setuid_or_setgid"))
                        continue
                    if member.uid < 0 or member.gid < 0:
                        issues.append(ArchiveIssue("invalid_ownership", "invalid_archive", norm_path, "negative_uid_or_gid"))
                        continue

                    pax_headers = getattr(member, "pax_headers", None) or {}
                    if "mtime" in pax_headers:
                        parsed_mt = _parse_pax_mtime_ns(str(pax_headers["mtime"]))
                        if parsed_mt is None:
                            issues.append(ArchiveIssue("invalid_pax_mtime", "invalid_archive", norm_path, "bad_pax_mtime"))
                            continue
                        mtime_s, mtime_ns = parsed_mt
                        mtime_prec = "ns"
                        formats_seen.add("pax")
                    elif pax_headers:
                        # GNU tar 1.35 `--format=posix` omits the PAX `mtime` extended header when
                        # a member's mtime is an exact whole integer second, while still writing
                        # other POSIX extended headers (e.g. `atime`, `ctime`, `path`).
                        if isinstance(member.mtime, bool) or not isinstance(member.mtime, (int, float)) or member.mtime < 0:
                            issues.append(ArchiveIssue("invalid_mtime", "invalid_archive", norm_path, "bad_mtime"))
                            continue
                        mtime_s = int(member.mtime)
                        mtime_ns = mtime_s * 1_000_000_000
                        mtime_prec = "ns"
                        formats_seen.add("pax")
                    else:
                        if isinstance(member.mtime, bool) or not isinstance(member.mtime, (int, float)) or member.mtime < 0:
                            issues.append(ArchiveIssue("invalid_mtime", "invalid_archive", norm_path, "bad_mtime"))
                            continue
                        mtime_s = int(member.mtime)
                        mtime_ns = mtime_s * 1_000_000_000
                        mtime_prec = "s"
                        formats_seen.add("ustar")

                    if member.issym():
                        if not lim.allow_symlinks:
                            issues.append(ArchiveIssue("symlink_refused", "unsupported_condition", norm_path, "symlinks_disallowed"))
                            continue
                        target = member.linkname
                        if not target or "\x00" in target:
                            issues.append(ArchiveIssue("invalid_symlink_target", "invalid_archive", norm_path, "empty_or_nul"))
                            continue
                        if not lim.allow_external_symlinks and _symlink_escapes_root(norm_path, target):
                            issues.append(ArchiveIssue("escaping_symlink", "invalid_archive", norm_path, "escapes_root"))
                            continue
                        symlinks_count += 1
                        last_end_offset = max(last_end_offset, member.offset_data)
                        entries.append({
                            "path": norm_path,
                            "type": "symlink",
                            "size": None,
                            "sha256": None,
                            "mode": f"{stat.S_IMODE(member.mode):04o}",
                            "uid": int(member.uid),
                            "gid": int(member.gid),
                            "link_target": target,
                            "mtime_s": mtime_s,
                            "mtime_ns": mtime_ns,
                            "mtime_precision": mtime_prec,
                            "fs_info": {"ino": None, "atime_ns": None, "ctime_ns": None, "dir_size": None, "nlink": None},
                        })
                        continue

                    if member.isdir():
                        dirs_count += 1
                        last_end_offset = max(last_end_offset, member.offset_data)
                        entries.append({
                            "path": norm_path,
                            "type": "dir",
                            "size": None,
                            "sha256": None,
                            "mode": f"{stat.S_IMODE(member.mode):04o}",
                            "uid": int(member.uid),
                            "gid": int(member.gid),
                            "link_target": None,
                            "mtime_s": mtime_s,
                            "mtime_ns": mtime_ns,
                            "mtime_precision": mtime_prec,
                            "fs_info": {"ino": None, "atime_ns": None, "ctime_ns": None, "dir_size": None, "nlink": None},
                        })
                        continue

                    # Regular file: verify size limits and stream-hash payload bytes.
                    if member.size < 0 or member.size > lim.max_member_bytes:
                        issues.append(ArchiveIssue("max_member_bytes_exceeded", "incomplete_verification", norm_path, f">{lim.max_member_bytes}"))
                        break
                    if total_file_bytes + member.size > lim.max_total_bytes:
                        issues.append(ArchiveIssue("max_total_bytes_exceeded", "incomplete_verification", norm_path, f">{lim.max_total_bytes}"))
                        break

                    padded = ((member.size + TAR_BLOCK_SIZE - 1) // TAR_BLOCK_SIZE) * TAR_BLOCK_SIZE
                    if member.offset_data + member.size > st.st_size:
                        issues.append(ArchiveIssue("archive_truncated", "invalid_archive", norm_path, "payload_past_eof"))
                        break

                    extracted = tf.extractfile(member)
                    if extracted is None:
                        issues.append(ArchiveIssue("archive_unreadable_member", "invalid_archive", norm_path, "no_stream"))
                        continue
                    digest = hashlib.sha256()
                    actual_read = 0
                    try:
                        with extracted:
                            while chunk := extracted.read(lim.chunk_size):
                                digest.update(chunk)
                                actual_read += len(chunk)
                    except (tarfile.TarError, EOFError, OSError) as exc:
                        issues.append(ArchiveIssue("archive_truncated", "invalid_archive", norm_path, type(exc).__name__))
                        break
                    if actual_read != member.size:
                        issues.append(ArchiveIssue("archive_truncated", "invalid_archive", norm_path, "short_member_read"))
                        break

                    files_count += 1
                    total_file_bytes += actual_read
                    last_end_offset = max(last_end_offset, member.offset_data + padded)
                    entries.append({
                        "path": norm_path,
                        "type": "file",
                        "size": actual_read,
                        "sha256": digest.hexdigest(),
                        "mode": f"{stat.S_IMODE(member.mode):04o}",
                        "uid": int(member.uid),
                        "gid": int(member.gid),
                        "link_target": None,
                        "mtime_s": mtime_s,
                        "mtime_ns": mtime_ns,
                        "mtime_precision": mtime_prec,
                        "fs_info": {"ino": None, "atime_ns": None, "ctime_ns": None, "dir_size": None, "nlink": None},
                    })
            # Reject archives missing proper two-block EOF trailer (catches silent truncation).
            if not issues and not _check_tar_trailer(raw_handle, st.st_size, last_end_offset):
                issues.append(ArchiveIssue("archive_missing_eof_trailer", "invalid_archive", "", "truncated_or_missing_eof"))
    except (tarfile.TarError, EOFError, OSError, ValueError) as exc:
        issues.append(ArchiveIssue("archive_open_failed", "invalid_archive", "", type(exc).__name__))

    # Reject archives where a non-directory path appears as a parent component of another entry.
    type_by_path = {e["path"]: e["type"] for e in entries}
    for e in entries:
        parts = e["path"].split("/")
        for depth_i in range(1, len(parts)):
            ancestor = "/".join(parts[:depth_i])
            if ancestor in type_by_path and type_by_path[ancestor] != "dir":
                issues.append(ArchiveIssue("parent_not_directory", "invalid_archive", e["path"], "ancestor_conflict"))

    entries.sort(key=lambda item: item["path"])
    cats = {iss.category for iss in issues}
    if "invalid_archive" in cats:
        valid_status = "invalid_archive"
    elif "unsupported_condition" in cats:
        valid_status = "unsupported_condition"
    elif "incomplete_verification" in cats:
        valid_status = "incomplete_verification"
    else:
        valid_status = "valid"

    archive_fmt = (
        "pax" if formats_seen == {"pax"}
        else "ustar" if formats_seen == {"ustar"}
        else ("mixed" if formats_seen else "empty")
    )
    valid = valid_status == "valid"
    manifest_doc = {
        "format": mf.MANIFEST_FORMAT,
        "schema_version": mf.SCHEMA_VERSION,
        "manifest_mode": mf.MANIFEST_MODE_OPERATIONAL,
        "paths_redacted": False,
        "restorable": valid,
        "source_kind": "archive",
        "source_label": "archive",
        "archive_format": archive_fmt,
        "ownership_supported": True,
        "mtime_precision": "s" if archive_fmt == "ustar" else ("mixed" if archive_fmt == "mixed" else "ns"),
        "created_at": mf.utc_now(),
        "complete": valid,
        "root_metadata": None,
        "root_metadata_sha256": None,
        "entries_sha256": mf.compute_entries_sha256(entries) if valid else None,
        "summary": {
            "files": files_count,
            "dirs": dirs_count,
            "symlinks": symlinks_count,
            "total_file_bytes": total_file_bytes,
            "unsupported": sum(1 for i in issues if i.category == "unsupported_condition"),
            "unreadable": sum(1 for i in issues if i.category == "incomplete_verification"),
            "changed_during_inventory": 0,
            "issue_count": len(issues),
        },
        "issues": [i.to_dict(redact_paths=redact_paths) for i in issues],
        "entries": entries if (valid and return_raw_manifest) else [],
    }
    if return_raw_manifest and valid:
        archive_manifest: dict[str, Any] | None = manifest_doc
    elif valid:
        archive_manifest = {**manifest_doc, "entries": entries}
    else:
        archive_manifest = None

    return {
        "status": valid_status,
        "valid": valid,
        "archive_sha256": archive_sha_h.hexdigest(),
        "archive_bytes": int(st.st_size),
        "archive_format": archive_fmt,
        "limits_applied": dataclasses.asdict(lim),
        "summary": manifest_doc["summary"],
        "issues": [i.to_dict(redact_paths=redact_paths) for i in issues],
        "archive_manifest": archive_manifest if not redact_paths or return_raw_manifest else None,
        "entries_sha256": manifest_doc["entries_sha256"],
    }


def _invalid_result(code: str, category: str, detail: str) -> dict[str, Any]:
    return {
        "status": category,
        "valid": False,
        "archive_sha256": None,
        "archive_bytes": None,
        "archive_format": None,
        "limits_applied": None,
        "summary": {
            "files": 0,
            "dirs": 0,
            "symlinks": 0,
            "total_file_bytes": 0,
            "unsupported": 1 if category == "unsupported_condition" else 0,
            "unreadable": 1 if category == "incomplete_verification" else 0,
            "changed_during_inventory": 0,
            "issue_count": 1,
        },
        "issues": [{"code": code, "category": category, "path_ref": "", "detail": detail}],
        "archive_manifest": None,
        "entries_sha256": None,
    }


def _validate_restore_destination(
    dest: Path,
    archive_path: Path,
    *,
    allow_repo_shared: bool = True,
    forbidden_overlaps: Sequence[Path] = (),
) -> tuple[Path, bool]:
    """Validate destination is absent or empty, non-symlink, safe, and disjoint from archive and protected paths."""
    dc = mf.import_deploycheck()
    raw = Path(os.path.abspath(dest.expanduser()))
    if os.path.lexists(raw):
        info = os.lstat(raw)
        if stat.S_ISLNK(info.st_mode):
            raise mf.PreservationError("restore_symlink_refused", "restore destination must not be a symlink", mf.EXIT_REFUSED)
        if not stat.S_ISDIR(info.st_mode):
            raise mf.PreservationError("restore_not_dir", "restore destination exists and is not a directory", mf.EXIT_REFUSED)
        if any(raw.iterdir()):
            raise mf.PreservationError("restore_not_empty", "refusing to restore into a non-empty directory", mf.EXIT_REFUSED)
        existed = True
    else:
        if not raw.parent.exists() or not raw.parent.is_dir():
            raise mf.PreservationError("restore_parent_missing", "restore parent directory does not exist", mf.EXIT_REFUSED)
        existed = False

    resolved = mf.resolve_path_lexical(raw)
    home = Path.home().resolve()
    if resolved == Path(resolved.anchor) or resolved == home:
        raise mf.PreservationError("restore_too_broad", "refusing to restore to filesystem root or home", mf.EXIT_REFUSED)
    if mf.paths_overlap(resolved, mf.resolve_path_lexical(archive_path)):
        raise mf.PreservationError("restore_overlaps_archive", "restore destination must not overlap the archive", mf.EXIT_REFUSED)
    for protected in forbidden_overlaps:
        if mf.paths_overlap(resolved, mf.resolve_path_lexical(protected)):
            raise mf.PreservationError(
                "restore_overlaps_protected_path",
                "restore destination must not overlap the source or other protected paths",
                mf.EXIT_REFUSED,
            )

    repo_root = dc.find_repo_root(resolved.parent)
    if repo_root is not None:
        rroot = repo_root.resolve()
        if resolved == rroot or rroot in resolved.parents:
            shared = rroot / "shared"
            if not allow_repo_shared or resolved == shared or shared not in resolved.parents:
                raise mf.PreservationError(
                    "restore_tracked_repo_refused",
                    "refusing to restore into a tracked repository directory",
                    mf.EXIT_REFUSED,
                )
    return resolved, existed


def validate_roundtrip_paths(
    source_dir: Path,
    archive_path: Path,
    restore_dir: Path,
    *,
    report_path: Path | None = None,
    allow_repo_shared: bool = True,
) -> tuple[Path, Path, Path, Path | None]:
    """Validate all roundtrip paths are safe and pairwise disjoint before creating any output."""
    resolved_src = mf.validate_source_dir(source_dir, allow_repo_shared=allow_repo_shared)
    resolved_archive = mf.validate_output_file_location(
        archive_path,
        forbidden_overlaps=(resolved_src, restore_dir) + ((report_path,) if report_path is not None else ()),
    )
    resolved_restore, _ = _validate_restore_destination(
        restore_dir,
        resolved_archive,
        allow_repo_shared=allow_repo_shared,
        forbidden_overlaps=(resolved_src,) + ((report_path,) if report_path is not None else ()),
    )
    resolved_report: Path | None = None
    if report_path is not None:
        resolved_report = mf.validate_output_file_location(
            report_path,
            forbidden_overlaps=(resolved_src, resolved_archive, resolved_restore),
        )
    return resolved_src, resolved_archive, resolved_restore, resolved_report


def extract_archive_safe(
    archive_path: Path,
    dest_dir: Path,
    *,
    limits: ArchiveLimits | None = None,
    allow_repo_shared: bool = True,
    forbidden_overlaps: Sequence[Path] = (),
) -> dict[str, Any]:
    """Validate an archive completely, then extract member-by-member into an isolated empty dir."""
    lim = limits or ArchiveLimits()
    # Validate destination safety and disjointness before reading/extracting.
    resolved_dest, existed = _validate_restore_destination(
        dest_dir,
        archive_path,
        allow_repo_shared=allow_repo_shared,
        forbidden_overlaps=forbidden_overlaps,
    )
    validation = validate_archive(archive_path, limits=lim, redact_paths=False, return_raw_manifest=True)
    if not validation["valid"] or validation["archive_manifest"] is None:
        code = (
            mf.EXIT_PRECISION_OR_UNSUPPORTED
            if validation["status"] == "unsupported_condition"
            else (mf.EXIT_INCOMPLETE if validation["status"] == "incomplete_verification" else mf.EXIT_DIFF_OR_INVALID)
        )
        raise mf.PreservationError(
            validation["status"],
            f"refusing to extract archive: {validation['status']}",
            code,
        )

    arch_manifest = validation["archive_manifest"]
    expected_by_path = {e["path"]: e for e in arch_manifest["entries"]}
    is_root = hasattr(os, "geteuid") and os.geteuid() == 0
    ownership_applied = is_root

    created_paths: list[Path] = []
    if not existed:
        resolved_dest.mkdir(mode=0o700, parents=False, exist_ok=False)

    dir_entries: list[dict[str, Any]] = []
    sio = mf.import_snapshot_io()
    try:
        fd = sio.open_regular_nofollow(Path(os.path.abspath(archive_path.expanduser())))
        with os.fdopen(fd, "rb") as raw_handle:
            with tarfile.open(fileobj=raw_handle, mode="r:", encoding="utf-8", errors="surrogateescape") as tf:
                # Pass 1: create directories (writable 0700 until final modes applied in reverse order).
                for entry in arch_manifest["entries"]:
                    if entry["type"] == "dir":
                        target = resolved_dest / entry["path"]
                        target.mkdir(mode=0o700, parents=True, exist_ok=True)
                        dir_entries.append(entry)
                # Pass 2: stream regular files & create symlinks.
                for member in tf:
                    if member.type in _ALLOWED_SPECIAL_HEADERS:
                        continue
                    norm_path, err = _normalize_member_path(member.name)
                    if err is not None or not norm_path:
                        continue
                    entry = expected_by_path[norm_path]
                    target = resolved_dest / norm_path
                    if entry["type"] == "dir":
                        continue
                    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    if entry["type"] == "symlink":
                        os.symlink(entry["link_target"], target)
                        created_paths.append(target)
                        if os.utime in os.supports_follow_symlinks:
                            with contextlib.suppress(NotImplementedError):
                                os.utime(target, ns=(entry["mtime_ns"], entry["mtime_ns"]), follow_symlinks=False)
                        if is_root and hasattr(os, "lchown"):
                            os.lchown(target, entry["uid"], entry["gid"])
                        continue

                    extracted = tf.extractfile(member)
                    if extracted is None:
                        raise mf.PreservationError("archive_unreadable_member", "cannot read member stream", mf.EXIT_DIFF_OR_INVALID)
                    digest = hashlib.sha256()
                    out_fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    created_paths.append(target)
                    with extracted, os.fdopen(out_fd, "wb") as out_h:
                        while chunk := extracted.read(lim.chunk_size):
                            digest.update(chunk)
                            out_h.write(chunk)
                        out_h.flush()
                        os.fsync(out_h.fileno())
                    if digest.hexdigest() != entry["sha256"]:
                        raise mf.PreservationError("extract_hash_mismatch", "extracted file hash mismatch", mf.EXIT_DIFF_OR_INVALID)
                    os.chmod(target, int(entry["mode"], 8))
                    os.utime(target, ns=(entry["mtime_ns"], entry["mtime_ns"]))
                    if is_root:
                        os.chown(target, entry["uid"], entry["gid"])

        # Pass 3: apply dir timestamps, ownership (if root), and final modes deepest-first.
        for entry in sorted(dir_entries, key=lambda e: len(e["path"].split("/")), reverse=True):
            target = resolved_dest / entry["path"]
            if is_root:
                os.chown(target, entry["uid"], entry["gid"])
            os.utime(target, ns=(entry["mtime_ns"], entry["mtime_ns"]))
            os.chmod(target, int(entry["mode"], 8))
    except BaseException:
        if not existed:
            shutil.rmtree(resolved_dest, ignore_errors=True)
        else:
            for item in reversed(created_paths):
                with contextlib.suppress(OSError):
                    item.unlink()
            for entry in sorted(dir_entries, key=lambda e: len(e["path"].split("/")), reverse=True):
                with contextlib.suppress(OSError):
                    (resolved_dest / entry["path"]).rmdir()
        raise

    return {
        "status": "extracted",
        "archive_sha256": validation["archive_sha256"],
        "archive_format": validation["archive_format"],
        "ownership_applied": ownership_applied,
        "summary": validation["summary"],
        "entries_sha256": validation["entries_sha256"],
    }
