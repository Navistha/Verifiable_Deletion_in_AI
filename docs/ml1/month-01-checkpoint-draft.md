# ML 1 Month-01 Checkpoint Draft & Pilot 1 Write-Up (`P06b`, Public-Safe)

> **STATUS: ML1-OWNED DRAFT — PUBLIC-SAFE (PENDING TEAM CONSOLIDATION).**
> Prepared: `2027-01-01` (Week 3, ahead of Month-01 / W4 Gate `2027-01-04`–`2027-01-10`). Published repository base: `ebf4673197acddeffc289f7bd9cd32b5b2193ac8` (`ci-ml1` run `52943121706`, `542/542` tests OK on CPython `3.11.18` & `3.13.18`).
> **Ownership:** Prepared under `docs/ml1/` for Java 1 to consolidate into `docs/checkpoints/month-01/summary.md`. Java 1's shared summary file is **not** modified here.
> **Responsible-disclosure boundary:** Post-deletion product-specific store counts from the single `n=1` pilot treatment run are **withheld privately pending supervisor and disclosure review**. Nothing in this public draft claims a confirmed product defect, security vulnerability, semantic recoverability, physical disk-block erasure, or benchmark-level statistics.

[ML 1 · Nehal](README.md) · [Research log](research-log.md) · [Matched deletion protocol](open-webui-matched-deletion-protocol.md) · [Native deletion study](open-webui-native-deletion-study.md) · [Decision rationale backlog](decision-rationale-backlog.md) · [Early ML readiness](early-ml-readiness.md)

---

## 1. Proposed `ml1` Row for `docs/checkpoints/month-01/summary.md`

*(Copy this row verbatim into Java 1's `docs/checkpoints/month-01/summary.md` during team consolidation; the evidence link resolves from `docs/checkpoints/month-01/`. Leave gate color to the team.)*

```markdown
| ml1 | Published through `ebf4673` (`542/542` CI on Python `3.11.18`/`3.13.18`, `73` areas): preflight (`f4e598b`), CI and `uv` (`f3109c5`, `977f1d0`), canaries (`65d1afe`), Fides `2.86.2` MySQL check (`3353fc9`), empty Open WebUI `v0.13.5` (`3d60dc5`), baseline (`ff653b9`), scanner v0 (`36c2fb6`), paper infra (`074b0bc`), validation (`8b6a2ad`), protocol (`aa11bd2`), deletion study (`bc466a8`), preservation (`6c9fef3`), offline pipeline (`53714a3`), calibrations/controls (`af5cf85`–`9e72d91`), loader/cache rescan (`3eeaebe`, `f10d0c2`), and `atime_ns` guard (`ebf4673`). Single `n=1` pilot evaluated privately; results held pending disclosure review. [Pilot 1 write-up](../../ml1/month-01-checkpoint-draft.md); `hours.csv` pending. | Owner-tagging and Yelp access (ML 2, blocks early ML); `NegGrad+` interface due `2027-01-24` (ML 3); pins, ports, Contracts 5/6, RAGFlow host, survival schema; supervisor review; `13.35 GiB` free (`ML1-040`). | ML 1: check ML 2/ML 3 interfaces; start local `gtr-t5-base` endpoint when cleared. ML 2/ML 3: supply specs. Java 1/team: pins, ports, contracts, host, schema, W4 gate. |
```

---

## 2. Pilot 1 Write-Up (Public-Safe Methodology, Published Observations & Pilot Status)

### 2.1 Objectives and Research Questions

- **Project RQ1 (deletion completeness):** When an AI application executes its native deletion flow on a user's uploaded document, in which underlying stores does associated synthetic canary data remain detectable, and does deletion preserve unrelated retained data?
- **Pilot 1 objective:** Build, verify, and pilot the complete reproducible measurement instrument — deterministic synthetic canaries, isolated Docker deployment, baseline preservation, read-only multi-store scanner, matched non-deletion control, monotonic timing policy, and single-shot deletion harness — on one provisional candidate application (Open WebUI `v0.13.5`) before scaling to Dify, RAGFlow, and the 36-run benchmark.

### 2.2 Separation of Evidence Categories

| Category | What belongs here | Public evidence reference |
| --- | --- | --- |
| **Engineering validation** (offline / synthetic) | Unit & regression tests (`542/542` CI on Python `3.11.18` & `3.13.18`), mutation tests, preservation `roundtrip` CLI, `qualify_baseline.py`, offline simulated pipeline, single-read byte verification, cache inventory builder, durable single-attempt ledger | Commits `f4e598b`..`ebf4673`, `ci-ml1` run `52943121706` |
| **Published non-deletion baseline & control observations** | Empty deployment (`P02`), populated baseline (`P05A`), offline scanner validation (`P05C`), `n=6` historical + `n=5` fresh startup calibrations, `n=150` macOS sleep jitter benchmark, descriptive `C1` (`0 DELETE`), matched candidate `C2` (`0 DELETE`), retrospective `T0`/`C2` cache marker rescan | `ML1-014`–`ML1-046`, `open-webui-p02-001`..`open-webui-p05f-r3-control-002` |
| **Exploratory deletion pilot observation** (`n=1`, **NOT** benchmark) | Single matched Open WebUI `v0.13.5` deletion pilot executed & evaluated privately | **Held privately pending supervisor & disclosure review** (not published here) |
| **Benchmark research** (`36` primary runs) | `3` independent repeats × `4` native deletion paths × `3` apps, multi-seed & counterbalanced, run-level CIs | **Not started** (`0` of `36` benchmark runs executed) |

### 2.3 Work Completed (Weeks 1–3)

- **Environment & tooling:** `scripts/ml1/doctor.py` (`ML1-001`–`003`), GitHub Actions `ci-ml1.yml` (`f3109c5`), `ml/apps-audit` `uv.lock`/`.venv` (`977f1d0`), Fides `2.86.2` MySQL `9.6` connector check (`3353fc9`, `ML1-007`–`009`).
- **Canary instrument (`P03`):** Deterministic `UUID5` + `SHA-256` generator and write-once hard-link JSON registry (`target`, `retained`, never-planted `negative_control`; `65d1afe`, `ML1-004`–`006`).
- **Open WebUI candidate & populated baseline (`P02`, `P05A`):** Digest-pinned `v0.13.5` full arm64 image (`sha256:e0dc5a8bf5c7...2a22`, `source_revision: 926f826e`), offline baked `all-MiniLM-L6-v2` (384-dim), Chroma `1.5.9`, SQLite `3.46.1`; **2 ordinary synthetic users + 1 bootstrap admin** (`user=3`, `auth=3`), 2 standalone uploaded text files (`494 B`, `495 B`), `0` knowledge collections (`ML1-014`, `ML1-015`–`017`).
- **Scanner & qualification (`P05B`, `P05C`):** Stdlib-only read-only scanner v0 (`36c2fb6`, schema v2; WAL-aware `mode=ro` SQLite, bounded streaming raw-byte scan, FTS5 non-double-counting, path-privacy hashing) validated identically across `r1`/`r2`/`r3` (`8b6a2ad`, `ML1-018`–`023`).
- **Protocol, source study & runtime controls:** Matched sequential control-first protocol (`aa11bd2`), sanitized `v0.13.5` deletion-path study (`bc466a8`), PAX preservation utilities (`6c9fef3`), fail-closed offline pipeline (`53714a3`), `n=5` fresh clone calibration (`4f1040c`), `n=150` macOS monotonic sleep jitter study (`max 5.10 ms`, `135/150 > 1 ms`), frozen `v2` timing policy (`40.0/15.0/2.0/15.0 s`, `0.001 s` numeric / `0.1 s` OS-wake-only scheduling tolerance), `C1` (descriptive, timing-ineligible) and `C2` (`control_valid=true`, `timing_eligible=true`, `657d356`), single-read byte-verified loader & registry-pinned cache rescan (`3eeaebe`, `f10d0c2`), and directory-`atime_ns` baseline guard fix (`ebf4673`, `ML1-046`).

### 2.4 Experimental Design and Controls

- **Baseline & cloning (`Option A Lean`):** One frozen stopped baseline volume (`ml1-open-webui_data`, kept read-only) exported as a PAX tar archive (`278,927,360 B`, `4c60a548...7cf5`) with `ml1-fs-manifest` v2 checksums. Separate isolated `volume-nocopy` clones are restored for the no-deletion control branch and treatment branch, enforcing distinct root inodes and Compose `external: true` volume overrides.
- **Timing separation:** A monotonic clock anchors `t_act0` after auth + preflight `GET`. **Total observation window (`actual_W_s = t_stop_start - t_act0`)** is tracked separately from **post-response settling interval (`post_response_settle_s = t_stop_start - t_req_end`)**, preventing conflation with `DELETE` latency or Docker's `15 s` healthcheck interval.
- **Three-way control hierarchy:** (1) `target` canary (deleted only in treatment), (2) `retained` canary (must survive unchanged to flag potential over-deletion), and (3) never-uploaded `negative_control` (must stay `0` across all stores to rule out contamination).

### 2.5 Methodological Choices & Alternatives Considered (Summary)

*(Full rationale across 18 decisions: [decision-rationale-backlog.md](decision-rationale-backlog.md).)*

- **Sequential matched control (`Option A Lean`)** over naive before/after (`T0` vs post-delete), two re-seeded baselines (UUID/timestamp drift), or concurrent containers (RAM/disk/IO pressure on 16 GiB M4).
- **WAL-aware SQLite copy (`mode=ro` on full `db`/`-wal`/`-shm` bundle)** over opening main `webui.db` alone with `immutable=1` (`P05A` did not run `immutable=1`, but main `webui.db` held `0` raw hits while `-wal` held `10` target / `4` retained, establishing the risk of ignoring `-wal` contents) or documentation-derived alternatives SQLite Online Backup API (incremental page copy to a separate file, leaving original unchanged) and `VACUUM INTO` (rebuilt defragmented copy in a separate file, leaving original unchanged) — neither preserves original raw `-wal`/freelist bytes.
- **Dual raw-byte + logical inspection with strict unit separation** over API-only `HTTP 200` checks (blind to storage state) or subtracting raw minus logical counts (invalid across incommensurable units; removed in `P05B` v2).
- **Separate-clone `C2` (`v2`, `+0.651 ms`)** over retroactively relaxing `C1`'s `1 ms` tolerance (`+5.154 ms` kept excluded/descriptive) — preserves prospective timing criteria.
- **Single-shot non-retried mutation with durable `0700`/`0600` intent-before-send ledger** over auto-retrying `5xx`/timeouts (risks duplicate or confounded state changes).
- **Public disclosure hold & preserving the 12-column `survival.csv` (`B12`)** over premature posting of unconfirmed product-specific counts or placing separate-clone control counts into `before_count` (loses distinction between `T0`, separate-clone control, direct pre-action scan, and treatment).

### 2.6 Expected vs. Observed Public Baseline & Control Outcomes (No Deletion)

| Observation | Expected before run | Observed (`0 DELETE`) | Match? / Note |
| --- | --- | --- | --- |
| `P02` empty Open WebUI `v0.13.5` arm64 deploy | Offline boot, `chromadb 1.5.9`, empty DB | Healthy `21.66 s`, `710 MiB` RAM, `55` tables / `0` rows; unexplained `~2.28 GiB` host vs `Docker.raw` gap | Matched (plus Ollama TCP probe & disk gap noted) |
| `P05A` populated baseline (`2` ordinary + `1` admin) | Markers in `uploads/`, `webui.db`, Chroma | Main `webui.db` had **`0`** raw hits while **`webui.db-wal`** (`127,752 B`) held **`10` target / `4` retained**; HNSW `data_level0.bin` all-zero (1 vec/col); markers split into `21`–`28` tokens | **Unexpected key finding** — motivated WAL-aware scanning and separate raw-byte vs logical reporting |
| `P05C` offline scanner validation (`r1`/`r2`/`r3`) | Repeatable `0`-leak qualification | Exact match `r1 == r2 == r3`, `0.20–0.33 s`, `ownership_verified_populated_baseline` | Matched (`cache/` out of scope in Step C copy) |
| `fcal1`–`fcal5` fresh non-deletion calibration | Consistent startup & clean stop | `5/5` strictly eligible (`5.06–5.07 s` observed `start_period` HC); historical `R2` kept unpooled | Matched |
| `C1` (`v1`, descriptive) & `C2` (`v2`, candidate) | Target & retained preserved, `0` neg hits | Logical (`1`/`3`), `uploads/`, `cache/` (`83/83` SHA-256) unchanged; however, `webui_db` raw target shifted **`10 → 1` (`-90%`)** (`-wal` `127,752 → 4,152 B`, `0` hits; main `webui.db` `0 → 1` hit, SHA-256 `390ff9886ee2 → 73422091acaf`) and `chroma.sqlite3` hash shifted (`4f674e5dda3e → b0f64be08d02`) with **`0` deletions**. Specific internal checkpoint trigger was not instrumented. | **Key control finding** — naive before/after comparison without a matched control risks conflating a `90%` non-deletion raw-count drop with deletion effects |
| Multi-day baseline `ro` mount check (`ML1-046`) | Exact equality vs `m0` | `50` dir + `1` root `fs_info.atime_ns` shifted `+24.256 h` (`/dev/vda1 /data ext4 ro,relatime,discard 0 0`); all mandatory fields identical | **Unexpected operational finding** — resolved pre-outcome in `ebf4673` |
| **Exploratory deletion pilot (`n=1`)** | Prospective `H1`–`H5` (`ML1-027`) | Executed & evaluated privately | **Withheld pending supervisor & disclosure review** |

### 2.7 Measurement Limitations, Uncertainty & Environmental Constraints

- Raw UTF-8 substring scanning detects exact unencoded bytes only (misses compressed, UTF-16, encrypted, base64, or tokenized traces); raw byte occurrence counts **never** equal document counts.
- HNSW binary segment decoding and isolated `chromadb 1.5.9` Python API cross-check remain pending (`P09`); `all_zero` `data_level0.bin` is never interpreted as empty or absent.
- Single-host Mac (`Apple M4`, `16 GiB` RAM, macOS `27.0` arm64, Docker `29.3.1`; last published readings `10.28 GiB` free post-`C2` in `ML1-039`, `13.35 GiB` free read-only in `ML1-040`, `Docker.raw` `12.68 GiB`) constrains parallel apps and excludes RAGFlow (needs approved Linux/shared host).
- `C1` and `C2` (and sequential pilot runs) share one warm VM/host/seed — **not** statistically independent replicates. `0` of `36` benchmark runs have executed.
- Unexplained `P02` storage delta (`-8.03 GiB` host free vs `+5.75 GiB` `Docker.raw`, `~2.28 GiB` unexplained), exact VM kernel path persisting `atime_ns` across `ro,relatime`, and exact internal trigger of the `T0 → C1/C2` SQLite distribution shift remain unverified.
- Reproducibility: published code, tests, and `12` public SVGs regenerate deterministically (`ci-ml1` run `52943121706`, `render.py`, `prepare-layout.py`), while raw canary seeds, credentials, and private archives stay outside Git (`0700`/`0600`).

### 2.8 Pending Dependencies and Next Milestones

- **Disclosure & governance:** Supervisor review of the private `n=1` pilot package (`P05` remains **`In progress`**); multi-branch `survival.csv` schema decision (`B12`); final app pins (`B11`); per-app ports (`B07`); Contracts 5/6 (`B02`); shared RAGFlow host (`B04`, due W5).
- **Early ML dependencies ([early-ml-readiness.md](early-ml-readiness.md)):** missing ML 2/ML 3 interfaces (`B06`) and lawful Yelp access (`B09`) block `P04a` (Yelp split), `P06a` (frozen embeddings), and `P07b` (5-seed twin), and threaten **`P08a` (`NegGrad+`, hard W6 deadline `2027-01-24`)**.
- **Next independent milestones:** **`P08b`** (local `gtr-t5-base` OpenAI-compatible `/v1/embeddings` wrapper, zero blockers — not yet started) and conditional **`P09`** (read-only isolated Chroma `1.5.9` reader / API cross-check, pending authorization).
