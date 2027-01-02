"""Comprehensive offline tests for ML1 local embedding endpoint (P08b v2).

Python 3.11 standard library only. Uses deterministic synthetic fixtures and fake
module stubs — ZERO model downloads, ZERO GPU, ZERO external network access.
Passing these tests validates the HTTP/auth/validation/logging/manifest/architecture/
filesystem/lifecycle contract, NOT real gtr-t5-base embedding quality, latency,
throughput, or application integration.
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import math
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import backends as backends_mod  # noqa: E402
from backends import (  # noqa: E402
    EXPECTED_EXTRA_IDS,
    MANIFEST_FORMAT,
    MANIFEST_SCHEMA_VERSION,
    REQUIRED_GTR_FILES,
    BackendError,
    SentenceTransformerBackend,
    SyntheticDeterministicBackend,
    _compute_entries_sha256,
    create_local_manifest,
    resolve_local_snapshot_dir,
    verify_gtr_snapshot_structure,
    verify_local_manifest,
)
from config import (  # noqa: E402
    DEFAULT_MODEL_ID,
    DEFAULT_MODEL_REVISION,
    EXPECTED_DIMENSION,
    EXPECTED_GTR_MODULE_SPECS,
    EXPECTED_MAX_SEQ_LENGTH,
    ConfigError,
    EmbeddingConfig,
    config_from_env,
    parse_env_text,
)
from protocol import (  # noqa: E402
    ProtocolError,
    encode_vector_base64,
    parse_embeddings_request,
    validate_vectors,
)
from service import EmbeddingService, PrivacyLogger, ThreadingEmbeddingServer  # noqa: E402

TEST_KEY = "ML1_SYNTH_EMBED_KEY_0123456789abcdef0123456789"
OTHER_KEY = "ML1_WRONG_EMBED_KEY_9876543210fedcba9876543210"
DOC_MARKER = "SYNTHETIC_SECRET_CANARY_DO_NOT_LOG_9f8e7d"
USER_TAG = "SYNTHETIC_USER_ID_DO_NOT_LOG_4a3b2c"


def _make_config(**overrides: object) -> EmbeddingConfig:
    base: dict[str, object] = {
        "execution_mode": "development",
        "host": "127.0.0.1",
        "port": 8340,
        "auth_mode": "none",
        "api_key": None,
        "backend": "synthetic",
        "allow_synthetic": True,
        "model_id": DEFAULT_MODEL_ID,
        "model_revision": DEFAULT_MODEL_REVISION,
        "expected_dimension": EXPECTED_DIMENSION,
        "max_seq_length": EXPECTED_MAX_SEQ_LENGTH,
        "load_mode": "eager",
    }
    base.update(overrides)
    return EmbeddingConfig(**base)  # type: ignore[arg-type]


def _default_gtr_file_bytes() -> dict[str, bytes]:
    return {
        "modules.json": json.dumps([dict(spec) for spec in EXPECTED_GTR_MODULE_SPECS]).encode("utf-8"),
        "config.json": json.dumps(
            {
                "architectures": ["T5EncoderModel"],
                "d_model": EXPECTED_DIMENSION,
                "d_ff": 3072,
                "d_kv": 64,
                "num_layers": 12,
                "num_heads": 12,
                "n_positions": EXPECTED_MAX_SEQ_LENGTH,
                "vocab_size": 32128,
                "pad_token_id": 0,
                "eos_token_id": 1,
                "model_type": "t5",
                "torch_dtype": "float16",
            }
        ).encode("utf-8"),
        "config_sentence_transformers.json": json.dumps(
            {
                "__version__": {
                    "sentence_transformers": "2.2.0",
                    "transformers": "4.7.0",
                    "pytorch": "1.9.0+cu102",
                }
            }
        ).encode("utf-8"),
        "sentence_bert_config.json": json.dumps(
            {"max_seq_length": EXPECTED_MAX_SEQ_LENGTH, "do_lower_case": False}
        ).encode("utf-8"),
        "1_Pooling/config.json": json.dumps(
            {
                "word_embedding_dimension": EXPECTED_DIMENSION,
                "pooling_mode_cls_token": False,
                "pooling_mode_mean_tokens": True,
                "pooling_mode_max_tokens": False,
                "pooling_mode_mean_sqrt_len_tokens": False,
            }
        ).encode("utf-8"),
        "2_Dense/config.json": json.dumps(
            {
                "in_features": EXPECTED_DIMENSION,
                "out_features": EXPECTED_DIMENSION,
                "bias": False,
                "activation_function": "torch.nn.modules.linear.Identity",
            }
        ).encode("utf-8"),
        "tokenizer_config.json": json.dumps(
            {
                "tokenizer_class": "T5Tokenizer",
                "model_max_length": EXPECTED_MAX_SEQ_LENGTH,
                "pad_token": "<pad>",
                "eos_token": "</s>",
                "unk_token": "<unk>",
            }
        ).encode("utf-8"),
        "special_tokens_map.json": json.dumps(
            {
                "eos_token": "</s>",
                "unk_token": "<unk>",
                "pad_token": "<pad>",
                "additional_special_tokens": list(EXPECTED_EXTRA_IDS),
            }
        ).encode("utf-8"),
        "model.safetensors": b"fake-safetensors-encoder-weights",
        "2_Dense/model.safetensors": b"fake-safetensors-dense-weights",
        "tokenizer.json": b"{}",
        "spiece.model": b"fake-spiece",
    }


def _write_fake_gtr_snapshot(
    root: Path,
    *,
    overrides: dict[str, bytes] | None = None,
    include_readme: bool = False,
) -> dict[str, dict[str, object]]:
    files_map = _default_gtr_file_bytes()
    if overrides:
        files_map.update(overrides)
    manifest_files: dict[str, dict[str, object]] = {}
    for rel in REQUIRED_GTR_FILES:
        data = files_map[rel]
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        manifest_files[rel] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
    if include_readme:
        readme_bytes = b"# fake gtr-t5-base README\n"
        (root / "README.md").write_bytes(readme_bytes)
        manifest_files["README.md"] = {"sha256": hashlib.sha256(readme_bytes).hexdigest(), "size": len(readme_bytes)}
    return manifest_files


def _write_manifest(path: Path, files: dict[str, dict[str, object]], **overrides: object) -> Path:
    doc: dict[str, object] = {
        "format": MANIFEST_FORMAT,
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "manifest_scope": "complete_gtr_t5_base_safetensors_v1",
        "model_id": DEFAULT_MODEL_ID,
        "model_revision": DEFAULT_MODEL_REVISION,
        "upstream_provenance_status": "local_manifest_only_unproven",
        "upstream_revision_verified": False,
        "entries_sha256": _compute_entries_sha256(files),
        "files": files,
    }
    doc.update(overrides)
    path.write_text(json.dumps(doc, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return path


def _fake_lfs_digests(files: dict[str, dict[str, object]]) -> dict[str, tuple[str, int]]:
    return {
        rel: (str(files[rel]["sha256"]), int(files[rel]["size"]))
        for rel in ("2_Dense/model.safetensors", "model.safetensors", "spiece.model")
    }


class _LogCapture:
    """Thread-safe log capture allowing deterministic waiting on request_id completion."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._records: list[dict[str, object]] = []

    def sink(self, record: dict[str, object]) -> None:
        with self._cond:
            self._records.append(record)
            self._cond.notify_all()

    def snapshot(self) -> list[dict[str, object]]:
        with self._cond:
            return list(self._records)

    def wait_for_request_id(self, request_id: str, timeout: float = 2.0) -> dict[str, object]:
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                for rec in self._records:
                    if rec.get("request_id") == request_id:
                        return rec
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AssertionError(f"Timed out waiting for log record request_id={request_id}")
                self._cond.wait(timeout=remaining)


class _LiveServerMixin:
    def _start_server(
        self,
        config: EmbeddingConfig,
        backend: SyntheticDeterministicBackend | None = None,
        *,
        eager_load: bool = True,
    ) -> tuple[ThreadingEmbeddingServer, EmbeddingService, _LogCapture, int]:
        log_cap = _LogCapture()
        logger = PrivacyLogger(sink=log_cap.sink)
        be = SyntheticDeterministicBackend(config) if backend is None else backend
        svc = EmbeddingService(config, be, logger=logger)
        if eager_load and config.load_mode == "eager":
            try:
                svc.ensure_loaded()
            except BackendError:
                pass
        httpd = ThreadingEmbeddingServer((config.host, 0), svc)
        port = int(httpd.server_address[1])
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()

        def _cleanup() -> None:
            httpd.shutdown()
            httpd.server_close()
            svc.shutdown()
            thread.join(timeout=2.0)

        self.addCleanup(_cleanup)  # type: ignore[attr-defined]
        return httpd, svc, log_cap, port

    def _raw_request(
        self,
        port: int,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        raw_content_length: str | None = None,
        host: str = "127.0.0.1",
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection(host, port, timeout=5.0)
        try:
            hdrs = dict(headers or {})
            if raw_content_length is not None:
                hdrs["Content-Length"] = raw_content_length
                conn.putrequest(method, path, skip_accept_encoding=True)
                for k, v in hdrs.items():
                    conn.putheader(k, v)
                conn.endheaders()
                if body:
                    conn.send(body)
            else:
                conn.request(method, path, body=body, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
        finally:
            conn.close()


class ConfigValidationTest(unittest.TestCase):
    def test_defaults_fail_closed_in_research_mode(self) -> None:
        with self.assertRaises(ConfigError) as ctx:
            EmbeddingConfig()
        self.assertEqual(ctx.exception.code, "missing_api_key")

        # Research mode refuses missing manifest_path, synthetic backend, and online mode.
        with self.assertRaises(ConfigError) as c_man:
            EmbeddingConfig(execution_mode="research", auth_mode="bearer", api_key=TEST_KEY)
        self.assertEqual(c_man.exception.code, "manifest_required_in_research_mode")

        with self.assertRaises(ConfigError) as c_syn:
            EmbeddingConfig(
                execution_mode="research",
                auth_mode="none",
                backend="synthetic",
                allow_synthetic=True,
                manifest_path="m.json",
            )
        self.assertEqual(c_syn.exception.code, "synthetic_refused_in_research_mode")

        with self.assertRaises(ConfigError) as c_on:
            EmbeddingConfig(
                execution_mode="research",
                auth_mode="none",
                offline_mode=False,
                allow_online_download=True,
                manifest_path="m.json",
            )
        self.assertEqual(c_on.exception.code, "online_refused_in_research_mode")

        # Research mode refuses noncanonical model IDs (e.g. alias), unsupported IDs, and unapproved revisions.
        for bad_mid in ("gtr-t5-base", "other/model", "sentence-transformers/all-MiniLM-L6-v2"):
            with self.subTest(bad_mid=bad_mid):
                with self.assertRaises(ConfigError) as c_mid:
                    EmbeddingConfig(
                        execution_mode="research",
                        auth_mode="bearer",
                        api_key=TEST_KEY,
                        model_id=bad_mid,
                        manifest_path="shared/ml1/models/gtr-t5-base-manifest.json",
                    )
                self.assertEqual(c_mid.exception.code, "unapproved_research_model_id")

        with self.assertRaises(ConfigError) as c_rev:
            EmbeddingConfig(
                execution_mode="research",
                auth_mode="bearer",
                api_key=TEST_KEY,
                model_revision="0" * 40,
                manifest_path="shared/ml1/models/gtr-t5-base-manifest.json",
            )
        self.assertEqual(c_rev.exception.code, "unapproved_research_model_revision")

        # Client aliases stay separate from canonical backend model_id.
        ok = EmbeddingConfig(
            execution_mode="research",
            auth_mode="bearer",
            api_key=TEST_KEY,
            model_aliases=("gtr-t5-base",),
            manifest_path="shared/ml1/models/gtr-t5-base-manifest.json",
        )
        self.assertEqual(ok.execution_mode, "research")
        self.assertEqual(ok.model_id, DEFAULT_MODEL_ID)
        self.assertEqual(ok.model_aliases, ("gtr-t5-base",))
        self.assertTrue(ok.is_approved_research_model)
        self.assertTrue(ok.safe_summary()["approved_research_model"])
        self.assertTrue(ok.safe_summary()["manifest_configured"])

    def test_normalization_fixed_for_gtr_and_separated_in_summary(self) -> None:
        with self.assertRaises(ConfigError) as ctx:
            _make_config(
                backend="sentence-transformers",
                allow_synthetic=False,
                normalize_embeddings=False,
            )
        self.assertEqual(ctx.exception.code, "normalization_fixed_by_pipeline")

        gtr_cfg = _make_config(backend="sentence-transformers", allow_synthetic=False)
        self.assertTrue(gtr_cfg.pipeline_has_normalize_module)
        self.assertEqual(gtr_cfg.effective_normalization, "l2_normalized_by_pipeline_and_encode")
        s_gtr = gtr_cfg.safe_summary()
        self.assertTrue(s_gtr["requested_normalize_embeddings"])
        self.assertTrue(s_gtr["pipeline_has_normalize_module"])
        self.assertEqual(s_gtr["effective_normalization"], "l2_normalized_by_pipeline_and_encode")

        syn_cfg = _make_config(normalize_embeddings=False)
        self.assertIsNone(syn_cfg.pipeline_has_normalize_module)
        self.assertEqual(syn_cfg.effective_normalization, "unnormalized_synthetic")

    def test_valid_config_hides_api_key_in_repr_and_summary(self) -> None:
        cfg = _make_config(auth_mode="bearer", api_key=TEST_KEY)
        self.assertNotIn(TEST_KEY, repr(cfg))
        summary_json = json.dumps(cfg.safe_summary())
        self.assertNotIn(TEST_KEY, summary_json)
        self.assertTrue(cfg.safe_summary()["api_key_set"])
        self.assertTrue(cfg.port_in_ml1_block)

    def test_non_loopback_requires_opt_in_and_bearer_auth(self) -> None:
        with self.assertRaises(ConfigError) as ctx1:
            _make_config(host="0.0.0.0", auth_mode="bearer", api_key=TEST_KEY)
        self.assertEqual(ctx1.exception.code, "non_loopback_refused")
        with self.assertRaises(ConfigError) as ctx2:
            _make_config(host="0.0.0.0", allow_non_loopback=True, auth_mode="none")
        self.assertEqual(ctx2.exception.code, "non_loopback_requires_auth")
        cfg = _make_config(host="0.0.0.0", allow_non_loopback=True, auth_mode="bearer", api_key=TEST_KEY)
        self.assertFalse(cfg.safe_summary()["loopback_only"])

    def test_weak_and_whitespace_api_keys_rejected(self) -> None:
        with self.assertRaises(ConfigError) as ctx1:
            _make_config(auth_mode="bearer", api_key="short-key")
        self.assertEqual(ctx1.exception.code, "invalid_api_key_length")
        with self.assertRaises(ConfigError) as ctx2:
            _make_config(auth_mode="bearer", api_key=("a" * 20) + " " + ("b" * 20))
        self.assertEqual(ctx2.exception.code, "invalid_api_key_chars")
        with self.assertRaises(ConfigError) as ctx3:
            _make_config(auth_mode="none", api_key=TEST_KEY)
        self.assertEqual(ctx3.exception.code, "unexpected_api_key")

    def test_synthetic_and_online_download_require_explicit_opt_in(self) -> None:
        with self.assertRaises(ConfigError) as ctx1:
            _make_config(backend="synthetic", allow_synthetic=False)
        self.assertEqual(ctx1.exception.code, "synthetic_backend_refused")
        with self.assertRaises(ConfigError) as ctx2:
            _make_config(offline_mode=False, allow_online_download=False)
        self.assertEqual(ctx2.exception.code, "online_download_refused")

    def test_revision_must_be_40_hex_sha_and_dimension_locked_for_gtr(self) -> None:
        for bad_rev in ("main", "latest", "9801579ce8", "G" * 40):
            with self.assertRaises(ConfigError):
                _make_config(model_revision=bad_rev)
        with self.assertRaises(ConfigError) as ctx_dim:
            _make_config(backend="sentence-transformers", allow_synthetic=False, expected_dimension=384)
        self.assertEqual(ctx_dim.exception.code, "dimension_mismatch")
        with self.assertRaises(ConfigError) as ctx_seq:
            _make_config(backend="sentence-transformers", allow_synthetic=False, max_seq_length=1024)
        self.assertEqual(ctx_seq.exception.code, "max_seq_length_exceeded")

    def test_strict_numeric_and_limit_checks(self) -> None:
        for bad in (
            {"execution_mode": "prod"},
            {"port": True},
            {"port": 80},
            {"max_batch_size": 0},
            {"encode_batch_size": 65},
            {"max_total_chars": 100, "max_input_chars": 200},
            {"acquire_timeout_s": math.nan},
            {"acquire_timeout_s": math.inf},
            {"acquire_timeout_s": 0.0},
            {"request_timeout_s": True},
            {"max_concurrency": 0},
            {"max_http_concurrency": 1, "max_concurrency": 2},
            {"shutdown_grace_s": 0.0},
            {"shutdown_grace_s": math.nan},
            {"shutdown_grace_s": True},
            {"model_aliases": ("../bad",)},
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ConfigError):
                    _make_config(**bad)

    def test_env_parsing_and_cache_dir_symlink_and_escape(self) -> None:
        env = parse_env_text(
            "\n".join(
                [
                    "# comment",
                    "ML1_EMBED_EXECUTION_MODE=development",
                    "ML1_EMBED_BACKEND=synthetic",
                    "ML1_EMBED_ALLOW_SYNTHETIC=true",
                    "ML1_EMBED_AUTH_MODE=bearer",
                    f"ML1_EMBED_API_KEY={TEST_KEY}",
                    "ML1_EMBED_MODEL_ALIASES=gtr-t5-base, gtr-t5-base",
                ]
            )
        )
        cfg = config_from_env(env)
        self.assertEqual(cfg.model_aliases, ("gtr-t5-base",))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaises(ConfigError) as ctx:
                _make_config(cache_dir="../escape").resolve_cache_dir(root)
            self.assertEqual(ctx.exception.code, "cache_dir_escapes_root")

            # resolve_cache_dir must NOT follow a leaf symlink so symlink_refused fires later.
            real_dir = root / "real_model"
            real_dir.mkdir()
            link_dir = root / "link_model"
            link_dir.symlink_to(real_dir)
            resolved = _make_config(cache_dir="link_model").resolve_cache_dir(root)
            self.assertTrue(resolved.is_symlink())
        with self.assertRaises(ConfigError):
            parse_env_text("INVALID_LINE_NO_EQUALS")


class ProtocolValidationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = _make_config(model_aliases=("gtr-t5-base",))

    def test_single_batch_alias_and_optional_params(self) -> None:
        r1 = parse_embeddings_request(
            json.dumps({"model": DEFAULT_MODEL_ID, "input": "hello world"}).encode(), self.cfg
        )
        self.assertEqual(r1.texts, ("hello world",))
        self.assertEqual(r1.encoding_format, "float")

        r2 = parse_embeddings_request(
            json.dumps(
                {
                    "model": "gtr-t5-base",
                    "input": ["first", "second"],
                    "encoding_format": "base64",
                    "dimensions": EXPECTED_DIMENSION,
                    "user": USER_TAG,
                }
            ).encode(),
            self.cfg,
        )
        self.assertEqual(r2.texts, ("first", "second"))
        self.assertEqual(r2.encoding_format, "base64")
        self.assertTrue(r2.user_present)

    def test_rejects_malformed_and_unsupported_inputs(self) -> None:
        cases = [
            (b"", "empty_body"),
            (b"\xff\xfe", "invalid_utf8"),
            (b'{"a":1,"a":2}', "duplicate_key"),
            (b'{"model":"x","input":"y","dimensions":NaN}', "invalid_json_constant"),
            (b"[]", "invalid_body_type"),
            (json.dumps({"model": DEFAULT_MODEL_ID, "input": "ok", "extra": 1}).encode(), "unknown_parameter"),
            (json.dumps({"input": "ok"}).encode(), "missing_model"),
            (json.dumps({"model": "unknown-model", "input": "ok"}).encode(), "model_not_found"),
            (json.dumps({"model": DEFAULT_MODEL_ID}).encode(), "missing_input"),
            (json.dumps({"model": DEFAULT_MODEL_ID, "input": ""}).encode(), "empty_input"),
            (json.dumps({"model": DEFAULT_MODEL_ID, "input": []}).encode(), "empty_input"),
            (json.dumps({"model": DEFAULT_MODEL_ID, "input": [1, 2, 3]}).encode(), "token_ids_not_supported"),
            (json.dumps({"model": DEFAULT_MODEL_ID, "input": [[1, 2]]}).encode(), "token_ids_not_supported"),
            (json.dumps({"model": DEFAULT_MODEL_ID, "input": ["ok", 42]}).encode(), "invalid_input_type"),
            (json.dumps({"model": DEFAULT_MODEL_ID, "input": "a\x00b"}).encode(), "nul_byte_in_input"),
            (b'{"model":"' + DEFAULT_MODEL_ID.encode() + b'","input":"\\ud800"}', "invalid_unicode"),
            (json.dumps({"model": DEFAULT_MODEL_ID, "input": "ok", "encoding_format": "int8"}).encode(), "invalid_encoding_format"),
            (json.dumps({"model": DEFAULT_MODEL_ID, "input": "ok", "dimensions": 384}).encode(), "unsupported_dimensions"),
            (json.dumps({"model": DEFAULT_MODEL_ID, "input": "ok", "dimensions": True}).encode(), "invalid_dimensions"),
            (json.dumps({"model": DEFAULT_MODEL_ID, "input": "ok", "user": 123}).encode(), "invalid_user"),
        ]
        for raw, expected_code in cases:
            with self.subTest(expected_code=expected_code):
                with self.assertRaises(ProtocolError) as ctx:
                    parse_embeddings_request(raw, self.cfg)
                self.assertEqual(ctx.exception.code, expected_code)
                self.assertEqual(ctx.exception.http_status, 400)

    def test_input_and_batch_limits(self) -> None:
        tight = _make_config(max_batch_size=2, encode_batch_size=2, max_input_chars=5, max_total_chars=8)
        with self.assertRaises(ProtocolError) as c1:
            parse_embeddings_request(json.dumps({"model": DEFAULT_MODEL_ID, "input": ["a", "b", "c"]}).encode(), tight)
        self.assertEqual(c1.exception.code, "batch_too_large")
        with self.assertRaises(ProtocolError) as c2:
            parse_embeddings_request(json.dumps({"model": DEFAULT_MODEL_ID, "input": "123456"}).encode(), tight)
        self.assertEqual(c2.exception.code, "input_too_long")
        with self.assertRaises(ProtocolError) as c3:
            parse_embeddings_request(json.dumps({"model": DEFAULT_MODEL_ID, "input": ["12345", "1234"]}).encode(), tight)
        self.assertEqual(c3.exception.code, "total_input_too_long")

    def test_validate_vectors_measures_norms_and_base64_roundtrip(self) -> None:
        out = validate_vectors([[0.6, 0.8], [0.0, 1.0]], expected_count=2, expected_dimension=2, expect_unit_norm=True)
        self.assertAlmostEqual(out.norm_min, 1.0, places=6)
        self.assertAlmostEqual(out.norm_max, 1.0, places=6)
        encoded = encode_vector_base64(out.vectors[0])
        unpacked = struct.unpack("<2f", base64.b64decode(encoded))
        self.assertAlmostEqual(unpacked[0], 0.6, places=6)
        self.assertAlmostEqual(unpacked[1], 0.8, places=6)

        unnorm = validate_vectors([[3.0, 4.0], [0.0, 2.0]], expected_count=2, expected_dimension=2, expect_unit_norm=False)
        self.assertAlmostEqual(unnorm.norm_min, 2.0, places=6)
        self.assertAlmostEqual(unnorm.norm_max, 5.0, places=6)

        bad_cases = [
            ([], 0, 2, True, "backend_count_mismatch"),
            ([], 1, 2, True, "backend_count_mismatch"),
            ([[0.6]], 1, 2, True, "backend_dimension_mismatch"),
            ([[math.nan, 1.0]], 1, 2, True, "backend_non_finite"),
            ([[1e200, 1e200]], 1, 2, False, "backend_non_finite"),
            ([[True, False]], 1, 2, True, "backend_non_numeric"),
            ([[2.0, 0.0]], 1, 2, True, "backend_norm_invalid"),
        ]
        for vecs, cnt, dim, norm, code in bad_cases:
            with self.subTest(code=code):
                with self.assertRaises(ProtocolError) as ctx:
                    validate_vectors(vecs, expected_count=cnt, expected_dimension=dim, expect_unit_norm=norm)  # type: ignore[arg-type]
                self.assertEqual(ctx.exception.code, code)


class ManifestAndBackendTest(unittest.TestCase):
    def test_v2_manifest_completeness_provenance_and_defects(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snap = root / "gtr"
            snap.mkdir()
            manifest_files = _write_fake_gtr_snapshot(snap)
            verify_gtr_snapshot_structure(snap, expected_dim=EXPECTED_DIMENSION, max_seq_length=EXPECTED_MAX_SEQ_LENGTH)
            manifest = _write_manifest(root / "manifest.json", manifest_files)

            # Local manifest alone in development mode: integrity verified, completeness complete, provenance unproven, research_ready False.
            res = verify_local_manifest(
                snap,
                manifest,
                expected_model_id=DEFAULT_MODEL_ID,
                expected_revision=DEFAULT_MODEL_REVISION,
                execution_mode="development",
                verify_recorded_lfs=False,
            )
            self.assertTrue(res["verified"])
            self.assertFalse(res["research_ready"])
            self.assertEqual(res["local_file_integrity"], "verified")
            self.assertEqual(res["manifest_completeness"], "complete")
            self.assertEqual(res["model_source_provenance"], "local_manifest_only_unproven")
            self.assertFalse(res["upstream_revision_verified"])
            self.assertEqual(res["files_verified"], len(REQUIRED_GTR_FILES))

            # Research mode rejects noncanonical alias, unapproved revision, policy downgrades, and unproven/contradictory manifests.
            for bad_mid in ("gtr-t5-base", "other/model"):
                with self.assertRaises(BackendError) as ctx_rmid:
                    verify_local_manifest(
                        snap,
                        manifest,
                        expected_model_id=bad_mid,
                        expected_revision=DEFAULT_MODEL_REVISION,
                        execution_mode="research",
                    )
                self.assertEqual(ctx_rmid.exception.code, "unapproved_research_model_id")

            with self.assertRaises(BackendError) as ctx_rrev:
                verify_local_manifest(
                    snap,
                    manifest,
                    expected_model_id=DEFAULT_MODEL_ID,
                    expected_revision="0" * 40,
                    execution_mode="research",
                )
            self.assertEqual(ctx_rrev.exception.code, "unapproved_research_model_revision")

            for kw_bad in (
                {"require_complete_gtr": False},
                {"verify_recorded_lfs": False},
                {"verify_structure": False},
            ):
                with self.assertRaises(BackendError) as ctx_ovr:
                    verify_local_manifest(
                        snap,
                        manifest,
                        expected_model_id=DEFAULT_MODEL_ID,
                        expected_revision=DEFAULT_MODEL_REVISION,
                        execution_mode="research",
                        **kw_bad,
                    )
                self.assertEqual(ctx_ovr.exception.code, "research_policy_override_refused")

            # Unproven local manifest rejected in research mode.
            with self.assertRaises(BackendError) as ctx_unprov:
                verify_local_manifest(
                    snap,
                    manifest,
                    expected_model_id=DEFAULT_MODEL_ID,
                    expected_revision=DEFAULT_MODEL_REVISION,
                    execution_mode="research",
                )
            self.assertEqual(ctx_unprov.exception.code, "manifest_contradictory")

            # Contradictory provenance & scope rejected.
            bad_prov_man = _write_manifest(root / "bad_prov.json", manifest_files, upstream_provenance_status="cryptographically_signed")
            with self.assertRaises(BackendError) as ctx_bprov:
                verify_local_manifest(
                    snap,
                    bad_prov_man,
                    expected_model_id=DEFAULT_MODEL_ID,
                    expected_revision=DEFAULT_MODEL_REVISION,
                    execution_mode="development",
                    verify_recorded_lfs=False,
                )
            self.assertEqual(ctx_bprov.exception.code, "manifest_contradictory")

            bad_scope_man = _write_manifest(
                root / "bad_scope.json",
                manifest_files,
                manifest_scope="complete_declared_snapshot",
                upstream_provenance_status="matched_recorded_hf_lfs_digests",
            )
            with self.assertRaises(BackendError) as ctx_bscope:
                verify_local_manifest(
                    snap,
                    bad_scope_man,
                    expected_model_id=DEFAULT_MODEL_ID,
                    expected_revision=DEFAULT_MODEL_REVISION,
                    execution_mode="research",
                )
            self.assertEqual(ctx_bscope.exception.code, "manifest_contradictory")

            # Recorded HF LFS digest cross-check: rejects fake bytes in research mode.
            res_man = _write_manifest(
                root / "res_manifest.json",
                manifest_files,
                upstream_provenance_status="matched_recorded_hf_lfs_digests",
            )
            with self.assertRaises(BackendError) as ctx_lfs_fail:
                verify_local_manifest(
                    snap,
                    res_man,
                    expected_model_id=DEFAULT_MODEL_ID,
                    expected_revision=DEFAULT_MODEL_REVISION,
                    execution_mode="research",
                )
            self.assertEqual(ctx_lfs_fail.exception.code, "manifest_lfs_provenance_mismatch")

            # Dev mode rejects claiming matched_recorded_hf_lfs_digests when LFS check is skipped.
            with self.assertRaises(BackendError) as ctx_dev_claim:
                verify_local_manifest(
                    snap,
                    res_man,
                    expected_model_id=DEFAULT_MODEL_ID,
                    expected_revision=DEFAULT_MODEL_REVISION,
                    execution_mode="development",
                    verify_recorded_lfs=False,
                )
            self.assertEqual(ctx_dev_claim.exception.code, "manifest_contradictory")

            # Even when LFS digests match recorded metadata, upstream_revision_verified remains False.
            with mock.patch.dict(backends_mod.EXPECTED_GTR_LFS_DIGESTS, _fake_lfs_digests(manifest_files), clear=True):
                res_lfs = verify_local_manifest(
                    snap,
                    res_man,
                    expected_model_id=DEFAULT_MODEL_ID,
                    expected_revision=DEFAULT_MODEL_REVISION,
                    execution_mode="research",
                )
                # Identical complete LFS-matched manifest in development mode is still NOT research_ready.
                res_lfs_dev = verify_local_manifest(
                    snap,
                    res_man,
                    expected_model_id=DEFAULT_MODEL_ID,
                    expected_revision=DEFAULT_MODEL_REVISION,
                    execution_mode="development",
                )
            self.assertTrue(res_lfs["research_ready"])
            self.assertFalse(res_lfs_dev["research_ready"])
            self.assertEqual(res_lfs["model_source_provenance"], "matched_recorded_hf_lfs_digests")
            self.assertFalse(res_lfs["upstream_revision_verified"])

            # Review defect 1: partial manifest (config.json only) + modified model.safetensors MUST fail.
            partial_files = {"config.json": manifest_files["config.json"]}
            partial_manifest = _write_manifest(root / "partial.json", partial_files)
            (snap / "model.safetensors").write_bytes(b"TAMPERED-ENCODER-WEIGHTS")
            with self.assertRaises(BackendError) as ctx_partial:
                verify_local_manifest(
                    snap,
                    partial_manifest,
                    expected_model_id=DEFAULT_MODEL_ID,
                    expected_revision=DEFAULT_MODEL_REVISION,
                    execution_mode="development",
                    verify_recorded_lfs=False,
                )
            self.assertEqual(ctx_partial.exception.code, "manifest_incomplete")

            # Partial custom dev manifest is never research_ready.
            dev_sub_snap = root / "dev_sub"
            dev_sub_snap.mkdir()
            (dev_sub_snap / "config.json").write_bytes(_default_gtr_file_bytes()["config.json"])
            dev_sub_files = {"config.json": manifest_files["config.json"]}
            dev_sub_man = _write_manifest(
                root / "dev_sub.json",
                dev_sub_files,
                model_id="gtr-t5-base",
                manifest_scope="complete_declared_snapshot",
            )
            with self.assertRaises(BackendError) as ctx_sub_res:
                verify_local_manifest(
                    dev_sub_snap,
                    dev_sub_man,
                    expected_model_id="gtr-t5-base",
                    expected_revision=DEFAULT_MODEL_REVISION,
                    execution_mode="research",
                )
            self.assertEqual(ctx_sub_res.exception.code, "unapproved_research_model_id")
            dev_sub_res = verify_local_manifest(
                dev_sub_snap,
                dev_sub_man,
                expected_model_id="gtr-t5-base",
                expected_revision=DEFAULT_MODEL_REVISION,
                execution_mode="development",
            )
            self.assertEqual(dev_sub_res["manifest_completeness"], "declared_subset_only")
            self.assertFalse(dev_sub_res["research_ready"])

            # Restore weights, then tamper weights against complete manifest -> hash mismatch.
            (snap / "model.safetensors").write_bytes(b"TAMPERED-ENCODER-WEIGHTS")
            with self.assertRaises(BackendError) as ctx_tamper:
                verify_local_manifest(
                    snap,
                    manifest,
                    expected_model_id=DEFAULT_MODEL_ID,
                    expected_revision=DEFAULT_MODEL_REVISION,
                    execution_mode="development",
                    verify_recorded_lfs=False,
                )
            self.assertEqual(ctx_tamper.exception.code, "model_file_hash_mismatch")
            (snap / "model.safetensors").write_bytes(_default_gtr_file_bytes()["model.safetensors"])

            # Unmanifested extra file on disk MUST fail.
            extra_path = snap / "evil_extra.py"
            extra_path.write_text("print('hi')\n", encoding="utf-8")
            with self.assertRaises(BackendError) as ctx_extra_disk:
                verify_local_manifest(
                    snap,
                    manifest,
                    expected_model_id=DEFAULT_MODEL_ID,
                    expected_revision=DEFAULT_MODEL_REVISION,
                    execution_mode="development",
                    verify_recorded_lfs=False,
                )
            self.assertEqual(ctx_extra_disk.exception.code, "snapshot_unexpected_files")
            extra_path.unlink()

            # Disallowed extra file listed inside manifest (e.g. duplicate pytorch_model.bin) MUST fail.
            extra_map = dict(manifest_files)
            extra_map["pytorch_model.bin"] = {"sha256": hashlib.sha256(b"bin").hexdigest(), "size": 3}
            disallowed_manifest = _write_manifest(root / "disallowed.json", extra_map)
            with self.assertRaises(BackendError) as ctx_extra_man:
                verify_local_manifest(
                    snap,
                    disallowed_manifest,
                    expected_model_id=DEFAULT_MODEL_ID,
                    expected_revision=DEFAULT_MODEL_REVISION,
                    execution_mode="development",
                    verify_recorded_lfs=False,
                )
            self.assertEqual(ctx_extra_man.exception.code, "manifest_unexpected_files")

            # entries_sha256 mismatch, schema v1, self-attestation, traversal path, and duplicate JSON key.
            bad_entries = _write_manifest(root / "bad_entries.json", manifest_files, entries_sha256="0" * 64)
            with self.assertRaises(BackendError) as ctx_ent:
                verify_local_manifest(
                    snap, bad_entries, expected_model_id=DEFAULT_MODEL_ID, expected_revision=DEFAULT_MODEL_REVISION, execution_mode="development", verify_recorded_lfs=False
                )
            self.assertEqual(ctx_ent.exception.code, "manifest_entries_hash_mismatch")

            v1_man = _write_manifest(root / "v1.json", manifest_files, schema_version=1)
            with self.assertRaises(BackendError) as ctx_v1:
                verify_local_manifest(
                    snap, v1_man, expected_model_id=DEFAULT_MODEL_ID, expected_revision=DEFAULT_MODEL_REVISION, execution_mode="development", verify_recorded_lfs=False
                )
            self.assertEqual(ctx_v1.exception.code, "manifest_schema_unsupported")

            for bad_attest in (True, "false", 1, None):
                attest_man = _write_manifest(root / f"attest_{type(bad_attest).__name__}.json", manifest_files, upstream_revision_verified=bad_attest)
                with self.assertRaises(BackendError) as ctx_att:
                    verify_local_manifest(
                        snap, attest_man, expected_model_id=DEFAULT_MODEL_ID, expected_revision=DEFAULT_MODEL_REVISION, execution_mode="development", verify_recorded_lfs=False
                    )
                self.assertEqual(ctx_att.exception.code, "manifest_contradictory")

            bad_path_man = _write_manifest(root / "bad_path.json", {"../secret": {"sha256": "0" * 64, "size": 1}})
            with self.assertRaises(BackendError) as ctx_path:
                verify_local_manifest(
                    snap, bad_path_man, expected_model_id=DEFAULT_MODEL_ID, expected_revision=DEFAULT_MODEL_REVISION, execution_mode="development", verify_recorded_lfs=False
                )
            self.assertEqual(ctx_path.exception.code, "manifest_unsafe_path")

            # Optional docs (README.md) accepted when manifested.
            doc_snap = root / "gtr_doc"
            doc_snap.mkdir()
            doc_files = _write_fake_gtr_snapshot(doc_snap, include_readme=True)
            doc_man = _write_manifest(root / "doc_manifest.json", doc_files)
            res_doc = verify_local_manifest(
                doc_snap, doc_man, expected_model_id=DEFAULT_MODEL_ID, expected_revision=DEFAULT_MODEL_REVISION, execution_mode="development", verify_recorded_lfs=False
            )
            self.assertEqual(res_doc["files_verified"], len(REQUIRED_GTR_FILES) + 1)

    def test_create_local_manifest_deterministic_write_once_and_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snap = root / "gtr"
            snap.mkdir()
            _write_fake_gtr_snapshot(snap)
            out1 = root / "m1.json"
            out2 = root / "m2.json"

            summary = create_local_manifest(
                snap,
                out1,
                model_id=DEFAULT_MODEL_ID,
                model_revision=DEFAULT_MODEL_REVISION,
                execution_mode="development",
                verify_recorded_lfs=False,
            )
            self.assertTrue(summary["created"])
            self.assertFalse(summary["research_ready"])
            self.assertFalse(summary["upstream_revision_verified"])
            self.assertEqual(out1.stat().st_mode & 0o777, 0o600)
            create_local_manifest(
                snap,
                out2,
                model_id=DEFAULT_MODEL_ID,
                model_revision=DEFAULT_MODEL_REVISION,
                execution_mode="development",
                verify_recorded_lfs=False,
            )
            self.assertEqual(out1.read_bytes(), out2.read_bytes())

            # Roundtrip into verify_local_manifest
            ver = verify_local_manifest(
                snap,
                out1,
                expected_model_id=DEFAULT_MODEL_ID,
                expected_revision=DEFAULT_MODEL_REVISION,
                execution_mode="development",
                verify_recorded_lfs=False,
            )
            self.assertTrue(ver["verified"])
            self.assertEqual(ver["entries_sha256"], summary["entries_sha256"])

            # Research mode create refuses noncanonical ID, unapproved rev, and policy overrides.
            with self.assertRaises(BackendError) as ctx_cmid:
                create_local_manifest(
                    snap, root / "alias.json", model_id="gtr-t5-base", model_revision=DEFAULT_MODEL_REVISION, execution_mode="research"
                )
            self.assertEqual(ctx_cmid.exception.code, "unapproved_research_model_id")

            with self.assertRaises(BackendError) as ctx_crev:
                create_local_manifest(
                    snap, root / "badrev.json", model_id=DEFAULT_MODEL_ID, model_revision="0" * 40, execution_mode="research"
                )
            self.assertEqual(ctx_crev.exception.code, "unapproved_research_model_revision")

            with self.assertRaises(BackendError) as ctx_covr:
                create_local_manifest(
                    snap, root / "covr.json", model_id=DEFAULT_MODEL_ID, model_revision=DEFAULT_MODEL_REVISION, execution_mode="research", verify_recorded_lfs=False
                )
            self.assertEqual(ctx_covr.exception.code, "research_policy_override_refused")

            # Write-once refuses overwrite
            with self.assertRaises(BackendError) as ctx_exists:
                create_local_manifest(
                    snap, out1, model_id=DEFAULT_MODEL_ID, model_revision=DEFAULT_MODEL_REVISION, execution_mode="development", verify_recorded_lfs=False
                )
            self.assertEqual(ctx_exists.exception.code, "manifest_output_exists")
            self.assertEqual(ctx_exists.exception.http_status, 2)

            # Output inside model_dir refused
            with self.assertRaises(BackendError) as ctx_inside:
                create_local_manifest(
                    snap, snap / "manifest.json", model_id=DEFAULT_MODEL_ID, model_revision=DEFAULT_MODEL_REVISION, execution_mode="development", verify_recorded_lfs=False
                )
            self.assertEqual(ctx_inside.exception.code, "manifest_inside_model_dir")
            self.assertEqual(ctx_inside.exception.http_status, 2)

            # Invalid revision rejected before writing
            with self.assertRaises(BackendError) as ctx_rev:
                create_local_manifest(
                    snap, root / "m_bad.json", model_id=DEFAULT_MODEL_ID, model_revision="main", execution_mode="development", verify_recorded_lfs=False
                )
            self.assertEqual(ctx_rev.exception.code, "invalid_model_revision")
            self.assertFalse((root / "m_bad.json").exists())

    def test_symlink_and_filesystem_policy_dir_fd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # 1. Symlinked snapshot root directory
            real_snap = root / "real_gtr"
            real_snap.mkdir()
            files = _write_fake_gtr_snapshot(real_snap)
            sym_root = root / "sym_gtr"
            sym_root.symlink_to(real_snap)
            man = _write_manifest(root / "man.json", files)
            with self.assertRaises(BackendError) as c_root:
                verify_local_manifest(
                    sym_root, man, expected_model_id=DEFAULT_MODEL_ID, expected_revision=DEFAULT_MODEL_REVISION, execution_mode="development", verify_recorded_lfs=False
                )
            self.assertEqual(c_root.exception.code, "symlink_refused")

            # 2. Review defect 2: symlinked 2_Dense/ subdirectory MUST fail in both manifest & structure checks.
            dense_snap = root / "dense_sym"
            dense_snap.mkdir()
            dense_files = _write_fake_gtr_snapshot(dense_snap)
            real_dense = root / "outside_dense"
            (dense_snap / "2_Dense").rename(real_dense)
            (dense_snap / "2_Dense").symlink_to(real_dense)
            dense_man = _write_manifest(root / "dense_man.json", dense_files)
            with self.assertRaises(BackendError) as c_dir_man:
                verify_local_manifest(
                    dense_snap, dense_man, expected_model_id=DEFAULT_MODEL_ID, expected_revision=DEFAULT_MODEL_REVISION, execution_mode="development", verify_recorded_lfs=False
                )
            self.assertEqual(c_dir_man.exception.code, "symlink_refused")
            with self.assertRaises(BackendError) as c_dir_str:
                verify_gtr_snapshot_structure(dense_snap)
            self.assertEqual(c_dir_str.exception.code, "symlink_refused")

            # 3. Symlinked leaf file
            leaf_snap = root / "leaf_sym"
            leaf_snap.mkdir()
            leaf_files = _write_fake_gtr_snapshot(leaf_snap)
            outside_spiece = root / "outside_spiece"
            outside_spiece.write_bytes((leaf_snap / "spiece.model").read_bytes())
            (leaf_snap / "spiece.model").unlink()
            (leaf_snap / "spiece.model").symlink_to(outside_spiece)
            leaf_man = _write_manifest(root / "leaf_man.json", leaf_files)
            with self.assertRaises(BackendError) as c_leaf:
                verify_local_manifest(
                    leaf_snap, leaf_man, expected_model_id=DEFAULT_MODEL_ID, expected_revision=DEFAULT_MODEL_REVISION, execution_mode="development", verify_recorded_lfs=False
                )
            self.assertEqual(c_leaf.exception.code, "symlink_refused")

            # 4. Symlinked manifest leaf AND symlinked manifest parent directory
            sym_man = root / "sym_man.json"
            sym_man.symlink_to(man)
            with self.assertRaises(BackendError) as c_mleaf:
                verify_local_manifest(
                    real_snap, sym_man, expected_model_id=DEFAULT_MODEL_ID, expected_revision=DEFAULT_MODEL_REVISION, execution_mode="development", verify_recorded_lfs=False
                )
            self.assertEqual(c_mleaf.exception.code, "symlink_refused")

            real_mdir = root / "real_mdir"
            real_mdir.mkdir()
            in_mdir = _write_manifest(real_mdir / "m.json", files)
            sym_mdir = root / "sym_mdir"
            sym_mdir.symlink_to(real_mdir)
            with self.assertRaises(BackendError) as c_mparent:
                verify_local_manifest(
                    real_snap, sym_mdir / in_mdir.name, expected_model_id=DEFAULT_MODEL_ID, expected_revision=DEFAULT_MODEL_REVISION, execution_mode="development", verify_recorded_lfs=False
                )
            self.assertEqual(c_mparent.exception.code, "symlink_refused")

            # 5. Symlinked or unexpected 3_Normalize directory
            norm_sym_snap = root / "norm_sym"
            norm_sym_snap.mkdir()
            _write_fake_gtr_snapshot(norm_sym_snap)
            (norm_sym_snap / "3_Normalize").symlink_to(real_dense)
            with self.assertRaises(BackendError) as c_nsym:
                verify_gtr_snapshot_structure(norm_sym_snap)
            self.assertEqual(c_nsym.exception.code, "symlink_refused")

            norm_dir_snap = root / "norm_dir"
            norm_dir_snap.mkdir()
            _write_fake_gtr_snapshot(norm_dir_snap)
            (norm_dir_snap / "3_Normalize").mkdir()
            with self.assertRaises(BackendError) as c_ndir:
                verify_gtr_snapshot_structure(norm_dir_snap)
            self.assertEqual(c_ndir.exception.code, "model_unexpected_directory")

            # 6. Platform missing O_NOFOLLOW fails closed
            with mock.patch.object(os, "O_NOFOLLOW", None, create=True):
                with self.assertRaises(BackendError) as c_unsup:
                    verify_gtr_snapshot_structure(real_snap)
                self.assertEqual(c_unsup.exception.code, "filesystem_unsupported")

            # 7. Special entry (FIFO) inside snapshot refused
            if hasattr(os, "mkfifo"):
                fifo_snap = root / "fifo_snap"
                fifo_snap.mkdir()
                fifo_files = _write_fake_gtr_snapshot(fifo_snap)
                os.mkfifo(fifo_snap / "pipe")
                fifo_man = _write_manifest(root / "fifo_man.json", fifo_files)
                with self.assertRaises(BackendError) as c_fifo:
                    verify_local_manifest(
                        fifo_snap, fifo_man, expected_model_id=DEFAULT_MODEL_ID, expected_revision=DEFAULT_MODEL_REVISION, execution_mode="development", verify_recorded_lfs=False
                    )
                self.assertEqual(c_fifo.exception.code, "model_entry_unsupported")

    def test_strict_architecture_validation_defects_and_bool_as_int(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base_mod = [dict(spec) for spec in EXPECTED_GTR_MODULE_SPECS]

            # Review defect 3: wrong Dense module path + extra malformed 5th module entry
            wrong_path_mod = [dict(x) for x in base_mod]
            wrong_path_mod[2]["path"] = "other_dense"
            extra_mod = [*base_mod, {"idx": 4, "name": "4", "path": "extra", "type": "bad.Module"}]
            bool_idx_mod = [dict(x) for x in base_mod]
            bool_idx_mod[1]["idx"] = True
            extra_key_mod = [dict(x) for x in base_mod]
            extra_key_mod[0]["unexpected"] = "x"

            defaults = _default_gtr_file_bytes()
            cases: list[tuple[str, dict[str, bytes], int, str]] = [
                ("wrong_dense_path", {"modules.json": json.dumps(wrong_path_mod).encode()}, 512, "model_modules_mismatch"),
                ("extra_fifth_module", {"modules.json": json.dumps(extra_mod).encode()}, 512, "model_modules_mismatch"),
                ("bool_idx_module", {"modules.json": json.dumps(bool_idx_mod).encode()}, 512, "model_modules_mismatch"),
                ("extra_key_module", {"modules.json": json.dumps(extra_key_mod).encode()}, 512, "model_modules_mismatch"),
                (
                    "bool_d_model",
                    {"config.json": json.dumps({**json.loads(defaults["config.json"]), "d_model": True}).encode()},
                    512,
                    "model_config_mismatch",
                ),
                (
                    "wrong_torch_dtype",
                    {"config.json": json.dumps({**json.loads(defaults["config.json"]), "torch_dtype": "bfloat16"}).encode()},
                    512,
                    "model_config_mismatch",
                ),
                (
                    "bad_cst_json",
                    {"config_sentence_transformers.json": json.dumps({"note": "missing"}).encode()},
                    512,
                    "model_config_mismatch",
                ),
                (
                    "sbert_seq_mismatch_below_caller",
                    {"sentence_bert_config.json": json.dumps({"max_seq_length": 256, "do_lower_case": False}).encode()},
                    128,
                    "model_seq_length_mismatch",
                ),
                (
                    "sbert_bool_seq",
                    {"sentence_bert_config.json": json.dumps({"max_seq_length": True, "do_lower_case": False}).encode()},
                    1,
                    "model_seq_length_mismatch",
                ),
                (
                    "pooling_int_as_bool",
                    {"1_Pooling/config.json": json.dumps({**json.loads(defaults["1_Pooling/config.json"]), "pooling_mode_mean_tokens": 1}).encode()},
                    512,
                    "model_pooling_mismatch",
                ),
                (
                    "dense_bias_int",
                    {"2_Dense/config.json": json.dumps({**json.loads(defaults["2_Dense/config.json"]), "bias": 0}).encode()},
                    512,
                    "model_dense_mismatch",
                ),
                (
                    "dense_wrong_activation",
                    {"2_Dense/config.json": json.dumps({**json.loads(defaults["2_Dense/config.json"]), "activation_function": "torch.nn.Tanh"}).encode()},
                    512,
                    "model_dense_mismatch",
                ),
                (
                    "tok_wrong_class",
                    {"tokenizer_config.json": json.dumps({**json.loads(defaults["tokenizer_config.json"]), "tokenizer_class": "BertTokenizer"}).encode()},
                    512,
                    "model_tokenizer_mismatch",
                ),
                (
                    "stm_missing_extra_id",
                    {"special_tokens_map.json": json.dumps({**json.loads(defaults["special_tokens_map.json"]), "additional_special_tokens": ["<extra_id_0>"]}).encode()},
                    512,
                    "model_tokenizer_mismatch",
                ),
            ]
            for label, ov, max_seq, code in cases:
                with self.subTest(case=label):
                    snap = root / label
                    snap.mkdir()
                    _write_fake_gtr_snapshot(snap, overrides=ov)
                    with self.assertRaises(BackendError) as ctx:
                        verify_gtr_snapshot_structure(snap, expected_dim=EXPECTED_DIMENSION, max_seq_length=max_seq)
                    self.assertEqual(ctx.exception.code, code)

    def test_hub_snapshot_resolution_mode_gating_and_missing_runtime_dep(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "hub"
            snap = cache / "snapshots" / DEFAULT_MODEL_REVISION
            snap.mkdir(parents=True)
            _write_fake_gtr_snapshot(snap)

            # Research mode refuses Hub cache layout (allow_hub_cache=False).
            with self.assertRaises(BackendError) as ctx_hub:
                resolve_local_snapshot_dir(cache, DEFAULT_MODEL_REVISION, allow_hub_cache=False)
            self.assertEqual(ctx_hub.exception.code, "model_revision_missing")

            # Development mode permits Hub cache layout.
            self.assertEqual(resolve_local_snapshot_dir(cache, DEFAULT_MODEL_REVISION, allow_hub_cache=True), snap)

            cfg = _make_config(
                execution_mode="development",
                backend="sentence-transformers",
                allow_synthetic=False,
                cache_dir=str(cache),
            )
            be = SentenceTransformerBackend(cfg)
            with mock.patch.dict(sys.modules, {"torch": None, "sentence_transformers": None}):
                with self.assertRaises(BackendError) as ctx:
                    be.load()
            self.assertEqual(ctx.exception.code, "missing_runtime_dependency")

    def test_mps_unavailable_and_sentence_transformer_research_mode_with_stub(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snap = root / "gtr"
            snap.mkdir()
            files = _write_fake_gtr_snapshot(snap)
            man = _write_manifest(
                root / "manifest.json",
                files,
                upstream_provenance_status="matched_recorded_hf_lfs_digests",
            )

            fake_torch = types.SimpleNamespace(
                backends=types.SimpleNamespace(mps=types.SimpleNamespace(is_available=lambda: False)),
                float32="fp32",
                float16="fp16",
                bfloat16="bf16",
                set_num_threads=lambda n: None,
            )
            fake_st = types.SimpleNamespace(SentenceTransformer=object)
            cfg_mps = _make_config(
                execution_mode="development",
                backend="sentence-transformers",
                allow_synthetic=False,
                cache_dir=str(snap),
                device="mps",
            )
            be_mps = SentenceTransformerBackend(cfg_mps)
            with mock.patch.dict(sys.modules, {"torch": fake_torch, "sentence_transformers": fake_st}):
                with self.assertRaises(BackendError) as ctx:
                    be_mps.load()
            self.assertEqual(ctx.exception.code, "mps_unavailable")

            calls: list[int] = []

            class _FakeCtx:
                def __enter__(self) -> None:
                    return None

                def __exit__(self, *args: object) -> None:
                    return None

            class _FakeModel:
                def __init__(self, path: str, **kwargs: object) -> None:
                    self.path = path
                    self.kwargs = kwargs
                    self.max_seq_length = EXPECTED_MAX_SEQ_LENGTH
                    self.moved: tuple[object, object] | None = None
                    self.dim = EXPECTED_DIMENSION
                    self.tokenizer = lambda texts, add_special_tokens, truncation: {
                        "input_ids": [[1] * (len(t.split()) + 1) for t in texts]
                    }

                def to(self, device: object, dtype: object) -> None:
                    self.moved = (device, dtype)

                def eval(self) -> None:
                    return None

                def get_sentence_embedding_dimension(self) -> int:
                    return self.dim

                def encode(self, chunk: list[str], batch_size: int, normalize_embeddings: bool, **kw: object) -> list[list[float]]:
                    calls.append(len(chunk))
                    _ = (batch_size, normalize_embeddings, kw)
                    return [[1.0] + [0.0] * (EXPECTED_DIMENSION - 1) for _ in chunk]

            fake_torch_ok = types.SimpleNamespace(
                backends=types.SimpleNamespace(mps=types.SimpleNamespace(is_available=lambda: False)),
                float32="fp32",
                float16="fp16",
                bfloat16="bf16",
                set_num_threads=lambda n: None,
                inference_mode=lambda: _FakeCtx(),
            )
            cfg_res = EmbeddingConfig(
                execution_mode="research",
                auth_mode="bearer",
                api_key=TEST_KEY,
                backend="sentence-transformers",
                cache_dir=str(snap),
                manifest_path=str(man),
                encode_batch_size=2,
                max_seq_length=6,
                truncation_policy="truncate",
            )
            be_res = SentenceTransformerBackend(cfg_res)
            with mock.patch.dict(backends_mod.EXPECTED_GTR_LFS_DIGESTS, _fake_lfs_digests(files), clear=True):
                with mock.patch.dict(sys.modules, {"torch": fake_torch_ok, "sentence_transformers": types.SimpleNamespace(SentenceTransformer=_FakeModel)}):
                    with mock.patch.dict(os.environ, {}, clear=False):
                        be_res.load()
                        self.assertEqual(os.environ.get("HF_HUB_OFFLINE"), "1")
                        self.assertEqual(os.environ.get("TRANSFORMERS_OFFLINE"), "1")
                    info = be_res.info()
                    self.assertTrue(info.manifest_verified)
                    self.assertTrue(info.research_ready)
                    self.assertEqual(info.local_file_integrity, "verified")
                    self.assertEqual(info.manifest_completeness, "complete")
                    self.assertEqual(info.model_source_provenance, "matched_recorded_hf_lfs_digests")
                    self.assertFalse(info.upstream_revision_verified)
                    self.assertEqual(be_res._model.kwargs["trust_remote_code"], False)
                    self.assertEqual(be_res._model.kwargs["local_files_only"], True)
                    self.assertEqual(be_res._model.moved, ("cpu", "fp32"))
                    res = be_res.encode(["a b", "c d", "e f g h i j k"])
            self.assertEqual(calls, [2, 1])
            self.assertEqual(len(res.vectors), 3)
            self.assertEqual(res.truncated_count, 1)
            self.assertEqual(res.prompt_tokens, 3 + 3 + 6)

            # Dimension mismatch from loaded model fails closed
            class _WrongDimModel(_FakeModel):
                def get_sentence_embedding_dimension(self) -> int:
                    return 384

            cfg_dev = _make_config(
                execution_mode="development",
                backend="sentence-transformers",
                allow_synthetic=False,
                cache_dir=str(snap),
            )
            be_bad = SentenceTransformerBackend(cfg_dev)
            with mock.patch.dict(
                sys.modules,
                {"torch": fake_torch_ok, "sentence_transformers": types.SimpleNamespace(SentenceTransformer=_WrongDimModel)},
            ):
                with self.assertRaises(BackendError) as ctx:
                    be_bad.load()
            self.assertEqual(ctx.exception.code, "model_dimension_mismatch")

    def test_truncation_policy_truncate_vs_error(self) -> None:
        long_text = " ".join(["tok"] * 20)
        cfg_trunc = _make_config(max_seq_length=5, truncation_policy="truncate")
        be_trunc = SyntheticDeterministicBackend(cfg_trunc)
        be_trunc.load()
        res = be_trunc.encode([long_text, "short"])
        self.assertEqual(res.truncated_count, 1)
        self.assertEqual(res.prompt_tokens, 5 + 2)

        cfg_err = _make_config(max_seq_length=5, truncation_policy="error")
        be_err = SyntheticDeterministicBackend(cfg_err)
        be_err.load()
        with self.assertRaises(BackendError) as ctx:
            be_err.encode([long_text])
        self.assertEqual(ctx.exception.code, "input_too_many_tokens")
        self.assertEqual(ctx.exception.http_status, 400)


class LiveLoopbackHttpTest(unittest.TestCase, _LiveServerMixin):
    def test_health_ready_models_headers_and_embeddings(self) -> None:
        cfg = _make_config(auth_mode="bearer", api_key=TEST_KEY, model_aliases=("gtr-t5-base",))
        _, _, logs, port = self._start_server(cfg)

        st, hdrs, raw = self._raw_request(port, "GET", "/health")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["status"], "ok")
        self.assertNotIn("access-control-allow-origin", hdrs)

        st, _, raw = self._raw_request(port, "GET", "/ready")
        self.assertEqual(st, 200)
        ready = json.loads(raw)
        self.assertEqual(ready["status"], "ready")
        self.assertEqual(ready["execution_mode"], "development")
        self.assertTrue(ready["synthetic_only"])
        self.assertEqual(ready["model_revision"], DEFAULT_MODEL_REVISION)
        self.assertEqual(ready["effective_normalization"], "l2_normalized_synthetic")
        self.assertEqual(ready["local_file_integrity"], "not_applicable_synthetic")
        self.assertEqual(ready["manifest_completeness"], "not_applicable_synthetic")
        self.assertEqual(ready["model_source_provenance"], "synthetic_fixture")
        self.assertFalse(ready["upstream_revision_verified"])
        self.assertFalse(ready["manifest_verified"])
        self.assertEqual(ready["max_http_concurrency"], 16)

        st, _, _ = self._raw_request(port, "GET", "/v1/models")
        self.assertEqual(st, 401)
        st, _, raw = self._raw_request(port, "GET", "/v1/models", headers={"Authorization": f"Bearer {TEST_KEY}"})
        self.assertEqual(st, 200)
        ids = [m["id"] for m in json.loads(raw)["data"]]
        self.assertEqual(ids, [DEFAULT_MODEL_ID, "gtr-t5-base"])

        st, _, raw = self._raw_request(
            port,
            "GET",
            "/v1/models/sentence-transformers%2Fgtr-t5-base",
            headers={"Authorization": f"Bearer {TEST_KEY}"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["id"], DEFAULT_MODEL_ID)

        st, _, _ = self._raw_request(
            port,
            "GET",
            "/v1/models/nonexistent-model",
            headers={"Authorization": f"Bearer {TEST_KEY}"},
        )
        self.assertEqual(st, 404)

        payload = json.dumps(
            {"model": DEFAULT_MODEL_ID, "input": ["alpha", "beta", "gamma"], "user": USER_TAG}
        ).encode("utf-8")
        hdrs_in = {"Authorization": f"Bearer {TEST_KEY}", "Content-Type": "application/json"}
        st1, rh1, raw1 = self._raw_request(port, "POST", "/v1/embeddings", body=payload, headers=hdrs_in)
        st2, _, raw2 = self._raw_request(port, "POST", "/v1/embeddings", body=payload, headers=hdrs_in)
        self.assertEqual((st1, st2), (200, 200))
        self.assertEqual(raw1, raw2)
        self.assertEqual(rh1["x-ml1-synthetic-backend"], "true")
        self.assertEqual(rh1["x-ml1-execution-mode"], "development")
        self.assertEqual(rh1["x-ml1-model-revision"], DEFAULT_MODEL_REVISION)
        self.assertEqual(rh1["x-ml1-embedding-dim"], str(EXPECTED_DIMENSION))
        self.assertEqual(rh1["x-ml1-effective-normalization"], "l2_normalized_synthetic")
        self.assertEqual(rh1["x-ml1-requested-dtype"], "float32")
        self.assertEqual(rh1["x-ml1-manifest-verified"], "false")
        self.assertAlmostEqual(float(rh1["x-ml1-norm-min"]), 1.0, places=4)
        self.assertAlmostEqual(float(rh1["x-ml1-norm-max"]), 1.0, places=4)
        self.assertEqual(rh1["cache-control"], "no-store")
        self.assertEqual(rh1["x-content-type-options"], "nosniff")

        body1 = json.loads(raw1)
        self.assertEqual([item["index"] for item in body1["data"]], [0, 1, 2])
        for item in body1["data"]:
            vec = item["embedding"]
            self.assertEqual(len(vec), EXPECTED_DIMENSION)
            self.assertAlmostEqual(math.sqrt(sum(x * x for x in vec)), 1.0, places=5)

        rev_payload = json.dumps({"model": DEFAULT_MODEL_ID, "input": ["gamma", "alpha"]}).encode("utf-8")
        st3, _, raw3 = self._raw_request(port, "POST", "/v1/embeddings", body=rev_payload, headers=hdrs_in)
        self.assertEqual(st3, 200)
        body3 = json.loads(raw3)
        self.assertEqual(body3["data"][0]["embedding"], body1["data"][2]["embedding"])
        self.assertEqual(body3["data"][1]["embedding"], body1["data"][0]["embedding"])

        b64_payload = json.dumps(
            {"model": DEFAULT_MODEL_ID, "input": ["alpha"], "encoding_format": "base64"}
        ).encode("utf-8")
        st4, rh4, raw4 = self._raw_request(port, "POST", "/v1/embeddings", body=b64_payload, headers=hdrs_in)
        self.assertEqual(st4, 200)
        b64_vec = struct.unpack(f"<{EXPECTED_DIMENSION}f", base64.b64decode(json.loads(raw4)["data"][0]["embedding"]))
        for a, b in zip(b64_vec, body1["data"][0]["embedding"]):
            self.assertAlmostEqual(a, b, places=5)

        log_rec = logs.wait_for_request_id(rh4["x-request-id"])
        self.assertIsNotNone(log_rec.get("norm_min"))
        self.assertIs(log_rec.get("manifest_verified"), False)
        logs_text = json.dumps(logs.snapshot())
        for forbidden in ("alpha", "beta", "gamma", USER_TAG, TEST_KEY, '"embedding"'):
            self.assertNotIn(forbidden, logs_text)

    def test_auth_rejections_and_privacy_on_errors(self) -> None:
        cfg = _make_config(auth_mode="bearer", api_key=TEST_KEY)
        _, _, logs, port = self._start_server(cfg)
        body = json.dumps({"model": DEFAULT_MODEL_ID, "input": DOC_MARKER, "user": USER_TAG, "bad_key": 1}).encode()

        for auth_hdr in (None, "Basic abcdef", f"Bearer {OTHER_KEY}"):
            hdrs = {"Content-Type": "application/json"}
            if auth_hdr is not None:
                hdrs["Authorization"] = auth_hdr
            st, _, _ = self._raw_request(port, "POST", "/v1/embeddings", body=body, headers=hdrs)
            self.assertEqual(st, 401)

        st, rh, raw = self._raw_request(
            port,
            "POST",
            "/v1/embeddings",
            body=body,
            headers={"Authorization": f"Bearer {TEST_KEY}", "Content-Type": "application/json"},
        )
        self.assertEqual(st, 400)
        logs.wait_for_request_id(rh["x-request-id"])
        combined = raw.decode("utf-8") + json.dumps(logs.snapshot())
        for secret in (DOC_MARKER, USER_TAG, TEST_KEY, OTHER_KEY):
            self.assertNotIn(secret, combined)

    def test_http_guardrails(self) -> None:
        cfg = _make_config(max_request_bytes=512)
        _, _, _, port = self._start_server(cfg)
        valid = json.dumps({"model": DEFAULT_MODEL_ID, "input": "hello"}).encode()

        st, _, _ = self._raw_request(port, "POST", "/v1/embeddings", body=valid, headers={"Content-Type": "text/plain"})
        self.assertEqual(st, 415)

        st, _, _ = self._raw_request(
            port,
            "POST",
            "/v1/embeddings",
            body=valid,
            headers={"Content-Type": "application/json", "Transfer-Encoding": "chunked"},
            raw_content_length="10",
        )
        self.assertEqual(st, 400)

        st, _, _ = self._raw_request(
            port,
            "POST",
            "/v1/embeddings",
            body=b"x" * 600,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 413)

        st, hdrs, _ = self._raw_request(port, "GET", "/v1/embeddings")
        self.assertEqual(st, 405)
        self.assertEqual(hdrs.get("allow"), "POST")

        st, _, _ = self._raw_request(port, "GET", "/does-not-exist")
        self.assertEqual(st, 404)

        with socket.create_connection(("127.0.0.1", port), timeout=3.0) as s:
            s.sendall(b"POST /v1/embeddings HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n\r\n")
            resp1 = s.recv(4096)
        self.assertIn(b"411", resp1.splitlines()[0])
        with socket.create_connection(("127.0.0.1", port), timeout=3.0) as s:
            s.sendall(
                b"POST /v1/embeddings HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
                b"Content-Length: 5\r\nContent-Length: 10\r\n\r\nhello"
            )
            resp2 = s.recv(4096)
        self.assertIn(b"400", resp2.splitlines()[0])

    def test_http_concurrency_keeps_health_and_ready_responsive(self) -> None:
        entered = threading.Event()
        release = threading.Event()

        def _slow(_n: int) -> None:
            entered.set()
            release.wait(timeout=2.0)

        cfg = _make_config(max_http_concurrency=1, max_concurrency=1, acquire_timeout_s=0.1)
        _, _, _, port = self._start_server(cfg, backend=SyntheticDeterministicBackend(cfg, encode_hook=_slow))
        body = json.dumps({"model": DEFAULT_MODEL_ID, "input": "slow"}).encode()
        hdrs = {"Content-Type": "application/json"}
        res_one: list[int] = []

        t1 = threading.Thread(target=lambda: res_one.append(self._raw_request(port, "POST", "/v1/embeddings", body=body, headers=hdrs)[0]))
        t1.start()
        self.assertTrue(entered.wait(timeout=2.0))

        # Second HTTP call is rejected immediately with http_overloaded, while /health and /ready stay 200.
        st_over, _, raw_over = self._raw_request(port, "POST", "/v1/embeddings", body=body, headers=hdrs)
        st_health, _, _ = self._raw_request(port, "GET", "/health")
        st_ready, _, raw_ready = self._raw_request(port, "GET", "/ready")
        release.set()
        t1.join(timeout=2.0)
        self.assertFalse(t1.is_alive())

        self.assertEqual(res_one, [200])
        self.assertEqual(st_over, 503)
        self.assertEqual(json.loads(raw_over)["error"]["code"], "http_overloaded")
        self.assertEqual(st_health, 200)
        self.assertEqual(st_ready, 200)
        self.assertEqual(json.loads(raw_ready)["active_http_requests"], 1)

    def test_bounded_load_lock_and_graceful_shutdown_drain(self) -> None:
        load_entered = threading.Event()
        load_release = threading.Event()

        class _SlowLoadBackend(SyntheticDeterministicBackend):
            def load(self) -> None:
                load_entered.set()
                load_release.wait(timeout=2.0)
                super().load()

        cfg_load = _make_config(load_mode="lazy", acquire_timeout_s=0.05)
        svc_load = EmbeddingService(cfg_load, _SlowLoadBackend(cfg_load), logger=PrivacyLogger(sink=lambda _r: None))
        t_load = threading.Thread(target=svc_load.ensure_loaded)
        t_load.start()
        self.assertTrue(load_entered.wait(timeout=2.0))
        with self.assertRaises(BackendError) as ctx_wait:
            svc_load.ensure_loaded()
        self.assertEqual(ctx_wait.exception.code, "model_loading")
        load_release.set()
        t_load.join(timeout=2.0)

        # Graceful drain waits for active inference before closing backend.
        events: list[str] = []
        inf_entered = threading.Event()
        inf_release = threading.Event()

        class _DrainBackend(SyntheticDeterministicBackend):
            def close(self) -> None:
                events.append("closed")
                super().close()

        def _hook(_n: int) -> None:
            events.append("encode_start")
            inf_entered.set()
            inf_release.wait(timeout=2.0)
            events.append("encode_end")

        cfg_drain = _make_config(shutdown_grace_s=2.0)
        svc_drain = EmbeddingService(cfg_drain, _DrainBackend(cfg_drain, encode_hook=_hook), logger=PrivacyLogger(sink=lambda _r: None))
        svc_drain.ensure_loaded()
        payload = json.dumps({"model": DEFAULT_MODEL_ID, "input": "drain-me"}).encode()
        req_done = threading.Event()

        def _run_req() -> None:
            svc_drain.handle_embeddings(payload)
            req_done.set()

        t_req = threading.Thread(target=_run_req)
        t_req.start()
        self.assertTrue(inf_entered.wait(timeout=2.0))
        t_shut = threading.Thread(target=svc_drain.shutdown)
        t_shut.start()
        t_shut.join(timeout=0.05)
        self.assertTrue(t_shut.is_alive())
        self.assertNotIn("closed", events)
        inf_release.set()
        t_req.join(timeout=2.0)
        t_shut.join(timeout=2.0)
        self.assertFalse(t_req.is_alive())
        self.assertFalse(t_shut.is_alive())
        self.assertTrue(req_done.is_set())
        self.assertEqual(events, ["encode_start", "encode_end", "closed"])

    def test_lazy_single_flight_and_failed_load_stays_503(self) -> None:
        load_calls = 0
        lock = threading.Lock()
        load_started = threading.Event()
        load_release = threading.Event()

        class _CountingBackend(SyntheticDeterministicBackend):
            def load(self) -> None:
                nonlocal load_calls
                load_started.set()
                load_release.wait(timeout=2.0)
                with lock:
                    load_calls += 1
                super().load()

        cfg = _make_config(load_mode="lazy", max_concurrency=2)
        _, _, _, port = self._start_server(cfg, backend=_CountingBackend(cfg), eager_load=False)
        body = json.dumps({"model": DEFAULT_MODEL_ID, "input": "concurrent"}).encode()
        statuses: list[int] = []
        status_lock = threading.Lock()

        def _hit() -> None:
            s, _, _ = self._raw_request(port, "POST", "/v1/embeddings", body=body, headers={"Content-Type": "application/json"})
            with status_lock:
                statuses.append(s)

        threads = [threading.Thread(target=_hit) for _ in range(3)]
        for t in threads:
            t.start()
        self.assertTrue(load_started.wait(timeout=2.0))
        load_release.set()
        for t in threads:
            t.join(timeout=3.0)
            self.assertFalse(t.is_alive())
        self.assertEqual(statuses, [200, 200, 200])
        self.assertEqual(load_calls, 1)

        # Failed lazy load is cached and NOT retried on every request.
        fail_calls = 0

        class _FailOnceBackend(SyntheticDeterministicBackend):
            def load(self) -> None:
                nonlocal fail_calls
                fail_calls += 1
                raise BackendError("model_dir_missing", "Missing dir", http_status=503)

        cfg_fail = _make_config(load_mode="lazy")
        _, _, _, port_fail = self._start_server(cfg_fail, backend=_FailOnceBackend(cfg_fail), eager_load=False)
        st1, _, r1 = self._raw_request(port_fail, "POST", "/v1/embeddings", body=body, headers={"Content-Type": "application/json"})
        st2, _, r2 = self._raw_request(port_fail, "POST", "/v1/embeddings", body=body, headers={"Content-Type": "application/json"})
        self.assertEqual((st1, st2), (503, 503))
        self.assertEqual(json.loads(r1)["error"]["code"], "model_dir_missing")
        self.assertEqual(json.loads(r2)["error"]["code"], "model_dir_missing")
        self.assertEqual(fail_calls, 1)

    def test_privacy_logger_drops_disallowed_and_keeps_v2_scalars(self) -> None:
        records: list[dict[str, object]] = []
        logger = PrivacyLogger(sink=records.append)
        logger.log(
            event="http_request",
            status=200,
            execution_mode="research",
            manifest_verified=True,
            effective_normalization="l2_normalized_by_pipeline_and_encode",
            norm_min=0.999999,
            norm_max=1.000001,
            input=DOC_MARKER,
            user=USER_TAG,
            authorization=f"Bearer {TEST_KEY}",
            api_key=TEST_KEY,
            embedding=[0.1, 0.2],
            traceback="secret trace",
        )
        self.assertEqual(len(records), 1)
        rec = records[0]
        self.assertEqual(rec["execution_mode"], "research")
        self.assertTrue(rec["manifest_verified"])
        self.assertEqual(rec["effective_normalization"], "l2_normalized_by_pipeline_and_encode")
        self.assertAlmostEqual(float(rec["norm_min"]), 0.999999, places=6)
        for dropped in ("input", "user", "authorization", "api_key", "embedding", "traceback"):
            self.assertNotIn(dropped, rec)
        rendered = json.dumps(rec)
        for secret in (DOC_MARKER, USER_TAG, TEST_KEY, "secret trace"):
            self.assertNotIn(secret, rendered)

    def test_inference_concurrency_saturation_and_sanitized_errors(self) -> None:
        entered = threading.Event()
        release = threading.Event()

        def _slow(_n: int) -> None:
            entered.set()
            release.wait(timeout=2.0)

        cfg = _make_config(max_http_concurrency=4, max_concurrency=1, acquire_timeout_s=0.1)
        slow_be = SyntheticDeterministicBackend(cfg, encode_hook=_slow)
        _, _, _, port = self._start_server(cfg, backend=slow_be)
        body = json.dumps({"model": DEFAULT_MODEL_ID, "input": "slow"}).encode()
        hdrs = {"Content-Type": "application/json"}
        results: list[int] = []

        t1 = threading.Thread(target=lambda: results.append(self._raw_request(port, "POST", "/v1/embeddings", body=body, headers=hdrs)[0]))
        t1.start()
        self.assertTrue(entered.wait(timeout=2.0))
        st2, _, raw2 = self._raw_request(port, "POST", "/v1/embeddings", body=body, headers=hdrs)
        release.set()
        t1.join(timeout=2.0)
        self.assertFalse(t1.is_alive())
        self.assertEqual(results, [200])
        self.assertEqual(st2, 503)
        self.assertEqual(json.loads(raw2)["error"]["code"], "server_overloaded")

        class _BoomBackend(SyntheticDeterministicBackend):
            def encode(self, texts: object) -> object:  # type: ignore[override]
                raise RuntimeError(f"boom {DOC_MARKER} {TEST_KEY}")

        cfg2 = _make_config(auth_mode="bearer", api_key=TEST_KEY)
        _, _, logs2, port2 = self._start_server(cfg2, backend=_BoomBackend(cfg2))
        st, rh, raw = self._raw_request(
            port2,
            "POST",
            "/v1/embeddings",
            body=json.dumps({"model": DEFAULT_MODEL_ID, "input": DOC_MARKER}).encode(),
            headers={"Authorization": f"Bearer {TEST_KEY}", "Content-Type": "application/json"},
        )
        self.assertEqual(st, 500)
        logs2.wait_for_request_id(rh["x-request-id"])
        combined = raw.decode("utf-8") + json.dumps(logs2.snapshot())
        self.assertNotIn(DOC_MARKER, combined)
        self.assertNotIn(TEST_KEY, combined)
        self.assertNotIn("Traceback", combined)

    def test_backend_mismatch_surfaces_500_without_leaking(self) -> None:
        for kw, code in (
            ({"dimension_override": 384}, "backend_dimension_mismatch"),
            ({"return_count_delta": 1}, "backend_count_mismatch"),
            ({"inject_non_finite": True}, "backend_non_finite"),
            ({"inject_unnormalized": True}, "backend_norm_invalid"),
        ):
            with self.subTest(code=code):
                cfg = _make_config()
                be = SyntheticDeterministicBackend(cfg, **kw)  # type: ignore[arg-type]
                _, _, _, port = self._start_server(cfg, backend=be)
                st, _, raw = self._raw_request(
                    port,
                    "POST",
                    "/v1/embeddings",
                    body=json.dumps({"model": DEFAULT_MODEL_ID, "input": "x"}).encode(),
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(st, 500)
                self.assertEqual(json.loads(raw)["error"]["code"], code)

    def test_truncation_header_cli_subcommands_and_config_precedence(self) -> None:
        cfg = _make_config(max_seq_length=4, truncation_policy="truncate")
        _, _, logs, port = self._start_server(cfg)
        st, hdrs, _ = self._raw_request(
            port,
            "POST",
            "/v1/embeddings",
            body=json.dumps({"model": DEFAULT_MODEL_ID, "input": "one two three four five"}).encode(),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st, 200)
        self.assertEqual(hdrs["x-ml1-truncated-count"], "1")
        trunc_rec = logs.wait_for_request_id(hdrs["x-request-id"])
        self.assertEqual(trunc_rec.get("truncated_count"), 1)

        server_py = str(HERE / "server.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env_file = root / "test.env"
            env_file.write_text(
                "\n".join(
                    [
                        "ML1_EMBED_EXECUTION_MODE=development",
                        "ML1_EMBED_BACKEND=synthetic",
                        "ML1_EMBED_ALLOW_SYNTHETIC=true",
                        "ML1_EMBED_AUTH_MODE=bearer",
                        f"ML1_EMBED_API_KEY={TEST_KEY}",
                        "ML1_EMBED_PORT=8341",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            # Precedence: env-file 8341 < os.environ 8342 < CLI 8343.
            base_env = {k: v for k, v in os.environ.items() if not k.startswith("ML1_EMBED_")}
            p_env = subprocess.run(
                [sys.executable, server_py, "check-config", "--env-file", str(env_file)],
                env={**base_env, "ML1_EMBED_PORT": "8342"},
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_env.returncode, 0, p_env.stdout + p_env.stderr)
            self.assertEqual(json.loads(p_env.stdout)["config"]["port"], 8342)
            self.assertNotIn(TEST_KEY, p_env.stdout)

            p_cli = subprocess.run(
                [sys.executable, server_py, "check-config", "--env-file", str(env_file), "--port", "8343"],
                env={**base_env, "ML1_EMBED_PORT": "8342"},
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_cli.returncode, 0, p_cli.stdout + p_cli.stderr)
            self.assertEqual(json.loads(p_cli.stdout)["config"]["port"], 8343)

            # create-manifest rejects invalid revision (exit 2) and inside-cache-dir (exit 2).
            snap = root / "gtr"
            snap.mkdir()
            _write_fake_gtr_snapshot(snap)
            p_bad_rev = subprocess.run(
                [
                    sys.executable,
                    server_py,
                    "create-manifest",
                    "--cache-dir",
                    str(snap),
                    "--model-revision",
                    "main",
                    "--out",
                    str(root / "bad.json"),
                ],
                env=base_env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_bad_rev.returncode, 2)
            self.assertEqual(json.loads(p_bad_rev.stdout)["error_code"], "invalid_model_revision")

            p_inside = subprocess.run(
                [
                    sys.executable,
                    server_py,
                    "create-manifest",
                    "--cache-dir",
                    str(snap),
                    "--out",
                    str(snap / "inside.json"),
                ],
                env=base_env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_inside.returncode, 2)
            self.assertEqual(json.loads(p_inside.stdout)["error_code"], "manifest_inside_model_dir")

            # create-manifest fails closed on fake bytes (LFS digest mismatch -> exit 1).
            p_lfs = subprocess.run(
                [
                    sys.executable,
                    server_py,
                    "create-manifest",
                    "--cache-dir",
                    str(snap),
                    "--out",
                    str(root / "fake.json"),
                ],
                env=base_env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_lfs.returncode, 1)
            self.assertEqual(json.loads(p_lfs.stdout)["error_code"], "manifest_lfs_provenance_mismatch")
            self.assertFalse((root / "fake.json").exists())

            # Research mode verify-manifest rejects missing manifest (exit 2) and fake LFS (exit 1).
            p_miss_man = subprocess.run(
                [sys.executable, server_py, "verify-manifest", "--env-file", str(env_file), "--cache-dir", str(snap)],
                env=base_env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_miss_man.returncode, 2)
            self.assertEqual(json.loads(p_miss_man.stdout)["error_code"], "manifest_path_required")

            # Offline verify-manifest with .env.example (bearer mode, NO API key) must NOT fail missing_api_key.
            p_no_auth_verify = subprocess.run(
                [
                    sys.executable,
                    server_py,
                    "verify-manifest",
                    "--env-file",
                    str(HERE / ".env.example"),
                    "--cache-dir",
                    str(snap),
                    "--manifest",
                    str(root / "missing.json"),
                ],
                env=base_env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_no_auth_verify.returncode, 1)
            self.assertEqual(json.loads(p_no_auth_verify.stdout)["error_code"], "manifest_missing")

            # Custom non-default model_id is REFUSED in research mode, accepted ONLY in development mode (research_ready=False).
            custom_snap = root / "custom"
            custom_snap.mkdir()
            (custom_snap / "modules.json").write_text("[]", encoding="utf-8")
            (custom_snap / "weights.bin").write_bytes(b"custom-bytes")
            custom_out = root / "custom-manifest.json"
            p_c_res_refused = subprocess.run(
                [
                    sys.executable,
                    server_py,
                    "create-manifest",
                    "--execution-mode",
                    "research",
                    "--cache-dir",
                    str(custom_snap),
                    "--model-id",
                    "gtr-t5-base",
                    "--model-revision",
                    DEFAULT_MODEL_REVISION,
                    "--out",
                    str(custom_out),
                ],
                env=base_env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_c_res_refused.returncode, 2)
            self.assertEqual(json.loads(p_c_res_refused.stdout)["error_code"], "unapproved_research_model_id")

            p_c_ok = subprocess.run(
                [
                    sys.executable,
                    server_py,
                    "create-manifest",
                    "--execution-mode",
                    "development",
                    "--cache-dir",
                    str(custom_snap),
                    "--model-id",
                    "local/test-encoder",
                    "--model-revision",
                    DEFAULT_MODEL_REVISION,
                    "--out",
                    str(custom_out),
                ],
                env=base_env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_c_ok.returncode, 0, p_c_ok.stdout + p_c_ok.stderr)
            c_data = json.loads(p_c_ok.stdout)
            self.assertTrue(c_data["created"])
            self.assertFalse(c_data["research_ready"])

            p_c_dup = subprocess.run(
                [
                    sys.executable,
                    server_py,
                    "create-manifest",
                    "--execution-mode",
                    "development",
                    "--cache-dir",
                    str(custom_snap),
                    "--model-id",
                    "local/test-encoder",
                    "--model-revision",
                    DEFAULT_MODEL_REVISION,
                    "--out",
                    str(custom_out),
                ],
                env=base_env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_c_dup.returncode, 2)
            self.assertEqual(json.loads(p_c_dup.stdout)["error_code"], "manifest_output_exists")

            p_v_res_refused = subprocess.run(
                [
                    sys.executable,
                    server_py,
                    "verify-manifest",
                    "--execution-mode",
                    "research",
                    "--model-id",
                    "local/test-encoder",
                    "--model-revision",
                    DEFAULT_MODEL_REVISION,
                    "--cache-dir",
                    str(custom_snap),
                    "--manifest",
                    str(custom_out),
                ],
                env=base_env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_v_res_refused.returncode, 2)
            self.assertEqual(json.loads(p_v_res_refused.stdout)["error_code"], "unapproved_research_model_id")

            # Verify works in development mode WITHOUT auth_mode=none flag and marks research_ready=False.
            p_v_ok = subprocess.run(
                [
                    sys.executable,
                    server_py,
                    "verify-manifest",
                    "--execution-mode",
                    "development",
                    "--model-id",
                    "local/test-encoder",
                    "--model-revision",
                    DEFAULT_MODEL_REVISION,
                    "--cache-dir",
                    str(custom_snap),
                    "--manifest",
                    str(custom_out),
                ],
                env=base_env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_v_ok.returncode, 0, p_v_ok.stdout + p_v_ok.stderr)
            v_data = json.loads(p_v_ok.stdout)
            self.assertTrue(v_data["verified"])
            self.assertFalse(v_data["research_ready"])
            self.assertFalse(v_data["upstream_revision_verified"])
            self.assertEqual(v_data["model_source_provenance"], "local_manifest_only_unproven")

            p_v_conflict = subprocess.run(
                [
                    sys.executable,
                    server_py,
                    "verify-manifest",
                    "--execution-mode",
                    "development",
                    "--model-id",
                    "local/test-encoder",
                    "--model-revision",
                    DEFAULT_MODEL_REVISION,
                    "--cache-dir",
                    str(custom_snap),
                    "--manifest",
                    str(custom_out),
                    "--manifest-path",
                    str(root / "other.json"),
                ],
                env=base_env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_v_conflict.returncode, 2)
            self.assertEqual(json.loads(p_v_conflict.stdout)["error_code"], "manifest_path_conflict")

            # Serving check-config STILL requires bearer API key when auth_mode=bearer.
            p_serve_auth = subprocess.run(
                [sys.executable, server_py, "check-config", "--env-file", str(HERE / ".env.example")],
                env=base_env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_serve_auth.returncode, 2)
            self.assertEqual(json.loads(p_serve_auth.stdout)["error_code"], "missing_api_key")

            p_bad = subprocess.run(
                [sys.executable, server_py, "check-config", "--env-file", str(env_file), "--host", "0.0.0.0"],
                env=base_env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_bad.returncode, 2)
            self.assertEqual(json.loads(p_bad.stdout)["error_code"], "non_loopback_refused")


if __name__ == "__main__":
    unittest.main()
