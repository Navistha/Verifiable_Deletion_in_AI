# Open WebUI Matched Restart-Control and Deletion Protocol (P05 Step D)

> **STATUS: PROPOSED DESIGN ONLY — NOT EXECUTED (v2, revised after independent design review; `ML1-025`).**
> No Docker commands, volume clones, container startups, API calls, deletions, or post-deletion scans have been run under this protocol. Execution requires Step E (`DELETE /api/v1/files/{id}` source inspection in Open WebUI `v0.13.5`) and explicit owner authorization (Step F). Baseline commit: `8b6a2ad7a4316a287b15800afc720a06e0909ca7` (published scanner v0: `36c2fb6c28eaea54e12a3dd044bf797114dc43c1`). Research log: `ML1-024` (v1), `ML1-025` (v2 corrections).

[ML 1 · Nehal](README.md) · [Open WebUI candidate](../../ml/apps-audit/deployments/open-webui/README.md) · [Scanner v0](../../ml/apps-audit/scanners/README.md) · [P05A baseline](../../experiments/ml1/open-webui-p05a-001/run.yaml) · [P05C validation](../../experiments/ml1/open-webui-p05c-001/run.yaml) · [Figure](../../paper/figures/ml1/restart-control.svg)

## 1. Objective and Scope

This protocol defines a reproducible, matched single-pilot experiment on the provisional Open WebUI `v0.13.5` full candidate (`ghcr.io/open-webui/open-webui:v0.13.5@sha256:e0dc5a8bf5c71cadf339d1e7b9408b357da75fb2854f82cad57a1609fadf2a22`, arm64 manifest `sha256:25d838c7d9a8bfa6a2e58dafa9d7cfd788d9794dd1e19e43c3bbe466c5246498`, source commit `926f826eaef6179c092a936eede6c7363e425975`) to separate the **combined** ordinary restart, authentication, healthcheck, SQLite checkpointing, Chroma flushing, and background application effects (measured together by Branch `C`) from native file deletion effects (contrasted via Branch `D`).

Note: **one control branch cannot independently isolate each internal mechanism** (e.g., startup vs `signin` vs healthcheck vs Ollama probe vs SQLite checkpointing). It establishes the combined non-deletion baseline drift.

Out of scope for Step D:
- Running Docker, cloning volumes, modifying the preserved `ml1-open-webui_data` volume, sending HTTP requests, or deleting any file.
- Inspecting `DELETE /api/v1/files/{id}` source internals (Step E).
- Executing the deletion pilot (Step F).
- Implementing runtime orchestration or archive-export scripts.
- Creating `experiments/ml1/open-webui-p05d-*/run.yaml`, writing rows to `ml/apps-audit/audit-runs/survival.csv`, or claiming deletion effectiveness.
- Final team pin approval (`B11`), per-app port contract (`B07`), and Dify/RAGFlow protocols.

This pilot is **not** counted in the planned 36 primary benchmark runs (`3 apps × 4 paths × 3 repeats`, P16b/P17a).

## 2. Baseline Cloning Strategy (Alternatives Evaluated)

The preserved populated source volume `ml1-open-webui_data` (stopped container `Exited (0)` from `open-webui-p05a-001`, `278,633,016 B` / `~265.7 MiB`, `97` regular files, `30` symlinks) must **never** be started or used as a writable experimental branch.

| Option | Summary | Starting Equivalence | Auditability | Est. Peak Incremental Disk | Required Start Free Space (`5.0 + peak + 3.5`) | Verdict |
| --- | --- | --- | --- | --- | --- | --- |
| **A Lean (Accepted preference)** — Two full-volume clones from one golden `T0` archive (sequential, control-first, lean host scan copies) | Export stopped `ml1-open-webui_data` once (`readonly,volume-nocopy`) to a SHA-256-verified `t0-full-volume.tar`; extract two pre-created named volumes using `volume-nocopy` | Byte-level file content, dir structure, symlink targets, numeric `uid:gid`, modes (`mtime` precision per §3.3) | Highest: both post-run stopped volumes (`C1`, `D1`) remain intact for re-inspection (e.g., isolated `chromadb 1.5.9` API check or HNSW decoding) | **`~2.0 GiB`** (`~0.97` steady + `~1.0` transient buffer) | **`10.5 GiB` min** / **`11.5 GiB` pref** | **Preferred proposed design** |
| **A Full** — Same as A Lean, plus full host copies of `T0`, `C1`, `D1` incl. `cache/` | Retains three `~0.26 GiB` host copies including `cache/` | Same as A Lean | Same as A Lean, plus offline host copy of `cache/` | **`~2.8 GiB`** (`~1.74` steady + `~1.0` transient buffer) | **`11.3 GiB` min** / **`12.3 GiB` pref** | Currently below min at `10.72 GiB` |
| **C2 (Low-disk variant)** — Single active clone volume at a time from same `T0` tar | Extract `C`, run & export `C1`, verify manifest, delete `C` volume only after explicit approval & manifest check, then extract `D` | Same as A Lean | Lower (loses live `C1` volume before running `D`) | **`~1.7 GiB`** optimistic (VM block reuse) / **`~2.0 GiB`** conservative (no reuse assumed) | **`10.2 GiB` min** (optimistic) / **`10.5 GiB` min** (conservative); **`11.2–11.5 GiB` pref** | Saves `~0.3 GiB` only if VM reuses freed blocks; never assume host reclamation |
| **B (Rejected)** — Two independently reconstructed (re-seeded) instances | Run `openwebui_seed.py` twice on two fresh empty volumes with the same registry seed | Structural/logical only: different random user/file/chunk/collection UUIDs, timestamps, SQLite page layouts, WAL frames, and segment dir names | Weak for isolating restart vs deletion: conflates seeding nondeterminism with branch treatment | `~1.0–1.5 GiB` | Not sized (rejected) | Rejected for Step D pilot pair; appropriate later for independent replicates (36-run matrix) |
| **C1 (Rejected)** — Reuse one writable volume (`C` then `D`) | Start/stop for control `C`, then start again and delete for `D` on the same writable volume | Broken: `D` starts from `C1`, not `T0` | Invalid: control restart/checkpoint mutates treatment's starting state and destroys `C1` | `~0.3 GiB` | Not sized (rejected) | Rejected as scientifically invalid |

**Why the existing P05A non-cache copy is NOT a bootable or complete clone:** `shared/ml1/open-webui/open-webui-p05a-001-copy/` (`1,587,245 B`, `14` regular files, `4` directories, `0` symlinks) deliberately excludes `cache/` (`277,045,771 B`, `83` regular files, `30` symlinks) and contains **no historically embedded `MANIFEST.sha256`**. Mounting it without `volume-nocopy` lets Docker copy image-baked `cache/` files over it (`ml1DockerVolumes`), mixing two origins; mounting it with `volume-nocopy` breaks offline loading of `all-MiniLM-L6-v2` under `OFFLINE_MODE=true`.

## 3. Freezing, Archiving, and Verifying the `T0` Baseline

### 3.1 Procedure (to be executed only when authorized in Step F)

1. **Repeat disk check gate (§7.3) and confirm source quiescence.** Verify zero running, paused, or restarting writable containers referencing `ml1-open-webui_data`, original container `Exited (0)`, and ports `8310/8311/8312` free. Record `docker ps --all --no-trunc --filter volume=ml1-open-webui_data`.
2. **Capture full `T0` source manifest `M0` (read-only helper).** Using the pinned Open WebUI image with `--pull never --network none --read-only --tmpfs /tmp --mount type=volume,source=ml1-open-webui_data,target=/data,readonly,volume-nocopy`, record every entry's path (structural paths readable; untrusted names hashed), file type, POSIX mode bits, numeric `uid`/`gid`, regular-file size, `mtime` (seconds and `mtime_ns`), raw symlink target string (never dereferenced), and **full streaming SHA-256 of every regular file including `cache/` model weights** (closing the unhashed `cache/` gap noted in P05A).
3. **Check `tar` capabilities and export golden archive `t0-full-volume.tar`.** Before exporting, verify whether the pinned container's `tar` supports POSIX PAX (`--format=posix`) and `--numeric-owner` (`ml1GNUTarPOSIX`). From the same strictly read-only `volume-nocopy` mount, stream an uncompressed archive preserving numeric ownership, permissions, timestamps, and symlinks without dereferencing links. Save under ignored `shared/ml1/open-webui/<p05d-pair-id>/` (dir `0700`, archive `0600`) and record the archive SHA-256.
4. **Verify source immutability (`M0_after == M0`).** Re-run step 2's read-only manifest check against `ml1-open-webui_data` and require exact equality on all **mandatory interior archive-preservable fields** (`entries_sha256`, covering paths, types, sizes, SHA-256s, modes, numeric `uid`/`gid`, symlink targets, and `mtime_s`/`mtime_ns`) **and** all **mandatory volume-root fields** (`root_metadata_sha256`, covering root `mode`, numeric `uid`/`gid`, and root `mtime_s`/`mtime_ns`). Record informational filesystem-dependent metadata (`fs_info`: `atime_ns`, `ctime_ns`, `ino`, `dir_size`, `nlink`) observationally only, because read-only Linux accesses can update `atime_ns`. Abort on any mandatory interior or root difference. *(Clarified 2026-12-29 to align with published P05F1 `ml1-fs-manifest` `schema_version: 2`, `6c9fef3`.)*
5. **Validate archive safety before extraction (§3.2).** Inspect the archive listing read-only before extracting anything into a volume. Reject any unsafe entry.
6. **Materialize independent Branch C and Branch D volumes.** Re-check host free disk before **each** extraction (§7.3). Pre-create fresh empty named volumes `ml1-open-webui-p05d-c_data` and `ml1-open-webui-p05d-d_data` (never pre-booted with Open WebUI). Verify `t0-full-volume.tar` SHA-256 before each extract. Extract with `--pull never --network none --mount type=volume,source=<branch>_data,target=/dst,volume-nocopy` so Docker never auto-populates image files over the empty target (`ml1DockerVolumes`), using `--numeric-owner` (preserving numeric `uid`/`gid` inside the isolated helper).
7. **Verify both extracted volumes against `M0` (§3.3).** Run the read-only manifest check on `ml1-open-webui-p05d-c_data` (`MC0`) and `ml1-open-webui-p05d-d_data` (`MD0`). Classify each metadata class strictly according to §3.3 (do not demand inode/block/dir-size equality or subsecond `mtime_ns` equality if `tar` falls back to `ustar`).
8. **Establish the `T0` offline scan baseline.** Extract a clean non-`cache/` snapshot directory from `t0-full-volume.tar` (keeping SQLite main DB and `-wal`/`-shm`/`-journal` strictly together per `ml1SQLiteHowToCorrupt` §§1.3–1.4; never copy a DB file without its side files). Run published `openwebui_scan.py` (`36c2fb6`) with `--profile open-webui-pilot --snapshot-kind quiesced_copy --exclude-area cache --max-file-bytes 0 --chunk-size 65536`, then run `qualify_baseline.py` (`8b6a2ad`) with `--expected-source-run-id open-webui-p05a-001`, `--expected-mappings-sha256`, and `--require-ownership-verification`. Record the full `cache/` SHA-256, symlink-target, and streaming marker audit from `t0-full-volume.tar` / `M0`.

### 3.2 Secure Archive Inspection and Extraction Safeguards

Before any extraction runs in future Step F, inspect the archive member stream read-only and **refuse extraction** on any of the following:
- Absolute member paths (starting with `/`) or path-traversal components (`..`).
- Duplicate or colliding normalized member paths.
- Unexpected special filesystem entries: block devices, character devices, FIFOs, sockets.
- Hard links whose target escapes the volume root or targets an unverified path.
- Symlinks whose resolved link target escapes `/dst` (the `30` known Hugging Face snapshot symlinks inside `cache/` must be verified to remain strictly inside `cache/` relative/internal scope before permitting extraction).
- Non-empty destination volume (verify `dst` is completely empty before extracting) or any destination inside the host root / repository.
- Unrecognized extra top-level entries outside expected volume layout (`webui.db*`, `vector_db/`, `uploads/`, `cache/`).

Also preserve the original source `ml1-open-webui_data` strictly read-only (`readonly,volume-nocopy`) on every read; never mount it writable under any helper or Compose stack.

### 3.3 Archive-Preservable vs Filesystem-Dependent Metadata Classification

| Metadata / property | Archive capability (`t0-full-volume.tar`) | Verification rule (`MC0`, `MD0` vs `M0`) | Classification if different |
| --- | --- | --- | --- |
| **Regular-file content (`SHA-256`)** | Preserved exactly | **Mandatory exact match** (incl. all `83` `cache/` files, `uploads/`, `webui.db*`, `vector_db/`) | Hard failure — abort pair |
| **Directory structure (relative paths)** | Preserved exactly | **Mandatory exact path-set match** | Hard failure — abort pair |
| **Symlink targets** | Preserved without dereferencing | **Mandatory exact raw target string match** (all `30` links) | Hard failure — abort pair |
| **Numeric ownership (`uid`/`gid`) & POSIX modes** | Interior members preserved via `--numeric-owner` (container runs as root). **Volume root (`/data`) metadata is tracked separately** from interior archive members in P05F1 `schema_version: 2` (`root_metadata` / `root_metadata_sha256`, `null` on archive-only manifests) | **Mandatory exact match for both interior members and volume root `/data` `mode` and numeric `uid`/`gid`** (`full_volume_equivalence_eligible: true` requires both; archive-only validation never establishes full-volume equivalence) | Hard failure — abort pair (`verified_different`), `unsupported` (if numeric ownership unavailable), or `contradictory` |
| **Modification time (`mtime`) precision** | **`--format=posix` (PAX):** stores subsecond nanosecond `mtime` in extended headers (`ml1GNUTarPOSIX`; Python F1 uses `tarfile.PAX_FORMAT` with decimal `mtime` headers — exact container `tar` binary support remains unverified until Step F). **`ustar`:** integer **1-second** precision only | **Interior members:** verify `tar` format actually used in Step F; PAX requires `mtime_ns` match; `ustar` fallback flags subsecond-only truncation. **Volume root `/data` `mtime`:** informational/observational during clone restoration (extracting interior files updates parent dir `mtime` on POSIX), but **still enforced for `M0_after == M0` source immutability** | Interior PAX mismatch = abort; interior `ustar` subsecond-only truncation = **`expected_archive_precision_loss`** (blocks strict full-volume equivalence); root `mtime` recorded in `root_mtime_status` |
| **Directory sizes, `atime`, `ctime`** | Not faithfully preserved (filesystem-dependent) | Record observationally only (`fs_info`); **do NOT assert equality** (including `M0_after` reads where Linux may update `atime_ns`) | Informational (`filesystem_dependent_metadata`) |
| **Inode numbers & physical block placement** | Never preserved across volume extraction | Excluded from byte-identity check | Informational (`not_preserved_by_archive`) |

Also record container-layer artifacts (`docker diff`, e.g., `/tmp/open-webui-{flkzfkc4,fypis5ec}`, `/tmp/perf-1.map` observed earlier) from the stopped P05A container before cloning as historical reference; fresh C and D containers start with clean writable layers. Compare `T0`'s non-cache SHA-256s against `open-webui-p05a-001-copy/` and report any difference honestly (even an exact match does not retroactively create a historical P05A embedded manifest).

### 3.4 Three Distinct Equivalence Definitions

1. **Byte identity (content + archive-preservable attributes):** identical file set, regular-file `SHA-256`s, directory paths, symlink target strings, numeric `uid`/`gid`, POSIX modes, and `mtime` at the verified archive precision (explicitly excluding `atime`, `ctime`, directory sizes, inodes, and physical block placement).
2. **Logical equivalence:** identical SQLite table row counts and logical records across `webui.db` (DB+WAL combined) and `chroma.sqlite3` (`embedding_metadata`, `_content`, `embeddings_queue`, `collections`, `segments`), plus identical uploaded-file hashes and vector-collection metadata.
3. **Application-level equivalence:** identical `health`/`db_health`/`ready`, `/api/version` (`0.13.5`), `identity` (`40/40` except branch-specific project/volume/port), working `signin` for existing users, and identical API visibility of planted documents (`GET /api/v1/files/{id}`).

## 4. Matched Experimental Protocol (Branches C and D)

### 4.1 Branch Isolation, Explicit Ports, and External-Volume Override

`ml/apps-audit/deployments/open-webui/compose.yaml` defaults `${ML1_OPEN_WEBUI_PORT:-8310}` and defines `volumes: data: {}` (Compose-managed `<project>_data`). **Passing `-p` alone does NOT override port `8310`**, and attaching a manually pre-created volume to `data: {}` creates ownership-label ambiguity (`com.docker.compose.volume` / `com.docker.compose.project`).

Keep committed `compose.yaml` **unchanged**, and use **branch-specific ignored env files plus branch-specific Compose override YAML files** under `shared/ml1/open-webui/<p05d-pair-id>/` (mode `0600`):

```yaml
# Example override for Branch C (branch-d sets name: ml1-open-webui-p05d-d_data)
volumes:
  data:
    external: true
    name: ml1-open-webui-p05d-c_data
```

Per Docker Compose specification (`ml1ComposeVolumes`), `external: true` with explicit `name:` forces Compose to adopt the exact pre-created volume without expecting Compose ownership labels or silently creating a new blank volume, **and** prevents `docker compose down --volumes` from deleting it accidentally.

**Design command template (NOT executed in Step D):**

```sh
# Branch C (Control) — branch-c.env explicitly sets ML1_OPEN_WEBUI_PORT=8311 (and matching WEBUI_SECRET_KEY)
docker compose -p ml1-open-webui-p05d-c \
  --env-file shared/ml1/open-webui/<pair-id>/branch-c.env \
  -f ml/apps-audit/deployments/open-webui/compose.yaml \
  -f shared/ml1/open-webui/<pair-id>/compose.p05d-c.override.yaml \
  up -d --wait --pull never --no-build

# Branch D (Treatment) — branch-d.env explicitly sets ML1_OPEN_WEBUI_PORT=8312 (and identical WEBUI_SECRET_KEY)
docker compose -p ml1-open-webui-p05d-d \
  --env-file shared/ml1/open-webui/<pair-id>/branch-d.env \
  -f ml/apps-audit/deployments/open-webui/compose.yaml \
  -f shared/ml1/open-webui/<pair-id>/compose.p05d-d.override.yaml \
  up -d --wait --pull never --no-build
```

| Parameter | Original preserved source (untouched) | Branch C (restart control) | Branch D (native deletion) |
| --- | --- | --- | --- |
| Compose project (`-p`) | `ml1-open-webui` | `ml1-open-webui-p05d-c` | `ml1-open-webui-p05d-d` |
| Volume (`external: true`, `name:`) | `ml1-open-webui_data` (stopped, read-only export only) | `ml1-open-webui-p05d-c_data` | `ml1-open-webui-p05d-d_data` |
| Explicit `ML1_OPEN_WEBUI_PORT` (`B07` provisional) | `8310` (must stay stopped/free) | **`8311`** (`127.0.0.1:8311->8080/tcp`) | **`8312`** (`127.0.0.1:8312->8080/tcp`) |
| Image / `mem_limit` / `restart` | Pinned `v0.13.5` digest, `3g`, `"no"` | Identical (`--pull never --no-build`) | Identical (`--pull never --no-build`) |
| Shared writable storage | None | None | None |
| Negative control canary | Never sent | Never sent | Never sent |
| Retained canary | Unmodified | Unmodified (must remain preserved) | Unmodified (must remain preserved) |
| Target canary | Planted | Unmodified (no `DELETE`; must remain preserved) | Exactly one native `DELETE /api/v1/files/{target_id}` (Step E contract) |

**Mandatory pre-start verification (future execution helper, before `up` and after `up`):**
1. Parse `docker compose ... config --format json` **in memory only** (never print or save rendered config because it contains `WEBUI_SECRET_KEY`).
2. Confirm effective `name` == exact branch project (`ml1-open-webui-p05d-c` or `-d`).
3. Confirm effective `volumes.data.external == true`, `volumes.data.name == <branch>_data` (never `ml1-open-webui_data`), and the service mount targets `/app/backend/data` with **no** bind mounts.
4. Confirm effective published ports contain **exactly one** binding: `127.0.0.1:8311->8080/tcp` (C) or `127.0.0.1:8312->8080/tcp` (D), `publish_all` off, host network off.
5. Confirm `image` equals the exact pinned digest, **zero** `build:` directives exist, and `--pull never --no-build` are passed to `up`.
6. Verify `WEBUI_SECRET_KEY` consistency across original `.env`, `branch-c.env`, and `branch-d.env` by comparing in-memory `SHA-256` digests (emit boolean `secret_fingerprint_matches: true/false` only; never print/persist secrets or raw `.env` values).
7. After `up`, verify runtime identity via `openwebui_check.py identity --project <branch> --port <8311|8312>` and inspect Docker container `Mounts` to confirm exact volume name attachment and confirm `ml1-open-webui_data` remains detached from any new/running container.

### 4.2 Execution Mode on Mac M4: Sequential vs Concurrent

**Selected: Sequential execution (Control `C` first, then Treatment `D`).**
- Docker Desktop VM reports `7.65–7.7 GiB` RAM (`16.0 GiB` host); one Open WebUI container uses `~681–703 MiB` (`mem_limit: 3g`). Sequential execution avoids concurrent RAM/CPU/thermal contention and overlapping `Docker.raw` growth bursts, and guarantees zero port collisions.
- **Limitation — branch-order confounding:** Running `C` then `D` leaves wall-clock time and host background load unmatched between branches. Record exact UTC timestamps, host free disk, and `docker stats` for both; counterbalance `D`/`C` order across future independent replicates (P16b).

### 4.3 Predeclared Common Observation Window (Timing Model — No Contradiction)

Using a **monotonic clock** (`time.monotonic()`) alongside UTC wall-clock timestamps for log correlation, define these distinct points inside each branch:

- **`t_act0` (action-slot start):** monotonic timestamp captured immediately after `t_*2` (`POST /api/v1/auths/signin` + `GET /api/v1/files/{target_id}`) completes and pre-action checks pass.
- **`t_req_start`, `t_req_end` (request submission and completion):**
  - Branch **C** (Control): sends **no** deletion request (`t_req_start = null`, `t_req_end = null`, `action_elapsed_s = 0.0`).
  - Branch **D** (Treatment): submits **exactly one** authorized `DELETE /api/v1/files/{target_id}` at `t_req_start` and records `t_req_end` upon HTTP response, timeout, or transport failure (**never** auto-retry an uncertain deletion).
- **`t_settle_min` (minimum post-response settling requirement):** minimum duration the container must stay running **after** `t_req_end` (Branch D) or `t_act0` (Branch C) before initiating shutdown. **Numeric value: `TBD` pending Step E** (if Step E verifies deletion is purely synchronous, a short floor anchored to the container healthcheck cycle `15 s` can be frozen before Step F; if async/background work exists, `t_settle_min` must cover the verified task horizon).
- **`W_obs` and `t_deadline = t_act0 + W_obs` (common observation deadline):** **predeclared BEFORE Branch C starts**, sized so `W_obs >= max_expected_delete_latency + t_settle_min` (numeric `W_obs`: **`TBD` pending Step E**). Branch **C** sleeps directly from `t_act0` until `t_deadline` — **it does NOT depend on any future measurement from Branch D.** Branch **D** runs its single `DELETE`, then holds running until `max(t_deadline, t_req_end + t_settle_min)`.
- **`delta_max` (allowed timing skew):** predeclared tolerance (**`TBD` pending Step E**, informed by scheduler/shutdown jitter) comparing actual action-window durations `actual_W_C` vs `actual_W_D`, where `actual_W = t_stop_start - t_act0`.
- **If `DELETE` latency exceeds `W_obs` (or `t_req_end + t_settle_min > t_deadline`):** allow the single in-flight request to finish or hit its predeclared HTTP client timeout (do not kill mid-request unless host free disk approaches `5.0 GiB`), still wait `t_settle_min` after `t_req_end`, set `window_exceeded: true`, record `actual_skew_s = actual_W_D - actual_W_C`, and classify timing as **`timing_unmatched`** (`timing_matched: false`). Never claim perfect timing equivalence, never silently re-run `C` to mask skew, and never repeat an uncertain `DELETE`.
- **Asynchronous cleanup:** if Step E discovers background/async deletion or compaction tasks, either extend `t_settle_min` and `W_obs` to cover the verified horizon **or** declare a separate matched follow-up observation phase (`C2`/`D2` with its own common deadline `W_cleanup`), keeping immediate post-action evidence (`C1`/`D1`) distinct from delayed cleanup evidence (`C2`/`D2`).
- **Actual measured timing fields recorded per branch:** `startup_s`, `t_act0_to_req_start_s`, `action_elapsed_s`, `post_response_settle_s`, `actual_W_s`, `shutdown_s`, `total_uptime_s`, `window_exceeded`, `actual_skew_s`, and `timing_matched` (plus UTC wall-clock start/end anchors).

### 4.4 Exact Proposed Sequence

```text
Phase 0 (Offline, pre-Step-F)
  Step E: verify DELETE /api/v1/files/{id} source (sync vs async tasks, WAL/Chroma calls, error paths)
  Freeze W_obs, t_settle_min, optional W_cleanup, delta_max, HTTP timeout, run IDs, and API list before start

Phase 1 (Freeze T0 — repeat disk check gate before each major step)
  1. Verify ml1-open-webui Exited (0), 0 writable users, ports 8310/8311/8312 free
  2. Read-only full-volume manifest M0 (incl. cache/ SHA-256 + 30 symlink targets + tar format check)
  3. Export t0-full-volume.tar (readonly, volume-nocopy) -> record SHA-256
  4. Re-verify M0_after == M0 (abort on any difference)
  5. Inspect archive safety (§3.2); pre-create branch volumes; extract C and D (--mount ...,volume-nocopy)
  6. Verify MC0 == M0 and MD0 == M0 under §3.3 classification rules
  7. Extract T0 non-cache copy -> openwebui_scan.py (36c2fb6, --exclude-area cache)
     + qualify_baseline.py (8b6a2ad) + record cache/ SHA-256/symlink/marker audit

Phase 2 (Branch C — Control, 1st, -p ml1-open-webui-p05d-c, :8311, external volume override)
  Disk check -> compose config in-memory validation -> up -d --wait --pull never --no-build
  t_C0: startup healthy (compose start_period 120s; prior 15.8–21.7s)
  t_C1: openwebui_check.py health, version (0.13.5), identity (--project ... --port 8311) + Mounts check
  t_C2: POST /api/v1/auths/signin (target) + GET /api/v1/files/{target_id}
        (+ symmetric retained check only if predeclared identically for BOTH branches)
  t_act0 -> NO DELETE -> hold until t_deadline = t_act0 + W_obs
  t_C4: live openwebui_check.py evidence + docker stats + sanitized logs
  t_C5: docker compose -p ml1-open-webui-p05d-c stop (stop_grace_period 30s; prior ~2s)
  t_C6: verify quiesced (ExitCode 0, docker ps --all --filter volume=..., inventory quiesced) + docker diff + logs
  t_C7: disk check -> export C1 non-cache copy (+ read-only cache/ SHA-256/symlink/marker audit)
        -> openwebui_scan.py (36c2fb6, identical args, --run-id <C1-id>)

Phase 3 (Branch D — Treatment, 2nd, -p ml1-open-webui-p05d-d, :8312, external volume override)
  Disk check -> compose config in-memory validation -> repeat t_D0–t_D2 identically on :8312
  t_act0 -> submit ONE DELETE /api/v1/files/{target_id} (NO auto-retry!) -> hold until max(t_deadline, t_req_end + t_settle_min)
  Record timing fields (§4.3), HTTP status, sanitized body summary; repeat t_D4–t_D7 identically
  CRITICAL: NEVER run pre-deletion qualify_baseline.py on D1!

Phase 4 (Source check & comparison)
  Verify original ml1-open-webui_data manifest == M0 and container still Exited (0)
  (Optional separate phase): chromadb 1.5.9 API read-only cross-check on disposable copies of C1 & D1
  Evaluate T0 vs C1, T0 vs D1, and C1 vs D1 under §5 matrix
```

### 4.5 Unavoidable Differences to Measure and Report

- **Wall-clock timestamps & JWTs:** fresh JWT `iat`/`exp` on `signin`; UTC timestamps in logs/metadata.
- **SQLite WAL checkpointing:** default `PASSIVE` auto-checkpoint runs at `1000` WAL pages (`ml1SQLiteWAL` §3.1; `~4 MiB` at `4 KiB` pages), whereas P05A's `-wal` was `127,752 B` (`~31` `4 KiB` pages); connection close/reopen may still checkpoint or rotate WAL salts/frames.
- **Chroma flush/compaction:** P05A kept both vectors in `embeddings_queue` with all-zero `data_level0.bin` (`1` vector/collection); restart or delete may trigger flush/compaction.
- **Background startup probes & healthchecks:** unconditional Ollama TCP probes (`config.py:241-281`), `/health` checks every `15 s`, and writable-layer `/tmp/open-webui-*` + `/tmp/perf-1.map` files.
- **Symmetric optional post-action API checks:** do **not** run `query/doc` on `D1` before stopping unless the exact same `query/doc` runs on `C1` at the same offset; prefer putting post-action live retrieval probes in a separate restart phase (`C1b`/`D1b`) on disposable copies.

## 5. Measurement and Analysis Matrix (`T0`, `C1`, `D1`)

Report all three pairwise contrasts separately:
- **`T0 vs C1` (Combined control delta):** measures the **combined** effect of restart, `signin`, healthcheck, Ollama probe, SQLite checkpointing, Chroma lifecycle, and background activity — **cannot isolate individual mechanisms**.
- **`T0 vs D1` (Total treatment delta):** combined non-deletion effects **plus** native deletion. Never attribute `T0 vs D1` alone to deletion.
- **`C1 vs D1` (Differential treatment contrast):** primary comparison associating differences with the native `DELETE` action, bounded by timing skew, branch order, and nondeterminism caveats.

### 5.1 Per-Artifact Interpretation Rules

| Artifact / metric (unit) | `T0 vs C1` expected / interpretation | `T0 vs D1` | `C1 vs D1` attribution rule |
| --- | --- | --- | --- |
| `webui.db` logical records (`(table, row_id_or_rowid)`) | Target `1 -> 1`, retained `1 -> 1`, `file`/`user`/`auth` counts stable. Target/retained loss invalidates pair (§6) | Target `1 -> 0` (logical removal) or `1 -> 1` (survived); retained `1` | Target `1` in `C1` vs `0` in `D1` = logical DB removal associated with delete. **Logical disappearance alone does NOT prove uploaded-file removal!** |
| `webui.db` + `-wal` + `-shm` + `-journal` raw bytes | Bytes **may relocate** between `-wal` and main DB (checkpoint/rotation) or change raw multiplicity without losing logical evidence | May fall, stay equal, or shift across main DB / `-wal` / freelist pages | Never equate equal counts with identical offsets. Record per-file counts, sizes, and `SHA-256`; marker in `D1` bytes (even with logical row `0`) = **physical residue observed** |
| SQLite WAL / journal / freelist / shadow-table remnants | Check clean-shutdown `-wal` size and absence of hot `-journal` | Same; hot `-journal` -> `inconclusive` | `PRAGMA secure_delete` `OFF`/`FAST` leaves deleted content on unused/freelist pages, and **core `PRAGMA secure_delete` covers ordinary tables only — NOT virtual-table shadow tables such as FTS3/FTS5** (`ml1SQLiteSecureDelete`). FTS5 retains old entries until merge unless FTS5's separate `secure-delete` option is `1` (`ml1SQLiteFTS5` §6.13) |
| `uploads/` regular files & bytes | Target & retained files **both** byte-identical (`SHA-256`, size, file identity) | Target file absent or present; retained byte-identical | Establishing uploaded-file removal requires **file-identity and complete `uploads/` inventory evidence** (`not_observed` under complete scan), **not** logical DB disappearance alone |
| Chroma logical records (`(storage, row_id)`) | Target & retained `1` each in `embedding_metadata`, `_content`, `embeddings_queue` (FTS5 virtual view drift-checked, not double-counted) | Target `0` or `1` per storage; retained `1` | Report **each storage separately**. Partial removal (e.g., `collections` gone while `embeddings_queue` or `_content` retains rows) = **mixed/partial residue** |
| Chroma physical artifacts (`chroma.sqlite3` raw + HNSW segment dirs) | Check if `data_level0.bin` stays all-zero or flushes on restart; check raw counts & segment UUIDs | Check segment dir removal/retention, raw `chroma.sqlite3` bytes & `FLOAT32` queue vectors | `all_zero=true` does **not** prove embeddings absent (nor does `all_zero=false` decode HNSW). Segment dir retained in `D1` while `C1` unchanged = physical artifact survived |
| `cache/` & `other_artifacts` | Full `SHA-256` of `83` `cache/` files + `30` symlink targets + `0` marker hits | Same full audit; flag any new/modified file | Unexpected change in `D1` (not `C1`) associates with `D` branch; uninspected change marks `cache/` **`inconclusive`** |
| Target survival | **Must remain `present`** (uploads + logical DB + logical vector) | Primary outcome per store × method | If target disappeared in `C1`, **deletion attribution is prevented** for that outcome |
| Retained control preservation | **Must remain `present`** and unchanged | **Must remain `present`** and unchanged | Distinguish **possible over-deletion** (observed loss in `D1` while intact in `C1`/`T0`, cause not yet isolated) vs **confirmed over-deletion** (causally tied to deletion handler via Step E / repeated matched runs with clean control) |
| Negative-control contamination | `not_observed` (`0` hits everywhere incl. `other_artifacts`, `cache/`, logs) | Same | Any positive hit anywhere = **`contaminated`** (pair invalid; takes precedence over incomplete coverage) |
| Incomplete / inconclusive inspection | Marks affected store `inconclusive` (`null` total) | Same | Never convert `null` / `inconclusive` to `0` or `"deleted"`; `C1 vs D1` attribution is **indeterminate** for that store |

### 5.2 Hard Interpretation Prohibitions

1. **No cross-unit subtraction** (never subtract physical bytes from logical records).
2. **No offset equivalence from equal counts** (byte counts alone do not prove unchanged offsets/pages).
3. **No complete-erasure claim from missing markers** (does not rule out freelist/unused pages, FTS5 shadow tables, encoded/tokenized text, undecoded HNSW graphs, logs, OS/APFS/VM blocks, or backups; `ml1SQLiteSecureDelete`, `ml1SQLiteFTS5` §6.13).
4. **Do NOT run pre-deletion `qualify_baseline.py` on `D1`** (it requires target presence). Use generic `openwebui_scan.py` plus a future separate post-action evaluator allowing target `not_observed` while requiring retained `present` and clean negative controls.
5. **Logical disappearance ≠ file removal:** require independent `uploads/` file-identity and complete inventory evidence.

## 6. Validity, Failure, Retry, and Abandonment Rules

| Condition | Predeclared trigger | Scope of invalidation / action |
| --- | --- | --- |
| **Eligible `T0` baseline** | Quiesced `M0 == M0_after`; `MC0 == M0`, `MD0 == M0` (§3.3); `openwebui_scan.py` exit `0`; `qualify_baseline.py` `ownership_verified_populated_baseline` (`A–E` true); `cache/` SHA-256 + symlink + marker audit clean | Gate to proceed to Branch C |
| **Successful control `C1`** | Healthy `identity` + `Mounts` pass; no `DELETE`; clean `ExitCode 0`; `openwebui_scan.py` exit `0`; `cache/` audit clean; **BOTH target AND retained preserved:** uploaded-file identity & `SHA-256`, logical `webui_db` records, `file.id`/`file.user_id` ownership mappings, relevant logical vector-store evidence (`collections`/`segments` + 3 storages; physical relocation allowed if logical intact), and clean negative controls | Valid control reference |
| **Control unexpected change** | Physical byte relocation/WAL rotation while all logical & upload checks stay intact vs logical loss | Physical-only shift: **record observation**, control remains valid. Logical loss in `C1`: **blocks deletion attribution** (see pair vs store scope below) |
| **Successful deletion request (`D`)** | Single `DELETE` matching verified Step E status/payload contract, no transport error | Proceed to `max(t_deadline, t_req_end + t_settle_min)`, stop, scan (NOT proof of erasure!) |
| **Failed or uncertain deletion request** | HTTP `5xx`, timeout, connection drop, `408`/`409`, unexpected `2xx`/malformed JSON, or definitive `4xx` refusal | **NO automatic retry.** Record `uncertain` (`reconciliation_required: true`) or `rejected`; still stop, export, and scan `D1`; preserve volume & journal |
| **Whole-pair invalidation** | `T0` fails qualification; `MC0`/`MD0 != M0`; original `ml1-open-webui_data` mutated; image/env/secret mismatch; negative-control contamination anywhere; **`C1` loses target OR retained uploaded file, `webui_db` logical record, or ownership mapping**; unexpected `C1` drop in `file`/`user`/`auth` row counts | **Invalidates entire pair** for causal deletion attribution; retain all evidence |
| **Store-scoped invalidation** | Single-store incomplete/inconclusive scan (`exit 4`, hot `-journal`, unreadable entry, mid-scan change); unexpected `C1` logical loss confined strictly to one Chroma sub-storage; uninspected `cache/` modification | **Invalidates deletion attribution for that store only**; other complete stores remain constrained observations with explicit pair-level caveat (never generalized) |
| **Timing skew (`window_exceeded`)** | `DELETE` exceeds `W_obs` or `|actual_W_D - actual_W_C| > delta_max` | Classify pair `timing_unmatched` (`timing_matched: false`); report actual deltas honestly (never claim timing equivalence) |
| **Possible vs confirmed over-deletion** | Retained canary missing/altered or unrelated `user`/`file`/`collection` count drops in `D1` while intact in `C1` & `T0` | Initially **`possible_over_deletion`** (preserve `C1` & `D1` volumes; never re-upload to mask loss). Escalates to **`confirmed_over_deletion`** only when causally linked to the deletion path via Step E source verification and/or repeated matched runs with clean controls |
| **Retry eligibility** | Read-only offline scans/exports may rerun into **new unused run IDs/dirs** (preserving first attempt). Mutating `DELETE` is **never** auto-retried. Replacing an invalid pair requires **new fresh clones** and **new run IDs** | No in-place overwrite of prior run evidence |
| **Abandonment & storage exhaustion** | Host free space approaches **`5.0 GiB`** during any step, source mutation, contamination, or crash | Interrupt further operations immediately; stop own running branch container only (never prune); preserve logs, journals, volumes, and manifests |
| **Unexpected background activity** | Unexpected outbound HTTP, unexpected `cache/` file change, unexpected DB/table write in `C1`, or marker in writable layer | Record as confounding observation; mark affected store/claim `inconclusive` until root cause is inspected |

## 7. Storage and Hardware Feasibility (MacBook Air M4)

All baseline measurements come from read-only host checks (`df -k`, `stat` on `Docker.raw`, `du -sk` on `shared/ml1/open-webui/`, `2026-12-28` 11:1x IST); **no Docker commands were executed**. Everything remains **$0 / free**.

### 7.1 Measured Baseline Values

| Item | Measured value | Source / timestamp |
| --- | --- | --- |
| Host free disk (`/System/Volumes/Data`) | **`10.72 GiB`** (`11,240,000 KiB`) | `df -k`, `2026-12-28` 11:1x IST (earlier: `9.66` P02, `9.43` P05A, `9.19`/`8.20` P05C, `11.72` morning `2026-12-28`; later read-only check `2026-12-29`: **`14.76 GiB`**, `15,480,000 KiB`, no Docker inspected) |
| Observed non-Docker host free-space fluctuation | **`~3.5 GiB`** (`8.20 -> 11.72 -> 10.72 GiB`) | Measured across `2026-12-27`–`28` with `Docker.raw` unchanged |
| `Docker.raw` allocated / apparent size | **`9.85 GiB`** (`20,659,624` 512-B blocks) / `228.3 GiB` apparent | `stat`, `mtime Dec 27 16:12:18 2026` |
| Open WebUI `v0.13.5` image | Already local (`0 B` new download) | `open-webui-p02-001/run.yaml` |
| Populated volume `ml1-open-webui_data` | `278,633,016 B` (`~265.7 MiB`, `97` files, `30` symlinks) | `open-webui-p05a-001/run.yaml` |
| `cache/` portion / non-`cache/` portion | `277,045,771 B` (`~264.2 MiB`) / `1,587,245 B` (`1,576 KiB` `du -sk`) | `open-webui-p05a-001` & `p05c-001` |
| Container writable layer / evidence dirs | `60.2 MB` (`~57.4 MiB`) / `52–56 KiB` per dir | `open-webui-p05a-001` & `du -sk` |
| Host RAM / Docker VM RAM / container idle RAM | `16.0 GiB` / `7.65–7.7 GiB` / `681.3–703.0 MiB` (`mem_limit: 3g`) | `open-webui-p02-001` & `open-webui-p05a-001` |

### 7.2 Transparent Starting Free-Space Formula

$$\text{required starting free space} = \text{runtime safety floor} + \text{conservative peak incremental storage} + \text{host fluctuation allowance}$$

- **Runtime safety floor:** **`5.0 GiB`** (existing hard abort floor).
- **Host fluctuation allowance:** **`3.5 GiB`** (observed 24-hour non-Docker swing with `Docker.raw` unchanged).
- **Transient buffer inside peak incremental:** **`1.0 GiB`** upper bound (covers `tar`/extract buffering, WAL/HNSW churn, and sparse `Docker.raw` allocation).
- **Preferred starting free space:** minimum + `1.0 GiB` additional margin.
- **No unmeasured reclamation credit:** never count removed Docker volumes/blocks as available host free space until **actual** `df -k /System/Volumes/Data` recovery is measured.

| Configuration | Steady-state (est.) | Conservative peak (`steady + 1.0 GiB` buffer, est.) | Minimum start (`5.0 + peak + 3.5`) | Preferred start (`min + 1.0`) | Status vs `10.72 GiB` today (no guarantee!) |
| --- | --- | --- | --- | --- | --- |
| **Option A Lean** (preferred) | `~0.97 GiB` (`0.26` tar + `0.52` 2 vols + `0.12` 2 layers + `0.005` non-cache copies + `0.06` logs/evidence) | **`2.0 GiB`** (`1.97` rounded up) | **`10.5 GiB`** | **`11.5 GiB`** | **Borderline / meets min only (`+0.22 GiB` above min, `-0.78 GiB` below pref)** |
| **Option A Full** (incl. 3 host `cache/` copies) | `~1.74 GiB` (`0.97 + 0.78 - 0.005`) | **`2.8 GiB`** (`2.74` rounded up) | **`11.3 GiB`** | **`12.3 GiB`** | **Below minimum (`-0.58 GiB` shortfall) — do NOT start** |
| **Fallback C2** (1 active clone at a time, lean host copies) | `~0.65 GiB` optimistic (VM reuse) / `~0.97 GiB` conservative (no reuse assumed) | **`1.7 GiB`** optimistic / **`2.0 GiB`** conservative | **`10.2 GiB`** optimistic / **`10.5 GiB`** conservative | **`11.2–11.5 GiB`** | Marginal only; saves `~0.3 GiB` only if VM reuses freed blocks internally |
| **Hold / do not start** | — | — | **`< 10.2 GiB`** (even optimistic C2) | — | Wait for host recovery or authorized cleanup before Step F |

### 7.3 Repeated Disk-Check Gates During Execution

Repeat `df -k /System/Volumes/Data` and read-only `stat` on `Docker.raw` **immediately before every major operation**:
1. Before `T0` archive export.
2. Before extracting Branch `C` volume.
3. Before starting Branch `C` container.
4. Before exporting `C1` snapshot copy.
5. Before extracting Branch `D` volume.
6. Before starting Branch `D` container.
7. Before exporting `D1` snapshot copy.
8. Before each offline scanner run or optional isolated `chromadb` copy.

If host free space drops below **`5.0 GiB`** (or if the remaining step's projected allocation would breach `5.0 GiB`), **stop immediately**, preserve all completed artifacts, and report measured values. **Sequential RAM** (`~0.7 GiB` vs `7.65 GiB` Docker VM / `16.0 GiB` host) remains feasible without guarantees against unrelated host load.

## 8. Remaining Decisions and Dependencies Before Step F

> **Status addendum (2026-12-29):** Since Step D v2 (`aa11bd2`), **Step E** (sanitized source-study methodology, `bc466a8`) and **P05F1** (offline preservation utilities, `schema_version: 2`, `6c9fef3`) have been published, and **P05F2A** (offline identity, Compose-dict, storage-gate, and qualification helpers in `ml/apps-audit/preparation/`) is drafted locally awaiting review. **Zero Docker commands, calibrations, or deletion experiments have been executed.** Numeric timing parameters (`W_obs`, `t_settle_min`, `delta_max`), container `tar` capability verification, runtime Compose integration, and the separate post-action evaluator remain pending.

1. **Step E (next, not started):** inspect Open WebUI `v0.13.5` source (`routers/files.py:1058+`, `Storage.delete_file`, `Files.delete_file_by_id`, `ASYNC_VECTOR_DB_CLIENT.delete_collection`, WAL/Chroma checkpoint/flush calls, sync vs async tasks, error paths) directly from the pinned image commit or container. Freeze `W_obs`, `t_settle_min`, optional `W_cleanup`, `delta_max`, HTTP timeout, and verified `DELETE` response contract.
2. **Pre-Step-F owner choices:** approve Option A Lean (and ensure `>= 10.5 GiB` min / `11.5 GiB` pref free right before starting), provisional ports `8311`/`8312` (`B07` open), symmetric API check scope (`GET /api/v1/files/{target_id}` only vs adding retained/query checks), and optional isolated `chromadb 1.5.9` API cross-check on disposable `C1`/`D1` copies.
3. **Helper / tooling work (not built in Step D):** read-only full-volume `tar` manifest/export helper (verifying `--format=posix` vs `ustar`, archive safety inspection, `cache/` SHA-256 + symlink targets), Compose pre-start in-memory verifier (`external: true` override + port/secret-fingerprint checks), and a separate post-action evaluator allowing target `not_observed`.
4. **Open broader dependencies:** `B11` (final team pins; no `pin.yaml`), `B07` (port contract), `B02` (Contracts 5/6), `B12` (`survival.csv` publication rule), HNSW binary decoding (`P09`), and independent teammate reviews (`checked_by` blank on figures and citations).

## 9. Primary Technical References

Verified primary documentation supporting this protocol (cited in [`paper/refs/ml1.bib`](../../paper/refs/ml1.bib) and [`paper/provenance/ml1.csv`](../../paper/provenance/ml1.csv)):
- `ml1DockerVolumes` — Docker Docs, *Volumes* (`Back up a volume`, `Restore a volume from a backup`, `volume-nocopy`).
- `ml1ComposeVolumes` — Docker Docs, *Compose file reference: Volumes* (`external`, `name`, `labels`).
- `ml1GNUTarPOSIX` — GNU tar manual, *POSIX Format* (`--format=posix` PAX extended nanosecond `mtime` headers vs integer-second `ustar`).
- `ml1SQLiteWAL` — SQLite, *Write-Ahead Logging* (`2. How WAL Works`, `2.1 Checkpointing`, `3.1 Automatic Checkpoints`, `3.2 Application-Initiated Checkpoints`).
- `ml1SQLiteHowToCorrupt` — SQLite, *How To Corrupt An SQLite Database File* (`1.3. Deleting a hot journal`, `1.4. Mispairing database files and hot journals`).
- `ml1SQLiteSecureDelete` — SQLite, *PRAGMA Statements* (`PRAGMA secure_delete`: `OFF`/`FAST`/`ON` and virtual-table/shadow-table limitation for FTS3/FTS5).
- `ml1SQLiteFTS5` — SQLite, *The SQLite FTS5 Extension* (`6.13 The 'secure-delete' Configuration Option`).
