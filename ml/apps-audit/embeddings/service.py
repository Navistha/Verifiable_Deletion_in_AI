"""Thread-safe local HTTP service and privacy-enforcing logger (ML1 P08b v2).

Python 3.11 standard library only. Separates HTTP request concurrency from bounded
inference concurrency, bounds lock waits during lazy initialization, drains active
inference requests before backend teardown, and emits allowlist-only JSON metadata logs.
"""
from __future__ import annotations

import datetime
import hmac
import http.server
import json
import socket
import sys
import threading
import time
import urllib.parse
import uuid
from collections.abc import Callable
from typing import Any, TextIO

from backends import BackendError, EmbeddingBackend
from config import EmbeddingConfig
from protocol import (
    ProtocolError,
    build_embeddings_response,
    build_model_object,
    build_models_list_response,
    parse_embeddings_request,
    render_json_bytes,
    validate_vectors,
)

LOG_ALLOWED_KEYS = frozenset(
    {
        "ts_utc",
        "event",
        "request_id",
        "method",
        "path",
        "status",
        "latency_ms",
        "batch_size",
        "input_char_total",
        "prompt_tokens",
        "truncated_count",
        "encoding_format",
        "error_code",
        "load_state",
        "synthetic_only",
        "execution_mode",
        "manifest_verified",
        "effective_normalization",
        "norm_min",
        "norm_max",
    }
)


def utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class PrivacyLogger:
    """Allowlist-only JSON-lines logger guaranteed never to emit text, vectors, or secrets."""

    def __init__(self, stream: TextIO | None = None, sink: Callable[[dict[str, Any]], None] | None = None) -> None:
        self._stream = sys.stderr if stream is None else stream
        self._sink = sink
        self._lock = threading.Lock()

    def log(self, **fields: Any) -> None:
        record: dict[str, Any] = {"ts_utc": utc_now_iso()}
        for key, value in fields.items():
            if key in LOG_ALLOWED_KEYS and value is not None:
                record[key] = value
        with self._lock:
            if self._sink is not None:
                self._sink(dict(record))
            else:
                self._stream.write(json.dumps(record, sort_keys=True, ensure_ascii=True) + "\n")
                self._stream.flush()


class EmbeddingService:
    """Thread-safe lifecycle, auth, bounded concurrency, graceful drain, and inference."""

    def __init__(
        self,
        config: EmbeddingConfig,
        backend: EmbeddingBackend,
        logger: PrivacyLogger | None = None,
    ) -> None:
        self.config = config
        self.backend = backend
        self.logger = PrivacyLogger() if logger is None else logger
        self._load_lock = threading.Lock()
        self._cond = threading.Condition()
        self._http_semaphore = threading.BoundedSemaphore(config.max_http_concurrency)
        self._infer_semaphore = threading.BoundedSemaphore(config.max_concurrency)
        self._load_state = "unloaded"
        self._last_error_code: str | None = None
        self._shutting_down = False
        self._active_http = 0
        self._active_inference = 0
        self._closed = False

    def load_state(self) -> tuple[str, str | None]:
        with self._cond:
            return self._load_state, self._last_error_code

    def ensure_loaded(self, *, timeout_s: float | None = None) -> None:
        """Single-flight initialization with bounded lock wait."""
        wait = float(self.config.acquire_timeout_s) if timeout_s is None else float(timeout_s)
        state, err = self.load_state()
        if state == "ready":
            return
        if state == "failed":
            raise BackendError(err or "model_load_failed", "Backend initialization previously failed", http_status=503)
        acquired = self._load_lock.acquire(timeout=wait)
        if not acquired:
            raise BackendError("model_loading", "Model backend initialization is still in progress", http_status=503)
        try:
            with self._cond:
                if self._shutting_down:
                    raise BackendError("shutting_down", "Service is shutting down", http_status=503)
                if self._load_state == "ready":
                    return
                if self._load_state == "failed":
                    raise BackendError(
                        self._last_error_code or "model_load_failed",
                        "Backend initialization previously failed",
                        http_status=503,
                    )
                self._load_state = "loading"
                self._last_error_code = None
            try:
                self.backend.load()
            except BackendError as exc:
                with self._cond:
                    self._load_state = "failed"
                    self._last_error_code = exc.code
                self.logger.log(event="model_load_failed", load_state="failed", error_code=exc.code)
                raise
            except Exception as exc:
                with self._cond:
                    self._load_state = "failed"
                    self._last_error_code = "model_load_unexpected_error"
                self.logger.log(
                    event="model_load_failed",
                    load_state="failed",
                    error_code="model_load_unexpected_error",
                )
                raise BackendError(
                    "model_load_unexpected_error",
                    "Unexpected failure while loading model backend",
                    http_status=503,
                ) from exc
            with self._cond:
                self._load_state = "ready"
                self._last_error_code = None
            info = self.backend.info()
            self.logger.log(
                event="model_ready",
                load_state="ready",
                synthetic_only=info.synthetic_only,
                execution_mode=self.config.execution_mode,
                manifest_verified=info.manifest_verified,
            )
        finally:
            self._load_lock.release()

    def begin_shutdown(self) -> None:
        with self._cond:
            self._shutting_down = True
            self._cond.notify_all()

    def shutdown(self) -> None:
        """Stop accepting new work, drain active inference up to shutdown_grace_s, then close."""
        self.begin_shutdown()
        deadline = time.monotonic() + float(self.config.shutdown_grace_s)
        with self._cond:
            while self._active_inference > 0 or self._load_state == "loading":
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._cond.wait(timeout=remaining)
            if self._closed:
                return
            self._closed = True
            self._load_state = "unloaded"
            remaining_infer = self._active_inference
        if remaining_infer == 0:
            try:
                self.backend.close()
            finally:
                self.logger.log(event="service_shutdown", load_state="unloaded")
        else:
            self.logger.log(
                event="service_shutdown_drain_timeout",
                load_state="unloaded",
                error_code="drain_timeout",
            )

    def try_enter_http(self) -> bool:
        if not self._http_semaphore.acquire(blocking=False):
            return False
        with self._cond:
            self._active_http += 1
        return True

    def leave_http(self) -> None:
        with self._cond:
            self._active_http = max(0, self._active_http - 1)
            self._cond.notify_all()
        self._http_semaphore.release()

    def verify_auth(self, authorization_header: str | None) -> None:
        if self.config.auth_mode == "none":
            return
        if not authorization_header:
            raise ProtocolError(
                http_status=401,
                message="Missing Authorization bearer token.",
                error_type="authentication_error",
                code="missing_api_key",
            )
        parts = authorization_header.strip().split(" ", 1)
        if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
            raise ProtocolError(
                http_status=401,
                message="Invalid Authorization header format; expected Bearer token.",
                error_type="authentication_error",
                code="invalid_auth_header",
            )
        supplied = parts[1].strip().encode("utf-8")
        expected = (self.config.api_key or "").encode("utf-8")
        if not hmac.compare_digest(supplied, expected):
            raise ProtocolError(
                http_status=401,
                message="Invalid bearer token.",
                error_type="authentication_error",
                code="invalid_api_key",
            )

    def readiness_payload(self) -> tuple[int, dict[str, Any]]:
        with self._cond:
            state = self._load_state
            err_code = self._last_error_code
            shutting_down = self._shutting_down
            active_http = self._active_http
            active_infer = self._active_inference
        info = self.backend.info()
        ready = state == "ready" and not shutting_down
        body = {
            "status": "ready" if ready else "not_ready",
            "execution_mode": self.config.execution_mode,
            "load_state": state,
            "shutting_down": shutting_down,
            "error_code": "shutting_down" if shutting_down else err_code,
            "backend_kind": info.backend_kind,
            "synthetic_only": info.synthetic_only,
            "model_id": info.model_id,
            "model_revision": info.model_revision,
            "dimension": info.dimension,
            "max_seq_length": info.max_seq_length,
            "requested_normalize_embeddings": info.requested_normalize_embeddings,
            "pipeline_has_normalize_module": info.pipeline_has_normalize_module,
            "effective_normalization": info.effective_normalization,
            "device": info.device,
            "requested_dtype": info.requested_dtype,
            "offline_mode": info.offline_mode,
            "auth_mode": self.config.auth_mode,
            "load_mode": self.config.load_mode,
            "truncation_policy": self.config.truncation_policy,
            "local_file_integrity": info.local_file_integrity,
            "manifest_completeness": info.manifest_completeness,
            "model_source_provenance": info.model_source_provenance,
            "upstream_revision_verified": info.upstream_revision_verified,
            "manifest_verified": info.manifest_verified,
            "research_ready": info.research_ready,
            "active_http_requests": active_http,
            "active_inference_requests": active_infer,
            "max_http_concurrency": self.config.max_http_concurrency,
            "max_concurrency": self.config.max_concurrency,
        }
        return (200 if ready else 503), body

    def handle_embeddings(self, raw_bytes: bytes) -> tuple[dict[str, Any], dict[str, str], dict[str, Any]]:
        req = parse_embeddings_request(raw_bytes, self.config)
        with self._cond:
            if self._shutting_down:
                raise ProtocolError(
                    http_status=503,
                    message="Service is shutting down.",
                    error_type="server_error",
                    code="shutting_down",
                )
            state = self._load_state
            err_code = self._last_error_code

        if state != "ready":
            if self.config.load_mode == "lazy" and state in {"unloaded", "loading"}:
                try:
                    self.ensure_loaded()
                except BackendError as exc:
                    raise ProtocolError(
                        http_status=exc.http_status,
                        message=exc.safe_message,
                        error_type="server_error",
                        code=exc.code,
                    ) from exc
            else:
                raise ProtocolError(
                    http_status=503,
                    message="Embedding backend is not ready.",
                    error_type="server_error",
                    code=err_code or "backend_not_ready",
                )

        acquired = self._infer_semaphore.acquire(timeout=float(self.config.acquire_timeout_s))
        if not acquired:
            raise ProtocolError(
                http_status=503,
                message="Inference concurrency limit reached; retry later.",
                error_type="server_error",
                code="server_overloaded",
            )
        with self._cond:
            if self._shutting_down:
                self._infer_semaphore.release()
                raise ProtocolError(
                    http_status=503,
                    message="Service is shutting down.",
                    error_type="server_error",
                    code="shutting_down",
                )
            self._active_inference += 1

        try:
            try:
                result = self.backend.encode(req.texts)
            except BackendError as exc:
                err_type = "invalid_request_error" if exc.http_status == 400 else "server_error"
                raise ProtocolError(
                    http_status=exc.http_status,
                    message=exc.safe_message,
                    error_type=err_type,
                    param="input" if exc.http_status == 400 else None,
                    code=exc.code,
                ) from exc

            info = self.backend.info()
            expect_unit = info.effective_normalization in {
                "l2_normalized_by_pipeline_and_encode",
                "l2_normalized_by_pipeline_only",
                "l2_normalized_synthetic",
            }
            validated = validate_vectors(
                result.vectors,
                expected_count=len(req.texts),
                expected_dimension=self.config.expected_dimension,
                expect_unit_norm=expect_unit,
            )
        finally:
            with self._cond:
                self._active_inference = max(0, self._active_inference - 1)
                self._cond.notify_all()
            self._infer_semaphore.release()

        body = build_embeddings_response(
            model_id=self.config.model_id,
            vectors=validated.vectors,
            encoding_format=req.encoding_format,
            prompt_tokens=result.prompt_tokens,
        )
        norm_min_s = f"{validated.norm_min:.6f}"
        norm_max_s = f"{validated.norm_max:.6f}"
        extra_headers = {
            "X-ML1-Execution-Mode": self.config.execution_mode,
            "X-ML1-Model-Revision": info.model_revision,
            "X-ML1-Embedding-Dim": str(info.dimension),
            "X-ML1-Effective-Normalization": info.effective_normalization,
            "X-ML1-Norm-Min": norm_min_s,
            "X-ML1-Norm-Max": norm_max_s,
            "X-ML1-Device": info.device,
            "X-ML1-Requested-Dtype": info.requested_dtype,
            "X-ML1-Truncated-Count": str(result.truncated_count),
            "X-ML1-Manifest-Verified": "true" if info.manifest_verified else "false",
        }
        if info.synthetic_only:
            extra_headers["X-ML1-Synthetic-Backend"] = "true"
        log_meta = {
            "batch_size": len(req.texts),
            "input_char_total": req.input_char_total,
            "prompt_tokens": result.prompt_tokens,
            "truncated_count": result.truncated_count,
            "encoding_format": req.encoding_format,
            "synthetic_only": info.synthetic_only,
            "execution_mode": self.config.execution_mode,
            "manifest_verified": info.manifest_verified,
            "effective_normalization": info.effective_normalization,
            "norm_min": round(validated.norm_min, 6),
            "norm_max": round(validated.norm_max, 6),
        }
        return body, extra_headers, log_meta


class ThreadingEmbeddingServer(http.server.ThreadingHTTPServer):
    """Bounded loopback-first multi-threaded HTTP server (IPv4 or IPv6)."""

    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 16

    def __init__(self, server_address: tuple[str, int], service: EmbeddingService) -> None:
        self.service = service
        if ":" in server_address[0]:
            self.address_family = socket.AF_INET6
        super().__init__(server_address, _EmbeddingRequestHandler)

    def handle_error(self, request: Any, client_address: Any) -> None:
        _ = (request, client_address)
        self.service.logger.log(event="connection_error", error_code="client_socket_error")


class _EmbeddingRequestHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ML1Embeddings/0.2"
    sys_version = ""

    def setup(self) -> None:
        super().setup()
        svc: EmbeddingService = self.server.service  # type: ignore[attr-defined]
        self.connection.settimeout(float(svc.config.request_timeout_s))

    def log_message(self, format: str, *args: Any) -> None:
        _ = (format, args)

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        *,
        request_id: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        raw = render_json_bytes(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Request-Id", request_id)
        self.send_header("Connection", "close")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _read_bounded_body(self, max_bytes: int) -> bytes:
        te_headers = self.headers.get_all("Transfer-Encoding")
        if te_headers:
            raise ProtocolError(
                http_status=400,
                message="Transfer-Encoding is not supported; send a fixed Content-Length.",
                code="transfer_encoding_unsupported",
            )
        cl_headers = self.headers.get_all("Content-Length")
        if not cl_headers:
            raise ProtocolError(
                http_status=411,
                message="Content-Length header is required.",
                code="length_required",
            )
        if len(cl_headers) != 1:
            raise ProtocolError(
                http_status=400,
                message="Multiple Content-Length headers are not permitted.",
                code="invalid_content_length",
            )
        raw_cl = cl_headers[0].strip()
        if not raw_cl.isdigit():
            raise ProtocolError(
                http_status=400,
                message="Content-Length must be a non-negative integer.",
                code="invalid_content_length",
            )
        length = int(raw_cl)
        if length > max_bytes:
            raise ProtocolError(
                http_status=413,
                message=f"Request body exceeds max_request_bytes ({max_bytes}).",
                code="payload_too_large",
            )
        if length == 0:
            return b""
        data = self.rfile.read(length)
        if len(data) != length:
            raise ProtocolError(
                http_status=400,
                message="Request body shorter than Content-Length.",
                code="incomplete_body",
            )
        return data

    def _check_content_type_json(self) -> None:
        raw_ct = self.headers.get("Content-Type", "")
        media_type = raw_ct.split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            raise ProtocolError(
                http_status=415,
                message="Content-Type must be application/json.",
                code="unsupported_media_type",
            )

    def _route_path(self) -> str:
        return urllib.parse.urlsplit(self.path).path

    def _log_path_label(self, path: str) -> str:
        if path in {"/health", "/ready", "/v1/models", "/v1/embeddings"}:
            return path
        if path.startswith("/v1/models/"):
            return "/v1/models/{id}"
        return "/<other>"

    def _dispatch(self, method: str) -> None:
        svc: EmbeddingService = self.server.service  # type: ignore[attr-defined]
        request_id = uuid.uuid4().hex
        start = time.monotonic()
        path = self._route_path()
        log_path = self._log_path_label(path)
        status = 500
        err_code: str | None = None
        extra_log: dict[str, Any] = {}
        entered_http = False
        try:
            # Always keep /health and /ready responsive even under HTTP saturation.
            if path not in {"/health", "/ready"}:
                if not svc.try_enter_http():
                    raise ProtocolError(
                        http_status=503,
                        message="HTTP concurrency limit reached; retry later.",
                        error_type="server_error",
                        code="http_overloaded",
                    )
                entered_http = True

            if path == "/health":
                if method != "GET":
                    raise ProtocolError(http_status=405, message="Method not allowed.", code="method_not_allowed")
                status = 200
                self._send_json(status, {"status": "ok", "service": "ml1-local-embeddings"}, request_id=request_id)
            elif path == "/ready":
                if method != "GET":
                    raise ProtocolError(http_status=405, message="Method not allowed.", code="method_not_allowed")
                status, payload = svc.readiness_payload()
                err_code = payload.get("error_code") if status != 200 else None
                self._send_json(status, payload, request_id=request_id)
            elif path == "/v1/models":
                if method != "GET":
                    raise ProtocolError(http_status=405, message="Method not allowed.", code="method_not_allowed")
                svc.verify_auth(self.headers.get("Authorization"))
                status = 200
                self._send_json(status, build_models_list_response(svc.config), request_id=request_id)
            elif path.startswith("/v1/models/"):
                if method != "GET":
                    raise ProtocolError(http_status=405, message="Method not allowed.", code="method_not_allowed")
                svc.verify_auth(self.headers.get("Authorization"))
                raw_mid = path[len("/v1/models/") :]
                decoded = urllib.parse.unquote(raw_mid)
                if decoded not in svc.config.accepted_model_ids:
                    raise ProtocolError(
                        http_status=404,
                        message="Requested model was not found.",
                        param="model",
                        code="model_not_found",
                    )
                status = 200
                self._send_json(
                    status,
                    build_model_object(decoded, created_unix=svc.config.created_unix),
                    request_id=request_id,
                )
            elif path == "/v1/embeddings":
                if method != "POST":
                    raise ProtocolError(http_status=405, message="Method not allowed.", code="method_not_allowed")
                svc.verify_auth(self.headers.get("Authorization"))
                self._check_content_type_json()
                raw_body = self._read_bounded_body(svc.config.max_request_bytes)
                body, extra_headers, extra_log = svc.handle_embeddings(raw_body)
                status = 200
                self._send_json(status, body, request_id=request_id, extra_headers=extra_headers)
            else:
                raise ProtocolError(http_status=404, message="Endpoint not found.", code="not_found")
        except ProtocolError as exc:
            status = exc.http_status
            err_code = exc.code
            headers = {"Allow": "POST" if path == "/v1/embeddings" else "GET"} if status == 405 else None
            self._send_json(status, exc.to_body(), request_id=request_id, extra_headers=headers)
        except TimeoutError:
            status = 408
            err_code = "request_timeout"
            body = ProtocolError(
                http_status=408,
                message="Request timed out while reading body.",
                error_type="invalid_request_error",
                code="request_timeout",
            ).to_body()
            self._send_json(status, body, request_id=request_id)
        except (BrokenPipeError, ConnectionResetError):
            status = 499
            err_code = "client_disconnected"
        except Exception:
            status = 500
            err_code = "internal_error"
            body = ProtocolError(
                http_status=500,
                message="Internal server error.",
                error_type="server_error",
                code="internal_error",
            ).to_body()
            self._send_json(status, body, request_id=request_id)
        finally:
            if entered_http:
                svc.leave_http()
            latency_ms = round((time.monotonic() - start) * 1000.0, 3)
            svc.logger.log(
                event="http_request",
                request_id=request_id,
                method=method,
                path=log_path,
                status=status,
                latency_ms=latency_ms,
                error_code=err_code,
                **extra_log,
            )

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._dispatch("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._dispatch("DELETE")

    def do_PATCH(self) -> None:  # noqa: N802
        self._dispatch("PATCH")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._dispatch("OPTIONS")
