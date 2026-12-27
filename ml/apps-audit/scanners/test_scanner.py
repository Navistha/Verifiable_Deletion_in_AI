"""Deterministic synthetic unit and integration tests for ML 1 scanner v0 (evidence schema v2).

No Docker, Open WebUI runtime, network access, real P05A evidence, or third-party packages.
All fixtures live inside temporary directories and use freshly generated synthetic canaries.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import math
import os
import sqlite3
import stat
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import evidence as ev  # noqa: E402
import openwebui_scan as scan  # noqa: E402
import raw_bytes as rb  # noqa: E402
import snapshot_io as sio  # noqa: E402


def _make_registry(root: Path, seed: int = 20261299, name: str = "synth-scan") -> tuple[Path, dict[str, object]]:
    reg_mod = sio.import_canary_registry()
    reg_path = reg_mod.create_registry(root, name, seed=seed, targets=1, retained=1, negative_controls=1)
    return reg_path, reg_mod.load_registry(reg_path)


def _canary_by_kind(doc: dict[str, object], kind: str) -> dict[str, object]:
    for rec in doc["records"]:
        if rec["kind"] == kind:
            return rec
    raise AssertionError(f"missing {kind}")


def _create_webui_db(
    db_path: Path,
    *,
    wal_mode: bool = False,
    checkpoint: bool = True,
    file_rows: list[tuple[str, str, str, str, str, str]] = (),
    user_rows: list[tuple[str, str, str]] = (),
    auth_rows: list[tuple[str, str]] = (),
    chat_rows: list[tuple[str, str, str]] = (),
    chat_msg_rows: list[tuple[str, str]] = (),
    include_all_tables: bool = True,
) -> sqlite3.Connection | None:
    conn = sqlite3.connect(db_path)
    if wal_mode:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
    conn.execute("CREATE TABLE auth (id TEXT PRIMARY KEY, password TEXT)")
    conn.execute("CREATE TABLE user (id TEXT PRIMARY KEY, email TEXT, name TEXT)")
    conn.execute(
        "CREATE TABLE file (id TEXT PRIMARY KEY, user_id TEXT, filename TEXT, meta TEXT, data TEXT, hash TEXT)"
    )
    if include_all_tables:
        conn.execute("CREATE TABLE document (id TEXT PRIMARY KEY, content TEXT)")
        conn.execute("CREATE TABLE knowledge (id TEXT PRIMARY KEY, user_id TEXT, data TEXT)")
        conn.execute("CREATE TABLE knowledge_file (id TEXT PRIMARY KEY, knowledge_id TEXT, file_id TEXT)")
        conn.execute("CREATE TABLE chat (id TEXT PRIMARY KEY, user_id TEXT, chat TEXT)")
        conn.execute("CREATE TABLE chat_message (id TEXT PRIMARY KEY, content TEXT)")
    conn.executemany("INSERT INTO auth VALUES (?, ?)", auth_rows)
    conn.executemany("INSERT INTO user VALUES (?, ?, ?)", user_rows)
    conn.executemany("INSERT INTO file VALUES (?, ?, ?, ?, ?, ?)", file_rows)
    if include_all_tables:
        conn.executemany("INSERT INTO chat VALUES (?, ?, ?)", chat_rows)
        conn.executemany("INSERT INTO chat_message VALUES (?, ?)", chat_msg_rows)
    conn.commit()
    if wal_mode and checkpoint:
        conn.execute("PRAGMA wal_checkpoint(FULL)")
        conn.close()
        return None
    if wal_mode and not checkpoint:
        return conn
    conn.close()
    return None


def _pack_f32(values: list[float]) -> bytes:
    return struct.pack(f"<{len(values)}f", *values)


def _create_chroma_db(
    vector_db_dir: Path,
    *,
    collections: list[tuple[str, str, int | None]] = (),
    segments: list[tuple[str, str, str, str, str]] = (),
    embeddings: list[tuple[int, str, str, int]] = (),
    metadata_rows: list[tuple[int, str, str]] = (),
    fts_rows: list[tuple[int, str]] = (),
    queue_rows: list[tuple[int, str, bytes | None, str | None, str | None]] = (),
    use_fts5: bool = True,
) -> Path:
    vector_db_dir.mkdir(parents=True, exist_ok=True)
    db_path = vector_db_dir / "chroma.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE collections (id TEXT PRIMARY KEY, name TEXT, dimension INTEGER)")
    conn.execute("CREATE TABLE segments (id TEXT PRIMARY KEY, type TEXT, scope TEXT, topic TEXT, collection TEXT)")
    conn.execute("CREATE TABLE embeddings (id INTEGER PRIMARY KEY, segment_id TEXT, embedding_id TEXT, seq_id INTEGER)")
    conn.execute("CREATE TABLE embedding_metadata (id INTEGER, key TEXT, string_value TEXT)")
    conn.execute("CREATE TABLE embeddings_queue (seq_id INTEGER PRIMARY KEY, topic TEXT, vector BLOB, encoding TEXT, metadata TEXT)")
    if use_fts5:
        conn.execute("CREATE VIRTUAL TABLE embedding_fulltext_search USING fts5(string_value)")
    else:
        conn.execute("CREATE TABLE embedding_fulltext_search_content (id INTEGER PRIMARY KEY, c0 TEXT)")
    conn.executemany("INSERT INTO collections VALUES (?, ?, ?)", collections)
    conn.executemany("INSERT INTO segments VALUES (?, ?, ?, ?, ?)", segments)
    conn.executemany("INSERT INTO embeddings VALUES (?, ?, ?, ?)", embeddings)
    conn.executemany("INSERT INTO embedding_metadata VALUES (?, ?, ?)", metadata_rows)
    if use_fts5:
        conn.executemany("INSERT INTO embedding_fulltext_search(rowid, string_value) VALUES (?, ?)", fts_rows)
    else:
        conn.executemany("INSERT INTO embedding_fulltext_search_content VALUES (?, ?)", fts_rows)
    conn.executemany("INSERT INTO embeddings_queue VALUES (?, ?, ?, ?, ?)", queue_rows)
    conn.commit()
    conn.close()
    return db_path


def _snapshot_tree_hashes(root: Path) -> dict[str, tuple[str, int, int]]:
    snap: dict[str, tuple[str, int, int]] = {}
    for directory, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        for name in sorted(filenames):
            fp = Path(directory, name)
            info = os.lstat(fp)
            if stat.S_ISLNK(info.st_mode):
                snap[fp.relative_to(root).as_posix()] = ("symlink:" + os.readlink(fp), info.st_size, info.st_mtime_ns)
            elif stat.S_ISREG(info.st_mode):
                snap[fp.relative_to(root).as_posix()] = (
                    hashlib.sha256(fp.read_bytes()).hexdigest(),
                    info.st_size,
                    info.st_mtime_ns,
                )
    return snap


def _build_full_clean_snapshot(
    snap: Path,
    target_marker: str,
    retained_marker: str,
    *,
    include_cache: bool = True,
    seg_vec_id: str = "11111111-1111-4111-8111-111111111111",
    seg_meta_id: str = "22222222-2222-4222-8222-222222222222",
    col_id: str = "33333333-3333-4333-8333-333333333333",
    collection_name: str = "file-f-1",
    file_rows: list[tuple[str, str, str, str, str, str]] | None = None,
    metadata_rows: list[tuple[int, str, str]] | None = None,
) -> None:
    uploads = snap / "uploads"
    uploads.mkdir(parents=True)
    (uploads / "t-doc.txt").write_text(f"note {target_marker} end\n", encoding="utf-8")
    (uploads / "r-doc.txt").write_text(f"note {retained_marker} end\n", encoding="utf-8")
    if include_cache:
        cache = snap / "cache"
        cache.mkdir()
        (cache / "model.bin").write_bytes(b"\x00\x01\x02\x03" * 8)

    rows = file_rows if file_rows is not None else [
        ("f-1", "u-1", "t-doc.txt", "{}", json.dumps({"content": f"text {target_marker}"}), "h1"),
        ("f-2", "u-1", "r-doc.txt", "{}", json.dumps({"content": f"text {retained_marker}"}), "h2"),
    ]
    staging = snap.parent / f".stage-{snap.name}"
    staging.mkdir(parents=True, exist_ok=True)
    writer = _create_webui_db(
        staging / "webui.db",
        wal_mode=True,
        checkpoint=False,
        auth_rows=[("a-1", "SECRET_PASSWORD_HASH_DO_NOT_LEAK")],
        user_rows=[("u-1", "private-user-email@example.invalid", "Alice")],
        file_rows=rows,
    )
    assert writer is not None
    try:
        for sfx in ("", "-wal", "-shm"):
            src = staging / f"webui.db{sfx}"
            if src.exists():
                (snap / src.name).write_bytes(src.read_bytes())
    finally:
        writer.close()
        for sfx in ("", "-wal", "-shm"):
            (staging / f"webui.db{sfx}").unlink(missing_ok=True)
        staging.rmdir()

    vdb = snap / "vector_db"
    topic = f"persistent://default/default/{col_id}"
    m_rows = metadata_rows if metadata_rows is not None else [(1, "chroma:document", f"chunk {target_marker}")]
    _create_chroma_db(
        vdb,
        collections=[(col_id, collection_name, 4)],
        segments=[
            (seg_vec_id, "urn:chroma:segment/vector/hnsw-local-persisted", "VECTOR", topic, col_id),
            (seg_meta_id, "urn:chroma:segment/metadata/sqlite", "METADATA", topic, col_id),
        ],
        embeddings=[(1, seg_meta_id, "chunk-1", 1)],
        metadata_rows=m_rows,
        fts_rows=[(1, f"chunk {target_marker}")],
        queue_rows=[(1, topic, _pack_f32([0.1, 0.2, 0.3, 0.4]), "FLOAT32", json.dumps({"doc": target_marker}))],
    )
    seg_dir = vdb / seg_vec_id
    seg_dir.mkdir()
    (seg_dir / "data_level0.bin").write_bytes(b"\x00" * 64)
    (seg_dir / "header.bin").write_bytes(b"\x01\x00\x00\x00")


def _make_scope(excludes: tuple[str, ...] = ()) -> sio.InspectionScope:
    return sio.build_inspection_scope("open-webui-pilot", excludes)


class RawByteScannerTests(unittest.TestCase):
    def test_boundary_spanning_repeated_start_end_and_small_buffers(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            fp = Path(td) / "data.bin"
            m1 = b"ml1canary0123456789abcdef0123456789abcdef"[:41]
            payload = m1 + b"\x00\xff" + m1 + b"X" * 3 + b"AAAAAA" + b"\x00" + m1
            fp.write_bytes(payload)
            st = os.lstat(fp)
            entry = sio.SnapshotFile("data.bin", "artifact/sha256:test", "other_artifacts", fp, st.st_size, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_mode)
            for chunk_size in (1, 3, 7, 16, 41, 1024):
                res = rb.scan_file_bytes(entry, {"c1": m1, "c2": b"AA"}, chunk_size=chunk_size)
                self.assertEqual(res.status, "ok", chunk_size)
                self.assertEqual(res.bytes_inspected, len(payload))
                self.assertEqual(res.counts["c1"], 3, f"chunk_size={chunk_size}")
                self.assertEqual(res.counts["c2"], 3, f"chunk_size={chunk_size}")
                self.assertEqual(res.file_sha256, hashlib.sha256(payload).hexdigest())
                self.assertFalse(res.all_zero)
                self.assertFalse(res.is_empty)

    def test_empty_and_all_zero_binary_files(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            empty = Path(td) / "empty.bin"
            zeros = Path(td) / "zeros.bin"
            empty.write_bytes(b"")
            zeros.write_bytes(b"\x00" * 128)
            for p, exp_empty, exp_zero in ((empty, True, None), (zeros, False, True)):
                st = os.lstat(p)
                entry = sio.SnapshotFile(p.name, f"artifact/{p.name}", "other_artifacts", p, st.st_size, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_mode)
                res = rb.scan_file_bytes(entry, {"c1": b"ml1canary" + b"0" * 32}, chunk_size=16)
                self.assertEqual(res.status, "ok")
                self.assertEqual(res.is_empty, exp_empty)
                self.assertEqual(res.all_zero, exp_zero)
                self.assertEqual(res.counts["c1"], 0)

    def test_truncated_read_nulls_total_and_preserves_partial_counts(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            fp = Path(td) / "big.bin"
            marker = b"ml1canary" + b"a" * 32
            fp.write_bytes(b"x" * 10 + marker + b"y" * 200)
            st = os.lstat(fp)
            entry = sio.SnapshotFile("big.bin", "artifact/sha256:x", "other_artifacts", fp, st.st_size, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_mode)
            # Prefix contains 1 hit.
            res1 = rb.scan_file_bytes(entry, {"c1": marker}, chunk_size=16, max_bytes=80)
            self.assertEqual(res1.status, "truncated")
            self.assertIsNone(res1.counts["c1"])
            self.assertEqual(res1.partial_counts["c1"], 1)
            self.assertIsNone(res1.file_sha256)
            self.assertIsNone(res1.all_zero)
            # 1-byte cap misses marker past byte 1 -> total MUST be None, partial 0.
            res2 = rb.scan_file_bytes(entry, {"c1": marker}, chunk_size=16, max_bytes=1)
            self.assertEqual(res2.status, "truncated")
            self.assertIsNone(res2.counts["c1"])
            self.assertEqual(res2.partial_counts["c1"], 0)

    def test_missing_and_unreadable_files_return_none_counts(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            fp = Path(td) / "gone.bin"
            entry = sio.SnapshotFile("gone.bin", "artifact/sha256:g", "other_artifacts", fp, 10, 1, 1, 1, stat.S_IFREG | 0o600)
            res = rb.scan_file_bytes(entry, {"c1": b"marker12345"})
            self.assertEqual(res.status, "disappeared")
            self.assertIsNone(res.counts["c1"])
            self.assertIsNone(res.partial_counts["c1"])

            fp.write_bytes(b"hello")
            st = os.lstat(fp)
            entry2 = sio.SnapshotFile("gone.bin", "artifact/sha256:g", "other_artifacts", fp, st.st_size, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_mode)
            with mock.patch("snapshot_io.open_regular_nofollow", side_effect=PermissionError(13, "denied")):
                res2 = rb.scan_file_bytes(entry2, {"c1": b"marker12345"})
            self.assertEqual(res2.status, "unreadable")
            self.assertEqual(res2.error_code, "EACCES")
            self.assertIsNone(res2.counts["c1"])
            self.assertIsNone(res2.partial_counts["c1"])


class OpenWebUIScannerTests(unittest.TestCase):
    def test_end_to_end_clean_snapshot_schema_v2_privacy_manifest_and_immutability(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            base = Path(td)
            reg_path, reg_doc = _make_registry(base / "reg")
            target = _canary_by_kind(reg_doc, "target")
            retained = _canary_by_kind(reg_doc, "retained")
            neg = _canary_by_kind(reg_doc, "negative_control")
            snap = base / "snap"
            out = base / "out"
            _build_full_clean_snapshot(snap, str(target["marker"]), str(retained["marker"]), include_cache=True)
            (snap / f"orphan-{target['marker']}.bin").write_bytes(b"leftover " + str(target["marker"]).encode("utf-8"))
            before = _snapshot_tree_hashes(snap)

            code, summary = scan.run_scan(
                snapshot=snap, registry=reg_path, run_id="synth-001", out_dir=out, snapshot_kind="quiesced_copy",
            )
            self.assertEqual(before, _snapshot_tree_hashes(snap))
            self.assertEqual(code, sio.EXIT_OK)
            self.assertEqual(summary["schema_version"], 2)
            self.assertEqual(summary["snapshot_identity_basis"], "content_sha256")
            self.assertEqual(summary["inspection_classification"], "full_complete")
            self.assertTrue(summary["quiesced_snapshot_eligible"])
            self.assertEqual(summary["populated_baseline_qualification"], "not_evaluated_by_generic_scanner")
            self.assertEqual(summary["negative_control_status"], "clean")
            self.assertTrue(summary["negative_control_clean"])
            self.assertTrue(summary["coverage_complete_in_scope"])
            self.assertNotIn("unclassified_raw_minus_logical", json.dumps(summary))

            manifest_lines = (out / "MANIFEST.sha256").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(manifest_lines), 3)
            self.assertEqual(stat.S_IMODE(os.lstat(out).st_mode), 0o700)
            for line in manifest_lines:
                digest, fname = line.split("  ")
                fp = out / fname
                self.assertEqual(stat.S_IMODE(os.lstat(fp).st_mode), 0o600)
                self.assertEqual(hashlib.sha256(fp.read_bytes()).hexdigest(), digest)

            combined = "\n".join((out / n).read_text(encoding="utf-8") for n in ("summary.json", "observations.json", "details.json"))
            self.assertNotIn("unclassified_raw_minus_logical", combined)
            for secret in (
                str(target["marker"]), str(retained["marker"]), str(neg["marker"]),
                str(reg_doc["seed"]), "SECRET_PASSWORD_HASH_DO_NOT_LEAK", "private-user-email@example.invalid",
            ):
                self.assertNotIn(secret, combined)

            obs_doc = json.loads((out / "observations.json").read_text(encoding="utf-8"))
            by_key = {(o["store_id"], o["canary_kind"]): o for o in obs_doc["observations"]}
            self.assertEqual(by_key[("uploads", "target")]["observation_status"], "present")
            self.assertEqual(by_key[("uploads", "target")]["physical_measurement_state"], "complete_positive")
            self.assertEqual(by_key[("uploads", "negative_control")]["physical_measurement_state"], "complete_zero")
            self.assertTrue(by_key[("uploads", "negative_control")]["zero_within_store_scope_established"])
            self.assertEqual(by_key[("webui_db", "target")]["logical_record_count"], 1)
            self.assertEqual(by_key[("webui_db", "target")]["logical_text_occurrences"], 1)
            self.assertEqual(by_key[("vector_db", "target")]["logical_record_count"], 3)
            self.assertEqual(by_key[("vector_db", "target")]["logical_text_occurrences"], 3)
            self.assertEqual(by_key[("other_artifacts", "target")]["observation_status"], "present")
            self.assertEqual(by_key[("cache", "target")]["observation_status"], "not_observed")

            details = json.loads((out / "details.json").read_text(encoding="utf-8"))
            self.assertEqual(details["webui_db"]["excluded_sensitive_tables"], ["auth"])
            fts_check = details["chroma_vector_db"]["fts_virtual_view_check"]
            self.assertFalse(fts_check["counted_in_logical_total"])
            self.assertTrue(fts_check["agrees_with_content_table"])
            self.assertEqual(details["chroma_vector_db"]["queue_vectors"]["valid_vectors"], 1)
            self.assertEqual(details["chroma_vector_db"]["hnsw_binary_decode"], "pending")

    def test_issue1_regular_file_named_uploads_with_neg_control_is_contaminated(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            base = Path(td)
            reg_path, reg_doc = _make_registry(base / "reg")
            neg = _canary_by_kind(reg_doc, "negative_control")
            snap = base / "snap"
            snap.mkdir()
            # Regular file named `uploads` instead of a directory, containing negative control.
            (snap / "uploads").write_text(f"leaked {neg['marker']}", encoding="utf-8")
            (snap / "cache").mkdir()
            _create_webui_db(snap / "webui.db")
            _create_chroma_db(snap / "vector_db")

            code, summary = scan.run_scan(snapshot=snap, registry=reg_path, run_id="uploads-file-neg", out_dir=base / "out")
            self.assertEqual(code, sio.EXIT_FAIL_OR_CONTAMINATED)
            self.assertEqual(summary["inspection_classification"], "contaminated")
            self.assertEqual(summary["negative_control_status"], "contaminated")
            self.assertFalse(summary["negative_control_clean"])
            self.assertFalse(summary["coverage_complete_in_scope"])
            self.assertEqual(summary["store_policies"]["uploads"], "unexpected_filesystem_type")
            self.assertTrue(any(h["store_bucket"] == "other_artifacts" for h in summary["negative_control_hits"]))

    def test_issue1_contamination_in_truncated_file_takes_precedence_and_incomplete_never_clean(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            base = Path(td)
            reg_path, reg_doc = _make_registry(base / "reg")
            neg = _canary_by_kind(reg_doc, "negative_control")
            snap = base / "snap"
            (snap / "uploads").mkdir(parents=True)
            (snap / "uploads" / "hit.txt").write_text(f"{neg['marker']}" + "x" * 200, encoding="utf-8")
            (snap / "cache").mkdir()
            _create_webui_db(snap / "webui.db")
            _create_chroma_db(snap / "vector_db")

            code, summary = scan.run_scan(
                snapshot=snap, registry=reg_path, run_id="trunc-neg", out_dir=base / "out1", max_file_bytes=60,
            )
            self.assertEqual(code, sio.EXIT_FAIL_OR_CONTAMINATED)
            self.assertEqual(summary["inspection_classification"], "contaminated")
            self.assertEqual(summary["negative_control_status"], "contaminated")
            self.assertFalse(summary["negative_control_clean"])
            self.assertFalse(summary["coverage_complete_in_scope"])

            # Clean prefix truncated with NO neg hit -> neg status MUST be inconclusive (None), never True!
            snap2 = base / "snap2"
            (snap2 / "uploads").mkdir(parents=True)
            (snap2 / "uploads" / "big.txt").write_text("x" * 200 + f"{neg['marker']}", encoding="utf-8")
            (snap2 / "cache").mkdir()
            _create_webui_db(snap2 / "webui.db")
            _create_chroma_db(snap2 / "vector_db")
            code2, summary2 = scan.run_scan(
                snapshot=snap2, registry=reg_path, run_id="trunc-unknown", out_dir=base / "out2", max_file_bytes=1,
            )
            self.assertEqual(code2, sio.EXIT_INCONCLUSIVE)
            self.assertEqual(summary2["negative_control_status"], "inconclusive")
            self.assertIsNone(summary2["negative_control_clean"])
            obs2 = json.loads((base / "out2" / "observations.json").read_text(encoding="utf-8"))
            up_neg = [o for o in obs2["observations"] if o["store_id"] == "uploads" and o["canary_kind"] == "negative_control"][0]
            self.assertIsNone(up_neg["physical_occurrence_count"])
            self.assertEqual(up_neg["physical_observed_partial_count"], 0)
            self.assertEqual(up_neg["physical_measurement_state"], "incomplete_unknown")
            self.assertFalse(up_neg["zero_within_store_scope_established"])

    def test_issue2_logical_record_counts_separate_from_occurrences(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            base = Path(td)
            reg_path, reg_doc = _make_registry(base / "reg")
            target = _canary_by_kind(reg_doc, "target")
            retained = _canary_by_kind(reg_doc, "retained")
            tm = str(target["marker"])
            rm = str(retained["marker"])
            snap = base / "snap"
            # Row f-1 repeats target twice in data AND once in filename (3 occ, 1 record).
            # Row f-2 holds target once in data (1 occ, 1 record). Total webui_db: 4 occ, 2 records!
            # Chroma embedding_metadata repeats target across 2 keys of id=1 (2 occ, 1 record).
            _build_full_clean_snapshot(
                snap, tm, rm, include_cache=True,
                file_rows=[
                    ("f-1", "u-1", f"name-{tm}.txt", "{}", json.dumps({"content": f"{tm} middle {tm}"}), "h1"),
                    ("f-2", "u-1", "other.txt", "{}", json.dumps({"content": f"again {tm}"}), "h2"),
                    ("f-3", "u-1", "r.txt", "{}", json.dumps({"content": rm}), "h3"),
                ],
                metadata_rows=[
                    (1, "chroma:document", f"a {tm}"),
                    (1, "alt_copy", f"b {tm}"),
                ],
            )
            code, _ = scan.run_scan(snapshot=snap, registry=reg_path, run_id="rec-counts", out_dir=base / "out")
            self.assertEqual(code, sio.EXIT_OK)
            obs = json.loads((base / "out" / "observations.json").read_text(encoding="utf-8"))
            by_key = {(o["store_id"], o["canary_kind"]): o for o in obs["observations"]}
            w_t = by_key[("webui_db", "target")]
            self.assertEqual(w_t["logical_text_occurrences"], 4)
            self.assertEqual(w_t["logical_record_count"], 2)
            v_t = by_key[("vector_db", "target")]
            # embedding_metadata (2 occ, 1 rec) + fts_content (1 occ, 1 rec) + queue (1 occ, 1 rec) = 4 occ, 3 recs.
            self.assertEqual(v_t["logical_text_occurrences"], 4)
            self.assertEqual(v_t["logical_record_count"], 3)

    def test_issue3_malformed_db_reports_null_logical_counts(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            base = Path(td)
            reg_path, _ = _make_registry(base / "reg")
            snap = base / "snap"
            (snap / "uploads").mkdir(parents=True)
            (snap / "cache").mkdir()
            (snap / "webui.db").write_bytes(b"corrupt non-sqlite bytes")
            _create_chroma_db(snap / "vector_db")
            code, summary = scan.run_scan(snapshot=snap, registry=reg_path, run_id="bad-db-null", out_dir=base / "out")
            self.assertEqual(code, sio.EXIT_INCONCLUSIVE)
            self.assertIsNone(summary["negative_control_clean"])
            obs = json.loads((base / "out" / "observations.json").read_text(encoding="utf-8"))
            db_t = [o for o in obs["observations"] if o["store_id"] == "webui_db" and o["canary_kind"] == "target"][0]
            self.assertIsNone(db_t["logical_record_count"])
            self.assertIsNone(db_t["logical_text_occurrences"])
            self.assertIsNone(db_t["logical_observed_partial_record_count"])
            self.assertEqual(db_t["logical_measurement_state"], "incomplete_unknown")
            self.assertFalse(db_t["zero_within_store_scope_established"])
            det = json.loads((base / "out" / "details.json").read_text(encoding="utf-8"))["webui_db"]
            self.assertTrue(all(v is None for v in det["logical_record_count_by_canary"].values()))

    def test_issue4_exclusion_consistency_and_partial_bundle_refusal(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            base = Path(td)
            reg_path, reg_doc = _make_registry(base / "reg")
            target = _canary_by_kind(reg_doc, "target")
            retained = _canary_by_kind(reg_doc, "retained")
            snap = base / "snap"
            _build_full_clean_snapshot(snap, str(target["marker"]), str(retained["marker"]), include_cache=True)

            # Partial SQLite exclusions MUST be refused before scanning.
            for bad_excl in ("webui.db", "webui.db-wal", "webui.db-shm", "chroma.sqlite3", "unknown_store"):
                with self.assertRaises(sio.ScanError) as ctx:
                    scan.run_scan(snapshot=snap, registry=reg_path, run_id="bad-excl", out_dir=base / "o_bad", exclude_areas=[bad_excl])
                self.assertEqual(ctx.exception.code, "unsupported_exclusion")

            # Whole-store exclusion webui_db & vector_db MUST NOT call logical inspectors.
            with mock.patch("sqlite_inspect.inspect_openwebui_db", side_effect=AssertionError("must not open webui.db")), \
                 mock.patch("chroma_inspect.inspect_chroma_store", side_effect=AssertionError("must not open chroma")):
                code, summary = scan.run_scan(
                    snapshot=snap, registry=reg_path, run_id="excl-dbs", out_dir=base / "o_ok",
                    exclude_areas=["webui_db", "vector_db"],
                )
            self.assertEqual(code, sio.EXIT_OK)
            self.assertEqual(summary["store_policies"]["webui_db"], "explicitly_excluded")
            self.assertEqual(summary["store_policies"]["vector_db"], "explicitly_excluded")
            details = json.loads((base / "o_ok" / "details.json").read_text(encoding="utf-8"))
            self.assertFalse(details["webui_db"]["opened"])
            self.assertFalse(details["chroma_vector_db"]["opened"])

    def test_issue5_dangling_external_and_special_files_mark_store_incomplete(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            base = Path(td)
            reg_path, reg_doc = _make_registry(base / "reg")
            target = _canary_by_kind(reg_doc, "target")
            snap = base / "snap"
            (snap / "uploads").mkdir(parents=True)
            (snap / "cache").mkdir()
            (snap / "cache" / "internal.bin").write_bytes(b"ok")
            (snap / "cache" / "hf-link").symlink_to(snap / "cache" / "internal.bin")
            _create_webui_db(snap / "webui.db")
            _create_chroma_db(snap / "vector_db")
            # Dangling symlink in uploads/.
            (snap / "uploads" / "missing-target.txt").symlink_to(snap / "uploads" / "never-existed.txt")

            code, summary = scan.run_scan(
                snapshot=snap, registry=reg_path, run_id="dang-link", out_dir=base / "out1", exclude_areas=["cache"],
            )
            self.assertEqual(code, sio.EXIT_INCONCLUSIVE)
            self.assertIsNone(summary["negative_control_clean"])
            obs1 = json.loads((base / "out1" / "observations.json").read_text(encoding="utf-8"))
            up_t = [o for o in obs1["observations"] if o["store_id"] == "uploads" and o["canary_kind"] == "target"][0]
            self.assertEqual(up_t["observation_status"], "inconclusive")
            self.assertFalse(up_t["zero_within_store_scope_established"])
            self.assertIn("dangling_symlink:dangling_symlink", up_t["error_codes"])
            # Excluded cache symlink did not mark cache incomplete.
            c_t = [o for o in obs1["observations"] if o["store_id"] == "cache" and o["canary_kind"] == "target"][0]
            self.assertEqual(c_t["observation_status"], "out_of_scope")

            # External symlink in uploads/ is never followed or read.
            outside = base / "outside.txt"
            outside.write_text(f"outside {target['marker']}", encoding="utf-8")
            (snap / "uploads" / "missing-target.txt").unlink()
            (snap / "uploads" / "ext.txt").symlink_to(outside)
            code2, _ = scan.run_scan(
                snapshot=snap, registry=reg_path, run_id="ext-link", out_dir=base / "out2", exclude_areas=["cache"],
            )
            self.assertEqual(code2, sio.EXIT_INCONCLUSIVE)
            obs2 = json.loads((base / "out2" / "observations.json").read_text(encoding="utf-8"))
            up_t2 = [o for o in obs2["observations"] if o["store_id"] == "uploads" and o["canary_kind"] == "target"][0]
            self.assertEqual(up_t2["observation_status"], "inconclusive")
            self.assertIn("external_symlink:external_symlink", up_t2["error_codes"])

            # FIFO special file in uploads/ marks uploads incomplete (POSIX).
            if hasattr(os, "mkfifo"):
                (snap / "uploads" / "ext.txt").unlink()
                os.mkfifo(snap / "uploads" / "pipe.fifo")
                code3, _ = scan.run_scan(
                    snapshot=snap, registry=reg_path, run_id="fifo-test", out_dir=base / "out3", exclude_areas=["cache"],
                )
                self.assertEqual(code3, sio.EXIT_INCONCLUSIVE)
                obs3 = json.loads((base / "out3" / "observations.json").read_text(encoding="utf-8"))
                up_t3 = [o for o in obs3["observations"] if o["store_id"] == "uploads" and o["canary_kind"] == "target"][0]
                self.assertIn("special_file_skipped:special_file", up_t3["error_codes"])

    def test_issue6_filename_and_label_privacy_outside_uploads(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            base = Path(td)
            reg_path, reg_doc = _make_registry(base / "reg")
            target = _canary_by_kind(reg_doc, "target")
            retained = _canary_by_kind(reg_doc, "retained")
            snap = base / "snap"
            _build_full_clean_snapshot(
                snap, str(target["marker"]), str(retained["marker"]),
                include_cache=True,
                collection_name="owner-bob@example.invalid-col",
            )
            (snap / "person@example.invalid.txt").write_text("harmless text", encoding="utf-8")
            sdir = snap / "alice@example.invalid"
            sdir.mkdir()
            (sdir / "private-notes.pdf").write_bytes(b"pdf-bytes")
            bad_seg = snap / "vector_db" / "seg-carol@example.invalid"
            bad_seg.mkdir()
            (bad_seg / "header.bin").write_bytes(b"\x00" * 4)

            buf_out, buf_err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
                code = scan.main([
                    "--snapshot", str(snap), "--registry", str(reg_path),
                    "--run-id", "priv-check", "--out", str(base / "out"), "--json",
                ])
            self.assertEqual(code, sio.EXIT_INCONCLUSIVE)  # unmatched segment dir
            combined = buf_out.getvalue() + buf_err.getvalue() + "\n".join(
                (base / "out" / n).read_text(encoding="utf-8")
                for n in ("summary.json", "observations.json", "details.json", "MANIFEST.sha256")
            )
            for forbidden in (
                "person@example.invalid", "alice@example.invalid", "private-notes.pdf",
                "owner-bob@example.invalid-col", "seg-carol@example.invalid", "@example.invalid",
            ):
                self.assertNotIn(forbidden, combined)

            # Direct check on evidence email leak guard.
            dc = sio.import_deploycheck()
            with self.assertRaises(dc.UnsafeEvidence):
                ev.write_private_evidence(base / "leak_out", {"summary.json": {"note": "x@example.invalid"}})

    def test_issue7_missing_required_stores_never_out_of_scope(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            base = Path(td)
            reg_path, _ = _make_registry(base / "reg")
            for missing_store in ("vector_db", "uploads", "cache"):
                snap = base / f"snap_{missing_store}"
                snap.mkdir()
                if missing_store != "uploads":
                    (snap / "uploads").mkdir()
                if missing_store != "cache":
                    (snap / "cache").mkdir()
                _create_webui_db(snap / "webui.db")
                if missing_store != "vector_db":
                    _create_chroma_db(snap / "vector_db")
                code, summary = scan.run_scan(
                    snapshot=snap, registry=reg_path,
                    run_id=f"miss-{missing_store.replace('_', '-')}",
                    out_dir=base / f"out_{missing_store}",
                )
                self.assertEqual(code, sio.EXIT_INCONCLUSIVE, missing_store)
                self.assertEqual(summary["store_policies"][missing_store], "required_missing")
                self.assertIsNone(summary["negative_control_clean"])

            # Deliberately excluding cache matches the preserved P05A non-cache copy pattern -> exit 0.
            snap_ok = base / "snap_nocache"
            (snap_ok / "uploads").mkdir(parents=True)
            _create_webui_db(snap_ok / "webui.db")
            _create_chroma_db(snap_ok / "vector_db")
            code_ok, sum_ok = scan.run_scan(
                snapshot=snap_ok, registry=reg_path, run_id="excl-cache", out_dir=base / "out_nocache",
                exclude_areas=["cache"], snapshot_kind="quiesced_copy",
            )
            self.assertEqual(code_ok, sio.EXIT_OK)
            self.assertEqual(sum_ok["store_policies"]["cache"], "explicitly_excluded")
            self.assertEqual(sum_ok["inspection_classification"], "restricted_diagnostic_complete")
            self.assertTrue(sum_ok["quiesced_snapshot_eligible"])
            self.assertEqual(sum_ok["populated_baseline_qualification"], "not_evaluated_by_generic_scanner")

    def test_real_uncheckpointed_wal_fixture_reads_logical_and_separates_raw_wal(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            base = Path(td)
            reg_path, reg_doc = _make_registry(base / "reg")
            target = _canary_by_kind(reg_doc, "target")
            retained = _canary_by_kind(reg_doc, "retained")
            snap = base / "snap"
            (snap / "uploads").mkdir(parents=True)
            _create_webui_db(snap / "webui.db", wal_mode=True, checkpoint=True)
            writer = sqlite3.connect(snap / "webui.db")
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute(
                "INSERT INTO file VALUES (?, ?, ?, ?, ?, ?)",
                ("f-wal", "u-1", "wal.txt", "{}", json.dumps({"content": f"wal {target['marker']}"}), "hw"),
            )
            writer.execute("INSERT INTO chat_message VALUES (?, ?)", ("m-wal", f"chat {retained['marker']}"))
            writer.commit()
            self.assertNotIn(str(target["marker"]).encode(), (snap / "webui.db").read_bytes())
            self.assertIn(str(target["marker"]).encode(), (snap / "webui.db-wal").read_bytes())
            before = _snapshot_tree_hashes(snap)
            try:
                code, _ = scan.run_scan(
                    snapshot=snap, registry=reg_path, run_id="wal-test", out_dir=base / "out",
                    exclude_areas=["vector_db", "cache"],
                )
                self.assertEqual(before["webui.db"][0], hashlib.sha256((snap / "webui.db").read_bytes()).hexdigest())
                self.assertEqual(before["webui.db-wal"][0], hashlib.sha256((snap / "webui.db-wal").read_bytes()).hexdigest())
            finally:
                writer.close()
            self.assertEqual(code, sio.EXIT_OK)
            obs = json.loads((base / "out" / "observations.json").read_text(encoding="utf-8"))
            by_key = {(o["store_id"], o["canary_kind"]): o for o in obs["observations"]}
            t_db = by_key[("webui_db", "target")]
            self.assertEqual(t_db["logical_record_count"], 1)
            self.assertEqual(t_db["raw_breakdown"]["main_db_raw"]["complete"], 0)
            self.assertGreaterEqual(t_db["raw_breakdown"]["wal_raw"]["complete"], 1)

    def test_wal_missing_side_files_refuses_immutable_and_marks_inconclusive(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            base = Path(td)
            reg_path, _ = _make_registry(base / "reg")
            snap = base / "snap"
            snap.mkdir()
            writer = _create_webui_db(snap / "webui.db", wal_mode=True, checkpoint=False)
            assert writer is not None
            writer.execute("INSERT INTO file VALUES ('f1', 'u1', 'a.txt', '{}', 'body', 'h1')")
            writer.commit()
            wal_bytes = (snap / "webui.db-wal").read_bytes()
            db_bytes = (snap / "webui.db").read_bytes()
            writer.close()

            s1 = base / "s1"
            (s1 / "uploads").mkdir(parents=True)
            (s1 / "webui.db").write_bytes(db_bytes)
            (s1 / "webui.db-wal").write_bytes(wal_bytes)
            code1, _ = scan.run_scan(snapshot=s1, registry=reg_path, run_id="wal-no-shm", out_dir=base / "o1", exclude_areas=["vector_db", "cache"])
            self.assertEqual(code1, sio.EXIT_INCONCLUSIVE)
            d1 = json.loads((base / "o1" / "details.json").read_text(encoding="utf-8"))
            self.assertIn("wal_shm_missing", d1["webui_db"]["issues"])
            self.assertIsNone(d1["webui_db"]["open_mode"])

            s2 = base / "s2"
            (s2 / "uploads").mkdir(parents=True)
            (s2 / "webui.db").write_bytes(db_bytes)
            code2, _ = scan.run_scan(snapshot=s2, registry=reg_path, run_id="wal-no-wal", out_dir=base / "o2", exclude_areas=["vector_db", "cache"])
            self.assertEqual(code2, sio.EXIT_INCONCLUSIVE)
            d2 = json.loads((base / "o2" / "details.json").read_text(encoding="utf-8"))
            self.assertIn("wal_file_missing", d2["webui_db"]["issues"])

    def test_incomplete_coverage_keeps_partial_positive_and_null_total(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            base = Path(td)
            reg_path, reg_doc = _make_registry(base / "reg")
            target = _canary_by_kind(reg_doc, "target")
            snap = base / "snap"
            (snap / "uploads").mkdir(parents=True)
            (snap / "uploads" / "a-hit.txt").write_text(str(target["marker"]), encoding="utf-8")
            (snap / "uploads" / "b-locked.txt").write_text("hidden", encoding="utf-8")
            (snap / "cache").mkdir()
            _create_webui_db(snap / "webui.db")
            _create_chroma_db(snap / "vector_db")

            real_open = sio.open_regular_nofollow

            def flaky_open(path: Path) -> int:
                if path.name == "b-locked.txt":
                    raise PermissionError(13, "denied")
                return real_open(path)

            with mock.patch("snapshot_io.open_regular_nofollow", side_effect=flaky_open):
                code, summary = scan.run_scan(snapshot=snap, registry=reg_path, run_id="partial-hit", out_dir=base / "out")
            self.assertEqual(code, sio.EXIT_INCONCLUSIVE)
            self.assertFalse(summary["coverage_complete_in_scope"])
            obs_doc = json.loads((base / "out" / "observations.json").read_text(encoding="utf-8"))
            by_key = {(o["store_id"], o["canary_kind"]): o for o in obs_doc["observations"]}
            up_t = by_key[("uploads", "target")]
            self.assertEqual(up_t["observation_status"], "present")
            self.assertEqual(up_t["coverage_status"], "incomplete")
            self.assertIsNone(up_t["physical_occurrence_count"])
            self.assertEqual(up_t["physical_observed_partial_count"], 1)
            self.assertEqual(up_t["physical_measurement_state"], "incomplete_partial_positive")
            up_neg = by_key[("uploads", "negative_control")]
            self.assertEqual(up_neg["observation_status"], "inconclusive")
            self.assertIsNone(up_neg["physical_occurrence_count"])
            self.assertEqual(up_neg["physical_measurement_state"], "incomplete_unknown")

    def test_chroma_malformed_vectors_unmatched_dirs_and_empty_index(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            base = Path(td)
            reg_path, reg_doc = _make_registry(base / "reg")
            target = _canary_by_kind(reg_doc, "target")
            snap = base / "snap"
            (snap / "uploads").mkdir(parents=True)
            (snap / "cache").mkdir()
            vdb = snap / "vector_db"
            col_id = "44444444-4444-4444-8444-444444444444"
            topic = f"persistent://default/default/{col_id}"
            _create_chroma_db(
                vdb,
                collections=[(col_id, "col-a", 4)],
                segments=[("seg-vec-missing", "urn:chroma:segment/vector/hnsw-local-persisted", "VECTOR", topic, col_id)],
                queue_rows=[
                    (1, topic, _pack_f32([1.0, 2.0, 3.0, 4.0]), "FLOAT32", "{}"),
                    (2, topic, b"\x00\x01\x02", "FLOAT32", "{}"),
                    (3, topic, _pack_f32([1.0, math.nan, 0.0, 0.0]), "FLOAT32", "{}"),
                    (4, topic, _pack_f32([1.0, 2.0]), "FLOAT32", "{}"),
                    (5, topic, b"\x00\x00\x00\x00", "INT8", json.dumps({"m": target["marker"]})),
                ],
            )
            orphan = vdb / "orphan-seg-dir"
            orphan.mkdir()
            (orphan / "data_level0.bin").write_bytes(b"\x00" * 16)
            _create_webui_db(snap / "webui.db")

            code, _ = scan.run_scan(snapshot=snap, registry=reg_path, run_id="chroma-bad", out_dir=base / "out")
            self.assertEqual(code, sio.EXIT_INCONCLUSIVE)
            cd = json.loads((base / "out" / "details.json").read_text(encoding="utf-8"))["chroma_vector_db"]
            self.assertEqual(cd["queue_vectors"]["valid_vectors"], 1)
            self.assertEqual(cd["queue_vectors"]["malformed_vectors"], 4)
            self.assertEqual(cd["hits_by_storage"]["embeddings_queue_metadata"]["text_occurrences_by_canary"][str(target["canary_id"])], 1)
            # Established totals MUST be None when Chroma inspection is incomplete; partial holds 1.
            self.assertIsNone(cd["logical_record_count_by_canary"][str(target["canary_id"])])
            self.assertEqual(cd["observed_partial_record_count_by_canary"][str(target["canary_id"])], 1)
            # Non-UUID segment dir name is hashed.
            self.assertTrue(cd["unmatched_segment_dirs"][0].startswith("segdir:"))
            self.assertTrue(cd["missing_vector_segment_dirs"][0].startswith("segdir:"))

            snap_empty = base / "snap_empty"
            (snap_empty / "uploads").mkdir(parents=True)
            (snap_empty / "cache").mkdir()
            _create_webui_db(snap_empty / "webui.db")
            _create_chroma_db(snap_empty / "vector_db")
            code_e, _ = scan.run_scan(snapshot=snap_empty, registry=reg_path, run_id="chroma-empty", out_dir=base / "out_empty")
            self.assertEqual(code_e, sio.EXIT_OK)

    def test_duplicate_mappings_content_identity_quiesced_flag_and_hygiene(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            base = Path(td)
            reg_path, reg_doc = _make_registry(base / "reg")
            target = _canary_by_kind(reg_doc, "target")
            retained = _canary_by_kind(reg_doc, "retained")
            loaded = sio.load_all_canaries(reg_path)

            # Duplicate app_file_id across two canaries MUST fail.
            dup_map = base / "dup_map.json"
            dup_map.write_text(json.dumps({
                "run_id": "synth-dup",
                "files": {
                    str(target["canary_id"]): {"app_file_id": "same-id"},
                    str(retained["canary_id"]): {"app_file_id": "same-id"},
                },
            }), encoding="utf-8")
            with self.assertRaises(sio.ScanError) as ctx:
                sio.load_optional_mappings(dup_map, loaded)
            self.assertEqual(ctx.exception.code, "mappings_duplicate_id")

            # Live copy is NEVER quiesced_baseline_eligible.
            snap = base / "snap"
            _build_full_clean_snapshot(snap, str(target["marker"]), str(retained["marker"]), include_cache=True)
            code1, sum1 = scan.run_scan(
                snapshot=snap, registry=reg_path, run_id="live-id", out_dir=base / "o1", snapshot_kind="live_copy",
            )
            self.assertEqual(code1, sio.EXIT_OK)
            self.assertFalse(sum1["quiesced_snapshot_eligible"])

            # Flip 1 byte in cache/model.bin preserving size and mtime_ns -> content snapshot_id MUST change!
            model_fp = snap / "cache" / "model.bin"
            orig_st = os.lstat(model_fp)
            data = bytearray(model_fp.read_bytes())
            data[0] ^= 0xFF
            model_fp.write_bytes(bytes(data))
            os.utime(model_fp, ns=(orig_st.st_atime_ns, orig_st.st_mtime_ns))
            code2, sum2 = scan.run_scan(
                snapshot=snap, registry=reg_path, run_id="changed-byte", out_dir=base / "o2", snapshot_kind="quiesced_copy",
            )
            self.assertEqual(code2, sio.EXIT_OK)
            self.assertNotEqual(sum1["snapshot_id"], sum2["snapshot_id"])

            # Missing snapshot CLI returns 3 with expected stderr captured silently.
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                rc = scan.main(["--snapshot", str(base / "nope"), "--registry", str(reg_path),
                                "--run-id", "miss-cli", "--out", str(base / "o3")])
            self.assertEqual(rc, sio.EXIT_UNAVAILABLE)
            self.assertIn("snapshot_missing", err_buf.getvalue())

            # Overwrite prevention, path overlaps, tampered registry, broad paths.
            with self.assertRaises(sio.ScanError) as ctx_ow:
                scan.run_scan(snapshot=snap, registry=reg_path, run_id="live-id", out_dir=base / "o1")
            self.assertEqual(ctx_ow.exception.code, "output_refused")
            with self.assertRaises(sio.ScanError):
                scan.run_scan(snapshot=snap, registry=reg_path, run_id="ov", out_dir=snap / "inside")
            repo_root = sio.import_deploycheck().find_repo_root(HERE)
            if repo_root is not None:
                with self.assertRaises(sio.ScanError):
                    sio.validate_snapshot_dir(repo_root, repo_root)
                with self.assertRaises(sio.ScanError):
                    sio.validate_snapshot_dir(repo_root / "docs", repo_root)
                with self.assertRaises(sio.ScanError):
                    sio.validate_snapshot_dir(repo_root / "shared" / "ml1" / "canaries", repo_root)

            bad_reg = base / "bad_reg.json"
            bad_doc = json.loads(reg_path.read_text(encoding="utf-8"))
            bad_doc["records"][0]["marker"] = "ml1canary" + "f" * 32
            bad_reg.write_text(json.dumps(bad_doc), encoding="utf-8")
            with self.assertRaises(sio.ScanError) as ctx_reg:
                scan.run_scan(snapshot=snap, registry=bad_reg, run_id="bad-reg", out_dir=base / "o4")
            self.assertEqual(ctx_reg.exception.code, "registry_invalid")

    def test_fts_mismatch_detected_and_not_double_counted(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            base = Path(td)
            reg_path, reg_doc = _make_registry(base / "reg")
            target = _canary_by_kind(reg_doc, "target")
            snap = base / "snap"
            (snap / "uploads").mkdir(parents=True)
            (snap / "cache").mkdir()
            _create_webui_db(snap / "webui.db")
            vdb = snap / "vector_db"
            col_id = "55555555-5555-4555-8555-555555555555"
            _create_chroma_db(vdb, collections=[(col_id, "col", 4)], segments=[], fts_rows=[(1, f"doc {target['marker']}")])
            conn = sqlite3.connect(vdb / "chroma.sqlite3")
            conn.execute("UPDATE embedding_fulltext_search_content SET c0 = 'clean' WHERE id = 1")
            conn.commit()
            conn.close()
            code, _ = scan.run_scan(snapshot=snap, registry=reg_path, run_id="fts-drift", out_dir=base / "out")
            self.assertEqual(code, sio.EXIT_INCONCLUSIVE)
            fts = json.loads((base / "out" / "details.json").read_text(encoding="utf-8"))["chroma_vector_db"]["fts_virtual_view_check"]
            self.assertFalse(fts["agrees_with_content_table"])
            self.assertFalse(fts["counted_in_logical_total"])

    def test_unreadable_directory_and_snapshot_change_during_scan(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root ignores chmod 000 directory permissions")
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            base = Path(td)
            reg_path, _ = _make_registry(base / "reg")
            snap = base / "snap"
            locked = snap / "uploads"
            locked.mkdir(parents=True)
            (locked / "secret.txt").write_text("hi", encoding="utf-8")
            (snap / "cache").mkdir()
            _create_webui_db(snap / "webui.db")
            _create_chroma_db(snap / "vector_db")
            os.chmod(locked, 0o000)
            try:
                code, summary = scan.run_scan(snapshot=snap, registry=reg_path, run_id="unreadable-dir", out_dir=base / "out")
            finally:
                os.chmod(locked, 0o700)
            self.assertEqual(code, sio.EXIT_INCONCLUSIVE)
            self.assertIsNone(summary["negative_control_clean"])
            self.assertGreaterEqual(summary["totals"]["unreadable_discovery_entries"], 1)

            with mock.patch("snapshot_io.snapshot_changed", return_value=(True, ["file_metadata_changed"])):
                code2, sum2 = scan.run_scan(snapshot=snap, registry=reg_path, run_id="mut-snap", out_dir=base / "out2")
            self.assertEqual(code2, sio.EXIT_INCONCLUSIVE)
            self.assertTrue(sum2["snapshot_changed_during_scan"])
            self.assertIsNone(sum2["negative_control_clean"])

    def test_empty_scope_refused_and_no_inspected_evidence_inconclusive(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            base = Path(td)
            reg_path, reg_doc = _make_registry(base / "reg")
            snap = base / "snap"
            (snap / "uploads").mkdir(parents=True)
            (snap / "cache").mkdir()
            _create_webui_db(snap / "webui.db")
            _create_chroma_db(snap / "vector_db")
            all_four = ["uploads", "webui_db", "vector_db", "cache"]

            # 1. All four supported stores excluded -> exit 2 before scanning or creating --out.
            out_empty_scope = base / "out_empty_scope"
            with self.assertRaises(sio.ScanError) as ctx1:
                scan.run_scan(
                    snapshot=snap, registry=reg_path, run_id="empty-scope",
                    out_dir=out_empty_scope, snapshot_kind="quiesced_copy", exclude_areas=all_four,
                )
            self.assertEqual(ctx1.exception.code, "empty_inspection_scope")
            self.assertEqual(ctx1.exception.exit_code, sio.EXIT_REFUSED)
            self.assertFalse(out_empty_scope.exists())

            # 2. All four excluded WITH miscellaneous artifact present -> still refused exit 2.
            (snap / "misc.txt").write_text("unrelated", encoding="utf-8")
            with self.assertRaises(sio.ScanError) as ctx2:
                scan.run_scan(
                    snapshot=snap, registry=reg_path, run_id="empty-scope-misc",
                    out_dir=base / "out_misc", snapshot_kind="quiesced_copy", exclude_areas=all_four,
                )
            self.assertEqual(ctx2.exception.code, "empty_inspection_scope")

            # 3. Only empty uploads/ in scope -> no meaningful inspected evidence (exit 4, neg inconclusive),
            #    while uploads/ itself still records a legitimate complete zero observation.
            code3, sum3 = scan.run_scan(
                snapshot=snap, registry=reg_path, run_id="zero-ev",
                out_dir=base / "out_zero_ev", snapshot_kind="quiesced_copy",
                exclude_areas=["webui_db", "vector_db", "cache"],
            )
            self.assertEqual(code3, sio.EXIT_INCONCLUSIVE)
            self.assertEqual(sum3["inspection_classification"], "no_inspected_evidence")
            self.assertEqual(sum3["meaningful_files_scanned"], 0)
            self.assertEqual(sum3["negative_control_status"], "inconclusive")
            self.assertIsNone(sum3["negative_control_clean"])
            self.assertFalse(sum3["quiesced_snapshot_eligible"])
            obs3 = json.loads((base / "out_zero_ev" / "observations.json").read_text(encoding="utf-8"))
            up_obs = [o for o in obs3["observations"] if o["store_id"] == "uploads"]
            self.assertTrue(all(o["observation_status"] == "not_observed" and o["zero_within_store_scope_established"] for o in up_obs))

            # 4. Legitimately empty uploads/ inside a full snapshot -> full_complete exit 0.
            code4, sum4 = scan.run_scan(
                snapshot=snap, registry=reg_path, run_id="empty-uploads-full",
                out_dir=base / "out_full_empty_up", snapshot_kind="quiesced_copy",
            )
            self.assertEqual(code4, sio.EXIT_OK)
            self.assertEqual(sum4["inspection_classification"], "full_complete")
            self.assertTrue(sum4["quiesced_snapshot_eligible"])
            self.assertEqual(sum4["populated_baseline_qualification"], "not_evaluated_by_generic_scanner")

    def test_missing_target_or_retained_markers_stay_valid_generic_scans(self) -> None:
        with tempfile.TemporaryDirectory(dir="/tmp") as td:
            base = Path(td)
            reg_path, reg_doc = _make_registry(base / "reg")
            target = str(_canary_by_kind(reg_doc, "target")["marker"])
            retained = str(_canary_by_kind(reg_doc, "retained")["marker"])

            # Post-deletion-like snapshot: no target marker, retained present.
            s_no_t = base / "no_target"
            (s_no_t / "uploads").mkdir(parents=True)
            (s_no_t / "uploads" / "r.txt").write_text(f"keep {retained}", encoding="utf-8")
            (s_no_t / "cache").mkdir()
            _create_webui_db(s_no_t / "webui.db", file_rows=[("f2", "u1", "r.txt", "{}", retained, "h2")])
            _create_chroma_db(s_no_t / "vector_db")
            code_t, sum_t = scan.run_scan(snapshot=s_no_t, registry=reg_path, run_id="no-target", out_dir=base / "o_nt", snapshot_kind="quiesced_copy")
            self.assertEqual(code_t, sio.EXIT_OK)
            self.assertEqual(sum_t["inspection_classification"], "full_complete")
            self.assertTrue(sum_t["quiesced_snapshot_eligible"])
            self.assertEqual(sum_t["populated_baseline_qualification"], "not_evaluated_by_generic_scanner")
            obs_t = json.loads((base / "o_nt" / "observations.json").read_text(encoding="utf-8"))
            self.assertEqual([o["observation_status"] for o in obs_t["observations"] if o["store_id"] == "uploads" and o["canary_kind"] == "target"], ["not_observed"])
            self.assertEqual([o["observation_status"] for o in obs_t["observations"] if o["store_id"] == "uploads" and o["canary_kind"] == "retained"], ["present"])

            # Valid snapshot with no retained marker (target present).
            s_no_r = base / "no_retained"
            (s_no_r / "uploads").mkdir(parents=True)
            (s_no_r / "uploads" / "t.txt").write_text(f"del {target}", encoding="utf-8")
            (s_no_r / "cache").mkdir()
            _create_webui_db(s_no_r / "webui.db", file_rows=[("f1", "u1", "t.txt", "{}", target, "h1")])
            _create_chroma_db(s_no_r / "vector_db")
            code_r, sum_r = scan.run_scan(snapshot=s_no_r, registry=reg_path, run_id="no-retained", out_dir=base / "o_nr", snapshot_kind="quiesced_copy")
            self.assertEqual(code_r, sio.EXIT_OK)
            self.assertEqual(sum_r["populated_baseline_qualification"], "not_evaluated_by_generic_scanner")
            obs_r = json.loads((base / "o_nr" / "observations.json").read_text(encoding="utf-8"))
            self.assertEqual([o["observation_status"] for o in obs_r["observations"] if o["store_id"] == "uploads" and o["canary_kind"] == "retained"], ["not_observed"])
            self.assertEqual([o["observation_status"] for o in obs_r["observations"] if o["store_id"] == "uploads" and o["canary_kind"] == "target"], ["present"])


if __name__ == "__main__":
    unittest.main()
