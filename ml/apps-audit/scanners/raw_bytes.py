"""Streaming exact-marker raw-byte scanner with bounded memory (ML 1 scanner v0).

Scans binary or text regular files chunk-by-chunk without loading whole files into memory:
- Detects exact markers spanning chunk boundaries using a (max_marker_len - 1) tail buffer.
- Never double-counts overlapping buffers (tracks absolute next-valid start offset per canary).
- Handles empty files, files smaller than the buffer, repeated markers, and markers at byte 0 / EOF.
- Keeps complete counts (`counts`, null whenever incomplete) strictly separate from observed
  partial counts (`partial_counts`, actual hits observed within bytes read).
- Computes SHA-256 content digest and `all_zero` flag in the same single streaming pass.
- Never records matched bytes, surrounding text, or untrusted filenames/areas.
"""
from __future__ import annotations

import dataclasses
import hashlib
import os
from collections.abc import Mapping
from typing import Any

import snapshot_io as sio

DEFAULT_CHUNK_BYTES = 64 * 1024


@dataclasses.dataclass(frozen=True)
class FileRawScanResult:
    display_path: str
    relative_path: str
    store_bucket: str
    expected_size: int
    bytes_inspected: int
    status: str  # "ok", "unreadable", "truncated", "modified_during_scan", "disappeared"
    counts: dict[str, int | None]  # established full-file counts; None whenever status != "ok"
    partial_counts: dict[str, int | None]  # observed hits within bytes read; None if 0 bytes could be read on error
    error_code: str | None
    truncated: bool
    modified_during_scan: bool
    is_empty: bool
    all_zero: bool | None  # None when incomplete or empty; True iff full bytes_inspected > 0 and all 0x00
    file_sha256: str | None  # full-file SHA-256 only when status == "ok"


def _stat_tuple(info: os.stat_result) -> tuple[int, int, int, int]:
    return (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def scan_file_bytes(
    entry: sio.SnapshotFile,
    markers: Mapping[str, bytes],
    *,
    display_path: str | None = None,
    chunk_size: int = DEFAULT_CHUNK_BYTES,
    max_bytes: int | None = None,
) -> FileRawScanResult:
    """Scan one regular snapshot file for exact byte occurrences of every marker in markers."""
    if chunk_size < 1:
        raise ValueError("chunk_size must be at least 1")
    if max_bytes is not None and max_bytes < 0:
        raise ValueError("max_bytes must be >= 0 or None")
    shown = display_path if display_path is not None else entry.display_path
    marker_items = list(markers.items())
    for canary_id, pattern in marker_items:
        if not pattern:
            raise ValueError(f"empty marker bytes for {canary_id}")
    max_len = max((len(pattern) for _, pattern in marker_items), default=0)
    keep_tail = max(0, max_len - 1)

    seen_counts: dict[str, int] = {canary_id: 0 for canary_id, _ in marker_items}
    next_start: dict[str, int] = {canary_id: 0 for canary_id, _ in marker_items}
    digest = hashlib.sha256()
    bytes_read = 0
    seen_nonzero = False
    truncated = False
    modified = False

    try:
        fd = sio.open_regular_nofollow(entry.absolute_path)
    except FileNotFoundError:
        return FileRawScanResult(
            display_path=shown,
            relative_path=entry.relative_path,
            store_bucket=entry.store_bucket,
            expected_size=entry.size,
            bytes_inspected=0,
            status="disappeared",
            counts={cid: None for cid, _ in marker_items},
            partial_counts={cid: None for cid, _ in marker_items},
            error_code="ENOENT",
            truncated=False,
            modified_during_scan=True,
            is_empty=False,
            all_zero=None,
            file_sha256=None,
        )
    except OSError as exc:
        return FileRawScanResult(
            display_path=shown,
            relative_path=entry.relative_path,
            store_bucket=entry.store_bucket,
            expected_size=entry.size,
            bytes_inspected=0,
            status="unreadable",
            counts={cid: None for cid, _ in marker_items},
            partial_counts={cid: None for cid, _ in marker_items},
            error_code=sio.errno_code(exc),
            truncated=False,
            modified_during_scan=False,
            is_empty=False,
            all_zero=None,
            file_sha256=None,
        )

    try:
        before = os.fstat(fd)
        if _stat_tuple(before) != (entry.ino, entry.size, entry.mtime_ns, entry.ctime_ns):
            modified = True
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            tail = b""
            base_offset = 0
            while True:
                if max_bytes is not None and max_bytes > 0:
                    remaining = max_bytes - bytes_read
                    if remaining <= 0:
                        probe = handle.read(1)
                        if probe:
                            truncated = True
                        break
                    to_read = min(chunk_size, remaining)
                else:
                    to_read = chunk_size
                chunk = handle.read(to_read)
                if not chunk:
                    break
                bytes_read += len(chunk)
                digest.update(chunk)
                if not seen_nonzero and chunk.strip(b"\x00"):
                    seen_nonzero = True
                buf = tail + chunk
                if max_len:
                    for canary_id, pattern in marker_items:
                        plen = len(pattern)
                        min_pos = next_start[canary_id] - base_offset
                        pos = min_pos if min_pos > 0 else 0
                        while True:
                            idx = buf.find(pattern, pos)
                            if idx == -1:
                                break
                            seen_counts[canary_id] += 1
                            next_start[canary_id] = base_offset + idx + plen
                            pos = idx + plen
                    if keep_tail > 0:
                        if len(buf) > keep_tail:
                            base_offset += len(buf) - keep_tail
                            tail = buf[-keep_tail:]
                        else:
                            tail = buf
                    else:
                        base_offset += len(buf)
                        tail = b""
            after = os.fstat(handle.fileno())
            if _stat_tuple(after) != _stat_tuple(before):
                modified = True
            if not truncated and bytes_read < after.st_size:
                truncated = True
    except OSError as exc:
        partial = {cid: (c if bytes_read > 0 else None) for cid, c in seen_counts.items()}
        return FileRawScanResult(
            display_path=shown,
            relative_path=entry.relative_path,
            store_bucket=entry.store_bucket,
            expected_size=entry.size,
            bytes_inspected=bytes_read,
            status="unreadable",
            counts={cid: None for cid, _ in marker_items},
            partial_counts=partial,
            error_code=sio.errno_code(exc),
            truncated=True,
            modified_during_scan=modified,
            is_empty=False,
            all_zero=None,
            file_sha256=None,
        )
    finally:
        if fd != -1:
            os.close(fd)

    if modified:
        status = "modified_during_scan"
        error_code: str | None = "snapshot_modified"
    elif truncated:
        status = "truncated"
        error_code = "read_truncated"
    else:
        status = "ok"
        error_code = None

    complete_ok = status == "ok"
    is_empty = bytes_read == 0 and complete_ok
    all_zero: bool | None = None if (bytes_read == 0 or not complete_ok) else (not seen_nonzero)
    established_counts: dict[str, int | None] = (
        {cid: c for cid, c in seen_counts.items()} if complete_ok else {cid: None for cid, _ in marker_items}
    )
    partial_counts: dict[str, int | None] = {cid: c for cid, c in seen_counts.items()}
    return FileRawScanResult(
        display_path=shown,
        relative_path=entry.relative_path,
        store_bucket=entry.store_bucket,
        expected_size=entry.size,
        bytes_inspected=bytes_read,
        status=status,
        counts=established_counts,
        partial_counts=partial_counts,
        error_code=error_code,
        truncated=truncated,
        modified_during_scan=modified,
        is_empty=is_empty,
        all_zero=all_zero,
        file_sha256=digest.hexdigest() if complete_ok else None,
    )


def summarize_raw_result(item: FileRawScanResult) -> dict[str, Any]:
    """Sanitized dictionary representation containing no matched text or untrusted names."""
    return {
        "path": item.display_path,
        "store_bucket": item.store_bucket,
        "expected_size": item.expected_size,
        "bytes_inspected": item.bytes_inspected,
        "status": item.status,
        "error_code": item.error_code,
        "truncated": item.truncated,
        "modified_during_scan": item.modified_during_scan,
        "is_empty": item.is_empty,
        "all_zero": item.all_zero,
        "file_sha256": item.file_sha256,
        "total_hits_by_canary": item.counts,
        "observed_partial_hits_by_canary": item.partial_counts,
    }
