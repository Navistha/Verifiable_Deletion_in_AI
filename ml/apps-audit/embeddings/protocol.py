"""OpenAI-compatible /v1/embeddings request validation and response formatting (ML1 P08b v2).

Python 3.11 standard library only. Enforces strict JSON parsing (no duplicate keys, no
NaN/Infinity, valid UTF-8, no NUL bytes or lone surrogates), explicit parameter allowlists,
input ordering preservation, IEEE-754 little-endian float32 base64 encoding, finite vector
verification with measured L2-norm stats, and safe OpenAI error envelopes.
"""
from __future__ import annotations

import base64
import dataclasses
import json
import math
import struct
from collections.abc import Sequence
from typing import Any

from config import EmbeddingConfig

ALLOWED_REQUEST_KEYS = frozenset({"input", "model", "encoding_format", "dimensions", "user"})
VALID_ENCODING_FORMATS = frozenset({"float", "base64"})
L2_NORM_TOLERANCE = 1e-3


class ProtocolError(ValueError):
    """Sanitized OpenAI-compatible HTTP error descriptor."""

    def __init__(
        self,
        *,
        http_status: int,
        message: str,
        error_type: str = "invalid_request_error",
        param: str | None = None,
        code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.http_status = http_status
        self.message = message
        self.error_type = error_type
        self.param = param
        self.code = code

    def to_body(self) -> dict[str, Any]:
        return {
            "error": {
                "message": self.message,
                "type": self.error_type,
                "param": self.param,
                "code": self.code,
            }
        }


@dataclasses.dataclass(frozen=True)
class EmbeddingRequest:
    """Validated /v1/embeddings request (raw texts kept internal, never logged)."""

    requested_model: str
    texts: tuple[str, ...]
    encoding_format: str
    dimensions: int | None
    user_present: bool
    input_char_total: int


@dataclasses.dataclass(frozen=True)
class ValidatedVectors:
    """Verified finite vectors plus actual observed L2 norm range."""

    vectors: list[list[float]]
    norm_min: float
    norm_max: float


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ProtocolError(
                http_status=400,
                message="Duplicate JSON key in request body.",
                param=None,
                code="duplicate_key",
            )
        obj[key] = value
    return obj


def _reject_non_finite_constant(token: str) -> None:
    raise ProtocolError(
        http_status=400,
        message="Non-finite JSON constants are not permitted.",
        param=None,
        code="invalid_json_constant",
    )


def parse_json_strict(raw_bytes: bytes) -> Any:
    """Decode strict UTF-8 JSON rejecting duplicate keys and NaN/Infinity constants."""
    if not raw_bytes:
        raise ProtocolError(
            http_status=400,
            message="Request body must be a non-empty JSON object.",
            code="empty_body",
        )
    try:
        text = raw_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise ProtocolError(
            http_status=400,
            message="Request body must be valid UTF-8.",
            code="invalid_utf8",
        ) from exc
    try:
        return json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_non_finite_constant,
        )
    except ProtocolError:
        raise
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise ProtocolError(
            http_status=400,
            message="Request body is not valid JSON.",
            code="invalid_json",
        ) from exc


def _validate_text_item(value: object, *, index: int | None, max_input_chars: int) -> str:
    if not isinstance(value, str):
        raise ProtocolError(
            http_status=400,
            message="Each input element must be a non-empty string.",
            param="input",
            code="invalid_input_type",
        )
    if len(value) == 0:
        raise ProtocolError(
            http_status=400,
            message="Input strings must be non-empty.",
            param="input",
            code="empty_input",
        )
    if "\x00" in value:
        raise ProtocolError(
            http_status=400,
            message="Input strings must not contain NUL bytes.",
            param="input",
            code="nul_byte_in_input",
        )
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise ProtocolError(
            http_status=400,
            message="Input strings must not contain lone surrogate code points.",
            param="input",
            code="invalid_unicode",
        ) from exc
    if len(value) > max_input_chars:
        raise ProtocolError(
            http_status=400,
            message=f"Input item exceeds max_input_chars ({max_input_chars}).",
            param="input",
            code="input_too_long",
        )
    _ = index
    return value


def parse_embeddings_request(raw_bytes: bytes, config: EmbeddingConfig) -> EmbeddingRequest:
    """Parse and strictly validate a POST /v1/embeddings payload."""
    payload = parse_json_strict(raw_bytes)
    if not isinstance(payload, dict):
        raise ProtocolError(
            http_status=400,
            message="Request body must be a JSON object.",
            code="invalid_body_type",
        )

    unknown = sorted(k for k in payload if k not in ALLOWED_REQUEST_KEYS)
    if unknown:
        raise ProtocolError(
            http_status=400,
            message="Request contains unsupported parameter(s).",
            param=unknown[0],
            code="unknown_parameter",
        )

    if "model" not in payload:
        raise ProtocolError(
            http_status=400,
            message="Missing required parameter 'model'.",
            param="model",
            code="missing_model",
        )
    model = payload["model"]
    if not isinstance(model, str) or not model.strip():
        raise ProtocolError(
            http_status=400,
            message="Parameter 'model' must be a non-empty string.",
            param="model",
            code="invalid_model",
        )
    if model not in config.accepted_model_ids:
        raise ProtocolError(
            http_status=400,
            message="Requested model is not served by this endpoint.",
            param="model",
            code="model_not_found",
        )

    if "input" not in payload:
        raise ProtocolError(
            http_status=400,
            message="Missing required parameter 'input'.",
            param="input",
            code="missing_input",
        )
    raw_input = payload["input"]
    texts: list[str]
    if isinstance(raw_input, str):
        texts = [_validate_text_item(raw_input, index=None, max_input_chars=config.max_input_chars)]
    elif isinstance(raw_input, list):
        if len(raw_input) == 0:
            raise ProtocolError(
                http_status=400,
                message="Parameter 'input' array must not be empty.",
                param="input",
                code="empty_input",
            )
        if all(isinstance(x, int) and not isinstance(x, bool) for x in raw_input) or all(
            isinstance(x, list) for x in raw_input
        ):
            raise ProtocolError(
                http_status=400,
                message="Pre-tokenized integer inputs are not supported; pass string or array of strings.",
                param="input",
                code="token_ids_not_supported",
            )
        if len(raw_input) > config.max_batch_size:
            raise ProtocolError(
                http_status=400,
                message=f"Input batch exceeds max_batch_size ({config.max_batch_size}).",
                param="input",
                code="batch_too_large",
            )
        texts = [
            _validate_text_item(item, index=i, max_input_chars=config.max_input_chars)
            for i, item in enumerate(raw_input)
        ]
    else:
        raise ProtocolError(
            http_status=400,
            message="Parameter 'input' must be a string or an array of strings.",
            param="input",
            code="invalid_input_type",
        )

    total_chars = sum(len(t) for t in texts)
    if total_chars > config.max_total_chars:
        raise ProtocolError(
            http_status=400,
            message=f"Total input characters exceed max_total_chars ({config.max_total_chars}).",
            param="input",
            code="total_input_too_long",
        )

    encoding_format = payload.get("encoding_format", "float")
    if not isinstance(encoding_format, str) or encoding_format not in VALID_ENCODING_FORMATS:
        raise ProtocolError(
            http_status=400,
            message="Parameter 'encoding_format' must be 'float' or 'base64'.",
            param="encoding_format",
            code="invalid_encoding_format",
        )

    dimensions: int | None = None
    if "dimensions" in payload and payload["dimensions"] is not None:
        raw_dim = payload["dimensions"]
        if not isinstance(raw_dim, int) or isinstance(raw_dim, bool):
            raise ProtocolError(
                http_status=400,
                message="Parameter 'dimensions' must be an integer.",
                param="dimensions",
                code="invalid_dimensions",
            )
        if raw_dim != config.expected_dimension:
            raise ProtocolError(
                http_status=400,
                message=(
                    f"Model produces fixed {config.expected_dimension}-dimensional vectors; "
                    "dimension reduction is not supported."
                ),
                param="dimensions",
                code="unsupported_dimensions",
            )
        dimensions = raw_dim

    user_present = False
    if "user" in payload and payload["user"] is not None:
        raw_user = payload["user"]
        if not isinstance(raw_user, str):
            raise ProtocolError(
                http_status=400,
                message="Parameter 'user' must be a string.",
                param="user",
                code="invalid_user",
            )
        if len(raw_user) > config.max_user_chars or "\x00" in raw_user:
            raise ProtocolError(
                http_status=400,
                message=f"Parameter 'user' exceeds max_user_chars ({config.max_user_chars}) or contains NUL.",
                param="user",
                code="invalid_user",
            )
        user_present = True

    return EmbeddingRequest(
        requested_model=model,
        texts=tuple(texts),
        encoding_format=encoding_format,
        dimensions=dimensions,
        user_present=user_present,
        input_char_total=total_chars,
    )


def validate_vectors(
    vectors: Sequence[Sequence[float]],
    *,
    expected_count: int,
    expected_dimension: int,
    expect_unit_norm: bool,
) -> ValidatedVectors:
    """Verify count, dimension, finite real floats, and measure actual L2 norm range."""
    if len(vectors) != expected_count or expected_count <= 0:
        raise ProtocolError(
            http_status=500,
            message="Embedding backend returned an unexpected vector count.",
            error_type="server_error",
            code="backend_count_mismatch",
        )
    validated: list[list[float]] = []
    norm_min = math.inf
    norm_max = -math.inf
    for vec in vectors:
        if isinstance(vec, (str, bytes)) or len(vec) != expected_dimension:
            raise ProtocolError(
                http_status=500,
                message="Embedding backend returned an unexpected vector dimension.",
                error_type="server_error",
                code="backend_dimension_mismatch",
            )
        row: list[float] = []
        sq_sum = 0.0
        for value in vec:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ProtocolError(
                    http_status=500,
                    message="Embedding backend returned a non-numeric element.",
                    error_type="server_error",
                    code="backend_non_numeric",
                )
            fval = float(value)
            if not math.isfinite(fval):
                raise ProtocolError(
                    http_status=500,
                    message="Embedding backend returned a non-finite value.",
                    error_type="server_error",
                    code="backend_non_finite",
                )
            row.append(fval)
            sq_sum += fval * fval
        norm = math.sqrt(sq_sum)
        if not math.isfinite(norm):
            raise ProtocolError(
                http_status=500,
                message="Embedding backend returned a vector with non-finite L2 norm.",
                error_type="server_error",
                code="backend_non_finite",
            )
        if expect_unit_norm and abs(norm - 1.0) > L2_NORM_TOLERANCE:
            raise ProtocolError(
                http_status=500,
                message="Embedding backend returned a vector outside unit-norm tolerance.",
                error_type="server_error",
                code="backend_norm_invalid",
            )
        norm_min = min(norm_min, norm)
        norm_max = max(norm_max, norm)
        validated.append(row)
    return ValidatedVectors(vectors=validated, norm_min=norm_min, norm_max=norm_max)


def encode_vector_base64(vector: Sequence[float]) -> str:
    """Pack float values as little-endian IEEE-754 float32 and base64-encode to ASCII."""
    packed = struct.pack(f"<{len(vector)}f", *(float(v) for v in vector))
    return base64.b64encode(packed).decode("ascii")


def build_embeddings_response(
    *,
    model_id: str,
    vectors: Sequence[Sequence[float]],
    encoding_format: str,
    prompt_tokens: int,
) -> dict[str, Any]:
    """Build a strictly OpenAI-compatible POST /v1/embeddings JSON response body."""
    data: list[dict[str, Any]] = []
    for idx, vec in enumerate(vectors):
        encoded: list[float] | str = (
            encode_vector_base64(vec) if encoding_format == "base64" else [float(v) for v in vec]
        )
        data.append(
            {
                "object": "embedding",
                "index": idx,
                "embedding": encoded,
            }
        )
    tokens = max(0, int(prompt_tokens))
    return {
        "object": "list",
        "data": data,
        "model": model_id,
        "usage": {
            "prompt_tokens": tokens,
            "total_tokens": tokens,
        },
    }


def build_models_list_response(config: EmbeddingConfig) -> dict[str, Any]:
    """Build a strictly OpenAI-compatible GET /v1/models response body."""
    ids = [config.model_id, *config.model_aliases]
    return {
        "object": "list",
        "data": [build_model_object(mid, created_unix=config.created_unix) for mid in ids],
    }


def build_model_object(model_id: str, *, created_unix: int) -> dict[str, Any]:
    return {
        "id": model_id,
        "object": "model",
        "created": created_unix,
        "owned_by": "ml1-local",
    }


def render_json_bytes(payload: Any) -> bytes:
    """Serialize compact UTF-8 JSON rejecting NaN/Infinity."""
    return json.dumps(payload, allow_nan=False, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
