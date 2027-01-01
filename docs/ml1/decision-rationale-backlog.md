# ML 1 Retrospective Decision-Rationale Backlog (Pre-Pilot Milestones)

> **RETROSPECTIVE ANALYSIS — WRITTEN `2027-01-01` (public-safe, ML1-owned).**
> Every entry below documents what can be grounded from **existing verified repository records** (`ML1-001`–`ML1-046`, published commits `f4e598b`..`ebf4673`, [matched deletion protocol](open-webui-matched-deletion-protocol.md), and [native deletion study](open-webui-native-deletion-study.md)). **Nothing below claims that newly contrasted alternatives, criteria, or revisit triggers were considered contemporaneously when the original decision occurred.** Where an earlier rationale was not relayed or recorded (for example, the team lead's reason for declining a root-level Python lock), that gap is stated explicitly. Confidential post-deletion pilot counts are excluded pending disclosure review.

[ML 1 · Nehal](README.md) · [Research log](research-log.md) · [Month-01 draft](month-01-checkpoint-draft.md)

**Evidence labels:** `EXP` = experimentally measured observation or comparison · `SRC` = source-code-derived finding · `DOC` = primary-source documentation / registry metadata · `CON` = design constraint · `EST` = engineering estimate · `ASSUM` = assumption / unverified.

**Quick legend for milestone and blocker codes used in repository records:**
- `P00`–`P05D`: project setup, preflight (`P01`), Open WebUI deployment (`P02`), canary generator/registry (`P03`), Fides connector check (`P04b`), populated baseline (`P05A`), scanner v0 (`P05B`), baseline validation (`P05C`), matched-control design (`P05D`).
- `E01` / `E03`: ML 1 CI workflow and `ml/apps-audit` `uv` environment setup.
- `R3`: runtime control-branch execution cycle following baseline preservation (`F1`) and offline pipeline hardening (`F2`–`F7`).
- `P07a` / `P08b` / `P09` / `P16b` / `P17+` / `P26`: later milestones — Dify deploy, local `gtr-t5-base` embedding service, Chroma reader/API check, 36-run benchmark, multi-run survival plots, and full-stack Fides comparison (Java 1-led).
- Open team blockers: `B02` (shared Contracts 5/6), `B04` (shared RAGFlow host), `B06`/`B09` (ML 2/ML 3 interfaces and lawful Yelp access), `B07` (per-app port allocations inside ML 1's `8300–8399` block), `B11` (final application version pins), `B12` (multi-branch `survival.csv` schema).

**Summary:** `18` decisions reviewed (`10` P1 high-priority, `8` P2 medium-priority). Core rationale, trade-offs, revisit triggers, and research-paper mapping are grounded in public evidence for all `18`. External dependencies still open are listed at the end.

---

## P1 Decisions (10 High-Priority Areas)

### 1. Application & Version Selection (`P00`, `P02a`; final pins `B11` open)
- **Original problem:** The repository held no agreed version pins; older planning notes listed Open WebUI `v0.12.0` / Dify `1.18.0` / RAGFlow `v0.27.2`, while Java 1 adapters assumed `v0.13.5` / `1.20.0` / `v1.0.0`, and newer releases existed (`v0.14.3` / `1.21.0` / `v1.1.0`).
- **Options considered:** (a) older planning set; (b) Java 1-aligned set; (c) latest releases; (d) per-app selection starting with Open WebUI `v0.13.5` full (`ML1-011`).
- **Evaluation criteria:** adapter compatibility, native `linux/arm64` image availability, immutable digest pinning, store layout clarity.
- **Advantages / disadvantages:** (a) matches older plan, but registry metadata shows RAGFlow `v0.27.2` is `amd64`-only and `v0.12.0` lacks the `chat_message` migration (`5e7a2c9d4b13`); (b) aligns with Java 1, though RAGFlow `v1.0.0` is a Go rewrite with new stores; (c) newest releases, but breaks adapter assumptions; (d) unblocks Open WebUI without forcing premature Dify/RAGFlow guesses.
- **Selected & why:** **(d)** Open WebUI `v0.13.5` full as provisional candidate (`sha256:e0dc5a8bf5c7...2a22`, `ML1-011`, `ML1-014`). Rejected slim image (defaults to `pgvector`, not embedded Chroma).
- **Trade-offs accepted:** `v0.13.5` is provisional (no `pin.yaml` yet); behavior on `v0.13.5` may differ from `v0.14.3+`.
- **Evidence & uncertainty:** `DOC` (`ML1-011` registry/source checks) + `EXP` (`open-webui-p02-001`). **Open:** no `v0.12.0` vs `v0.13.5` deletion-path source diff; Dify `1.20.0` vs `1.21.0` and RAGFlow version choice unresolved; team pin and branding-license review (`B11`) pending.
- **Reconsideration triggers:** formal `B11` decision, adapter update, or reproducing divergent deletion behavior on a newer release.
- **Paper implications:** *Experimental Design*, *Threats to Validity*, *Limitations* (version pinning and generalizability).

### 2. Docker Isolation & Volume Strategy (`P02b`, `P05D`)
- **Original problem:** Run disposable AI app instances safely on a personal M4 Mac alongside unrelated local services without leaking secrets or corrupting baselines.
- **Options considered:** (a) named Docker volume vs bind mount; (b) app-specific Compose vs editing `infra/base.yml`; (c) `internal: true` network vs loopback-only published ports; (d) read-only `volume-nocopy` helper vs `docker exec`; (e) `external: true` volume overrides (`P05D`).
- **Evaluation criteria:** isolation from personal DBs and existing services, read-only baseline integrity, Compose ownership (`B01`, resolved), offline reproducibility, host resource cost.
- **Advantages / disadvantages:** bind mounts simplify inspection but complicate Linux UID/mode/`relatime` parity; `internal: true` blocks loopback HTTP tests from host; `docker exec` requires a live container and risks mutating stopped evidence; `external: true` adopts frozen clones cleanly without implicit recreation.
- **Selected & why:** named volumes + app-specific Compose (`ml/apps-audit/deployments/open-webui/`) + loopback `127.0.0.1` ports + read-only `volume-nocopy` helper + `external: true` clone overrides (`ML1-011`–`014`, [matched deletion protocol](open-webui-matched-deletion-protocol.md)).
- **Trade-offs accepted:** containerd snapshotter makes `Docker.raw` sizing harder to attribute (`~2.28 GiB` unexplained host-vs-`Docker.raw` gap in `open-webui-p02-001`); Ollama TCP probes to `host.docker.internal:11434/12434` still fire on startup (no HTTP payload, `open-webui-p05a-001`); read-only `/proc/mounts` showed `/dev/vda1 /data ext4 ro,relatime,discard 0 0` and `50` dir + `1` root `fs_info.atime_ns` shifted `+24.256 h`, which is consistent with Linux `relatime` >24 h updates though the exact VM kernel call path persisting `atime_ns` was not traced (`ML1-046`).
- **Evidence & uncertainty:** `DOC` (`ml1DockerVolumes`, `ml1ComposeVolumes`) + `EXP` (`P02`, `P05A`, `ML1-046`). **Open:** retrospective gap — `network_mode: none`/egress firewall and Colima/OrbStack/Podman were not benchmarked; unexplained `P02` host-vs-`Docker.raw` delta; exact VM kernel `ro,relatime` `atime_ns` path untraced.
- **Reconsideration triggers:** multi-host CI migration, packet-level egress isolation requirement, or Linux host adoption (`B04`).
- **Paper implications:** *Implementation*, *Threats to Validity*, *Limitations* (isolation vs `relatime` metadata drift).

### 3. Canary Generation & Control Design (`P03`)
- **Original problem:** Need unique, deterministic, non-PII planted probes that detect both residual retention and potential over-deletion or contamination across apps and tools.
- **Options considered:** (a) random `UUID4`; (b) `random.Random(seed)`; (c) per-run derivation; (d) versioned `UUID5` + `SHA-256` hex prefix (`ML1-006`).
- **Evaluation criteria:** cross-machine and cross-Python determinism, independence of item `i` from batch size, collision refusal, reuse across tools, synthetic-only privacy.
- **Advantages / disadvantages:** `UUID4` is not reproducible; `random.Random` is not guaranteed identical across Python versions; per-run breaks cross-tool matching; `UUID5` (RFC 9562 §5.5, SHA-1 name-based) + `SHA-256` prefix is fully specified and Python-version-independent, though revealing a seed exposes its markers.
- **Selected & why:** **(d)** `UUID5` + `ml1canary` + 32 hex SHA-256 chars, with three roles: `target`, `retained` (potential over-deletion check, `ML1-010`), and never-planted `negative_control` (`ML1-004`–`006`).
- **Trade-offs accepted:** *post-hoc `P05A` observation* — markers split into **`21`–`28` subword tokens** (`all-MiniLM-L6-v2`: `25–28`; `cl100k_base`: `21–26`), never `1` token (`ML1-005`, `ML1-015`). Single short plain-text placement does not cover chunk-boundary splits, PDF/DOCX, or natural-language perplexity (`ml1Carlini2019SecretSharer`).
- **Evidence & uncertainty:** `DOC` (`ml1RFC9562UUID`) + `EXP` (`P05A` tokenization) + `CON`. **Open:** `UUIDv8`/SHA-256 name-based mapping and multi-format or boundary-straddling canaries are not yet built.
- **Reconsideration triggers:** organizational SHA-1 prohibition (`RFC 9562 §5.5` directs custom SHA-256 name-based mappings to `UUIDv8`), tokenization-sensitive retrieval tests, or Contract 6 freeze (`B02`).
- **Paper implications:** *Proposed Methodology*, *Threats to Validity* (control taxonomy and subword splitting).

### 4. Canary Registry Design (`P03`)
- **Original problem:** Persist generated canaries durably *before* any upload while refusing duplicates, overwrites, and tampered registries.
- **Options considered:** (a) append-only JSONL log; (b) SQLite database; (c) write-once JSON published by hard link (`os.link`) under `fcntl` lock (`ML1-006`).
- **Evaluation criteria:** stdlib-only simplicity, atomic no-overwrite semantics, auditability, tamper detection via seed regeneration (`ML1-005`).
- **Advantages / disadvantages:** JSONL complicates collision checks; SQLite adds WAL/side-file state; write-once JSON + `os.link` + `fsync` is simple and immutable, though macOS `fsync` lacks `F_FULLFSYNC` and native Windows/FAT/exFAT fail closed.
- **Selected & why:** **(c)** write-once JSON outside scanned directories; `plantable()` re-verifies seed regeneration (`ML1-005`); vendor mappings stay in separate append-only files (`mappings.json`).
- **Trade-offs accepted:** publishing a seed reveals its markers (open policy decision: publish seed hash vs withhold seed); `fcntl` locking is single-host POSIX only.
- **Evidence & uncertainty:** `CON` + `EXP` (unit/concurrency tests, `59/59`, implementation evidence rather than a research experiment). **Open:** encryption-at-rest not evaluated; Contract 6 export schema pending (`B02`).
- **Reconsideration triggers:** multi-host concurrent seeding, Windows support requirement, or Contract 6 schema approval.
- **Paper implications:** *Implementation*, *Reproducibility* (seed confidentiality vs verification trade-off).

### 5. Physical vs. Logical Inspection (`P05`, `P05B`, `P05C`)
- **Original problem:** Decide what counts as evidence of survival or removal when HTTP responses and database queries can disagree with raw files.
- **Options considered:** (a) API-only `HTTP 200` check; (b) raw-byte grep only; (c) logical DB query only; (d) dual physical raw-byte + logical SQLite/Chroma inspection with separate units (`ML1-018`–`020`).
- **Evaluation criteria:** catch hidden residues without overstating document counts, and avoid false-clean results from partial scans.
- **Advantages / disadvantages:** (a) misses residual rows or bytes; (b) cannot distinguish WAL duplicates from distinct documents; (c) misses deleted or uncheckpointed raw bytes; (d) captures both while requiring stricter schema and unit separation.
- **Selected & why:** **(d)** with scanner schema v2 removing `unclassified_raw_minus_logical` (invalid subtraction across incommensurable units, `ML1-019`).
- **Trade-offs accepted:** higher scan complexity; exact UTF-8 scanning still misses compressed, encrypted, UTF-16, base64, or split traces.
- **Evidence & uncertainty:** `EXP` (`P05A`/`P05C`: `10` raw WAL hits vs `1` logical row; `5` raw Chroma hits vs `3` SQLite backing storages excluding the FTS5 virtual view) + `CON`. **Open:** formal false-negative threat model for encoded/compressed traces and multi-GB runtime scaling (`36` benchmark runs).
- **Reconsideration triggers:** discovering compressed/encoded stores in Dify/RAGFlow (Elasticsearch, MinIO) or multi-GB index timeouts.
- **Paper implications:** *Proposed Methodology*, *Threats to Validity*, *Limitations*.

### 6. SQLite Snapshot Handling (`P02b`, `P05A`, `P05B`)
- **Original problem:** Inspect live or stopped SQLite databases safely without mutating evidence or overlooking uncheckpointed WAL rows.
- **Options considered:** (a) `immutable=1` URI read on main `.db` alone; (b) SQLite Online Backup API or `VACUUM INTO` (*documentation-derived retrospective alternatives — neither benchmarked*); (c) copy full bundle (`db`, `-wal`, `-shm`, `-journal`) into a private `0700` temp dir and open `mode=ro` (`ML1-015`, `ML1-018`).
- **Evaluation criteria:** zero mutation of source evidence, capture committed WAL rows, preserve exact raw `-wal`/freelist bytes for physical scanning.
- **Advantages / disadvantages:**
  - **(a)** In `P05A`, `webui.db` alone was **not** opened with `immutable=1` (`open-webui-p05a-001/run.yaml`), so non-marker tables (`user`, `auth`) were not independently confirmed absent from the main file. However, raw-byte inspection observed `0` UTF-8 marker hits in main `webui.db` (`876,544 B`) versus `10` target / `4` retained raw hits in `webui.db-wal` (`127,752 B`) after a clean `ExitCode 0` stop, while `mode=ro` over the full bundle returned `auth=3`, `file=2`, `user=3` with `1` marker hit each in `file.data`. That observed marker distribution establishes the **risk** of ignoring `-wal` contents (or opening main `webui.db` alone with `immutable=1`).
  - **(b)** Neither API alters the **original** source database. Per SQLite documentation (`https://sqlite.org/backup.html`), the **Online Backup API** copies pages incrementally to a separate destination database (briefly read-locking the source per step and restarting if modified mid-copy), producing a consistent logical destination copy rather than preserving raw companion `-wal`/`-shm` files byte-for-byte. Per SQLite documentation (`https://sqlite.org/lang_vacuum.html`), **`VACUUM INTO`** writes a rebuilt, defragmented copy to a separate file (leaving the original unchanged while reclaiming free pages inside the *copy*), so the copy does not preserve the original raw `-wal`/freelist byte layout.
  - **(c)** Preserves exact raw bytes of every companion file alongside WAL-aware logical queries against the copy.
- **Selected & why:** **(c)** copying the full bundle with raw-vs-copy SHA-256 verification (`ml1SQLiteWAL`, `ml1SQLiteHowToCorrupt`).
- **Trade-offs accepted:** requires temporary copy space (~1 MB for the pilot); does not parse individual WAL frames or freelist pages yet.
- **Evidence & uncertainty:** `DOC` (`ml1SQLiteWAL`, `ml1SQLiteHowToCorrupt`, SQLite Backup/`VACUUM INTO` docs) + `EXP` (`P05A`/`P05C`; `C1`/`C2` `10 → 1` observed distribution shift with uninstrumented trigger). **Open:** internal checkpoint trigger between `T0` and `C1`/`C2` was not instrumented; WAL-frame/freelist parser absent.
- **Reconsideration triggers:** multi-GB SQLite databases exceeding temp disk, or need to attribute bytes to specific freelist or WAL frames.
- **Paper implications:** *Implementation*, *Threats to Validity*, *Limitations* (citing `ml1SQLiteWAL`, `ml1SQLiteHowToCorrupt`, `ml1SQLiteSecureDelete`).

### 7. Chroma Inspection Approach (`P05A`, `P05B`, `P05C`)
- **Original problem:** Inspect embedded Chroma `1.5.9` storage without pulling heavy `chromadb` dependencies into `ml/apps-audit/` (which stays stdlib-only).
- **Options considered:** (a) install `chromadb` inside `ml/apps-audit/.venv`; (b) stdlib SQLite reads of `chroma.sqlite3` (FTS5 `_content` counted once, `FLOAT32` queue check) + HNSW dir listing (`ML1-018`, `ML1-021`); (c) separate isolated `chromadb 1.5.9` API cross-check / `hnswlib` reader (`P09`, pending).
- **Evaluation criteria:** stdlib-only audit env, deterministic read-only inspection, avoiding FTS5 double-counting (`ml1SQLiteFTS5`).
- **Advantages / disadvantages:** (a) adds heavy dependencies and risks side effects on DB files; (b) zero dependencies and safe read-only access, but **cannot decode HNSW binary graphs or query live nearest neighbors**; (c) validates semantic/API view separately.
- **Selected & why:** **(b)** for scanner v0, with **(c)** explicitly deferred to `P09` (`hnsw_binary_decode: "pending"`, `chromadb_api_comparison: "pending_isolated_validation"`).
- **Trade-offs accepted:** an `all_zero` `data_level0.bin` (`167,600 B`, 1 vector/collection) never establishes vector absence; multi-vector flush behavior remains untested.
- **Evidence & uncertainty:** `DOC` (`ml1SQLiteFTS5`, `ml1ChromaDB`) + `EXP` (`P05A` disposable-copy client check; `P05C` SQLite inspection). **Open:** `P09` HNSW binary decoding and fresh isolated `chromadb 1.5.9` API cross-check are not yet executed.
- **Reconsideration triggers:** `P09` implementation, multi-vector flush producing non-zero HNSW graphs, or Chroma schema change across versions.
- **Paper implications:** *Implementation*, *Limitations*, *Future Work* (separating SQLite backing evidence from live HNSW/API queries).

### 8. Experimental Baseline Selection (`P05A`, `P05D`)
- **Original problem:** Choose the initial populated Open WebUI state and clone strategy for matched deletion testing within tight Mac disk limits (`~10.7 GiB` free at `P05D` planning).
- **Options considered:** (a) standalone file upload (`0` KB rows) vs knowledge-base-linked files; (b) Option A Lean (two `volume-nocopy` clones from one frozen archive) vs Option B (two independently re-seeded instances) vs low-storage fallback ([matched deletion protocol](open-webui-matched-deletion-protocol.md)).
- **Evaluation criteria:** byte-exact baseline parity, disk feasibility (`10.5 GiB` min / `11.5 GiB` pref), avoiding permission overrides (`USER_PERMISSIONS_WORKSPACE_KNOWLEDGE_ACCESS=false` default).
- **Advantages / disadvantages:** Option B introduces UUID and timestamp drift between branches; KB-linked files require changing default permissions; standalone + Option A Lean preserves exact `T0` parity within the Mac disk budget.
- **Selected & why:** standalone file + **Option A Lean** (`ML1-024`, `ML1-025`, `open-webui-p05a-001`).
- **Trade-offs accepted:** *Step E source finding (`926f826e`)* — standalone `DELETE /api/v1/files/{id}` (`routers/files.py:1087`) differs structurally from KB-linked deletion routes, so a standalone pilot **cannot generalize** to KB or chat workloads; a single seed (`n=1`) has zero population power.
- **Evidence & uncertainty:** `EXP` (`P05A`) + `SRC` (`926f826e`, [native deletion study](open-webui-native-deletion-study.md)) + `CON`. **Open:** KB-linked deletion and chat-message paths remain untested until the 36-run matrix (`P16b`).
- **Reconsideration triggers:** 36-run protocol design (`P16b`), approval of a larger shared host (`B04`), or default-permission changes.
- **Paper implications:** *Experimental Design*, *Threats to Validity*, *Future Work*.

### 9. Matched Control Design (`P05D`, `R3`)
- **Original problem:** Separate ordinary startup, authentication, WAL activity, and shutdown effects from native deletion effects without introducing a temporal-ordering contradiction.
- **Options considered:** (a) naive `T0` vs post-delete (no control); (b) run treatment first, replay its measured duration in control; (c) predeclared monotonic common deadline `t_deadline = t_act0 + W_obs` with control first (`0 DELETE`), `C2` (`v2`, `0.1 s` OS-wake-only scheduling tolerance), separate from the `1 ms` action deadline (`ML1-025`, `ML1-039`, `ML1-040`).
- **Evaluation criteria:** clear separation of non-deletion drift from deletion effects, valid control-before-treatment sequence, honest OS timer jitter handling, zero retroactive threshold relaxation.
- **Advantages / disadvantages:** (a) in `C1` and `C2` (`0 DELETE`), `webui_db` raw target counts shifted `10 → 1` with no deletion, demonstrating that naive before/after comparison risks confounding non-deletion storage-layer shifts with deletion effects; (b) breaks control-before-treatment ordering and adds reruns; (c) preserves temporal ordering and separates total window from post-response settling, though sequential host/VM cache remains shared.
- **Selected & why:** **(c)** (`C1` retained descriptive/excluded; `C2` published as matched candidate under `open-webui-r3-timing-freeze-002`).
- **Trade-offs accepted:** *retrospective note* — a sham/no-op write control (e.g., `404` `DELETE` or unrelated upload+delete) was not evaluated; the control clone is a separate clone rather than a direct pre-action scan of the treatment clone.
- **Evidence & uncertainty:** `EXP` (`fcal1`–`fcal5`, `n=150` sleep jitter, `C1`, `C2`) + `CON`. **Open:** internal trigger of the `T0 → C1/C2` SQLite shift was not instrumented; heavy-load jitter beyond `5.1 ms` is untested.
- **Reconsideration triggers:** multi-run counterbalanced replicates (`D -> C`), high-load CI hosts, or async cleanup apps exceeding `W_obs=40 s`.
- **Paper implications:** *Experimental Design*, *Results & Discussion* (`10 → 1` non-deletion shift), *Threats to Validity*.

### 10. Storage & Hardware Trade-Offs (`P01`, `P02a`, `P05D`)
- **Original problem:** Execute reproducible Docker audits on a single `16 GiB` M4 Mac (`228.3 GiB` SSD, `$0` budget) with free disk fluctuating between `3.2` and `~18 GiB`.
- **Options considered:** (a) local M4 with selective authorized cleanup + Option A Lean (`10.5/11.5 GiB` min/pref, `5.0 GiB` abort); (b) paid cloud VMs (*prohibited by `$0` rule*); (c) external USB/SSD archive (*retrospective — unassessed*); (d) free university/shared host for RAGFlow (`B04`, open).
- **Evaluation criteria:** `$0` budget, preserving personal DBs/projects, safe runtime headroom, native arm64 support.
- **Advantages / disadvantages:** (a) zero cost and immediate progress for Open WebUI, but blocks concurrent Dify + Open WebUI and excludes RAGFlow; (b) violates resource rule; (d) addresses RAGFlow once approved, not yet allocated.
- **Selected & why:** **(a)** for Open WebUI (selective authorized local cleanup brought free disk to `17.68–17.94 GiB` before the first pull in `ML1-014`; last published readings: `10.28 GiB` free / `12.6834 GiB` `Docker.raw` post-`C2` in `ML1-039`, and `13.35 GiB` free / `12.68 GiB` `Docker.raw` read-only in `ML1-040`), keeping **`B04` open** for RAGFlow.
- **Trade-offs accepted:** `doctor.py`'s generic `20 GiB` precaution remains unmet separately; `~2.28 GiB` `P02` host-vs-`Docker.raw` delta remains unexplained.
- **Evidence & uncertainty:** `EXP` (`df -k`, `Docker.raw` block measurements across `P02`–`R3`) + `EST`. **Open:** `B04` shared host allocation, external archive media feasibility, and Dify-alongside-Open-WebUI disk check (`P07a`).
- **Reconsideration triggers:** starting `P07a` (Dify), RAGFlow deployment, or hitting the `5.0 GiB` runtime floor.
- **Paper implications:** *Implementation*, *Limitations*, *Reproducibility*.

---

## P2 Decisions (8 Medium-Priority Areas)

### 11. Python Environment Strategy (`P01`, `E03`)
- **Problem / options:** Root shared lock vs one `.venv` per ML folder (`ml/apps-audit`, `ml/early-ml`); `uv` + `uv.lock` (`package=false`) vs unpinned pip / installable package (*retrospective note: `pip-tools`/`poetry`/`conda` not compared*).
- **Selected & criteria:** Per-folder `.venv` + `uv.lock` + `.python-version` `3.11` (`B01` resolved per team-lead environment decision; published at `977f1d0`, `ci-ml1` run `51586963010`), keeping Fides Python `3.13` separate.
- **Trade-off / uncertainty:** The team lead's rationale for rejecting a root-level lock was **not relayed** (gap preserved explicitly); Linux/Windows local `uv sync` portability is untested outside CI plain Python. **Trigger:** first external dependency in `ml/apps-audit` or `ml/early-ml` (`torch`). **Paper:** *Implementation*, *Reproducibility*.

### 12. Stdlib vs. External Dependencies (`P01`–`P05C`, `F1`–`F7`)
- **Problem / options:** Pure Python stdlib vs `pytest`/`jsonschema`/`pydantic`/`chromadb`/`PyYAML` inside `ml/apps-audit/`.
- **Selected & criteria:** Pure stdlib (`0` packages in `uv.lock`) for audit/scanner/preservation/pilot code; `PyYAML` isolated to `paper/figures/ml1/render.py` (`ML1-004`–`046`). Fast installs, minimal supply-chain risk, zero CI wheel friction.
- **Trade-off / uncertainty:** Hand-rolled JSON/manifest validators and YAML reading require extra defensive code (e.g., duplicate-key hooks, 64-hex checks). *Retrospective:* no explicit line-of-code threshold defined for switching to `jsonschema`/`pydantic`/`pytest`. **Trigger:** shared Contract 5/6 JSON Schema validation (`B02`) or `P09` `chromadb` API cross-check. **Paper:** *Implementation*, *Limitations*.

### 13. CI Strategy (`E01`)
- **Problem / options:** Manual local tests vs `.github/workflows/ci-ml1.yml` on `ubuntu-24.04` fixed, commit-SHA-pinned actions, Python `3.11`/`3.13`, `pipefail` + zero-test regex guard (`f3109c5`, `ci-ml1` run `51583831600`).
- **Selected & criteria:** Free GitHub-hosted `ubuntu-24.04`, SHA pins, no `pull_request_target`, direct-push post-check under the team's direct-to-`main` workflow with CI verification. *Retrospective:* `ubuntu-24.04-arm` (matching M4), Python `3.12` (matching container), and pre-push hooks were not compared.
- **Trade-off / uncertainty:** Runs *after* direct push to `main`; macOS-specific behaviors (`fcntl`, `mach_absolute_time()`) are not exercised on Linux CI. **Trigger:** repo becoming private/billed, adding a `3.12` matrix leg, or third-party deps. **Paper:** *Implementation*, *Reproducibility*.

### 14. Fides Environment Selection (`P04b`)
- **Problem / options:** Official Fides Docker stack (`~950 MB` compressed + Postgres/Redis/MySQL) vs isolated Python `3.13` venv (`~/.venvs/ml1-fides-2.86.2`, `630 MB`) + throwaway local Homebrew `mysqld 9.6.0` (`fides-mysql-001/002`, `ML1-007`–`009`).
- **Selected & criteria:** Isolated venv + throwaway `mysqld` — disk-safe and sufficient for connector check (Java 1 leads full-stack `P26` per team role split).
- **Trade-off / uncertainty:** Tests connector layer only (no server/Postgres/Redis/DSR/erasure); MySQL `9.6.0` vs `8.0`/`8.4` not compared; SQLAlchemy `cresultproxy`/`cimmutabledict` C extensions did not build (pure-Python fallback, cause unknown); two per-case TLS diagnostic fields outside scope were intentionally excluded from public run output with no further investigation (`ML1-008`, `ML1-009`). **Trigger:** `P26` full-stack comparison setup. **Paper:** *Implementation*, *Future Work* (`ml1EthycaFides`).

### 15. Raw-Byte vs. Structured Scanning (`P05B`)
- **Problem / options:** Metadata-referenced-only scans vs streaming `(max_len-1)`-overlap raw-byte scanner over all files (`O_NOFOLLOW`, mid-scan `fstat`, `ML1-018`–`020`).
- **Selected & criteria:** Bounded streaming stdlib scanner — catches orphaned files and cross-chunk markers safely (`0.20–0.33 s` in `P05C`). *Retrospective:* `ripgrep`, `yara`, Sleuth Kit, and `mmap` were not benchmarked.
- **Trade-off / uncertainty:** Throughput on multi-GB Elasticsearch/RAGFlow stores is unmeasured. **Trigger:** scan latency exceeding practical budgets during multi-app expansion. **Paper:** *Implementation*, *Scalability*, *Future Work*.

### 16. Qualification Policy (`P05B`, `P05C`)
- **Problem / options:** Hardcode baseline expectations into scanner v0 vs decouple generic scanner (`quiesced_snapshot_eligible`) from count-free `qualify_baseline.py` (`ML1-020`–`023`).
- **Selected & criteria:** Decoupled — the generic scanner must stay valid post-deletion when target data is legitimately absent (`36c2fb6`, `8b6a2ad`).
- **Trade-off / uncertainty:** Adds a separate qualification module; no formal governance rule yet specifying when `restricted_diagnostic_complete` (`cache/` excluded) suffices vs full-volume inspection for published tables (`B12`). **Trigger:** `B12` agreement or Dify/RAGFlow multi-store adapters. **Paper:** *Proposed Methodology*, *Experimental Design*.

### 17. Sequential vs. Concurrent Execution (`P02a`, `P05D`)
- **Problem / options:** Run apps and control/treatment branches concurrently vs strictly sequentially.
- **Selected & criteria:** Sequential — protects `16 GiB` RAM / `7.65 GiB` VM / tight disk and avoids CPU/IO interference (`EST` + measured `~0.7–1.07 GiB` RAM per container).
- **Trade-off / uncertainty:** Introduces sequential order/warm-cache confound across branches; concurrent memory/IO contention was never measured. **Trigger:** multi-run `P16b` protocol adopting counterbalancing (`C -> D` and `D -> C` pairs). **Paper:** *Experimental Design*, *Scalability*, *Threats to Validity*.

### 18. Research Figure & Evidence Generation (`paper/figures/ml1/`, `P05C`–`E`)
- **Problem / options:** Hand-coded deterministic Python SVG generator (`paper/figures/ml1/render.py`, reading CSV/YAML directly) vs `matplotlib`/`seaborn`/`TikZ`/`Mermaid` (*retrospective comparison*).
- **Selected & criteria:** Hand-coded SVG — zero heavy plotting stack, deterministic byte-for-byte diffs in Git, clean vector boxes/bars (`12/12` public repository figures reproducible).
- **Trade-off / uncertainty:** Requires an interpreter with `PyYAML` (works with host Homebrew `python3.11`, **not** `ml/apps-audit/.venv` which has zero packages); less convenient than `matplotlib` for `P17+` CI/error-bar/survival curves. **Trigger:** `P17+` statistical survival plots with confidence intervals. **Paper:** *Implementation*, *Reproducibility*.

---

## Remaining Open Items (Not Resolvable From Existing Records)

- `B11` final pins (`v0.12.0` vs `v0.13.5` deletion-path source diff; Dify/RAGFlow matrix) · `B04` shared RAGFlow host · `B02` Contracts 5/6 · `B06`/`B09` ML 2/ML 3 interfaces & Yelp access · `B07` per-app ports · `B12` `survival.csv` schema · unexplained `~2.28 GiB` `P02` host-vs-`Docker.raw` disk delta · `P09` HNSW decode & `chromadb 1.5.9` API cross-check · unrelayed team-lead rationale for rejecting a root-level Python lock.
