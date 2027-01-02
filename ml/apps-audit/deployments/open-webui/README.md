# Open WebUI candidate deployment

[ML 1 · Nehal](../../../../docs/ml1/README.md) · [Deployment checks](#checks) · [Java inputs](../../../../docs/java1/three-apps-and-fides.md)

**Status (2026-12-27): provisional candidate verified once on a disposable empty deployment (`open-webui-p02-001`, research log `ML1-014`); not yet a final team-approved pin.** Statements below distinguish *from source* expectations from *observed* runtime facts (see [First runtime observation](#first-runtime-observation-2026-12-27) below). [`pin.yaml.example`](pin.yaml.example) stays a blank form until the final pin decision is approved.

## Candidate

| Item | Value | How it was checked |
| --- | --- | --- |
| App version | Open WebUI v0.13.5, full image ([release](https://github.com/open-webui/open-webui/releases/tag/v0.13.5), 2026-11-25) | GitHub releases API |
| Image | `ghcr.io/open-webui/open-webui:v0.13.5@sha256:e0dc5a8bf5c71cadf339d1e7b9408b357da75fb2854f82cad57a1609fadf2a22` | ghcr.io registry, 2026-12-24 15:45 UTC: the `docker-content-digest` header equals the SHA-256 of the index document |
| linux/arm64 image | `sha256:25d838c7d9a8bfa6a2e58dafa9d7cfd788d9794dd1e19e43c3bbe466c5246498`, 1.48 GB compressed in 19 layers | the arm64 entry of that index and its manifest |
| linux/amd64 image | `sha256:ef26f62787fd9b350cf9f9554f20e8d0caf2d0e6f6c351d1558b24c98633986a` | the same index |
| Source commit | `926f826eaef6179c092a936eede6c7363e425975` (image label `org.opencontainers.image.revision`, env `WEBUI_BUILD_HASH`) | image configuration on the registry |
| Inside the image | Python 3.12.16, Debian trixie, user root, port 8080, `CMD bash start.sh`, chromadb 1.5.9 | image configuration and `backend/requirements.txt` at the tag |

No image was pulled to find these values.

## Why this configuration

| Choice | Chosen | Alternatives and reason |
| --- | --- | --- |
| Version | v0.13.5, provisional (Nehal, 2026-12-24) | The repository has no agreed pin. Java 1's adapter (`OpenWebUiAdapter.java`) targets v0.13.5; the Notion plan said v0.12.0; v0.14.3 is the latest. From v0.13 chat messages are also stored in a `chat_message` table, so scans differ between versions. The team pin decision is still open. |
| Image variant | full | Slim defaults to pgvector (`VECTOR_DB`, `config.py:481`) and has no built-in models, so it would need PostgreSQL. CUDA and Ollama variants add things we don't use. |
| Digest | multi-platform index digest | Docker picks the native image (arm64 on Apple Silicon, amd64 on Linux PCs) from one immutable reference. Pinning the arm64 digest would break x86 machines. |
| Data | named volume `<project>_data` at `/app/backend/data` | The image keeps its built-in models in `/app/backend/data/cache`. Docker copies image content into a new named volume ([Docker docs](https://docs.docker.com/engine/storage/volumes/#populate-a-volume-using-a-container)); a host folder would hide the models, and offline mode would then fail to load the embedder. |
| Services | one container, own Compose project `ml1-open-webui` | Open WebUI needs no database or queue service. [`infra/base.yml`](../../../../infra/base.yml) always starts MinIO, Ollama, PostgreSQL, RabbitMQ and Redis, so it is not used. |
| Network exposure | `127.0.0.1:8310` only; the port is configurable, the address is not | The repository assigns ML 1 the block 8300–8399 ([`infra/.env.example`](../../../../infra/.env.example)). 8310 is a provisional assignment for this app inside it (B07). |
| Offline | `OFFLINE_MODE=true`, `HF_HUB_OFFLINE=1`, `ENABLE_VERSION_UPDATE_CHECK=false` | Without them, startup asks Hugging Face for model updates and checks for new versions (`env.py:1199-1203`, `retrieval/utils.py` `get_model_path`). |
| Model connections | Ollama and OpenAI connections off | Both are on by default; the OpenAI one points at `api.openai.com`. No chat model is part of this step. |
| Stores | `VECTOR_DB=chroma`, built-in embedder `sentence-transformers/all-MiniLM-L6-v2` (`RAG_EMBEDDING_ENGINE` empty) | Explicit, so a default change cannot move the vectors elsewhere. A controlled embedding endpoint comes later (it needs `RAG_EMBEDDING_ENGINE=openai`). |
| Configuration | `ENABLE_PERSISTENT_CONFIG=false` | With it off, settings come only from compose.yaml and `.env`, and admin-panel changes last until the next restart (`models/config.py`). With it on, the first start copies settings into the database, and later env changes are ignored. |
| Login | `WEBUI_AUTH=true`, `ENABLE_SIGNUP=false`, `DEFAULT_USER_ROLE=pending` | v0.13.5 lets the first account sign up and become admin even with signup off (`routers/auths.py:867`), then turns signup off itself. Other synthetic users are created by that admin. |
| Integrations | community sharing, web search, image generation, Google Drive, OneDrive and OpenTelemetry off | Most are already off by default; stated so that a default change cannot turn them on. |
| Secret | `WEBUI_SECRET_KEY` required from `.env` | Compose refuses to start without it. Unset, `start.sh` would write a new key to `/app/backend`, outside the volume, on every new container. |
| Health check | the image's own test; `start_period` 120 s, every 15 s | Allows for loading the embedder on a CPU. The timing is a guess until observed. |
| Limits | `mem_limit` 3g (`ML1_OPEN_WEBUI_MEM_LIMIT`), logs 3 × 10 MB, `restart: "no"` | Memory is an estimate, about 0.8–2 GB expected. A crash stays visible instead of restarting. |

Every variable name in [compose.yaml](compose.yaml) was checked against the v0.13.5 source; [`test_openwebui_check.py`](../test_openwebui_check.py) lists the file and line for each one.

## Prerequisites

1. **Disk.** These are estimates from registry sizes; measure after the first pull with `docker system df`.

   | Item | Size |
   | --- | --- |
   | Download, arm64 (verified) | 1.48 GB |
   | Image on disk, extracted | 3.3–4.5 GB (estimate) |
   | Highest use during the pull | about 5.6 GiB |
   | Built-in models copied into the volume | about 0.3 GB |
   | Runtime data, logs, evidence | about 1.8 GiB |

   **Needed free space: at least 11 GiB, 15 GiB recommended.** On 2026-12-24 the Mac had 2.8–5.3 GiB free, so deployment is blocked until space is freed.
2. **Docker Desktop running**, started by its owner, with Compose v2. Docker Desktop's disk limit is a personal setting; check it is not smaller than the image.
3. **Check readiness**, from the repository root:

   ```sh
   python3 ml/apps-audit/deployments/openwebui_check.py preflight
   ```

   Expected: `Overall: pass`, or `warn` for an image that still needs pulling. A `fail` names what to fix; `unavailable` usually means Docker is not running.

## Local settings

```sh
cd ml/apps-audit/deployments/open-webui
cp .env.example .env
chmod 600 .env
python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # paste after WEBUI_SECRET_KEY=
git check-ignore .env        # prints .env: Git ignores it
```

Never commit `.env`, and never share the output of `docker compose config`: it prints the secret. Validate with `--quiet`, which prints nothing when the file is valid. This works with Docker Desktop off:

```sh
docker compose -f ml/apps-audit/deployments/open-webui/compose.yaml config --quiet
```

Compose rejects a missing or empty `WEBUI_SECRET_KEY`, a non-numeric host port and a port above 65535, as observed on 2026-12-24 with Docker Desktop off. An empty port setting means 8310. `preflight` also rejects ports below 1024 and short secrets, and warns about ports outside 8300–8399.

## Start (only when authorised)

```sh
F=ml/apps-audit/deployments/open-webui/compose.yaml
docker compose -f "$F" pull          # about 1.48 GB; the one download
docker compose -f "$F" up -d --wait  # returns when the health check passes
```

For a fresh, separate instance per run, add a project name to every command (`-p ml1-open-webui-run01`), and pass the same name to the checks (`--project ml1-open-webui-run01`). The volume name follows the project name, so earlier runs' data stays untouched.

Then create the first account in the browser at `http://127.0.0.1:8310` with a synthetic name and address; it becomes the admin.

## Checks

Run from the repository root. Each prints a short report, or JSON with `--json`.

| Command | What it checks |
| --- | --- |
| `python3 ml/apps-audit/deployments/openwebui_check.py health` | `/health`, `/health/db` (database ping) and `/ready` (startup complete and database reachable) each answer `{"status": true}` |
| `... version` | `/api/version` reports `0.13.5` |
| `... identity` | The container was created from the candidate reference; its image carries the index digest, native architecture and source commit; Compose project and service; published ports (below); the named volume at `/app/backend/data`; no host-folder mounts; not privileged; every setting above, plus the secret as *set* (never its value) |
| `... inventory` | Read-only listing of the volume, with its completeness and snapshot state (see [Verify the real stores](#verify-the-real-stores)) |
| `... evidence --out DIR` | All four, saved as files (see [Evidence](#evidence)) |

**Published ports.** `identity` reads every host publication on every container port, not only 8080. The only one allowed is `127.0.0.1:<port>` → `8080/tcp`. Anything else fails: another port, even on loopback; another address such as `0.0.0.0` or `::1`; or a second binding for 8080. It checks the configuration (`HostConfig.PortBindings`, used at the next start) for running and stopped containers alike. While the container runs or its state is unknown, it also checks the live bindings (`NetworkSettings.Ports`). Ports the image exposes without a host publication are allowed. Publish-all must be explicitly `false`, container state must be known, and host or shared network modes fail, because they expose ports without any binding.

| Exit | Meaning |
| --- | --- |
| 0 | Passed. Warnings are allowed, for example a live snapshot or a port outside the block. |
| 1 | A check failed. |
| 2 | Invalid usage, or the evidence folder was refused. |
| 3 | Something needed was unavailable and nothing failed: Docker off, nothing deployed, the app not answering, or no stable app state to classify a snapshot. |
| 4 | An observation was partial and nothing failed or was unavailable: the inventory could not read everything. |

The checks never start, stop or change the deployment and never pull. They talk only to 127.0.0.1, without proxies or redirects.

Tests, offline: `python3 -m unittest discover -s ml/apps-audit/deployments -v`.

## Expected stores

From the v0.13.5 source; **not yet observed**.

| Location in the volume | Holds | Source |
| --- | --- | --- |
| `webui.db` | SQLite: users and logins, chats and their `chat_message` rows, file records, knowledge bases, and a `config` table (left unused with persistent config off) | `env.py:261` `DATABASE_URL` |
| `vector_db/` | Embedded Chroma 1.5.9: `chroma.sqlite3` plus one folder per vector segment | `config.py:484` `CHROMA_DATA_PATH`; `retrieval/vector/dbs/chroma.py` `PersistentClient` |
| `uploads/` | Uploaded file bytes | `config.py:175` `UPLOAD_DIR`; `config.py:153` `STORAGE_PROVIDER` default `local` |
| `cache/` | Built-in models and caches (embedder, Whisper base, tiktoken). The source also serves "tool outputs" and "user-generated HTML" from here, so it can hold user data | `config.py:181` `CACHE_DIR`; Dockerfile; image env `SENTENCE_TRANSFORMERS_HOME`; `main.py:3258-3267` |

Outside the volume:
- Docker keeps container logs (json-file, at most 3 × 10 MB) in its own VM. Treat them as a possible store.
- The container's writable layer should hold no app data. `docker diff <container>` lists every file the container has added or changed outside the volume, read-only.

## Verify the real stores

1. `openwebui_check.py inventory` starts a short-lived helper from the same pinned image. It runs with `--pull never` and `--network none`, mounts the volume read-only (`volume-nocopy`), and Docker removes it on exit. Inside, [store_probe.py](../store_probe.py) lists:
   - every file with its size and time;
   - each SQLite file's tables with row counts;
   - Chroma collection names, dimensions and embedding counts.

   It never lists row contents. Upload names are replaced by hashes, and `cache/` is reported as totals only.
2. **Read the completeness.** The report's `observation.completeness` is one of three values:
   - `complete`: everything the inventory covers was read.
   - `partial`: some observations were made, but not all (exit 4). `completeness.issues` names each gap by kind and path:
     - `unreadable`: a file or folder;
     - `sqlite_open_failed`, `sqlite_schema_failed`, `sqlite_table_failed`: a database or table that would not open or count;
     - `chroma_failed`, `chroma_count_unavailable`: Chroma collections or counts;
     - `wal_not_read`, `journal_not_applied`: a database opened read-only without its `-wal` or hot `-journal` file;
     - `file_list_truncated`;
     - `field_missing`, `field_malformed`;
     - `self_report_mismatch`: the probe's own completeness differs from the recomputed one.

     Everything that was read is kept in `inventory`.
   - `unavailable`: no usable inventory, or output that is not a `store_probe` inventory of the expected schema.

   The checker recomputes completeness from the fields instead of trusting the probe's own value. An embedding count of 0 means counted and empty; `null` means unknown.
3. **Read the snapshot state.** Once before and once after the probe, `inventory` asks Docker which containers mount the volume, writable or read-only, and in which state. `observation.snapshot` is one of three values:
   - `quiesced`: confirmed only when, at both moments, no container that can write to the volume was running, paused or restarting, and the writable containers' states and start and finish times were unchanged. The app container counts as stopped only when Docker reports `exited` or `created` with all activity flags false.
   - `live`: a writable user was running, paused or restarting (a warning). Counts may be inconsistent across stores.
   - `unknown` (exit 3, or 1 when Docker gave an error): Docker errors, more than one matching app container, `removing` or `dead` states, missing or contradictory state values, or a change between the two checks. The Docker errors are reported as their own checks.

   Not confirming that the app runs is never taken as quiesced. For a quiesced snapshot, run `docker compose -f "$F" stop`, then the inventory, then `docker compose -f "$F" start` (only when authorised).

   What is verified is Docker's own view. Processes outside its container list, such as inside the Docker Desktop VM, cannot be seen. A container created, run and removed between the two checks would not be seen. The report repeats this under `snapshot.limits`.
4. Compare the result with the table above. Record every difference: an unexpected file, table or folder is a finding, not an error to hide. A store is reported missing only when the top of the volume was listed; otherwise it is `not_observed`.
5. Run `docker diff` on the container to confirm nothing is stored outside the volume.

## Execution, observation and research evidence

Three different claims, each needing more than the one before:

| Claim | What establishes it | What it does not establish |
| --- | --- | --- |
| **The checks ran** | The command finished, with any exit status except a crash. Exit 0 means the checks passed. | That anything was fully observed. A run against a stopped Docker finishes too, with exit 3. |
| **The observation is complete** | `observation.completeness` is `complete`. | That the stores were consistent with each other, or that the right deployment was observed. |
| **The result can support a deletion claim** | All of these together: `identity` passes on the same run; completeness `complete`; snapshot `quiesced`; evidence written with its manifest and linked from a run record. `observation.absence_claims.supported` is true only for the inventory conditions. | Anything about `cache/` contents beyond totals (`not_itemized_areas`), anything outside the volume (logs, the container layer), or network isolation. |

When `absence_claims.supported` is false, a file, table row or collection that the inventory does not show is *not observed*, not *absent*. A later deletion analysis must record it that way, and must never count an unreadable store as one where no data survived.

## Evidence

```sh
python3 ml/apps-audit/deployments/openwebui_check.py evidence --out shared/ml1/open-webui/<run-id>
```

- **What it writes.** `summary.json`, `health.json`, `version.json`, `identity.json`, `inventory.json` and `MANIFEST.sha256` (SHA-256 of each file).
  - The summary records the candidate reference, Docker and Python versions, the Git commit, the checksums of compose.yaml and the check scripts, and `inventory_observation` (completeness, snapshot state, absence claims).
  - With the app running, the inventory is a live snapshot, so a healthy run ends with `warn`. With the app stopped, health and version are unavailable (exit 3) while identity and a quiesced inventory can still pass. For a deletion claim, keep both runs.
  - Everything passes allowlists and strict patterns. The secret from `.env` is searched for, and its presence stops the write entirely, as does any credential-shaped text.
- **Where it may write.** The folder must be new or empty, and outside the repository or under the ignored `shared/`. Evidence is never overwritten.
- **Keep raw evidence out of Git.** For a run record, copy [`experiments/ml1/run.yaml.example`](../../../../experiments/ml1/run.yaml.example) to `experiments/ml1/<run-id>/run.yaml`, and link the evidence by path and manifest checksum.

## Shutdown and teardown (only when authorised)

| Step | Command | Effect |
| --- | --- | --- |
| Stop | `docker compose -f "$F" stop` | Container stops; data and container kept |
| Remove container | `docker compose -f "$F" down` | Container and project network removed; the volume and its data kept |
| Remove data | `docker compose -f "$F" down --volumes` | Also deletes this project's volume. Only after the evidence is saved and checked, and with explicit permission |
| Remove image | `docker image rm ghcr.io/open-webui/open-webui:v0.13.5@sha256:e0dc5a8bf5c71cadf339d1e7b9408b357da75fb2854f82cad57a1609fadf2a22` | Frees the image space (estimate 4–5.6 GiB); a later pull by the same digest gives the same image |

- **Never prune.** Never run `docker system prune` or `docker volume prune`, and never remove other images, volumes or containers.
- **Disk space.** Docker Desktop's disk file may give space back to macOS only gradually.

## Known limitations and open assumptions

- **Nothing observed yet (superseded for empty startup, 2026-12-27).** See [First runtime observation](#first-runtime-observation-2026-12-27) below; populated stores (users, uploads, Chroma segments, chats) remain unobserved until P05.
- **Network isolation not verified.** The container sits on Compose's default network, which can reach the internet. The offline settings remove the calls the source shows, but nothing blocks others. The browser may also load outside resources. Do not claim isolation without testing it.
- **Unverified behaviour from the source.** It is assumed, not tested, that `ENABLE_PERSISTENT_CONFIG=false` and the first-admin signup behave as the source suggests.
- **Health timing.** The health-check timing and the 3g memory limit are guesses.
- **Port.** The ML 1 block 8300–8399 is assigned in the repository. Only this app's port, 8310, is provisional (B07).
- **`cache/` is not itemized.** It is listed as totals only, because it holds about 0.3 GB of built-in models. The source says it can also hold tool outputs and user-generated HTML (`main.py:3258-3267`). Until it is itemized, nothing about individual files there can support a deletion claim.
- **Snapshot state is Docker's view.** See [Verify the real stores](#verify-the-real-stores), step 3.
- **Pin.** The version is provisional. When it becomes the pin, [Java inputs](../../../../docs/java1/three-apps-and-fides.md) needs the version and store inventory, written by Java 1 with ML 1.
- **Runs as root.** The image runs as root, as published; no extra hardening has been tested.
- **No controlled embedder yet.** The controlled embedding endpoint and its connectivity are a later step.

## First runtime observation (2026-12-27)

Observed on a single empty disposable deployment (`ml1-open-webui`, commit `d613a37`, macOS 27.0 arm64, Docker Desktop `29.3.1` with `io.containerd.snapshotter.v1`; run record [`open-webui-p02-001`](../../../../experiments/ml1/open-webui-p02-001/run.yaml), research log [`ML1-014`](../../../../docs/ml1/research-log.md)). No users, uploads, canaries or deletions were run.

- **Measured resources:** pull `156.24 s` (compressed download `1.494 GB`; `docker image inspect .Size` `1,484,165,769` B compressed content size); Docker-reported storage `5.84 GB` image (tag shown as `<none>` when pulled by digest), `278.1 MB` volume (`87` files + `30` symlinks), `59.23 MB` writable layer; `Docker.raw` allocation increased `+5.75 GiB` (`4.10 -> 9.85 GiB`); host free space fell `8.03 GiB` (`17.68 -> 9.66 GiB`, `8.02 GiB` using rounded endpoints). The remaining `~2.28 GiB` host difference is unexplained and is **not** attributed to Open WebUI. Startup `21.66 s`; idle RAM `710 MiB / 3 GiB`.
- **Verified versions and models:** `chromadb 1.5.9`, `sentence-transformers 5.5.1`, `torch 2.9.1+cpu`, `faster-whisper 1.2.1`, `tiktoken 0.13.0`, `fastapi 0.136.3`, `uvicorn 0.54.0`, SQLite `3.46.1`, Python `3.12.16`. Built-in models (`all-MiniLM-L6-v2`, `bge-micro-v2`, `faster-whisper-base`, `tiktoken`) are present in `cache/`; startup loaded `all-MiniLM-L6-v2` offline with no downloads.
- **Verified stores (empty instance):**
  - `webui.db` (`876,544` B, **WAL mode**, `-shm` `32,768` B and `-wal` `0` B still present after clean stop): 55 tables, `alembic_version=1`, `config=0` (consistent with `ENABLE_PERSISTENT_CONFIG=false`, though an empty `config` table alone does not independently prove all effective settings), all 54 data tables 0 rows (including `chat_message`).
  - `vector_db/chroma.sqlite3` (`188,416` B, **rollback journal**, no side files): 21 tables, 0 collections, no segment folders yet.
  - `uploads/`: empty directory (0 files).
  - `cache/`: 83 regular files (`277.0 MB`) and 30 HF snapshot symlinks (skipped by `store_probe.py`).
- **Checks and helper safety:** live `health`/`db health`/`readiness`/`version` (`0.13.5`)/`identity` (`40/40`) passed; live `evidence` exit `0` (`warn`, `absence_claims.supported: false`). Clean stop (`ExitCode 0`): `docker ps --all --no-trunc --filter volume=ml1-open-webui_data` **listed the stopped container**, stopped `identity` passed `39/39` (`State.Health.Status` became `"unhealthy"` after stop; `NetworkSettings.Ports` became `{}`), quiesced `inventory` exit `0` (`complete`, `quiesced`, `absence_claims.supported: true` **only within the inspected itemized scope of `ml1-open-webui_data`**, `not_itemized_areas: ["cache"]`), quiesced `evidence` exit `3` (HTTP endpoints unreachable while stopped). All 117 volume entries matched (size, mtime_ns, SHA-256 of non-`cache/` files) before and after `inventory`.
- **Unexpected log/layer notes:** startup logged an Ollama reachability probe (`host.docker.internal` ports 11434 and 12434 unreachable) despite `ENABLE_OLLAMA_API=false` (cause not established), plus `WARNING: CORS_ALLOW_ORIGIN IS SET TO '*'`. `docker diff` (4,035 lines) showed only Python bytecode/dir metadata plus `/tmp/open-webui-flkzfkc4` (purpose not inspected) outside `__pycache__`; no `.webui_secret_key` was written outside the volume.
- **Not claimed / not yet verified:** this empty-instance check does not establish successful deletion, complete network isolation, complete `cache/` coverage, absence of user data outside inspected stores, custom embedding endpoint integration, populated store layouts, or a final team-approved pin. Container left stopped with its volume preserved.

## Populated baseline observation (P05A, 2026-12-27)

Seeded once with [`openwebui_seed.py`](../openwebui_seed.py) on the existing provisional v0.13.5 deployment (run record [`open-webui-p05a-001`](../../../../experiments/ml1/open-webui-p05a-001/run.yaml), research log [`ML1-015`](../../../../docs/ml1/research-log.md)). **No deletion was performed.**

- **Design:** 1 synthetic admin (`POST /api/v1/auths/signup`, permitted with `ENABLE_SIGNUP=false` per `routers/auths.py:867`), 2 ordinary synthetic users (`role="user"` via `POST /api/v1/auths/add`), 2 comparable plain-text uploads (`494 B` target, `495 B` retained, `POST /api/v1/files/?process=true&process_in_background=false`, markers only inside body), 1 unplanted negative control (never sent over HTTP). Knowledge collections were not created because `USER_PERMISSIONS_WORKSPACE_KNOWLEDGE_ACCESS` defaults to `false` (`config.py:1761`).
- **Measured resources:** startup `15.83 s` healthy; RAM `681.3 MiB` idle → `703.0 MiB / 3 GiB` post-seed; volume `278.1 MB` → `278.6 MB` (`+489,517 B`, `87` → `97` files, `30` symlinks); writable layer `59.23` → `60.2 MB`; `Docker.raw` `+1.62 MiB`; host free `9.63` → `9.43 GiB` (`-0.20 GiB`).
- **Verified API behaviour:** both uploads reached `status: completed` with matching SHA-256 hashes (`meta.file_hash` and `file.hash`); own-user retrieval (`POST /api/v1/retrieval/query/doc`) returned each document's chunk and marker; cross-user isolation denied both directions (`GET /api/v1/files/{other}` `404`, `query/doc` `403`).
- **Critical populated store findings (inspected on a read-only private quiesced copy via temporary inline commands; volume verified by size+mtime across `127/127` entries, SHA-256 on non-`cache/` files only, and symlink targets on `30` links):**
  - `uploads/`: 2 exact files (`494 B`, `495 B`), SHA-256 identical to inputs; `1` target / `1` retained / `0` negative-control hits.
  - **`webui.db` vs `webui.db-wal`:** after clean `ExitCode 0` stop, main `webui.db` (`876,544 B`) held `0` raw UTF-8 marker hits while **`webui.db-wal` (`127,752 B`) held `10` target and `4` retained raw hits** (`0` neg). Combined `mode=ro` read (DB+WAL) returned `auth=3`, `file=2`, `user=3`, with markers only in `file.data` (`1` each). `webui.db` alone was not opened `immutable=1`, so non-marker rows (`user`, `auth`, etc.) were not independently proven absent from the main file; any scan skipping `-wal` or using `immutable=1` risks missing live marker data.
  - **`vector_db/chroma.sqlite3` vs HNSW segments:** `chroma.sqlite3` (`212,992 B`, rollback; raw hits `5` target, `4` retained, `0` neg) holds 2 collections (`384`-dim `cosine`, `l2_norm=1.0`, pairwise cosine `0.2557`) across 3 distinct logical SQLite storages (`embedding_metadata.string_value`, FTS5 `embedding_fulltext_search_content.c0` — also exposed via the `embedding_fulltext_search` virtual view, not a second physical copy — and `embeddings_queue.metadata`, `1` each), plus **both raw `FLOAT32` vectors (`1,536 B` each) in `embeddings_queue.vector`**. For this **one-vector-per-collection** configuration, both HNSW `data_level0.bin` files (`167,600 B`) stayed all zeros with `0` marker hits (multi-vector flush threshold untested).
  - `cache/`: `83` files (`277,045,771 B`), `30` symlinks — matching P02 counts, sizes, timestamps, and symlink targets with `0` raw marker hits via streaming read. Full SHA-256 equality of model weight files was **not** checked (unchanged file/byte counts do not prove unchanged contents).
  - Negative control: `0` hits across inspected volume files, database tables, container logs (`100` lines), `live/` + `quiesced/` evidence, and `seed` metadata/journal files (`seed-summary.json`, `mappings.json`, `seed-state.jsonl`). Note `seed/inputs/*.txt` intentionally contain the target and retained plaintext documents (`0` negative-control hits), and `credentials.json` holds synthetic auth creds only.
- **Ollama probe cause:** verified in installed v0.13.5 source (`open_webui/config.py:241-281`) — `_resolve_ollama_base_url()` unconditionally runs TCP reachability probes to `host.docker.internal:11434` and `:12434` at import time when `OLLAMA_BASE_URL` is unset/default, without checking `ENABLE_OLLAMA_API`. No HTTP request or data payload is sent.
- **Tokenization:** `41`-char markers split into `25`–`28` tokens (`all-MiniLM-L6-v2`) and `21`–`26` tokens (`tiktoken` `cl100k_base`) — never one token.
- **Not claimed / conditional readiness:** no deletion result, no complete network isolation (bridge egress unmeasured), no `/tmp/open-webui-*` or `/tmp/perf-1.map` inspection, no knowledge-collection coverage, and no final team-approved pin (`pin.yaml` absent). `openwebui_seed.py` was hardened post-run (`ML1-016`, `ML1-017`, offline-tested only — not yet executed live; original run hashes stay in `run.yaml`). P05B deletion readiness remains conditional on a reusable tested read-only scanner, matched restart-control/deletion branches from a preserved baseline, and source verification of `DELETE /api/v1/files/{id}` (`routers/files.py:1058+`). Container left stopped with populated volume preserved.

Seeding command (requires running, empty, identity-verified instance and a fresh registry created outside `w2-example`):

```sh
python3.11 ml/apps-audit/deployments/openwebui_seed.py \
  --registry shared/ml1/canaries/<name>.json \
  --private-dir shared/ml1/open-webui/<run-id>-seed \
  --run-id <run-id>
```

## Disposable `gtr-t5-base` embedding integration (`P08b`, live functional check passed)

Separate from `compose.yaml` and all pilot volumes/projects (`ml1-open-webui`, `p05f`, ports `8310–8317`), [`compose.embeddings-integration.yaml`](compose.embeddings-integration.yaml) configures an isolated disposable instance (`ml1-owui-embed-int-01`, port `8318`, fresh `768`-dim named volume, `RAG_EMBEDDING_ENGINE=openai`, `RAG_OPENAI_API_BASE_URL=http://host.docker.internal:8340/v1`, `RAG_EMBEDDING_MODEL=sentence-transformers/gtr-t5-base`, `RAG_EMBEDDING_BATCH_SIZE=8`, `ENABLE_PERSISTENT_CONFIG=false`, `OFFLINE_MODE=true`, bearer auth required) paired with [`integration_embeddings_check.py`](integration_embeddings_check.py) (v4, `schema_version: 4`, strict `GET`/`POST` only; fresh synthetic astronomy/bakery texts; refuses pilot names/ports; requires `--freshness-report` from `--check-absent-only` validated against schema, all `4` unique zero-count absence checks, timezone-aware UTC timestamps, `checked_utc <= volume.CreatedAt <= run_time + 5s`, and `max_freshness_lead_s=1800`; checks live healthy container identity, exact loopback port, exclusive volume ownership, endpoint `/ready`, unique `request_id` across complete `\n`-terminated byte-offset windows, strict retrieval/config validation, and distinct `failed` exit `1` vs `incomplete` exit `3` outcome aggregation).

- **Live functional result (`2027-01-02`, [`open-webui-gtr-t5-base-int-001`](../../../../experiments/ml1/open-webui-gtr-t5-base-int-001/run.yaml), `ML1-056`, post-run v4 hardening `ML1-057`):** **passed (`exit 0`, `0 DELETE`; executed with v3 `45c953c2...0e5d` and retrospectively validated against v4 rules without re-running Docker)**. On Docker Desktop for Mac (`29.3.1`, `aarch64`), `http://host.docker.internal:8340/v1` reached the host endpoint bound strictly to `127.0.0.1:8340` with bearer auth. Both documents ingested, processed, and retrieved with matching content/hashes (`4` unique `request_id`s, all `batch_size=1` → `multi_input_batching_observed=false`). After clean stop (`Exited 0`), read-only `store_probe.py` confirmed `completeness=complete`, `snapshot=quiesced`, and **`2` Chroma collections both `dimension=768`** (`embeddings=1` each). Container stopped with volume preserved; `11` pilot containers and `2` unrelated local non-ML1 containers untouched.
- **Limits:** temporal byte-offset linkage only (no correlation headers), `batch_size=1` only, `upstream_revision_verified=false`, single M4 host, and `1` Python `FutureWarning` on raw stderr naming local `backends.py` path (raw logs private; `0` `PrivacyLogger` leaks). Functional compatibility only — NOT retrieval quality, deletion effectiveness, or Dify/RAGFlow/Java 1 compatibility. `17` stdlib unit tests in [`test_integration_embeddings_check.py`](../test_integration_embeddings_check.py) run in CI under `ml/apps-audit/deployments`.
