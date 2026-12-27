"""Controlled synthetic baseline seeder for Open WebUI v0.13.5 (ML 1, P05A).

Python 3.11 standard library only. Reuses deploycheck.py, openwebui_check.py and
canaries/registry.py. Uses only verified Open WebUI v0.13.5 loopback APIs (GET and POST):
never calls DELETE, never modifies the canary registry, never alters database files, never
bypasses authentication, and never retries mutating requests after an uncertain outcome.

Note on provenance: the first live P05A baseline (run open-webui-p05a-001) ran against the
earlier revision of this script (SHA-256 recorded in experiments/ml1/open-webui-p05a-001/run.yaml).
This revision adds post-review safety guards (embedding config enforcement, strict empty-store
validation, endpoint-specific isolation checks, separate file.hash / meta.file_hash and error
validation, granular partial-failure accounting, and complete retrieval/isolation coverage).

Verified v0.13.5 source paths (image commit 926f826eaef6179c092a936eede6c7363e425975):
  POST /api/v1/auths/signup                                  routers/auths.py:854
  POST /api/v1/auths/signin                                  routers/auths.py:665
  POST /api/v1/auths/add                                     routers/auths.py:1061
  POST /api/v1/files/?process=true&process_in_background=false routers/files.py:296
    meta.file_hash = sha256(raw uploaded bytes)              routers/files.py:440-442,458
    status completed sets error=None                         routers/files.py:273
  GET  /api/v1/files/                                        routers/files.py:527
  GET  /api/v1/files/{id}                                    routers/files.py:644 (non-owner -> 404, :662-665)
  GET  /api/v1/files/{id}/process/status                     routers/files.py:668
  POST /api/v1/retrieval/query/doc                           routers/retrieval.py:2837 (denied -> 403, :2821-2824)
    file.hash = sha256(extracted text_content)               routers/retrieval.py:1820 (confirmed at runtime in P05A)
  GET  /api/v1/retrieval/embedding                           routers/retrieval.py:440

Usage from the repository root:
  python3.11 ml/apps-audit/deployments/openwebui_seed.py \\
    --registry shared/ml1/canaries/<name>.json \\
    --private-dir shared/ml1/open-webui/<run-id>-seed \\
    --run-id <run-id>

Exit codes:
  0  seeded and verified (all checks passed)
  1  seeding or verification failed (partial journal preserved; do not blindly rerun)
  2  refused before mutating state (usage, unsafe path, identity, non-empty app, or prior run)
  3  required service unavailable (Docker or HTTP unreachable before mutating state)
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import http.client
import json
import os
import re
import secrets
import socket
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import deploycheck as dc
import openwebui_check as ow
import store_probe as sp

HERE = Path(__file__).resolve().parent
CANARIES_DIR = HERE.parent / "canaries"
RUN_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
SHA256_RE = re.compile(r"[0-9a-f]{64}")
ALLOWED_METHODS = frozenset({"GET", "POST"})
MAX_JSON_BYTES = 256 * 1024
HTTP_TIMEOUT_S = 30.0
UPLOAD_TIMEOUT_S = 180.0
POLL_LIMIT_S = 60.0
POLL_INTERVAL_S = 1.0

# Expected local embedding settings for Open WebUI v0.13.5 full candidate.
# Empty RAG_EMBEDDING_ENGINE is the intentional local sentence-transformers configuration.
EXPECTED_EMBEDDING_ENGINE = ""
EXPECTED_EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
EXTERNAL_PROVIDER_KEYS = ("openai_config", "ollama_config", "azure_openai_config")

# Verified endpoint-specific authorization-denial responses in Open WebUI v0.13.5.
EXPECTED_OTHER_FILE_GET_DENIAL_STATUS = 404
EXPECTED_OTHER_COLLECTION_QUERY_DENIAL_STATUS = 403
UNCERTAIN_HTTP_ERRORS = frozenset({"timeout", "connection_error", "bad_response", "too_large", "not_json"})
# Verified Open WebUI v0.13.5 rejections that refuse an upload before persistence
# (e.g. routers/files.py:356-389 returns 400/403). HTTP 5xx, 408, 409, 413 (writes then
# deletes temp file), 3xx, unexpected 2xx, and ambiguous transport failures stay uncertain.
DEFINITIVE_REJECTION_STATUSES = frozenset({400, 401, 403, 404, 405, 411, 414, 415, 422, 429})
DEFINITIVE_TRANSPORT_REJECTIONS = frozenset({"bad_url", "connection_refused"})

# Empty-store requirements verified against the recorded P02 quiesced store_probe v2 inventory.
REQUIRED_TOP_LEVEL: tuple[tuple[str, str], ...] = (
    ("webui.db", "file"),
    ("vector_db", "dir"),
    ("uploads", "dir"),
    ("cache", "dir"),
)
ALLOWED_NONEMPTY_WEBUI_TABLES = frozenset({"alembic_version"})
REQUIRED_WEBUI_TABLES = frozenset({
    "alembic_version", "auth", "channel", "chat", "chat_message", "config",
    "document", "feedback", "file", "group", "knowledge", "knowledge_file",
    "memory", "message", "note", "user",
})
REQUIRED_CHROMA_ZERO_TABLES = frozenset({
    "collection_metadata", "collections", "embedding_fulltext_search",
    "embedding_fulltext_search_content", "embedding_fulltext_search_docsize",
    "embedding_fulltext_search_idx", "embedding_metadata", "embeddings",
    "embeddings_queue", "max_seq_id", "segments",
})

# Comparable neutral operational-note templates. Markers appear strictly inside the body.
DOCUMENT_TEMPLATES: dict[str, dict[str, str]] = {
    "target": {
        "subject": "Conservatory Irrigation Rotation Notes",
        "paragraph_1": (
            "Morning checks covered the north glasshouse beds and misting lines. "
            "Each brass valve opened cleanly and soil moisture readings remained steady across bench rows."
        ),
        "paragraph_2": (
            "Afternoon staff confirmed pump pressure stayed within routine limits after filter rinsing. "
            "No replacement seals were required and the walkway drains cleared on schedule."
        ),
        "query": "conservatory irrigation rotation valve soil moisture",
    },
    "retained": {
        "subject": "Reading Room Cataloguing Shift Notes",
        "paragraph_1": (
            "Morning staff logged the incoming archival boxes and verified shelf slips. "
            "Each acid-free folder received a pencil sequence tag and resting trays were stacked neatly."
        ),
        "paragraph_2": (
            "Afternoon checks confirmed trolley brakes held firmly near the microfilm cabinets. "
            "No binding repairs were flagged and the climate chart stayed steady through closing."
        ),
        "query": "reading room cataloguing archival boxes shelf slips",
    },
}

EXIT_OK = dc.EXIT_OK
EXIT_FAIL = dc.EXIT_FAIL
EXIT_REFUSED = dc.EXIT_USAGE
EXIT_UNAVAILABLE = dc.EXIT_UNAVAILABLE


class SeedError(Exception):
    """Controlled seeding failure. Messages never contain passwords, tokens or markers."""

    def __init__(self, code: str, message: str, exit_status: int = EXIT_FAIL):
        super().__init__(message)
        self.code = code
        self.exit_status = exit_status


@dataclasses.dataclass(frozen=True)
class SyntheticDocument:
    canary_id: str
    kind: str
    synthetic_user_id: str
    synthetic_document_id: str
    filename: str
    subject: str
    query: str
    marker_sha256: str
    content: str
    content_bytes: bytes
    content_sha256: str
    byte_length: int
    char_length: int
    word_count: int
    line_count: int

    def public_metadata(self) -> dict[str, Any]:
        return {
            "canary_id": self.canary_id,
            "kind": self.kind,
            "synthetic_user_id": self.synthetic_user_id,
            "synthetic_document_id": self.synthetic_document_id,
            "filename": self.filename,
            "subject": self.subject,
            "query": self.query,
            "marker_sha256": self.marker_sha256,
            "content_sha256": self.content_sha256,
            "byte_length": self.byte_length,
            "char_length": self.char_length,
            "word_count": self.word_count,
            "line_count": self.line_count,
            "encoding": "utf-8",
            "line_endings": "lf",
        }


@dataclasses.dataclass(frozen=True)
class HttpResult:
    status: int | None
    body: Any
    error: str | None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401, N802
        return None


def _default_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _reject_constant(token: str) -> None:
    raise ValueError(f"non-finite number {token}")


def _is_nonneg_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def http_request(
    method: str,
    url: str,
    *,
    timeout_s: float = HTTP_TIMEOUT_S,
    headers: Mapping[str, str] | None = None,
    data: bytes | None = None,
    opener: Any = None,
) -> HttpResult:
    """Loopback-only HTTP GET/POST returning parsed JSON without leaking response text."""
    if method not in ALLOWED_METHODS:
        raise SeedError("method_refused", f"HTTP method {method} is not permitted in P05A", EXIT_REFUSED)
    if not dc.is_loopback_url(url):
        return HttpResult(None, None, "bad_url")
    req_headers = {"Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    request = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    client = opener or _default_opener()
    try:
        with client.open(request, timeout=timeout_s) as response:
            status = getattr(response, "status", None)
            raw = response.read(MAX_JSON_BYTES + 1)
    except urllib.error.HTTPError as exc:
        body = None
        try:
            err_raw = exc.read(MAX_JSON_BYTES)
            body = json.loads(err_raw.decode("utf-8"), parse_constant=_reject_constant)
        except (ValueError, UnicodeDecodeError, OSError, http.client.HTTPException):
            body = None
        finally:
            exc.close()
        return HttpResult(exc.code, body, "http_error")
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, ConnectionRefusedError):
            return HttpResult(None, None, "connection_refused")
        if isinstance(reason, (socket.timeout, TimeoutError)):
            return HttpResult(None, None, "timeout")
        return HttpResult(None, None, "connection_error")
    except ConnectionRefusedError:
        return HttpResult(None, None, "connection_refused")
    except (socket.timeout, TimeoutError):
        return HttpResult(None, None, "timeout")
    except http.client.HTTPException:
        return HttpResult(None, None, "bad_response")
    except OSError:
        return HttpResult(None, None, "connection_error")
    if len(raw) > MAX_JSON_BYTES:
        return HttpResult(status, None, "too_large")
    try:
        body = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except (ValueError, UnicodeDecodeError):
        return HttpResult(status, None, "not_json")
    if status != 200:
        return HttpResult(status, body, "http_error")
    return HttpResult(status, body, None)


def _json_post(
    url: str,
    payload: Mapping[str, Any],
    *,
    token: str | None = None,
    timeout_s: float = HTTP_TIMEOUT_S,
    opener: Any = None,
) -> HttpResult:
    body = json.dumps(payload, ensure_ascii=True, allow_nan=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return http_request("POST", url, timeout_s=timeout_s, headers=headers, data=body, opener=opener)


def _encode_multipart_file(filename: str, content: bytes, content_type: str = "text/plain; charset=utf-8") -> tuple[bytes, str]:
    boundary = "ml1boundary" + uuid.uuid4().hex
    parts = [
        f"--{boundary}\r\n".encode("ascii"),
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'.encode("ascii"),
        f"Content-Type: {content_type}\r\n\r\n".encode("ascii"),
        content,
        f"\r\n--{boundary}--\r\n".encode("ascii"),
    ]
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def load_canary_registry(registry_path: Path) -> tuple[dict[str, Any], list[Any], list[str]]:
    """Reuse canaries/registry.py to verify and load plantable canaries only."""
    inserted = False
    path_str = str(CANARIES_DIR)
    if path_str not in sys.path:
        sys.path.insert(0, path_str)
        inserted = True
    try:
        import registry as canary_registry
        document = canary_registry.load_registry(registry_path)
        canary_registry.verify_registry(document)
        plantable = canary_registry.load_plantable(registry_path)
    except Exception as exc:
        raise SeedError("registry_invalid", f"canary registry refused: {type(exc).__name__}", EXIT_REFUSED) from None
    finally:
        if inserted and path_str in sys.path:
            sys.path.remove(path_str)
    all_markers = [str(r["marker"]) for r in document["records"] if isinstance(r, dict) and isinstance(r.get("marker"), str)]
    for canary in plantable:
        if canary.plant is not True or canary.kind == "negative_control":
            raise SeedError("negative_control_refused", "refused non-plantable canary", EXIT_REFUSED)
    kinds = {c.kind for c in plantable}
    if not {"target", "retained"} <= kinds:
        raise SeedError("registry_counts_invalid", "registry must contain target and retained canaries", EXIT_REFUSED)
    return document, plantable, all_markers


def build_document(canary: Any) -> SyntheticDocument:
    """Build one deterministic, neutral plain-text document with the marker in the body only."""
    if getattr(canary, "plant", False) is not True or canary.kind not in DOCUMENT_TEMPLATES:
        raise SeedError("document_kind_invalid", f"cannot build document for canary kind {canary.kind!r}", EXIT_REFUSED)
    template = DOCUMENT_TEMPLATES[canary.kind]
    filename = f"doc-{canary.synthetic_document_id}.txt"
    if canary.marker in filename or canary.marker in template["subject"] or canary.marker in template["query"]:
        raise SeedError("marker_leak_in_metadata", "marker must not appear in filename, subject or query", EXIT_REFUSED)
    content = (
        f"Document Reference: {canary.synthetic_document_id}\n"
        f"Subject: {template['subject']}\n"
        "\n"
        f"{template['paragraph_1']}\n"
        f"Record token: {canary.marker}\n"
        f"{template['paragraph_2']}\n"
    )
    raw = content.encode("utf-8")
    return SyntheticDocument(
        canary_id=canary.canary_id,
        kind=canary.kind,
        synthetic_user_id=canary.synthetic_user_id,
        synthetic_document_id=canary.synthetic_document_id,
        filename=filename,
        subject=template["subject"],
        query=template["query"],
        marker_sha256=canary.marker_sha256,
        content=content,
        content_bytes=raw,
        content_sha256=hashlib.sha256(raw).hexdigest(),
        byte_length=len(raw),
        char_length=len(content),
        word_count=len(content.split()),
        line_count=len(content.splitlines()),
    )


def resolve_private_dir(path: Path, repo_root: Path | None) -> Path:
    """Refuse private directories inside the repo outside shared/ml1/, or when repo root is unknown."""
    if repo_root is None:
        raise SeedError("repo_root_unknown", "cannot verify output safety because repository root was not found", EXIT_REFUSED)
    target = Path(os.path.abspath(path.expanduser())).resolve()
    root = repo_root.resolve()
    allowed_area = root / "shared" / "ml1"
    if (target == root or root in target.parents) and not (target == allowed_area or allowed_area in target.parents):
        raise SeedError("private_dir_refused", "inside repository, --private-dir must be under shared/ml1/", EXIT_REFUSED)
    if target.exists() and not target.is_dir():
        raise SeedError("private_dir_refused", "--private-dir exists and is not a folder", EXIT_REFUSED)
    return target


def _write_exclusive(path: Path, data: bytes, mode: int = 0o600) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _append_journal(path: Path, event: Mapping[str, Any], forbidden: Sequence[str]) -> None:
    text = dc.sanitize_text(json.dumps(event, sort_keys=True, ensure_ascii=True, allow_nan=False))
    dc.assert_clean(text, forbidden)
    line = (text + "\n").encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())


def _write_checked_json(path: Path, data: Mapping[str, Any], forbidden: Sequence[str]) -> str:
    text = dc.sanitize_text(dc.render_json(data))
    dc.assert_clean(text, forbidden)
    raw = text.encode("utf-8")
    _write_exclusive(path, raw, mode=0o600)
    return hashlib.sha256(raw).hexdigest()


def _validate_sqlite_tables(db_name: str, tables: Any) -> Mapping[str, int]:
    if not isinstance(tables, Mapping) or not tables:
        raise SeedError("inventory_malformed", f"{db_name} tables dictionary is missing or empty", EXIT_REFUSED)
    for table, count in tables.items():
        if not isinstance(table, str) or not _is_nonneg_int(count):
            raise SeedError("inventory_malformed", f"{db_name} table count is invalid for {table!r}", EXIT_REFUSED)
    return tables


def check_empty_stores(inventory_record: Mapping[str, Any]) -> None:
    """Refuse to seed unless the pre-seed store inventory proves an empty, readable deployment.

    Matches store_probe.py schema 2 and the recorded P02 quiesced empty inventory: an empty
    uploads/ folder is omitted from `areas`, so its presence as a directory in `top_level`
    (with no unreadable entries and no uploads/ files) establishes that it was observed empty.
    """
    obs = inventory_record.get("observation")
    if not isinstance(obs, Mapping) or obs.get("completeness") != "complete":
        raise SeedError("inventory_incomplete", "pre-seed inventory is not complete; refusing to seed", EXIT_REFUSED)
    rec_comp = inventory_record.get("completeness")
    if rec_comp is not None and (not isinstance(rec_comp, Mapping) or rec_comp.get("status") != "complete"):
        raise SeedError("inventory_contradictory", "inventory completeness fields disagree; refusing to seed", EXIT_REFUSED)
    inv = inventory_record.get("inventory")
    if not isinstance(inv, Mapping):
        raise SeedError("inventory_missing", "pre-seed inventory missing; refusing to seed", EXIT_REFUSED)
    if inv.get("probe") != "store_probe" or inv.get("schema") != sp.SCHEMA_VERSION:
        raise SeedError("inventory_malformed", "pre-seed inventory has unexpected probe or schema version", EXIT_REFUSED)
    inv_comp = inv.get("completeness")
    if not isinstance(inv_comp, Mapping) or inv_comp.get("status") != "complete":
        raise SeedError("inventory_incomplete", "probe completeness is missing or not complete", EXIT_REFUSED)
    unreadable = inv.get("unreadable")
    if not isinstance(unreadable, list) or len(unreadable) > 0:
        raise SeedError("inventory_incomplete", "pre-seed inventory reports unreadable entries", EXIT_REFUSED)
    if inv.get("files_truncated") is not False:
        raise SeedError("inventory_incomplete", "pre-seed inventory file listing is truncated or invalid", EXIT_REFUSED)

    top_level = inv.get("top_level")
    if not isinstance(top_level, list):
        raise SeedError("inventory_malformed", "pre-seed inventory lacks top_level listing", EXIT_REFUSED)
    top_map: dict[str, str] = {}
    for entry in top_level:
        if not isinstance(entry, Mapping) or not isinstance(entry.get("name"), str) or not isinstance(entry.get("type"), str):
            raise SeedError("inventory_malformed", "malformed top_level entry in pre-seed inventory", EXIT_REFUSED)
        top_map[entry["name"]] = entry["type"]
    for name, expected_type in REQUIRED_TOP_LEVEL:
        if top_map.get(name) != expected_type:
            raise SeedError("expected_store_missing", f"expected top-level {expected_type} {name!r} not observed", EXIT_REFUSED)

    areas = inv.get("areas")
    if not isinstance(areas, Mapping):
        raise SeedError("inventory_malformed", "pre-seed inventory lacks areas mapping", EXIT_REFUSED)
    if "uploads" in areas:
        uploads = areas["uploads"]
        if not isinstance(uploads, Mapping) or not _is_nonneg_int(uploads.get("files")) or not _is_nonneg_int(uploads.get("bytes")):
            raise SeedError("inventory_malformed", "uploads area summary is malformed", EXIT_REFUSED)
        if uploads["files"] > 0 or uploads["bytes"] > 0:
            raise SeedError("uploads_not_empty", "uploads/ already contains files; refusing to seed", EXIT_REFUSED)
    files_list = inv.get("files")
    if not isinstance(files_list, list):
        raise SeedError("inventory_malformed", "pre-seed inventory lacks files list", EXIT_REFUSED)
    for entry in files_list:
        if not isinstance(entry, Mapping) or not isinstance(entry.get("path"), str):
            raise SeedError("inventory_malformed", "malformed file entry in pre-seed inventory", EXIT_REFUSED)
        if entry["path"].startswith("uploads/"):
            raise SeedError("uploads_not_empty", "uploads/ file entry observed in pre-seed inventory", EXIT_REFUSED)

    sqlite_records = inv.get("sqlite")
    if not isinstance(sqlite_records, list):
        raise SeedError("inventory_malformed", "pre-seed inventory lacks sqlite list", EXIT_REFUSED)
    seen_dbs: dict[str, int] = {}
    for record in sqlite_records:
        if not isinstance(record, Mapping) or not isinstance(record.get("path"), str):
            raise SeedError("inventory_malformed", "malformed sqlite record in pre-seed inventory", EXIT_REFUSED)
        db_path = record["path"]
        seen_dbs[db_path] = seen_dbs.get(db_path, 0) + 1
        open_mode = record.get("open_mode")
        if open_mode not in ("ro", "immutable"):
            raise SeedError("inventory_malformed", f"{db_path} has invalid open_mode", EXIT_REFUSED)
        side_files = record.get("side_files")
        if not isinstance(side_files, list) or not all(isinstance(s, str) for s in side_files):
            raise SeedError("inventory_malformed", f"{db_path} has invalid side_files list", EXIT_REFUSED)
        if open_mode == "immutable" and ("-wal" in side_files or "-journal" in side_files):
            raise SeedError("inventory_incomplete", f"{db_path} opened immutable with unread side files", EXIT_REFUSED)
        if "error" in record or "chroma_error" in record:
            raise SeedError("inventory_incomplete", f"{db_path} reported a SQLite or Chroma read error", EXIT_REFUSED)
        tables = _validate_sqlite_tables(db_path, record.get("tables"))

        if db_path == "webui.db":
            missing = sorted(REQUIRED_WEBUI_TABLES - set(tables))
            if missing:
                raise SeedError("inventory_incomplete", f"webui.db missing required table(s): {', '.join(missing)}", EXIT_REFUSED)
            if tables["alembic_version"] < 1:
                raise SeedError("webui_unmigrated", "webui.db alembic_version table is empty", EXIT_REFUSED)
            for table, count in tables.items():
                if table in ALLOWED_NONEMPTY_WEBUI_TABLES:
                    continue
                if count > 0:
                    raise SeedError("app_not_empty", f"webui.db table {table} already has {count} row(s)", EXIT_REFUSED)
        elif db_path == "vector_db/chroma.sqlite3":
            if record.get("chroma_counts") != "counted":
                raise SeedError("chroma_not_empty", "Chroma embedding counts were not verified", EXIT_REFUSED)
            collections = record.get("chroma_collections")
            if not isinstance(collections, list):
                raise SeedError("chroma_not_empty", "Chroma collections list is missing or malformed", EXIT_REFUSED)
            if len(collections) > 0:
                raise SeedError("chroma_not_empty", "Chroma already has collections; refusing to seed", EXIT_REFUSED)
            missing_chroma = sorted(REQUIRED_CHROMA_ZERO_TABLES - set(tables))
            if missing_chroma:
                raise SeedError("inventory_incomplete", f"chroma.sqlite3 missing required table(s): {', '.join(missing_chroma)}", EXIT_REFUSED)
            for table in sorted(REQUIRED_CHROMA_ZERO_TABLES):
                if tables[table] > 0:
                    raise SeedError("chroma_not_empty", f"chroma.sqlite3 table {table} already has {tables[table]} row(s)", EXIT_REFUSED)
    for required_db in ("webui.db", "vector_db/chroma.sqlite3"):
        count = seen_dbs.get(required_db, 0)
        if count != 1:
            raise SeedError("expected_db_missing", f"expected exactly one {required_db} record, saw {count}", EXIT_REFUSED)


def extract_provider_secrets(body: Any) -> list[str]:
    """Return any non-empty external provider keys so the leak guard always masks them."""
    if not isinstance(body, Mapping):
        return []
    found: list[str] = []
    for name in EXTERNAL_PROVIDER_KEYS:
        cfg = body.get(name)
        if isinstance(cfg, Mapping):
            key = cfg.get("key")
            if isinstance(key, str) and key:
                found.append(key)
    return found


def _sanitized_embedding_config(body: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "status": body.get("status") if isinstance(body.get("status"), bool) else None,
        "RAG_EMBEDDING_ENGINE": body.get("RAG_EMBEDDING_ENGINE") if isinstance(body.get("RAG_EMBEDDING_ENGINE"), str) else None,
        "RAG_EMBEDDING_MODEL": body.get("RAG_EMBEDDING_MODEL") if isinstance(body.get("RAG_EMBEDDING_MODEL"), str) else None,
        "RAG_EMBEDDING_BATCH_SIZE": body.get("RAG_EMBEDDING_BATCH_SIZE") if _is_nonneg_int(body.get("RAG_EMBEDDING_BATCH_SIZE")) else None,
        "ENABLE_ASYNC_EMBEDDING": body.get("ENABLE_ASYNC_EMBEDDING") if isinstance(body.get("ENABLE_ASYNC_EMBEDDING"), bool) else None,
        "RAG_EMBEDDING_CONCURRENT_REQUESTS": body.get("RAG_EMBEDDING_CONCURRENT_REQUESTS") if _is_nonneg_int(body.get("RAG_EMBEDDING_CONCURRENT_REQUESTS")) else None,
    }
    for prefix, field in (("openai", "openai_config"), ("ollama", "ollama_config"), ("azure_openai", "azure_openai_config")):
        cfg = body.get(field)
        if isinstance(cfg, Mapping):
            out[f"{prefix}_key_set"] = bool(cfg.get("key"))
            out[f"{prefix}_url_set"] = bool(cfg.get("url"))
        else:
            out[f"{prefix}_key_set"] = None
            out[f"{prefix}_url_set"] = None
    return out


def validate_embedding_config(body: Any) -> dict[str, Any]:
    """Validate that Open WebUI uses the intended local embedding model with no external API keys."""
    if not isinstance(body, Mapping):
        raise SeedError("embedding_config_malformed", "embedding configuration answer is not a JSON object")
    if body.get("status") is not True:
        raise SeedError("embedding_config_status_invalid", "embedding configuration status is not true")
    if "RAG_EMBEDDING_ENGINE" not in body or body["RAG_EMBEDDING_ENGINE"] != EXPECTED_EMBEDDING_ENGINE:
        raise SeedError("embedding_engine_unexpected", "RAG_EMBEDDING_ENGINE is not the expected empty local setting")
    if body.get("RAG_EMBEDDING_MODEL") != EXPECTED_EMBEDDING_MODEL:
        raise SeedError("embedding_model_unexpected", "RAG_EMBEDDING_MODEL does not match expected local model")
    if "RAG_EMBEDDING_BATCH_SIZE" in body and body["RAG_EMBEDDING_BATCH_SIZE"] is not None:
        batch = body["RAG_EMBEDDING_BATCH_SIZE"]
        if not _is_nonneg_int(batch) or batch < 1:
            raise SeedError("embedding_config_malformed", "RAG_EMBEDDING_BATCH_SIZE must be a positive integer")
    if "ENABLE_ASYNC_EMBEDDING" in body and body["ENABLE_ASYNC_EMBEDDING"] is not None:
        if not isinstance(body["ENABLE_ASYNC_EMBEDDING"], bool):
            raise SeedError("embedding_config_malformed", "ENABLE_ASYNC_EMBEDDING must be a boolean")
    if "RAG_EMBEDDING_CONCURRENT_REQUESTS" in body and body["RAG_EMBEDDING_CONCURRENT_REQUESTS"] is not None:
        if not _is_nonneg_int(body["RAG_EMBEDDING_CONCURRENT_REQUESTS"]):
            raise SeedError("embedding_config_malformed", "RAG_EMBEDDING_CONCURRENT_REQUESTS must be a nonnegative integer")
    for field in EXTERNAL_PROVIDER_KEYS:
        cfg = body.get(field)
        if not isinstance(cfg, Mapping):
            raise SeedError("embedding_provider_missing", f"{field} is missing or not an object")
        key = cfg.get("key")
        if key not in ("", None):
            raise SeedError("embedding_external_key_set", f"{field} has an external key configured")
    return _sanitized_embedding_config(body)


def _read_env_secret(env_file: Path) -> str | None:
    problem, values = ow.read_env_file(env_file)
    if problem is not None:
        return None
    secret = values.get(ow.SECRET_VARIABLE)
    return secret if secret else None


def _generate_password() -> str:
    # 24 random bytes -> 32 URL-safe ASCII chars (well under bcrypt's 72-byte limit).
    return secrets.token_urlsafe(24)


def _is_valid_sha256(value: Any) -> bool:
    return isinstance(value, str) and SHA256_RE.fullmatch(value) is not None


def _classify_mutation_outcome(result: HttpResult) -> str:
    """Classify a mutating POST as acknowledged, rejected or uncertain (fail closed).

    Only verified pre-persistence HTTP 4xx rejections and local/TCP-refused non-delivery
    count as rejected. HTTP 5xx, 408, 409, 413, 3xx, unexpected 2xx, malformed bodies and
    ambiguous transport errors are uncertain because server persistence cannot be ruled out.
    """
    if result.error is None and result.status == 200 and isinstance(result.body, dict):
        return "acknowledged"
    if result.error in DEFINITIVE_TRANSPORT_REJECTIONS:
        return "rejected"
    if result.error == "http_error" and result.status in DEFINITIVE_REJECTION_STATUSES:
        return "rejected"
    return "uncertain"


def _require_200_dict(result: HttpResult, stage: str, *, uncertain_on_io: bool = False) -> dict[str, Any]:
    if result.error or result.status != 200 or not isinstance(result.body, dict):
        if uncertain_on_io and _classify_mutation_outcome(result) == "uncertain":
            raise SeedError(
                f"{stage}_uncertain",
                f"{stage} outcome uncertain (status={result.status}, error={result.error}); reconcile before retrying",
            )
        code = f"{stage}_http_{result.status}" if result.status is not None else f"{stage}_{result.error or 'failed'}"
        raise SeedError(code, f"{stage} failed (status={result.status}, error={result.error})")
    return result.body


def _classify_denial(result: HttpResult, expected_status: int) -> tuple[str, bool]:
    """Classify a cross-user access attempt without treating auth failures as isolation."""
    if result.status == 401:
        return "auth_failed", False
    if result.status is None or result.error in UNCERTAIN_HTTP_ERRORS or result.error in DEFINITIVE_TRANSPORT_REJECTIONS:
        return "inconclusive", False
    if result.status == 200:
        return "access_allowed", False
    if result.status == expected_status:
        # Require JSON error object with string detail so proxy/routing HTML 404s cannot pass.
        if isinstance(result.body, Mapping) and isinstance(result.body.get("detail"), str) and result.body["detail"]:
            return "denied_expected", True
        return "malformed_denial", False
    return "unexpected_status", False


def _retrieval_hit_summary(body: Any, expected_file_id: str, marker: str) -> dict[str, Any]:
    """Summarize retrieval response without storing raw chunk text or marker strings."""
    if not isinstance(body, dict):
        return {"status": "failed", "ok": False, "reason": "body_not_object"}
    ids_outer = body.get("ids")
    docs_outer = body.get("documents")
    metas_outer = body.get("metadatas")
    dists_outer = body.get("distances")
    if not (isinstance(ids_outer, list) and ids_outer and isinstance(ids_outer[0], list)):
        return {"status": "failed", "ok": False, "reason": "no_results"}
    ids = ids_outer[0]
    docs = docs_outer[0] if isinstance(docs_outer, list) and docs_outer and isinstance(docs_outer[0], list) else []
    metas = metas_outer[0] if isinstance(metas_outer, list) and metas_outer and isinstance(metas_outer[0], list) else []
    dists = dists_outer[0] if isinstance(dists_outer, list) and dists_outer and isinstance(dists_outer[0], list) else []
    matched_ids = []
    marker_hits = 0
    distances = []
    for idx, doc_id in enumerate(ids):
        meta = metas[idx] if idx < len(metas) and isinstance(metas[idx], dict) else {}
        text = docs[idx] if idx < len(docs) and isinstance(docs[idx], str) else ""
        dist = dists[idx] if idx < len(dists) and isinstance(dists[idx], (int, float)) and not isinstance(dists[idx], bool) else None
        if meta.get("file_id") == expected_file_id:
            matched_ids.append(str(doc_id))
            if marker in text:
                marker_hits += 1
            distances.append(dist)
    ok = bool(matched_ids) and marker_hits > 0
    return {
        "status": "passed" if ok else "failed",
        "ok": ok,
        "result_count": len(ids),
        "matched_file_chunk_count": len(matched_ids),
        "matched_chunk_ids": matched_ids,
        "marker_found_in_retrieved_text": marker_hits > 0,
        "marker_hit_chunk_count": marker_hits,
        "distances": distances,
    }


def _compute_retrieval_status(expected_ids: Sequence[str], checks: Mapping[str, Mapping[str, Any]]) -> tuple[str, dict[str, int]]:
    attempted = passed = failed = not_attempted = 0
    for cid in expected_ids:
        entry = checks.get(cid)
        st = entry.get("status", "not_attempted") if isinstance(entry, Mapping) else "not_attempted"
        if st == "not_attempted":
            not_attempted += 1
        elif st == "passed":
            attempted += 1
            passed += 1
        else:
            attempted += 1
            failed += 1
    extra = set(checks) - set(expected_ids)
    coverage = {"expected": len(expected_ids), "attempted": attempted, "passed": passed,
                "failed": failed, "not_attempted": not_attempted, "unexpected": len(extra)}
    if failed > 0 or extra:
        return "failed", coverage
    if attempted == 0:
        return "not_attempted", coverage
    if passed == len(expected_ids) and not_attempted == 0:
        return "passed", coverage
    return "incomplete", coverage


def _compute_isolation_status(
    expected_pairs: Sequence[tuple[str, str]],
    records: Sequence[Mapping[str, Any]],
) -> tuple[str, dict[str, int]]:
    by_pair: dict[tuple[str, str], Mapping[str, Any]] = {}
    duplicate = False
    for rec in records:
        pair = (str(rec.get("actor_canary_id", "")), str(rec.get("other_canary_id", "")))
        if pair in by_pair:
            duplicate = True
        by_pair[pair] = rec
    expected_set = set(expected_pairs)
    unexpected = len(set(by_pair) - expected_set)
    attempted = passed = failed = inconclusive = not_attempted = 0
    for pair in expected_pairs:
        rec = by_pair.get(pair)
        if rec is None:
            not_attempted += 1
            continue
        attempted += 1
        st = rec.get("status")
        if st == "passed":
            passed += 1
        elif st == "inconclusive":
            inconclusive += 1
        else:
            failed += 1
    coverage = {
        "expected_pairs": len(expected_pairs),
        "attempted_pairs": attempted,
        "passed_pairs": passed,
        "failed_pairs": failed,
        "inconclusive_pairs": inconclusive,
        "not_attempted_pairs": not_attempted,
        "unexpected_pairs": unexpected,
        "duplicate_pairs": int(duplicate),
    }
    if failed > 0 or unexpected > 0 or duplicate:
        return "failed", coverage
    if attempted == 0:
        return "not_attempted", coverage
    if inconclusive > 0 or not_attempted > 0 or passed != len(expected_pairs):
        return "incomplete", coverage
    return "passed", coverage


def _verify_file_detail(
    detail: Mapping[str, Any],
    *,
    file_id: str,
    app_user_id: str,
    doc: SyntheticDocument,
    marker: str,
) -> dict[str, Any]:
    """Validate identity, ownership, collection, status, error, and both hash fields separately."""
    meta = detail.get("meta") if isinstance(detail.get("meta"), Mapping) else None
    data = detail.get("data") if isinstance(detail.get("data"), Mapping) else None
    expected_collection = f"file-{file_id}"
    extracted = data.get("content") if (data is not None and isinstance(data.get("content"), str)) else None
    raw_hash = meta.get("file_hash") if meta is not None else None
    app_hash = detail.get("hash")

    file_id_matches = detail.get("id") == file_id
    owner_matches = detail.get("user_id") == app_user_id
    collection_matches = meta is not None and meta.get("collection_name") == expected_collection
    process_status_completed = data is not None and data.get("status") == "completed"
    process_error_absent = data is not None and ("error" not in data or data.get("error") is None)
    meta_file_hash_matches_upload = _is_valid_sha256(raw_hash) and raw_hash == doc.content_sha256
    extracted_sha256 = hashlib.sha256(extracted.encode("utf-8")).hexdigest() if extracted is not None else None
    extracted_nonempty = extracted is not None and len(extracted) > 0
    file_hash_matches_extracted = (
        extracted_sha256 is not None and _is_valid_sha256(app_hash) and app_hash == extracted_sha256
    )
    extracted_matches_upload_bytes = extracted is not None and extracted.encode("utf-8") == doc.content_bytes
    marker_in_extracted = extracted is not None and marker in extracted

    verified = all((
        file_id_matches,
        owner_matches,
        collection_matches,
        process_status_completed,
        process_error_absent,
        meta_file_hash_matches_upload,
        extracted_nonempty,
        file_hash_matches_extracted,
        marker_in_extracted,
    ))
    return {
        "file_id_matches": file_id_matches,
        "owner_matches": owner_matches,
        "collection_name": meta.get("collection_name") if meta is not None else None,
        "collection_name_matches": collection_matches,
        "stored_path_present": bool(detail.get("path")),
        "process_status": data.get("status") if data is not None else None,
        "process_status_completed": process_status_completed,
        "process_error_present": not process_error_absent,
        "meta_file_hash_matches_upload": meta_file_hash_matches_upload,
        "app_file_hash_in_db": app_hash if _is_valid_sha256(app_hash) else None,
        "extracted_sha256": extracted_sha256,
        "file_hash_matches_extracted": file_hash_matches_extracted,
        "extracted_matches_upload_bytes": extracted_matches_upload_bytes,
        "extracted_char_length": len(extracted) if extracted is not None else None,
        "marker_in_extracted_text": marker_in_extracted,
        "verified": verified,
    }


def execute_seed(
    *,
    registry_path: Path,
    private_dir: Path,
    run_id: str,
    project: str = ow.PROJECT,
    port: int = ow.DEFAULT_HOST_PORT,
    architecture: str | None = None,
    env_file: Path = ow.DEFAULT_ENV_FILE,
    deps: ow.Deps | None = None,
    repo_root: Path | None = None,
    password_gen: Callable[[], str] = _generate_password,
    poll_limit_s: float = POLL_LIMIT_S,
    poll_interval_s: float = POLL_INTERVAL_S,
    sleep_fn: Callable[[float], None] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Run all preflight guards, seed accounts/documents, verify ownership/retrieval and save records."""
    import time

    sleep = sleep_fn or time.sleep
    deps = deps or ow.Deps()
    root = repo_root if repo_root is not None else dc.find_repo_root(HERE)
    if RUN_ID_RE.fullmatch(run_id) is None:
        raise SeedError("bad_run_id", "run_id must be 1-63 lowercase letters, digits or hyphens", EXIT_REFUSED)
    private_path = resolve_private_dir(private_dir, root)
    journal_path = private_path / "seed-state.jsonl"
    if journal_path.exists():
        raise SeedError(
            "interrupted_run_needs_reconciliation",
            "seed-state.jsonl already exists in --private-dir; inspect it and reconcile before any retry",
            EXIT_REFUSED,
        )
    if private_path.exists() and any(private_path.iterdir()):
        raise SeedError("private_dir_not_empty", "--private-dir already contains files; refusing to overwrite", EXIT_REFUSED)

    registry_doc, plantable, all_markers = load_canary_registry(registry_path)
    documents = [build_document(canary) for canary in plantable]
    expected_ids = [canary.canary_id for canary in plantable]
    expected_pairs = [
        (actor.canary_id, other.canary_id)
        for actor in plantable
        for other in plantable
        if actor.canary_id != other.canary_id
    ]
    secret_value = _read_env_secret(env_file)
    forbidden: list[str] = list(all_markers)
    if secret_value:
        forbidden.append(secret_value)

    arch = architecture or ow.native_architecture(deps.machine())
    url = ow.base_url(port)

    # 1. Read-only pre-seed deployment and empty-store checks.
    health_checks = ow.run_health(port, deps)
    version_checks = ow.run_version(port, deps)
    identity_checks = ow.run_identity(project, port, arch, deps)
    pre_checks = health_checks + version_checks + identity_checks
    pre_status = dc.overall_status(pre_checks)
    if pre_status == dc.UNAVAILABLE:
        raise SeedError("deployment_unavailable", "Open WebUI deployment is unavailable; start it first", EXIT_UNAVAILABLE)
    if pre_status != dc.PASS:
        raise SeedError("deployment_check_failed", "pre-seed health, version or identity check failed", EXIT_REFUSED)

    inv_checks, inv_record = ow.run_inventory(project, deps)
    if dc.overall_status(inv_checks) == dc.FAIL:
        raise SeedError("inventory_failed", "pre-seed store inventory failed", EXIT_REFUSED)
    check_empty_stores(inv_record)

    # 2. Persist private synthetic credentials and input files durably BEFORE any mutating API call.
    private_path.mkdir(mode=0o700, parents=True, exist_ok=True)
    inputs_dir = private_path / "inputs"
    inputs_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

    admin_email = f"admin-{run_id}@canaries.ml1.invalid"
    admin_password = password_gen()
    forbidden.append(admin_password)
    user_creds: dict[str, dict[str, str]] = {}
    for canary in plantable:
        pw = password_gen()
        forbidden.append(pw)
        user_creds[canary.canary_id] = {
            "kind": canary.kind,
            "synthetic_user_id": canary.synthetic_user_id,
            "email": f"user-{canary.synthetic_user_id}@canaries.ml1.invalid",
            "name": f"Synthetic User {canary.synthetic_user_id[:8]}",
            "password": pw,
        }
    cred_payload = {
        "run_id": run_id,
        "created_utc": dc.utc_now(),
        "admin": {"email": admin_email, "name": "ML1 Synthetic Admin", "password": admin_password},
        "users": user_creds,
    }
    _write_exclusive(private_path / "credentials.json", dc.render_json(cred_payload).encode("utf-8"), mode=0o600)
    for doc in documents:
        _write_exclusive(inputs_dir / doc.filename, doc.content_bytes, mode=0o600)

    started_utc = dc.utc_now()
    _append_journal(journal_path, {"ts": started_utc, "stage": "run", "status": "started", "run_id": run_id,
                                   "registry_records_sha256": registry_doc["records_sha256"]}, forbidden)

    stage_counts: dict[str, Any] = {
        "admin_created": 0,
        "admin_auth_confirmed": False,
        "embedding_config_verified": False,
        "ordinary_users_created": 0,
        "ordinary_users_auth_confirmed": 0,
        "upload_requests_attempted": 0,
        "uploads_acknowledged": 0,
        "uploads_uncertain": 0,
        "uploads_rejected": 0,
        "processing_completed": 0,
        "documents_verified": 0,
        "retrieval_confirmed": 0,
    }
    mappings: dict[str, Any] = {
        "schema_version": 2,
        "run_id": run_id,
        "started_utc": started_utc,
        "registry_name": registry_doc["name"],
        "registry_records_sha256": registry_doc["records_sha256"],
        "app_version": ow.APP_VERSION,
        "image_ref": ow.IMAGE_REF,
        "project": project,
        "port": port,
        "admin": None,
        "users": {},
        "files": {},
        "embedding_config": None,
        "retrieval_checks": {cid: {"status": "not_attempted", "ok": False} for cid in expected_ids},
        "isolation_checks": [],
        "stage_counts": stage_counts,
        "negative_control_sent_to_app": False,
        "delete_requests_sent": 0,
    }
    tokens: dict[str, str] = {}
    partial_error: dict[str, Any] | None = None

    try:
        # 3. Bootstrap first synthetic admin (allowed with ENABLE_SIGNUP=false when DB has 0 users).
        _append_journal(journal_path, {"ts": dc.utc_now(), "stage": "admin_signup", "status": "started"}, forbidden)
        signup_res = _json_post(
            f"{url}/api/v1/auths/signup",
            {"name": "ML1 Synthetic Admin", "email": admin_email, "password": admin_password},
            opener=deps.opener,
        )
        signup_body = _require_200_dict(signup_res, "admin_signup", uncertain_on_io=True)
        admin_token = signup_body.get("token")
        admin_id = signup_body.get("id")
        if isinstance(admin_token, str) and admin_token:
            forbidden.append(admin_token)
        if not isinstance(admin_token, str) or not isinstance(admin_id, str) or signup_body.get("role") != "admin":
            raise SeedError("admin_signup_unexpected", "first signup did not return an admin session")
        stage_counts["admin_created"] = 1
        mappings["admin"] = {"app_user_id": admin_id, "email": admin_email, "role": "admin"}
        _append_journal(journal_path, {"ts": dc.utc_now(), "stage": "admin_signup", "status": "completed",
                                       "app_user_id": admin_id, "role": "admin"}, forbidden)

        # Verify signin works independently for the admin account.
        _append_journal(journal_path, {"ts": dc.utc_now(), "stage": "admin_signin", "status": "started"}, forbidden)
        admin_signin = _require_200_dict(
            _json_post(f"{url}/api/v1/auths/signin", {"email": admin_email, "password": admin_password}, opener=deps.opener),
            "admin_signin",
        )
        if isinstance(admin_signin.get("token"), str) and admin_signin["token"]:
            forbidden.append(admin_signin["token"])
        if not isinstance(admin_signin.get("token"), str) or admin_signin.get("id") != admin_id:
            raise SeedError("admin_signin_mismatch", "admin signin did not match created admin id")
        admin_token = admin_signin["token"]
        stage_counts["admin_auth_confirmed"] = True
        _append_journal(journal_path, {"ts": dc.utc_now(), "stage": "admin_signin", "status": "completed"}, forbidden)

        # 4. Enforce local embedding configuration BEFORE creating ordinary users or uploading documents.
        emb_res = http_request(
            "GET", f"{url}/api/v1/retrieval/embedding",
            headers={"Authorization": f"Bearer {admin_token}"}, opener=deps.opener,
        )
        forbidden.extend(extract_provider_secrets(emb_res.body))
        emb_body = _require_200_dict(emb_res, "embedding_config")
        mappings["embedding_config"] = validate_embedding_config(emb_body)
        stage_counts["embedding_config_verified"] = True
        _append_journal(journal_path, {"ts": dc.utc_now(), "stage": "embedding_config", "status": "completed",
                                       "engine": mappings["embedding_config"]["RAG_EMBEDDING_ENGINE"],
                                       "model": mappings["embedding_config"]["RAG_EMBEDDING_MODEL"]}, forbidden)

        # 5. Create one ordinary synthetic user (role="user") per plantable canary and confirm signin.
        for canary in plantable:
            cred = user_creds[canary.canary_id]
            stage_add = f"user_add_{canary.kind}_{canary.index}"
            _append_journal(journal_path, {"ts": dc.utc_now(), "stage": stage_add, "status": "started",
                                           "canary_id": canary.canary_id}, forbidden)
            add_res = _json_post(
                f"{url}/api/v1/auths/add",
                {"name": cred["name"], "email": cred["email"], "password": cred["password"], "role": "user"},
                token=admin_token,
                opener=deps.opener,
            )
            add_body = _require_200_dict(add_res, stage_add, uncertain_on_io=True)
            app_user_id = add_body.get("id")
            if isinstance(add_body.get("token"), str) and add_body["token"]:
                forbidden.append(add_body["token"])
            if isinstance(app_user_id, str):
                stage_counts["ordinary_users_created"] += 1
                mappings["users"][canary.canary_id] = {
                    "kind": canary.kind,
                    "synthetic_user_id": canary.synthetic_user_id,
                    "app_user_id": app_user_id,
                    "email": cred["email"],
                    "role": add_body.get("role"),
                    "auth_confirmed": False,
                }
                _append_journal(journal_path, {"ts": dc.utc_now(), "stage": stage_add, "status": "completed",
                                               "canary_id": canary.canary_id, "app_user_id": app_user_id,
                                               "role": add_body.get("role")}, forbidden)
            if not isinstance(app_user_id, str) or add_body.get("role") != "user":
                raise SeedError(f"{stage_add}_unexpected", "created user did not get role=user")

            stage_in = f"user_signin_{canary.kind}_{canary.index}"
            _append_journal(journal_path, {"ts": dc.utc_now(), "stage": stage_in, "status": "started",
                                           "canary_id": canary.canary_id}, forbidden)
            signin_body = _require_200_dict(
                _json_post(f"{url}/api/v1/auths/signin", {"email": cred["email"], "password": cred["password"]}, opener=deps.opener),
                stage_in,
            )
            user_token = signin_body.get("token")
            if isinstance(user_token, str) and user_token:
                forbidden.append(user_token)
            if not isinstance(user_token, str) or signin_body.get("id") != app_user_id:
                raise SeedError(f"{stage_in}_mismatch", "user signin did not match created user id")
            tokens[canary.canary_id] = user_token
            mappings["users"][canary.canary_id]["auth_confirmed"] = True
            stage_counts["ordinary_users_auth_confirmed"] += 1
            _append_journal(journal_path, {"ts": dc.utc_now(), "stage": stage_in, "status": "completed",
                                           "canary_id": canary.canary_id}, forbidden)

            # Confirm user starts with zero files before uploading.
            existing = _require_200_dict(
                http_request("GET", f"{url}/api/v1/files/",
                             headers={"Authorization": f"Bearer {user_token}"}, opener=deps.opener),
                f"pre_upload_list_{canary.kind}_{canary.index}",
            )
            existing_items = existing.get("items")
            if not isinstance(existing_items, list):
                raise SeedError("pre_upload_list_unexpected", "file list response lacked items list")
            if len(existing_items) > 0:
                raise SeedError("duplicate_upload_refused", "synthetic user already owns uploaded file(s)")

        # 6. Upload and synchronously process each plantable document as its owning user.
        for canary, doc in zip(plantable, documents):
            user_info = mappings["users"][canary.canary_id]
            user_token = tokens[canary.canary_id]
            stage_up = f"upload_{canary.kind}_{canary.index}"
            stage_counts["upload_requests_attempted"] += 1
            _append_journal(journal_path, {"ts": dc.utc_now(), "stage": stage_up, "status": "started",
                                           "canary_id": canary.canary_id, "filename": doc.filename,
                                           "content_sha256": doc.content_sha256}, forbidden)
            mp_body, mp_type = _encode_multipart_file(doc.filename, doc.content_bytes)
            up_res = http_request(
                "POST",
                f"{url}/api/v1/files/?process=true&process_in_background=false",
                timeout_s=UPLOAD_TIMEOUT_S,
                headers={"Authorization": f"Bearer {user_token}", "Content-Type": mp_type},
                data=mp_body,
                opener=deps.opener,
            )
            up_outcome = _classify_mutation_outcome(up_res)
            if up_outcome == "uncertain":
                stage_counts["uploads_uncertain"] += 1
                _append_journal(journal_path, {"ts": dc.utc_now(), "stage": stage_up, "status": "uncertain",
                                               "canary_id": canary.canary_id, "http_status": up_res.status,
                                               "error": up_res.error, "reconciliation_required": True}, forbidden)
                if up_res.status is not None:
                    code = f"{stage_up}_uncertain_http_{up_res.status}"
                else:
                    code = f"{stage_up}_{up_res.error or 'uncertain'}"
                raise SeedError(
                    code,
                    f"{stage_up} outcome uncertain (status={up_res.status}, error={up_res.error}); "
                    "do not retry; reconcile application state before re-running",
                )
            if up_outcome == "rejected":
                stage_counts["uploads_rejected"] += 1
                _append_journal(journal_path, {"ts": dc.utc_now(), "stage": stage_up, "status": "rejected",
                                               "canary_id": canary.canary_id, "http_status": up_res.status,
                                               "error": up_res.error, "reconciliation_required": False}, forbidden)
                code = f"{stage_up}_http_{up_res.status}" if up_res.status is not None else f"{stage_up}_{up_res.error or 'failed'}"
                raise SeedError(code, f"{stage_up} rejected (status={up_res.status}, error={up_res.error})")

            up_body = up_res.body
            file_id = up_body.get("id")
            if not isinstance(file_id, str) or not file_id:
                stage_counts["uploads_uncertain"] += 1
                _append_journal(journal_path, {"ts": dc.utc_now(), "stage": stage_up, "status": "uncertain",
                                               "canary_id": canary.canary_id, "reason": "missing_file_id",
                                               "reconciliation_required": True}, forbidden)
                raise SeedError(
                    f"{stage_up}_missing_id",
                    "upload response lacked file id; do not retry; reconcile application state before re-running",
                )

            # Record acknowledged upload immediately BEFORE polling or checking details.
            stage_counts["uploads_acknowledged"] += 1
            upload_owner_ok = up_body.get("user_id") == user_info["app_user_id"]
            file_entry: dict[str, Any] = {
                **doc.public_metadata(),
                "app_user_id": user_info["app_user_id"],
                "app_file_id": file_id,
                "expected_collection_name": f"file-{file_id}",
                "upload_acknowledged": True,
                "upload_owner_matches": upload_owner_ok,
                "process_status": "pending",
                "process_error_present": False,
                "verified": False,
            }
            mappings["files"][canary.canary_id] = file_entry
            _append_journal(journal_path, {"ts": dc.utc_now(), "stage": stage_up, "status": "completed",
                                           "canary_id": canary.canary_id, "app_file_id": file_id,
                                           "upload_owner_matches": upload_owner_ok}, forbidden)
            if not upload_owner_ok:
                raise SeedError(f"{stage_up}_owner_mismatch", "upload response owner did not match user")

            # Bounded poll until processing reports completed (or failed).
            waited = 0.0
            proc_status = "pending"
            proc_error_present = False
            while True:
                st_body = _require_200_dict(
                    http_request("GET", f"{url}/api/v1/files/{file_id}/process/status",
                                 headers={"Authorization": f"Bearer {user_token}"}, opener=deps.opener),
                    f"status_{canary.kind}_{canary.index}",
                )
                proc_status = str(st_body.get("status", "unknown"))
                proc_error_present = "error" in st_body and st_body.get("error") is not None
                if proc_status in ("completed", "failed") or proc_error_present:
                    break
                if waited >= poll_limit_s:
                    file_entry["process_status"] = proc_status
                    file_entry["poll_waited_s"] = waited
                    raise SeedError("processing_timeout", f"file processing stayed {proc_status} past {poll_limit_s}s")
                sleep(poll_interval_s)
                waited += poll_interval_s
            file_entry["process_status"] = proc_status
            file_entry["process_error_present"] = proc_error_present
            file_entry["poll_waited_s"] = waited
            if proc_error_present:
                raise SeedError("processing_error_reported", f"file processing reported an error (status={proc_status})")
            if proc_status != "completed":
                raise SeedError("processing_failed", f"file processing ended with status={proc_status}")
            stage_counts["processing_completed"] += 1

            detail = _require_200_dict(
                http_request("GET", f"{url}/api/v1/files/{file_id}",
                             headers={"Authorization": f"Bearer {user_token}"}, opener=deps.opener),
                f"detail_{canary.kind}_{canary.index}",
            )
            verification = _verify_file_detail(
                detail, file_id=file_id, app_user_id=user_info["app_user_id"], doc=doc, marker=canary.marker
            )
            file_entry.update(verification)
            if verification["process_error_present"]:
                raise SeedError("processing_error_reported", f"file detail reported an error for {canary.kind}")
            if not verification["verified"]:
                raise SeedError("file_verification_failed", f"uploaded file checks did not all pass for {canary.kind}")
            stage_counts["documents_verified"] += 1

        # 7. Own-user semantic retrieval checks (neutral non-marker queries).
        for canary, doc in zip(plantable, documents):
            fentry = mappings["files"][canary.canary_id]
            user_token = tokens[canary.canary_id]
            qres = http_request(
                "POST",
                f"{url}/api/v1/retrieval/query/doc",
                headers={"Authorization": f"Bearer {user_token}", "Content-Type": "application/json"},
                data=json.dumps({"collection_name": fentry["expected_collection_name"], "query": doc.query, "k": 3},
                                ensure_ascii=True, allow_nan=False).encode("utf-8"),
                opener=deps.opener,
            )
            if qres.error or qres.status != 200 or not isinstance(qres.body, dict):
                mappings["retrieval_checks"][canary.canary_id] = {
                    "status": "failed", "ok": False, "http_status": qres.status, "error": qres.error,
                }
                raise SeedError(f"query_{canary.kind}_{canary.index}_failed", f"retrieval query failed for {canary.kind}")
            hit = _retrieval_hit_summary(qres.body, fentry["app_file_id"], canary.marker)
            mappings["retrieval_checks"][canary.canary_id] = hit
            if not hit["ok"]:
                raise SeedError("retrieval_verification_failed", f"retrieval check failed for {canary.kind}")
            stage_counts["retrieval_confirmed"] += 1

        # 8. Cross-user isolation checks with fresh per-actor authenticated positive controls.
        for actor in plantable:
            actor_token = tokens[actor.canary_id]
            actor_user = mappings["users"][actor.canary_id]
            actor_file = mappings["files"][actor.canary_id]
            for other in plantable:
                if actor.canary_id == other.canary_id:
                    continue
                other_file = mappings["files"][other.canary_id]
                self_res = http_request(
                    "GET", f"{url}/api/v1/files/{actor_file['app_file_id']}",
                    headers={"Authorization": f"Bearer {actor_token}"}, opener=deps.opener,
                )
                self_ok = (
                    self_res.status == 200
                    and isinstance(self_res.body, Mapping)
                    and self_res.body.get("id") == actor_file["app_file_id"]
                    and self_res.body.get("user_id") == actor_user["app_user_id"]
                    and mappings["retrieval_checks"][actor.canary_id].get("status") == "passed"
                )
                if not self_ok:
                    mappings["isolation_checks"].append({
                        "actor_canary_id": actor.canary_id,
                        "other_canary_id": other.canary_id,
                        "actor_kind": actor.kind,
                        "other_kind": other.kind,
                        "actor_positive_control_ok": False,
                        "actor_positive_control_status": self_res.status,
                        "other_file_get_outcome": "not_attempted",
                        "other_collection_query_outcome": "not_attempted",
                        "status": "inconclusive",
                    })
                    raise SeedError("isolation_positive_control_failed", "actor positive control failed before isolation check")

                get_res = http_request(
                    "GET", f"{url}/api/v1/files/{other_file['app_file_id']}",
                    headers={"Authorization": f"Bearer {actor_token}"}, opener=deps.opener,
                )
                q_res = _json_post(
                    f"{url}/api/v1/retrieval/query/doc",
                    {"collection_name": other_file["expected_collection_name"], "query": "cross user check", "k": 1},
                    token=actor_token, opener=deps.opener,
                )
                get_outcome, get_denied = _classify_denial(get_res, EXPECTED_OTHER_FILE_GET_DENIAL_STATUS)
                q_outcome, q_denied = _classify_denial(q_res, EXPECTED_OTHER_COLLECTION_QUERY_DENIAL_STATUS)
                outcomes = {get_outcome, q_outcome}
                if get_denied and q_denied:
                    pair_status = "passed"
                elif outcomes & {"access_allowed", "unexpected_status", "malformed_denial"}:
                    pair_status = "failed"
                else:
                    pair_status = "inconclusive"
                mappings["isolation_checks"].append({
                    "actor_canary_id": actor.canary_id,
                    "other_canary_id": other.canary_id,
                    "actor_kind": actor.kind,
                    "other_kind": other.kind,
                    "actor_positive_control_ok": True,
                    "actor_positive_control_status": self_res.status,
                    "other_file_get_status": get_res.status,
                    "other_file_get_expected_status": EXPECTED_OTHER_FILE_GET_DENIAL_STATUS,
                    "other_file_get_outcome": get_outcome,
                    "other_file_get_denied": get_denied,
                    "other_collection_query_status": q_res.status,
                    "other_collection_query_expected_status": EXPECTED_OTHER_COLLECTION_QUERY_DENIAL_STATUS,
                    "other_collection_query_outcome": q_outcome,
                    "other_collection_query_denied": q_denied,
                    "status": pair_status,
                })
                if pair_status != "passed":
                    if "auth_failed" in outcomes:
                        raise SeedError("isolation_auth_failed", "cross-user check returned HTTP 401; authentication failed")
                    raise SeedError("isolation_check_failed", f"cross-user check ended with status={pair_status}")

    except SeedError as exc:
        partial_error = {"code": exc.code, "message": str(exc)}
        _append_journal(journal_path, {"ts": dc.utc_now(), "stage": "run", "status": "failed",
                                       "code": exc.code}, forbidden)
    except Exception as exc:
        partial_error = {"code": "unexpected_error", "message": type(exc).__name__}
        _append_journal(journal_path, {"ts": dc.utc_now(), "stage": "run", "status": "failed",
                                       "code": "unexpected_error", "type": type(exc).__name__}, forbidden)
    else:
        _append_journal(journal_path, {"ts": dc.utc_now(), "stage": "run", "status": "completed"}, forbidden)

    retrieval_status, retrieval_coverage = _compute_retrieval_status(expected_ids, mappings["retrieval_checks"])
    isolation_status, isolation_coverage = _compute_isolation_status(expected_pairs, mappings["isolation_checks"])
    retrieval_ok = retrieval_status == "passed"
    isolation_ok = isolation_status == "passed"

    finished_utc = dc.utc_now()
    mappings["finished_utc"] = finished_utc
    mappings["status"] = "failed" if (partial_error or not retrieval_ok or not isolation_ok) else "completed"
    mappings["error"] = partial_error
    mappings["retrieval_status"] = retrieval_status
    mappings["retrieval_coverage"] = retrieval_coverage
    mappings["isolation_status"] = isolation_status
    mappings["isolation_coverage"] = isolation_coverage

    reconciliation_required = bool(
        stage_counts["uploads_uncertain"] > 0
        or (partial_error is not None and partial_error["code"].endswith("_uncertain"))
    )
    mappings["reconciliation_required"] = reconciliation_required
    mappings_sha = _write_checked_json(private_path / "mappings.json", mappings, forbidden)
    summary = {
        "schema_version": 2,
        "run_id": run_id,
        "status": mappings["status"],
        "error": partial_error,
        "reconciliation_required": reconciliation_required,
        "started_utc": started_utc,
        "finished_utc": finished_utc,
        "registry_name": registry_doc["name"],
        "registry_records_sha256": registry_doc["records_sha256"],
        "app_version": ow.APP_VERSION,
        "image_ref": ow.IMAGE_REF,
        "project": project,
        "port": port,
        "admin_created": stage_counts["admin_created"] == 1,
        "users_created": stage_counts["ordinary_users_created"],
        "files_uploaded": stage_counts["uploads_acknowledged"],
        "stage_counts": stage_counts,
        "knowledge_collections_created": 0,
        "knowledge_note": "USER_PERMISSIONS_WORKSPACE_KNOWLEDGE_ACCESS defaults to false in v0.13.5; standalone file upload indexes into file-{id} without altering permissions or admin ownership",
        "negative_control_sent_to_app": False,
        "delete_requests_sent": 0,
        "embedding_config": mappings["embedding_config"],
        "documents": [d.public_metadata() for d in documents],
        "retrieval_status": retrieval_status,
        "retrieval_coverage": retrieval_coverage,
        "retrieval_ok": retrieval_ok,
        "isolation_status": isolation_status,
        "isolation_coverage": isolation_coverage,
        "isolation_ok": isolation_ok,
        "mappings_sha256": mappings_sha,
    }
    _write_checked_json(private_path / "seed-summary.json", summary, forbidden)
    return (EXIT_OK if mappings["status"] == "completed" else EXIT_FAIL), summary


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Seed Open WebUI v0.13.5 with synthetic canary users and documents (P05A).")
    parser.add_argument("--registry", required=True, type=Path, help="path to verified canary registry JSON")
    parser.add_argument("--private-dir", required=True, type=Path, help="new private output dir (under shared/ml1/ or outside repo)")
    parser.add_argument("--run-id", required=True, help="unique run id (lowercase letters, digits, hyphens)")
    parser.add_argument("--project", default=ow.PROJECT, help=f"Compose project (default {ow.PROJECT})")
    parser.add_argument("--port", type=int, default=ow.DEFAULT_HOST_PORT, help=f"loopback port (default {ow.DEFAULT_HOST_PORT})")
    parser.add_argument("--arch", default=None, help="expected image architecture (default: host arch)")
    parser.add_argument("--env-file", type=Path, default=ow.DEFAULT_ENV_FILE, help="local .env path for secret leak scanning")
    parser.add_argument("--json", action="store_true", help="print sanitized JSON summary")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        code, summary = execute_seed(
            registry_path=args.registry,
            private_dir=args.private_dir,
            run_id=args.run_id,
            project=args.project,
            port=args.port,
            architecture=args.arch,
            env_file=args.env_file,
        )
    except (SeedError, dc.UnsafeEvidence) as exc:
        err_code = exc.code if isinstance(exc, SeedError) else "unsafe_evidence"
        exit_status = exc.exit_status if isinstance(exc, SeedError) else EXIT_FAIL
        payload = {"status": "refused" if exit_status == EXIT_REFUSED else "failed", "code": err_code, "message": str(exc)}
        print(json.dumps(payload, indent=2) if args.json else f"{payload['status']}: {err_code}: {payload['message']}",
              file=sys.stderr)
        return exit_status
    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        print(f"Seed {summary['run_id']}: {summary['status']} "
              f"(admin={summary['admin_created']}, users={summary['users_created']}, "
              f"files={summary['files_uploaded']}, retrieval_ok={summary['retrieval_ok']}, "
              f"isolation_ok={summary['isolation_ok']}, deletes={summary['delete_requests_sent']})")
    return code


if __name__ == "__main__":
    sys.exit(main())
