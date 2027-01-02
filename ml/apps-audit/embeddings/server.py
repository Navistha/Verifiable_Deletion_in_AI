"""CLI entrypoint for the ML1 local OpenAI-compatible embedding endpoint (P08b v2).

Subcommands:
- check-config    : validate config offline (zero model load, zero network, sanitized JSON)
- create-manifest : write-once deterministic ml1-model-manifest v2 JSON outside cache_dir
- verify-manifest : read-only SHA-256, completeness, no-symlink, and LFS metadata verification
- serve           : run the loopback-first HTTP server with graceful drain & SIGINT/SIGTERM

Precedence (lowest to highest): defaults < --env-file < shell os.environ < CLI flags.

Exit codes:
- 0 : clean exit / valid check
- 1 : runtime backend load failure or manifest verification/creation failure
- 2 : invalid usage, existing manifest output, or configuration refused
- 3 : HTTP bind failure
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading
from pathlib import Path
from typing import Any, Sequence

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from backends import (  # noqa: E402
    BackendError,
    create_backend,
    create_local_manifest,
    resolve_local_snapshot_dir,
    verify_local_manifest,
)
from config import ConfigError, EmbeddingConfig, config_from_env, parse_env_text  # noqa: E402
from service import EmbeddingService, PrivacyLogger, ThreadingEmbeddingServer  # noqa: E402


def _find_repo_root(start: Path) -> Path | None:
    for parent in (start, *start.parents):
        if (parent / "CODEOWNERS").is_file() and (parent / "DOCUMENTATION.md").is_file():
            return parent
    return None


def _load_env_map(env_file: str | None) -> dict[str, str]:
    merged = dict(os.environ)
    if env_file is not None:
        text = Path(env_file).read_text(encoding="utf-8")
        for key, value in parse_env_text(text).items():
            # Shell environment wins over env-file defaults.
            merged.setdefault(key, value)
    return merged


def _build_overrides(args: argparse.Namespace) -> dict[str, Any]:
    mapping = {
        "execution_mode": args.execution_mode,
        "host": args.host,
        "port": args.port,
        "auth_mode": args.auth_mode,
        "backend": args.backend,
        "model_id": args.model_id,
        "model_revision": args.model_revision,
        "model_aliases": args.model_aliases,
        "cache_dir": args.cache_dir,
        "manifest_path": args.manifest_path,
        "device": args.device,
        "dtype": args.dtype,
        "load_mode": args.load_mode,
        "truncation_policy": args.truncation_policy,
    }
    if args.allow_synthetic:
        mapping["allow_synthetic"] = True
    if args.allow_non_loopback:
        mapping["allow_non_loopback"] = True
    if args.no_normalize:
        mapping["normalize_embeddings"] = False
    if args.deterministic:
        mapping["deterministic"] = True
    return {k: v for k, v in mapping.items() if v is not None}


def _add_common_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--env-file", default=None, help="Optional KEY=VALUE file (never commit real tokens)")
    parser.add_argument("--execution-mode", choices=("research", "development"), default=None)
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--auth-mode", choices=("none", "bearer"), default=None)
    parser.add_argument("--backend", choices=("sentence-transformers", "synthetic"), default=None)
    parser.add_argument("--allow-synthetic", action="store_true", help="Explicit opt-in for synthetic test backend")
    parser.add_argument("--allow-non-loopback", action="store_true", help="Require bearer auth for non-loopback bind")
    parser.add_argument("--model-id", default=None)
    parser.add_argument("--model-revision", default=None)
    parser.add_argument("--model-aliases", default=None, help="Comma-separated model ID aliases")
    parser.add_argument("--cache-dir", default=None)
    parser.add_argument("--manifest-path", default=None)
    parser.add_argument("--device", choices=("cpu", "mps"), default=None)
    parser.add_argument("--dtype", choices=("float32", "float16", "bfloat16"), default=None)
    parser.add_argument("--load-mode", choices=("eager", "lazy"), default=None)
    parser.add_argument("--truncation-policy", choices=("truncate", "error"), default=None)
    parser.add_argument("--no-normalize", action="store_true")
    parser.add_argument("--deterministic", action="store_true")


def _print_json(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=True) + "\n")
    sys.stdout.flush()


def _resolve_config(args: argparse.Namespace) -> EmbeddingConfig:
    env_map = _load_env_map(args.env_file)
    return config_from_env(env_map, overrides=_build_overrides(args))


def _resolve_path(raw: str, repo_root: Path | None) -> Path:
    p = Path(raw)
    if p.is_absolute() or repo_root is None:
        return Path(os.path.abspath(str(p)))
    return Path(os.path.abspath(str(repo_root.resolve() / p)))


def _cmd_check_config(args: argparse.Namespace) -> int:
    cfg = _resolve_config(args)
    _print_json({"status": "valid", "config": cfg.safe_summary()})
    return 0


def _resolve_offline_verify_config(args: argparse.Namespace) -> EmbeddingConfig:
    """Validate model/manifest settings offline WITHOUT requiring HTTP bearer credentials or host bind."""
    env_map = _load_env_map(args.env_file)
    # Strip HTTP serving settings so offline verify-manifest never requires ML1_EMBED_API_KEY.
    for key in ("ML1_EMBED_API_KEY", "ML1_EMBED_AUTH_MODE", "ML1_EMBED_HOST", "ML1_EMBED_PORT", "ML1_EMBED_ALLOW_NON_LOOPBACK"):
        env_map.pop(key, None)
    overrides = _build_overrides(args)
    overrides.update(
        {
            "host": "127.0.0.1",
            "port": 8340,
            "allow_non_loopback": False,
            "auth_mode": "none",
            "api_key": None,
        }
    )
    return config_from_env(env_map, overrides=overrides)


def _cmd_create_manifest(args: argparse.Namespace) -> int:
    repo_root = _find_repo_root(HERE)
    env_map = _load_env_map(args.env_file)
    execution_mode = args.execution_mode or env_map.get("ML1_EMBED_EXECUTION_MODE") or "research"
    model_id = args.model_id or env_map.get("ML1_EMBED_MODEL_ID") or "sentence-transformers/gtr-t5-base"
    model_rev = args.model_revision or env_map.get("ML1_EMBED_MODEL_REVISION") or "9801579ce813fb37541e6098dffd17959fffcd6e"
    cache_raw = args.cache_dir or env_map.get("ML1_EMBED_CACHE_DIR") or "shared/ml1/models/gtr-t5-base"
    model_dir = _resolve_path(cache_raw, repo_root)
    out_path = _resolve_path(args.out, repo_root)
    summary = create_local_manifest(
        model_dir,
        out_path,
        model_id=model_id,
        model_revision=model_rev,
        execution_mode=execution_mode,
        include_docs=bool(args.include_docs),
    )
    _print_json(summary)
    return 0


def _cmd_verify_manifest(args: argparse.Namespace) -> int:
    repo_root = _find_repo_root(HERE)
    if args.manifest and args.manifest_path and args.manifest != args.manifest_path:
        _print_json({"status": "invalid_usage", "error_code": "manifest_path_conflict"})
        return 2
    if args.manifest and not args.manifest_path:
        args.manifest_path = args.manifest
    cfg = _resolve_offline_verify_config(args)
    manifest_arg = args.manifest or cfg.manifest_path
    if not manifest_arg:
        _print_json({"status": "invalid_usage", "error_code": "manifest_path_required"})
        return 2
    manifest_path = _resolve_path(manifest_arg, repo_root)
    cache_dir = cfg.resolve_cache_dir(repo_root)
    snapshot_dir = resolve_local_snapshot_dir(
        cache_dir,
        cfg.model_revision,
        allow_hub_cache=(cfg.execution_mode == "development"),
    )
    summary = verify_local_manifest(
        snapshot_dir,
        manifest_path,
        expected_model_id=cfg.model_id,
        expected_revision=cfg.model_revision,
        execution_mode=cfg.execution_mode,
    )
    _print_json(summary)
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    repo_root = _find_repo_root(HERE)
    cfg = _resolve_config(args)
    logger = PrivacyLogger()
    backend = create_backend(cfg, repo_root=repo_root)
    service = EmbeddingService(cfg, backend, logger=logger)

    if cfg.load_mode == "eager":
        try:
            service.ensure_loaded()
        except BackendError as exc:
            _print_json({"status": "failed", "error_code": exc.code})
            return 1

    try:
        httpd = ThreadingEmbeddingServer((cfg.host, cfg.port), service)
    except OSError as exc:
        logger.log(event="bind_failed", error_code=type(exc).__name__)
        service.shutdown()
        _print_json({"status": "bind_failed", "error_code": type(exc).__name__})
        return 3

    def _request_stop(signum: int, frame: Any) -> None:
        _ = (signum, frame)
        service.begin_shutdown()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, _request_stop)

    logger.log(
        event="service_listening",
        load_state=service.load_state()[0],
        synthetic_only=backend.info().synthetic_only,
        execution_mode=cfg.execution_mode,
    )
    try:
        httpd.serve_forever(poll_interval=0.2)
    finally:
        service.begin_shutdown()
        httpd.server_close()
        service.shutdown()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ML1 local OpenAI-compatible embedding endpoint (P08b v2)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check-config", help="Validate configuration offline without loading weights")
    _add_common_flags(p_check)

    p_create = sub.add_parser("create-manifest", help="Create a write-once ml1-model-manifest v2 JSON outside cache_dir (no HTTP auth required)")
    p_create.add_argument("--env-file", default=None)
    p_create.add_argument("--execution-mode", choices=("research", "development"), default=None)
    p_create.add_argument("--cache-dir", default=None)
    p_create.add_argument("--model-id", default=None)
    p_create.add_argument("--model-revision", default=None)
    p_create.add_argument("--out", required=True, help="Output manifest path (must not exist and must be outside cache_dir)")
    p_create.add_argument("--include-docs", action="store_true", help="Allow README.md and .gitattributes in snapshot")

    p_verify = sub.add_parser("verify-manifest", help="Verify local model snapshot SHA-256 values against a v2 manifest (no HTTP auth required)")
    _add_common_flags(p_verify)
    p_verify.add_argument("--manifest", default=None, help="Path to ml1-model-manifest v2 JSON file")

    p_serve = sub.add_parser("serve", help="Start the local OpenAI-compatible HTTP server")
    _add_common_flags(p_serve)

    args = parser.parse_args(argv)
    try:
        if args.command == "check-config":
            return _cmd_check_config(args)
        if args.command == "create-manifest":
            return _cmd_create_manifest(args)
        if args.command == "verify-manifest":
            return _cmd_verify_manifest(args)
        if args.command == "serve":
            return _cmd_serve(args)
    except ConfigError as exc:
        _print_json({"status": "config_error", "error_code": exc.code})
        return 2
    except BackendError as exc:
        _print_json({"status": "backend_error", "error_code": exc.code})
        return exc.http_status if exc.http_status in {1, 2} else 1
    except OSError as exc:
        _print_json({"status": "io_error", "error_code": type(exc).__name__})
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
