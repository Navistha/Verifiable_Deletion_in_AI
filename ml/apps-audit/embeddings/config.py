"""Configuration and fail-closed validation for the local embedding endpoint (ML1 P08b v2).

Python 3.11 standard library only. Never prints or echoes API keys or raw input values.
Default model identity, revision, pipeline structure, and HF API LFS digests were verified
against Hugging Face API metadata on 2027-01-01 (sentence-transformers/gtr-t5-base,
Apache-2.0, English-only, 768-dim, max_seq_length 512, stored FP16).

Precedence (lowest to highest): dataclass defaults < --env-file < shell os.environ < CLI.
"""
from __future__ import annotations

import dataclasses
import math
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

DEFAULT_MODEL_ID = "sentence-transformers/gtr-t5-base"
DEFAULT_MODEL_REVISION = "9801579ce813fb37541e6098dffd17959fffcd6e"
DEFAULT_MODEL_LICENSE = "apache-2.0"
EXPECTED_DIMENSION = 768
EXPECTED_MAX_SEQ_LENGTH = 512
EXPECTED_POOLING = "mean_tokens"

# Exact modules.json verified at revision 9801579ce813fb37541e6098dffd17959fffcd6e.
EXPECTED_GTR_MODULE_SPECS: tuple[dict[str, Any], ...] = (
    {"idx": 0, "name": "0", "path": "", "type": "sentence_transformers.models.Transformer"},
    {"idx": 1, "name": "1", "path": "1_Pooling", "type": "sentence_transformers.models.Pooling"},
    {"idx": 2, "name": "2", "path": "2_Dense", "type": "sentence_transformers.models.Dense"},
    {"idx": 3, "name": "3", "path": "3_Normalize", "type": "sentence_transformers.models.Normalize"},
)
EXPECTED_MODULES: tuple[str, ...] = tuple(spec["type"] for spec in EXPECTED_GTR_MODULE_SPECS)

# All 12 runtime-loading files required for safetensors-only loading of gtr-t5-base
# (excludes duplicate pytorch_model.bin files, convert-gtr.ipynb, and convert_to_fp16.py).
REQUIRED_GTR_FILES: tuple[str, ...] = (
    "1_Pooling/config.json",
    "2_Dense/config.json",
    "2_Dense/model.safetensors",
    "config.json",
    "config_sentence_transformers.json",
    "model.safetensors",
    "modules.json",
    "sentence_bert_config.json",
    "special_tokens_map.json",
    "spiece.model",
    "tokenizer.json",
    "tokenizer_config.json",
)
OPTIONAL_GTR_DOC_FILES: frozenset[str] = frozenset({".gitattributes", "README.md"})

# Verified Hugging Face API LFS SHA-256 digests and sizes at revision 9801579ce8... (2027-01-01).
# Matching these checks consistency with recorded API metadata; it is NOT a signed provenance proof.
EXPECTED_GTR_LFS_DIGESTS: dict[str, tuple[str, int]] = {
    "2_Dense/model.safetensors": (
        "3d370013b5e62231ecbdf20827d3a69db443dd3542469eecea2c25c11f2a8024",
        2359416,
    ),
    "model.safetensors": (
        "09fb3d444f67e758ee202396e36971d94d6da970f0283fd21b9c1348f361bcb4",
        219268776,
    ),
    "spiece.model": (
        "d60acb128cf7b7f2536e8f38a5b18a05535c9e14c7a355904270e15b0945ea86",
        791656,
    ),
}

# Single approved research-profile identity registry: binds canonical model_id AND immutable
# revision together with required artifacts, architecture expectations, and recorded LFS digests.
APPROVED_RESEARCH_MODELS: dict[tuple[str, str], dict[str, Any]] = {
    (DEFAULT_MODEL_ID, DEFAULT_MODEL_REVISION): {
        "manifest_scope": "complete_gtr_t5_base_safetensors_v1",
        "license": DEFAULT_MODEL_LICENSE,
        "dimension": EXPECTED_DIMENSION,
        "max_seq_length": EXPECTED_MAX_SEQ_LENGTH,
        "required_files": REQUIRED_GTR_FILES,
        "optional_doc_files": OPTIONAL_GTR_DOC_FILES,
        "expected_lfs_digests": EXPECTED_GTR_LFS_DIGESTS,
        "pipeline_has_normalize_module": True,
    },
}
APPROVED_RESEARCH_MODEL_IDS: frozenset[str] = frozenset(mid for mid, _rev in APPROVED_RESEARCH_MODELS)


def approved_research_spec(model_id: str, model_revision: str) -> dict[str, Any] | None:
    """Return the approved research-profile specification ONLY for an exact canonical pair."""
    return APPROVED_RESEARCH_MODELS.get((model_id, model_revision))

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8340
ML1_PORT_BLOCK = (8300, 8399)
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MIN_API_KEY_CHARS = 32
MAX_API_KEY_CHARS = 512

VALID_EXECUTION_MODES = frozenset({"research", "development"})
VALID_AUTH_MODES = frozenset({"none", "bearer"})
VALID_BACKENDS = frozenset({"sentence-transformers", "synthetic"})
VALID_DEVICES = frozenset({"cpu", "mps"})
VALID_DTYPES = frozenset({"float32", "float16", "bfloat16"})
VALID_LOAD_MODES = frozenset({"eager", "lazy"})
VALID_TRUNCATION_POLICIES = frozenset({"truncate", "error"})

MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
ALIAS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
REVISION_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
HOST_RE = re.compile(r"^[A-Za-z0-9.:-]+$")
CONTROL_OR_WS_RE = re.compile(r"[\s\x00-\x1f\x7f]")

ENV_PREFIX = "ML1_EMBED_"


class ConfigError(ValueError):
    """Raised when configuration fails closed validation; carries a fixed code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.safe_message = message


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_strict_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _parse_bool(raw: object, *, field: str) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        low = raw.strip().lower()
        if low in {"1", "true", "yes", "on"}:
            return True
        if low in {"0", "false", "no", "off"}:
            return False
    raise ConfigError("invalid_boolean", f"Invalid boolean for {field}")


def _parse_int(raw: object, *, field: str) -> int:
    if _is_strict_int(raw):
        return int(raw)  # type: ignore[arg-type]
    if isinstance(raw, str):
        text = raw.strip()
        if re.fullmatch(r"-?[0-9]+", text):
            return int(text)
    raise ConfigError("invalid_integer", f"Invalid integer for {field}")


def _parse_float(raw: object, *, field: str) -> float:
    if _is_strict_number(raw):
        return float(raw)  # type: ignore[arg-type]
    if isinstance(raw, str):
        text = raw.strip()
        try:
            parsed = float(text)
        except ValueError as exc:
            raise ConfigError("invalid_number", f"Invalid number for {field}") from exc
        if math.isfinite(parsed):
            return parsed
    raise ConfigError("invalid_number", f"Invalid finite number for {field}")


def _parse_aliases(raw: object) -> tuple[str, ...]:
    if raw is None or raw == "":
        return ()
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",") if part.strip()]
    elif isinstance(raw, (list, tuple)):
        items = []
        for entry in raw:
            if not isinstance(entry, str):
                raise ConfigError("invalid_alias", "Model alias must be a string")
            text = entry.strip()
            if text:
                items.append(text)
    else:
        raise ConfigError("invalid_alias", "Model aliases must be a comma-separated string or sequence")
    seen: set[str] = set()
    ordered: list[str] = []
    for item in items:
        if not ALIAS_RE.fullmatch(item) or ".." in item:
            raise ConfigError("invalid_alias", "Model alias contains unsupported characters")
        if item not in seen:
            seen.add(item)
            ordered.append(item)
    return tuple(ordered)


def is_loopback_host(host: str) -> bool:
    return host.strip().lower() in LOOPBACK_HOSTS


@dataclasses.dataclass(frozen=True)
class EmbeddingConfig:
    """Validated runtime configuration for the local embedding endpoint."""

    execution_mode: str = "research"
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    allow_non_loopback: bool = False
    auth_mode: str = "bearer"
    api_key: str | None = dataclasses.field(default=None, repr=False)
    backend: str = "sentence-transformers"
    allow_synthetic: bool = False
    model_id: str = DEFAULT_MODEL_ID
    model_revision: str = DEFAULT_MODEL_REVISION
    model_aliases: tuple[str, ...] = ()
    expected_dimension: int = EXPECTED_DIMENSION
    max_seq_length: int = EXPECTED_MAX_SEQ_LENGTH
    cache_dir: str = "shared/ml1/models/gtr-t5-base"
    manifest_path: str | None = None
    offline_mode: bool = True
    allow_online_download: bool = False
    device: str = "cpu"
    dtype: str = "float32"
    load_mode: str = "eager"
    normalize_embeddings: bool = True
    cpu_threads: int = 4
    deterministic: bool = False
    truncation_policy: str = "truncate"
    max_batch_size: int = 64
    encode_batch_size: int = 8
    max_input_chars: int = 8192
    max_total_chars: int = 65536
    max_request_bytes: int = 1048576
    max_http_concurrency: int = 16
    max_concurrency: int = 1
    acquire_timeout_s: float = 5.0
    request_timeout_s: float = 30.0
    shutdown_grace_s: float = 5.0
    max_user_chars: int = 256
    created_unix: int = 1741268397  # 2025-03-06T13:39:57Z (HF lastModified for pinned revision)

    def __post_init__(self) -> None:
        self.validate()

    @property
    def is_approved_research_model(self) -> bool:
        return approved_research_spec(self.model_id, self.model_revision) is not None

    @property
    def pipeline_has_normalize_module(self) -> bool | None:
        if self.backend == "sentence-transformers" and self.model_id == DEFAULT_MODEL_ID:
            return True
        return None

    @property
    def effective_normalization(self) -> str:
        if self.backend == "synthetic":
            return "l2_normalized_synthetic" if self.normalize_embeddings else "unnormalized_synthetic"
        if self.model_id == DEFAULT_MODEL_ID:
            return (
                "l2_normalized_by_pipeline_and_encode"
                if self.normalize_embeddings
                else "l2_normalized_by_pipeline_only"
            )
        return "requested_l2_encode_pipeline_unknown" if self.normalize_embeddings else "pipeline_dependent_unknown"

    def validate(self) -> None:
        if self.execution_mode not in VALID_EXECUTION_MODES:
            raise ConfigError("invalid_execution_mode", "execution_mode must be 'research' or 'development'")
        if not isinstance(self.host, str) or not HOST_RE.fullmatch(self.host.strip()):
            raise ConfigError("invalid_host", "host must be a valid hostname or IP literal")
        if not isinstance(self.allow_non_loopback, bool):
            raise ConfigError("invalid_boolean", "allow_non_loopback must be boolean")
        if not _is_strict_int(self.port) or not (1024 <= self.port <= 65535):
            raise ConfigError("invalid_port", "port must be an integer in [1024, 65535]")
        if self.auth_mode not in VALID_AUTH_MODES:
            raise ConfigError("invalid_auth_mode", "auth_mode must be 'none' or 'bearer'")

        if self.auth_mode == "bearer":
            if not isinstance(self.api_key, str):
                raise ConfigError("missing_api_key", "auth_mode='bearer' requires api_key")
            if len(self.api_key) < MIN_API_KEY_CHARS or len(self.api_key) > MAX_API_KEY_CHARS:
                raise ConfigError(
                    "invalid_api_key_length",
                    f"api_key length must be in [{MIN_API_KEY_CHARS}, {MAX_API_KEY_CHARS}]",
                )
            if CONTROL_OR_WS_RE.search(self.api_key):
                raise ConfigError("invalid_api_key_chars", "api_key must not contain whitespace or control chars")
        elif self.api_key is not None and self.api_key != "":
            raise ConfigError("unexpected_api_key", "api_key must be empty when auth_mode='none'")

        if not is_loopback_host(self.host):
            if not self.allow_non_loopback:
                raise ConfigError(
                    "non_loopback_refused",
                    "Non-loopback host binding is refused unless allow_non_loopback=True",
                )
            if self.auth_mode != "bearer":
                raise ConfigError(
                    "non_loopback_requires_auth",
                    "Non-loopback binding requires auth_mode='bearer' with a >=32-char api_key",
                )

        if self.backend not in VALID_BACKENDS:
            raise ConfigError("invalid_backend", "backend must be 'sentence-transformers' or 'synthetic'")
        if not isinstance(self.allow_synthetic, bool):
            raise ConfigError("invalid_boolean", "allow_synthetic must be boolean")
        if self.backend == "synthetic":
            if self.execution_mode == "research":
                raise ConfigError(
                    "synthetic_refused_in_research_mode",
                    "Synthetic backend is forbidden when execution_mode='research'",
                )
            if not self.allow_synthetic:
                raise ConfigError(
                    "synthetic_backend_refused",
                    "Synthetic backend requires explicit allow_synthetic=True",
                )

        if not isinstance(self.model_id, str) or not MODEL_ID_RE.fullmatch(self.model_id) or ".." in self.model_id:
            raise ConfigError("invalid_model_id", "model_id is malformed")
        if not isinstance(self.model_revision, str) or not REVISION_SHA_RE.fullmatch(self.model_revision):
            raise ConfigError(
                "invalid_model_revision",
                "model_revision must be an immutable 40-character lowercase hex SHA",
            )
        if not isinstance(self.model_aliases, tuple):
            raise ConfigError("invalid_alias", "model_aliases must be a tuple of strings")
        for alias in self.model_aliases:
            if not isinstance(alias, str) or not ALIAS_RE.fullmatch(alias) or ".." in alias:
                raise ConfigError("invalid_alias", "Model alias contains unsupported characters")

        if not _is_strict_int(self.expected_dimension) or not (1 <= self.expected_dimension <= 8192):
            raise ConfigError("invalid_dimension", "expected_dimension must be an integer in [1, 8192]")
        if not _is_strict_int(self.max_seq_length) or not (1 <= self.max_seq_length <= 8192):
            raise ConfigError("invalid_max_seq_length", "max_seq_length must be an integer in [1, 8192]")
        if self.backend == "sentence-transformers" and self.model_id == DEFAULT_MODEL_ID:
            if self.expected_dimension != EXPECTED_DIMENSION:
                raise ConfigError(
                    "dimension_mismatch",
                    f"{DEFAULT_MODEL_ID} requires expected_dimension={EXPECTED_DIMENSION}",
                )
            if self.max_seq_length > EXPECTED_MAX_SEQ_LENGTH:
                raise ConfigError(
                    "max_seq_length_exceeded",
                    f"{DEFAULT_MODEL_ID} max_seq_length cannot exceed {EXPECTED_MAX_SEQ_LENGTH}",
                )

        if not isinstance(self.cache_dir, str) or not self.cache_dir.strip() or "\x00" in self.cache_dir:
            raise ConfigError("invalid_cache_dir", "cache_dir must be a non-empty path string")
        if self.manifest_path is not None:
            if not isinstance(self.manifest_path, str) or not self.manifest_path.strip() or "\x00" in self.manifest_path:
                raise ConfigError("invalid_manifest_path", "manifest_path must be a non-empty path string")

        for bfield in ("offline_mode", "allow_online_download", "normalize_embeddings", "deterministic"):
            if not isinstance(getattr(self, bfield), bool):
                raise ConfigError("invalid_boolean", f"{bfield} must be boolean")

        # Pinned gtr-t5-base ends with 3_Normalize; normalize_embeddings=False cannot disable it.
        if (
            self.backend == "sentence-transformers"
            and self.model_id == DEFAULT_MODEL_ID
            and not self.normalize_embeddings
        ):
            raise ConfigError(
                "normalization_fixed_by_pipeline",
                f"{DEFAULT_MODEL_ID} includes a final 3_Normalize L2 module; normalize_embeddings must remain True",
            )

        if self.execution_mode == "research":
            if self.model_id not in APPROVED_RESEARCH_MODEL_IDS:
                raise ConfigError(
                    "unapproved_research_model_id",
                    "execution_mode='research' requires an approved canonical model_id (aliases belong in model_aliases)",
                )
            if approved_research_spec(self.model_id, self.model_revision) is None:
                raise ConfigError(
                    "unapproved_research_model_revision",
                    "execution_mode='research' requires the approved immutable model_revision for this model_id",
                )
            if not self.offline_mode or self.allow_online_download:
                raise ConfigError(
                    "online_refused_in_research_mode",
                    "execution_mode='research' requires offline_mode=True and allow_online_download=False",
                )
            if self.manifest_path is None:
                raise ConfigError(
                    "manifest_required_in_research_mode",
                    "execution_mode='research' requires manifest_path for complete verified model evidence",
                )
        elif not self.offline_mode and not self.allow_online_download:
            raise ConfigError(
                "online_download_refused",
                "offline_mode=False is refused unless allow_online_download=True",
            )

        if self.device not in VALID_DEVICES:
            raise ConfigError("invalid_device", "device must be 'cpu' or 'mps'")
        if self.dtype not in VALID_DTYPES:
            raise ConfigError("invalid_dtype", "dtype must be 'float32', 'float16', or 'bfloat16'")
        if self.load_mode not in VALID_LOAD_MODES:
            raise ConfigError("invalid_load_mode", "load_mode must be 'eager' or 'lazy'")
        if self.truncation_policy not in VALID_TRUNCATION_POLICIES:
            raise ConfigError("invalid_truncation_policy", "truncation_policy must be 'truncate' or 'error'")

        if not _is_strict_int(self.cpu_threads) or not (1 <= self.cpu_threads <= 64):
            raise ConfigError("invalid_cpu_threads", "cpu_threads must be in [1, 64]")
        if not _is_strict_int(self.max_batch_size) or not (1 <= self.max_batch_size <= 256):
            raise ConfigError("invalid_max_batch_size", "max_batch_size must be in [1, 256]")
        if not _is_strict_int(self.encode_batch_size) or not (1 <= self.encode_batch_size <= self.max_batch_size):
            raise ConfigError("invalid_encode_batch_size", "encode_batch_size must be in [1, max_batch_size]")
        if not _is_strict_int(self.max_input_chars) or not (1 <= self.max_input_chars <= 100_000):
            raise ConfigError("invalid_max_input_chars", "max_input_chars must be in [1, 100000]")
        if not _is_strict_int(self.max_total_chars) or not (self.max_input_chars <= self.max_total_chars <= 1_000_000):
            raise ConfigError("invalid_max_total_chars", "max_total_chars must be in [max_input_chars, 1000000]")
        if not _is_strict_int(self.max_request_bytes) or not (256 <= self.max_request_bytes <= 16 * 1024 * 1024):
            raise ConfigError("invalid_max_request_bytes", "max_request_bytes must be in [256, 16777216]")
        if not _is_strict_int(self.max_concurrency) or not (1 <= self.max_concurrency <= 16):
            raise ConfigError("invalid_max_concurrency", "max_concurrency must be in [1, 16]")
        if not _is_strict_int(self.max_http_concurrency) or not (self.max_concurrency <= self.max_http_concurrency <= 128):
            raise ConfigError(
                "invalid_max_http_concurrency",
                "max_http_concurrency must be an integer in [max_concurrency, 128]",
            )
        if not _is_strict_number(self.acquire_timeout_s) or not (0.0 < float(self.acquire_timeout_s) <= 300.0):
            raise ConfigError("invalid_acquire_timeout_s", "acquire_timeout_s must be in (0, 300]")
        if not _is_strict_number(self.request_timeout_s) or not (0.0 < float(self.request_timeout_s) <= 300.0):
            raise ConfigError("invalid_request_timeout_s", "request_timeout_s must be in (0, 300]")
        if not _is_strict_number(self.shutdown_grace_s) or not (0.0 < float(self.shutdown_grace_s) <= 60.0):
            raise ConfigError("invalid_shutdown_grace_s", "shutdown_grace_s must be in (0, 60]")
        if not _is_strict_int(self.max_user_chars) or not (1 <= self.max_user_chars <= 1024):
            raise ConfigError("invalid_max_user_chars", "max_user_chars must be in [1, 1024]")
        if not _is_strict_int(self.created_unix) or self.created_unix < 0:
            raise ConfigError("invalid_created_unix", "created_unix must be a non-negative integer")

    @property
    def accepted_model_ids(self) -> frozenset[str]:
        return frozenset((self.model_id, *self.model_aliases))

    @property
    def port_in_ml1_block(self) -> bool:
        return ML1_PORT_BLOCK[0] <= self.port <= ML1_PORT_BLOCK[1]

    def resolve_cache_dir(self, repo_root: Path | None = None) -> Path:
        raw = Path(self.cache_dir)
        if raw.is_absolute():
            return raw
        if repo_root is None:
            return Path.cwd() / raw
        base = repo_root.resolve()
        candidate = base / raw
        try:
            os.path.normpath(str(candidate))
            # Check relative containment without following a symlink leaf so symlink_refused triggers later.
            rel_check = Path(os.path.abspath(str(candidate))).relative_to(base)
            _ = rel_check
        except ValueError as exc:
            raise ConfigError("cache_dir_escapes_root", "Relative cache_dir must stay inside repository root") from exc
        return Path(os.path.abspath(str(candidate)))

    def safe_summary(self) -> dict[str, Any]:
        """Sanitized metadata dict suitable for /ready, check-config, and logs (zero secrets)."""
        return {
            "execution_mode": self.execution_mode,
            "host": self.host,
            "port": self.port,
            "loopback_only": is_loopback_host(self.host),
            "port_in_ml1_block": self.port_in_ml1_block,
            "allow_non_loopback": self.allow_non_loopback,
            "auth_mode": self.auth_mode,
            "api_key_set": bool(self.api_key),
            "backend": self.backend,
            "synthetic_only": self.backend == "synthetic",
            "model_id": self.model_id,
            "model_revision": self.model_revision,
            "approved_research_model": self.is_approved_research_model,
            "model_aliases": list(self.model_aliases),
            "expected_dimension": self.expected_dimension,
            "max_seq_length": self.max_seq_length,
            "pooling": EXPECTED_POOLING,
            "requested_normalize_embeddings": self.normalize_embeddings,
            "pipeline_has_normalize_module": self.pipeline_has_normalize_module,
            "effective_normalization": self.effective_normalization,
            "offline_mode": self.offline_mode,
            "device": self.device,
            "requested_dtype": self.dtype,
            "load_mode": self.load_mode,
            "cpu_threads": self.cpu_threads,
            "deterministic": self.deterministic,
            "truncation_policy": self.truncation_policy,
            "max_batch_size": self.max_batch_size,
            "encode_batch_size": self.encode_batch_size,
            "max_input_chars": self.max_input_chars,
            "max_total_chars": self.max_total_chars,
            "max_request_bytes": self.max_request_bytes,
            "max_http_concurrency": self.max_http_concurrency,
            "max_concurrency": self.max_concurrency,
            "acquire_timeout_s": float(self.acquire_timeout_s),
            "request_timeout_s": float(self.request_timeout_s),
            "shutdown_grace_s": float(self.shutdown_grace_s),
            "manifest_configured": self.manifest_path is not None,
        }


def parse_env_text(text: str) -> dict[str, str]:
    """Parse simple KEY=VALUE env file lines without executing shell code or echoing values."""
    parsed: dict[str, str] = {}
    for line_no, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ConfigError("invalid_env_line", f"Malformed env line {line_no}")
        key, val = line.split("=", 1)
        key = key.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ConfigError("invalid_env_key", f"Invalid env key at line {line_no}")
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {"'", '"'}:
            val = val[1:-1]
        parsed[key] = val
    return parsed


def config_from_env(env: Mapping[str, str] | None = None, *, overrides: Mapping[str, Any] | None = None) -> EmbeddingConfig:
    """Build and validate EmbeddingConfig from environment variables plus explicit overrides."""
    src: Mapping[str, str] = os.environ if env is None else env
    kw: dict[str, Any] = {}

    def get(name: str) -> str | None:
        return src.get(ENV_PREFIX + name)

    str_fields = {
        "EXECUTION_MODE": "execution_mode",
        "HOST": "host",
        "AUTH_MODE": "auth_mode",
        "BACKEND": "backend",
        "MODEL_ID": "model_id",
        "MODEL_REVISION": "model_revision",
        "CACHE_DIR": "cache_dir",
        "DEVICE": "device",
        "DTYPE": "dtype",
        "LOAD_MODE": "load_mode",
        "TRUNCATION_POLICY": "truncation_policy",
    }
    for env_key, attr in str_fields.items():
        val = get(env_key)
        if val is not None and val != "":
            kw[attr] = val.strip()

    api_key = get("API_KEY")
    if api_key is not None and api_key != "":
        kw["api_key"] = api_key
    manifest = get("MANIFEST_PATH")
    if manifest is not None and manifest.strip() != "":
        kw["manifest_path"] = manifest.strip()
    aliases = get("MODEL_ALIASES")
    if aliases is not None:
        kw["model_aliases"] = _parse_aliases(aliases)

    bool_fields = {
        "ALLOW_NON_LOOPBACK": "allow_non_loopback",
        "ALLOW_SYNTHETIC": "allow_synthetic",
        "OFFLINE_MODE": "offline_mode",
        "ALLOW_ONLINE_DOWNLOAD": "allow_online_download",
        "NORMALIZE": "normalize_embeddings",
        "DETERMINISTIC": "deterministic",
    }
    for env_key, attr in bool_fields.items():
        val = get(env_key)
        if val is not None and val != "":
            kw[attr] = _parse_bool(val, field=ENV_PREFIX + env_key)

    int_fields = {
        "PORT": "port",
        "EXPECTED_DIMENSION": "expected_dimension",
        "MAX_SEQ_LENGTH": "max_seq_length",
        "CPU_THREADS": "cpu_threads",
        "MAX_BATCH_SIZE": "max_batch_size",
        "ENCODE_BATCH_SIZE": "encode_batch_size",
        "MAX_INPUT_CHARS": "max_input_chars",
        "MAX_TOTAL_CHARS": "max_total_chars",
        "MAX_REQUEST_BYTES": "max_request_bytes",
        "MAX_HTTP_CONCURRENCY": "max_http_concurrency",
        "MAX_CONCURRENCY": "max_concurrency",
        "MAX_USER_CHARS": "max_user_chars",
    }
    for env_key, attr in int_fields.items():
        val = get(env_key)
        if val is not None and val != "":
            kw[attr] = _parse_int(val, field=ENV_PREFIX + env_key)

    float_fields = {
        "ACQUIRE_TIMEOUT_S": "acquire_timeout_s",
        "REQUEST_TIMEOUT_S": "request_timeout_s",
        "SHUTDOWN_GRACE_S": "shutdown_grace_s",
    }
    for env_key, attr in float_fields.items():
        val = get(env_key)
        if val is not None and val != "":
            kw[attr] = _parse_float(val, field=ENV_PREFIX + env_key)

    if overrides:
        for key, val in overrides.items():
            if val is not None:
                if key == "model_aliases":
                    kw[key] = _parse_aliases(val)
                else:
                    kw[key] = val

    return EmbeddingConfig(**kw)
