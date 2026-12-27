"""Offline regression tests for openwebui_seed.py (Python stdlib only; no Docker or network)."""
from __future__ import annotations

import copy
import hashlib
import http.client
import io
import json
import re
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from typing import Any

import deploycheck as dc
import openwebui_check as ow
import openwebui_seed as seed
import store_probe as sp
import synthetic_fixtures as fx


def _make_registry(root: Path, name: str = "test-reg", seed_value: int = 424242) -> tuple[Path, dict[str, Any]]:
    canaries_dir = str(seed.CANARIES_DIR)
    added = False
    if canaries_dir not in sys.path:
        sys.path.insert(0, canaries_dir)
        added = True
    try:
        import registry as canary_registry
        path = canary_registry.create_registry(root, name, seed_value, targets=1, retained=1, negative_controls=1)
        doc = canary_registry.load_registry(path)
    finally:
        if added and canaries_dir in sys.path:
            sys.path.remove(canaries_dir)
    return path, doc


def _empty_inventory() -> dict[str, Any]:
    """Synthetic empty inventory matching store_probe schema 2 and the real P02 layout."""
    tables_webui = {
        "alembic_version": 1,
        "auth": 0,
        "channel": 0,
        "chat": 0,
        "chat_message": 0,
        "config": 0,
        "document": 0,
        "feedback": 0,
        "file": 0,
        "group": 0,
        "knowledge": 0,
        "knowledge_file": 0,
        "memory": 0,
        "message": 0,
        "note": 0,
        "user": 0,
    }
    tables_chroma = {
        "acquire_write": 1,
        "collection_metadata": 0,
        "collections": 0,
        "databases": 1,
        "embedding_fulltext_search": 0,
        "embedding_fulltext_search_config": 1,
        "embedding_fulltext_search_content": 0,
        "embedding_fulltext_search_data": 2,
        "embedding_fulltext_search_docsize": 0,
        "embedding_fulltext_search_idx": 0,
        "embedding_metadata": 0,
        "embedding_metadata_array": 0,
        "embeddings": 0,
        "embeddings_queue": 0,
        "embeddings_queue_config": 1,
        "maintenance_log": 0,
        "max_seq_id": 0,
        "migrations": 18,
        "segment_metadata": 0,
        "segments": 0,
        "tenants": 1,
    }
    return {
        "probe": "store_probe",
        "schema": sp.SCHEMA_VERSION,
        "totals": {"files": 4, "bytes": 1000},
        "top_level": [
            {"name": "cache", "type": "dir"},
            {"name": "uploads", "type": "dir"},
            {"name": "vector_db", "type": "dir"},
            {"name": "webui.db", "type": "file"},
        ],
        # Matches real P02: empty uploads/ directory is omitted from `areas`.
        "areas": {
            "cache": {"files": 83, "bytes": 277045771, "latest_mtime_utc": "2026-11-25T09:40:07Z"},
            "webui.db": {"files": 1, "bytes": 500, "latest_mtime_utc": "2026-12-27T08:00:00Z"},
            "vector_db": {"files": 1, "bytes": 500, "latest_mtime_utc": "2026-12-27T08:00:00Z"},
        },
        "files": [
            {"path": "webui.db", "bytes": 500, "mtime_utc": "2026-12-27T08:00:00Z"},
            {"path": "vector_db/chroma.sqlite3", "bytes": 500, "mtime_utc": "2026-12-27T08:00:00Z"},
        ],
        "files_truncated": False,
        "sqlite": [
            {"path": "webui.db", "journal": "wal", "side_files": ["-shm", "-wal"],
             "open_mode": "ro", "tables": tables_webui},
            {"path": "vector_db/chroma.sqlite3", "journal": "rollback", "side_files": [],
             "open_mode": "ro", "tables": tables_chroma, "chroma_collections": [], "chroma_counts": "counted"},
        ],
        "symlinks_skipped": 0,
        "special_files_skipped": 0,
        "unreadable": [],
        "hashed_areas": ["uploads"],
        "summarized_areas": ["cache"],
        "completeness": {
            "status": "complete",
            "issue_counts": {},
            "issues": [],
            "issues_truncated": False,
            "not_itemized_areas": ["cache"],
        },
    }


def _inventory_record(inv: dict[str, Any] | None = None) -> dict[str, Any]:
    data = inv if inv is not None else _empty_inventory()
    comp = data.get("completeness") or {"status": "complete"}
    return {"observation": {"completeness": comp.get("status", "complete")}, "completeness": comp, "inventory": data}


def _valid_embedding_config() -> dict[str, Any]:
    return {
        "status": True,
        "RAG_EMBEDDING_ENGINE": "",
        "RAG_EMBEDDING_MODEL": "sentence-transformers/all-MiniLM-L6-v2",
        "RAG_EMBEDDING_BATCH_SIZE": 1,
        "ENABLE_ASYNC_EMBEDDING": True,
        "RAG_EMBEDDING_CONCURRENT_REQUESTS": 0,
        "openai_config": {"url": "https://api.openai.com/v1", "key": ""},
        "ollama_config": {"url": "http://host.docker.internal:11434", "key": ""},
        "azure_openai_config": {"url": "", "key": "", "version": ""},
    }


def _fake_docker_runner(inventory: dict[str, Any] | None = None, *, status: str = "running") -> dc.Runner:
    container = fx.container(status=status)
    image = fx.image()
    volume = fx.volume()
    inv = inventory if inventory is not None else _empty_inventory()

    def run(argv: list[str], timeout_s: float, stdin_text: str | None = None) -> dc.CommandResult:
        if argv[:2] == ["docker", "ps"]:
            return dc.CommandResult(0, container["Id"] + "\n", "")
        if argv[:2] == ["docker", "inspect"]:
            target = argv[-1]
            if target == container["Id"]:
                return dc.CommandResult(0, json.dumps([container]), "")
            if target == image["Id"]:
                return dc.CommandResult(0, json.dumps([image]), "")
            if target == volume["Name"]:
                return dc.CommandResult(0, json.dumps([volume]), "")
        if argv[:2] == ["docker", "run"]:
            return dc.CommandResult(0, json.dumps(inv), "")
        return dc.CommandResult(1, "", "unexpected command")

    return run


class _FakeResponse:
    def __init__(self, status: int, body: dict[str, Any]):
        self.status = status
        self._raw = json.dumps(body).encode("utf-8")

    def read(self, n: int = -1) -> bytes:
        return self._raw if n < 0 else self._raw[:n]

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *args: object) -> bool:
        return False


class _FakeOpenWebUI:
    def __init__(
        self,
        *,
        fail_upload_status: str | None = None,
        status_endpoint_error: Any = None,
        detail_error: Any = None,
        corrupt_file_hash: bool = False,
        corrupt_meta_file_hash: bool = False,
        corrupt_detail_id: bool = False,
        leak_other_file: bool = False,
        cross_user_status: int | None = None,
        cross_user_raw_html: bool = False,
        self_get_status_on_isolation: int | None = None,
        preexisting_file_for_user: bool = False,
        timeout_on_upload: bool = False,
        store_then_500: bool = False,
        upload_exception: BaseException | None = None,
        upload_response: tuple[int, bytes] | None = None,
        reject_upload_http: int | None = None,
        fail_second_query: bool = False,
        embedding_config: dict[str, Any] | None = None,
    ):
        self.fail_upload_status = fail_upload_status
        self.status_endpoint_error = status_endpoint_error
        self.detail_error = detail_error
        self.corrupt_file_hash = corrupt_file_hash
        self.corrupt_meta_file_hash = corrupt_meta_file_hash
        self.corrupt_detail_id = corrupt_detail_id
        self.leak_other_file = leak_other_file
        self.cross_user_status = cross_user_status
        self.cross_user_raw_html = cross_user_raw_html
        self.self_get_status_on_isolation = self_get_status_on_isolation
        self.preexisting_file_for_user = preexisting_file_for_user
        self.timeout_on_upload = timeout_on_upload
        self.store_then_500 = store_then_500
        self.upload_exception = upload_exception
        self.upload_response = upload_response
        self.reject_upload_http = reject_upload_http
        self.fail_second_query = fail_second_query
        self.embedding_config = copy.deepcopy(embedding_config) if embedding_config is not None else _valid_embedding_config()
        self.requests: list[tuple[str, str]] = []
        self.users_by_email: dict[str, dict[str, Any]] = {}
        self.tokens: dict[str, dict[str, Any]] = {}
        self.files: dict[str, dict[str, Any]] = {}
        self._counter = 0
        self._own_queries = 0
        self._file_gets: dict[str, int] = {}

    def _next_id(self, prefix: str) -> str:
        self._counter += 1
        return f"{prefix}-{self._counter}"

    def _http_error(self, req: Any, code: int, body: dict[str, Any] | bytes) -> urllib.error.HTTPError:
        raw = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        return urllib.error.HTTPError(req.full_url, code, "error", {}, io.BytesIO(raw))

    def _user_from_header(self, req: Any) -> dict[str, Any] | None:
        auth = req.headers.get("Authorization") or req.headers.get("authorization") or ""
        if auth.startswith("Bearer "):
            return self.tokens.get(auth.split(" ", 1)[1])
        return None

    def open(self, req: Any, timeout: float = 30.0) -> _FakeResponse:
        method = req.get_method()
        url = req.full_url
        self.requests.append((method, url))
        if method == "DELETE":
            raise AssertionError("DELETE must never be called in P05A")
        if url.endswith(("/health", "/health/db", "/ready")):
            return _FakeResponse(200, {"status": True})
        if url.endswith("/api/version"):
            return _FakeResponse(200, {"version": ow.APP_VERSION})
        if url.endswith("/api/v1/auths/signup"):
            payload = json.loads(req.data.decode("utf-8"))
            uid = self._next_id("admin")
            tok = f"tok-{uid}-secretvalue1234567890"
            user = {"id": uid, "email": payload["email"], "role": "admin", "password": payload["password"]}
            self.users_by_email[payload["email"]] = user
            self.tokens[tok] = user
            return _FakeResponse(200, {"id": uid, "email": payload["email"], "role": "admin", "token": tok})
        if url.endswith("/api/v1/auths/add"):
            actor = self._user_from_header(req)
            if not actor or actor["role"] != "admin":
                raise self._http_error(req, 403, {"detail": "forbidden"})
            payload = json.loads(req.data.decode("utf-8"))
            uid = self._next_id("user")
            tok = f"tok-{uid}-addsecret1234567890"
            user = {"id": uid, "email": payload["email"], "role": payload["role"], "password": payload["password"]}
            self.users_by_email[payload["email"]] = user
            self.tokens[tok] = user
            return _FakeResponse(200, {"id": uid, "email": payload["email"], "role": payload["role"], "token": tok})
        if url.endswith("/api/v1/auths/signin"):
            payload = json.loads(req.data.decode("utf-8"))
            user = self.users_by_email.get(payload["email"])
            if not user or user["password"] != payload["password"]:
                raise self._http_error(req, 401, {"detail": "invalid"})
            tok = f"tok-{user['id']}-signinsecret1234567890"
            self.tokens[tok] = user
            return _FakeResponse(200, {"id": user["id"], "email": user["email"], "role": user["role"], "token": tok})
        if url.endswith("/api/v1/retrieval/embedding"):
            return _FakeResponse(200, self.embedding_config)
        if url.endswith("/api/v1/files/"):
            actor = self._user_from_header(req)
            assert actor is not None
            return _FakeResponse(200, {"items": [{"id": "old"}] if self.preexisting_file_for_user else [], "total": 0})
        if "/api/v1/files/?process=true&process_in_background=false" in url:
            if self.timeout_on_upload:
                raise TimeoutError("simulated timeout")
            if self.upload_exception is not None:
                raise self.upload_exception
            if self.reject_upload_http is not None:
                raise self._http_error(req, self.reject_upload_http, {"detail": "rejected"})
            if self.upload_response is not None:
                code, raw_body = self.upload_response
                if code >= 300:
                    raise self._http_error(req, code, raw_body)
                return _FakeResponse(code, json.loads(raw_body.decode("utf-8")))
            actor = self._user_from_header(req)
            assert actor is not None
            content = req.data.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n--", 1)[0]
            fid = self._next_id("file")
            text = content.decode("utf-8")
            status = self.fail_upload_status or "completed"
            err_val = "boom" if status == "failed" else self.detail_error
            file_hash = "0" * 64 if self.corrupt_file_hash else hashlib.sha256(text.encode("utf-8")).hexdigest()
            meta_hash = "f" * 64 if self.corrupt_meta_file_hash else hashlib.sha256(content).hexdigest()
            record = {
                "id": "wrong-id" if self.corrupt_detail_id else fid,
                "user_id": actor["id"],
                "path": f"/app/backend/data/uploads/{fid}_doc.txt",
                "hash": file_hash,
                "meta": {"file_hash": meta_hash, "collection_name": f"file-{fid}"},
                "data": {"status": status, "error": err_val, "content": text},
            }
            self.files[fid] = record
            if self.store_then_500:
                raise self._http_error(req, 500, {"detail": "server error after persistence"})
            return _FakeResponse(200, {"id": fid, "user_id": actor["id"], "data": {"status": status}})
        if "/process/status" in url:
            fid = url.split("/api/v1/files/", 1)[1].split("/process/status", 1)[0]
            payload: dict[str, Any] = {"status": self.files[fid]["data"]["status"]}
            if self.status_endpoint_error is not None:
                payload["error"] = self.status_endpoint_error
            return _FakeResponse(200, payload)
        if "/api/v1/files/" in url:
            actor = self._user_from_header(req)
            fid = url.split("/api/v1/files/", 1)[1]
            rec = self.files.get(fid)
            if rec and rec["user_id"] == actor["id"]:
                self._file_gets[fid] = self._file_gets.get(fid, 0) + 1
                if self.self_get_status_on_isolation is not None and self._file_gets[fid] >= 2:
                    raise self._http_error(req, self.self_get_status_on_isolation, {"detail": "unauthorized"})
                return _FakeResponse(200, rec)
            if self.leak_other_file and rec:
                return _FakeResponse(200, rec)
            status = self.cross_user_status if self.cross_user_status is not None else 404
            if self.cross_user_raw_html:
                raise self._http_error(req, status, b"<html>404 Not Found</html>")
            raise self._http_error(req, status, {"detail": "not found"})
        if url.endswith("/api/v1/retrieval/query/doc"):
            actor = self._user_from_header(req)
            payload = json.loads(req.data.decode("utf-8"))
            fid = payload["collection_name"].removeprefix("file-")
            rec = self.files.get(fid)
            if rec and rec["user_id"] == actor["id"]:
                self._own_queries += 1
                if self.fail_second_query and self._own_queries == 2:
                    raise self._http_error(req, 500, {"detail": "query failed"})
                return _FakeResponse(200, {
                    "ids": [[f"chunk-{fid}-0"]],
                    "documents": [[rec["data"]["content"]]],
                    "metadatas": [[{"file_id": fid}]],
                    "distances": [[0.42]],
                })
            if self.leak_other_file and rec:
                return _FakeResponse(200, {
                    "ids": [[f"chunk-{fid}-0"]],
                    "documents": [[rec["data"]["content"]]],
                    "metadatas": [[{"file_id": fid}]],
                    "distances": [[0.42]],
                })
            status = self.cross_user_status if self.cross_user_status is not None else 403
            if self.cross_user_raw_html:
                raise self._http_error(req, status, b"<html>403 Forbidden</html>")
            raise self._http_error(req, status, {"detail": "forbidden"})
        raise AssertionError(f"unexpected URL {method} {url}")


class OpenWebUISeedTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.reg_path, self.reg_doc = _make_registry(self.root / "canaries")
        self.fake_repo = self.root / "repo"
        (self.fake_repo / "shared" / "ml1").mkdir(parents=True)
        self.env_file = self.root / ".env"
        self.env_file.write_text("WEBUI_SECRET_KEY=envsecretkeyvalue12345678901234567890\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _deps(self, app: _FakeOpenWebUI, inventory: dict[str, Any] | None = None) -> ow.Deps:
        return ow.Deps(run=_fake_docker_runner(inventory), opener=app, machine=lambda: "arm64")

    def _run(self, app: _FakeOpenWebUI, name: str, inventory: dict[str, Any] | None = None) -> tuple[int, dict[str, Any], Path]:
        private_dir = self.fake_repo / "shared" / "ml1" / name
        code, summary = seed.execute_seed(
            registry_path=self.reg_path,
            private_dir=private_dir,
            run_id=name,
            env_file=self.env_file,
            deps=self._deps(app, inventory),
            repo_root=self.fake_repo,
        )
        return code, summary, private_dir

    # --- Existing core & happy path ---

    def test_documents_are_deterministic_neutral_and_hide_markers_from_metadata(self):
        _, plantable, _ = seed.load_canary_registry(self.reg_path)
        docs = [seed.build_document(c) for c in plantable]
        self.assertEqual([d.kind for d in docs], ["target", "retained"])
        for canary, doc in zip(plantable, docs):
            self.assertIn(canary.marker, doc.content)
            self.assertNotIn(canary.marker, doc.filename)
            self.assertNotIn(canary.marker, doc.subject)
            self.assertNotIn(canary.marker, doc.query)
            self.assertNotIn(canary.kind, doc.filename)
            self.assertEqual(doc.content_bytes, seed.build_document(canary).content_bytes)
            self.assertNotIn("\r", doc.content)
            self.assertLess(doc.char_length, 1024)
        self.assertNotEqual(docs[0].subject, docs[1].subject)
        self.assertLess(abs(docs[0].byte_length - docs[1].byte_length), 120)

    def test_happy_path_seeds_verifies_and_writes_no_secrets_or_markers(self):
        app = _FakeOpenWebUI()
        code, summary, private_dir = self._run(app, "open-webui-p05a-test")
        self.assertEqual(code, seed.EXIT_OK)
        self.assertEqual(summary["schema_version"], 2)
        self.assertEqual(summary["status"], "completed")
        self.assertTrue(summary["admin_created"])
        self.assertEqual(summary["users_created"], 2)
        self.assertEqual(summary["files_uploaded"], 2)
        self.assertEqual(summary["stage_counts"]["upload_requests_attempted"], 2)
        self.assertEqual(summary["stage_counts"]["uploads_acknowledged"], 2)
        self.assertEqual(summary["stage_counts"]["processing_completed"], 2)
        self.assertEqual(summary["stage_counts"]["documents_verified"], 2)
        self.assertEqual(summary["stage_counts"]["retrieval_confirmed"], 2)
        self.assertTrue(summary["stage_counts"]["embedding_config_verified"])
        self.assertEqual(summary["knowledge_collections_created"], 0)
        self.assertEqual(summary["delete_requests_sent"], 0)
        self.assertFalse(summary["negative_control_sent_to_app"])
        self.assertEqual(summary["retrieval_status"], "passed")
        self.assertTrue(summary["retrieval_ok"])
        self.assertEqual(summary["isolation_status"], "passed")
        self.assertTrue(summary["isolation_ok"])
        self.assertFalse(summary["embedding_config"]["openai_key_set"])
        # Negative control and planted markers must never appear in summary, mappings or journal.
        markers = [r["marker"] for r in self.reg_doc["records"]]
        neg_marker = [r["marker"] for r in self.reg_doc["records"] if r["kind"] == "negative_control"][0]
        creds = json.loads((private_dir / "credentials.json").read_text(encoding="utf-8"))
        hidden = markers + [creds["admin"]["password"]] + [u["password"] for u in creds["users"].values()]
        hidden += ["envsecretkeyvalue12345678901234567890"]
        for fname in ("seed-summary.json", "mappings.json", "seed-state.jsonl"):
            text = (private_dir / fname).read_text(encoding="utf-8")
            for secret in hidden:
                self.assertNotIn(secret, text, f"{fname} leaked a hidden value")
        for _, url in app.requests:
            self.assertNotIn(neg_marker, url)
        self.assertEqual(sum(1 for m, _ in app.requests if m == "DELETE"), 0)

    # --- Finding 1: Embedding configuration guard ---

    def test_rejects_unexpected_embedding_engine_before_user_creation_or_upload(self):
        cfg = _valid_embedding_config()
        cfg["RAG_EMBEDDING_ENGINE"] = "openai"
        app = _FakeOpenWebUI(embedding_config=cfg)
        code, summary, _ = self._run(app, "emb-openai")
        self.assertEqual(code, seed.EXIT_FAIL)
        self.assertEqual(summary["error"]["code"], "embedding_engine_unexpected")
        self.assertEqual(summary["users_created"], 0)
        self.assertEqual(summary["files_uploaded"], 0)
        self.assertEqual(summary["stage_counts"]["upload_requests_attempted"], 0)
        self.assertFalse(any("/api/v1/auths/add" in u or "/api/v1/files/" in u for _, u in app.requests))

    def test_rejects_missing_engine_wrong_model_and_external_key_without_leaking_key(self):
        cases = [
            ("missing-engine", lambda c: c.pop("RAG_EMBEDDING_ENGINE"), "embedding_engine_unexpected"),
            ("none-engine", lambda c: c.__setitem__("RAG_EMBEDDING_ENGINE", None), "embedding_engine_unexpected"),
            ("wrong-model", lambda c: c.__setitem__("RAG_EMBEDDING_MODEL", "other/model"), "embedding_model_unexpected"),
            ("status-false", lambda c: c.__setitem__("status", False), "embedding_config_status_invalid"),
            ("missing-provider", lambda c: c.pop("ollama_config"), "embedding_provider_missing"),
            ("ext-key", lambda c: c["openai_config"].__setitem__("key", "sk-never-leak-this-value-1234"), "embedding_external_key_set"),
        ]
        for label, mutate, expected_code in cases:
            cfg = _valid_embedding_config()
            mutate(cfg)
            app = _FakeOpenWebUI(embedding_config=cfg)
            code, summary, private_dir = self._run(app, f"emb-{label}")
            self.assertEqual(code, seed.EXIT_FAIL, label)
            self.assertEqual(summary["error"]["code"], expected_code, label)
            self.assertEqual(summary["users_created"], 0, label)
            self.assertEqual(summary["files_uploaded"], 0, label)
            for fname in ("seed-summary.json", "mappings.json", "seed-state.jsonl"):
                self.assertNotIn("sk-never-leak-this-value-1234", (private_dir / fname).read_text(encoding="utf-8"))

    # --- Finding 2: Strict empty-store validation ---

    def test_rejects_empty_webui_tables_dict_and_missing_required_tables(self):
        inv = _empty_inventory()
        inv["sqlite"][0]["tables"] = {}
        with self.assertRaises(seed.SeedError) as ctx:
            seed.check_empty_stores(_inventory_record(inv))
        self.assertEqual(ctx.exception.code, "inventory_malformed")

        inv2 = _empty_inventory()
        del inv2["sqlite"][0]["tables"]["user"]
        with self.assertRaises(seed.SeedError) as ctx2:
            seed.check_empty_stores(_inventory_record(inv2))
        self.assertEqual(ctx2.exception.code, "inventory_incomplete")

    def test_rejects_bool_counts_unmigrated_db_contradictory_chroma_and_missing_uploads(self):
        inv_bool = _empty_inventory()
        inv_bool["sqlite"][0]["tables"]["user"] = False
        with self.assertRaises(seed.SeedError) as ctx:
            seed.check_empty_stores(_inventory_record(inv_bool))
        self.assertEqual(ctx.exception.code, "inventory_malformed")

        inv_unmig = _empty_inventory()
        inv_unmig["sqlite"][0]["tables"]["alembic_version"] = 0
        with self.assertRaises(seed.SeedError) as ctx:
            seed.check_empty_stores(_inventory_record(inv_unmig))
        self.assertEqual(ctx.exception.code, "webui_unmigrated")

        inv_chroma = _empty_inventory()
        inv_chroma["sqlite"][1]["tables"]["collections"] = 1  # contradicts chroma_collections=[]
        with self.assertRaises(seed.SeedError) as ctx:
            seed.check_empty_stores(_inventory_record(inv_chroma))
        self.assertEqual(ctx.exception.code, "chroma_not_empty")

        inv_no_uploads = _empty_inventory()
        inv_no_uploads["top_level"] = [e for e in inv_no_uploads["top_level"] if e["name"] != "uploads"]
        with self.assertRaises(seed.SeedError) as ctx:
            seed.check_empty_stores(_inventory_record(inv_no_uploads))
        self.assertEqual(ctx.exception.code, "expected_store_missing")

        inv_uploads_file = _empty_inventory()
        inv_uploads_file["files"].append({"path": "uploads/sha256:abcd.txt", "bytes": 10})
        with self.assertRaises(seed.SeedError) as ctx:
            seed.check_empty_stores(_inventory_record(inv_uploads_file))
        self.assertEqual(ctx.exception.code, "uploads_not_empty")

        inv_imm = _empty_inventory()
        inv_imm["sqlite"][0]["open_mode"] = "immutable"
        with self.assertRaises(seed.SeedError) as ctx:
            seed.check_empty_stores(_inventory_record(inv_imm))
        self.assertEqual(ctx.exception.code, "inventory_incomplete")

    def test_refuses_nonempty_existing_database_chroma_and_partial_inventory(self):
        inv_user = _empty_inventory()
        inv_user["sqlite"][0]["tables"]["user"] = 1
        app = _FakeOpenWebUI()
        with self.assertRaises(seed.SeedError) as ctx:
            self._run(app, "nonempty", inv_user)
        self.assertEqual(ctx.exception.code, "app_not_empty")
        self.assertFalse(any(m == "POST" for m, _ in app.requests))

        inv_chroma = _empty_inventory()
        inv_chroma["sqlite"][1]["chroma_collections"] = [{"name": "existing", "dimension": 384, "embeddings": 1}]
        with self.assertRaises(seed.SeedError) as ctx:
            self._run(app, "chroma-busy", inv_chroma)
        self.assertEqual(ctx.exception.code, "chroma_not_empty")

        inv_partial = _empty_inventory()
        inv_partial["unreadable"] = [{"path": "webui.db", "error": "PermissionError"}]
        inv_partial["completeness"] = sp.assess_completeness(inv_partial)
        with self.assertRaises(seed.SeedError) as ctx:
            self._run(app, "partial-inv", inv_partial)
        self.assertEqual(ctx.exception.code, "inventory_incomplete")

    def test_accepts_empty_inventory_with_uploads_omitted_from_areas(self):
        inv = _empty_inventory()
        self.assertNotIn("uploads", inv["areas"])
        seed.check_empty_stores(_inventory_record(inv))

    # --- Finding 3: Endpoint-specific isolation & 401 handling ---

    def test_http_401_on_cross_user_check_is_not_isolation(self):
        app = _FakeOpenWebUI(cross_user_status=401)
        code, summary, private_dir = self._run(app, "iso-401")
        self.assertEqual(code, seed.EXIT_FAIL)
        self.assertEqual(summary["error"]["code"], "isolation_auth_failed")
        self.assertFalse(summary["isolation_ok"])
        self.assertEqual(summary["isolation_status"], "incomplete")
        mappings = json.loads((private_dir / "mappings.json").read_text(encoding="utf-8"))
        self.assertEqual(mappings["isolation_checks"][0]["other_file_get_outcome"], "auth_failed")
        self.assertEqual(mappings["isolation_checks"][0]["other_collection_query_outcome"], "auth_failed")

    def test_unexpected_status_html_404_and_failed_positive_control_fail_isolation(self):
        app_500 = _FakeOpenWebUI(cross_user_status=500)
        code, summary, _ = self._run(app_500, "iso-500")
        self.assertEqual(code, seed.EXIT_FAIL)
        self.assertFalse(summary["isolation_ok"])
        self.assertEqual(summary["isolation_status"], "failed")

        app_html = _FakeOpenWebUI(cross_user_raw_html=True)
        code, summary, _ = self._run(app_html, "iso-html")
        self.assertEqual(code, seed.EXIT_FAIL)
        self.assertFalse(summary["isolation_ok"])
        self.assertEqual(summary["isolation_status"], "failed")

        app_pos = _FakeOpenWebUI(self_get_status_on_isolation=401)
        code, summary, _ = self._run(app_pos, "iso-pos-fail")
        self.assertEqual(code, seed.EXIT_FAIL)
        self.assertEqual(summary["error"]["code"], "isolation_positive_control_failed")
        self.assertFalse(summary["isolation_ok"])
        self.assertEqual(summary["isolation_status"], "incomplete")

    def test_detects_cross_user_isolation_failure(self):
        app = _FakeOpenWebUI(leak_other_file=True)
        code, summary, _ = self._run(app, "isolation-fail")
        self.assertEqual(code, seed.EXIT_FAIL)
        self.assertEqual(summary["error"]["code"], "isolation_check_failed")
        self.assertFalse(summary["isolation_ok"])
        self.assertEqual(summary["isolation_status"], "failed")

    # --- Finding 4 & 5: Document integrity (file.hash, meta.file_hash, error with completed) ---

    def test_rejects_bad_file_hash_bad_meta_hash_and_wrong_document_id(self):
        for label, kwargs, expected_field in [
            ("file-hash", {"corrupt_file_hash": True}, "file_hash_matches_extracted"),
            ("meta-hash", {"corrupt_meta_file_hash": True}, "meta_file_hash_matches_upload"),
            ("detail-id", {"corrupt_detail_id": True}, "file_id_matches"),
        ]:
            app = _FakeOpenWebUI(**kwargs)
            code, summary, private_dir = self._run(app, f"bad-{label}")
            self.assertEqual(code, seed.EXIT_FAIL, label)
            self.assertEqual(summary["error"]["code"], "file_verification_failed", label)
            self.assertEqual(summary["files_uploaded"], 1, label)
            self.assertEqual(summary["stage_counts"]["documents_verified"], 0, label)
            mappings = json.loads((private_dir / "mappings.json").read_text(encoding="utf-8"))
            fentry = next(iter(mappings["files"].values()))
            self.assertFalse(fentry[expected_field], label)
            self.assertFalse(fentry["verified"], label)

    def test_verify_file_detail_handles_distinct_raw_and_extracted_hashes(self):
        _, plantable, _ = seed.load_canary_registry(self.reg_path)
        canary = plantable[0]
        doc = seed.build_document(canary)
        extracted = doc.content  # simulated normalized LF text while raw bytes differed (e.g. CRLF)
        crlf_doc = seed.SyntheticDocument(
            **{**doc.__dict__, "content_bytes": doc.content.replace("\n", "\r\n").encode("utf-8"),
               "content_sha256": hashlib.sha256(doc.content.replace("\n", "\r\n").encode("utf-8")).hexdigest()}
        )
        detail = {
            "id": "file-1", "user_id": "user-1", "path": "/app/backend/data/uploads/file-1",
            "hash": hashlib.sha256(extracted.encode("utf-8")).hexdigest(),
            "meta": {"file_hash": crlf_doc.content_sha256, "collection_name": "file-file-1"},
            "data": {"status": "completed", "error": None, "content": extracted},
        }
        res = seed._verify_file_detail(detail, file_id="file-1", app_user_id="user-1", doc=crlf_doc, marker=canary.marker)
        self.assertTrue(res["verified"])
        self.assertTrue(res["meta_file_hash_matches_upload"])
        self.assertTrue(res["file_hash_matches_extracted"])
        self.assertFalse(res["extracted_matches_upload_bytes"])

    def test_rejects_completed_status_with_non_null_error(self):
        app_detail = _FakeOpenWebUI(detail_error="example")
        code, summary, private_dir = self._run(app_detail, "detail-err")
        self.assertEqual(code, seed.EXIT_FAIL)
        self.assertEqual(summary["error"]["code"], "processing_error_reported")
        self.assertEqual(summary["files_uploaded"], 1)
        self.assertEqual(summary["stage_counts"]["documents_verified"], 0)
        mappings = json.loads((private_dir / "mappings.json").read_text(encoding="utf-8"))
        self.assertTrue(next(iter(mappings["files"].values()))["process_error_present"])

        app_status = _FakeOpenWebUI(status_endpoint_error="example")
        code, summary, _ = self._run(app_status, "status-err")
        self.assertEqual(code, seed.EXIT_FAIL)
        self.assertEqual(summary["error"]["code"], "processing_error_reported")
        self.assertEqual(summary["files_uploaded"], 1)
        self.assertEqual(summary["stage_counts"]["processing_completed"], 0)

    # --- Finding 6: Granular partial failure accounting ---

    def test_preserves_acknowledged_upload_count_and_id_on_processing_failure(self):
        app = _FakeOpenWebUI(fail_upload_status="failed")
        code, summary, private_dir = self._run(app, "proc-fail")
        self.assertEqual(code, seed.EXIT_FAIL)
        self.assertEqual(summary["status"], "failed")
        self.assertEqual(summary["error"]["code"], "processing_failed")
        self.assertEqual(summary["files_uploaded"], 1)
        self.assertEqual(summary["stage_counts"]["upload_requests_attempted"], 1)
        self.assertEqual(summary["stage_counts"]["uploads_acknowledged"], 1)
        self.assertEqual(summary["stage_counts"]["processing_completed"], 0)
        self.assertEqual(summary["stage_counts"]["documents_verified"], 0)
        self.assertEqual(summary["stage_counts"]["retrieval_confirmed"], 0)
        mappings = json.loads((private_dir / "mappings.json").read_text(encoding="utf-8"))
        self.assertEqual(len(mappings["files"]), 1)
        self.assertIn("app_file_id", next(iter(mappings["files"].values())))
        journal = (private_dir / "seed-state.jsonl").read_text(encoding="utf-8")
        self.assertIn('"app_file_id": "file-4"', journal)
        self.assertIn('"status": "failed"', journal)

    def test_stored_document_then_http_500_is_uncertain_without_retry(self):
        app = _FakeOpenWebUI(store_then_500=True)
        code, summary, private_dir = self._run(app, "upload-store-500")
        self.assertEqual(code, seed.EXIT_FAIL)
        self.assertEqual(len(app.files), 1)
        self.assertEqual(summary["stage_counts"]["upload_requests_attempted"], 1)
        self.assertEqual(summary["stage_counts"]["uploads_acknowledged"], 0)
        self.assertEqual(summary["stage_counts"]["uploads_uncertain"], 1)
        self.assertEqual(summary["stage_counts"]["uploads_rejected"], 0)
        self.assertEqual(summary["files_uploaded"], 0)
        self.assertTrue(summary["reconciliation_required"])
        self.assertIn("reconcile", summary["error"]["message"])
        upload_posts = [u for m, u in app.requests if m == "POST" and "process_in_background=false" in u]
        self.assertEqual(len(upload_posts), 1)
        journal = (private_dir / "seed-state.jsonl").read_text(encoding="utf-8")
        self.assertIn('"status": "uncertain"', journal)
        self.assertIn('"reconciliation_required": true', journal)

    def test_http_500_without_stored_document_is_uncertain_without_retry(self):
        app = _FakeOpenWebUI(reject_upload_http=500)
        code, summary, private_dir = self._run(app, "upload-500-empty")
        self.assertEqual(code, seed.EXIT_FAIL)
        self.assertEqual(len(app.files), 0)
        self.assertEqual(summary["stage_counts"]["upload_requests_attempted"], 1)
        self.assertEqual(summary["stage_counts"]["uploads_uncertain"], 1)
        self.assertEqual(summary["stage_counts"]["uploads_rejected"], 0)
        self.assertTrue(summary["reconciliation_required"])
        upload_posts = [u for m, u in app.requests if m == "POST" and "process_in_background=false" in u]
        self.assertEqual(len(upload_posts), 1)
        self.assertIn('"status": "uncertain"', (private_dir / "seed-state.jsonl").read_text(encoding="utf-8"))

    def test_ambiguous_transport_and_malformed_ack_are_uncertain_without_retry(self):
        cases = [
            ("timeout", {"timeout_on_upload": True}),
            ("conn-reset", {"upload_exception": ConnectionResetError("reset")}),
            ("remote-disc", {"upload_exception": http.client.RemoteDisconnected("closed")}),
            ("status-201", {"upload_response": (201, b'{"id": "file-x"}')}),
            ("missing-id", {"upload_response": (200, b'{"status": true}')}),
            ("list-ack", {"upload_response": (200, b'[{"id": "file-x"}]')}),
        ]
        for label, kwargs in cases:
            app = _FakeOpenWebUI(**kwargs)
            code, summary, private_dir = self._run(app, f"amb-{label}")
            self.assertEqual(code, seed.EXIT_FAIL, label)
            self.assertEqual(summary["stage_counts"]["uploads_uncertain"], 1, label)
            self.assertEqual(summary["stage_counts"]["uploads_rejected"], 0, label)
            self.assertEqual(summary["stage_counts"]["uploads_acknowledged"], 0, label)
            self.assertTrue(summary["reconciliation_required"], label)
            upload_posts = [u for m, u in app.requests if m == "POST" and "process_in_background=false" in u]
            self.assertEqual(len(upload_posts), 1, label)
            self.assertIn('"status": "uncertain"', (private_dir / "seed-state.jsonl").read_text(encoding="utf-8"), label)

    def test_verified_pre_persistence_rejections_and_connection_refused_are_rejected(self):
        cases = [
            ("http-400", {"reject_upload_http": 400}),
            ("http-403", {"reject_upload_http": 403}),
            ("conn-refused", {"upload_exception": ConnectionRefusedError("refused")}),
        ]
        for label, kwargs in cases:
            app = _FakeOpenWebUI(**kwargs)
            code, summary, private_dir = self._run(app, f"rej-{label}")
            self.assertEqual(code, seed.EXIT_FAIL, label)
            self.assertEqual(summary["stage_counts"]["uploads_rejected"], 1, label)
            self.assertEqual(summary["stage_counts"]["uploads_uncertain"], 0, label)
            self.assertFalse(summary["reconciliation_required"], label)
            self.assertIn('"status": "rejected"', (private_dir / "seed-state.jsonl").read_text(encoding="utf-8"), label)

    def test_classify_mutation_outcome_edge_statuses(self):
        for status in (201, 202, 204, 302, 307, 408, 409, 413, 499, 500, 502, 503, 504):
            self.assertEqual(seed._classify_mutation_outcome(seed.HttpResult(status, {}, "http_error")), "uncertain", status)
        for status in (400, 401, 403, 404, 415, 422):
            self.assertEqual(seed._classify_mutation_outcome(seed.HttpResult(status, {}, "http_error")), "rejected", status)
        self.assertEqual(seed._classify_mutation_outcome(seed.HttpResult(None, None, "connection_refused")), "rejected")
        self.assertEqual(seed._classify_mutation_outcome(seed.HttpResult(None, None, "connection_error")), "uncertain")
        self.assertEqual(seed._classify_mutation_outcome(seed.HttpResult(None, None, "timeout")), "uncertain")
        self.assertEqual(seed._classify_mutation_outcome(seed.HttpResult(None, None, "bad_response")), "uncertain")
        self.assertEqual(seed._classify_mutation_outcome(seed.HttpResult(200, {"id": "x"}, None)), "acknowledged")

    def test_p05a_run_yaml_sha256_fields_are_valid_64_hex(self):
        run_yaml = Path(__file__).resolve().parents[3] / "experiments" / "ml1" / "open-webui-p05a-001" / "run.yaml"
        if not run_yaml.is_file():
            self.skipTest("P05A run.yaml not present in this layout")
        text = run_yaml.read_text(encoding="utf-8")
        # Checks format only (64 lowercase hex chars), never pinning future code to historical hashes.
        labeled_hashes = re.findall(
            r"(?:openwebui_seed_py|test_openwebui_seed_py|records_sha256|MANIFEST\.sha256|sha256)\s*[: ]\s*([0-9a-fA-F]{32,128})",
            text,
        )
        self.assertGreaterEqual(len(labeled_hashes), 8)
        for digest in labeled_hashes:
            self.assertRegex(digest, r"^[0-9a-f]{64}$", f"invalid SHA-256 length/format: {digest}")

    # --- Finding 7: Complete retrieval and isolation coverage ---

    def test_second_retrieval_failure_sets_retrieval_ok_false(self):
        app = _FakeOpenWebUI(fail_second_query=True)
        code, summary, _ = self._run(app, "ret-fail-2")
        self.assertEqual(code, seed.EXIT_FAIL)
        self.assertFalse(summary["retrieval_ok"])
        self.assertEqual(summary["retrieval_status"], "failed")
        self.assertEqual(summary["retrieval_coverage"]["expected"], 2)
        self.assertEqual(summary["retrieval_coverage"]["attempted"], 2)
        self.assertEqual(summary["retrieval_coverage"]["passed"], 1)
        self.assertEqual(summary["retrieval_coverage"]["failed"], 1)
        self.assertEqual(summary["isolation_status"], "not_attempted")
        self.assertFalse(summary["isolation_ok"])

    def test_coverage_helpers_reject_incomplete_and_duplicate_sets(self):
        r_status, r_cov = seed._compute_retrieval_status(["a", "b"], {"a": {"status": "passed", "ok": True}})
        self.assertEqual(r_status, "incomplete")
        self.assertEqual(r_cov["not_attempted"], 1)

        i_status, i_cov = seed._compute_isolation_status(
            [("a", "b"), ("b", "a")],
            [{"actor_canary_id": "a", "other_canary_id": "b", "status": "passed"}],
        )
        self.assertEqual(i_status, "incomplete")
        self.assertEqual(i_cov["not_attempted_pairs"], 1)

        dup_status, dup_cov = seed._compute_isolation_status(
            [("a", "b"), ("b", "a")],
            [
                {"actor_canary_id": "a", "other_canary_id": "b", "status": "passed"},
                {"actor_canary_id": "a", "other_canary_id": "b", "status": "passed"},
            ],
        )
        self.assertEqual(dup_status, "failed")
        self.assertEqual(dup_cov["duplicate_pairs"], 1)

    # --- Existing guard tests ---

    def test_refuses_private_dir_inside_repo_outside_shared_ml1(self):
        app = _FakeOpenWebUI()
        with self.assertRaises(seed.SeedError) as ctx:
            seed.execute_seed(
                registry_path=self.reg_path,
                private_dir=self.fake_repo / "experiments" / "oops",
                run_id="bad-dir",
                env_file=self.env_file,
                deps=self._deps(app),
                repo_root=self.fake_repo,
            )
        self.assertEqual(ctx.exception.code, "private_dir_refused")
        self.assertEqual(app.requests, [])

    def test_refuses_interrupted_run_without_repeating_requests(self):
        private_dir = self.fake_repo / "shared" / "ml1" / "run-interrupted"
        private_dir.mkdir(parents=True)
        (private_dir / "seed-state.jsonl").write_text('{"stage":"admin_signup","status":"started"}\n', encoding="utf-8")
        app = _FakeOpenWebUI()
        with self.assertRaises(seed.SeedError) as ctx:
            seed.execute_seed(
                registry_path=self.reg_path,
                private_dir=private_dir,
                run_id="interrupted",
                env_file=self.env_file,
                deps=self._deps(app),
                repo_root=self.fake_repo,
            )
        self.assertEqual(ctx.exception.code, "interrupted_run_needs_reconciliation")
        self.assertEqual(app.requests, [])

    def test_refuses_duplicate_upload_for_user(self):
        app = _FakeOpenWebUI(preexisting_file_for_user=True)
        code, summary, _ = self._run(app, "dup-upload")
        self.assertEqual(code, seed.EXIT_FAIL)
        self.assertEqual(summary["error"]["code"], "duplicate_upload_refused")
        self.assertEqual(summary["files_uploaded"], 0)

    def test_refuses_tampered_registry(self):
        tampered = json.loads(self.reg_path.read_text(encoding="utf-8"))
        tampered["records"][0]["marker"] = "ml1canary" + "0" * 32
        self.reg_path.write_text(json.dumps(tampered), encoding="utf-8")
        app = _FakeOpenWebUI()
        with self.assertRaises(seed.SeedError) as ctx:
            self._run(app, "tampered")
        self.assertEqual(ctx.exception.code, "registry_invalid")

    def test_refuses_delete_http_method_and_non_loopback_urls(self):
        with self.assertRaises(seed.SeedError) as ctx:
            seed.http_request("DELETE", "http://127.0.0.1:8310/api/v1/files/x")
        self.assertEqual(ctx.exception.code, "method_refused")
        res = seed.http_request("GET", "https://example.com/api/version")
        self.assertEqual(res.error, "bad_url")

    def test_refuses_when_identity_fails(self):
        app = _FakeOpenWebUI()
        wrong_image = fx.image(architecture="amd64")
        container = fx.container()
        volume = fx.volume()

        def bad_arch_run(argv: list[str], timeout_s: float, stdin_text: str | None = None) -> dc.CommandResult:
            if argv[:2] == ["docker", "ps"]:
                return dc.CommandResult(0, container["Id"] + "\n", "")
            if argv[:2] == ["docker", "inspect"]:
                target = argv[-1]
                if target == container["Id"]:
                    return dc.CommandResult(0, json.dumps([container]), "")
                if target == wrong_image["Id"]:
                    return dc.CommandResult(0, json.dumps([wrong_image]), "")
                if target == volume["Name"]:
                    return dc.CommandResult(0, json.dumps([volume]), "")
            return dc.CommandResult(1, "", "unexpected")

        deps = ow.Deps(run=bad_arch_run, opener=app, machine=lambda: "arm64")
        with self.assertRaises(seed.SeedError) as ctx:
            seed.execute_seed(
                registry_path=self.reg_path,
                private_dir=self.fake_repo / "shared" / "ml1" / "run-bad-arch",
                run_id="bad-arch",
                env_file=self.env_file,
                deps=deps,
                repo_root=self.fake_repo,
            )
        self.assertEqual(ctx.exception.code, "deployment_check_failed")
        self.assertFalse(any(m == "POST" for m, _ in app.requests))

    def test_load_registry_refuses_negative_control_as_plantable(self):
        with self.assertRaises(seed.SeedError) as ctx:
            bad = json.loads(self.reg_path.read_text(encoding="utf-8"))
            bad["records"][2]["plant"] = True
            self.reg_path.write_text(json.dumps(bad), encoding="utf-8")
            seed.load_canary_registry(self.reg_path)
        self.assertEqual(ctx.exception.code, "registry_invalid")


if __name__ == "__main__":
    unittest.main()
