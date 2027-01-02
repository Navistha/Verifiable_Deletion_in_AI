"""Opt-in offline real-model validation harness for ML1 P08b (local gtr-t5-base).

Sanitized reusable publication copy derived from the originally executed script
(original SHA-256 recorded in run.yaml; run gtr-t5-base-p08b-001 ran the original
script, not this copy). Differences from the executed original:
- Replaced hardcoded local/temp/artifact paths with CLI arguments and repo-root
  auto-detection (no hardcoded personal or /tmp paths).
- Moved HF_HUB_OFFLINE/TRANSFORMERS_OFFLINE/TOKENIZERS_PARALLELISM mutation out
  of module import scope into run_validation() and child-process env construction.
- Pure calculation, env, stderr-parsing, leak-scanning, and summary-validation
  helpers use the Python 3.11+ standard library only so offline unit tests run
  without torch or sentence-transformers; ML packages import lazily only inside
  run_validation().
- Replaced assert statements with explicit RuntimeError checks, bounded
  build_token_len(max_steps=16), enforced loopback-only host binding, refused
  output paths inside model_dir or overwriting existing files, and reported only
  leak counts/categories (never echoing secrets or input text).
- Recorded script_sha256, timing_method, percentile_method, memory_method, and
  explicit non-leak/output flags in the structured JSON report.

Real-model validation is opt-in and NOT executed by ordinary CI. It uses ONLY
newly generated harmless synthetic sentences: zero app data, zero pilot evidence,
zero real experiment canaries, zero network egress.

Predeclared tolerances (recorded BEFORE observing real-model outputs):
- unit_norm_abs_tol           = 1e-4  (FP32 L2-norm rounding; server guard 1e-3)
- repeated_identical_tol      = 0.0   (exact equality on CPU float32 eval mode)
- single_vs_batch_max_abs_tol = 1e-5  (padding & BLAS associativity in FP32)
- batch_reorder_max_abs_tol   = 1e-5  (same rationale as single-vs-batch)
- duplicate_in_batch_tol      = 0.0   (identical tokens & mask in one batch)
- float_vs_base64_max_abs_tol = 1e-6  (IEEE-754 float64 -> float32 rounding)
- direct_st_vs_endpoint_tol   = 1e-5  (identical weights, CPU float32, eval)
"""
from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
import hashlib
import http.client
import ipaddress
import json
import math
import os
from pathlib import Path
import secrets
import statistics
import struct
import subprocess
import sys
import tempfile
import time
from typing import Any

DEFAULT_MODEL_ID = "sentence-transformers/gtr-t5-base"
DEFAULT_MODEL_REV = "9801579ce813fb37541e6098dffd17959fffcd6e"
DEFAULT_MODEL_ALIAS = "gtr-t5-base"
EXPECTED_DIMENSION = 768
EXPECTED_MAX_SEQ_LENGTH = 512
EXPECTED_REQUIRED_FILES_COUNT = 12
EXPECTED_REQUIRED_FILES_BYTES = 223813433
EXPECTED_EFFECTIVE_NORMALIZATION = "l2_normalized_by_pipeline_and_encode"
EXPECTED_MANIFEST_FORMAT = "ml1-model-manifest"
EXPECTED_MANIFEST_SCHEMA_VERSION = 2
EXPECTED_MANIFEST_SCOPE = "complete_gtr_t5_base_safetensors_v1"
EXPECTED_PROVENANCE_STATUS = "matched_recorded_hf_lfs_digests"
VALIDATION_SCHEMA_VERSION = 2

EXIT_PASSED = 0
EXIT_VALIDATION_FAILED = 1
EXIT_INCOMPLETE_EVIDENCE = 2
EXIT_EXECUTION_ERROR = 3

REQUIRED_TOLERANCE_KEYS: tuple[str, ...] = (
    "unit_norm_abs_tol",
    "repeated_identical_tol",
    "single_vs_batch_max_abs_tol",
    "batch_reorder_max_abs_tol",
    "duplicate_in_batch_tol",
    "float_vs_base64_max_abs_tol",
    "direct_st_vs_endpoint_tol",
)
# Independently defined, versioned acceptance-tolerance policy.
# Reports may tighten these bounds, never relax them.
TOLERANCE_POLICY_ID = "p08b-gtr-t5-base-cpu-fp32-v1"
APPROVED_MAX_TOLERANCES: dict[str, float] = {
    "unit_norm_abs_tol": 1e-4,
    "repeated_identical_tol": 0.0,
    "single_vs_batch_max_abs_tol": 1e-5,
    "batch_reorder_max_abs_tol": 1e-5,
    "duplicate_in_batch_tol": 0.0,
    "float_vs_base64_max_abs_tol": 1e-6,
    "direct_st_vs_endpoint_tol": 1e-5,
}
TOLERANCE_POLICY_SHA256 = hashlib.sha256(
    json.dumps(
        {
            "policy_id": TOLERANCE_POLICY_ID,
            "max_allowed_tolerances": APPROVED_MAX_TOLERANCES,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
).hexdigest()
REQUIRED_EXIT_CODE_RUNS: tuple[str, ...] = ("run1", "error_mode_run", "restart_run")
REQUIRED_LOG_EVENTS: tuple[str, ...] = (
    "service_listening",
    "model_ready",
    "http_request",
    "service_shutdown",
)
EXPECTED_TRUNCATE_BOUNDARIES: dict[str, tuple[int, int]] = {
    "511": (511, 0),
    "512": (512, 0),
    "513": (512, 1),
    "600": (512, 1),
}

REPO_ROOT_MARKERS: tuple[str, ...] = ("CODEOWNERS", "DOCUMENTATION.md")
MIN_PORT = 1024
MAX_PORT = 65535
KEY_PACKAGES: tuple[str, ...] = (
    "sentence-transformers",
    "torch",
    "transformers",
    "numpy",
    "safetensors",
    "sentencepiece",
    "scipy",
    "scikit-learn",
    "huggingface-hub",
    "tokenizers",
)

PREDECLARED_TOLERANCES: dict[str, Any] = {
    "unit_norm_abs_tol": 1e-4,
    "unit_norm_rationale": (
        "FP32 L2-norm rounding for 768-dim vectors is typically <=1e-6; "
        "1e-4 leaves safety margin while tighter than server's 1e-3 guard."
    ),
    "repeated_identical_tol": 0.0,
    "repeated_identical_rationale": (
        "Exact bit-for-bit equality expected for repeated identical single-input "
        "CPU float32 inference in eval/inference_mode."
    ),
    "single_vs_batch_max_abs_tol": 1e-5,
    "single_vs_batch_rationale": (
        "Padding length and BLAS matmul shape differ between batch=1 and batch=N; "
        "1e-5 tolerates FP32 associativity while catching mask/pooling bugs."
    ),
    "batch_reorder_max_abs_tol": 1e-5,
    "batch_reorder_rationale": "Same BLAS row-order/padding rationale as single-vs-batch.",
    "duplicate_in_batch_tol": 0.0,
    "duplicate_in_batch_rationale": (
        "Duplicate strings inside one batch share identical token IDs and mask."
    ),
    "float_vs_base64_max_abs_tol": 1e-6,
    "float_vs_base64_rationale": (
        "IEEE-754 little-endian float32 encoding truncates JSON float64 "
        "representations at <=~1e-7 for unit-norm components."
    ),
    "direct_st_vs_endpoint_tol": 1e-5,
    "direct_st_vs_endpoint_rationale": (
        "Endpoint wraps identical SentenceTransformer weights in CPU float32 "
        "eval/inference_mode; expect exact or near-exact equality."
    ),
}

# Harmless newly generated synthetic inputs (zero app data, zero experiment canaries).
SYNTHETIC_INPUTS: dict[str, Any] = {
    "s_alpha": "The wooden library desk holds three blue notebooks and a brass lamp.",
    "s_beta": "A calm morning breeze moved quietly across the botanical garden pond.",
    "s_gamma": "Quarterly inventory sheets reconcile warehouse stock counts with invoices.",
    "s_related_1": "Solar panels convert sunlight directly into clean electrical power.",
    "s_related_2": "Photovoltaic cells turn daylight into renewable electricity.",
    "s_unrelated": "Fresh sourdough bread rises slowly inside a stone bakery oven.",
    "s_unicode": "Café naïve résumé — 日本語テスト — مرحبا — Δx = 0.5 — 🙂",
    "s_multilingual": {
        "en": "The library opens at nine in the morning.",
        "fr": "La bibliothèque ouvre à neuf heures du matin.",
        "es": "La biblioteca abre a las nueve de la mañana.",
    },
    "mock_marker": "mocktokenprefix0123456789abcdef0123456789ab",
}


@dataclass(frozen=True)
class ValidationConfig:
    repo_root: Path
    model_dir: Path
    manifest_path: Path
    out_path: Path
    host: str = "127.0.0.1"
    port: int = 8340
    model_id: str = DEFAULT_MODEL_ID
    model_revision: str = DEFAULT_MODEL_REV
    model_aliases: str = DEFAULT_MODEL_ALIAS
    device: str = "cpu"
    dtype: str = "float32"
    cpu_threads: int = 4
    warmup_calls: int = 3
    measured_calls: int = 10
    batch_sizes: tuple[int, ...] = (1, 8, 16)
    ready_timeout_s: float = 90.0
    http_timeout_s: float = 60.0
    seed: int | None = None


def detect_repo_root(start: Path | None = None) -> Path:
    """Locate repository root by walking upward for CODEOWNERS and DOCUMENTATION.md."""
    origin = (start if start is not None else Path(__file__)).resolve()
    candidates = (origin, *origin.parents) if origin.is_dir() else origin.parents
    for candidate in candidates:
        if all((candidate / marker).is_file() for marker in REPO_ROOT_MARKERS):
            return candidate
    raise ValueError(
        "Could not detect repository root (missing CODEOWNERS/DOCUMENTATION.md); "
        "pass --repo-root explicitly."
    )


def is_loopback_host(host: str) -> bool:
    """Return True only for explicit loopback hostnames or loopback IP literals."""
    normalized = host.strip().lower()
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def validate_output_path(out_path: Path, model_dir: Path) -> None:
    """Refuse outputs inside model_dir or overwriting an existing historical report."""
    resolved_out = out_path.resolve(strict=False)
    resolved_model = model_dir.resolve(strict=False)
    if resolved_out == resolved_model or resolved_model in resolved_out.parents:
        raise ValueError("Output report path must be outside --model-dir.")
    if out_path.exists() or out_path.is_symlink():
        raise ValueError(
            "Output report path already exists; choose a new path to preserve historical records."
        )


def parse_batch_sizes(raw: str) -> tuple[int, ...]:
    """Parse comma-separated positive integers for warm performance measurements."""
    parts = [p.strip() for p in raw.split(",") if p.strip()]
    if not parts:
        raise ValueError("--batch-sizes must contain at least one positive integer.")
    sizes: list[int] = []
    for part in parts:
        try:
            value = int(part)
        except ValueError as exc:
            raise ValueError(f"Invalid batch size: {part!r}") from exc
        if value < 1:
            raise ValueError(f"Batch size must be >= 1, got {value}.")
        sizes.append(value)
    return tuple(sizes)


def max_abs_diff(a: list[float], b: list[float]) -> float:
    if not a or len(a) != len(b):
        raise ValueError(f"Vectors must be non-empty and equal length ({len(a)} != {len(b)}).")
    return max(abs(x - y) for x, y in zip(a, b))


def l2_norm(v: list[float]) -> float:
    if not v:
        raise ValueError("Vector must be non-empty.")
    return math.sqrt(sum(x * x for x in v))


def cosine(a: list[float], b: list[float]) -> float:
    if not a or len(a) != len(b):
        raise ValueError(f"Vectors must be non-empty and equal length ({len(a)} != {len(b)}).")
    na, nb = l2_norm(a), l2_norm(b)
    if na == 0.0 or nb == 0.0:
        raise ValueError("Cosine similarity is undefined for zero-norm vectors.")
    return sum(x * y for x, y in zip(a, b)) / (na * nb)


def percentile_nearest_rank(values: list[float], q: float) -> float:
    """Nearest-rank percentile matching ceil(q * n) - 1 index over sorted values."""
    if not values:
        raise ValueError("Cannot compute percentile of empty sequence.")
    if not (0.0 < q <= 1.0):
        raise ValueError(f"Quantile q must be in (0, 1], got {q}.")
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(math.ceil(q * len(ordered))) - 1))
    return ordered[idx]


def summarize_latencies(
    latencies_ms: list[float],
    batch_size: int,
    rss_after_mib: float,
) -> dict[str, float]:
    """Compute latency summary statistics and mean-based item throughput."""
    if not latencies_ms:
        raise ValueError("latencies_ms must be non-empty.")
    if batch_size < 1:
        raise ValueError(f"batch_size must be >= 1, got {batch_size}.")
    if any(not math.isfinite(x) or x <= 0.0 for x in latencies_ms):
        raise ValueError("All latency samples must be finite and > 0 ms.")
    ordered = sorted(latencies_ms)
    mean_ms = statistics.mean(ordered)
    return {
        "min_ms": round(ordered[0], 2),
        "median_ms": round(statistics.median(ordered), 2),
        "p95_ms": round(percentile_nearest_rank(ordered, 0.95), 2),
        "max_ms": round(ordered[-1], 2),
        "mean_ms": round(mean_ms, 2),
        "throughput_items_per_s": round(batch_size / (mean_ms / 1000.0), 2),
        "rss_after_mib": round(rss_after_mib, 2),
    }


def parse_rss_kib_to_mib(ps_output: str) -> float:
    """Parse POSIX `ps -o rss=` output (KiB) into MiB rounded to 2 decimal places."""
    text = ps_output.strip()
    if not text:
        return 0.0
    kib = int(text.splitlines()[0].strip())
    if kib < 0:
        raise ValueError(f"Negative RSS reported: {kib}")
    return round(kib / 1024.0, 2)


def rss_mib(pid: int) -> float:
    """Measure process resident set size via POSIX `ps -o rss= -p <pid>` (KiB -> MiB)."""
    out = subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)], text=True)
    return parse_rss_kib_to_mib(out)


def build_token_len(tokenizer: Any, target_len: int, *, max_steps: int = 16) -> str:
    """Build a synthetic repeated-word string with exact tokenized length."""
    if target_len < 2:
        raise ValueError(f"target_len must be >= 2, got {target_len}.")
    if max_steps < 1:
        raise ValueError(f"max_steps must be >= 1, got {max_steps}.")
    n = max(1, target_len - 1)
    for _ in range(max_steps):
        text = " ".join(["stone"] * n)
        cnt = len(tokenizer(text, add_special_tokens=True, truncation=False)["input_ids"])
        if cnt == target_len:
            return text
        n = max(1, n + (target_len - cnt))
    raise RuntimeError(
        f"Failed to construct exact {target_len}-token input within {max_steps} iterations."
    )


def build_server_env(
    cfg: ValidationConfig,
    api_key: str,
    *,
    truncation_policy: str = "truncate",
) -> dict[str, str]:
    """Construct a minimal offline environment for the loopback endpoint subprocess."""
    if truncation_policy not in ("truncate", "error"):
        raise ValueError(f"Unsupported truncation_policy: {truncation_policy!r}")
    if len(api_key) < 32:
        raise ValueError("Ephemeral bearer API key must be at least 32 characters.")
    if not is_loopback_host(cfg.host):
        raise ValueError(f"Refusing non-loopback host in validation harness: {cfg.host!r}")
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", ""),
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "TOKENIZERS_PARALLELISM": "false",
        "ML1_EMBED_EXECUTION_MODE": "research",
        "ML1_EMBED_HOST": cfg.host,
        "ML1_EMBED_PORT": str(cfg.port),
        "ML1_EMBED_AUTH_MODE": "bearer",
        "ML1_EMBED_API_KEY": api_key,
        "ML1_EMBED_BACKEND": "sentence-transformers",
        "ML1_EMBED_MODEL_ID": cfg.model_id,
        "ML1_EMBED_MODEL_REVISION": cfg.model_revision,
        "ML1_EMBED_MODEL_ALIASES": cfg.model_aliases,
        "ML1_EMBED_CACHE_DIR": str(cfg.model_dir),
        "ML1_EMBED_MANIFEST_PATH": str(cfg.manifest_path),
        "ML1_EMBED_OFFLINE_MODE": "true",
        "ML1_EMBED_DEVICE": cfg.device,
        "ML1_EMBED_DTYPE": cfg.dtype,
        "ML1_EMBED_LOAD_MODE": "eager",
        "ML1_EMBED_NORMALIZE": "true",
        "ML1_EMBED_CPU_THREADS": str(cfg.cpu_threads),
        "ML1_EMBED_TRUNCATION_POLICY": truncation_policy,
    }


def classify_stderr_lines(log_text: str) -> dict[str, Any]:
    """Separate structured JSONL log events from third-party non-JSON stderr lines."""
    parsed_events: list[dict[str, Any]] = []
    non_json_lines: list[str] = []
    for raw_line in log_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            non_json_lines.append(line)
            continue
        if isinstance(obj, dict):
            parsed_events.append(obj)
        else:
            non_json_lines.append(line)
    event_names = sorted({str(e.get("event", "")) for e in parsed_events})
    return {
        "total_json_log_lines": len(parsed_events),
        "non_json_stderr_lines": len(non_json_lines),
        "has_torch_dtype_warning": any("torch_dtype" in ln for ln in non_json_lines),
        "has_token_length_warning": any(
            "longer than the specified maximum sequence length" in ln for ln in non_json_lines
        ),
        "has_tqdm_loading_weights": any("Loading weights" in ln for ln in non_json_lines),
        "event_types": event_names,
        "shutdown_event_logged": "service_shutdown" in event_names,
    }


def scan_stderr_for_leaks(
    log_text: str,
    forbidden_by_category: dict[str, str],
) -> tuple[int, list[str]]:
    """Scan all stderr lines (JSONL and non-JSON) without ever returning raw values."""
    matched_categories = sorted(
        category
        for category, token in forbidden_by_category.items()
        if token and token in log_text
    )
    return len(matched_categories), matched_categories


def _is_strict_bool(value: object) -> bool:
    return isinstance(value, bool)


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_finite_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _is_nonempty_str(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_sha256_hex(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(ch in "0123456789abcdef" for ch in value)
    )


def evaluate_validation_report(
    doc: Any,
    *,
    expected_model_id: str = DEFAULT_MODEL_ID,
    expected_model_revision: str = DEFAULT_MODEL_REV,
    expected_dim: int = EXPECTED_DIMENSION,
    expected_max_seq_length: int = EXPECTED_MAX_SEQ_LENGTH,
    expected_effective_normalization: str = EXPECTED_EFFECTIVE_NORMALIZATION,
    expected_device: str | None = None,
    expected_dtype: str | None = None,
    require_run_provenance: bool = False,
    tolerance_policy: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Evaluate every mandatory validation requirement and return an explicit verdict.

    Returns verdict dict with:
      - verdict: "passed" | "validation_failed" | "incomplete_evidence"
      - passed: bool (True ONLY when verdict == "passed")
      - exit_code: 0 (passed) | 1 (validation_failed) | 2 (incomplete_evidence)
      - validation_failures: explicit failed requirements
      - incomplete_reasons: missing, malformed, wrong-type, or non-finite evidence
    Tolerance policy integrity: report tolerances are always validated against the
    independently pinned policy (default APPROVED_MAX_TOLERANCES). A report may
    tighten a tolerance bound, never relax it.
    Precedence: validation_failed (1) if any mandatory requirement failed; else
    incomplete_evidence (2) if any required evidence is missing/malformed; else passed (0).
    """
    failures: list[str] = []
    incomplete: list[str] = []
    checks_evaluated = 0
    policy_source = APPROVED_MAX_TOLERANCES if tolerance_policy is None else tolerance_policy
    active_policy: dict[str, float] = {}
    for pk in REQUIRED_TOLERANCE_KEYS:
        pv = policy_source.get(pk) if isinstance(policy_source, dict) else None
        if not _is_finite_number(pv) or float(pv) < 0.0:
            incomplete.append(f"invalid_tolerance_policy:{pk}")
        else:
            active_policy[pk] = float(pv)

    def fail(code: str) -> None:
        failures.append(code)

    def miss(code: str) -> None:
        incomplete.append(code)

    def tick() -> None:
        nonlocal checks_evaluated
        checks_evaluated += 1

    if not isinstance(doc, dict):
        return {
            "verdict": "incomplete_evidence",
            "passed": False,
            "exit_code": EXIT_INCOMPLETE_EVIDENCE,
            "checks_evaluated": 0,
            "validation_failures": [],
            "incomplete_reasons": ["report_not_dict"],
            "upstream_revision_verified": None,
            "upstream_provenance_policy": "recorded_hf_lfs_digest_match_not_signed_proof",
        }

    # 1. Schema version & top-level identity / flags
    schema_ver = doc.get("schema_version")
    tick()
    if not _is_strict_int(schema_ver):
        miss("invalid_or_missing:schema_version")
    elif schema_ver not in (1, 2):
        fail(f"unsupported_schema_version:{schema_ver}")

    model_id = doc.get("model_id")
    tick()
    if not _is_nonempty_str(model_id):
        miss("invalid_or_missing:model_id")
    elif model_id != expected_model_id:
        fail("model_id_mismatch")

    model_rev = doc.get("model_revision")
    tick()
    if not _is_nonempty_str(model_rev):
        miss("invalid_or_missing:model_revision")
    elif model_rev != expected_model_revision:
        fail("model_revision_mismatch")

    synth_only = doc.get("synthetic_inputs_only")
    tick()
    if not _is_strict_bool(synth_only):
        miss("invalid_or_missing:synthetic_inputs_only")
    elif synth_only is not True:
        fail("synthetic_inputs_only_must_be_true")

    manifest_sha = doc.get("manifest_sha256")
    tick()
    if not _is_sha256_hex(manifest_sha):
        miss("invalid_or_missing:manifest_sha256")

    models_ids = doc.get("models_endpoint_ids")
    tick()
    if not isinstance(models_ids, list) or not all(_is_nonempty_str(x) for x in models_ids):
        miss("invalid_or_missing:models_endpoint_ids")
    elif expected_model_id not in models_ids:
        fail("canonical_model_id_missing_from_models_endpoint")

    if require_run_provenance:
        tick()
        if schema_ver != VALIDATION_SCHEMA_VERSION:
            miss("schema_version_must_be_2_for_new_run")
        if not _is_sha256_hex(doc.get("harness_sha256")):
            miss("invalid_or_missing:harness_sha256")
        for field in ("timing_method", "percentile_method", "memory_method"):
            if not _is_nonempty_str(doc.get(field)):
                miss(f"invalid_or_missing:{field}")
        for flag in (
            "output_contains_raw_vectors",
            "output_contains_credentials",
            "output_contains_document_contents",
        ):
            val = doc.get(flag)
            if not _is_strict_bool(val):
                miss(f"invalid_or_missing:{flag}")
            elif val is not False:
                fail(f"unsafe_output_flag:{flag}")
        versions = doc.get("versions")
        if not isinstance(versions, dict) or not _is_nonempty_str(versions.get("python")) or not isinstance(versions.get("packages"), dict):
            miss("invalid_or_missing:versions")

    # 2. Manifest summary & provenance policy (recorded digest match; upstream_revision_verified stays False)
    ms = doc.get("manifest_summary")
    upstream_verified_observed: Any = None
    if not isinstance(ms, dict):
        miss("invalid_or_missing:manifest_summary")
    else:
        tick()
        if ms.get("format") != EXPECTED_MANIFEST_FORMAT:
            fail("manifest_format_mismatch")
        if not _is_strict_int(ms.get("schema_version")):
            miss("invalid_or_missing:manifest_summary.schema_version")
        elif ms["schema_version"] != EXPECTED_MANIFEST_SCHEMA_VERSION:
            fail("manifest_schema_version_mismatch")
        if ms.get("manifest_scope") != EXPECTED_MANIFEST_SCOPE:
            fail("manifest_scope_mismatch")
        if not _is_sha256_hex(ms.get("entries_sha256")):
            miss("invalid_or_missing:manifest_summary.entries_sha256")
        if not _is_strict_int(ms.get("files_count")):
            miss("invalid_or_missing:manifest_summary.files_count")
        elif ms["files_count"] != EXPECTED_REQUIRED_FILES_COUNT:
            fail("manifest_files_count_mismatch")
        if not _is_strict_int(ms.get("total_bytes")):
            miss("invalid_or_missing:manifest_summary.total_bytes")
        elif ms["total_bytes"] != EXPECTED_REQUIRED_FILES_BYTES:
            fail("manifest_total_bytes_mismatch")
        if ms.get("upstream_provenance_status") != EXPECTED_PROVENANCE_STATUS:
            fail("manifest_provenance_status_mismatch")
        uv = ms.get("upstream_revision_verified")
        upstream_verified_observed = uv
        if not _is_strict_bool(uv):
            miss("invalid_or_missing:manifest_summary.upstream_revision_verified")
        elif uv is not False:
            fail("manifest_upstream_revision_verified_must_be_false")

    # 3. Predeclared tolerances (enforced against independent pinned policy; never self-relaxed)
    legacy_policy_meta_absent = False
    if "tolerance_policy_id" in doc or "tolerance_policy_sha256" in doc:
        tick()
        if doc.get("tolerance_policy_id") != TOLERANCE_POLICY_ID:
            fail("tolerance_policy_id_mismatch")
        if not _is_sha256_hex(doc.get("tolerance_policy_sha256")):
            miss("invalid_or_missing:tolerance_policy_sha256")
        elif tolerance_policy is None and doc["tolerance_policy_sha256"] != TOLERANCE_POLICY_SHA256:
            fail("tolerance_policy_sha256_mismatch")
    else:
        legacy_policy_meta_absent = True

    tol = doc.get("predeclared_tolerances")
    parsed_tol: dict[str, float] = {}
    if not isinstance(tol, dict):
        miss("invalid_or_missing:predeclared_tolerances")
        # Fall back strictly to policy caps so diff checks still execute against invalid reports.
        parsed_tol = dict(active_policy)
    else:
        for tkey in REQUIRED_TOLERANCE_KEYS:
            tick()
            tv = tol.get(tkey)
            if not _is_finite_number(tv) or float(tv) < 0.0:
                miss(f"invalid_or_missing:predeclared_tolerances.{tkey}")
                if tkey in active_policy:
                    parsed_tol[tkey] = active_policy[tkey]
            else:
                tv_f = float(tv)
                if tkey in active_policy and tv_f > active_policy[tkey]:
                    fail(f"tolerance_relaxed_beyond_policy:{tkey}")
                    parsed_tol[tkey] = active_policy[tkey]
                elif tkey in active_policy:
                    parsed_tol[tkey] = min(tv_f, active_policy[tkey])
                else:
                    parsed_tol[tkey] = tv_f

    # 4. Initialization & ready_payload
    init = doc.get("initialization")
    if not isinstance(init, dict):
        miss("invalid_or_missing:initialization")
    else:
        for fkey in ("direct_st_load_s", "endpoint_ready_wait_s", "endpoint_total_start_s", "idle_rss_mib"):
            tick()
            fv = init.get(fkey)
            if not _is_finite_number(fv) or float(fv) <= 0.0:
                miss(f"invalid_or_missing:initialization.{fkey}")
        rp = init.get("ready_payload")
        if not isinstance(rp, dict):
            miss("invalid_or_missing:initialization.ready_payload")
        else:
            tick()
            exact_str_checks = {
                "status": "ready",
                "load_state": "ready",
                "execution_mode": "research",
                "auth_mode": "bearer",
                "local_file_integrity": "verified",
                "manifest_completeness": "complete",
                "model_source_provenance": EXPECTED_PROVENANCE_STATUS,
                "model_id": expected_model_id,
                "model_revision": expected_model_revision,
                "effective_normalization": expected_effective_normalization,
            }
            if expected_device is not None:
                exact_str_checks["device"] = expected_device
            if expected_dtype is not None:
                exact_str_checks["requested_dtype"] = expected_dtype
            for rk, rv in exact_str_checks.items():
                got = rp.get(rk)
                if not _is_nonempty_str(got):
                    miss(f"invalid_or_missing:ready_payload.{rk}")
                elif got != rv:
                    fail(f"ready_payload_mismatch:{rk}")
            exact_bool_checks = {
                "offline_mode": True,
                "synthetic_only": False,
                "shutting_down": False,
                "manifest_verified": True,
                "research_ready": True,
                "pipeline_has_normalize_module": True,
                "requested_normalize_embeddings": True,
                "upstream_revision_verified": False,
            }
            for rk, rv in exact_bool_checks.items():
                got = rp.get(rk)
                if not _is_strict_bool(got):
                    miss(f"invalid_or_missing:ready_payload.{rk}")
                elif got is not rv:
                    fail(f"ready_payload_mismatch:{rk}")
            if not _is_strict_int(rp.get("dimension")):
                miss("invalid_or_missing:ready_payload.dimension")
            elif rp["dimension"] != expected_dim:
                fail("ready_payload_dimension_mismatch")
            if not _is_strict_int(rp.get("max_seq_length")):
                miss("invalid_or_missing:ready_payload.max_seq_length")
            elif rp["max_seq_length"] != expected_max_seq_length:
                fail("ready_payload_max_seq_length_mismatch")

    # 5. Sample headers consistency
    hdrs = doc.get("headers_sample")
    if not isinstance(hdrs, dict):
        miss("invalid_or_missing:headers_sample")
    else:
        tick()
        hdr_expected = {
            "x-ml1-execution-mode": "research",
            "x-ml1-model-revision": expected_model_revision,
            "x-ml1-embedding-dim": str(expected_dim),
            "x-ml1-effective-normalization": expected_effective_normalization,
            "x-ml1-manifest-verified": "true",
            "x-ml1-truncated-count": "0",
        }
        for hk, hv in hdr_expected.items():
            got = hdrs.get(hk)
            if not _is_nonempty_str(got):
                miss(f"invalid_or_missing:headers_sample.{hk}")
            elif got != hv:
                fail(f"header_mismatch:{hk}")
        for nk in ("x-ml1-norm-min", "x-ml1-norm-max"):
            raw = hdrs.get(nk)
            if not _is_nonempty_str(raw):
                miss(f"invalid_or_missing:headers_sample.{nk}")
            else:
                try:
                    nv = float(raw)
                except ValueError:
                    miss(f"invalid_number:headers_sample.{nk}")
                else:
                    if not math.isfinite(nv):
                        miss(f"non_finite:headers_sample.{nk}")
                    elif "unit_norm_abs_tol" in parsed_tol and abs(nv - 1.0) > parsed_tol["unit_norm_abs_tol"]:
                        fail(f"header_norm_out_of_tolerance:{nk}")

    # 6. Core numerical, normalization, input, and truncation checks
    checks = doc.get("checks")
    if not isinstance(checks, dict):
        miss("invalid_or_missing:checks")
    else:
        for bkey in ("dimensions_all_768", "values_all_finite"):
            tick()
            bv = checks.get(bkey)
            if not _is_strict_bool(bv):
                miss(f"invalid_or_missing:checks.{bkey}")
            elif bv is not True:
                fail(f"{bkey}_not_true")

        tick()
        vc = checks.get("vectors_checked")
        if not _is_strict_int(vc):
            miss("invalid_or_missing:checks.vectors_checked")
        elif vc < 12:
            fail("vectors_checked_too_few")

        # Norm bounds & internal consistency
        tick()
        nmin, nmax, ndev = checks.get("norm_min"), checks.get("norm_max"), checks.get("norm_max_dev_from_1")
        nflag = checks.get("norm_within_predeclared_tol")
        if not (_is_finite_number(nmin) and _is_finite_number(nmax) and _is_finite_number(ndev)):
            miss("invalid_or_missing:checks.norm_values")
        else:
            nmin_f, nmax_f, ndev_f = float(nmin), float(nmax), float(ndev)
            if nmin_f > nmax_f or ndev_f < 0.0:
                fail("norm_bounds_contradictory")
            expected_dev = max(abs(nmin_f - 1.0), abs(nmax_f - 1.0))
            if abs(expected_dev - ndev_f) > 1e-6:
                fail("norm_max_dev_contradicts_min_max")
            if "unit_norm_abs_tol" in parsed_tol and ndev_f > parsed_tol["unit_norm_abs_tol"]:
                fail("norm_exceeds_tolerance")
        if not _is_strict_bool(nflag):
            miss("invalid_or_missing:checks.norm_within_predeclared_tol")
        elif nflag is not True:
            fail("norm_within_predeclared_tol_not_true")

        # Six agreement checks + exact-equality flag coherence
        diff_specs = (
            ("repeated_identical_max_abs_diff", "repeated_identical_tol", "repeated_identical_exact_equal"),
            ("single_vs_batch_max_abs_diff", "single_vs_batch_max_abs_tol", None),
            ("batch_reorder_max_abs_diff", "batch_reorder_max_abs_tol", None),
            ("duplicate_in_batch_max_abs_diff", "duplicate_in_batch_tol", "duplicate_in_batch_exact_equal"),
            ("float_vs_base64_max_abs_diff", "float_vs_base64_max_abs_tol", None),
            ("direct_st_vs_endpoint_max_abs_diff", "direct_st_vs_endpoint_tol", "direct_st_vs_endpoint_exact_equal"),
        )
        for dkey, tkey, ekey in diff_specs:
            tick()
            dv = checks.get(dkey)
            if not _is_finite_number(dv) or float(dv) < 0.0:
                miss(f"invalid_or_missing:checks.{dkey}")
            elif tkey in parsed_tol and float(dv) > parsed_tol[tkey]:
                fail(f"{dkey}_exceeds_tolerance")
            if ekey is not None:
                ev = checks.get(ekey)
                if not _is_strict_bool(ev):
                    miss(f"invalid_or_missing:checks.{ekey}")
                elif _is_finite_number(dv) and ev is not (float(dv) == 0.0):
                    fail(f"contradictory_exact_flag:{ekey}")

        # Empty & Unicode handling
        tick()
        if not _is_strict_int(checks.get("empty_input_status")):
            miss("invalid_or_missing:checks.empty_input_status")
        elif checks["empty_input_status"] != 400:
            fail("empty_input_status_mismatch")
        if not _is_nonempty_str(checks.get("empty_input_error_code")):
            miss("invalid_or_missing:checks.empty_input_error_code")
        elif checks["empty_input_error_code"] != "empty_input":
            fail("empty_input_error_code_mismatch")

        tick()
        if not _is_strict_int(checks.get("unicode_status")):
            miss("invalid_or_missing:checks.unicode_status")
        elif checks["unicode_status"] != 200:
            fail("unicode_status_mismatch")
        utok = checks.get("unicode_prompt_tokens")
        if not _is_strict_int(utok):
            miss("invalid_or_missing:checks.unicode_prompt_tokens")
        elif utok < 1:
            fail("unicode_prompt_tokens_invalid")

        tcounts = checks.get("tokenizer_counts")
        if isinstance(tcounts, dict) and "s_unicode" in tcounts:
            if not _is_strict_int(tcounts["s_unicode"]):
                miss("invalid_or_missing:checks.tokenizer_counts.s_unicode")
            elif _is_strict_int(utok) and tcounts["s_unicode"] != utok:
                fail("unicode_prompt_tokens_contradicts_tokenizer_counts")

        # Descriptive cosine smoke fields: boundedness only (zero semantic threshold invented)
        for group_key in ("semantic_smoke_only", "multilingual_cosines_smoke_only"):
            grp = checks.get(group_key)
            if isinstance(grp, dict):
                for ck, cv in grp.items():
                    if not _is_finite_number(cv):
                        miss(f"invalid_number:checks.{group_key}.{ck}")
                    elif not (-1.0001 <= float(cv) <= 1.0001):
                        fail(f"cosine_out_of_bounds:{group_key}.{ck}")

        # Exact truncation boundary checks (truncate mode)
        t_trunc = checks.get("truncation_boundaries_truncate_mode")
        if not isinstance(t_trunc, dict):
            miss("invalid_or_missing:checks.truncation_boundaries_truncate_mode")
        else:
            for bkey, (exp_tok, exp_hdr) in EXPECTED_TRUNCATE_BOUNDARIES.items():
                tick()
                row = t_trunc.get(bkey)
                if not isinstance(row, dict):
                    miss(f"invalid_or_missing:truncate_boundary.{bkey}")
                    continue
                st, pt, th = row.get("status"), row.get("prompt_tokens"), row.get("truncated_header")
                if not (_is_strict_int(st) and _is_strict_int(pt) and _is_strict_int(th)):
                    miss(f"invalid_or_missing:truncate_boundary_fields.{bkey}")
                    continue
                if st != 200:
                    fail(f"truncate_boundary_status_mismatch:{bkey}")
                if pt != exp_tok:
                    fail(f"truncate_boundary_tokens_mismatch:{bkey}")
                if th != exp_hdr:
                    fail(f"truncate_boundary_header_mismatch:{bkey}")

        # Exact truncation boundary checks (error mode)
        t_err = checks.get("truncation_boundaries_error_mode")
        if not isinstance(t_err, dict):
            miss("invalid_or_missing:checks.truncation_boundaries_error_mode")
        else:
            tick()
            s512, s513, c513 = t_err.get("512_status"), t_err.get("513_status"), t_err.get("513_error_code")
            if not _is_strict_int(s512):
                miss("invalid_or_missing:error_mode.512_status")
            elif s512 != 200:
                fail("error_mode_512_status_mismatch")
            if not _is_strict_int(s513):
                miss("invalid_or_missing:error_mode.513_status")
            elif s513 != 400:
                fail("error_mode_513_status_mismatch")
            if not _is_nonempty_str(c513):
                miss("invalid_or_missing:error_mode.513_error_code")
            elif c513 != "input_too_many_tokens":
                fail("error_mode_513_error_code_mismatch")

    # 7. Offline restart readiness & numerical agreement
    restart = doc.get("offline_restart")
    if not isinstance(restart, dict):
        miss("invalid_or_missing:offline_restart")
    else:
        tick()
        if not _is_finite_number(restart.get("ready_wait_s")) or float(restart["ready_wait_s"]) <= 0.0:
            miss("invalid_or_missing:offline_restart.ready_wait_s")
        for rkey, rval in (
            ("manifest_verified", True),
            ("research_ready", True),
            ("upstream_revision_verified", False),
        ):
            got = restart.get(rkey)
            if not _is_strict_bool(got):
                miss(f"invalid_or_missing:offline_restart.{rkey}")
            elif got is not rval:
                fail(f"offline_restart_mismatch:{rkey}")
        rdiff = restart.get("repeat_vs_run1_max_abs_diff")
        req_flag = restart.get("exact_equal_across_restart")
        if not _is_finite_number(rdiff) or float(rdiff) < 0.0:
            miss("invalid_or_missing:offline_restart.repeat_vs_run1_max_abs_diff")
        elif "repeated_identical_tol" in parsed_tol and float(rdiff) > parsed_tol["repeated_identical_tol"]:
            fail("offline_restart_diff_exceeds_tolerance")
        if not _is_strict_bool(req_flag):
            miss("invalid_or_missing:offline_restart.exact_equal_across_restart")
        elif req_flag is not True:
            fail("offline_restart_not_exact_equal")
        elif _is_finite_number(rdiff) and float(rdiff) != 0.0:
            fail("contradictory_exact_flag:exact_equal_across_restart")

    # 8. Server exit codes, required shutdown events, and privacy checks
    logging_info = doc.get("shutdown_and_logging")
    if not isinstance(logging_info, dict):
        miss("invalid_or_missing:shutdown_and_logging")
    else:
        exit_codes = logging_info.get("exit_codes")
        tick()
        if not isinstance(exit_codes, dict):
            miss("invalid_or_missing:shutdown_and_logging.exit_codes")
        else:
            missing_runs = [r for r in REQUIRED_EXIT_CODE_RUNS if r not in exit_codes]
            for r in missing_runs:
                miss(f"invalid_or_missing:exit_codes.{r}")
            for r, code in exit_codes.items():
                if not _is_strict_int(code):
                    miss(f"invalid_or_missing:exit_codes.{r}")
                elif code != 0:
                    fail(f"nonzero_exit_code:{r}")

        tick()
        events = logging_info.get("event_types")
        shut_flag = logging_info.get("shutdown_event_logged")
        if not isinstance(events, list) or not all(_is_nonempty_str(e) for e in events):
            miss("invalid_or_missing:shutdown_and_logging.event_types")
        else:
            for req_ev in REQUIRED_LOG_EVENTS:
                if req_ev not in events:
                    fail(f"missing_log_event:{req_ev}")
        if not _is_strict_bool(shut_flag):
            miss("invalid_or_missing:shutdown_and_logging.shutdown_event_logged")
        elif shut_flag is not True:
            fail("shutdown_event_not_logged")
        elif isinstance(events, list) and "service_shutdown" not in events:
            fail("contradictory_shutdown_event_logged")

        tick()
        jlines = logging_info.get("total_json_log_lines")
        nlines = logging_info.get("non_json_stderr_lines")
        if not _is_strict_int(jlines) or jlines < 4:
            miss("invalid_or_missing:shutdown_and_logging.total_json_log_lines")
        if not _is_strict_int(nlines) or nlines < 0:
            miss("invalid_or_missing:shutdown_and_logging.non_json_stderr_lines")
        for wkey in ("has_torch_dtype_warning", "has_token_length_warning", "has_tqdm_loading_weights"):
            if not _is_strict_bool(logging_info.get(wkey)):
                miss(f"invalid_or_missing:shutdown_and_logging.{wkey}")

        tick()
        leaks = logging_info.get("privacy_leaks_found_across_all_stderr")
        if not _is_strict_int(leaks):
            miss("invalid_or_missing:shutdown_and_logging.privacy_leaks_found_across_all_stderr")
        elif leaks < 0:
            fail("privacy_leaks_negative")
        elif leaks != 0:
            fail("privacy_leaks_nonzero")
        if "privacy_leak_categories" in logging_info:
            cats = logging_info["privacy_leak_categories"]
            if not isinstance(cats, list) or not all(_is_nonempty_str(c) for c in cats):
                miss("invalid_or_missing:shutdown_and_logging.privacy_leak_categories")
            elif _is_strict_int(leaks) and len(cats) != leaks:
                fail("privacy_leak_categories_count_mismatch")

    # 9. Performance measurement structure & internal arithmetic consistency
    perf = doc.get("performance")
    if not isinstance(perf, dict):
        miss("invalid_or_missing:performance")
    else:
        tick()
        if not _is_strict_int(perf.get("warmup_calls_per_batch_size")) or perf["warmup_calls_per_batch_size"] < 0:
            miss("invalid_or_missing:performance.warmup_calls_per_batch_size")
        if not _is_strict_int(perf.get("measured_calls_per_batch_size")) or perf["measured_calls_per_batch_size"] < 1:
            miss("invalid_or_missing:performance.measured_calls_per_batch_size")
        batches = perf.get("batches")
        if not isinstance(batches, dict) or not batches:
            miss("invalid_or_missing:performance.batches")
        else:
            for raw_bsz, row in batches.items():
                tick()
                try:
                    bsz = int(raw_bsz)
                except (TypeError, ValueError):
                    miss(f"invalid_batch_key:{raw_bsz}")
                    continue
                if bsz < 1 or str(bsz) != str(raw_bsz) or not isinstance(row, dict):
                    miss(f"invalid_batch_entry:{raw_bsz}")
                    continue
                req_num = ("min_ms", "median_ms", "p95_ms", "max_ms", "mean_ms", "throughput_items_per_s", "rss_after_mib")
                if not all(_is_finite_number(row.get(k)) and float(row[k]) > 0.0 for k in req_num):
                    miss(f"invalid_or_missing:performance.batches.{raw_bsz}")
                    continue
                lo, med, p95, hi = float(row["min_ms"]), float(row["median_ms"]), float(row["p95_ms"]), float(row["max_ms"])
                mean_ms, tput = float(row["mean_ms"]), float(row["throughput_items_per_s"])
                if not (lo <= med <= p95 <= hi) or not (lo <= mean_ms <= hi):
                    fail(f"latency_order_invalid_batch_{raw_bsz}")
                expected_tput = round(bsz / (mean_ms / 1000.0), 2)
                if abs(tput - expected_tput) > 0.05:
                    fail(f"throughput_mismatch_batch_{raw_bsz}")

    if failures:
        verdict = "validation_failed"
        exit_code = EXIT_VALIDATION_FAILED
    elif incomplete:
        verdict = "incomplete_evidence"
        exit_code = EXIT_INCOMPLETE_EVIDENCE
    else:
        verdict = "passed"
        exit_code = EXIT_PASSED

    verdict_dict = {
        "verdict": verdict,
        "passed": verdict == "passed",
        "exit_code": exit_code,
        "checks_evaluated": checks_evaluated,
        "validation_failures": failures,
        "incomplete_reasons": incomplete,
        "tolerance_policy_id": TOLERANCE_POLICY_ID if tolerance_policy is None else "custom_override",
        "tolerance_policy_sha256": TOLERANCE_POLICY_SHA256 if tolerance_policy is None else None,
        "legacy_tolerance_policy_metadata_absent": legacy_policy_meta_absent,
        "upstream_revision_verified": upstream_verified_observed,
        "upstream_provenance_policy": "recorded_hf_lfs_digest_match_not_signed_proof",
        "provenance_boundary": "structural_hash_check_only_not_independent_external_signature",
    }
    return verdict_dict


def validate_summary_consistency(doc: dict[str, Any]) -> list[str]:
    """Return combined incomplete-evidence and validation-failure codes for a report dict."""
    verdict = evaluate_validation_report(doc)
    return [*verdict["incomplete_reasons"], *verdict["validation_failures"]]


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def _http_req(
    host: str,
    port: int,
    method: str,
    path: str,
    *,
    timeout_s: float = 60.0,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection(host, port, timeout=timeout_s)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
    finally:
        conn.close()


def _wait_ready(host: str, port: int, timeout_s: float) -> tuple[float, dict[str, Any]]:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout_s:
        try:
            st, _, raw = _http_req(host, port, "GET", "/ready", timeout_s=10.0)
            if st == 200:
                return time.monotonic() - t0, json.loads(raw)
        except OSError:
            pass
        time.sleep(0.1)
    raise RuntimeError(f"Server did not become ready within {timeout_s:.1f}s")


def _start_server(
    cfg: ValidationConfig,
    api_key: str,
    *,
    truncation_policy: str,
    log_path: Path,
) -> tuple[subprocess.Popen[str], Any]:
    server_py = cfg.repo_root / "ml" / "apps-audit" / "embeddings" / "server.py"
    if not server_py.is_file():
        raise FileNotFoundError(f"Endpoint server not found: {server_py}")
    env = build_server_env(cfg, api_key, truncation_policy=truncation_policy)
    log_file = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-B", str(server_py), "serve"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=log_file,
        text=True,
    )
    return proc, log_file


def _stop_server(proc: subprocess.Popen[str], log_file: Any) -> tuple[int, str]:
    try:
        proc.terminate()
        try:
            out, _ = proc.communicate(timeout=10.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, _ = proc.communicate(timeout=5.0)
        return proc.returncode, out
    finally:
        log_file.close()


def _embed(
    cfg: ValidationConfig,
    api_key: str,
    inp: Any,
    *,
    model: str | None = None,
    encoding_format: str = "float",
) -> tuple[int, dict[str, str], dict[str, Any], float]:
    payload = json.dumps(
        {
            "model": cfg.model_id if model is None else model,
            "input": inp,
            "encoding_format": encoding_format,
        }
    ).encode("utf-8")
    hdrs = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    t0 = time.monotonic()
    st, rh, raw = _http_req(
        cfg.host,
        cfg.port,
        "POST",
        "/v1/embeddings",
        timeout_s=cfg.http_timeout_s,
        body=payload,
        headers=hdrs,
    )
    dt_ms = (time.monotonic() - t0) * 1000.0
    return st, rh, json.loads(raw), dt_ms


def run_validation(cfg: ValidationConfig) -> dict[str, Any]:
    """Execute the full opt-in offline real-model validation against a verified local snapshot."""
    if not is_loopback_host(cfg.host):
        raise ValueError(f"Refusing non-loopback host: {cfg.host!r}")
    if not cfg.model_dir.is_dir():
        raise FileNotFoundError(f"Model snapshot directory not found: {cfg.model_dir}")
    if not cfg.manifest_path.is_file():
        raise FileNotFoundError(f"Model manifest not found: {cfg.manifest_path}")
    validate_output_path(cfg.out_path, cfg.model_dir)

    # Set offline flags strictly before lazy ML imports.
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["TOKENIZERS_PARALLELISM"] = "false"

    import importlib.metadata as md
    import torch
    from sentence_transformers import SentenceTransformer

    s_alpha: str = SYNTHETIC_INPUTS["s_alpha"]
    s_beta: str = SYNTHETIC_INPUTS["s_beta"]
    s_gamma: str = SYNTHETIC_INPUTS["s_gamma"]
    s_related_1: str = SYNTHETIC_INPUTS["s_related_1"]
    s_related_2: str = SYNTHETIC_INPUTS["s_related_2"]
    s_unrelated: str = SYNTHETIC_INPUTS["s_unrelated"]
    s_unicode: str = SYNTHETIC_INPUTS["s_unicode"]
    s_multilingual: dict[str, str] = SYNTHETIC_INPUTS["s_multilingual"]
    mock_marker: str = SYNTHETIC_INPUTS["mock_marker"]

    manifest_bytes = cfg.manifest_path.read_bytes()
    manifest_doc = json.loads(manifest_bytes.decode("utf-8"))
    report: dict[str, Any] = {
        "schema_version": 2,
        "harness_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "model_id": cfg.model_id,
        "model_revision": cfg.model_revision,
        "seed": cfg.seed,
        "timing_method": "time.monotonic()",
        "percentile_method": "nearest_rank_ceil",
        "memory_method": "posix_ps_rss_kib_div_1024",
        "output_contains_raw_vectors": False,
        "output_contains_credentials": False,
        "output_contains_document_contents": False,
        "predeclared_tolerances": PREDECLARED_TOLERANCES,
        "tolerance_policy_id": TOLERANCE_POLICY_ID,
        "tolerance_policy_sha256": TOLERANCE_POLICY_SHA256,
        "synthetic_inputs_only": True,
        "versions": {
            "python": sys.version.split()[0],
            "packages": {name: md.version(name) for name in KEY_PACKAGES},
            "torch_mps_available": bool(torch.backends.mps.is_available()),
            "torch_num_threads_default": torch.get_num_threads(),
        },
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "manifest_summary": {
            "format": manifest_doc["format"],
            "schema_version": manifest_doc["schema_version"],
            "manifest_scope": manifest_doc["manifest_scope"],
            "entries_sha256": manifest_doc["entries_sha256"],
            "files_count": len(manifest_doc["files"]),
            "total_bytes": sum(v["size"] for v in manifest_doc["files"].values()),
            "upstream_provenance_status": manifest_doc["upstream_provenance_status"],
            "upstream_revision_verified": manifest_doc["upstream_revision_verified"],
        },
    }

    torch_dtype = getattr(torch, cfg.dtype)
    t_direct0 = time.monotonic()
    torch.set_num_threads(cfg.cpu_threads)
    direct_model = SentenceTransformer(
        str(cfg.model_dir),
        device=cfg.device,
        trust_remote_code=False,
        local_files_only=True,
        model_kwargs={"torch_dtype": torch_dtype},
    )
    direct_model.to(device=cfg.device, dtype=torch_dtype)
    direct_model.max_seq_length = 512
    direct_model.eval()
    direct_load_s = round(time.monotonic() - t_direct0, 3)

    tok = direct_model.tokenizer
    tok_counts_mock = {
        "mock_marker": len(tok(mock_marker, add_special_tokens=True, truncation=False)["input_ids"]),
        "s_alpha": len(tok(s_alpha, add_special_tokens=True, truncation=False)["input_ids"]),
        "s_unicode": len(tok(s_unicode, add_special_tokens=True, truncation=False)["input_ids"]),
    }
    seq_511 = build_token_len(tok, 511)
    seq_512 = build_token_len(tok, 512)
    seq_513 = build_token_len(tok, 513)
    seq_600 = build_token_len(tok, 600)

    with torch.inference_mode():
        direct_vecs = direct_model.encode(
            [s_alpha, s_beta, s_gamma],
            batch_size=3,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        ).tolist()
    del direct_model

    api_key = secrets.token_hex(24)  # ephemeral 48-char key; never logged or stored
    with tempfile.TemporaryDirectory() as tmp:
        log1 = Path(tmp) / "run1.stderr.jsonl"
        log_err = Path(tmp) / "run_err.stderr.jsonl"
        log2 = Path(tmp) / "run2.stderr.jsonl"

        t_srv0 = time.monotonic()
        proc, lf1 = _start_server(cfg, api_key, truncation_policy="truncate", log_path=log1)
        try:
            ready_s, ready_body = _wait_ready(cfg.host, cfg.port, cfg.ready_timeout_s)
            init_elapsed_s = round(time.monotonic() - t_srv0, 3)
            idle_rss = rss_mib(proc.pid)
            report["initialization"] = {
                "direct_st_load_s": direct_load_s,
                "endpoint_ready_wait_s": round(ready_s, 3),
                "endpoint_total_start_s": init_elapsed_s,
                "idle_rss_mib": idle_rss,
                "ready_payload": ready_body,
            }

            st_noauth, _, _ = _http_req(cfg.host, cfg.port, "GET", "/v1/models")
            _require(st_noauth == 401, f"Expected 401 without auth, got {st_noauth}")
            st_models, _, raw_models = _http_req(
                cfg.host,
                cfg.port,
                "GET",
                "/v1/models",
                headers={"Authorization": f"Bearer {api_key}"},
            )
            _require(st_models == 200, f"Expected 200 on /v1/models, got {st_models}")
            report["models_endpoint_ids"] = [m["id"] for m in json.loads(raw_models)["data"]]

            alias = cfg.model_aliases.split(",")[0].strip() or cfg.model_id
            st_al, _, body_al, _ = _embed(cfg, api_key, s_alpha, model=alias)
            _require(
                st_al == 200 and body_al["model"] == cfg.model_id,
                f"Alias lookup failed or returned non-canonical model: status={st_al}",
            )
            v_alpha_1 = body_al["data"][0]["embedding"]

            st_r2, _, body_r2, _ = _embed(cfg, api_key, s_alpha)
            st_r3, _, body_r3, _ = _embed(cfg, api_key, s_alpha)
            _require(st_r2 == 200 and st_r3 == 200, "Repeated input requests failed")
            rep_diff = max(
                max_abs_diff(v_alpha_1, body_r2["data"][0]["embedding"]),
                max_abs_diff(v_alpha_1, body_r3["data"][0]["embedding"]),
            )

            st_sb, _, body_sb, _ = _embed(cfg, api_key, s_beta)
            st_sg, _, body_sg, _ = _embed(cfg, api_key, s_gamma)
            _require(st_sb == 200 and st_sg == 200, "Single input requests failed")
            v_beta_s = body_sb["data"][0]["embedding"]
            v_gamma_s = body_sg["data"][0]["embedding"]

            st_bat, rh_bat, body_bat, _ = _embed(cfg, api_key, [s_alpha, s_beta, s_gamma])
            _require(st_bat == 200, "Batch input request failed")
            vb = [item["embedding"] for item in body_bat["data"]]
            _require(
                [item["index"] for item in body_bat["data"]] == [0, 1, 2],
                "Batch response index ordering mismatch",
            )

            st_rev, _, body_rev, _ = _embed(cfg, api_key, [s_gamma, s_alpha, s_beta])
            _require(st_rev == 200, "Reordered batch request failed")
            vr = [item["embedding"] for item in body_rev["data"]]

            st_dup, _, body_dup, _ = _embed(cfg, api_key, [s_alpha, s_beta, s_alpha])
            _require(st_dup == 200, "Duplicate-in-batch request failed")
            vd = [item["embedding"] for item in body_dup["data"]]

            st_b64, _, body_b64, _ = _embed(
                cfg,
                api_key,
                [s_alpha, s_beta, s_gamma],
                encoding_format="base64",
            )
            _require(st_b64 == 200, "Base64 batch request failed")
            b64_diffs = []
            for idx in range(3):
                unpacked = list(
                    struct.unpack("<768f", base64.b64decode(body_b64["data"][idx]["embedding"]))
                )
                b64_diffs.append(max_abs_diff(vb[idx], unpacked))

            all_vecs = [v_alpha_1, v_beta_s, v_gamma_s, *vb, *vr, *vd]
            dims_ok = all(len(v) == 768 for v in all_vecs)
            finite_ok = all(math.isfinite(x) for v in all_vecs for x in v)
            norms = [l2_norm(v) for v in all_vecs]

            st_empty, _, body_empty, _ = _embed(cfg, api_key, "")
            st_uni, _, body_uni, _ = _embed(cfg, api_key, s_unicode)
            st_ml, _, body_ml, _ = _embed(
                cfg,
                api_key,
                [s_multilingual["en"], s_multilingual["fr"], s_multilingual["es"]],
            )
            empty_err_code = body_empty.get("error", {}).get("code") if isinstance(body_empty, dict) and isinstance(body_empty.get("error"), dict) else None
            _require(st_uni == 200 and st_ml == 200, "Unicode/multilingual requests failed")
            ml_vecs = [x["embedding"] for x in body_ml["data"]]

            st_sem, _, body_sem, _ = _embed(
                cfg,
                api_key,
                [s_related_1, s_related_2, s_unrelated],
            )
            _require(st_sem == 200, "Semantic smoke request failed")
            sem_vecs = [x["embedding"] for x in body_sem["data"]]

            tok_boundary_trunc: dict[str, dict[str, int]] = {}
            for label, txt in (("511", seq_511), ("512", seq_512), ("513", seq_513), ("600", seq_600)):
                st_t, rh_t, body_t, _ = _embed(cfg, api_key, txt)
                tok_boundary_trunc[label] = {
                    "status": st_t,
                    "prompt_tokens": int(body_t.get("usage", {}).get("prompt_tokens", -1)) if isinstance(body_t, dict) else -1,
                    "truncated_header": int(rh_t.get("x-ml1-truncated-count", -1)),
                }

            perf: dict[str, Any] = {
                "warmup_calls_per_batch_size": cfg.warmup_calls,
                "measured_calls_per_batch_size": cfg.measured_calls,
                "batches": {},
            }
            for bsz in cfg.batch_sizes:
                batch_inputs = [
                    f"Synthetic bench item {i}: {s_alpha if i % 2 == 0 else s_beta}"
                    for i in range(bsz)
                ]
                for _ in range(cfg.warmup_calls):
                    st_w, _, _, _ = _embed(cfg, api_key, batch_inputs)
                    _require(st_w == 200, f"Warmup call failed for batch={bsz}")
                lat_ms: list[float] = []
                for _ in range(cfg.measured_calls):
                    st_m, _, _, dt = _embed(cfg, api_key, batch_inputs)
                    _require(st_m == 200, f"Measured call failed for batch={bsz}")
                    lat_ms.append(dt)
                perf["batches"][str(bsz)] = summarize_latencies(lat_ms, bsz, rss_mib(proc.pid))

            report["headers_sample"] = {
                k: rh_bat[k]
                for k in (
                    "x-ml1-execution-mode",
                    "x-ml1-model-revision",
                    "x-ml1-embedding-dim",
                    "x-ml1-effective-normalization",
                    "x-ml1-norm-min",
                    "x-ml1-norm-max",
                    "x-ml1-device",
                    "x-ml1-requested-dtype",
                    "x-ml1-truncated-count",
                    "x-ml1-manifest-verified",
                )
            }
            report["checks"] = {
                "dimensions_all_768": dims_ok,
                "values_all_finite": finite_ok,
                "vectors_checked": len(all_vecs),
                "norm_min": round(min(norms), 8),
                "norm_max": round(max(norms), 8),
                "norm_max_dev_from_1": round(max(abs(n - 1.0) for n in norms), 8),
                "norm_within_predeclared_tol": (
                    max(abs(n - 1.0) for n in norms) <= PREDECLARED_TOLERANCES["unit_norm_abs_tol"]
                ),
                "repeated_identical_max_abs_diff": rep_diff,
                "repeated_identical_exact_equal": rep_diff == 0.0,
                "single_vs_batch_max_abs_diff": max(
                    max_abs_diff(v_alpha_1, vb[0]),
                    max_abs_diff(v_beta_s, vb[1]),
                    max_abs_diff(v_gamma_s, vb[2]),
                ),
                "batch_reorder_max_abs_diff": max(
                    max_abs_diff(vb[2], vr[0]),
                    max_abs_diff(vb[0], vr[1]),
                    max_abs_diff(vb[1], vr[2]),
                ),
                "duplicate_in_batch_max_abs_diff": max_abs_diff(vd[0], vd[2]),
                "duplicate_in_batch_exact_equal": max_abs_diff(vd[0], vd[2]) == 0.0,
                "float_vs_base64_max_abs_diff": max(b64_diffs),
                "direct_st_vs_endpoint_max_abs_diff": max(
                    max_abs_diff(direct_vecs[i], vb[i]) for i in range(3)
                ),
                "direct_st_vs_endpoint_exact_equal": (
                    max(max_abs_diff(direct_vecs[i], vb[i]) for i in range(3)) == 0.0
                ),
                "empty_input_status": st_empty,
                "empty_input_error_code": empty_err_code,
                "unicode_status": st_uni,
                "unicode_prompt_tokens": body_uni["usage"]["prompt_tokens"],
                "multilingual_cosines_smoke_only": {
                    "en_vs_fr": round(cosine(ml_vecs[0], ml_vecs[1]), 6),
                    "en_vs_es": round(cosine(ml_vecs[0], ml_vecs[2]), 6),
                },
                "semantic_smoke_only": {
                    "related_pair_cosine": round(cosine(sem_vecs[0], sem_vecs[1]), 6),
                    "unrelated_pair_1_cosine": round(cosine(sem_vecs[0], sem_vecs[2]), 6),
                    "unrelated_pair_2_cosine": round(cosine(sem_vecs[1], sem_vecs[2]), 6),
                },
                "tokenizer_counts": tok_counts_mock,
                "truncation_boundaries_truncate_mode": tok_boundary_trunc,
            }
            report["performance"] = perf
        finally:
            rc1, _ = _stop_server(proc, lf1)

        proc_err, lf_err = _start_server(cfg, api_key, truncation_policy="error", log_path=log_err)
        try:
            _wait_ready(cfg.host, cfg.port, cfg.ready_timeout_s)
            st_512e, _, _, _ = _embed(cfg, api_key, seq_512)
            st_513e, _, body_513e, _ = _embed(cfg, api_key, seq_513)
            err_513_code = (
                body_513e.get("error", {}).get("code")
                if isinstance(body_513e, dict) and isinstance(body_513e.get("error"), dict)
                else None
            )
            report["checks"]["truncation_boundaries_error_mode"] = {
                "512_status": st_512e,
                "513_status": st_513e,
                "513_error_code": err_513_code,
            }
        finally:
            rc_err, _ = _stop_server(proc_err, lf_err)

        proc2, lf2 = _start_server(cfg, api_key, truncation_policy="truncate", log_path=log2)
        try:
            ready2_s, ready2_body = _wait_ready(cfg.host, cfg.port, cfg.ready_timeout_s)
            st_rs, _, body_rs, _ = _embed(cfg, api_key, s_alpha)
            _require(st_rs == 200, "Offline restart inference request failed")
            restart_diff = max_abs_diff(v_alpha_1, body_rs["data"][0]["embedding"])
            report["offline_restart"] = {
                "ready_wait_s": round(ready2_s, 3),
                "manifest_verified": ready2_body["manifest_verified"],
                "research_ready": ready2_body["research_ready"],
                "upstream_revision_verified": ready2_body["upstream_revision_verified"],
                "repeat_vs_run1_max_abs_diff": restart_diff,
                "exact_equal_across_restart": restart_diff == 0.0,
            }
        finally:
            rc2, _ = _stop_server(proc2, lf2)

        combined_logs = "\n".join(
            [
                log1.read_text(encoding="utf-8"),
                log_err.read_text(encoding="utf-8"),
                log2.read_text(encoding="utf-8"),
            ]
        )
        forbidden = {
            "api_key": api_key,
            "s_alpha": s_alpha,
            "s_beta": s_beta,
            "s_gamma": s_gamma,
            "s_related_1": s_related_1,
            "s_unrelated": s_unrelated,
            "s_unicode": s_unicode,
            "mock_marker": mock_marker,
            "embedding_field": '"embedding"',
            "traceback": "Traceback",
        }
        leak_count, leak_categories = scan_stderr_for_leaks(combined_logs, forbidden)
        stderr_stats = classify_stderr_lines(combined_logs)
        report["shutdown_and_logging"] = {
            "exit_codes": {"run1": rc1, "error_mode_run": rc_err, "restart_run": rc2},
            **stderr_stats,
            "privacy_leaks_found_across_all_stderr": leak_count,
            "privacy_leak_categories": leak_categories,
        }

    report["validation"] = evaluate_validation_report(
        report,
        expected_model_id=cfg.model_id,
        expected_model_revision=cfg.model_revision,
        expected_device=cfg.device,
        expected_dtype=cfg.dtype,
        require_run_provenance=True,
    )
    cfg.out_path.parent.mkdir(parents=True, exist_ok=True)
    with cfg.out_path.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


def _write_sanitized_error_report(out_path: Path, model_dir: Path, error: BaseException) -> None:
    """Save a sanitized execution-error JSON without overwriting existing files or leaking secrets."""
    try:
        validate_output_path(out_path, model_dir)
    except ValueError:
        return
    payload = {
        "schema_version": VALIDATION_SCHEMA_VERSION,
        "failed_before_completion": True,
        "output_contains_raw_vectors": False,
        "output_contains_credentials": False,
        "output_contains_document_contents": False,
        "validation": {
            "verdict": "execution_error",
            "passed": False,
            "exit_code": EXIT_EXECUTION_ERROR,
            "error_type": type(error).__name__,
            "error_code": "execution_error",
        },
    }
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("x", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    except OSError:
        pass


def parse_args(argv: list[str] | None = None) -> ValidationConfig:
    parser = argparse.ArgumentParser(
        description=(
            "Opt-in offline real-model validation harness for the ML1 P08b local "
            "gtr-t5-base embedding endpoint. Uses harmless synthetic inputs only."
        )
    )
    parser.add_argument("--repo-root", type=Path, default=None, help="Repository root (auto-detected if omitted).")
    parser.add_argument("--model-dir", type=Path, default=None, help="Local snapshot directory (default: <repo-root>/shared/ml1/models/gtr-t5-base).")
    parser.add_argument("--manifest", type=Path, default=None, help="Local manifest v2 JSON (default: <repo-root>/shared/ml1/models/gtr-t5-base-manifest.json).")
    parser.add_argument("--out", type=Path, required=True, help="New JSON path for sanitized validation report (never overwrites existing files).")
    parser.add_argument("--host", default="127.0.0.1", help="Loopback bind host (default: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=8340, help="Provisional loopback port (default: 8340).")
    parser.add_argument("--model-id", default=DEFAULT_MODEL_ID, help="Canonical approved model ID.")
    parser.add_argument("--model-revision", default=DEFAULT_MODEL_REV, help="Canonical approved 40-hex revision.")
    parser.add_argument("--model-aliases", default=DEFAULT_MODEL_ALIAS, help="Comma-separated client lookup aliases.")
    parser.add_argument("--device", choices=("cpu", "mps"), default="cpu", help="Inference device (default: cpu).")
    parser.add_argument("--dtype", choices=("float32", "float16", "bfloat16"), default="float32", help="Model dtype (default: float32).")
    parser.add_argument("--cpu-threads", type=int, default=4, help="PyTorch CPU thread count (default: 4).")
    parser.add_argument("--warmup", type=int, default=3, help="Discarded warm-up calls per batch size (default: 3).")
    parser.add_argument("--iterations", type=int, default=10, help="Measured calls per batch size (default: 10).")
    parser.add_argument("--batch-sizes", default="1,8,16", help="Comma-separated batch sizes (default: 1,8,16).")
    parser.add_argument("--ready-timeout-s", type=float, default=90.0, help="Readiness timeout in seconds (default: 90).")
    parser.add_argument("--http-timeout-s", type=float, default=60.0, help="Per-request HTTP timeout in seconds (default: 60).")
    args = parser.parse_args(argv)

    if not is_loopback_host(args.host):
        parser.error(f"Refusing non-loopback host: {args.host!r}")
    if not (MIN_PORT <= args.port <= MAX_PORT):
        parser.error(f"--port must be between {MIN_PORT} and {MAX_PORT}, got {args.port}")
    if args.cpu_threads < 1:
        parser.error("--cpu-threads must be >= 1")
    if args.warmup < 0:
        parser.error("--warmup must be >= 0")
    if args.iterations < 1:
        parser.error("--iterations must be >= 1")
    if args.ready_timeout_s <= 0 or args.http_timeout_s <= 0:
        parser.error("Timeout arguments must be > 0")
    try:
        batch_sizes = parse_batch_sizes(args.batch_sizes)
        repo_root = args.repo_root.resolve() if args.repo_root is not None else detect_repo_root()
    except ValueError as exc:
        parser.error(str(exc))
    model_dir = args.model_dir if args.model_dir is not None else repo_root / "shared" / "ml1" / "models" / "gtr-t5-base"
    manifest_path = args.manifest if args.manifest is not None else repo_root / "shared" / "ml1" / "models" / "gtr-t5-base-manifest.json"
    return ValidationConfig(
        repo_root=repo_root,
        model_dir=model_dir,
        manifest_path=manifest_path,
        out_path=args.out,
        host=args.host,
        port=args.port,
        model_id=args.model_id,
        model_revision=args.model_revision,
        model_aliases=args.model_aliases,
        device=args.device,
        dtype=args.dtype,
        cpu_threads=args.cpu_threads,
        warmup_calls=args.warmup,
        measured_calls=args.iterations,
        batch_sizes=batch_sizes,
        ready_timeout_s=args.ready_timeout_s,
        http_timeout_s=args.http_timeout_s,
    )


def verify_report_file(report_path: Path, *, require_v2: bool = False) -> tuple[int, dict[str, Any]]:
    """Read-only verification of an existing validation-summary.json file (no model/torch needed)."""
    try:
        raw_text = report_path.read_text(encoding="utf-8")
        doc = json.loads(raw_text, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(f"Non-finite JSON constant: {c}")))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        return EXIT_INCOMPLETE_EVIDENCE, {
            "verdict": "incomplete_evidence",
            "passed": False,
            "exit_code": EXIT_INCOMPLETE_EVIDENCE,
            "checks_evaluated": 0,
            "validation_failures": [],
            "incomplete_reasons": [f"report_unreadable_or_invalid_json:{type(exc).__name__}"],
        }
    is_legacy_v1 = isinstance(doc, dict) and doc.get("schema_version") == 1 and not require_v2
    verdict = evaluate_validation_report(doc, require_run_provenance=not is_legacy_v1)
    if is_legacy_v1:
        verdict["schema_compatibility_mode"] = "legacy_v1_no_harness_provenance"
    return verdict["exit_code"], verdict


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if "--verify-report" in argv:
        vp = argparse.ArgumentParser(description="Verify an existing validation-summary.json offline.")
        vp.add_argument("--verify-report", type=Path, required=True)
        vp.add_argument("--require-v2", action="store_true")
        vargs = vp.parse_args(argv)
        code, verdict = verify_report_file(vargs.verify_report, require_v2=vargs.require_v2)
        print(json.dumps(verdict, indent=2, sort_keys=True))
        return code

    cfg = parse_args(argv)
    try:
        report = run_validation(cfg)
    except Exception as exc:  # noqa: BLE001 - preserve sanitized diagnostic record and exit 3
        _write_sanitized_error_report(cfg.out_path, cfg.model_dir, exc)
        diag = {
            "validation": {
                "verdict": "execution_error",
                "passed": False,
                "exit_code": EXIT_EXECUTION_ERROR,
                "error_type": type(exc).__name__,
                "error_code": "execution_error",
            }
        }
        print(json.dumps(diag, indent=2, sort_keys=True))
        return EXIT_EXECUTION_ERROR

    verdict = evaluate_validation_report(
        report,
        expected_model_id=cfg.model_id,
        expected_model_revision=cfg.model_revision,
        expected_device=cfg.device,
        expected_dtype=cfg.dtype,
        require_run_provenance=True,
    )
    if isinstance(report, dict):
        report["validation"] = verdict
    print(json.dumps(report if isinstance(report, dict) else {"validation": verdict}, indent=2, sort_keys=True))
    return verdict["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
