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


def validate_summary_consistency(doc: dict[str, Any]) -> list[str]:
    """Return a list of internal consistency errors in a validation-summary.json dict."""
    errors: list[str] = []
    for key in (
        "schema_version",
        "model_id",
        "model_revision",
        "predeclared_tolerances",
        "synthetic_inputs_only",
        "checks",
        "performance",
        "initialization",
        "shutdown_and_logging",
    ):
        if key not in doc:
            errors.append(f"missing_key:{key}")
    if errors:
        return errors
    if doc.get("synthetic_inputs_only") is not True:
        errors.append("synthetic_inputs_only_must_be_true")
    tol = doc["predeclared_tolerances"]
    checks = doc["checks"]
    if checks.get("dimensions_all_768") is not True:
        errors.append("dimensions_all_768_not_true")
    if checks.get("values_all_finite") is not True:
        errors.append("values_all_finite_not_true")
    if checks["norm_max_dev_from_1"] > tol["unit_norm_abs_tol"]:
        errors.append("norm_exceeds_tolerance")
    if checks["repeated_identical_max_abs_diff"] > tol["repeated_identical_tol"]:
        errors.append("repeated_identical_exceeds_tolerance")
    if checks["single_vs_batch_max_abs_diff"] > tol["single_vs_batch_max_abs_tol"]:
        errors.append("single_vs_batch_exceeds_tolerance")
    if checks["batch_reorder_max_abs_diff"] > tol["batch_reorder_max_abs_tol"]:
        errors.append("batch_reorder_exceeds_tolerance")
    if checks["duplicate_in_batch_max_abs_diff"] > tol["duplicate_in_batch_tol"]:
        errors.append("duplicate_in_batch_exceeds_tolerance")
    if checks["float_vs_base64_max_abs_diff"] > tol["float_vs_base64_max_abs_tol"]:
        errors.append("float_vs_base64_exceeds_tolerance")
    if checks["direct_st_vs_endpoint_max_abs_diff"] > tol["direct_st_vs_endpoint_tol"]:
        errors.append("direct_st_vs_endpoint_exceeds_tolerance")
    batches = doc["performance"].get("batches", {})
    if not isinstance(batches, dict) or not batches:
        errors.append("performance_batches_empty")
    else:
        for raw_bsz, row in batches.items():
            bsz = int(raw_bsz)
            expected_tput = round(bsz / (float(row["mean_ms"]) / 1000.0), 2)
            if abs(float(row["throughput_items_per_s"]) - expected_tput) > 0.05:
                errors.append(f"throughput_mismatch_batch_{raw_bsz}")
            if not (row["min_ms"] <= row["median_ms"] <= row["p95_ms"] <= row["max_ms"]):
                errors.append(f"latency_order_invalid_batch_{raw_bsz}")
    logging_info = doc["shutdown_and_logging"]
    if logging_info.get("privacy_leaks_found_across_all_stderr") != 0:
        errors.append("privacy_leaks_nonzero")
    if any(code != 0 for code in logging_info.get("exit_codes", {}).values()):
        errors.append("nonzero_exit_code")
    return errors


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
            _require(
                st_empty == 400 and body_empty["error"]["code"] == "empty_input",
                "Empty input did not return expected 400/empty_input",
            )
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
                _require(st_t == 200, f"Truncate-mode token check failed at {label}")
                tok_boundary_trunc[label] = {
                    "status": st_t,
                    "prompt_tokens": body_t["usage"]["prompt_tokens"],
                    "truncated_header": int(rh_t["x-ml1-truncated-count"]),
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
                "empty_input_error_code": body_empty["error"]["code"],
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
            report["checks"]["truncation_boundaries_error_mode"] = {
                "512_status": st_512e,
                "513_status": st_513e,
                "513_error_code": body_513e["error"]["code"],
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

    cfg.out_path.parent.mkdir(parents=True, exist_ok=True)
    with cfg.out_path.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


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


def main(argv: list[str] | None = None) -> int:
    cfg = parse_args(argv)
    report = run_validation(cfg)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
