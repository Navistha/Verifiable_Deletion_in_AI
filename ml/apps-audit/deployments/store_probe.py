"""Read-only inventory of an app's data folder (Python standard library only).

Lists what is stored, not what it says:
- every file's path, size and modification time;
- for each SQLite file, its tables and their row counts;
- for a Chroma database, its collection names, dimensions and embedding counts.

It reads no row contents except Chroma collection names and dimensions, follows no symbolic
links and writes nothing. Names under a hashed area (default: uploads) become a SHA-256 prefix,
because upload names can carry user text. A summarized area (default: cache, the built-in
models) gets totals only.

SQLite files are opened with mode=ro. If that fails, for example on a read-only mount where
the WAL index cannot be created, they are opened with immutable=1, which never writes but
can miss changes still in a -wal file; the report records which mode was used. On a running
app, counts are a live snapshot that may be inconsistent; stop the app for a quiesced one.

The report ends with `completeness` (assess_completeness): "complete" when everything it
covers was read; "partial" when something could not be read, such as an unreadable file or
folder, a database or table that would not open, Chroma counts that could not be taken, a
-wal or hot -journal file left unread, a truncated file list, or a missing or malformed
field. Everything that was read is still reported. A store named in an issue was not fully
read, so nothing missing from it may be taken as absent. Summarized areas are complete as
totals but are not itemized, so a file missing from their listing proves nothing either.

It runs inside a short-lived helper container that mounts the volume read-only (see
deploycheck.run_store_probe), and needs only Python 3.11 or newer, so it also runs on an
exported copy:

    python3 store_probe.py --root PATH [--hash-names-under AREA]... [--summarize AREA]... [--list-limit N]

It prints one JSON object. Exit 0 when the inventory ran, whether complete or partial (see
`completeness`); 2 for invalid usage or a missing root.
"""
from __future__ import annotations

import argparse
import collections
import datetime
import hashlib
import json
import os
import platform
import re
import sqlite3
import stat
import sys
import urllib.parse
from pathlib import Path
from typing import Any, Sequence

SCHEMA_VERSION = 2  # 2: completeness, special_files_skipped, chroma_counts; zero embeddings are 0, not null
SQLITE_MAGIC = b"SQLite format 3\x00"
SIDE_FILE_SUFFIXES = ("-wal", "-shm", "-journal")
NAME_RE = re.compile(r"[\w.-]{1,128}")
SUFFIX_RE = re.compile(r"\.[A-Za-z0-9]{1,8}")
DEFAULT_LIST_LIMIT = 500
ISSUE_LIST_LIMIT = 100
ENTRY_TYPES = frozenset({"file", "dir", "link", "other"})


def _iso(timestamp: float) -> str:
    moment = datetime.datetime.fromtimestamp(timestamp, datetime.timezone.utc).replace(microsecond=0)
    return moment.isoformat().replace("+00:00", "Z")


def _hashed(area: str, rest: str) -> str:
    digest = hashlib.sha256(rest.encode("utf-8", "surrogateescape")).hexdigest()[:16]
    suffix = Path(rest).suffix
    return f"{area}/sha256:{digest}{suffix if SUFFIX_RE.fullmatch(suffix) else ''}"


def display_path(relative: str, hash_areas: Sequence[str]) -> str:
    area, sep, rest = relative.partition("/")
    if sep and area in hash_areas:
        return _hashed(area, rest)
    return relative


def _safe_name(name: str) -> str:
    return name if NAME_RE.fullmatch(name) else "sha256:" + hashlib.sha256(name.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _read_header(path: Path) -> bytes:
    """The first 100 bytes of a file. Raises OSError if it cannot be read."""
    with open(path, "rb") as handle:
        return handle.read(100)


def _sqlite_header(path: Path) -> bytes | None:
    """The first 100 bytes if this is an SQLite database file, else None. Raises OSError if unreadable."""
    header = _read_header(path)
    return header if header.startswith(SQLITE_MAGIC) and len(header) == 100 else None


def _connect_read_only(path: Path, header: bytes) -> tuple[sqlite3.Connection, str]:
    """Open without writing anything, and say how: "ro" or "immutable".

    A WAL-mode database (header byte 18 is 2) whose -wal or -shm file is missing would get
    those files created by a mode=ro open in a writable folder, so it is opened immutable.
    Otherwise mode=ro comes first and immutable=1 is the fallback.
    """
    uri = "file:" + urllib.parse.quote(str(path))
    wal_mode = header[18] == 2
    side_files_present = all(Path(f"{path}{suffix}").exists() for suffix in ("-wal", "-shm"))
    attempts = [("immutable", "mode=ro&immutable=1")]
    if not wal_mode or side_files_present:
        attempts.insert(0, ("ro", "mode=ro"))
    last_error: sqlite3.Error | None = None
    for mode, query in attempts:
        connection = None
        try:
            connection = sqlite3.connect(f"{uri}?{query}", uri=True)
            connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
            return connection, mode
        except sqlite3.Error as exc:
            last_error = exc
            if connection is not None:
                connection.close()
    raise last_error or sqlite3.DatabaseError("cannot open")


def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in connection.execute(f"PRAGMA table_info({_quote(table)})")}


def _chroma_collections(connection: sqlite3.Connection, tables: set[str]) -> tuple[list[dict[str, Any]] | None, str | None]:
    """Collection names, dimensions and embedding counts if this looks like a Chroma database.

    Returns (collections, counts): counts is "counted" when the count query ran, so a
    collection without embeddings has 0; "schema_unrecognized" or an error name when it could
    not run, so every count is None (unknown, not zero).
    """
    if "collections" not in tables or "name" not in _columns(connection, "collections"):
        return None, None
    collection_columns = _columns(connection, "collections")
    select = "id, name" + (", dimension" if "dimension" in collection_columns else ", NULL")
    rows = connection.execute(f"SELECT {select} FROM collections ORDER BY name").fetchall()
    counts: dict[Any, int] | None = None
    status = "schema_unrecognized"
    if {"segments", "embeddings"} <= tables and {"id", "collection"} <= _columns(connection, "segments") \
            and "segment_id" in _columns(connection, "embeddings"):
        try:
            counts = {collection_id: int(count) for collection_id, count in connection.execute(
                "SELECT s.collection, count(e.id) FROM embeddings e JOIN segments s ON e.segment_id = s.id GROUP BY s.collection"
            )}
            status = "counted"
        except sqlite3.Error as exc:
            counts, status = None, type(exc).__name__
    result = []
    for collection_id, name, dimension in rows:
        result.append({
            "name": _safe_name(str(name)),
            "dimension": dimension if isinstance(dimension, int) else None,
            "embeddings": counts.get(collection_id, 0) if counts is not None else None,
        })
    return result, status


def inspect_sqlite(path: Path, shown_path: str, header: bytes) -> dict[str, Any]:
    """Table names and row counts (and Chroma collections), never row contents."""
    record: dict[str, Any] = {
        "path": shown_path,
        "journal": "wal" if header[18] == 2 else "rollback",
        "side_files": sorted(suffix for suffix in SIDE_FILE_SUFFIXES if Path(f"{path}{suffix}").exists()),
    }
    try:
        connection, mode = _connect_read_only(path, header)
    except sqlite3.Error as exc:
        record.update({"open_mode": None, "error": type(exc).__name__})
        return record
    record["open_mode"] = mode
    if mode == "immutable" and "-wal" in record["side_files"]:
        record["note"] = "opened immutable: changes still in the -wal file were not read"
    try:
        names = [row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        tables: dict[str, Any] = {}
        for name in names:
            try:
                tables[_safe_name(name)] = connection.execute(f"SELECT count(*) FROM {_quote(name)}").fetchone()[0]
            except sqlite3.Error as exc:
                tables[_safe_name(name)] = {"error": type(exc).__name__}
        record["tables"] = tables
        try:
            collections, counts = _chroma_collections(connection, set(names))
        except sqlite3.Error as exc:
            collections, counts = None, None
            record["chroma_error"] = type(exc).__name__
        if collections is not None:
            record["chroma_collections"] = collections
            record["chroma_counts"] = counts
    except sqlite3.Error as exc:
        record["error"] = type(exc).__name__
    finally:
        connection.close()
    return record


def probe(root: Path, hash_areas: Sequence[str] = ("uploads",), summarize_areas: Sequence[str] = ("cache",),
          list_limit: int = DEFAULT_LIST_LIMIT) -> dict[str, Any]:
    """Walk root without following links and return the inventory as a dictionary."""
    areas: dict[str, dict[str, Any]] = {}
    files: list[dict[str, Any]] = []
    sqlite_records: list[dict[str, Any]] = []
    unreadable: list[dict[str, str]] = []
    skipped_links = skipped_special = 0
    total_files = total_bytes = 0
    truncated = False

    def on_error(exc: OSError) -> None:
        relative = os.path.relpath(exc.filename, root) if exc.filename else "?"
        unreadable.append({"path": display_path(relative, hash_areas), "error": type(exc).__name__})

    for directory, dirnames, filenames in os.walk(root, onerror=on_error, followlinks=False):
        dirnames.sort()
        kept = []
        for dirname in dirnames:
            if os.path.islink(os.path.join(directory, dirname)):
                skipped_links += 1
            else:
                kept.append(dirname)
        dirnames[:] = kept
        for filename in sorted(filenames):
            full = Path(directory, filename)
            relative = full.relative_to(root).as_posix()
            shown_path = display_path(relative, hash_areas)
            try:
                info = os.lstat(full)
            except OSError as exc:
                unreadable.append({"path": shown_path, "error": type(exc).__name__})
                continue
            if stat.S_ISLNK(info.st_mode):
                skipped_links += 1
                continue
            if not stat.S_ISREG(info.st_mode):
                skipped_special += 1  # socket, pipe or device: holds no stored data
                continue
            area = relative.split("/", 1)[0]
            summary = areas.setdefault(area, {"files": 0, "bytes": 0, "latest_mtime_utc": None})
            summary["files"] += 1
            summary["bytes"] += info.st_size
            modified = _iso(info.st_mtime)
            if summary["latest_mtime_utc"] is None or modified > summary["latest_mtime_utc"]:
                summary["latest_mtime_utc"] = modified
            total_files += 1
            total_bytes += info.st_size
            if area not in summarize_areas:
                if len(files) < list_limit:
                    files.append({"path": shown_path, "bytes": info.st_size, "mtime_utc": modified})
                else:
                    truncated = True
            if not filename.endswith(SIDE_FILE_SUFFIXES) and area not in summarize_areas:
                try:
                    header = _sqlite_header(full)
                except OSError as exc:  # unreadable: it may be a database, so it is never skipped quietly
                    unreadable.append({"path": shown_path, "error": type(exc).__name__})
                    continue
                if header is not None:
                    sqlite_records.append(inspect_sqlite(full, shown_path, header))

    top_level = []
    try:
        with os.scandir(root) as entries:
            for entry in sorted(entries, key=lambda e: e.name):
                kind = ("link" if entry.is_symlink() else "dir" if entry.is_dir(follow_symlinks=False)
                        else "file" if entry.is_file(follow_symlinks=False) else "other")
                top_level.append({"name": _safe_name(entry.name), "type": kind})
    except OSError as exc:
        unreadable.append({"path": ".", "error": type(exc).__name__})

    report = {
        "probe": "store_probe",
        "schema": SCHEMA_VERSION,
        "root": str(root),
        "generated_utc": _iso(datetime.datetime.now(datetime.timezone.utc).timestamp()),
        "python": platform.python_version(),
        "sqlite_library": sqlite3.sqlite_version,
        "totals": {"files": total_files, "bytes": total_bytes},
        "top_level": top_level,
        "areas": {name: areas[name] for name in sorted(areas)},
        "files": files,
        "files_truncated": truncated,
        "sqlite": sqlite_records,
        "symlinks_skipped": skipped_links,
        "special_files_skipped": skipped_special,
        "unreadable": unreadable,
        "hashed_areas": sorted(hash_areas),
        "summarized_areas": sorted(summarize_areas),
    }
    report["completeness"] = assess_completeness(report)
    return report


def _is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def assess_completeness(report: Any) -> dict[str, Any]:
    """Say whether an inventory observed everything it covers: complete, partial or unavailable.

    Derived from the inventory's own fields only, so it gives the same answer for probe()'s
    dictionary and for JSON a helper container printed; openwebui_check recomputes it rather
    than trusting the reported value. Issues name a kind and a display path, never content.
    "unavailable" means this is not a store_probe inventory of this schema at all.
    """
    issues: list[dict[str, Any]] = []

    def add(kind: str, path: Any = None, **extra: Any) -> None:
        entry: dict[str, Any] = {"kind": kind}
        if _text(path) is not None:
            entry["path"] = path
        entry.update({key: value for key, value in extra.items() if _text(value) is not None})
        issues.append(entry)

    def result(status: str) -> dict[str, Any]:
        summarized = report.get("summarized_areas") if isinstance(report, dict) else None
        return {
            "status": status,
            "issue_counts": dict(sorted(collections.Counter(issue["kind"] for issue in issues).items())),
            "issues": issues[:ISSUE_LIST_LIMIT],
            "issues_truncated": len(issues) > ISSUE_LIST_LIMIT,
            "not_itemized_areas": sorted(a for a in summarized if isinstance(a, str)) if isinstance(summarized, list) else [],
        }

    if not isinstance(report, dict) or report.get("probe") != "store_probe":
        add("not_an_inventory")
        return result("unavailable")
    if report.get("schema") != SCHEMA_VERSION:
        add("schema_unsupported")
        return result("unavailable")

    def field(name: str, valid: bool) -> None:
        if name not in report:
            add("field_missing", field=name)
        elif not valid:
            add("field_malformed", field=name)

    totals, top, files = report.get("totals"), report.get("top_level"), report.get("files")
    field("totals", isinstance(totals, dict) and _is_count(totals.get("files")) and _is_count(totals.get("bytes")))
    field("top_level", isinstance(top, list) and all(
        isinstance(e, dict) and _text(e.get("name")) and e.get("type") in ENTRY_TYPES for e in top))
    field("areas", isinstance(report.get("areas"), dict))
    field("files", isinstance(files, list) and all(
        isinstance(e, dict) and _text(e.get("path")) and _is_count(e.get("bytes")) for e in files))
    field("files_truncated", isinstance(report.get("files_truncated"), bool))
    field("symlinks_skipped", _is_count(report.get("symlinks_skipped")))
    field("special_files_skipped", _is_count(report.get("special_files_skipped")))
    field("summarized_areas", isinstance(report.get("summarized_areas"), list))
    field("unreadable", isinstance(report.get("unreadable"), list))
    field("sqlite", isinstance(report.get("sqlite"), list))

    if report.get("files_truncated") is True:
        add("file_list_truncated")
    for entry in report.get("unreadable") if isinstance(report.get("unreadable"), list) else []:
        add("unreadable", entry.get("path") if isinstance(entry, dict) else None)
    for record in report.get("sqlite") if isinstance(report.get("sqlite"), list) else []:
        _assess_sqlite(record, add)
    return result("partial" if issues else "complete")


def _assess_sqlite(record: Any, add: Any) -> None:
    if not isinstance(record, dict) or _text(record.get("path")) is None:
        add("field_malformed", field="sqlite record")
        return
    path, mode = record["path"], record.get("open_mode")
    if mode is None:
        add("sqlite_open_failed", path)
        return
    if mode not in ("ro", "immutable"):
        add("field_malformed", path, field="open_mode")
        return
    side_files = record.get("side_files")
    if not isinstance(side_files, list):
        add("field_malformed", path, field="side_files")
    elif mode == "immutable":
        if "-wal" in side_files:
            add("wal_not_read", path)
        if "-journal" in side_files:
            add("journal_not_applied", path)
    if "error" in record:
        add("sqlite_schema_failed", path)
    tables = record.get("tables")
    if isinstance(tables, dict):
        for table, count in tables.items():
            if not _is_count(count):
                add("sqlite_table_failed", path, table=table)
    elif "error" not in record:
        add("field_malformed", path, field="tables")
    if "chroma_error" in record:
        add("chroma_failed", path)
    chroma = record.get("chroma_collections")
    if chroma is not None:
        if not isinstance(chroma, list):
            add("field_malformed", path, field="chroma_collections")
            return
        for collection in chroma:
            if not isinstance(collection, dict) or not _is_count(collection.get("embeddings")):
                add("chroma_count_unavailable", path,
                    collection=collection.get("name") if isinstance(collection, dict) else None)


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only inventory of an app data folder.")
    parser.add_argument("--root", required=True, type=Path, help="folder to inventory")
    parser.add_argument("--hash-names-under", action="append", dest="hash_areas", metavar="AREA",
                        help="top-level folder whose file names are hashed (default: uploads)")
    parser.add_argument("--summarize", action="append", dest="summarize_areas", metavar="AREA",
                        help="top-level folder reported as totals only (default: cache)")
    parser.add_argument("--list-limit", type=_positive, default=DEFAULT_LIST_LIMIT, help="most files to list")
    args = parser.parse_args(argv)
    if not args.root.is_dir():
        print("store_probe: --root is not a folder", file=sys.stderr)
        return 2
    report = probe(
        args.root,
        tuple(args.hash_areas) if args.hash_areas else ("uploads",),
        tuple(args.summarize_areas) if args.summarize_areas else ("cache",),
        args.list_limit,
    )
    print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
