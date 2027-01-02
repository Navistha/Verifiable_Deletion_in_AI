"""Embedding backend protocol, dir-fd no-symlink manifest verifier, and adapters (ML1 P08b v2).

No model weights are downloaded and no ML packages are imported at module import time.
`SyntheticDeterministicBackend` uses the Python standard library only and is strictly
for offline unit tests and development; it is refused when execution_mode='research'.

Filesystem policy:
- Uses dir_fd step-by-step traversal with O_RDONLY | O_DIRECTORY | O_NOFOLLOW across the
  snapshot root, every intermediate subdirectory (e.g., 1_Pooling, 2_Dense), and leaf files.
- Refuses symlinked snapshot roots, symlinked subdirectories, symlinked files, symlinked
  manifest paths, unexpected unmanifested files/directories, FIFOs, sockets, and devices.
- Fails closed with `filesystem_unsupported` if O_NOFOLLOW or O_DIRECTORY is unavailable.

Provenance separation:
- `local_file_integrity`     : bytes match the supplied manifest SHA-256 + sizes.
- `manifest_completeness`    : exact coverage of all 12 runtime-loading gtr-t5-base files
                               with zero unmanifested extra files in the snapshot dir.
- `model_source_provenance`  : compares LFS files against recorded HF API LFS digests
                               (local manifest alone stays `local_manifest_only_unproven`).
- `upstream_revision_verified`: ALWAYS False (local hash / API digest checks are NOT an
                               independent cryptographic signature of upstream release origin).
"""
from __future__ import annotations

import dataclasses
import errno
import hashlib
import json
import math
import os
import stat
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol

from config import (
    APPROVED_RESEARCH_MODEL_IDS,
    DEFAULT_MODEL_ID,
    DEFAULT_MODEL_REVISION,
    EXPECTED_DIMENSION,
    EXPECTED_GTR_LFS_DIGESTS,
    EXPECTED_GTR_MODULE_SPECS,
    EXPECTED_MAX_SEQ_LENGTH,
    MODEL_ID_RE,
    OPTIONAL_GTR_DOC_FILES,
    REQUIRED_GTR_FILES,
    REVISION_SHA_RE,
    SHA256_HEX_RE,
    EmbeddingConfig,
    approved_research_spec,
)

MANIFEST_FORMAT = "ml1-model-manifest"
MANIFEST_SCHEMA_VERSION = 2
STREAM_CHUNK_BYTES = 1024 * 1024
EXPECTED_EXTRA_IDS = tuple(f"<extra_id_{i}>" for i in range(100))


class BackendError(RuntimeError):
    """Sanitized backend failure carrying a fixed code (never raw input text or secrets)."""

    def __init__(self, code: str, message: str, *, http_status: int = 500) -> None:
        super().__init__(message)
        self.code = code
        self.safe_message = message
        self.http_status = http_status


@dataclasses.dataclass(frozen=True)
class EncodeBatchResult:
    """Internal output returned by an EmbeddingBackend implementation."""

    vectors: tuple[tuple[float, ...], ...]
    prompt_tokens: int
    truncated_count: int


@dataclasses.dataclass(frozen=True)
class BackendInfo:
    """Safe runtime identity surfaced by /ready and response metadata headers."""

    backend_kind: str
    synthetic_only: bool
    model_id: str
    model_revision: str
    dimension: int
    max_seq_length: int
    device: str
    requested_dtype: str
    requested_normalize_embeddings: bool
    pipeline_has_normalize_module: bool | None
    effective_normalization: str
    offline_mode: bool
    local_file_integrity: str
    manifest_completeness: str
    model_source_provenance: str
    upstream_revision_verified: bool
    manifest_verified: bool
    research_ready: bool


class EmbeddingBackend(Protocol):
    """Minimal pluggable encoder interface."""

    def info(self) -> BackendInfo: ...

    def load(self) -> None: ...

    def encode(self, texts: Sequence[str]) -> EncodeBatchResult: ...

    def close(self) -> None: ...


def _require_nofollow_flags() -> tuple[int, int]:
    nofollow = getattr(os, "O_NOFOLLOW", None)
    directory = getattr(os, "O_DIRECTORY", None)
    if nofollow is None or directory is None:
        raise BackendError(
            "filesystem_unsupported",
            "Platform does not expose O_NOFOLLOW and O_DIRECTORY required for safe model checks",
            http_status=503,
        )
    return int(nofollow), int(directory)


def _is_safe_rel_path(rel: str) -> bool:
    if not isinstance(rel, str) or not rel or "\x00" in rel or "\\" in rel:
        return False
    p = Path(rel)
    if p.is_absolute():
        return False
    parts = p.parts
    return bool(parts) and all(part not in {"", ".", ".."} for part in parts)


def _map_fs_error(exc: OSError, *, symlink_code: str = "symlink_refused", missing_code: str = "model_file_missing") -> BackendError:
    if exc.errno == errno.ELOOP:
        return BackendError(symlink_code, "Symlink component is refused by no-symlink policy", http_status=503)
    if exc.errno == errno.ENOENT:
        return BackendError(missing_code, "Required model path does not exist", http_status=503)
    if exc.errno == errno.ENOTDIR:
        return BackendError("directory_expected", "Expected a regular directory component", http_status=503)
    if exc.errno == errno.EISDIR:
        return BackendError("model_file_not_regular", "Expected a regular file, got directory", http_status=503)
    return BackendError("model_file_unreadable", "Model path could not be accessed safely", http_status=503)


def _open_dir_nofollow(path: Path, *, missing_code: str = "model_dir_missing") -> int:
    """Open `path` itself without following a symlink leaf; reject non-directories."""
    nofollow, directory = _require_nofollow_flags()
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise _map_fs_error(exc, missing_code=missing_code) from exc
    if stat.S_ISLNK(st.st_mode):
        raise BackendError("symlink_refused", "Model root directory must not be a symlink", http_status=503)
    if not stat.S_ISDIR(st.st_mode):
        raise BackendError("directory_expected", "Model root path must be a directory", http_status=503)
    try:
        fd = os.open(str(path), os.O_RDONLY | directory | nofollow)
    except OSError as exc:
        raise _map_fs_error(exc, missing_code=missing_code) from exc
    st_fd = os.fstat(fd)
    if not stat.S_ISDIR(st_fd.st_mode) or (st.st_dev, st.st_ino) != (st_fd.st_dev, st_fd.st_ino):
        os.close(fd)
        raise BackendError("model_path_changed", "Model directory identity changed during open", http_status=503)
    return fd


def _open_subdir_nofollow(parent_fd: int, name: str) -> int:
    nofollow, directory = _require_nofollow_flags()
    try:
        st = os.lstat(name, dir_fd=parent_fd)
    except OSError as exc:
        raise _map_fs_error(exc) from exc
    if stat.S_ISLNK(st.st_mode):
        raise BackendError("symlink_refused", "Model subdirectory must not be a symlink", http_status=503)
    if not stat.S_ISDIR(st.st_mode):
        raise BackendError("directory_expected", "Expected a regular model subdirectory", http_status=503)
    try:
        fd = os.open(name, os.O_RDONLY | directory | nofollow, dir_fd=parent_fd)
    except OSError as exc:
        raise _map_fs_error(exc) from exc
    st_fd = os.fstat(fd)
    if not stat.S_ISDIR(st_fd.st_mode) or (st.st_dev, st.st_ino) != (st_fd.st_dev, st_fd.st_ino):
        os.close(fd)
        raise BackendError("model_path_changed", "Model subdirectory identity changed during open", http_status=503)
    return fd


def _open_rel_file_nofollow(root_fd: int, rel: str) -> int:
    """Traverse every directory component under root_fd with O_DIRECTORY | O_NOFOLLOW."""
    if not _is_safe_rel_path(rel):
        raise BackendError("manifest_unsafe_path", "Unsafe relative model path", http_status=503)
    nofollow, _ = _require_nofollow_flags()
    parts = Path(rel).parts
    dir_fds: list[int] = []
    cur_fd = root_fd
    try:
        for seg in parts[:-1]:
            nxt = _open_subdir_nofollow(cur_fd, seg)
            dir_fds.append(nxt)
            cur_fd = nxt
        try:
            file_fd = os.open(parts[-1], os.O_RDONLY | nofollow, dir_fd=cur_fd)
        except OSError as exc:
            raise _map_fs_error(exc) from exc
        st = os.fstat(file_fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(file_fd)
            raise BackendError("model_file_not_regular", "Model entry is not a regular file", http_status=503)
        return file_fd
    finally:
        for fd in reversed(dir_fds):
            os.close(fd)


def _sha256_fd(fd: int) -> tuple[str, int]:
    st_before = os.fstat(fd)
    if not stat.S_ISREG(st_before.st_mode):
        raise BackendError("model_file_not_regular", "Model entry is not a regular file", http_status=503)
    os.lseek(fd, 0, os.SEEK_SET)
    digest = hashlib.sha256()
    total = 0
    while True:
        chunk = os.read(fd, STREAM_CHUNK_BYTES)
        if not chunk:
            break
        digest.update(chunk)
        total += len(chunk)
    st_after = os.fstat(fd)
    if (st_before.st_size, st_before.st_mtime_ns) != (st_after.st_size, st_after.st_mtime_ns):
        raise BackendError("model_file_modified", "Model file changed during hashing", http_status=503)
    return digest.hexdigest(), total


def _sha256_rel_nofollow(root_fd: int, rel: str) -> tuple[str, int]:
    fd = _open_rel_file_nofollow(root_fd, rel)
    try:
        return _sha256_fd(fd)
    finally:
        os.close(fd)


def _read_json_fd_strict(fd: int, *, max_bytes: int = 256 * 1024, err_prefix: str = "metadata") -> Any:
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        raise BackendError(f"{err_prefix}_not_regular", "Metadata entry is not a regular file", http_status=503)
    if st.st_size > max_bytes:
        raise BackendError(f"{err_prefix}_too_large", "Metadata file exceeds size limit", http_status=503)
    os.lseek(fd, 0, os.SEEK_SET)
    buf = bytearray()
    while len(buf) <= max_bytes:
        chunk = os.read(fd, min(65536, max_bytes - len(buf) + 1))
        if not chunk:
            break
        buf.extend(chunk)
    if len(buf) > max_bytes:
        raise BackendError(f"{err_prefix}_too_large", "Metadata file exceeds size limit", http_status=503)

    def _no_dups(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in pairs:
            if k in out:
                raise BackendError(f"{err_prefix}_duplicate_key", "Duplicate JSON key in metadata", http_status=503)
            out[k] = v
        return out

    def _no_const(_tok: str) -> None:
        raise BackendError(f"{err_prefix}_invalid_json", "Non-finite JSON constant in metadata", http_status=503)

    try:
        return json.loads(bytes(buf).decode("utf-8", errors="strict"), object_pairs_hook=_no_dups, parse_constant=_no_const)
    except BackendError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise BackendError(f"{err_prefix}_invalid_json", "Metadata file is not valid JSON", http_status=503) from exc


def _read_rel_json_nofollow(root_fd: int, rel: str, *, max_bytes: int = 256 * 1024) -> Any:
    fd = _open_rel_file_nofollow(root_fd, rel)
    try:
        return _read_json_fd_strict(fd, max_bytes=max_bytes, err_prefix="metadata")
    finally:
        os.close(fd)


def _open_manifest_nofollow(manifest_path: Path) -> int:
    nofollow, directory = _require_nofollow_flags()
    if not manifest_path.name or manifest_path.name in {".", ".."}:
        raise BackendError("manifest_not_regular", "Manifest path must name a regular file", http_status=503)
    parent = manifest_path.parent
    try:
        pst = os.lstat(parent)
    except OSError as exc:
        raise _map_fs_error(exc, missing_code="manifest_missing") from exc
    if stat.S_ISLNK(pst.st_mode):
        raise BackendError("symlink_refused", "Manifest parent directory must not be a symlink", http_status=503)
    if not stat.S_ISDIR(pst.st_mode):
        raise BackendError("directory_expected", "Manifest parent path must be a directory", http_status=503)
    try:
        parent_fd = os.open(str(parent), os.O_RDONLY | directory | nofollow)
    except OSError as exc:
        raise _map_fs_error(exc, missing_code="manifest_missing") from exc
    try:
        pst_fd = os.fstat(parent_fd)
        if not stat.S_ISDIR(pst_fd.st_mode) or (pst.st_dev, pst.st_ino) != (pst_fd.st_dev, pst_fd.st_ino):
            raise BackendError("model_path_changed", "Manifest parent directory identity changed during open", http_status=503)
        try:
            st = os.lstat(manifest_path.name, dir_fd=parent_fd)
        except OSError as exc:
            raise _map_fs_error(exc, missing_code="manifest_missing") from exc
        if stat.S_ISLNK(st.st_mode):
            raise BackendError("symlink_refused", "Manifest path must not be a symlink", http_status=503)
        if not stat.S_ISREG(st.st_mode):
            raise BackendError("manifest_not_regular", "Manifest path must be a regular file", http_status=503)
        try:
            fd = os.open(manifest_path.name, os.O_RDONLY | nofollow, dir_fd=parent_fd)
        except OSError as exc:
            raise _map_fs_error(exc, missing_code="manifest_missing") from exc
        st_fd = os.fstat(fd)
        if not stat.S_ISREG(st_fd.st_mode) or (st.st_dev, st.st_ino) != (st_fd.st_dev, st_fd.st_ino):
            os.close(fd)
            raise BackendError("manifest_not_regular", "Manifest path must be a stable regular file", http_status=503)
        return fd
    finally:
        os.close(parent_fd)


def _walk_snapshot_files_nofollow(root_fd: int) -> list[str]:
    """Enumerate every regular file under root_fd via dir_fd; refuse symlinks, dirs w/o access, specials."""
    results: list[str] = []

    def _walk(cur_fd: int, prefix: str) -> None:
        with os.scandir(cur_fd) as it:
            entries = sorted(it, key=lambda e: e.name)
        for entry in entries:
            rel = f"{prefix}{entry.name}" if not prefix else f"{prefix}/{entry.name}"
            if entry.name in {".", ".."}:
                continue
            try:
                st = os.lstat(entry.name, dir_fd=cur_fd)
            except OSError as exc:
                raise _map_fs_error(exc) from exc
            if stat.S_ISLNK(st.st_mode):
                raise BackendError("symlink_refused", "Snapshot directory contains a symlink", http_status=503)
            if stat.S_ISDIR(st.st_mode):
                sub_fd = _open_subdir_nofollow(cur_fd, entry.name)
                try:
                    _walk(sub_fd, rel)
                finally:
                    os.close(sub_fd)
            elif stat.S_ISREG(st.st_mode):
                results.append(rel)
            else:
                raise BackendError("model_entry_unsupported", "Snapshot directory contains an unsupported entry type", http_status=503)

    _walk(root_fd, "")
    return sorted(results)


def _compute_entries_sha256(files_map: dict[str, dict[str, Any]]) -> str:
    canonical = json.dumps(files_map, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def resolve_local_snapshot_dir(cache_dir: Path, expected_revision: str, *, allow_hub_cache: bool = False) -> Path:
    """Resolve a flat snapshot directory (no symlinks). Hub symlink layout is opt-in only."""
    root_fd = _open_dir_nofollow(cache_dir, missing_code="model_dir_missing")
    try:
        try:
            os.lstat("modules.json", dir_fd=root_fd)
            return cache_dir
        except OSError as exc:
            if exc.errno != errno.ENOENT:
                raise _map_fs_error(exc) from exc
        if not allow_hub_cache:
            raise BackendError(
                "model_revision_missing",
                "Flat model snapshot (with modules.json) was not found at cache_dir",
                http_status=503,
            )
    finally:
        os.close(root_fd)

    hub_snap = cache_dir / "snapshots" / expected_revision
    snap_fd = _open_dir_nofollow(hub_snap, missing_code="model_revision_missing")
    os.close(snap_fd)
    return hub_snap


def verify_gtr_snapshot_structure(
    model_dir: Path,
    *,
    expected_dim: int = EXPECTED_DIMENSION,
    max_seq_length: int = EXPECTED_MAX_SEQ_LENGTH,
) -> None:
    """Strictly validate all pinned gtr-t5-base config files and module pipeline via dir_fd."""
    root_fd = _open_dir_nofollow(model_dir, missing_code="model_dir_missing")
    try:
        # 1. Exact modules.json sequence, count, indices, names, paths, types, and keys
        modules = _read_rel_json_nofollow(root_fd, "modules.json")
        if not isinstance(modules, list) or len(modules) != len(EXPECTED_GTR_MODULE_SPECS):
            raise BackendError("model_modules_mismatch", "Local modules.json count does not match gtr-t5-base", http_status=503)
        for observed, expected in zip(modules, EXPECTED_GTR_MODULE_SPECS):
            if not isinstance(observed, dict) or set(observed.keys()) != set(expected.keys()):
                raise BackendError("model_modules_mismatch", "Local modules.json entry structure mismatch", http_status=503)
            for key, exp_val in expected.items():
                obs_val = observed[key]
                if key == "idx":
                    if not _is_strict_int(obs_val) or obs_val != exp_val:
                        raise BackendError("model_modules_mismatch", "Local modules.json idx mismatch", http_status=503)
                elif type(obs_val) is not str or obs_val != exp_val:
                    raise BackendError("model_modules_mismatch", f"Local modules.json {key} mismatch", http_status=503)

        # 2. Ensure 3_Normalize (parameterless in upstream repo) is not replaced by a symlink
        try:
            st_norm = os.lstat("3_Normalize", dir_fd=root_fd)
            if stat.S_ISLNK(st_norm.st_mode):
                raise BackendError("symlink_refused", "3_Normalize must not be a symlink", http_status=503)
            raise BackendError("model_unexpected_directory", "Unexpected 3_Normalize path in pinned gtr-t5-base snapshot", http_status=503)
        except OSError as exc:
            if exc.errno != errno.ENOENT:
                raise _map_fs_error(exc) from exc

        # 3. config.json (verified exact values at revision 9801579ce8...)
        cfg = _read_rel_json_nofollow(root_fd, "config.json")
        if not isinstance(cfg, dict):
            raise BackendError("model_config_mismatch", "Local config.json must be an object", http_status=503)
        int_checks = {
            "d_model": expected_dim,
            "d_ff": 3072,
            "d_kv": 64,
            "num_layers": 12,
            "num_heads": 12,
            "n_positions": EXPECTED_MAX_SEQ_LENGTH,
            "vocab_size": 32128,
            "pad_token_id": 0,
            "eos_token_id": 1,
        }
        for key, exp_val in int_checks.items():
            if not _is_strict_int(cfg.get(key)) or cfg.get(key) != exp_val:
                raise BackendError("model_config_mismatch", f"Local config.json {key} mismatch", http_status=503)
        if cfg.get("model_type") != "t5" or cfg.get("architectures") != ["T5EncoderModel"]:
            raise BackendError("model_config_mismatch", "Local config.json architecture mismatch", http_status=503)
        if cfg.get("torch_dtype") != "float16":
            raise BackendError("model_config_mismatch", "Local config.json torch_dtype mismatch", http_status=503)

        # 4. config_sentence_transformers.json
        cst = _read_rel_json_nofollow(root_fd, "config_sentence_transformers.json")
        if not isinstance(cst, dict) or not isinstance(cst.get("__version__"), dict):
            raise BackendError("model_config_mismatch", "Local config_sentence_transformers.json mismatch", http_status=503)

        # 5. sentence_bert_config.json (snapshot must be 512; caller cap must be <= 512)
        sbert = _read_rel_json_nofollow(root_fd, "sentence_bert_config.json")
        if not isinstance(sbert, dict):
            raise BackendError("model_seq_length_mismatch", "Local sentence_bert_config.json must be an object", http_status=503)
        sbert_max = sbert.get("max_seq_length")
        if (
            not _is_strict_int(sbert_max)
            or sbert_max != EXPECTED_MAX_SEQ_LENGTH
            or not _is_strict_int(max_seq_length)
            or max_seq_length > sbert_max
        ):
            raise BackendError("model_seq_length_mismatch", "Local sentence_bert_config.json max_seq_length mismatch", http_status=503)
        if sbert.get("do_lower_case") is not False:
            raise BackendError("model_config_mismatch", "Local sentence_bert_config.json do_lower_case must be false", http_status=503)

        # 6. 1_Pooling/config.json
        pooling = _read_rel_json_nofollow(root_fd, "1_Pooling/config.json")
        if not isinstance(pooling, dict):
            raise BackendError("model_pooling_mismatch", "Local 1_Pooling/config.json must be an object", http_status=503)
        if (
            not _is_strict_int(pooling.get("word_embedding_dimension"))
            or pooling.get("word_embedding_dimension") != expected_dim
            or pooling.get("pooling_mode_mean_tokens") is not True
            or pooling.get("pooling_mode_cls_token") is not False
            or pooling.get("pooling_mode_max_tokens") is not False
            or pooling.get("pooling_mode_mean_sqrt_len_tokens") is not False
        ):
            raise BackendError("model_pooling_mismatch", "Local 1_Pooling/config.json mismatch", http_status=503)

        # 7. 2_Dense/config.json
        dense = _read_rel_json_nofollow(root_fd, "2_Dense/config.json")
        if not isinstance(dense, dict):
            raise BackendError("model_dense_mismatch", "Local 2_Dense/config.json must be an object", http_status=503)
        if (
            not _is_strict_int(dense.get("in_features"))
            or dense.get("in_features") != expected_dim
            or not _is_strict_int(dense.get("out_features"))
            or dense.get("out_features") != expected_dim
            or dense.get("bias") is not False
            or dense.get("activation_function") != "torch.nn.modules.linear.Identity"
        ):
            raise BackendError("model_dense_mismatch", "Local 2_Dense/config.json mismatch", http_status=503)

        # 8. tokenizer_config.json
        tok_cfg = _read_rel_json_nofollow(root_fd, "tokenizer_config.json")
        if not isinstance(tok_cfg, dict):
            raise BackendError("model_tokenizer_mismatch", "Local tokenizer_config.json must be an object", http_status=503)
        if (
            tok_cfg.get("tokenizer_class") != "T5Tokenizer"
            or not _is_strict_int(tok_cfg.get("model_max_length"))
            or tok_cfg.get("model_max_length") != EXPECTED_MAX_SEQ_LENGTH
            or tok_cfg.get("pad_token") != "<pad>"
            or tok_cfg.get("eos_token") != "</s>"
            or tok_cfg.get("unk_token") != "<unk>"
        ):
            raise BackendError("model_tokenizer_mismatch", "Local tokenizer_config.json mismatch", http_status=503)

        # 9. special_tokens_map.json
        stm = _read_rel_json_nofollow(root_fd, "special_tokens_map.json")
        if not isinstance(stm, dict):
            raise BackendError("model_tokenizer_mismatch", "Local special_tokens_map.json must be an object", http_status=503)
        add_toks = stm.get("additional_special_tokens")
        if (
            stm.get("pad_token") != "<pad>"
            or stm.get("eos_token") != "</s>"
            or stm.get("unk_token") != "<unk>"
            or not isinstance(add_toks, list)
            or tuple(add_toks) != EXPECTED_EXTRA_IDS
        ):
            raise BackendError("model_tokenizer_mismatch", "Local special_tokens_map.json mismatch", http_status=503)

        # 10. Confirm all 12 runtime-loading files exist as non-symlink regular files via dir_fd
        for rel in REQUIRED_GTR_FILES:
            fd = _open_rel_file_nofollow(root_fd, rel)
            os.close(fd)
    finally:
        os.close(root_fd)


def _require_approved_research_pair(model_id: str, model_revision: str) -> dict[str, Any]:
    if model_id not in APPROVED_RESEARCH_MODEL_IDS:
        raise BackendError(
            "unapproved_research_model_id",
            "Research mode requires an approved canonical model_id (aliases are client-only)",
            http_status=2,
        )
    spec = approved_research_spec(model_id, model_revision)
    if spec is None:
        raise BackendError(
            "unapproved_research_model_revision",
            "Research mode requires the approved immutable revision bound to model_id",
            http_status=2,
        )
    return spec


def _expected_lfs_digests_for(expected_model_id: str, expected_revision: str) -> dict[str, tuple[str, int]] | None:
    if (expected_model_id, expected_revision) == (DEFAULT_MODEL_ID, DEFAULT_MODEL_REVISION):
        return EXPECTED_GTR_LFS_DIGESTS
    return None


def _check_expected_lfs_digests(
    files_map: dict[str, dict[str, Any]],
    expected_model_id: str,
    expected_revision: str,
) -> str:
    expected = _expected_lfs_digests_for(expected_model_id, expected_revision)
    if expected is None:
        return "local_manifest_only_unproven"
    for rel, (exp_sha, exp_size) in expected.items():
        entry = files_map.get(rel)
        if entry is None:
            return "incomplete"
        if entry.get("sha256") != exp_sha or entry.get("size") != exp_size:
            return "mismatch"
    return "matched_recorded_hf_lfs_digests"


def verify_local_manifest(
    model_dir: Path,
    manifest_path: Path,
    *,
    expected_model_id: str,
    expected_revision: str,
    execution_mode: str = "research",
    require_complete_gtr: bool | None = None,
    verify_recorded_lfs: bool | None = None,
    verify_structure: bool | None = None,
) -> dict[str, Any]:
    """Read-only SHA-256, completeness, no-symlink, architecture, and provenance verification (v2)."""
    if execution_mode not in {"research", "development"}:
        raise BackendError("invalid_execution_mode", "execution_mode must be 'research' or 'development'", http_status=2)

    spec: dict[str, Any] | None = None
    if execution_mode == "research":
        spec = _require_approved_research_pair(expected_model_id, expected_revision)
        if require_complete_gtr is False or verify_recorded_lfs is False or verify_structure is False:
            raise BackendError(
                "research_policy_override_refused",
                "Research mode forbids disabling completeness, architecture, or recorded-LFS provenance checks",
                http_status=2,
            )
        must_complete = True
        check_lfs = True
        check_struct = True
    else:
        spec = approved_research_spec(expected_model_id, expected_revision)
        is_approved = spec is not None
        must_complete = is_approved if require_complete_gtr is None else require_complete_gtr
        check_lfs = is_approved if verify_recorded_lfs is None else verify_recorded_lfs
        check_struct = is_approved if verify_structure is None else verify_structure

    mfd = _open_manifest_nofollow(manifest_path)
    try:
        doc = _read_json_fd_strict(mfd, err_prefix="manifest")
    finally:
        os.close(mfd)

    if not isinstance(doc, dict):
        raise BackendError("manifest_invalid", "Manifest root must be a JSON object", http_status=503)
    if doc.get("format") != MANIFEST_FORMAT or not _is_strict_int(doc.get("schema_version")) or doc.get("schema_version") != MANIFEST_SCHEMA_VERSION:
        raise BackendError("manifest_schema_unsupported", "Unsupported model manifest format or version", http_status=503)
    if doc.get("model_id") != expected_model_id:
        raise BackendError("manifest_model_mismatch", "Manifest model_id does not match configuration", http_status=503)
    if doc.get("model_revision") != expected_revision:
        raise BackendError("manifest_revision_mismatch", "Manifest model_revision does not match configuration", http_status=503)
    if doc.get("upstream_revision_verified") is not False:
        raise BackendError("manifest_contradictory", "Manifest must set upstream_revision_verified=false (cannot self-attest upstream verification)", http_status=503)

    if must_complete:
        expected_scope = spec["manifest_scope"] if spec is not None else "complete_gtr_t5_base_safetensors_v1"
        if doc.get("manifest_scope") != expected_scope:
            raise BackendError("manifest_contradictory", "Manifest manifest_scope does not match approved complete snapshot scope", http_status=503)
    allowed_prov = {"local_manifest_only_unproven", "matched_recorded_hf_lfs_digests"}
    declared_prov = doc.get("upstream_provenance_status")
    if declared_prov is not None and (type(declared_prov) is not str or declared_prov not in allowed_prov):
        raise BackendError("manifest_contradictory", "Manifest upstream_provenance_status is unsupported or contradictory", http_status=503)
    if execution_mode == "research" and declared_prov != "matched_recorded_hf_lfs_digests":
        raise BackendError("manifest_contradictory", "Research manifest must declare upstream_provenance_status='matched_recorded_hf_lfs_digests'", http_status=503)

    files = doc.get("files")
    if not isinstance(files, dict) or not files:
        raise BackendError("manifest_files_invalid", "Manifest files map must be a non-empty object", http_status=503)

    normalized_map: dict[str, dict[str, Any]] = {}
    for rel, meta in files.items():
        if not _is_safe_rel_path(rel):
            raise BackendError("manifest_unsafe_path", "Manifest contains an unsafe relative path", http_status=503)
        if not isinstance(meta, dict) or set(meta.keys()) != {"sha256", "size"}:
            raise BackendError("manifest_entry_invalid", "Manifest file entry must contain exactly sha256 and size", http_status=503)
        exp_sha = meta.get("sha256")
        exp_size = meta.get("size")
        if not isinstance(exp_sha, str) or not SHA256_HEX_RE.fullmatch(exp_sha):
            raise BackendError("manifest_hash_invalid", "Manifest SHA-256 must be 64 lowercase hex chars", http_status=503)
        if not _is_strict_int(exp_size) or exp_size < 0:
            raise BackendError("manifest_size_invalid", "Manifest size must be a non-negative integer", http_status=503)
        normalized_map[rel] = {"sha256": exp_sha, "size": exp_size}

    expected_entries_sha = _compute_entries_sha256(normalized_map)
    if doc.get("entries_sha256") != expected_entries_sha:
        raise BackendError("manifest_entries_hash_mismatch", "Manifest entries_sha256 does not match files map", http_status=503)

    manifest_keys = set(normalized_map.keys())
    if must_complete:
        required_set = set(spec["required_files"] if spec is not None else REQUIRED_GTR_FILES)
        optional_docs = spec["optional_doc_files"] if spec is not None else OPTIONAL_GTR_DOC_FILES
        missing_req = sorted(required_set - manifest_keys)
        if missing_req:
            raise BackendError("manifest_incomplete", "Manifest omits required model files", http_status=503)
        disallowed = sorted(manifest_keys - required_set - optional_docs)
        if disallowed:
            raise BackendError("manifest_unexpected_files", "Manifest includes disallowed extra files", http_status=503)

    root_fd = _open_dir_nofollow(model_dir, missing_code="model_dir_missing")
    try:
        disk_files = set(_walk_snapshot_files_nofollow(root_fd))
        extra_on_disk = sorted(disk_files - manifest_keys)
        if extra_on_disk:
            raise BackendError("snapshot_unexpected_files", "Snapshot directory contains unmanifested files", http_status=503)
        missing_on_disk = sorted(manifest_keys - disk_files)
        if missing_on_disk:
            raise BackendError("model_file_missing", "A manifest-listed model file is missing on disk", http_status=503)

        total_bytes = 0
        for rel in sorted(normalized_map.keys()):
            meta = normalized_map[rel]
            actual_sha, actual_size = _sha256_rel_nofollow(root_fd, rel)
            if actual_size != meta["size"] or actual_sha != meta["sha256"]:
                raise BackendError("model_file_hash_mismatch", "Local model file failed SHA-256 or size verification", http_status=503)
            total_bytes += actual_size
    finally:
        os.close(root_fd)

    if check_struct and (expected_model_id, expected_revision) == (DEFAULT_MODEL_ID, DEFAULT_MODEL_REVISION):
        verify_gtr_snapshot_structure(model_dir, expected_dim=EXPECTED_DIMENSION, max_seq_length=EXPECTED_MAX_SEQ_LENGTH)

    provenance = "local_manifest_only_unproven"
    if check_lfs:
        lfs_status = _check_expected_lfs_digests(normalized_map, expected_model_id, expected_revision)
        if lfs_status != "matched_recorded_hf_lfs_digests":
            raise BackendError("manifest_lfs_provenance_mismatch", "LFS file digest does not match recorded HF API metadata", http_status=503)
        provenance = lfs_status

    if declared_prov == "matched_recorded_hf_lfs_digests" and provenance != "matched_recorded_hf_lfs_digests":
        raise BackendError("manifest_contradictory", "Manifest claims matched_recorded_hf_lfs_digests without verified match", http_status=503)

    completeness = "complete" if must_complete else "declared_subset_only"
    research_ready = (
        execution_mode == "research"
        and spec is not None
        and completeness == "complete"
        and provenance == "matched_recorded_hf_lfs_digests"
    )
    return {
        "verified": True,
        "execution_mode": execution_mode,
        "research_ready": research_ready,
        "local_file_integrity": "verified",
        "manifest_completeness": completeness,
        "model_source_provenance": provenance,
        "upstream_revision_verified": False,
        "model_id": expected_model_id,
        "model_revision": expected_revision,
        "entries_sha256": expected_entries_sha,
        "files_verified": len(normalized_map),
        "total_bytes": total_bytes,
    }


def _atomic_write_exclusive_json(output_path: Path, payload: dict[str, Any]) -> None:
    """Write-once deterministic JSON file (0600, fsync file + parent dir, never overwrites)."""
    if output_path.exists() or output_path.is_symlink():
        raise BackendError("manifest_output_exists", "Manifest output path already exists", http_status=2)
    parent = output_path.parent
    if not parent.exists() or not parent.is_dir() or parent.is_symlink():
        raise BackendError("manifest_output_dir_invalid", "Manifest output directory must exist and not be a symlink", http_status=2)
    raw = (json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=True) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=".ml1-manifest-", dir=str(parent))
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        view = memoryview(raw)
        written = 0
        while written < len(raw):
            written += os.write(fd, view[written:])
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.link(str(tmp_path), str(output_path))
        dir_fd = os.open(str(parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except FileExistsError as exc:
        raise BackendError("manifest_output_exists", "Manifest output path already exists", http_status=2) from exc
    finally:
        if fd >= 0:
            os.close(fd)
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def create_local_manifest(
    model_dir: Path,
    output_path: Path,
    *,
    model_id: str,
    model_revision: str,
    execution_mode: str = "research",
    include_docs: bool = False,
    verify_structure: bool | None = None,
    verify_recorded_lfs: bool | None = None,
) -> dict[str, Any]:
    """Create a deterministic write-once ml1-model-manifest v2 JSON outside model_dir."""
    if execution_mode not in {"research", "development"}:
        raise BackendError("invalid_execution_mode", "execution_mode must be 'research' or 'development'", http_status=2)
    if not isinstance(model_id, str) or not MODEL_ID_RE.fullmatch(model_id) or ".." in model_id:
        raise BackendError("invalid_model_id", "model_id is malformed", http_status=2)
    if not isinstance(model_revision, str) or not REVISION_SHA_RE.fullmatch(model_revision):
        raise BackendError("invalid_model_revision", "model_revision must be a 40-char lowercase hex SHA", http_status=2)

    spec: dict[str, Any] | None = None
    if execution_mode == "research":
        spec = _require_approved_research_pair(model_id, model_revision)
        if verify_structure is False or verify_recorded_lfs is False:
            raise BackendError(
                "research_policy_override_refused",
                "Research mode forbids disabling architecture or recorded-LFS provenance checks",
                http_status=2,
            )
        check_struct = True
        check_lfs = True
    else:
        spec = approved_research_spec(model_id, model_revision)
        is_approved = spec is not None
        check_struct = is_approved if verify_structure is None else verify_structure
        check_lfs = is_approved if verify_recorded_lfs is None else verify_recorded_lfs

    # Ensure output path cannot pollute model_dir.
    abs_model = Path(os.path.abspath(str(model_dir)))
    abs_out = Path(os.path.abspath(str(output_path)))
    try:
        abs_out.relative_to(abs_model)
        raise BackendError("manifest_inside_model_dir", "Manifest output must be outside model_dir", http_status=2)
    except ValueError:
        pass

    root_fd = _open_dir_nofollow(model_dir, missing_code="model_dir_missing")
    try:
        disk_files = _walk_snapshot_files_nofollow(root_fd)
        if spec is not None:
            req_files = set(spec["required_files"])
            opt_docs = set(spec["optional_doc_files"])
            allowed_set = req_files | (opt_docs if include_docs else set())
            missing = sorted(req_files - set(disk_files))
            if missing:
                raise BackendError("manifest_incomplete", "Snapshot is missing required model files", http_status=1)
            extra = sorted(set(disk_files) - allowed_set)
            if extra:
                raise BackendError("snapshot_unexpected_files", "Snapshot contains unexpected extra files", http_status=1)
        elif not disk_files:
            raise BackendError("manifest_incomplete", "Snapshot directory is empty", http_status=1)
        files_map: dict[str, dict[str, Any]] = {}
        total_bytes = 0
        for rel in sorted(disk_files):
            sha, size = _sha256_rel_nofollow(root_fd, rel)
            files_map[rel] = {"sha256": sha, "size": size}
            total_bytes += size
    finally:
        os.close(root_fd)

    if check_struct and (model_id, model_revision) == (DEFAULT_MODEL_ID, DEFAULT_MODEL_REVISION):
        verify_gtr_snapshot_structure(model_dir)

    provenance = "local_manifest_only_unproven"
    if check_lfs and spec is not None:
        lfs_status = _check_expected_lfs_digests(files_map, model_id, model_revision)
        if lfs_status != "matched_recorded_hf_lfs_digests":
            raise BackendError("manifest_lfs_provenance_mismatch", "LFS file digest does not match recorded HF API metadata", http_status=1)
        provenance = lfs_status

    entries_sha = _compute_entries_sha256(files_map)
    manifest_scope = spec["manifest_scope"] if spec is not None else "complete_declared_snapshot"
    manifest_doc: dict[str, Any] = {
        "format": MANIFEST_FORMAT,
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "manifest_scope": manifest_scope,
        "model_id": model_id,
        "model_revision": model_revision,
        "upstream_provenance_status": provenance,
        "upstream_revision_verified": False,
        "entries_sha256": entries_sha,
        "files": files_map,
    }
    _atomic_write_exclusive_json(output_path, manifest_doc)
    research_ready = (
        execution_mode == "research"
        and spec is not None
        and provenance == "matched_recorded_hf_lfs_digests"
    )
    return {
        "created": True,
        "execution_mode": execution_mode,
        "research_ready": research_ready,
        "manifest_schema_version": MANIFEST_SCHEMA_VERSION,
        "local_file_integrity": "hashed_on_creation",
        "manifest_completeness": "complete" if spec is not None else "complete_declared_snapshot",
        "model_source_provenance": provenance,
        "upstream_revision_verified": False,
        "model_id": model_id,
        "model_revision": model_revision,
        "entries_sha256": entries_sha,
        "files_hashed": len(files_map),
        "total_bytes": total_bytes,
    }


class SyntheticDeterministicBackend:
    """Pure-stdlib deterministic fake encoder strictly for unit tests and development.

    Produces unit-norm float vectors seeded deterministically from SHA-256 of each input
    text. Output vectors are NEVER real gtr-t5-base embeddings.
    """

    def __init__(
        self,
        config: EmbeddingConfig,
        *,
        dimension_override: int | None = None,
        return_count_delta: int = 0,
        inject_non_finite: bool = False,
        inject_unnormalized: bool = False,
        init_error: BackendError | None = None,
        encode_error: BackendError | None = None,
        encode_hook: Any = None,
    ) -> None:
        self._config = config
        self._dim = config.expected_dimension if dimension_override is None else dimension_override
        self._return_count_delta = return_count_delta
        self._inject_non_finite = inject_non_finite
        self._inject_unnormalized = inject_unnormalized
        self._init_error = init_error
        self._encode_error = encode_error
        self._encode_hook = encode_hook
        self._loaded = False

    def info(self) -> BackendInfo:
        return BackendInfo(
            backend_kind="synthetic",
            synthetic_only=True,
            model_id=self._config.model_id,
            model_revision=self._config.model_revision,
            dimension=self._dim,
            max_seq_length=self._config.max_seq_length,
            device=self._config.device,
            requested_dtype=self._config.dtype,
            requested_normalize_embeddings=self._config.normalize_embeddings,
            pipeline_has_normalize_module=None,
            effective_normalization=self._config.effective_normalization,
            offline_mode=self._config.offline_mode,
            local_file_integrity="not_applicable_synthetic",
            manifest_completeness="not_applicable_synthetic",
            model_source_provenance="synthetic_fixture",
            upstream_revision_verified=False,
            manifest_verified=False,
            research_ready=False,
        )

    def load(self) -> None:
        if self._init_error is not None:
            raise self._init_error
        self._loaded = True

    def _embed_one(self, text: str) -> tuple[float, ...]:
        raw: list[float] = []
        block = 0
        while len(raw) < self._dim:
            digest = hashlib.sha256(
                f"ml1-synthetic-embed-v0|{self._config.model_revision}|{block}|{text}".encode("utf-8")
            ).digest()
            for i in range(0, len(digest), 2):
                if len(raw) >= self._dim:
                    break
                word = int.from_bytes(digest[i : i + 2], "big")
                raw.append((word - 32767.5) / 32767.5)
            block += 1
        if self._inject_non_finite:
            raw[0] = math.nan
            return tuple(raw)
        if self._config.normalize_embeddings and not self._inject_unnormalized:
            norm = math.sqrt(sum(v * v for v in raw)) or 1.0
            raw = [v / norm for v in raw]
        return tuple(raw)

    def encode(self, texts: Sequence[str]) -> EncodeBatchResult:
        if not self._loaded:
            raise BackendError("backend_not_loaded", "Backend is not initialized", http_status=503)
        if self._encode_hook is not None:
            self._encode_hook(len(texts))
        if self._encode_error is not None:
            raise self._encode_error

        token_counts = [max(1, len(t.split())) + 1 for t in texts]
        truncated = sum(1 for c in token_counts if c > self._config.max_seq_length)
        if self._config.truncation_policy == "error" and truncated > 0:
            raise BackendError(
                "input_too_many_tokens",
                f"Input exceeds max_seq_length ({self._config.max_seq_length}).",
                http_status=400,
            )
        prompt_tokens = sum(min(c, self._config.max_seq_length) for c in token_counts)
        items = list(texts)
        if self._return_count_delta > 0:
            items.extend([texts[0]] * self._return_count_delta)
        elif self._return_count_delta < 0:
            items = items[: max(0, len(items) + self._return_count_delta)]
        vecs = tuple(self._embed_one(t) for t in items)
        return EncodeBatchResult(vectors=vecs, prompt_tokens=prompt_tokens, truncated_count=truncated)

    def close(self) -> None:
        self._loaded = False


class SentenceTransformerBackend:
    """Offline-first local SentenceTransformer adapter (lazy imports only inside load())."""

    def __init__(self, config: EmbeddingConfig, *, repo_root: Path | None = None) -> None:
        self._config = config
        self._repo_root = repo_root
        self._model: Any = None
        self._torch: Any = None
        self._max_seq_length = config.max_seq_length
        self._local_file_integrity = "not_checked"
        self._manifest_completeness = "not_checked"
        self._model_source_provenance = "not_checked"
        self._manifest_verified = False
        self._research_ready = False

    def info(self) -> BackendInfo:
        return BackendInfo(
            backend_kind="sentence-transformers",
            synthetic_only=False,
            model_id=self._config.model_id,
            model_revision=self._config.model_revision,
            dimension=self._config.expected_dimension,
            max_seq_length=self._max_seq_length,
            device=self._config.device,
            requested_dtype=self._config.dtype,
            requested_normalize_embeddings=self._config.normalize_embeddings,
            pipeline_has_normalize_module=self._config.pipeline_has_normalize_module,
            effective_normalization=self._config.effective_normalization,
            offline_mode=self._config.offline_mode,
            local_file_integrity=self._local_file_integrity,
            manifest_completeness=self._manifest_completeness,
            model_source_provenance=self._model_source_provenance,
            upstream_revision_verified=False,
            manifest_verified=self._manifest_verified,
            research_ready=self._research_ready,
        )

    def load(self) -> None:
        if self._config.offline_mode:
            os.environ["HF_HUB_OFFLINE"] = "1"
            os.environ["TRANSFORMERS_OFFLINE"] = "1"

        if self._config.execution_mode == "research":
            _require_approved_research_pair(self._config.model_id, self._config.model_revision)

        cache_dir = self._config.resolve_cache_dir(self._repo_root)
        # Research mode requires a flat no-symlink snapshot dir + complete verified manifest.
        snapshot_dir = resolve_local_snapshot_dir(
            cache_dir,
            self._config.model_revision,
            allow_hub_cache=(self._config.execution_mode == "development"),
        )

        if self._config.manifest_path is not None:
            manifest_path = Path(self._config.manifest_path)
            if not manifest_path.is_absolute() and self._repo_root is not None:
                manifest_path = Path(os.path.abspath(str(self._repo_root.resolve() / manifest_path)))
            summary = verify_local_manifest(
                snapshot_dir,
                manifest_path,
                expected_model_id=self._config.model_id,
                expected_revision=self._config.model_revision,
                execution_mode=self._config.execution_mode,
            )
            self._local_file_integrity = summary["local_file_integrity"]
            self._manifest_completeness = summary["manifest_completeness"]
            self._model_source_provenance = summary["model_source_provenance"]
            self._manifest_verified = True
            self._research_ready = bool(summary["research_ready"])
        elif self._config.execution_mode == "research":
            raise BackendError(
                "manifest_required_in_research_mode",
                "execution_mode='research' requires manifest_path",
                http_status=503,
            )
        else:
            self._local_file_integrity = "unverified_development_mode"
            self._manifest_completeness = "unverified_development_mode"
            self._model_source_provenance = "unverified_development_mode"
            self._manifest_verified = False
            self._research_ready = False

        if (self._config.model_id, self._config.model_revision) == (DEFAULT_MODEL_ID, DEFAULT_MODEL_REVISION):
            verify_gtr_snapshot_structure(
                snapshot_dir,
                expected_dim=EXPECTED_DIMENSION,
                max_seq_length=self._config.max_seq_length,
            )

        try:
            import torch  # type: ignore[import-not-found]
            from sentence_transformers import SentenceTransformer  # type: ignore[import-not-found]
        except ImportError as exc:
            raise BackendError(
                "missing_runtime_dependency",
                "Optional runtime dependencies (torch, sentence-transformers) are not installed",
                http_status=503,
            ) from exc

        if self._config.device == "mps":
            mps_backend = getattr(getattr(torch, "backends", None), "mps", None)
            if mps_backend is None or not mps_backend.is_available():
                raise BackendError("mps_unavailable", "Requested device 'mps' is not available", http_status=503)
        else:
            torch.set_num_threads(self._config.cpu_threads)

        if self._config.deterministic and hasattr(torch, "use_deterministic_algorithms"):
            torch.use_deterministic_algorithms(True, warn_only=True)

        dtype_map = {
            "float32": getattr(torch, "float32", None),
            "float16": getattr(torch, "float16", None),
            "bfloat16": getattr(torch, "bfloat16", None),
        }
        torch_dtype = dtype_map.get(self._config.dtype)
        if torch_dtype is None:
            raise BackendError("unsupported_dtype", "Requested torch dtype is unavailable", http_status=503)

        try:
            model = SentenceTransformer(
                str(snapshot_dir),
                device=self._config.device,
                trust_remote_code=False,
                local_files_only=self._config.offline_mode,
                model_kwargs={"torch_dtype": torch_dtype},
            )
            if hasattr(model, "to"):
                model.to(device=self._config.device, dtype=torch_dtype)
            model.max_seq_length = self._config.max_seq_length
            model.eval()
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError("model_load_failed", "Failed to load local model snapshot", http_status=503) from exc

        actual_dim = model.get_sentence_embedding_dimension()
        if actual_dim != self._config.expected_dimension:
            raise BackendError(
                "model_dimension_mismatch",
                "Loaded model dimension does not match configuration",
                http_status=503,
            )
        self._torch = torch
        self._model = model
        self._max_seq_length = int(model.max_seq_length)

    def encode(self, texts: Sequence[str]) -> EncodeBatchResult:
        if self._model is None or self._torch is None:
            raise BackendError("backend_not_loaded", "Model is not initialized", http_status=503)
        tokenizer = getattr(self._model, "tokenizer", None)
        if tokenizer is None:
            raise BackendError("tokenizer_unavailable", "Loaded model does not expose a tokenizer", http_status=500)

        try:
            tokenized = tokenizer(list(texts), add_special_tokens=True, truncation=False)
            input_ids = tokenized.get("input_ids") if isinstance(tokenized, dict) else tokenized["input_ids"]
            token_counts = [len(ids) for ids in input_ids]
        except Exception as exc:
            raise BackendError("tokenization_failed", "Failed to tokenize input batch", http_status=500) from exc

        truncated = sum(1 for c in token_counts if c > self._max_seq_length)
        if self._config.truncation_policy == "error" and truncated > 0:
            raise BackendError(
                "input_too_many_tokens",
                f"Input exceeds max_seq_length ({self._max_seq_length}).",
                http_status=400,
            )
        prompt_tokens = sum(min(c, self._max_seq_length) for c in token_counts)

        rows: list[tuple[float, ...]] = []
        step = self._config.encode_batch_size
        try:
            with self._torch.inference_mode():
                for start in range(0, len(texts), step):
                    chunk = list(texts[start : start + step])
                    arr = self._model.encode(
                        chunk,
                        batch_size=len(chunk),
                        normalize_embeddings=self._config.normalize_embeddings,
                        convert_to_numpy=True,
                        show_progress_bar=False,
                    )
                    for row in arr:
                        rows.append(tuple(float(v) for v in row))
        except BackendError:
            raise
        except Exception as exc:
            raise BackendError("encode_failed", "Model inference failed", http_status=500) from exc

        return EncodeBatchResult(vectors=tuple(rows), prompt_tokens=prompt_tokens, truncated_count=truncated)

    def close(self) -> None:
        self._model = None
        self._torch = None


def create_backend(config: EmbeddingConfig, *, repo_root: Path | None = None) -> EmbeddingBackend:
    """Instantiate the configured backend without downloading or loading weights yet."""
    if config.backend == "synthetic":
        return SyntheticDeterministicBackend(config)
    return SentenceTransformerBackend(config, repo_root=repo_root)
