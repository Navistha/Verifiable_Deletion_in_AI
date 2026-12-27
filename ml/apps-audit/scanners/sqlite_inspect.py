"""WAL-aware logical SQLite inspection for Open WebUI databases (ML 1 scanner v0).

Always operates on a disposable working copy (DB + any -wal, -shm, -journal side files copied
together into a private 0700 directory). Never opens the original snapshot database with sqlite3
and never falls back to immutable=1 for WAL-mode snapshots.

Separates:
- logical_text_occurrences_by_canary: total marker text occurrences across inspected columns
- logical_record_count_by_canary: distinct matching logical records keyed by (table, row_key)
  (multiple occurrences inside one row, or across columns of the same row, count as 1 record;
   matching rows across different tables do NOT automatically represent distinct documents)
- When inspection is incomplete, established totals are None (null) and observed partial hits
  from completed tables stay in `observed_partial_*` fields so positive hits are never lost.

Privacy:
- Excludes `auth` completely (row count only, never contents).
- For `user`, reads only `id` (never email/name/password/api keys).
- Skips columns whose names suggest credentials/secrets/tokens/emails and hashes any unknown
  table/column name outside the recognized schema allowlist.
"""
from __future__ import annotations

import hashlib
import sqlite3
import urllib.parse
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import snapshot_io as sio

EXPECTED_OPENWEBUI_TABLES = ("file", "user", "document", "knowledge", "knowledge_file", "chat", "chat_message")
OPTIONAL_OPENWEBUI_TABLES = ("feedback", "memory", "message", "note", "channel")
EXCLUDED_SENSITIVE_TABLES = frozenset({"auth"})
SAFE_TABLE_NAMES = frozenset((*EXPECTED_OPENWEBUI_TABLES, *OPTIONAL_OPENWEBUI_TABLES, *EXCLUDED_SENSITIVE_TABLES))
SENSITIVE_COLUMN_TOKENS = ("password", "secret", "token", "api_key", "apikey", "credential", "oauth", "email", "cookie", "session")


def _safe_id_hash(raw: str) -> str:
    return "sha256:" + hashlib.sha256(raw.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def _safe_schema_label(name: str, known: frozenset[str]) -> str:
    return name if name in known else f"col_{sio.short_sha256(name)}"


def _is_sensitive_column(column_name: str) -> bool:
    lowered = column_name.lower()
    return any(tok in lowered for tok in SENSITIVE_COLUMN_TOKENS)


def _read_sqlite_header(path: Path) -> bytes:
    with open(path, "rb") as handle:
        return handle.read(100)


def open_copy_sqlite(copy_info: sio.SqliteWorkingCopy) -> tuple[sqlite3.Connection | None, dict[str, Any]]:
    """Open a disposable SQLite bundle copy safely, classifying journal/WAL consistency."""
    sp = sio.import_store_probe()
    meta: dict[str, Any] = {
        "journal_mode_header": None,
        "side_files_copied": list(copy_info.side_files_copied),
        "side_file_errors": dict(copy_info.side_file_errors),
        "open_mode": None,
        "wal_warning": None,
        "issues": [],
    }
    if copy_info.side_file_errors:
        for sfx, code in sorted(copy_info.side_file_errors.items()):
            meta["issues"].append(f"side_file_error:{sfx}:{code}")
    try:
        header = _read_sqlite_header(copy_info.db_copy)
    except OSError as exc:
        meta["issues"].append(f"header_unreadable:{sio.errno_code(exc)}")
        return None, meta
    if len(header) < 100 or not header.startswith(sp.SQLITE_MAGIC):
        meta["issues"].append("not_sqlite_format")
        return None, meta

    journal_byte = header[18]
    if journal_byte == 2:
        journal = "wal"
    elif journal_byte == 1:
        journal = "rollback"
    else:
        journal = f"unknown_{journal_byte}"
    meta["journal_mode_header"] = journal

    copied_set = set(copy_info.side_files_copied)
    if journal == "wal":
        if "-wal" in copied_set and "-shm" not in copied_set:
            meta["issues"].append("wal_shm_missing")
            meta["wal_warning"] = "wal_present_without_shm_refusing_immutable_open"
            return None, meta
        if "-wal" not in copied_set:
            meta["issues"].append("wal_file_missing")
            meta["wal_warning"] = "db_header_is_wal_but_wal_file_absent"
    if "-journal" in copied_set and copy_info.bytes_by_name.get("-journal", 0) > 0:
        meta["issues"].append("hot_journal_present")
        return None, meta

    uri = "file:" + urllib.parse.quote(str(copy_info.db_copy)) + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
        quick = conn.execute("PRAGMA quick_check(1)").fetchone()
        if not quick or quick[0] != "ok":
            conn.close()
            meta["issues"].append("sqlite_integrity_check_failed")
            return None, meta
        meta["open_mode"] = "copy_ro"
        return conn, meta
    except sqlite3.Error as exc:
        meta["issues"].append(f"sqlite_open_failed:{type(exc).__name__}")
        return None, meta


def _scan_text_value(value: Any, markers: Mapping[str, str], counts: dict[str, int]) -> bool:
    if value is None:
        return False
    if isinstance(value, bytes):
        matched_any = False
        for cid, marker in markers.items():
            occ = value.count(marker.encode("utf-8"))
            if occ:
                counts[cid] += occ
                matched_any = True
        return matched_any
    if not isinstance(value, str):
        return False
    matched_any = False
    for cid, marker in markers.items():
        occ = value.count(marker)
        if occ:
            counts[cid] += occ
            matched_any = True
    return matched_any


def _safe_record_label(raw_id: Any, mappings: sio.AppMappings | None, forbidden: tuple[str, ...]) -> str:
    if not isinstance(raw_id, str) or not raw_id:
        return "unknown"
    if any(secret and secret in raw_id for secret in forbidden):
        return _safe_id_hash(raw_id)
    if mappings is not None and raw_id in mappings.app_file_ids_to_canary:
        return raw_id
    if mappings is not None and raw_id in mappings.app_user_ids_to_canary:
        return raw_id
    return _safe_id_hash(raw_id)


def _check_bundle_hashes(copy_info: sio.SqliteWorkingCopy, raw_hashes: Mapping[str, str | None] | None) -> list[str]:
    if not raw_hashes:
        return []
    mismatches: list[str] = []
    for key, copy_digest in copy_info.sha256_by_name.items():
        raw_digest = raw_hashes.get(key)
        if raw_digest is not None and raw_digest != copy_digest:
            mismatches.append(f"copy_raw_sha256_mismatch:{key}")
    return mismatches


def inspect_openwebui_db(
    source_db: Path,
    work_dir: Path,
    markers: Mapping[str, str],
    *,
    display_path: str,
    mappings: sio.AppMappings | None = None,
    forbidden: tuple[str, ...] = (),
    raw_bundle_sha256: Mapping[str, str | None] | None = None,
) -> dict[str, Any]:
    """Inspect a copy of Open WebUI webui.db and return sanitized logical findings."""
    sp = sio.import_store_probe()
    canary_ids = list(markers.keys())
    observed_occ: dict[str, int] = {cid: 0 for cid in canary_ids}
    observed_records: dict[str, set[tuple[str, str]]] = {cid: set() for cid in canary_ids}
    any_table_read = False

    result: dict[str, Any] = {
        "path": display_path,
        "status": "inconclusive",
        "complete": False,
        "opened": False,
        "journal_mode_header": None,
        "open_mode": None,
        "side_files_copied": [],
        "side_file_errors": {},
        "issues": [],
        "missing_expected_tables": [],
        "excluded_sensitive_tables": [],
        "excluded_sensitive_columns_count": {},
        "table_row_counts": {},
        "logical_text_occurrences_by_canary": {cid: None for cid in canary_ids},
        "logical_record_count_by_canary": {cid: None for cid in canary_ids},
        "observed_partial_text_occurrences_by_canary": {cid: None for cid in canary_ids},
        "observed_partial_record_count_by_canary": {cid: None for cid in canary_ids},
        "hits_by_table": {},
        "record_identity_note": (
            "Each logical record is keyed by (table, row_id_or_rowid). Repeated occurrences in one row "
            "or across columns of one row count as 1 record. Matching rows across different tables do "
            "not automatically represent distinct documents."
        ),
        "ownership_references": {"user_table_rows": None, "mapped_users_present": [], "mapped_users_missing": []},
        "file_ownership_refs": [],
        "source_copy_sha256": {},
    }
    try:
        copy_info = sio.copy_sqlite_bundle(source_db, work_dir, "openwebui_db")
    except OSError as exc:
        result["issues"].append(f"copy_failed:{sio.errno_code(exc)}")
        return result

    result["source_copy_sha256"] = dict(copy_info.sha256_by_name)
    result["issues"].extend(_check_bundle_hashes(copy_info, raw_bundle_sha256))
    conn, meta = open_copy_sqlite(copy_info)
    result["journal_mode_header"] = meta["journal_mode_header"]
    result["side_files_copied"] = meta["side_files_copied"]
    result["side_file_errors"] = meta["side_file_errors"]
    result["open_mode"] = meta["open_mode"]
    result["issues"].extend(meta["issues"])
    if meta["wal_warning"]:
        result["wal_warning"] = meta["wal_warning"]
    if conn is None:
        return result
    result["opened"] = True

    try:
        table_names = [
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        table_set = set(table_names)
        for tbl in sorted(EXCLUDED_SENSITIVE_TABLES & table_set):
            result["excluded_sensitive_tables"].append(tbl)
            try:
                result["table_row_counts"][tbl] = conn.execute(f"SELECT count(*) FROM {sp._quote(tbl)}").fetchone()[0]
            except sqlite3.Error as exc:
                result["issues"].append(f"table_count_failed:{tbl}:{type(exc).__name__}")

        missing = [t for t in EXPECTED_OPENWEBUI_TABLES if t not in table_set]
        result["missing_expected_tables"] = missing
        if missing:
            result["issues"].append("missing_expected_tables")

        # User ownership reference check: ONLY `id` column is ever queried.
        if "user" in table_set:
            ucols = sp._columns(conn, "user")
            if "id" not in ucols:
                result["issues"].append("user_id_column_missing")
            else:
                try:
                    rows = conn.execute('SELECT rowid, "id" FROM "user"').fetchall()
                    any_table_read = True
                    user_ids = [str(r[1]) for r in rows if r[1] is not None]
                    result["table_row_counts"]["user"] = len(rows)
                    result["ownership_references"]["user_table_rows"] = len(rows)
                    user_id_set = set(user_ids)
                    if mappings is not None:
                        for uid, cid in sorted(mappings.app_user_ids_to_canary.items()):
                            if uid in user_id_set:
                                result["ownership_references"]["mapped_users_present"].append({"canary_id": cid, "app_user_id": uid})
                            else:
                                result["ownership_references"]["mapped_users_missing"].append({"canary_id": cid, "app_user_id": uid})
                    uid_occ = {cid: 0 for cid in canary_ids}
                    uid_recs: dict[str, set[tuple[str, str]]] = {cid: set() for cid in canary_ids}
                    for rowid, raw_uid in rows:
                        if raw_uid is None:
                            continue
                        row_hit = {cid: 0 for cid in canary_ids}
                        _scan_text_value(str(raw_uid), markers, row_hit)
                        for cid, c in row_hit.items():
                            if c:
                                rec_key = ("user", f"id:{raw_uid}" if isinstance(raw_uid, str) else f"rowid:{rowid}")
                                uid_occ[cid] += c
                                uid_recs[cid].add(rec_key)
                                observed_occ[cid] += c
                                observed_records[cid].add(rec_key)
                    if any(uid_occ.values()):
                        result["hits_by_table"]["user"] = {
                            "text_occurrences_by_canary": uid_occ,
                            "distinct_records_by_canary": {cid: len(uid_recs[cid]) for cid in canary_ids},
                            "columns_hit": {"id": dict(uid_occ)},
                        }
                except sqlite3.Error as exc:
                    result["issues"].append(f"table_scan_failed:user:{type(exc).__name__}")

        inspect_tables = [t for t in (*EXPECTED_OPENWEBUI_TABLES, *OPTIONAL_OPENWEBUI_TABLES) if t in table_set and t != "user"]
        for tbl in inspect_tables:
            cols_info = list(conn.execute(f"PRAGMA table_info({sp._quote(tbl)})"))
            all_cols = [row[1] for row in cols_info]
            skipped_cols = [c for c in all_cols if _is_sensitive_column(c)]
            if skipped_cols:
                result["excluded_sensitive_columns_count"][tbl] = len(skipped_cols)
            scan_cols = [c for c in all_cols if c not in skipped_cols]
            if not scan_cols:
                continue
            select_sql = "rowid, " + ", ".join(sp._quote(c) for c in scan_cols)
            tbl_occ = {cid: 0 for cid in canary_ids}
            tbl_recs: dict[str, set[tuple[str, str]]] = {cid: set() for cid in canary_ids}
            col_occ: dict[str, dict[str, int]] = {}
            row_count = 0
            id_idx = scan_cols.index("id") if "id" in scan_cols else None
            uid_idx = scan_cols.index("user_id") if "user_id" in scan_cols else None
            safe_col_names = {c: (c if c.isidentifier() and "@" not in c else f"col_{sio.short_sha256(c)}") for c in scan_cols}
            try:
                for full_row in conn.execute(f"SELECT {select_sql} FROM {sp._quote(tbl)}"):
                    rowid = full_row[0]
                    row = full_row[1:]
                    row_count += 1
                    raw_fid = row[id_idx] if id_idx is not None else None
                    rec_id = f"id:{raw_fid}" if isinstance(raw_fid, str) and raw_fid else f"rowid:{rowid}"
                    rec_key = (tbl, rec_id)
                    matched_cids_in_row: set[str] = set()
                    for col_name, value in zip(scan_cols, row):
                        per_cell = {cid: 0 for cid in canary_ids}
                        if _scan_text_value(value, markers, per_cell):
                            col_label = _safe_schema_label(safe_col_names[col_name], frozenset(safe_col_names.values()))
                            col_bucket = col_occ.setdefault(col_label, {cid: 0 for cid in canary_ids})
                            for cid, c in per_cell.items():
                                if c:
                                    tbl_occ[cid] += c
                                    col_bucket[cid] += c
                                    observed_occ[cid] += c
                                    tbl_recs[cid].add(rec_key)
                                    observed_records[cid].add(rec_key)
                                    matched_cids_in_row.add(cid)
                    if tbl == "file" and matched_cids_in_row:
                        raw_owner = row[uid_idx] if uid_idx is not None else None
                        result["file_ownership_refs"].append({
                            "file_ref": _safe_record_label(raw_fid, mappings, forbidden),
                            "owner_ref": _safe_record_label(raw_owner, mappings, forbidden),
                            "matched_canary_ids": sorted(matched_cids_in_row),
                        })
                any_table_read = True
                result["table_row_counts"][tbl] = row_count
                if any(tbl_occ.values()):
                    result["hits_by_table"][tbl] = {
                        "text_occurrences_by_canary": tbl_occ,
                        "distinct_records_by_canary": {cid: len(tbl_recs[cid]) for cid in canary_ids},
                        "columns_hit": col_occ,
                    }
            except sqlite3.Error as exc:
                result["issues"].append(f"table_scan_failed:{tbl}:{type(exc).__name__}")
    except sqlite3.Error as exc:
        result["issues"].append(f"sqlite_schema_failed:{type(exc).__name__}")
    finally:
        conn.close()

    if any_table_read:
        result["observed_partial_text_occurrences_by_canary"] = dict(observed_occ)
        result["observed_partial_record_count_by_canary"] = {cid: len(observed_records[cid]) for cid in canary_ids}

    if not result["issues"]:
        result["status"] = "ok"
        result["complete"] = True
        result["logical_text_occurrences_by_canary"] = dict(observed_occ)
        result["logical_record_count_by_canary"] = {cid: len(observed_records[cid]) for cid in canary_ids}
    else:
        result["status"] = "inconclusive"
        result["complete"] = False
        # Leave established totals as None (unknown) when inspection was incomplete.
        result["logical_text_occurrences_by_canary"] = {cid: None for cid in canary_ids}
        result["logical_record_count_by_canary"] = {cid: None for cid in canary_ids}
    return result
