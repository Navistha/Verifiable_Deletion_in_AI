"""Independent read-only offline storage scanner v0 for Open WebUI (ML 1, P05 Step B).

Python 3.11 standard library only. Operates exclusively on an offline filesystem snapshot:
never connects to Docker, HTTP endpoints, or live databases, never alters the snapshot, and
never prints or saves raw markers, seeds, credentials, emails, arbitrary filenames, or DB rows.

Internal evidence format: `ml1-scan-evidence` schema_version 2 (NOT Contract 5 or 6).
Never writes to ml/apps-audit/audit-runs/survival.csv.

Usage from the repository root:
  python3.11 ml/apps-audit/scanners/openwebui_scan.py \\
    --snapshot shared/ml1/open-webui/<snapshot-copy> \\
    --registry shared/ml1/canaries/<name>.json \\
    --run-id <run-id> \\
    --out shared/ml1/open-webui/<scan-out> \\
    [--mappings shared/ml1/open-webui/<seed>/mappings.json] \\
    [--profile open-webui-pilot] \\
    [--exclude-area cache] \\
    [--chunk-size 65536] [--max-file-bytes 0] \\
    [--snapshot-kind quiesced_copy|live_copy|unspecified] [--json]

Exit codes:
  0  scan completed cleanly with complete coverage and confirmed clean negative control
  1  negative-control contamination detected (takes precedence over incomplete coverage) OR fatal error
  2  refused input (bad args, unsupported exclusion, symlink root, overlap, bad registry, non-empty out)
  3  snapshot directory missing / unavailable
  4  scan finished with incomplete/inconclusive coverage (negative control not confirmed clean)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import chroma_inspect as ci
import evidence as ev
import raw_bytes as rb
import snapshot_io as sio
import sqlite_inspect as sqli

DEFAULT_APP_VERSION = "0.13.5"
DEFAULT_STORAGE_VERSION = "chroma-1.5.9"


def _scanner_script_hashes() -> dict[str, str]:
    dc = sio.import_deploycheck()
    hashes: dict[str, str] = {}
    for name in ("snapshot_io.py", "raw_bytes.py", "sqlite_inspect.py", "chroma_inspect.py", "evidence.py", "openwebui_scan.py"):
        digest = dc.sha256_file(sio.HERE / name)
        if digest is not None:
            hashes[name] = digest
    return hashes


def _snapshot_identity(discovery: sio.FileDiscovery, raw_results: list[rb.FileRawScanResult]) -> tuple[str, str]:
    """Return (snapshot_id, identity_basis): content SHA-256 when complete, metadata-only fallback otherwise."""
    all_hashed = all(r.file_sha256 is not None for r in raw_results)
    if all_hashed:
        payload = json.dumps(
            {
                "file_count": len(raw_results),
                "total_bytes": sum(r.bytes_inspected for r in raw_results),
                "excluded_stores": discovery.excluded_stores,
                "entries": [
                    (sio.short_sha256(r.relative_path), r.bytes_inspected, r.file_sha256)
                    for r in sorted(raw_results, key=lambda x: x.relative_path)
                ],
            },
            separators=(",", ":"),
            ensure_ascii=True,
        )
        return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest(), "content_sha256"
    payload = json.dumps(
        {
            "file_count": len(discovery.files),
            "total_bytes": sum(f.size for f in discovery.files),
            "excluded_stores": discovery.excluded_stores,
            "entries": [(sio.short_sha256(f.relative_path), f.size, f.mtime_ns) for f in discovery.files],
        },
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest(), "partial_content_metadata_only"


def _raw_bundle_hashes(raw_by_rel: dict[str, rb.FileRawScanResult], prefix: str) -> dict[str, str | None]:
    mapping = {"main": prefix, "-wal": f"{prefix}-wal", "-shm": f"{prefix}-shm", "-journal": f"{prefix}-journal"}
    return {key: (raw_by_rel[rel].file_sha256 if rel in raw_by_rel else None) for key, rel in mapping.items()}


def _collect_all_negative_control_hits(
    *,
    neg_canaries: list[Any],
    raw_results: list[rb.FileRawScanResult],
    webui_logical: dict[str, Any] | None,
    chroma_logical: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Collect EVERY detected negative-control hit independently of store policy or coverage."""
    hits: list[dict[str, Any]] = []
    for neg in neg_canaries:
        cid = neg.canary_id
        for item in raw_results:
            val = item.partial_counts.get(cid)
            if val is not None and val > 0:
                hits.append({
                    "source": "raw_bytes",
                    "store_bucket": item.store_bucket,
                    "path": item.display_path,
                    "canary_id": cid,
                    "observed_count": val,
                    "file_scan_status": item.status,
                })
        if webui_logical is not None:
            w_occ = (webui_logical.get("observed_partial_text_occurrences_by_canary") or {}).get(cid)
            w_rec = (webui_logical.get("observed_partial_record_count_by_canary") or {}).get(cid)
            if (w_occ is not None and w_occ > 0) or (w_rec is not None and w_rec > 0):
                hits.append({
                    "source": "webui_db_logical",
                    "store_bucket": "webui_db",
                    "path": "webui.db",
                    "canary_id": cid,
                    "observed_text_occurrences": w_occ,
                    "observed_record_count": w_rec,
                    "logical_status": webui_logical.get("status"),
                })
        if chroma_logical is not None:
            c_occ = (chroma_logical.get("observed_partial_text_occurrences_by_canary") or {}).get(cid)
            c_rec = (chroma_logical.get("observed_partial_record_count_by_canary") or {}).get(cid)
            if (c_occ is not None and c_occ > 0) or (c_rec is not None and c_rec > 0):
                hits.append({
                    "source": "chroma_vector_db_logical",
                    "store_bucket": "vector_db",
                    "path": "vector_db/chroma.sqlite3",
                    "canary_id": cid,
                    "observed_text_occurrences": c_occ,
                    "observed_record_count": c_rec,
                    "logical_status": chroma_logical.get("status"),
                })
    return hits


def _bucket_issues(discovery: sio.FileDiscovery, bucket: str) -> list[str]:
    return sorted({f"{iss.kind}:{iss.error_code}" for iss in discovery.issues if iss.store_bucket == bucket})


def run_scan(
    *,
    snapshot: Path,
    registry: Path,
    run_id: str,
    out_dir: Path,
    mappings_path: Path | None = None,
    profile: str = "open-webui-pilot",
    exclude_areas: Sequence[str] = (),
    chunk_size: int = rb.DEFAULT_CHUNK_BYTES,
    max_file_bytes: int | None = None,
    app_version: str = DEFAULT_APP_VERSION,
    storage_version: str = DEFAULT_STORAGE_VERSION,
    snapshot_kind: str = "unspecified",
    temp_base: Path | None = None,
) -> tuple[int, dict[str, Any]]:
    """Execute one offline read-only scan and write sanitized evidence v2 + MANIFEST.sha256."""
    dc = sio.import_deploycheck()
    started_utc = dc.utc_now()
    sio.validate_run_id(run_id)
    scope = sio.build_inspection_scope(profile, exclude_areas)
    if chunk_size < 1:
        raise sio.ScanError("invalid_chunk_size", "chunk-size must be >= 1", sio.EXIT_REFUSED)
    if max_file_bytes is not None and max_file_bytes < 0:
        raise sio.ScanError("invalid_max_file_bytes", "max-file-bytes must be >= 0", sio.EXIT_REFUSED)

    repo_root = dc.find_repo_root(sio.HERE)
    snapshot_dir = sio.validate_snapshot_dir(snapshot, repo_root)
    registry_file = sio.validate_input_file(registry, "registry")
    mappings_file = sio.validate_input_file(mappings_path, "mappings") if mappings_path is not None else None
    resolved_out = sio.resolve_safe_output_dir(out_dir, repo_root)
    sio.validate_path_separation(
        snapshot_dir=snapshot_dir,
        registry_path=registry_file,
        out_dir=resolved_out,
        mappings_path=mappings_file,
        temp_base=temp_base,
    )

    loaded_reg = sio.load_all_canaries(registry_file)
    mappings = sio.load_optional_mappings(mappings_file, loaded_reg)
    mappings_run_match = (mappings.run_id == run_id) if (mappings is not None and mappings.run_id is not None) else None
    forbidden = loaded_reg.forbidden_values
    canary_ids = [c.canary_id for c in loaded_reg.canaries]
    neg_canaries = [c for c in loaded_reg.canaries if c.kind == "negative_control"]
    marker_str_by_id = {c.canary_id: c.marker for c in loaded_reg.canaries}
    marker_bytes_by_id = {c.canary_id: c.marker.encode("utf-8") for c in loaded_reg.canaries}

    # 1. File discovery under authoritative InspectionScope (never follows symlinks).
    discovery = sio.discover_files(snapshot_dir, scope=scope)
    discovery_blocking = [
        f"{iss.kind}:{iss.error_code}"
        for iss in discovery.issues
        if iss.store_bucket == "snapshot_root" or iss.kind in ("unreadable_dir", "unreadable_entry")
    ]

    # 2. Streaming raw-byte scan over every discovered regular file (incl. unreferenced artifacts).
    raw_results: list[rb.FileRawScanResult] = []
    raw_by_rel: dict[str, rb.FileRawScanResult] = {}
    for entry in discovery.files:
        scanned = rb.scan_file_bytes(
            entry,
            marker_bytes_by_id,
            display_path=entry.display_path,
            chunk_size=chunk_size,
            max_bytes=max_file_bytes if (max_file_bytes and max_file_bytes > 0) else None,
        )
        raw_results.append(scanned)
        raw_by_rel[entry.relative_path] = scanned

    snapshot_id, snapshot_id_basis = _snapshot_identity(discovery, raw_results)

    # 3. Logical inspection on isolated working copies, strictly obeying the same scope.
    overlap_guard = (snapshot_dir, registry_file, resolved_out, *((mappings_file,) if mappings_file else ()))
    webui_logical: dict[str, Any] | None = None
    chroma_logical: dict[str, Any] | None = None

    with sio.make_temp_workdir(temp_base, forbidden_overlap_paths=overlap_guard) as work_dir:
        if scope.is_excluded("webui_db"):
            webui_logical = {
                "path": "webui.db",
                "status": "out_of_scope",
                "complete": False,
                "opened": False,
                "issues": ["explicitly_excluded_by_caller"],
            }
        else:
            db_top_type = discovery.top_level_entries.get("webui.db")
            webui_db_path = snapshot_dir / "webui.db"
            if db_top_type == "file" and webui_db_path.is_file() and not webui_db_path.is_symlink():
                webui_logical = sqli.inspect_openwebui_db(
                    webui_db_path,
                    work_dir,
                    marker_str_by_id,
                    display_path="webui.db",
                    mappings=mappings,
                    forbidden=forbidden,
                    raw_bundle_sha256=_raw_bundle_hashes(raw_by_rel, "webui.db"),
                )
            elif db_top_type is None:
                webui_logical = {
                    "path": "webui.db",
                    "status": "inconclusive",
                    "complete": False,
                    "opened": False,
                    "issues": ["required_store_missing"],
                    "logical_text_occurrences_by_canary": {cid: None for cid in canary_ids},
                    "logical_record_count_by_canary": {cid: None for cid in canary_ids},
                    "observed_partial_text_occurrences_by_canary": {cid: None for cid in canary_ids},
                    "observed_partial_record_count_by_canary": {cid: None for cid in canary_ids},
                }
            else:
                webui_logical = {
                    "path": "webui.db",
                    "status": "inconclusive",
                    "complete": False,
                    "opened": False,
                    "issues": [f"unexpected_filesystem_type:{db_top_type}"],
                    "logical_text_occurrences_by_canary": {cid: None for cid in canary_ids},
                    "logical_record_count_by_canary": {cid: None for cid in canary_ids},
                    "observed_partial_text_occurrences_by_canary": {cid: None for cid in canary_ids},
                    "observed_partial_record_count_by_canary": {cid: None for cid in canary_ids},
                }

        if scope.is_excluded("vector_db"):
            chroma_logical = {
                "status": "out_of_scope",
                "complete": False,
                "opened": False,
                "issues": ["explicitly_excluded_by_caller"],
            }
        else:
            vec_top_type = discovery.top_level_entries.get("vector_db")
            vector_db_dir = snapshot_dir / "vector_db"
            if vec_top_type == "dir" and vector_db_dir.is_dir() and not vector_db_dir.is_symlink():
                chroma_logical = ci.inspect_chroma_store(
                    vector_db_dir,
                    work_dir,
                    marker_str_by_id,
                    raw_by_rel,
                    mappings=mappings,
                    raw_bundle_sha256=_raw_bundle_hashes(raw_by_rel, "vector_db/chroma.sqlite3"),
                )
            elif vec_top_type is None:
                chroma_logical = {
                    "status": "inconclusive",
                    "complete": False,
                    "opened": False,
                    "issues": ["required_store_missing"],
                    "logical_text_occurrences_by_canary": {cid: None for cid in canary_ids},
                    "logical_record_count_by_canary": {cid: None for cid in canary_ids},
                    "observed_partial_text_occurrences_by_canary": {cid: None for cid in canary_ids},
                    "observed_partial_record_count_by_canary": {cid: None for cid in canary_ids},
                }
            else:
                chroma_logical = {
                    "status": "inconclusive",
                    "complete": False,
                    "opened": False,
                    "issues": [f"unexpected_filesystem_type:{vec_top_type}"],
                    "logical_text_occurrences_by_canary": {cid: None for cid in canary_ids},
                    "logical_record_count_by_canary": {cid: None for cid in canary_ids},
                    "observed_partial_text_occurrences_by_canary": {cid: None for cid in canary_ids},
                    "observed_partial_record_count_by_canary": {cid: None for cid in canary_ids},
                }

    # 4. Detect snapshot changes across the entire scan window.
    snap_changed, snap_change_codes = sio.snapshot_changed(discovery, snapshot_dir, scope=scope)

    # 5. Build per-store observations with explicit store-policy states.
    observations: list[dict[str, Any]] = []
    exclusions: list[dict[str, str]] = []
    store_policies: dict[str, str] = {}
    global_limitations = [
        "Offline snapshot scan only; no deletion effectiveness, physical erasure, or compliance is claimed.",
        "Physical byte occurrences, logical text occurrences, and distinct matching logical records are separate units and are never subtracted.",
        "Matching rows across different tables or Chroma storages do not automatically represent distinct documents.",
        "Detailed HNSW binary graph decoding and Chroma Python API comparison are pending separate validation.",
        "Internal ML1 schema (ml1-scan-evidence v2); Contracts 5 and 6 are pending.",
    ]
    if snapshot_kind != "quiesced_copy":
        global_limitations.append(f"Snapshot quiescence not guaranteed (snapshot_kind={snapshot_kind}).")
    if snap_changed:
        global_limitations.append("Snapshot metadata changed during inspection; zero-hit results are inconclusive.")
    if max_file_bytes and max_file_bytes > 0:
        global_limitations.append(f"Per-file raw scan limit applied (max_file_bytes={max_file_bytes}); truncated files yield null totals.")

    def add_raw_only_dir_store(store_id: str, extra_limits: list[str]) -> None:
        is_required = store_id in scope.profile.required_stores
        if scope.is_excluded(store_id):
            policy = "explicitly_excluded"
            store_policies[store_id] = policy
            exclusions.append({"store_id": store_id, "reason": "explicitly_excluded_by_caller"})
            observations.extend(ev.build_store_observations(
                run_id=run_id, store_id=store_id, store_policy_state=policy,
                inspection_method="raw_bytes", canaries=loaded_reg.canaries,
                in_scope=False, coverage_complete=False, has_raw=True, has_logical=False,
                files_inspected=None, bytes_inspected=None,
                physical_complete_by_canary=None, physical_partial_by_canary=None,
                error_codes=["explicitly_excluded_by_caller"],
                limitations=["Explicitly excluded whole store unit; never treated as verified zero."],
            ))
            return
        top_type = discovery.top_level_entries.get(store_id)
        if top_type is None:
            if is_required:
                policy = "required_missing"
                store_policies[store_id] = policy
                observations.extend(ev.build_store_observations(
                    run_id=run_id, store_id=store_id, store_policy_state=policy,
                    inspection_method="raw_bytes", canaries=loaded_reg.canaries,
                    in_scope=True, coverage_complete=False, has_raw=True, has_logical=False,
                    files_inspected=None, bytes_inspected=None,
                    physical_complete_by_canary=None, physical_partial_by_canary=None,
                    error_codes=["required_store_missing"],
                    limitations=["Required store is missing; never treated as deliberately excluded or verified zero."],
                ))
            else:
                policy = "optional_absent"
                store_policies[store_id] = policy
                observations.extend(ev.build_store_observations(
                    run_id=run_id, store_id=store_id, store_policy_state=policy,
                    inspection_method="raw_bytes", canaries=loaded_reg.canaries,
                    in_scope=False, coverage_complete=False, has_raw=True, has_logical=False,
                    files_inspected=None, bytes_inspected=None,
                    physical_complete_by_canary=None, physical_partial_by_canary=None,
                    error_codes=["optional_store_absent"],
                    limitations=["Optional store absent under selected profile."],
                ))
            return
        if top_type != "dir":
            policy = "unexpected_filesystem_type"
            store_policies[store_id] = policy
            observations.extend(ev.build_store_observations(
                run_id=run_id, store_id=store_id, store_policy_state=policy,
                inspection_method="raw_bytes", canaries=loaded_reg.canaries,
                in_scope=True, coverage_complete=False, has_raw=True, has_logical=False,
                files_inspected=None, bytes_inspected=None,
                physical_complete_by_canary=None, physical_partial_by_canary=None,
                error_codes=[f"unexpected_filesystem_type:{top_type}"],
                limitations=["Expected directory was replaced by another filesystem entry; any regular file was scanned under other_artifacts."],
            ))
            return
        st_files = [r for r in raw_results if r.store_bucket == store_id]
        c_tot, c_part, c_art, st_n, st_bytes, st_ok, st_errs = ev.aggregate_raw_store(st_files, canary_ids)
        b_errs = _bucket_issues(discovery, store_id)
        if b_errs:
            st_ok = False
            st_errs = sorted(set(st_errs + b_errs))
        if snap_changed:
            st_ok = False
            st_errs = sorted(set(st_errs + snap_change_codes))
        policy = "required_inspected" if (is_required and st_ok) else ("required_unreadable" if is_required else "optional_inspected")
        store_policies[store_id] = policy
        observations.extend(ev.build_store_observations(
            run_id=run_id, store_id=store_id, store_policy_state=policy,
            inspection_method="raw_bytes", canaries=loaded_reg.canaries,
            in_scope=True, coverage_complete=st_ok, has_raw=True, has_logical=False,
            files_inspected=st_n, bytes_inspected=st_bytes,
            physical_complete_by_canary=c_tot, physical_partial_by_canary=c_part,
            matching_artifacts_by_canary=c_art, raw_complete=st_ok,
            error_codes=st_errs, limitations=extra_limits,
        ))

    # Store A: uploads
    add_raw_only_dir_store("uploads", ["Upload filenames hashed in evidence."])

    # Store B: webui_db
    if scope.is_excluded("webui_db"):
        store_policies["webui_db"] = "explicitly_excluded"
        exclusions.append({"store_id": "webui_db", "reason": "explicitly_excluded_by_caller"})
        observations.extend(ev.build_store_observations(
            run_id=run_id, store_id="webui_db", store_policy_state="explicitly_excluded",
            inspection_method="raw_bytes+sqlite_logical", canaries=loaded_reg.canaries,
            in_scope=False, coverage_complete=False, has_raw=True, has_logical=True,
            files_inspected=None, bytes_inspected=None,
            physical_complete_by_canary=None, physical_partial_by_canary=None,
            error_codes=["explicitly_excluded_by_caller"],
            limitations=["Whole webui_db bundle excluded; neither raw nor logical inspection opened the database."],
        ))
    else:
        assert webui_logical is not None
        db_top = discovery.top_level_entries.get("webui.db")
        db_files = [r for r in raw_results if r.store_bucket == "webui_db"]
        d_tot, d_part, d_art, db_n, db_bytes, db_raw_ok, db_raw_errs = ev.aggregate_raw_store(db_files, canary_ids)
        b_errs = _bucket_issues(discovery, "webui_db")
        if b_errs:
            db_raw_ok = False
            db_raw_errs = sorted(set(db_raw_errs + b_errs))
        if db_top != "file":
            db_raw_ok = False
            db_policy = "required_missing" if db_top is None else "unexpected_filesystem_type"
        else:
            db_log_ok = bool(webui_logical.get("complete"))
            db_policy = "required_inspected" if (db_raw_ok and db_log_ok and not snap_changed) else "required_unreadable"
        store_policies["webui_db"] = db_policy
        db_log_ok = bool(webui_logical.get("complete")) and not snap_changed
        db_raw_final_ok = bool(db_raw_ok and db_top == "file" and not snap_changed)
        db_complete = db_raw_final_ok and db_log_ok
        db_errs = sorted(set(db_raw_errs + list(webui_logical.get("issues", [])) + (snap_change_codes if snap_changed else [])))

        def _entry_val(key: str, cid: str) -> dict[str, int | None]:
            item = raw_by_rel.get(key)
            if item is None:
                return {"complete": None, "observed_partial": None}
            return {"complete": item.counts.get(cid), "observed_partial": item.partial_counts.get(cid)}

        db_breakdown = {
            cid: {
                "main_db_raw": _entry_val("webui.db", cid),
                "wal_raw": _entry_val("webui.db-wal", cid),
                "shm_raw": _entry_val("webui.db-shm", cid),
                "journal_raw": _entry_val("webui.db-journal", cid),
            }
            for cid in canary_ids
        }
        observations.extend(ev.build_store_observations(
            run_id=run_id, store_id="webui_db", store_policy_state=db_policy,
            inspection_method="raw_bytes+sqlite_logical", canaries=loaded_reg.canaries,
            in_scope=True, coverage_complete=db_complete, has_raw=True, has_logical=True,
            files_inspected=db_n if db_top == "file" else None,
            bytes_inspected=db_bytes if db_top == "file" else None,
            physical_complete_by_canary=d_tot, physical_partial_by_canary=d_part,
            matching_artifacts_by_canary=d_art,
            logical_occ_complete_by_canary=webui_logical.get("logical_text_occurrences_by_canary"),
            logical_occ_partial_by_canary=webui_logical.get("observed_partial_text_occurrences_by_canary"),
            logical_rec_complete_by_canary=webui_logical.get("logical_record_count_by_canary"),
            logical_rec_partial_by_canary=webui_logical.get("observed_partial_record_count_by_canary"),
            raw_complete=db_raw_final_ok, logical_complete=db_log_ok,
            raw_breakdown_by_canary=db_breakdown, error_codes=db_errs,
            limitations=[
                "auth table excluded from logical content inspection (sensitive credentials).",
                "user table inspected for id column only; sensitive columns excluded across all tables.",
                "Logical records are keyed by (table, row_id_or_rowid); cross-table rows may refer to the same document.",
            ],
        ))

    # Store C: vector_db
    if scope.is_excluded("vector_db"):
        store_policies["vector_db"] = "explicitly_excluded"
        exclusions.append({"store_id": "vector_db", "reason": "explicitly_excluded_by_caller"})
        observations.extend(ev.build_store_observations(
            run_id=run_id, store_id="vector_db", store_policy_state="explicitly_excluded",
            inspection_method="raw_bytes+chroma_sqlite", canaries=loaded_reg.canaries,
            in_scope=False, coverage_complete=False, has_raw=True, has_logical=True,
            files_inspected=None, bytes_inspected=None,
            physical_complete_by_canary=None, physical_partial_by_canary=None,
            error_codes=["explicitly_excluded_by_caller"],
            limitations=["Whole vector_db store excluded; neither raw nor Chroma SQLite inspection ran."],
        ))
    else:
        assert chroma_logical is not None
        vec_top = discovery.top_level_entries.get("vector_db")
        vec_files = [r for r in raw_results if r.store_bucket == "vector_db"]
        v_tot, v_part, v_art, vec_n, vec_bytes, vec_raw_ok, vec_raw_errs = ev.aggregate_raw_store(vec_files, canary_ids)
        b_errs = _bucket_issues(discovery, "vector_db")
        if b_errs:
            vec_raw_ok = False
            vec_raw_errs = sorted(set(vec_raw_errs + b_errs))
        if vec_top != "dir":
            vec_raw_ok = False
            vec_policy = "required_missing" if vec_top is None else "unexpected_filesystem_type"
        else:
            vec_policy = "required_inspected" if (vec_raw_ok and bool(chroma_logical.get("complete")) and not snap_changed) else "required_unreadable"
        store_policies["vector_db"] = vec_policy
        vec_log_ok = bool(chroma_logical.get("complete")) and not snap_changed
        vec_raw_final_ok = bool(vec_raw_ok and vec_top == "dir" and not snap_changed)
        vec_complete = vec_raw_final_ok and vec_log_ok
        vec_errs = sorted(set(vec_raw_errs + list(chroma_logical.get("issues", [])) + (snap_change_codes if snap_changed else [])))

        def _vec_val(key: str, cid: str) -> dict[str, int | None]:
            item = raw_by_rel.get(key)
            if item is None:
                return {"complete": None, "observed_partial": None}
            return {"complete": item.counts.get(cid), "observed_partial": item.partial_counts.get(cid)}

        chroma_bundle_keys = {
            "vector_db/chroma.sqlite3", "vector_db/chroma.sqlite3-wal",
            "vector_db/chroma.sqlite3-shm", "vector_db/chroma.sqlite3-journal",
        }
        other_vec_files = [r for r in vec_files if r.relative_path not in chroma_bundle_keys]
        ov_tot, ov_part, _, _, _, ov_ok, _ = ev.aggregate_raw_store(other_vec_files, canary_ids)
        vec_breakdown = {
            cid: {
                "main_db_raw": _vec_val("vector_db/chroma.sqlite3", cid),
                "wal_raw": _vec_val("vector_db/chroma.sqlite3-wal", cid),
                "shm_raw": _vec_val("vector_db/chroma.sqlite3-shm", cid),
                "journal_raw": _vec_val("vector_db/chroma.sqlite3-journal", cid),
                "other_vector_db_files_raw": {"complete": ov_tot[cid] if ov_ok else None, "observed_partial": ov_part[cid]},
            }
            for cid in canary_ids
        }
        observations.extend(ev.build_store_observations(
            run_id=run_id, store_id="vector_db", store_policy_state=vec_policy,
            inspection_method="raw_bytes+chroma_sqlite", canaries=loaded_reg.canaries,
            in_scope=True, coverage_complete=vec_complete, has_raw=True, has_logical=True,
            files_inspected=vec_n if vec_top == "dir" else None,
            bytes_inspected=vec_bytes if vec_top == "dir" else None,
            physical_complete_by_canary=v_tot, physical_partial_by_canary=v_part,
            matching_artifacts_by_canary=v_art,
            logical_occ_complete_by_canary=chroma_logical.get("logical_text_occurrences_by_canary"),
            logical_occ_partial_by_canary=chroma_logical.get("observed_partial_text_occurrences_by_canary"),
            logical_rec_complete_by_canary=chroma_logical.get("logical_record_count_by_canary"),
            logical_rec_partial_by_canary=chroma_logical.get("observed_partial_record_count_by_canary"),
            raw_complete=vec_raw_final_ok, logical_complete=vec_log_ok,
            raw_breakdown_by_canary=vec_breakdown, error_codes=vec_errs,
            limitations=[
                "FTS5 virtual table checked for consistency only; logical totals count embedding_fulltext_search_content once.",
                "Logical records are keyed by (storage, row_id); multiple Chroma storage records may represent one document/chunk.",
                "Vector existence does not establish recoverable plaintext.",
                "All-zero HNSW files do not establish absence of embeddings.",
                "Detailed HNSW binary decoding and Chroma Python API check are pending.",
            ],
        ))

    # Store D: cache
    add_raw_only_dir_store(
        "cache",
        ["Streaming raw-byte scan only; internal symlinks inside cache/ affect completeness unless cache is explicitly excluded."],
    )

    # Store E: other_artifacts (every remaining regular file, incl. misplaced files named uploads/vector_db/cache)
    other_files = [r for r in raw_results if r.store_bucket == "other_artifacts"]
    other_issues = _bucket_issues(discovery, "other_artifacts")
    if other_files or other_issues:
        o_tot, o_part, o_art, o_n, o_bytes, o_ok, o_errs = ev.aggregate_raw_store(other_files, canary_ids)
        if other_issues:
            o_ok = False
            o_errs = sorted(set(o_errs + other_issues))
        if snap_changed:
            o_ok = False
            o_errs = sorted(set(o_errs + snap_change_codes))
        store_policies["other_artifacts"] = "inspected_unexpected_or_extra"
        observations.extend(ev.build_store_observations(
            run_id=run_id, store_id="other_artifacts", store_policy_state="inspected_unexpected_or_extra",
            inspection_method="raw_bytes", canaries=loaded_reg.canaries,
            in_scope=True, coverage_complete=o_ok, has_raw=True, has_logical=False,
            files_inspected=o_n, bytes_inspected=o_bytes,
            physical_complete_by_canary=o_tot, physical_partial_by_canary=o_part,
            matching_artifacts_by_canary=o_art, raw_complete=o_ok,
            error_codes=o_errs,
            limitations=["Covers all remaining regular files regardless of metadata references, including unexpected file types at store names. Untrusted paths hashed."],
        ))

    # 6. Independent negative-control contamination verdict (NEVER masked by store policy or coverage).
    neg_hits = _collect_all_negative_control_hits(
        neg_canaries=neg_canaries,
        raw_results=raw_results,
        webui_logical=webui_logical,
        chroma_logical=chroma_logical,
    )
    in_scope_obs = [obs for obs in observations if obs["observation_status"] != "out_of_scope"]
    any_inconclusive = any(obs["coverage_status"] == "incomplete" for obs in in_scope_obs)
    complete_overall = (not any_inconclusive) and (not discovery_blocking) and (not snap_changed)
    meaningful_files_scanned = sum(
        1 for r in raw_results if r.store_bucket in scope.profile.required_stores
    )
    no_inspected_evidence = meaningful_files_scanned == 0

    if neg_hits:
        neg_status = "contaminated"
        neg_clean: bool | None = False
        reliability = "contaminated_investigate"
        inspection_classification = "contaminated"
        exit_code = sio.EXIT_FAIL_OR_CONTAMINATED
    elif not complete_overall:
        neg_status = "inconclusive"
        neg_clean = None
        reliability = "incomplete_or_inconclusive"
        inspection_classification = "inconclusive"
        exit_code = sio.EXIT_INCONCLUSIVE
    elif no_inspected_evidence:
        neg_status = "inconclusive"
        neg_clean = None
        reliability = "no_inspected_evidence"
        inspection_classification = "no_inspected_evidence"
        exit_code = sio.EXIT_INCONCLUSIVE
    elif exclusions:
        neg_status = "clean"
        neg_clean = True
        reliability = "clean_within_inspected_scope"
        inspection_classification = "restricted_diagnostic_complete"
        exit_code = sio.EXIT_OK
    else:
        neg_status = "clean"
        neg_clean = True
        reliability = "clean_within_inspected_scope"
        inspection_classification = "full_complete"
        exit_code = sio.EXIT_OK

    finished_utc = dc.utc_now()
    quiesced_snapshot_eligible = bool(
        snapshot_kind == "quiesced_copy"
        and complete_overall
        and not no_inspected_evidence
        and neg_status == "clean"
    )
    if no_inspected_evidence:
        global_limitations.append(
            "Zero regular files were scanned inside in-scope supported stores; this run cannot certify a clean baseline."
        )
    summary: dict[str, Any] = {
        "format": ev.EVIDENCE_FORMAT,
        "schema_version": ev.SCHEMA_VERSION,
        "scanner_version": ev.SCANNER_VERSION,
        "scanner_sha256": _scanner_script_hashes(),
        "run_id": run_id,
        "app": "open-webui",
        "snapshot_profile": scope.profile.name,
        "app_version_declared": app_version,
        "storage_version_declared": storage_version,
        "snapshot_kind": snapshot_kind,
        "snapshot_id": snapshot_id,
        "snapshot_identity_basis": snapshot_id_basis,
        "inspection_classification": inspection_classification,
        "quiesced_snapshot_eligible": quiesced_snapshot_eligible,
        "populated_baseline_qualification": "not_evaluated_by_generic_scanner",
        "meaningful_files_scanned": meaningful_files_scanned,
        "max_file_bytes_configured": max_file_bytes if (max_file_bytes and max_file_bytes > 0) else None,
        "started_utc": started_utc,
        "finished_utc": finished_utc,
        "registry": {
            "name": loaded_reg.name,
            "generator": loaded_reg.generator,
            "records_sha256": loaded_reg.records_sha256,
            "counts": loaded_reg.counts,
        },
        "mappings_supplied": mappings is not None,
        "mappings_run_id_matches_scan": mappings_run_match,
        "totals": {
            "files_discovered": len(discovery.files),
            "files_scanned": len(raw_results),
            "bytes_inspected": sum(r.bytes_inspected for r in raw_results),
            "symlinks_skipped": discovery.symlinks_skipped,
            "special_files_skipped": discovery.special_files_skipped,
            "unreadable_discovery_entries": len(discovery_blocking),
        },
        "snapshot_changed_during_scan": snap_changed,
        "snapshot_change_codes": snap_change_codes,
        "coverage_complete_in_scope": complete_overall,
        "store_policies": store_policies,
        "exclusions": exclusions,
        "negative_control_status": neg_status,
        "negative_control_clean": neg_clean,
        "negative_control_hits": neg_hits,
        "run_reliability": reliability,
        "exit_code": exit_code,
        "discovery_issues": [{"path": i.display_path, "store_bucket": i.store_bucket, "kind": i.kind, "error_code": i.error_code} for i in discovery.issues],
        "store_statuses": {
            store_id: sorted({obs["observation_status"] for obs in observations if obs["store_id"] == store_id})
            for store_id in sorted({obs["store_id"] for obs in observations})
        },
        "limitations": global_limitations,
        "contract_compatibility": "internal_ml1_v2_not_contract_5_or_6",
        "survival_csv_note": "Mapping documented in ml/apps-audit/scanners/README.md; survival.csv is not modified by this tool.",
    }
    observations_doc = {
        "format": ev.EVIDENCE_FORMAT,
        "schema_version": ev.SCHEMA_VERSION,
        "run_id": run_id,
        "observations": observations,
    }
    details_doc = {
        "format": ev.EVIDENCE_FORMAT,
        "schema_version": ev.SCHEMA_VERSION,
        "run_id": run_id,
        "files": [rb.summarize_raw_result(item) for item in raw_results],
        "webui_db": webui_logical,
        "chroma_vector_db": chroma_logical,
    }

    digests = ev.write_private_evidence(
        resolved_out,
        {
            "summary.json": summary,
            "observations.json": observations_doc,
            "details.json": details_doc,
        },
        forbidden=forbidden,
    )
    summary["manifest_sha256"] = digests
    return exit_code, summary


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Independent offline read-only scanner v0 for Open WebUI snapshots. Markers are never printed."
    )
    parser.add_argument("--snapshot", required=True, type=Path, help="offline snapshot directory (never modified)")
    parser.add_argument("--registry", required=True, type=Path, help="verified private canary registry JSON")
    parser.add_argument("--run-id", required=True, help="unique run identifier (lowercase letters, digits, hyphens)")
    parser.add_argument("--out", required=True, type=Path, help="new or empty evidence directory (outside repo or under shared/)")
    parser.add_argument("--mappings", type=Path, default=None, help="optional sanitized mappings.json from seeding")
    parser.add_argument("--profile", default="open-webui-pilot", choices=tuple(sorted(sio.SNAPSHOT_PROFILES)),
                        help="expected store policy profile (default: open-webui-pilot)")
    parser.add_argument("--exclude-area", action="append", default=[], dest="exclude_areas", metavar="STORE",
                        help="whole store unit to exclude (uploads, webui_db, vector_db, cache; repeatable)")
    parser.add_argument("--chunk-size", type=int, default=rb.DEFAULT_CHUNK_BYTES, help="streaming read buffer bytes")
    parser.add_argument("--max-file-bytes", type=int, default=0, help="optional per-file byte limit (0 = unbounded)")
    parser.add_argument("--app-version", default=DEFAULT_APP_VERSION, help="declared app version metadata")
    parser.add_argument("--storage-version", default=DEFAULT_STORAGE_VERSION, help="declared storage version metadata")
    parser.add_argument("--snapshot-kind", choices=("quiesced_copy", "live_copy", "unspecified"), default="unspecified")
    parser.add_argument("--json", action="store_true", help="print sanitized summary JSON to stdout")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        code, summary = run_scan(
            snapshot=args.snapshot,
            registry=args.registry,
            run_id=args.run_id,
            out_dir=args.out,
            mappings_path=args.mappings,
            profile=args.profile,
            exclude_areas=args.exclude_areas,
            chunk_size=args.chunk_size,
            max_file_bytes=args.max_file_bytes or None,
            app_version=args.app_version,
            storage_version=args.storage_version,
            snapshot_kind=args.snapshot_kind,
        )
    except sio.ScanError as exc:
        print(f"error ({exc.code}): {exc}", file=sys.stderr)
        return exc.exit_code
    except Exception as exc:
        dc = sio.import_deploycheck()
        msg = dc.sanitize_text(type(exc).__name__)
        print(f"error (unexpected_failure): {msg}", file=sys.stderr)
        return sio.EXIT_FAIL_OR_CONTAMINATED

    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False))
    else:
        print(f"run_id: {summary['run_id']}")
        print(f"run_reliability: {summary['run_reliability']}")
        print(f"negative_control_status: {summary['negative_control_status']}")
        print(f"coverage_complete_in_scope: {summary['coverage_complete_in_scope']}")
        print(f"files_scanned: {summary['totals']['files_scanned']} ({summary['totals']['bytes_inspected']} bytes)")
        if summary["exclusions"]:
            print("exclusions: " + ", ".join(f"{e['store_id']} ({e['reason']})" for e in summary["exclusions"]))
        print(f"exit_code: {code}")
    return code


if __name__ == "__main__":
    sys.exit(main())
