# Local OpenAI-Compatible Embedding Endpoint (`P08b` — v3)

[ML 1 · Nehal](../../../docs/ml1/README.md) · [Apps audit](../README.md) · [Run record](../../../experiments/ml1/gtr-t5-base-p08b-001/run.yaml) · [Artifact registry](../../../registry/ml1/gtr-t5-base-9801579c.yaml) · [Open WebUI deployment](../deployments/open-webui/README.md) · [Java inputs](../../../docs/java1/three-apps-and-fides.md)

> **Status (`2027-01-02`): `In progress` — offline v3 server hardened (canonical research identity, offline CLI auth decoupling, deterministic log-sync tests), `uv.lock` locked (`48` macOS arm64 packages installed in dedicated `.venv`), pinned `gtr-t5-base` (`9801579c`, `12` regular files, `223,813,433 B`) downloaded via isolated staging dir and verified offline, controlled CPU `float32` synthetic-text smoke validation passed (`gtr-t5-base-p08b-001`), and sanitized opt-in harness + offline unit tests published (`experiments/ml1/gtr-t5-base-p08b-001/validate_real_model.py`). NO application integration (Open WebUI, Dify, RAGFlow, Java 1), NO MPS test, and NO cross-platform reproducibility test has been executed.**

Using a single pinned embedding encoder across audited AI applications prevents embedding-model differences (tokenizer vocabulary, training corpus, dimension, pooling, normalization, and distance geometry) from confounding cross-application deletion and retrieval comparisons.

---

## 1. Requirements & Feasibility (`gtr-t5-base` + Consumers)

### 1.1 Model Identity, Exact 12 Runtime-Loading Files & Verified LFS Digests

| Property | Value | Status / Source |
| --- | --- | --- |
| Model ID | `sentence-transformers/gtr-t5-base` | **Verified** (direct HF API fetch, `2027-01-01`) |
| Immutable revision | `9801579ce813fb37541e6098dffd17959fffcd6e` (`lastModified: 2025-03-06T13:39:57.000Z`) | **Verified** (direct HF API fetch) |
| License | `apache-2.0` (permits academic use, modification, and redistribution with attribution/notice) | **Verified** (HF model card metadata) |
| Language & task | English (`en`), `sentence-similarity` / semantic search; converted from TensorFlow `gtr-base-1` | **Verified** (HF `README.md` at pinned SHA) |
| Architecture | `T5EncoderModel` (`model_type="t5"`, `12` layers, `12` heads, `d_model=768`, `d_ff=3072`, `d_kv=64`, `vocab_size=32128`, `pad_token_id=0`, `eos_token_id=1`, `n_positions=512`, `torch_dtype="float16"`, ~`110M` params) | **Verified** (`config.json` at pinned SHA) |
| Pipeline (`modules.json`) | Exact 4-entry sequence: `0` `Transformer` (`path=""`) → `1` `Pooling` (`path="1_Pooling"`, `mean_tokens`, CLS/max/mean_sqrt_len `false`) → `2` `Dense` (`path="2_Dense"`, `768→768`, `bias=false`, `torch.nn.modules.linear.Identity`) → `3` `Normalize` (`path="3_Normalize"`, L2; **no directory on disk**) | **Verified** (`modules.json`, `1_Pooling/config.json`, `2_Dense/config.json`) |
| Output dimension | `768` (`float` or IEEE-754 little-endian `float32` `base64`; fixed, no Matryoshka truncation) | **Verified** (config + `README.md`) |
| Tokenizer & `max_seq_length` | `T5Tokenizer` (`spiece.model` `791,656 B`, `tokenizer.json` `1,387,554 B`, `special_tokens_map.json` `1,786 B` with `<extra_id_0>`..`<extra_id_99>`), `do_lower_case: false`, `max_seq_length: 512` | **Verified** (`sentence_bert_config.json`, `tokenizer_config.json`, `special_tokens_map.json`) |
| Download size (12 safetensors-only runtime files) | **`223,813,433 B`** (`223.813 MB` / **`213.445 MiB`**; excludes duplicate `pytorch_model.bin` `219,303,530 B`, `2_Dense/pytorch_model.bin` `2,360,171 B`, `convert-gtr.ipynb` `90,620 B`, `convert_to_fp16.py` `198 B`, and optional docs `.gitattributes` `1,229 B` + `README.md` `1,662 B`) | **Verified** exact sum of HF blob sizes |
| Download size (entire repo) | `445,570,843 B` (`~424.9 MiB`) | **Verified** (HF blobs API) |
| Runtime RAM (CPU, `float32`) | `~440 MB` parameters + activations/PyTorch overhead (`~0.9–1.5 GiB` total RSS) | **Estimate** (unmeasured on real model) |
| `torch` + runtime venv disk | `~0.9–1.5 GiB` unpacked (+ temporary wheel cache during install) | **Estimate** (PyPI sample arm64 wheels: `torch==2.16.0` `125.0 MB`, `transformers==5.27.1` `14.0 MB`, `numpy==2.4.6` `15.0 MB`, `sentencepiece==0.2.3` `1.4 MB`, `safetensors==0.8.0` `0.48 MB`, `sentence-transformers==6.3.0` `0.78 MB`) |
| Python compatibility | PyPI notes: latest `numpy 2.6.0`, `scikit-learn 1.10.0`, and `scipy 1.18.1` require Python `>=3.12`. Python `3.11` requires older releases (e.g. `numpy==2.4.6`). | **Verified** (PyPI JSON metadata, `2027-01-01`) |
| Apple Silicon CPU / MPS | CPU `float32` first; MPS opt-in only after real-model testing (T5 relative attention + FP16 quirks untested) | **Unverified** (real model not run) |

**Exact 12 required files in `REQUIRED_GTR_FILES`:** `1_Pooling/config.json` (`190 B`), `2_Dense/config.json` (`115 B`), `2_Dense/model.safetensors` (`2,359,416 B`), `config.json` (`1,381 B`), `config_sentence_transformers.json` (`122 B`), `model.safetensors` (`219,268,776 B`), `modules.json` (`461 B`), `sentence_bert_config.json` (`53 B`), `special_tokens_map.json` (`1,786 B`), `spiece.model` (`791,656 B`), `tokenizer.json` (`1,387,554 B`), and `tokenizer_config.json` (`1,923 B`). Optional documentation allowlist (`OPTIONAL_GTR_DOC_FILES`): `.gitattributes` (`1,229 B`) and `README.md` (`1,662 B`) — total with docs: `223,816,324 B`.

**Recorded Hugging Face API LFS SHA-256 digests (`2027-01-01`, revision `9801579ce8...`):**
- `model.safetensors` (`219,268,776 B`): `09fb3d444f67e758ee202396e36971d94d6da970f0283fd21b9c1348f361bcb4`
- `2_Dense/model.safetensors` (`2,359,416 B`): `3d370013b5e62231ecbdf20827d3a69db443dd3542469eecea2c25c11f2a8024`
- `spiece.model` (`791,656 B`): `d60acb128cf7b7f2536e8f38a5b18a05535c9e14c7a355904270e15b0945ea86`

### 1.2 Consumer & Repository Convention Matrix

| Consumer | Expected endpoint / schema | Auth & notes | Status in repository |
| --- | --- | --- | --- |
| **Open WebUI `v0.13.5`** | `RAG_EMBEDDING_ENGINE=openai`, `RAG_OPENAI_API_BASE_URL=http://<host>:8340/v1`, appends `/embeddings`; optional `/v1/models` check | Bearer key header; `CHUNK_SIZE=1024` chars (usually `<512` tokens, except dense hex/CJK) | Compose currently uses baked `all-MiniLM-L6-v2` (`384`-dim); switch requires separate integration run |
| **Dify `1.18.0`/`1.20.0`** | OpenAI-API-compatible provider (`Text Embedding`), base URL ending `/v1`, appends `/embeddings` | Bearer key header; expects `data[].embedding` & `index` | Not deployed yet |
| **RAGFlow `v0.27.2`/`v1.0.0`** | OpenAI-compatible provider or factory JSON (`model_type="embedding"`); queries `GET /v1/models` during verification | Bearer key header; requires valid `object: "model"` entry | Not deployed yet; shared host open (`B04`) |
| **Java 1 reference app** | `OllamaEmbedder.java` calls **`POST {ollama}/api/embed`** (Ollama format, NOT OpenAI `/v1/embeddings`) | Enforces **`DIMENSIONS = 768`** (`vector(768)` in `pgvector`), matching `gtr-t5-base` dimension | Separate adapter required if Java 1 ever switches away from Ollama |
| **Shared contracts** | `contracts/` holds drafts `01`–`04`, `07`/`07a`, and `11` (lineage upload). **No shared embeddings contract exists.** | Do not invent contract `11` or edit `contracts/`; ML 1 block `8300–8399`, port `8340` provisional (`B07`) | Verified read-only (`contracts/CHANGELOG.md`, `infra/.env.example`) |

---

## 2. Engineering Decisions & Trade-Offs

| Decision area | Selected (v2) | Rejected / deferred alternatives | Evaluation criteria & rationale | Accepted trade-offs & revisit triggers |
| --- | --- | --- | --- | --- |
| **HTTP framework** | Python 3.11 stdlib `ThreadingHTTPServer` (`service.py`) | FastAPI + uvicorn + Pydantic | Zero extra runtime deps (instant CI, smaller disk footprint on `12.09 GiB` Mac, full control over pre-read `Content-Length`, duplicate JSON keys, `NaN`, and auth); CPU-bound synchronous inference gains zero throughput from ASGI | Not for public internet traffic; no auto-generated OpenAPI `/docs`. Revisit if multi-client gateway, HTTP/2, TLS termination, or team OpenAPI export is required. |
| **ML library** | `sentence-transformers==5.5.1` (lazy-imported only inside `load()`) behind `EmbeddingBackend` Protocol | Direct `transformers.T5EncoderModel` + manual pooling/Dense/L2; `ONNX Runtime` | Executes the exact upstream 4-stage `modules.json` pipeline without risking manual pooling/dense/normalization drift; aligns with Open WebUI `v0.13.5` container | Pulls transitive `scikit-learn`/`scipy` (`~100+ MB` estimate). Revisit direct `transformers` or ONNX only if disk or CPU latency forces slimming and numerical parity is verified. |
| **Execution modes** | Default **`research`** (offline only, approved canonical `(model_id, model_revision)` pair bound to LFS digests, flat no-symlink dir, mandatory `ml1-model-manifest` v2, refuses synthetic backend and policy overrides); explicit **`development`** opt-in (synthetic backend, Hub cache layout, optional/subset manifest, always `research_ready=false`) | Single permissive mode; allowing aliases as research `model_id` | Prevents noncanonical aliases (e.g. `gtr-t5-base`), unapproved revisions, subset manifests (`declared_subset_only`), Hub symlink caches, online egress, or synthetic outputs from contaminating research evidence | Requires explicit `--execution-mode development` for tests and non-approved dev models. Client aliases belong exclusively in `model_aliases`. |
| **Manifest & provenance** | **`ml1-model-manifest` v2**: exact coverage of all 12 required files, zero unmanifested extra files on disk, canonical `entries_sha256`, write-once `create-manifest` CLI, 4-way provenance separation | v1 partial manifests; trusting self-attested `upstream_revision_verified: true` | Fixes v1 review defect where a 1-file manifest (`config.json` only) returned `verified=true` despite modified `model.safetensors`; separates integrity, completeness, source provenance, and independent signature | Adding new upstream files (e.g., future model revisions) requires updating `REQUIRED_GTR_FILES` / `EXPECTED_GTR_LFS_DIGESTS`. Note: API LFS digest match is **not** a signed upstream proof. |
| **Filesystem policy** | `dir_fd` + `O_RDONLY`, `O_DIRECTORY`, `O_NOFOLLOW` step-by-step on snapshot root, subdirs, and leaves (+ `os.lstat` pre-check for macOS BSD `ENOTDIR` parity), plus `parent_fd` no-symlink open for manifest; fails closed with `filesystem_unsupported` if OS flags missing | Path-based `is_symlink()` only; `Path.resolve()` before checks | Fixes v1 review defect where symlinked `2_Dense/` passed checks; closes check-then-open races inside `model_dir` and manifest parent | OS mount prefixes above `model_dir`/manifest parent (e.g. macOS `/var -> /private/var`) are not walked to `/`; requires POSIX `O_NOFOLLOW` & `O_DIRECTORY` (Linux/macOS; unsupported platforms fail closed). |
| **Architecture & normalization** | Exact `modules.json` (`idx`, `name`, `path`, `type`, keys), all 8 JSON configs checked with strict `bool`-vs-`int`, `3_Normalize` absent on disk; refuse `normalize_embeddings=False` for `gtr-t5-base`; report requested vs pipeline vs effective vs **measured** L2 norm range | Checking `m.get("type")` only with `isinstance(m, dict)` filter; allowing `--no-normalize` on `gtr-t5-base` | Fixes v1 review defect where wrong `Dense` path and extra non-dict module entries passed; prevents misleading claims that `--no-normalize` disables `3_Normalize` | Tightly coupled to pinned revision `9801579ce8...`. Other models use declared config caps with `pipeline_has_normalize_module=None`. |
| **Compute & batching** | `cpu` default (`float32`), fail-closed `mps` opt-in; request-level batching (`max_batch_size=64`), internal chunk `8`, exact `index` ordering | `mps` default; silent CPU fallback; cross-request dynamic micro-batching | Cross-host reproducibility (Apple M4 vs Linux x86_64) and bounded peak RAM on CPU | Slower batch throughput than MPS/GPU. Revisit after real-model CPU vs MPS parity/latency benchmark. |
| **Concurrency & lifecycle** | Separate `_http_semaphore` (`max_http_concurrency=16`, `/health` & `/ready` bypass it!) vs `_infer_semaphore` (`max_concurrency=1`); bounded `_load_lock.acquire(timeout=...)` (`503 model_loading`); failed lazy load cached (`503`, no retry storm); `begin_shutdown()` + graceful drain up to `shutdown_grace_s=5.0` before `backend.close()` | Single shared thread/lock limit; unbounded `_load_lock`; immediate teardown | Keeps probes alive during saturation; prevents pile-up during slow loads or abrupt backend teardown mid-encode | Drain timeout logs `service_shutdown_drain_timeout` and skips `close()` to avoid segfaulting an active encoder thread. |
| **Auth & network** | Default `127.0.0.1:8340`, `auth_mode=bearer` (`>=32`-char `ML1_EMBED_API_KEY`, constant-time compare); non-loopback refused without explicit opt-in **and** bearer auth; no CORS wildcard | Open `0.0.0.0` bind; query-param keys; API keys in argv | Prevents accidental LAN exposure, DNS rebinding via CORS, and credential leakage in `ps`/logs | Docker-to-host callers (`host.docker.internal`) require explicit opt-in + bearer key (verify during runtime integration). |
| **Environment & install** | Dedicated sub-project `ml/apps-audit/embeddings/` (`pyproject.toml` + `uv.lock` + `.python-version` `3.11`), optional `[runtime]` extra; **`uv lock` + `uv sync --locked --extra runtime --no-python-downloads`** (NOT `uv pip install` with ranges) | Adding `torch` to `ml/apps-audit/pyproject.toml`; `uv pip install` ignoring `uv.lock` | Guarantees locked reproducible transitive resolution (`uv.lock` SHA-256 recorded in `run.yaml`) while keeping root `ml/apps-audit/` zero-dep for CI | Separate `.venv` (`820.8 MiB` macOS arm64). On Linux, `uv.lock` resolves CUDA wheels for `torch==2.16.0` unless a CPU-only index is configured separately. |

---

## 3. Four-Way Provenance Separation & Manifest v2 Contract

Every `verify_local_manifest()` result and `/ready` payload separates four distinct properties — **never conflating them**:

| Field | Possible values | Meaning |
| --- | --- | --- |
| `local_file_integrity` | `verified` / `hashed_on_creation` / `unverified_development_mode` / `not_applicable_synthetic` / `not_checked` | Bytes on disk match SHA-256 and byte sizes in the supplied manifest. |
| `manifest_completeness` | `complete` / `complete_declared_snapshot` / `declared_subset_only` / `unverified_development_mode` / `not_applicable_synthetic` | For `gtr-t5-base`, all 12 `REQUIRED_GTR_FILES` are covered with zero unmanifested extra files on disk and zero disallowed manifest keys. |
| `model_source_provenance` | `matched_recorded_hf_lfs_digests` / `local_manifest_only_unproven` / `synthetic_fixture` / `unverified_development_mode` | Whether LFS files (`model.safetensors`, `2_Dense/model.safetensors`, `spiece.model`) match the full 64-hex digests recorded from the HF API on `2027-01-01`. A locally created manifest alone proves **only** local consistency (`local_manifest_only_unproven`), NOT upstream origin. |
| `upstream_revision_verified` | **Always `false`** | Local SHA-256 manifests and recorded API metadata are NOT an independent cryptographic signature of upstream release origin. Manifests claiming `upstream_revision_verified: true` (or non-boolean / missing) are rejected (`manifest_contradictory`). |

---

## 4. API Contract, Precedence, Normalization & Privacy Rules

**Configuration precedence (lowest to highest):** dataclass defaults `<` `--env-file` `<` shell `os.environ` `<` CLI flags.

| Route | Method | Auth (when `bearer`) | Purpose |
| --- | --- | --- | --- |
| `/health` | `GET` | No (bypasses HTTP cap) | Liveness (`200`, `{"status": "ok", "service": "ml1-local-embeddings"}`) |
| `/ready` | `GET` | No (bypasses HTTP cap) | Readiness (`200` when ready; `503` otherwise) + 4-way provenance, normalization separation, and active/max HTTP & inference counters |
| `/v1/models` | `GET` | Yes | OpenAI model list (`id`, `object: "model"`, `created`, `owned_by: "ml1-local"`) |
| `/v1/models/{id}` | `GET` | Yes | Single model lookup (supports URL-encoded `sentence-transformers%2Fgtr-t5-base`; `404` unknown) |
| `/v1/embeddings` | `POST` | Yes | OpenAI embeddings (`input`: non-empty `str` or `list[str]`; `model`; optional `encoding_format`: `"float"`/`"base64"`, `dimensions`: `768` only, `user`: type/length checked, never echoed/logged) |

- **Normalization separation:**
  - `requested_normalize_embeddings` — caller/config setting (`--no-normalize` is **rejected** for `gtr-t5-base` with `normalization_fixed_by_pipeline`).
  - `pipeline_has_normalize_module` — `true` for `sentence-transformers` + `gtr-t5-base` (`3_Normalize` is part of `modules.json`), `null` for `synthetic` or non-default models.
  - `effective_normalization` — `l2_normalized_by_pipeline_and_encode` (or `l2_normalized_synthetic` / `unnormalized_synthetic` in dev tests).
  - **Measured** `X-ML1-Norm-Min` / `X-ML1-Norm-Max` (and `norm_min` / `norm_max` log scalars) — computed directly over the actual returned vectors by `validate_vectors()`.
- **Additional response headers:** `X-Request-Id`, `X-ML1-Execution-Mode`, `X-ML1-Model-Revision`, `X-ML1-Embedding-Dim`, `X-ML1-Effective-Normalization`, `X-ML1-Device`, `X-ML1-Requested-Dtype`, `X-ML1-Truncated-Count`, `X-ML1-Manifest-Verified`, and `X-ML1-Synthetic-Backend: true` whenever synthetic backend is active. `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`; no CORS headers.
- **Privacy logger (`PrivacyLogger`):** Strict allowlist (`ts_utc`, `event`, `request_id`, `method`, `path`, `status`, `latency_ms`, `batch_size`, `input_char_total`, `prompt_tokens`, `truncated_count`, `encoding_format`, `error_code`, `load_state`, `synthetic_only`, `execution_mode`, `manifest_verified`, `effective_normalization`, `norm_min`, `norm_max`). Document text, `user` values, raw vectors, `Authorization` headers, API keys, and exception tracebacks can never enter logs or error JSON.
- **CLI subcommands & exit codes (`server.py`):** `check-config` (validates full serving config incl. HTTP auth), `create-manifest` (offline, **no HTTP bearer key required**; `--execution-mode research|development`; write-once `0600`, refuses output inside `cache_dir` or invalid model ID/revision), `verify-manifest` (offline, **no HTTP bearer key required**; accepts `--manifest` or `--manifest-path`, rejects conflicts with `manifest_path_conflict`), and `serve` (enforces HTTP auth). Exit codes: `0` OK, `1` backend load / manifest verification failure, `2` invalid usage / unapproved research identity / existing manifest output / inside-`model_dir` / config refused, `3` HTTP bind failure.

---

## 5. Offline Commands & Synthetic Tests (Zero Downloads, Zero GPU)

```sh
# Validate configuration offline (exits 2 without ML1_EMBED_API_KEY when auth_mode=bearer)
python3.11 ml/apps-audit/embeddings/server.py check-config --env-file ml/apps-audit/embeddings/.env.example

# Run the offline unit + loopback HTTP test suite (deterministic synthetic backend only)
python3.11 -B -W error -m unittest discover -s ml/apps-audit/embeddings -v
```

> **Note:** Synthetic tests validate HTTP routing, ordering, dimensions, `base64` IEEE-754 encoding, auth, validation, separated HTTP/inference saturation, bounded load wait, graceful shutdown drain, `dir_fd` no-symlink checks, strict architecture checks, v2 manifest creation/verification, config precedence, and logging privacy. They **do NOT** prove real `gtr-t5-base` quality, numerical reproducibility, latency, throughput, or app integration.

---

## 6. Reproducible Real-Model Installation Plan (DO NOT RUN WITHOUT OWNER AUTHORIZATION)

**Read-only host check (`2027-01-01`):**
- Measured free disk on the development macOS volume: **`12.09 GiB`** (`12,680,000` KiB, `95%` used) before this v3 milestone; recheck `df -k` immediately before any install.
- **`gtr-t5-base` is NOT cached locally** in the existing Hugging Face cache (only unrelated cached assets exist; left untouched).
- Estimated peak storage (ESTIMATE, unmeasured): `223.813 MB` (`0.208 GiB`) safetensors-only model + `~0.9–1.5 GiB` unpacked venv + `~0.3–0.6 GiB` temporary wheel cache = **`~1.4–2.3 GiB`** → estimated remaining **`~9.8–10.7 GiB`** (below `11.5 GiB` preferred for concurrent Option A Lean Open WebUI runs, above `5.0 GiB` hard abort floor — check `df -k` before running Docker alongside!).
- `uv 0.8.13` flags confirmed locally via `uv lock --help` and `uv sync --help` (`--extra`, `--locked`, `--offline`, `--no-python-downloads`, `--project`).

### Exact Reproducible Staging & Materialization Workflow (Zero Manual Deletions)

```sh
# 1. Resolve & lock optional runtime dependencies for Python 3.11 (review uv.lock before step 2)
uv lock --python 3.11 --project ml/apps-audit/embeddings

# 2. Sync ONLY from the locked file into ml/apps-audit/embeddings/.venv (no Python downloads)
uv sync --locked --extra runtime --no-python-downloads --project ml/apps-audit/embeddings
# Later offline rebuild on the same OS/arch (with populated uv wheel cache):
# uv sync --locked --offline --extra runtime --no-python-downloads --project ml/apps-audit/embeddings

# 3. Download into a FRESH isolated staging directory (never point --local-dir directly at the
#    final verified snapshot dir, so any download tool metadata stays strictly isolated).
ml/apps-audit/embeddings/.venv/bin/python - <<'PY'
import shutil
from pathlib import Path
from huggingface_hub import snapshot_download

APPROVED_ID = "sentence-transformers/gtr-t5-base"
APPROVED_REV = "9801579ce813fb37541e6098dffd17959fffcd6e"
FILES = (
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
stage = Path("shared/ml1/models/.staging-gtr-t5-base-9801579c")
target = Path("shared/ml1/models/gtr-t5-base")
assert not target.exists(), f"Refusing to overwrite existing snapshot {target}"
local_stage = Path(
    snapshot_download(
        repo_id=APPROVED_ID,
        revision=APPROVED_REV,
        cache_dir=str(stage / "hub-cache"),
        allow_patterns=list(FILES),
    )
)
for rel in FILES:
    src = local_stage / rel
    dst = target / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    # Materialize regular files (follow HF blob symlink once while staging; zero symlinks in target).
    shutil.copyfile(src, dst)
PY

# 4. Generate write-once deterministic ml1-model-manifest v2 OUTSIDE cache_dir (mode 0600,
#    NO HTTP bearer key required) and verify offline against recorded HF API LFS digests.
ml/apps-audit/embeddings/.venv/bin/python ml/apps-audit/embeddings/server.py create-manifest \
  --execution-mode research \
  --cache-dir shared/ml1/models/gtr-t5-base \
  --out shared/ml1/models/gtr-t5-base-manifest.json
ml/apps-audit/embeddings/.venv/bin/python ml/apps-audit/embeddings/server.py verify-manifest \
  --execution-mode research \
  --cache-dir shared/ml1/models/gtr-t5-base \
  --manifest shared/ml1/models/gtr-t5-base-manifest.json

# 5. Run offline in research mode with shell-exported bearer key (never pass keys in argv)
ml/apps-audit/embeddings/.venv/bin/python ml/apps-audit/embeddings/server.py serve \
  --env-file shared/ml1/embeddings.env
```

*(Using a fresh staging cache plus explicit `shutil.copyfile()` materializes the exact 12 regular files with zero symlinks and zero `.cache/` clutter inside `shared/ml1/models/gtr-t5-base/` without deleting any existing files. Store only non-secret metadata, `uv.lock` SHA-256, and `entries_sha256` in `registry/ml1/`.)*

---

## 7. Real-Model Validation Summary (`gtr-t5-base-p08b-001`, `2027-01-01`)

Controlled offline validation (`HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, CPU `float32`, `cpu_threads=4`, loopback `127.0.0.1:8340`, bearer auth, newly generated harmless synthetic sentences only; full data in [run.yaml](../../../experiments/ml1/gtr-t5-base-p08b-001/run.yaml) and [validation-summary.json](../../../experiments/ml1/gtr-t5-base-p08b-001/validation-summary.json)):

| Check | Predeclared tol. | Observed | Classification |
| --- | --- | --- | --- |
| Manifest v2 (`create-manifest` / `verify-manifest`, no bearer key) | `12/12`, LFS match | `223,813,433 B`, `entries_sha256` `dc0a4db0...0113`, `research_ready=true`, `upstream_revision_verified=false` | Pass |
| Load & RSS (Apple M4) | — | Direct ST load `1.483 s`; endpoint ready `12.295 s` (restart `11.240 s`); idle `638.23 MiB`, post-infer `909.69–939.41 MiB` | Observed |
| Dimensions, finiteness, L2 norms (`12` vecs) | `<= 1e-4` | All `768`-dim finite; norm `0.99999999–1.0000001` (max dev `1.0e-7`) | Pass |
| Repeat (`n=3`), reorder, dup-in-batch, `float` vs `base64`, direct ST vs endpoint, offline restart | `0.0` / `1e-5` / `1e-6` | **`0.0`** max abs diff on all six | Exact equality |
| Single (`batch=1`) vs batch (`batch=3`) | `<= 1e-5` | `1.043e-7` max abs diff | Approx. agreement |
| Empty, Unicode & truncation (`511`/`512`/`513`/`600`) | exact boundary | Empty `400`; Unicode `200` (`30` tok); `truncate`: `511/512→0`, `513/600→1`; `error`: `512→200`, `513→400` | Pass |
| Warm perf (`3` warm-ups, `n=10`/size) | — | `b=1`: `23.98 ms` (`40.46/s`); `b=8`: `68.58 ms` (`116.68/s`); `b=16`: `134.75 ms` (`118.19/s`; consistent with `encode_batch_size=8`, causal contribution not experimentally isolated) | Observed (not benchmark) |

**Opt-in reproducibility harness:** [validate_real_model.py](../../../experiments/ml1/gtr-t5-base-p08b-001/validate_real_model.py) enforces explicit verdicts and exits `0` (`passed`), `1` (`validation_failed`), `2` (`incomplete_evidence`), or `3` (`execution_error`, writing sanitized diagnostics without overwriting) against the independently pinned tolerance policy `p08b-gtr-t5-base-cpu-fp32-v1` (reports may tighten bounds, never relax them; structural hash check is distinguished from external signature). Verify an existing report offline with `--verify-report <path>` (legacy run `001` allowed unless `--require-v2`). Runs `001` and `002` ([gtr-t5-base-p08b-002](../../../experiments/ml1/gtr-t5-base-p08b-002/run.yaml)) remain unchanged and pass read-only revalidation (`ML1-054`, `ML1-055`). Ordinary CI runs only the offline stdlib tests in `test_validate_real_model.py` (`15` tests).

**Verified Open WebUI `v0.13.5` functional integration ([open-webui-gtr-t5-base-int-001](../../../experiments/ml1/open-webui-gtr-t5-base-int-001/run.yaml), `ML1-056`, post-run v4 hardening `ML1-057`):** [compose.embeddings-integration.yaml](../deployments/open-webui/compose.embeddings-integration.yaml) (isolated `ml1-owui-embed-int-01`, `:8318`, fresh volume) reached the loopback-bound `127.0.0.1:8340` endpoint via `http://host.docker.internal:8340/v1` on Docker Desktop for Mac (`29.3.1`, `aarch64`, bearer auth, `0 DELETE`). Executed with [integration_embeddings_check.py](../deployments/open-webui/integration_embeddings_check.py) v3 (`45c953c2...0e5d`) and retrospectively validated under v4 rules (`fa9f25b6...52af`, mandatory freshness evidence + distinct `failed` vs `incomplete` exits): `exit 0`, `2` harmless docs, `4` unique `request_id`s, all `batch_size=1` → `multi_input_batching_observed=false`, temporal byte-offset linkage only. Quiesced read-only `store_probe.py` confirmed `2` Chroma collections both **`dimension=768`** (`embeddings=1` each). Open WebUI custom-embedding functional compatibility subtask complete; Dify, RAGFlow, Java 1, and cross-app compatibility remain open.
| Semantic/multilingual smoke (qualitative) | — | EN related `0.7368` vs unrelated `0.4360`/`0.4330`; `en-fr` `0.7584`, `en-es` `0.6148` | Smoke only (`en`-only model) |
| Shutdown & `stderr` logging (`3` runs) | `0` leaks | Exit `0` ×3, `service_shutdown` logged, `73` JSONL lines, **`0` leaks** (`16` non-JSON `tqdm`/`transformers` lines mixed on `stderr`; `0` `torch_dtype` warnings) | Pass (operational note) |

**Still pending before marking `P08b` complete:**
1. Canary tokenization check on actual experimental marker format (non-confidential mock marker used here gave `23` tokens under `T5Tokenizer`).
2. Optional CPU vs MPS numerical delta check (`torch.backends.mps.is_available() == True`, untested).
3. Per-app integration runs once authorized (Open WebUI `v0.13.5` fresh `768`-dim collection; Dify after `P07a`; RAGFlow after `B04`; Java 1 requires OpenAI `/v1/embeddings` client or separate Ollama lane).

---

## 8. Known Limitations, Environment Notes & Threats to Validity

- **English-only model (`language: en`):** retrieval fidelity degrades on non-English text; `gtr-t5-base` is not a multilingual benchmark encoder.
- **Fixed `512`-token ceiling:** longer chunks are truncated (`truncation_policy=truncate`) unless rejected (`error`); silent truncation can drop markers placed past token `512`.
- **Single-model fixed dimension (`768`):** incompatible with pre-existing `384`-dim collections; mixing models across runs invalidates cosine/distance comparisons.
- **Loopback research server only:** stdlib `http.server` lacks built-in TLS/HTTP2 and is not intended for untrusted network exposure.
- **Upstream provenance limit:** matching recorded HF API LFS digests checks consistency against the `2027-01-01` API fetch, NOT a cryptographic upstream signature (`upstream_revision_verified` is always `false`).
- **OS path limit:** `dir_fd` checks cover every path component inside `model_dir` plus the immediate manifest parent; ancestor OS mount prefixes above `model_dir` / manifest parent (e.g., macOS `/var -> /private/var`) are not traversed to `/`.
- **Environment-dependent disk floor in pilot tests:** independent v1 review on Linux Python `3.12.16` reported disk-sensitive existing pilot tests failed when the reviewer's temporary filesystem had `4.87 GiB` free (below the frozen `5.0 GiB` hard abort floor). That safeguard is intentionally **not weakened**; run the full `9`-suite test battery on a filesystem with `>= 5.0 GiB` free space (or document the temp-FS free-space limit).
- **Third-party `stderr` mixing:** `transformers` (`5.27.1`) and `tqdm` emit weight-loading progress bars and `>512`-token warnings onto `stderr` alongside `PrivacyLogger` JSONL lines (`16` non-JSON lines observed in `gtr-t5-base-p08b-001`; `0` secret/text leaks). Log collectors parsing JSONL must filter lines starting with `{`.
- **Linux `uv.lock` CUDA note:** `uv.lock` locks `sentence-transformers==5.5.1` across platforms; on macOS arm64 `uv sync` installs `48` CPU/MPS packages (`820.8 MiB`), while Linux resolves CUDA `torch` wheels unless a CPU-only index override is added.
- **Unverified cross-platform / integration behavior:** MPS execution (`torch.backends.mps.is_available() == True` but untested), cross-OS `float32` determinism, Linux CPU-only `uv sync`, and live integration with Open WebUI, Dify, RAGFlow, or Java 1 remain untested.
