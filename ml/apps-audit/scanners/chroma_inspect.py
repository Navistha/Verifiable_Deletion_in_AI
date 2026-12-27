"""Chroma 1.5.9 read-only store inspection (ML 1 scanner v0, stdlib only).

Inspects a disposable working copy of vector_db/chroma.sqlite3 (plus any side files) and
independently enumerates physical segment directories under vector_db/:
- Keeps logical text occurrences separate from distinct matching logical records:
  - embedding_metadata: distinct `id` (embedding row ID; rowid fallback)
  - embedding_fulltext_search_content: distinct `id` (counted once; FTS5 virtual view checked
    separately for drift and NEVER added to occurrences or record counts)
  - embeddings_queue: distinct `seq_id` (rowid fallback)
  Records across the three storages are keyed by (storage, row_key); they may refer to the
  same underlying document/chunk and are not assumed to be distinct documents.
- When inspection is incomplete, established totals stay None (null) while verified hits from
  readable tables stay in `observed_partial_*`.
- Hashes untrusted collection names and non-UUID segment directory names.
- Validates FLOAT32 vectors in `embeddings_queue` (byte length, finiteness, encoding, optional
  collection dimension) without claiming vectors imply recoverable plaintext.
- Leaves HNSW binary graph decoding and Chroma Python API comparison explicitly pending.
"""
from __future__ import annotations

import math
import os
import sqlite3
import stat
import struct
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import raw_bytes as rb
import snapshot_io as sio
import sqlite_inspect as sqli

REQUIRED_CHROMA_TABLES = (
    "collections",
    "segments",
    "embeddings",
    "embedding_metadata",
    "embeddings_queue",
)
FTS_VIRTUAL_TABLE = "embedding_fulltext_search"
FTS_CONTENT_TABLE = "embedding_fulltext_search_content"


def _safe_uuid_or_hash(raw: Any, prefix: str) -> str:
    text = str(raw) if raw is not None else ""
    if sio.UUID_LIKE_RE.fullmatch(text):
        return text
    return f"{prefix}:{sio.short_sha256(text)}"


def _safe_collection_label(raw_name: Any, mappings: sio.AppMappings | None) -> str:
    text = str(raw_name) if raw_name is not None else ""
    if mappings is not None and text in mappings.collection_names_to_canary:
        return f"mapped:{mappings.collection_names_to_canary[text]}"
    return f"col:{sio.short_sha256(text)}"


def _safe_segment_filename(name: str) -> str:
    return name if name in sio.KNOWN_SEGMENT_FILES else f"sha256:{sio.short_sha256(name)}"


def _validate_float32_vector(
    blob: Any,
    encoding: Any,
    expected_dim: int | None,
) -> tuple[bool, int | None, str | None]:
    """Validate one embeddings_queue vector blob. Returns (valid, dim, error_code)."""
    enc = str(encoding).upper() if encoding is not None else ""
    if enc != "FLOAT32":
        return False, None, f"unsupported_encoding:{enc or 'missing'}"
    if not isinstance(blob, (bytes, bytearray, memoryview)):
        return False, None, "vector_not_bytes"
    raw = bytes(blob)
    if len(raw) == 0:
        return False, None, "vector_empty"
    if len(raw) % 4 != 0:
        return False, None, "vector_byte_length_not_multiple_of_4"
    dim = len(raw) // 4
    values = struct.unpack(f"<{dim}f", raw)
    if not all(math.isfinite(v) for v in values):
        return False, dim, "vector_non_finite_value"
    if expected_dim is not None and dim != expected_dim:
        return False, dim, "vector_dimension_mismatch"
    return True, dim, None


def _is_vector_segment(seg_type: Any, scope: Any) -> bool:
    s_scope = str(scope).upper() if scope is not None else ""
    s_type = str(seg_type).lower() if seg_type is not None else ""
    return s_scope == "VECTOR" or "hnsw" in s_type


def _enumerate_segment_dirs(
    vector_db_dir: Path,
    raw_by_rel: Mapping[str, rb.FileRawScanResult],
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Independently list subdirectories under vector_db/ without following symlinks."""
    found: dict[str, dict[str, Any]] = {}
    issues: list[str] = []
    if not vector_db_dir.exists():
        return found, ["vector_db_dir_missing"]
    try:
        entries = sorted(os.scandir(vector_db_dir), key=lambda e: e.name)
    except OSError as exc:
        return found, [f"vector_db_unreadable:{sio.errno_code(exc)}"]
    for entry in entries:
        try:
            info = os.lstat(entry.path)
        except OSError as exc:
            issues.append(f"segment_entry_unreadable:{sio.errno_code(exc)}")
            continue
        if stat.S_ISLNK(info.st_mode):
            issues.append("vector_db_symlink_skipped")
            continue
        if not stat.S_ISDIR(info.st_mode):
            continue
        dir_id = entry.name
        safe_dir = _safe_uuid_or_hash(dir_id, "segdir")
        seg_files: list[dict[str, Any]] = []
        try:
            sub_entries = sorted(os.scandir(entry.path), key=lambda e: e.name)
        except OSError as exc:
            issues.append(f"segment_dir_unreadable:{safe_dir}:{sio.errno_code(exc)}")
            found[dir_id] = {"segment_dir": safe_dir, "files": [], "readable": False}
            continue
        for sub in sub_entries:
            rel_posix = f"vector_db/{dir_id}/{sub.name}"
            try:
                sinfo = os.lstat(sub.path)
            except OSError as exc:
                issues.append(f"segment_file_unreadable:{sio.errno_code(exc)}")
                continue
            if stat.S_ISLNK(sinfo.st_mode) or not stat.S_ISREG(sinfo.st_mode):
                issues.append("segment_non_regular_entry_skipped")
                continue
            raw_item = raw_by_rel.get(rel_posix)
            seg_files.append({
                "name": _safe_segment_filename(sub.name),
                "bytes": sinfo.st_size,
                "all_zero": raw_item.all_zero if raw_item is not None else None,
                "raw_scan_status": raw_item.status if raw_item is not None else "not_scanned",
                "raw_hits_by_canary": raw_item.counts if raw_item is not None else None,
                "raw_partial_hits_by_canary": raw_item.partial_counts if raw_item is not None else None,
            })
        found[dir_id] = {
            "segment_dir": safe_dir,
            "readable": True,
            "files": seg_files,
            "hnsw_binary_decode": "pending",
            "all_zero_note": "all_zero_does_not_establish_absence_of_embeddings",
        }
    return found, issues


def inspect_chroma_store(
    vector_db_dir: Path,
    work_dir: Path,
    markers: Mapping[str, str],
    raw_by_rel: Mapping[str, rb.FileRawScanResult],
    *,
    mappings: sio.AppMappings | None = None,
    raw_bundle_sha256: Mapping[str, str | None] | None = None,
) -> dict[str, Any]:
    """Inspect Chroma 1.5.9 SQLite state + physical segment directories independently."""
    sp = sio.import_store_probe()
    canary_ids = list(markers.keys())
    occ_by_storage: dict[str, dict[str, int]] = {
        "embedding_metadata": {cid: 0 for cid in canary_ids},
        "fts_content": {cid: 0 for cid in canary_ids},
        "embeddings_queue_metadata": {cid: 0 for cid in canary_ids},
    }
    recs_by_storage: dict[str, dict[str, set[str]]] = {
        "embedding_metadata": {cid: set() for cid in canary_ids},
        "fts_content": {cid: set() for cid in canary_ids},
        "embeddings_queue_metadata": {cid: set() for cid in canary_ids},
    }
    any_storage_read = False

    result: dict[str, Any] = {
        "status": "inconclusive",
        "complete": False,
        "opened": False,
        "vector_db_present": vector_db_dir.exists() and vector_db_dir.is_dir(),
        "chroma_sqlite_present": False,
        "journal_mode_header": None,
        "open_mode": None,
        "side_files_copied": [],
        "issues": [],
        "missing_tables": [],
        "collections": [],
        "segments_in_db": [],
        "physical_segment_dirs": [],
        "matched_segment_dirs": [],
        "unmatched_segment_dirs": [],
        "missing_vector_segment_dirs": [],
        "logical_text_occurrences_by_canary": {cid: None for cid in canary_ids},
        "logical_record_count_by_canary": {cid: None for cid in canary_ids},
        "observed_partial_text_occurrences_by_canary": {cid: None for cid in canary_ids},
        "observed_partial_record_count_by_canary": {cid: None for cid in canary_ids},
        "hits_by_storage": {},
        "record_identity_note": (
            "Distinct records are keyed by (storage, row_id) across embedding_metadata, "
            "embedding_fulltext_search_content and embeddings_queue. Multiple storage records may "
            "represent the same underlying document or chunk; FTS5 virtual view is never double-counted."
        ),
        "fts_virtual_view_check": {
            "virtual_table_present": False,
            "content_table_present": False,
            "is_virtual_view": None,
            "counted_in_logical_total": False,
            "virtual_text_occurrences_by_canary": None,
            "agrees_with_content_table": None,
            "status": "not_present",
        },
        "queue_vectors": {
            "total_rows": None,
            "valid_vectors": 0,
            "malformed_vectors": 0,
            "encoding_counts": {},
            "dimensions_observed": [],
            "malformed_reasons": [],
            "note": "vector_existence_does_not_establish_recoverable_plaintext",
        },
        "hnsw_binary_decode": "pending",
        "chromadb_api_comparison": "pending_isolated_validation",
        "source_copy_sha256": {},
    }

    phys_dirs, phys_issues = _enumerate_segment_dirs(vector_db_dir, raw_by_rel)
    result["issues"].extend(phys_issues)
    result["physical_segment_dirs"] = [phys_dirs[k] for k in sorted(phys_dirs)]

    chroma_db = vector_db_dir / "chroma.sqlite3"
    if not chroma_db.exists() or chroma_db.is_symlink():
        result["issues"].append("chroma_sqlite_missing")
        result["unmatched_segment_dirs"] = sorted(_safe_uuid_or_hash(k, "segdir") for k in phys_dirs)
        return result
    result["chroma_sqlite_present"] = True

    try:
        copy_info = sio.copy_sqlite_bundle(chroma_db, work_dir, "chroma_db")
    except OSError as exc:
        result["issues"].append(f"copy_failed:{sio.errno_code(exc)}")
        result["unmatched_segment_dirs"] = sorted(_safe_uuid_or_hash(k, "segdir") for k in phys_dirs)
        return result
    result["source_copy_sha256"] = dict(copy_info.sha256_by_name)
    result["issues"].extend(sqli._check_bundle_hashes(copy_info, raw_bundle_sha256))

    conn, meta = sqli.open_copy_sqlite(copy_info)
    result["journal_mode_header"] = meta["journal_mode_header"]
    result["side_files_copied"] = meta["side_files_copied"]
    result["open_mode"] = meta["open_mode"]
    result["issues"].extend(meta["issues"])
    if conn is None:
        result["unmatched_segment_dirs"] = sorted(_safe_uuid_or_hash(k, "segdir") for k in phys_dirs)
        return result
    result["opened"] = True

    db_seg_ids: set[str] = set()
    db_vector_seg_ids: set[str] = set()
    col_dims_by_id: dict[str, int | None] = {}
    col_dims_by_topic: dict[str, int | None] = {}
    try:
        master_rows = list(conn.execute("SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"))
        table_set = {r[0] for r in master_rows}
        sql_by_table = {r[0]: (r[1] or "") for r in master_rows}
        missing = [t for t in REQUIRED_CHROMA_TABLES if t not in table_set]
        result["missing_tables"] = missing
        if missing:
            result["issues"].append("missing_required_chroma_tables")

        if "collections" in table_set:
            ccols = sp._columns(conn, "collections")
            sel = "id, name" + (", dimension" if "dimension" in ccols else ", NULL")
            try:
                emb_counts: dict[Any, int] | None = None
                if {"segments", "embeddings"} <= table_set:
                    emb_counts = {
                        cid: int(cnt) for cid, cnt in conn.execute(
                            "SELECT s.collection, count(e.id) FROM embeddings e JOIN segments s ON e.segment_id = s.id GROUP BY s.collection"
                        )
                    }
                for col_id, col_name, dim in conn.execute(f"SELECT {sel} FROM collections ORDER BY name"):
                    col_id_s = str(col_id)
                    col_dim = dim if isinstance(dim, int) and not isinstance(dim, bool) else None
                    col_dims_by_id[col_id_s] = col_dim
                    mapped_canary = mappings.collection_names_to_canary.get(str(col_name)) if mappings is not None else None
                    result["collections"].append({
                        "collection_id": _safe_uuid_or_hash(col_id_s, "colid"),
                        "name_label": _safe_collection_label(col_name, mappings),
                        "mapped_canary_id": mapped_canary,
                        "dimension": col_dim,
                        "embeddings_count": emb_counts.get(col_id, 0) if emb_counts is not None else None,
                    })
            except sqlite3.Error as exc:
                result["issues"].append(f"collections_scan_failed:{type(exc).__name__}")

        if "segments" in table_set:
            scols = sp._columns(conn, "segments")
            col_expr = "collection" if "collection" in scols else "NULL"
            type_expr = "type" if "type" in scols else "NULL"
            scope_expr = "scope" if "scope" in scols else "NULL"
            topic_expr = "topic" if "topic" in scols else "NULL"
            try:
                for sid, scol, stype, sscope, stopic in conn.execute(
                    f"SELECT id, {col_expr}, {type_expr}, {scope_expr}, {topic_expr} FROM segments ORDER BY id"
                ):
                    sid_s = str(sid)
                    db_seg_ids.add(sid_s)
                    if _is_vector_segment(stype, sscope):
                        db_vector_seg_ids.add(sid_s)
                    if isinstance(stopic, str) and stopic:
                        col_dims_by_topic[stopic] = col_dims_by_id.get(str(scol))
                    safe_scope = str(sscope) if str(sscope) in ("VECTOR", "METADATA") else "other"
                    result["segments_in_db"].append({
                        "segment_id": _safe_uuid_or_hash(sid_s, "segid"),
                        "collection_id": _safe_uuid_or_hash(scol, "colid"),
                        "is_vector_segment": _is_vector_segment(stype, sscope),
                        "scope": safe_scope if sscope is not None else None,
                        "has_physical_dir": sid_s in phys_dirs,
                    })
            except sqlite3.Error as exc:
                result["issues"].append(f"segments_scan_failed:{type(exc).__name__}")

        if "embedding_metadata" in table_set:
            em_cols = sp._columns(conn, "embedding_metadata")
            if "string_value" in em_cols:
                id_expr = '"id"' if "id" in em_cols else "rowid"
                try:
                    for row_id, val in conn.execute(f'SELECT {id_expr}, "string_value" FROM "embedding_metadata"'):
                        per_cell = {cid: 0 for cid in canary_ids}
                        if sqli._scan_text_value(val, markers, per_cell):
                            for cid, c in per_cell.items():
                                if c:
                                    occ_by_storage["embedding_metadata"][cid] += c
                                    recs_by_storage["embedding_metadata"][cid].add(f"id:{row_id}")
                    any_storage_read = True
                except sqlite3.Error as exc:
                    result["issues"].append(f"embedding_metadata_scan_failed:{type(exc).__name__}")
            else:
                result["issues"].append("embedding_metadata_string_value_missing")

        content_present = FTS_CONTENT_TABLE in table_set
        virtual_present = FTS_VIRTUAL_TABLE in table_set
        fts_meta = result["fts_virtual_view_check"]
        fts_meta["content_table_present"] = content_present
        fts_meta["virtual_table_present"] = virtual_present
        if virtual_present:
            vsql = sql_by_table.get(FTS_VIRTUAL_TABLE, "").lower()
            fts_meta["is_virtual_view"] = "fts5" in vsql and content_present
        if content_present:
            c_cols = [c for c in sp._columns(conn, FTS_CONTENT_TABLE) if c != "id"]
            if c_cols:
                id_expr = '"id"' if "id" in sp._columns(conn, FTS_CONTENT_TABLE) else "rowid"
                select_sql = id_expr + ", " + ", ".join(sp._quote(c) for c in c_cols)
                try:
                    for full_row in conn.execute(f"SELECT {select_sql} FROM {sp._quote(FTS_CONTENT_TABLE)}"):
                        row_id = full_row[0]
                        for val in full_row[1:]:
                            per_cell = {cid: 0 for cid in canary_ids}
                            if sqli._scan_text_value(val, markers, per_cell):
                                for cid, c in per_cell.items():
                                    if c:
                                        occ_by_storage["fts_content"][cid] += c
                                        recs_by_storage["fts_content"][cid].add(f"id:{row_id}")
                    any_storage_read = True
                except sqlite3.Error as exc:
                    result["issues"].append(f"fts_content_scan_failed:{type(exc).__name__}")
        if virtual_present:
            try:
                vcols = [c for c in sp._columns(conn, FTS_VIRTUAL_TABLE)]
                if vcols:
                    v_counts = {cid: 0 for cid in canary_ids}
                    select_sql = ", ".join(sp._quote(c) for c in vcols)
                    for row in conn.execute(f"SELECT {select_sql} FROM {sp._quote(FTS_VIRTUAL_TABLE)}"):
                        for val in row:
                            sqli._scan_text_value(val, markers, v_counts)
                    fts_meta["virtual_text_occurrences_by_canary"] = v_counts
                    fts_meta["status"] = "checked"
                    if content_present:
                        agrees = v_counts == occ_by_storage["fts_content"]
                        fts_meta["agrees_with_content_table"] = agrees
                        if not agrees:
                            result["issues"].append("fts_virtual_content_mismatch")
                else:
                    fts_meta["status"] = "no_columns"
            except sqlite3.Error as exc:
                fts_meta["status"] = f"unavailable:{type(exc).__name__}"

        if "embeddings_queue" in table_set:
            qcols = sp._columns(conn, "embeddings_queue")
            id_col = "seq_id" if "seq_id" in qcols else "rowid"
            sel_cols = [c for c in ("topic", "vector", "encoding", "metadata") if c in qcols]
            q_info = result["queue_vectors"]
            dims_seen: set[int] = set()
            enc_counts: dict[str, int] = {}
            bad_reasons: set[str] = set()
            total_q = 0
            try:
                select_sql = id_col + (", " + ", ".join(sp._quote(c) for c in sel_cols) if sel_cols else "")
                for full_row in conn.execute(f"SELECT {select_sql} FROM embeddings_queue"):
                    row_id = full_row[0]
                    total_q += 1
                    row_map = dict(zip(sel_cols, full_row[1:]))
                    if "metadata" in row_map:
                        per_cell = {cid: 0 for cid in canary_ids}
                        if sqli._scan_text_value(row_map["metadata"], markers, per_cell):
                            for cid, c in per_cell.items():
                                if c:
                                    occ_by_storage["embeddings_queue_metadata"][cid] += c
                                    recs_by_storage["embeddings_queue_metadata"][cid].add(f"seq:{row_id}")
                    if "vector" in row_map and row_map["vector"] is not None:
                        enc_key = str(row_map.get("encoding") or "missing").upper()
                        enc_counts[enc_key] = enc_counts.get(enc_key, 0) + 1
                        expected_dim = col_dims_by_topic.get(str(row_map.get("topic") or ""))
                        if expected_dim is None and len(set(col_dims_by_id.values())) == 1:
                            only_dim = next(iter(col_dims_by_id.values()))
                            if only_dim is not None and not col_dims_by_topic:
                                expected_dim = only_dim
                        ok, dim, err = _validate_float32_vector(row_map["vector"], row_map.get("encoding"), expected_dim)
                        if dim is not None:
                            dims_seen.add(dim)
                        if ok:
                            q_info["valid_vectors"] += 1
                        else:
                            q_info["malformed_vectors"] += 1
                            if err:
                                bad_reasons.add(err)
                any_storage_read = True
                q_info["total_rows"] = total_q
                q_info["encoding_counts"] = enc_counts
                q_info["dimensions_observed"] = sorted(dims_seen)
                q_info["malformed_reasons"] = sorted(bad_reasons)
                if q_info["malformed_vectors"] > 0:
                    result["issues"].append("malformed_queue_vectors")
            except sqlite3.Error as exc:
                result["issues"].append(f"embeddings_queue_scan_failed:{type(exc).__name__}")
    except sqlite3.Error as exc:
        result["issues"].append(f"chroma_schema_failed:{type(exc).__name__}")
    finally:
        conn.close()

    for dir_id in sorted(phys_dirs):
        shown_id = _safe_uuid_or_hash(dir_id, "segdir")
        if dir_id in db_seg_ids:
            result["matched_segment_dirs"].append(shown_id)
        else:
            result["unmatched_segment_dirs"].append(shown_id)
    for vec_sid in sorted(db_vector_seg_ids):
        if vec_sid not in phys_dirs:
            result["missing_vector_segment_dirs"].append(_safe_uuid_or_hash(vec_sid, "segdir"))
    if result["unmatched_segment_dirs"]:
        result["issues"].append("unmatched_segment_dirs_present")
    if result["missing_vector_segment_dirs"]:
        result["issues"].append("missing_vector_segment_dirs")

    result["hits_by_storage"] = {
        storage: {
            "text_occurrences_by_canary": dict(occ_by_storage[storage]),
            "distinct_records_by_canary": {cid: len(recs_by_storage[storage][cid]) for cid in canary_ids},
        }
        for storage in ("embedding_metadata", "fts_content", "embeddings_queue_metadata")
    }
    total_occ = {
        cid: sum(occ_by_storage[st][cid] for st in ("embedding_metadata", "fts_content", "embeddings_queue_metadata"))
        for cid in canary_ids
    }
    total_recs = {
        cid: sum(len(recs_by_storage[st][cid]) for st in ("embedding_metadata", "fts_content", "embeddings_queue_metadata"))
        for cid in canary_ids
    }
    if any_storage_read:
        result["observed_partial_text_occurrences_by_canary"] = total_occ
        result["observed_partial_record_count_by_canary"] = total_recs

    if not result["issues"]:
        result["status"] = "ok"
        result["complete"] = True
        result["logical_text_occurrences_by_canary"] = total_occ
        result["logical_record_count_by_canary"] = total_recs
    else:
        result["status"] = "inconclusive"
        result["complete"] = False
        result["logical_text_occurrences_by_canary"] = {cid: None for cid in canary_ids}
        result["logical_record_count_by_canary"] = {cid: None for cid in canary_ids}
    return result
