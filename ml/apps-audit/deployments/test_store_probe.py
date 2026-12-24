"""Offline tests for store_probe.py on a synthetic Open WebUI-like data folder.

The folder is built in a temporary directory: a rollback-journal metadata database, a
WAL-mode Chroma-like database, segment files, an upload, a model cache and a symbolic link.
Every table, name and marker below is synthetic.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import store_probe as sp

ROW_MARKER = "ML1-SYNTHETIC-ROW-CONTENT-7f3a"
UPLOAD_NAME = "0d1c-uuid_Private Report For Someone.pdf"


def build_data_folder(root: Path) -> None:
    with contextlib.closing(sqlite3.connect(root / "webui.db")) as db:
        db.executescript(f"""
            CREATE TABLE user (id TEXT, email TEXT);
            CREATE TABLE chat (id TEXT, chat TEXT);
            CREATE TABLE chat_message (id TEXT, content TEXT);
            INSERT INTO user VALUES ('u1', 'a@example.test'), ('u2', 'b@example.test');
            INSERT INTO chat VALUES ('c1', '{{"m": "{ROW_MARKER}"}}');
            INSERT INTO chat_message VALUES ('m1', '{ROW_MARKER}'), ('m2', 'hello');
        """)
        db.commit()
    (root / "vector_db" / "seg-0001").mkdir(parents=True)
    with contextlib.closing(sqlite3.connect(root / "vector_db" / "chroma.sqlite3")) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(f"""
            CREATE TABLE collections (id TEXT, name TEXT, dimension INTEGER);
            CREATE TABLE segments (id TEXT, type TEXT, scope TEXT, collection TEXT);
            CREATE TABLE embeddings (id INTEGER PRIMARY KEY, segment_id TEXT, embedding_id TEXT);
            INSERT INTO collections VALUES ('col1', 'file-1234', 384), ('col2', 'knowledge-5678', 384);
            INSERT INTO segments VALUES ('s1', 'vector', 'METADATA', 'col1');
            INSERT INTO embeddings (segment_id, embedding_id) VALUES ('s1', '{ROW_MARKER}-a'), ('s1', 'b'), ('s1', 'c');
        """)
        db.commit()
    (root / "vector_db" / "seg-0001" / "header.bin").write_bytes(b"\x00" * 16)
    (root / "vector_db" / "seg-0001" / "data_level0.bin").write_bytes(b"\x01" * 64)
    (root / "uploads").mkdir()
    (root / "uploads" / UPLOAD_NAME).write_bytes(b"%PDF synthetic")
    (root / "cache" / "embedding" / "models").mkdir(parents=True)
    (root / "cache" / "embedding" / "models" / "model.safetensors").write_bytes(b"\x02" * 128)
    (root / "empty_dir").mkdir()


def snapshot(root: Path) -> dict[str, tuple[int, str, int]]:
    """Every entry with its size, content hash and modification time, links not followed."""
    state = {}
    for directory, dirnames, filenames in os.walk(root, followlinks=False):
        for name in dirnames + filenames:
            path = Path(directory, name)
            info = os.lstat(path)
            digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() and not path.is_symlink() else ""
            state[path.relative_to(root).as_posix()] = (info.st_size, digest, info.st_mtime_ns)
    return state


def issues(report):
    """(kind, path) of every completeness issue."""
    return {(issue["kind"], issue.get("path")) for issue in report["completeness"]["issues"]}


def corrupt_table(database: Path, table: str) -> None:
    """Overwrite one table's root page so that reading it fails while the schema stays readable."""
    with contextlib.closing(sqlite3.connect(database)) as db:
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
        root_page = db.execute("SELECT rootpage FROM sqlite_master WHERE name = ?", (table,)).fetchone()[0]
    with open(database, "r+b") as handle:
        handle.seek((root_page - 1) * page_size)
        handle.write(b"\xff" * page_size)


def refuse_plain_read_only():
    """Make every mode=ro open fail, as on a read-only mount, so the probe falls back to immutable=1."""
    real_connect = sqlite3.connect

    def connect(database, **kwargs):
        if "immutable=1" not in database:
            raise sqlite3.OperationalError("unable to open database file")
        return real_connect(database, **kwargs)
    return mock.patch.object(sp.sqlite3, "connect", side_effect=connect)


class ProbeTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="ml1-store-probe-")
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name) / "data"
        self.root.mkdir()
        build_data_folder(self.root)
        self.outside = Path(holder.name) / "outside.txt"
        self.outside.write_text("outside the data folder")
        os.symlink(self.outside, self.root / "link-to-outside")
        os.symlink(Path(holder.name), self.root / "link-dir")

    def probe(self, **kwargs):
        return sp.probe(self.root, **kwargs)

    def test_writes_nothing(self):
        before = snapshot(self.root)
        self.probe()
        self.assertEqual(snapshot(self.root), before)
        self.assertFalse((self.root / "vector_db" / "chroma.sqlite3-wal").exists())
        self.assertFalse((self.root / "vector_db" / "chroma.sqlite3-shm").exists())

    def test_totals_areas_and_top_level(self):
        report = self.probe()
        self.assertEqual(report["probe"], "store_probe")
        self.assertEqual(report["totals"]["files"], 6)
        self.assertEqual(set(report["areas"]), {"webui.db", "vector_db", "uploads", "cache"})
        top = {entry["name"]: entry["type"] for entry in report["top_level"]}
        self.assertEqual(top["webui.db"], "file")
        self.assertEqual(top["vector_db"], "dir")
        self.assertEqual(top["empty_dir"], "dir")
        self.assertEqual(top["link-dir"], "link")

    def test_sqlite_tables_counts_and_chroma(self):
        records = {record["path"]: record for record in self.probe()["sqlite"]}
        meta = records["webui.db"]
        self.assertEqual(meta["tables"], {"chat": 1, "chat_message": 2, "user": 2})
        self.assertEqual((meta["journal"], meta["open_mode"]), ("rollback", "ro"))
        chroma = records["vector_db/chroma.sqlite3"]
        self.assertEqual(chroma["journal"], "wal")
        self.assertEqual(chroma["open_mode"], "immutable")  # side files absent: never create them
        self.assertEqual(chroma["chroma_collections"], [
            {"name": "file-1234", "dimension": 384, "embeddings": 3},
            {"name": "knowledge-5678", "dimension": 384, "embeddings": 0},  # counted: zero, not unknown
        ])
        self.assertEqual(chroma["chroma_counts"], "counted")

    def test_synthetic_folder_is_complete(self):
        completeness = self.probe()["completeness"]
        self.assertEqual((completeness["status"], completeness["issues"]), ("complete", []))
        self.assertEqual(completeness["not_itemized_areas"], ["cache"])

    def test_no_row_content_or_upload_name_leaks(self):
        text = json.dumps(self.probe())
        self.assertNotIn(ROW_MARKER, text)
        self.assertNotIn("example.test", text)
        self.assertNotIn("Private Report", text)
        self.assertNotIn("outside the data folder", text)
        uploads = [entry["path"] for entry in self.probe()["files"] if entry["path"].startswith("uploads/")]
        self.assertEqual(len(uploads), 1)
        self.assertRegex(uploads[0], r"^uploads/sha256:[0-9a-f]{16}\.pdf$")

    def test_links_not_followed_and_cache_summarized(self):
        report = self.probe()
        self.assertEqual(report["symlinks_skipped"], 2)
        listed = [entry["path"] for entry in report["files"]]
        self.assertFalse(any(path.startswith("cache/") for path in listed))
        self.assertEqual(report["areas"]["cache"]["files"], 1)
        self.assertFalse(any("link" in path for path in listed))

    def test_list_limit_truncates(self):
        report = self.probe(list_limit=2)
        self.assertEqual(len(report["files"]), 2)
        self.assertTrue(report["files_truncated"])
        self.assertEqual(report["totals"]["files"], 6)
        self.assertEqual(issues(report), {("file_list_truncated", None)})
        self.assertEqual(report["completeness"]["status"], "partial")

    def test_corrupt_sqlite_is_reported_not_raised(self):
        (self.root / "broken.db").write_bytes(sp.SQLITE_MAGIC + b"\xff" * 200)
        report = self.probe()
        records = {record["path"]: record for record in report["sqlite"]}
        self.assertIn("error", records["broken.db"])
        self.assertIsNone(records["broken.db"]["open_mode"])
        self.assertEqual(issues(report), {("sqlite_open_failed", "broken.db")})
        self.assertEqual(records["webui.db"]["tables"]["user"], 2)  # other stores are still reported

    def test_wal_side_files_present_opens_read_only(self):
        db_path = self.root / "live.db"
        writer = sqlite3.connect(db_path)
        self.addCleanup(writer.close)
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE t (x)")
        writer.execute("INSERT INTO t VALUES (1)")
        writer.commit()
        records = {record["path"]: record for record in self.probe()["sqlite"]}
        self.assertEqual(records["live.db"]["open_mode"], "ro")
        self.assertEqual(records["live.db"]["tables"], {"t": 1})

    def test_falls_back_to_immutable(self):
        with refuse_plain_read_only():
            report = self.probe()
        records = {record["path"]: record for record in report["sqlite"]}
        self.assertEqual(records["webui.db"]["open_mode"], "immutable")
        self.assertEqual(records["webui.db"]["tables"]["user"], 2)
        self.assertEqual(report["completeness"]["status"], "complete")  # no side file was left unread


class CompletenessTests(unittest.TestCase):
    """Each way an inventory can be incomplete is reported, and what was read is kept."""

    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="ml1-store-probe-")
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name) / "data"
        self.root.mkdir()
        build_data_folder(self.root)

    def test_unreadable_file_is_partial(self):
        real = sp._read_header
        target = self.root / "vector_db" / "chroma.sqlite3"

        def read(path):
            if Path(path) == target:
                raise PermissionError(13, "denied")
            return real(path)
        with mock.patch.object(sp, "_read_header", side_effect=read):
            report = sp.probe(self.root)
        self.assertEqual(issues(report), {("unreadable", "vector_db/chroma.sqlite3")})
        self.assertEqual(report["unreadable"], [{"path": "vector_db/chroma.sqlite3", "error": "PermissionError"}])
        self.assertEqual([r["path"] for r in report["sqlite"]], ["webui.db"])  # read stores are kept
        self.assertEqual(report["totals"]["files"], 6)

    def test_unreadable_folder_and_vanished_file_are_partial(self):
        real_scandir, real_lstat = os.scandir, os.lstat
        hidden = str(self.root / "vector_db")
        vanished = str(self.root / "uploads" / UPLOAD_NAME)

        def scandir(path="."):
            if os.fspath(path) == hidden:
                raise PermissionError(13, "denied", hidden)
            return real_scandir(path)

        def lstat(path, *args, **kwargs):
            if os.fspath(path) == vanished:
                raise FileNotFoundError(2, "gone", vanished)
            return real_lstat(path, *args, **kwargs)
        with mock.patch.object(sp.os, "scandir", side_effect=scandir), mock.patch.object(sp.os, "lstat", side_effect=lstat):
            report = sp.probe(self.root)
        kinds = issues(report)
        self.assertIn(("unreadable", "vector_db"), kinds)
        self.assertIn(("unreadable", next(e["path"] for e in report["unreadable"] if e["path"].startswith("uploads/"))), kinds)
        self.assertNotIn("Private Report", json.dumps(report))
        self.assertEqual(report["completeness"]["status"], "partial")

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root reads files whatever their permissions")
    def test_real_permission_denied_folder(self):
        locked = self.root / "locked"
        locked.mkdir()
        (locked / "inside.bin").write_bytes(b"x")
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o700)
        report = sp.probe(self.root)
        self.assertIn(("unreadable", "locked"), issues(report))

    def test_table_failure_keeps_other_tables(self):
        corrupt_table(self.root / "webui.db", "chat_message")
        report = sp.probe(self.root)
        meta = {r["path"]: r for r in report["sqlite"]}["webui.db"]
        self.assertEqual(meta["tables"]["user"], 2)
        self.assertEqual(meta["tables"]["chat_message"], {"error": "DatabaseError"})
        self.assertEqual(report["completeness"]["issues"],
                         [{"kind": "sqlite_table_failed", "path": "webui.db", "table": "chat_message"}])

    def test_chroma_failures(self):
        chroma = self.root / "vector_db" / "chroma.sqlite3"
        real = sp._chroma_collections

        def fail_on_chroma(connection, tables):
            if "collections" in tables:
                raise sqlite3.DatabaseError("malformed")
            return real(connection, tables)
        with mock.patch.object(sp, "_chroma_collections", side_effect=fail_on_chroma):
            self.assertEqual(issues(sp.probe(self.root)), {("chroma_failed", "vector_db/chroma.sqlite3")})
        with contextlib.closing(sqlite3.connect(chroma)) as db:
            db.execute("PRAGMA journal_mode=DELETE")
        corrupt_table(chroma, "embeddings")
        report = sp.probe(self.root)
        record = {r["path"]: r for r in report["sqlite"]}["vector_db/chroma.sqlite3"]
        self.assertEqual(record["chroma_counts"], "DatabaseError")
        self.assertEqual([c["embeddings"] for c in record["chroma_collections"]], [None, None])  # unknown, not zero
        self.assertEqual(report["completeness"]["issue_counts"], {"chroma_count_unavailable": 2, "sqlite_table_failed": 1})

    def test_unrecognized_chroma_schema_gives_unknown_counts(self):
        with contextlib.closing(sqlite3.connect(self.root / "vector_db" / "chroma.sqlite3")) as db:
            db.execute("DROP TABLE embeddings")
            db.commit()
        record = {r["path"]: r for r in sp.probe(self.root)["sqlite"]}["vector_db/chroma.sqlite3"]
        self.assertEqual(record["chroma_counts"], "schema_unrecognized")
        self.assertEqual({c["embeddings"] for c in record["chroma_collections"]}, {None})

    def test_unread_wal_and_hot_journal_are_partial(self):
        live = self.root / "live.db"
        writer = sqlite3.connect(live)
        self.addCleanup(writer.close)
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE t (x)")
        writer.execute("INSERT INTO t VALUES (1)")
        writer.commit()
        (self.root / "copy.db").write_bytes(live.read_bytes())  # -wal copied, -shm not: opened immutable
        (self.root / "copy.db-wal").write_bytes(Path(f"{live}-wal").read_bytes())
        report = sp.probe(self.root)
        self.assertEqual(issues(report), {("wal_not_read", "copy.db")})
        (self.root / "copy.db").unlink()
        (self.root / "copy.db-wal").unlink()
        (self.root / "webui.db-journal").write_bytes(b"\xd9\xd5\x05\xf9\x20\xa1\x63\xd7" + b"\x00" * 504)
        with refuse_plain_read_only():
            report = sp.probe(self.root)
        self.assertEqual(issues(report), {("wal_not_read", "live.db"), ("journal_not_applied", "webui.db")})

    def test_special_files_are_counted_not_issues(self):
        if not hasattr(os, "mkfifo"):
            self.skipTest("no named pipes on this system")
        os.mkfifo(self.root / "pipe")
        report = sp.probe(self.root)
        self.assertEqual(report["special_files_skipped"], 1)
        self.assertEqual(report["completeness"]["status"], "complete")
        self.assertIn({"name": "pipe", "type": "other"}, report["top_level"])


class AssessTests(unittest.TestCase):
    """assess_completeness on parsed JSON, as openwebui_check uses it."""

    def report(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "uploads").mkdir()
            (Path(folder) / "uploads" / "a.txt").write_text("x")
            return json.loads(json.dumps(sp.probe(Path(folder))))

    def test_round_trip_gives_the_same_answer(self):
        report = self.report()
        self.assertEqual(sp.assess_completeness(report), report["completeness"])
        self.assertEqual(report["completeness"]["status"], "complete")

    def test_not_an_inventory_or_wrong_schema_is_unavailable(self):
        for value in (None, [], {"probe": "other"}, {**self.report(), "schema": 1}):
            self.assertEqual(sp.assess_completeness(value)["status"], "unavailable", value)

    def test_every_required_field_is_checked(self):
        for name in ("totals", "top_level", "areas", "files", "files_truncated", "symlinks_skipped",
                     "special_files_skipped", "summarized_areas", "unreadable", "sqlite"):
            missing = self.report()
            del missing[name]
            self.assertIn({"kind": "field_missing", "field": name}, sp.assess_completeness(missing)["issues"], name)
            broken = {**self.report(), name: "garbled"}
            self.assertIn({"kind": "field_malformed", "field": name}, sp.assess_completeness(broken)["issues"], name)

    def test_malformed_records_never_raise(self):
        report = self.report()
        report["sqlite"] = [None, {"path": 3}, {"path": "a.db", "open_mode": "rw", "side_files": []},
                            {"path": "b.db", "open_mode": "ro", "side_files": "x", "tables": []},
                            {"path": "c.db", "open_mode": "ro", "side_files": [], "tables": {}, "chroma_collections": "x"},
                            {"path": "d.db", "open_mode": "ro", "side_files": [], "tables": {},
                             "chroma_collections": [None, {"name": "n", "embeddings": -1}]}]
        report["unreadable"] = [None, {"path": 5}]
        result = sp.assess_completeness(report)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["issue_counts"], {"chroma_count_unavailable": 2, "field_malformed": 6, "unreadable": 2})

    def test_issue_list_is_capped_but_counted(self):
        report = self.report()
        report["unreadable"] = [{"path": f"f{i}", "error": "PermissionError"} for i in range(sp.ISSUE_LIST_LIMIT + 5)]
        result = sp.assess_completeness(report)
        self.assertEqual((len(result["issues"]), result["issues_truncated"]), (sp.ISSUE_LIST_LIMIT, True))
        self.assertEqual(result["issue_counts"]["unreadable"], sp.ISSUE_LIST_LIMIT + 5)


class CliTests(unittest.TestCase):
    def test_missing_root_is_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(sp.main(["--root", "/definitely/not/here/ml1"]), 2)

    def test_prints_json(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "uploads").mkdir()
            (Path(folder) / "uploads" / "a.txt").write_text("x")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(sp.main(["--root", folder, "--list-limit", "5"]), 0)
        report = json.loads(out.getvalue())
        self.assertEqual(report["totals"]["files"], 1)
        self.assertEqual(report["hashed_areas"], ["uploads"])


if __name__ == "__main__":
    unittest.main()
