# ML 1 research log

[ML 1 · Nehal](README.md)

One entry per real attempt or research-relevant decision, including failed ones. Append only: never edit a past entry's result. To correct one, add a new entry and fill the old entry's `Superseded by`. Fields match the team Research Log in Notion. Entry ids ML1-001 to ML1-006 were checked against this file only when they were written. On 2026-12-24, ML1-006 to ML1-010 were also checked against every local and remote branch and the Git history, and later ids are checked the same way. Notion ids are not checked here.

## ML1-001 · Environment preflight on the development Mac

| Field | Value |
| --- | --- |
| Entry id | ML1-001 |
| Owner | ML 1 Nehal |
| Date | 2026-12-23 |
| Week | 2 |
| Question or goal | Is the development Mac ready to run ML 1 app deployments in Docker? Tell a missing tool apart from a stopped daemon. Covers the macOS side of the week 1 "Docker and WSL2 setup" task. |
| Approach | Added the read-only [`scripts/ml1/doctor.py`](../../scripts/ml1/README.md) (Python standard library only, 51 unit tests). Ran `python3.11 scripts/ml1/doctor.py` on branch `ml1/foundation` at `7ec54f7` with the doctor not yet committed. Two further real runs checked the failure paths: `DOCKER_HOST` pointed at a missing socket, and `PATH` without Docker or Python 3.11. |
| Data and seeds | None. No app, image, dataset or model was used. |
| Result | macOS 27.0 on arm64 (Apple M4, native, not translated). Python 3.11.15 arm64. Docker CLI 29.3.1, context `desktop-linux`. Docker Desktop daemon 29.3.1, Linux VM aarch64, 10 CPUs, 7.7 GiB. Compose 5.1.0. Ports 8300–8399 all free on 127.0.0.1. Disk 5.0 GiB free of 228.3 GiB. That fails the proposed 20 GiB reserve, so the overall result is **blocked**. Earlier the same day the daemon socket was absent, so Docker Desktop must be running before any deployment. The failure runs reported `daemon_unavailable`, then `command_missing` with dependent checks `skipped`, as designed. WSL2 does not apply on macOS. The JSON report is kept locally under `shared/ml1/preflight/` and is not committed. |
| Assessment | Partly |
| Decision | Keep |
| Paper use | None |
| Superseded by | |

## ML1-002 · Preflight corrections after code review

| Field | Value |
| --- | --- |
| Entry id | ML1-002 |
| Owner | ML 1 Nehal |
| Date | 2026-12-23 |
| Week | 2 |
| Question or goal | Fix the doctor problems found by an independent review of ML1-001. Credentials in command errors could reach a report. Non-finite numbers were accepted. Saving a report had a check-then-replace race. Busy ports could not block readiness. |
| Approach | Reports now hold only fixed codes and pattern-checked values, never command output. Numbers must be finite, and `--timeout` is capped at 3600 s. Reports are saved through a temporary file and a hard link, which never replaces an existing file. Added `--require-ports`, whose busy ports fail. Reports installed RAM next to Docker's memory. 90 unit tests pass on Python 3.11.15, 39 of them new. Also checked by putting 18 bugs (17 from the review, 1 found while reading the diff) back into scratch copies, and by real-process runs: synthetic credentials in `DOCKER_HOST`, `nan`/`inf` arguments, 8 processes saving one file at once, a read-only folder, and a real listener on a required port. Then reran the preflight on the Mac with branch `ml1/foundation` at `7ec54f7`, the doctor still uncommitted. |
| Data and seeds | None. Synthetic credential strings only; no app, image, dataset or model. |
| Result | All 18 reintroduced bugs were caught by the tests. Reading the diff also found that an `--output` path inside a folder the user may not enter crashed with a traceback; it now exits 2. No synthetic secret appeared in any output. Non-finite or out-of-range numbers exit 2. Exactly 1 of 8 racing processes saved, the other 7 exited 2, and no temporary file was left. Saving into a read-only folder exits 3 and leaves no file. A busy port warns in the exploratory scan and fails when required. Mac rerun: unchanged from ML1-001 apart from new fields: 16.0 GiB installed RAM, 7.7 GiB for containers in the Docker Desktop VM, disk 5.0 then 5.8 GiB free across two reruns, overall **blocked**. The ML1-001 report was kept unchanged; the new report is local only, under `shared/ml1/preflight/`. |
| Assessment | Partly |
| Decision | Keep |
| Paper use | None |
| Superseded by | |

## ML1-003 · Final preflight corrections and P01 acceptance

| Field | Value |
| --- | --- |
| Entry id | ML1-003 |
| Owner | ML 1 Nehal |
| Date | 2026-12-23 |
| Week | 2 |
| Question or goal | Close the last two review items on the doctor. A Docker memory value of about 2e317 bytes or more crashed it with OverflowError. A synthetic test token was shaped like a real GitHub token. |
| Approach | Memory above 2^63 − 1 bytes (the largest value Docker can report) now counts as unreadable. Integers longer than 19 digits are not converted. Docker output nested too deeply to parse is caught. The test token is now `ML1_TEST_TOKEN_DO_NOT_LOG`. Added 7 tests. Reintroduced 9 bugs in scratch copies. Ran the doctor again on the Mac, read-only, without saving a report. |
| Data and seeds | None. Synthetic values only. |
| Result | 97 unit tests pass on Python 3.11.15 with none skipped, also from the committed files. All 9 reintroduced bugs were caught. Running the 7 Docker fields with 16 odd values each (112 runs) always finished with exit 0 or 1 and valid JSON. Mac run: unchanged from ML1-002, blocked only by disk (5.8 GiB free against the proposed 20 GiB). Local commit `f4e598b` on `ml1/foundation`, not pushed. Nehal accepted P01 as complete. Deployment readiness stays blocked by storage and is tracked separately. |
| Assessment | Yes |
| Decision | Keep |
| Paper use | None |
| Superseded by | |

## ML1-004 · Canary generator v0 and registry JSON

| Field | Value |
| --- | --- |
| Entry id | ML1-004 |
| Owner | ML 1 Nehal |
| Date | 2026-12-23 |
| Week | 2 |
| Question or goal | Week 2 deliverables: generate unique synthetic canaries per user and document, and save them in a registry JSON before any upload. Started while deployment is blocked by storage. |
| Approach | Added [`generator.py` and `registry.py`](../../ml/apps-audit/canaries/README.md) (Python standard library only). Each canary has a synthetic user, document and canary ID (version 5 UUIDs) and a marker (`ml1canary` plus 32 hex digits from SHA-256), all derived from the seed. Kinds are target, retained and never-planted negative control. The registry is versioned JSON, written once to `shared/ml1/canaries/` (ignored by Git) under a folder lock. It is flushed to disk, published by hard link so it never replaces a file, and checked for collisions against every registry in the folder. `verify` checks a registry and regenerates it from its seed. Added 56 unit tests and reintroduced 20 bugs in scratch copies. |
| Data and seeds | Synthetic only. Example registry `w2-example`, seed 20261223, 1 target, 1 retained, 1 negative control. It is a fixture, not a measured run, kept locally and not committed. |
| Result | 56 unit tests pass on Python 3.11.15. All 20 reintroduced bugs were caught. The real command saved `w2-example` with `records_sha256` `22631a4d7fb4c32ed35cde4cd3c2808fbb23b4919ffd1692e352e8911c0dd578`, readable by its owner only and ignored by Git. `verify` reproduced it from the seed. Exit 2 refusals: a second registry from the same seed, overwriting `w2-example`, and saving into `docs/ml1/`. No app was contacted, so there is no pre-deletion hit yet. That needs the Open WebUI pilot. The format is internal, not Contract 6. |
| Assessment | Yes |
| Decision | Keep |
| Paper use | None |
| Superseded by | |

## ML1-005 · Canary registry corrections after code review

| Field | Value |
| --- | --- |
| Entry id | ML1-005 |
| Owner | ML 1 Nehal |
| Date | 2026-12-23 |
| Week | 2 |
| Question or goal | Fix two problems an independent review found in ML1-004. `load_plantable` checked only a registry's structure, so a file with the target and negative-control markers swapped (all hashes recomputed) would still give markers for upload. If flushing the folder failed after the registry was published, `create` said "not saved" although the complete file existed. |
| Approach | `plantable` now also regenerates the registry from its seed and refuses any difference. A folder flush failure after publication keeps the file and exits 4: "published, durability unconfirmed", with an instruction to run `verify` before retrying. Corrected the README claim that markers are always one search token; that depends on each tool's tokenizer. Added 3 tests and reintroduced the 3 fixed bugs in scratch copies. |
| Data and seeds | Synthetic only (seed 42 in tests). |
| Result | 59 canary tests and 97 doctor tests pass on Python 3.11.15. All 3 reintroduced bugs were caught. The layout check passes. |
| Assessment | Yes |
| Decision | Keep |
| Paper use | None |
| Superseded by | |

## ML1-006 · Canary design reasoning and limits (P03 methods record)

| Field | Value |
| --- | --- |
| Entry id | ML1-006 |
| Owner | ML 1 Nehal |
| Date | 2026-12-24 |
| Week | 2 |
| Question or goal | Record why the P03 canaries ([ML1-004](#ml1-004--canary-generator-v0-and-registry-json), [ML1-005](#ml1-005--canary-registry-corrections-after-code-review)) are built the way they are, so the method can be described and checked later. The canaries are the measuring instrument for RQ1 (after an app's native delete, in which stores does a planted canary persist?) and are reused for the native, Fides and bus arms. Written on 2026-12-24 from the design notes kept during P03 on 2026-12-23. It adds reasoning only: no new observation, and ML1-004 and ML1-005 stand as written. |
| Approach | Criteria, from the [canaries guide](../../ml/apps-audit/canaries/README.md) and the [ML guide](../../ml/README.md): the same IDs reproducible from a seed, collisions rejected, one registry reused by every tool so each recreates the same baseline, the registry saved before any upload and outside scanned folders, no real identifiers. **Derivation.** Three alternatives were rejected. Random UUID4 values cannot be regenerated from the seed. Python's `random.Random(seed)` does not guarantee the same output across Python versions. Deriving canaries per run gives each tool different canaries, which contradicts the guide. Selected: every value is derived from a versioned name (`ml1-canary-v0/seed=<seed>/<kind>/<i>/<part>`) through UUID5 and SHA-256. That is fully specified, identical on any machine and Python version, and canary `i` does not depend on how many are requested. **Storage.** An append-only JSONL log (an early schema draft) and SQLite were considered. Selected: one write-once JSON file per seeded set, published by hard link so it is never overwritten. Later facts, such as vendor document IDs, go to separate append-only records. **Controls.** A target is planted and then deleted. A retained canary is planted and kept; a miss means over-deletion. A negative control is never planted; any hit means the scan or environment is contaminated. Hypothesis: none. This is an instrument, not an experiment. |
| Data and seeds | Synthetic only, no dataset. Seeds 0 to 2^63 − 1 and 1 to 1000 canaries per kind. The only registry so far is the fixture `w2-example` (seed 20261223, one canary per kind) from ML1-004. |
| Result | No experiment was run. The 59 unit tests and 23 reintroduced bugs in ML1-004 and ML1-005 test the implementation, not RQ1. Trade-offs: a registry is a reusable set, not a run record, so run IDs, embedder, chunk token length, planted surfaces and vendor IDs are deferred to P05. Independent repeats need different seeds, because a second registry from the same seed is refused in the same folder. Anyone with the seed can regenerate its markers; this was judged acceptable for synthetic data, while registry files stay private. Limitations: whether a tool keeps a marker as one token depends on its tokenizer (corrected in ML1-005), to be checked per app in P05. On macOS, `fsync` does not force the drive's own write cache (no `F_FULLFSYNC`), so "saved before upload" is as strong as the operating system's flush; accepted for research fixtures. The code needs macOS or Linux and a filesystem with hard links, and otherwise refuses to save (exit 3). Open: a pre-deletion hit in each app (P05); the mapping to Contract 6 once it is agreed; whether canaries must link to dataset owners (owner-tagging scheme pending from ML 2); whether a real run's seed may be committed, since the seed reveals its markers. Reproduce: the commands in the canaries guide. |
| Assessment | Partly |
| Decision | Keep |
| Paper use | Methods |
| Superseded by | ML1-010 (retained-canary wording only) |

## ML1-007 · Fides 2.86.2 compatibility investigation

| Field | Value |
| --- | --- |
| Entry id | ML1-007 |
| Owner | ML 1 Nehal |
| Date | 2026-12-24 |
| Week | 2 |
| Question or goal | Week 2 task: can `ethyca-fides` 2.86.2 run in its own Python 3.13 or Docker environment on the development Mac, and can it connect to MySQL? Decide the simplest free setup before installing anything. Supports the Fides comparison arm (R12), whose study Java 1 owns. Written after the measured run in [ML1-008](#ml1-008--fides-2862-install-and-mysql-connection-test), from notes kept the same afternoon. |
| Approach | Read-only, documentation and metadata only. Sources: the PyPI JSON for the release; `uv pip compile --no-build` for Python 3.13 on macOS arm64, which lists packages without a usable wheel; the source file lists of those packages, read in memory and checked for C code; the Fides source at tag `2.86.2` via the GitHub API (MySQL connector, Dockerfile, Compose files); Docker Hub tag metadata. Nothing was installed, pulled or started. Two setups were compared. The official image `ethyca/fides:2.86.2` has an arm64 build (592 MB compressed), but a full stack with PostgreSQL, Redis and MySQL is about 950 MB compressed and needs Docker Desktop running. An isolated virtual environment built from the existing uv-managed Python 3.13.7 needs no Docker. Criteria: free, isolated from any shared environment, within the 5.6–6.2 GiB of free disk, and enough to test the connector. Selected: the virtual environment. Docker was rejected for now because of disk space, and because running the full server belongs to the Java 1 comparison. For a real connection, a temporary server from the existing Homebrew MySQL binary (no download) was preferred over Docker `mysql:8.4` (226 MB compressed). |
| Data and seeds | None. |
| Result | Predictions, documentation-based: 2.86.2 was the latest release (2026-06-01), Apache-2.0, requiring Python 3.13 or newer, with 114 mostly exact pins. 229 packages have wheels for this Mac. 7 are source-only: 2 need a C compiler (`pyahocorasick` 2.1.0, `bitarray-hardbyte` 2.3.8), 2 have optional C extensions (`sqlalchemy` 1.4.27, `pymongo` 4.7.3) and 3 are pure Python. Estimated about 168 MB to download and about 571 MB unpacked before builds. MySQL support: `ConnectionType.mysql` and `MySQLConnector`, which builds a `mysql+pymysql` URI. `pymysql` 1.1.1 is a hard dependency. SSL modes are `required`, `preferred` and `disabled`. The connection test runs `select 1`. The Fides server also needs PostgreSQL and Redis. Fides' own MySQL test Compose file forces an `amd64` MySQL image, which would be emulated on Apple silicon. Method lesson: uv's default macOS target first hid `scylla-driver`'s macOS 14 wheel; resolving against the local interpreter's tags fixed that. Assumptions handed to ML1-008: both compiler builds succeed with Apple clang, and the connector can be tested with an in-memory connection config. |
| Assessment | Yes |
| Decision | Keep |
| Paper use | Methods |
| Superseded by | |

## ML1-008 · Fides 2.86.2 install and MySQL connection test

| Field | Value |
| --- | --- |
| Entry id | ML1-008 |
| Owner | ML 1 Nehal |
| Date | 2026-12-24 |
| Week | 2 |
| Question or goal | Test the predictions in [ML1-007](#ml1-007--fides-2862-compatibility-investigation) by installing exactly 2.86.2 in an isolated environment, then running Fides' own MySQL connection test against a disposable local MySQL server. Hypotheses: the install works on macOS arm64 with Python 3.13 if the two compiler builds succeed, and `test_connection` succeeds against MySQL 9.6 with its default `caching_sha2_password` login. Supports the Fides comparison arm (R12). |
| Approach | Install: `uv venv` from uv-managed CPython 3.13.7 at `~/.venvs/ml1-fides-2.86.2`, outside the repository, then `uv pip install "ethyca-fides==2.86.2"` with a temporary download cache, under a disk guard that would stop it below 2.5 GiB free. Checks: `uv pip check`, `fides --version` with analytics opted out, imports, and that `get_connector` returns `MySQLConnector`. Connection: [`scripts/ml1/fides_mysql_check.py`](../../scripts/ml1/README.md#fides-compatibility-check) starts a temporary `mysqld` from `/opt/homebrew/bin/mysqld`. It has its own data folder, socket, PID file and option file, and listens only on 127.0.0.1:13306. Root gets a random password while networking is off, TCP is enabled afterwards, and a probe user gets `SELECT` on an empty database. The server's identity (data folder, socket, UUID, port, bind address, and the UUID again over TCP) is checked before Fides runs `test_connection()`. Cases: four `ssl_mode` settings (unset, `required`, `disabled`, empty) that should succeed, and two controls that must fail (wrong password, closed port). The script then stops only its own server and deletes only its own marked folder. Its 26 unit tests and 6 of 6 reintroduced bugs caught are implementation evidence, not research results. Run record: [`fides-mysql-001`](../../experiments/ml1/fides-mysql-001/run.yaml). |
| Data and seeds | No data. Synthetic users, an empty database, random passwords held in memory only. No canaries, app data, deletion or erasure. |
| Result | Install: 34.1 s, 237 packages. ML1-007 predicted 236; the extra one is `greenlet`, which the probe had left out along with SQLAlchemy's own requirements. All 7 source packages built, including both that need a compiler. `pymongo`'s C extension built. SQLAlchemy built only `cprocessors`; `cresultproxy` and `cimmutabledict` are missing, cause not established, so those parts fall back to pure Python. `uv pip check` passed. Size: 581 MB after install against about 571 MB predicted, and 630 MB after the first imports added bytecode. Free disk went from 6.12 to 5.35 GiB during install and was 5.17 GiB at the end. `fides --version` printed 2.86.2. Failure and correction: building a `ConnectionConfig` outside the server first raised `InvalidRequestError` ("failed to locate a name 'systemmanager'"). Root cause: SQLAlchemy needs every Fides model registered, and the Fides worker does this by importing `fides.api.db.base`, so the script imports it first. Connection: all six cases matched expectations, and an earlier identical run gave the same results. `test_connection` succeeded with `ssl_mode` unset, `required`, `disabled` and empty. The two controls raised `ConnectionException` ("Operational Error connecting to mysql db."). The probe user authenticated with `caching_sha2_password`. These cases show only that each setting is accepted and the connection test succeeds. Encryption enforcement was not evaluated, and no security property is claimed. Two per-case diagnostic fields outside this scope are left out of the public run output; see the run record. The existing MySQL server's PID was the same before and after, and no other server was contacted. Limitations: only the connector layer was tested, with no Fides server, application database, Redis, privacy request or erasure. The connection config was built in memory, not through the Fides API. One MySQL version (9.6.0) with its default TLS settings, and one machine. Fides writes its own warnings to stdout. Open: the full server path with PostgreSQL and Redis for the comparison; which MySQL version the audited apps use. |
| Assessment | Yes |
| Decision | Keep |
| Paper use | Methods |
| Superseded by | |

## ML1-009 · Fides check: review corrections and rerun (fides-mysql-002)

| Field | Value |
| --- | --- |
| Entry id | ML1-009 |
| Owner | ML 1 Nehal |
| Date | 2026-12-24 |
| Week | 2 |
| Question or goal | Fix three defects that an independent review of the P04 changes found in `fides_mysql_check.py`, then rerun the final script so the public run record matches the published code. Nehal reported that the review also ran the 182 tests and the layout check on Linux with Python 3.12.16, and both passed. The defects: (1) the handler for unexpected errors printed the raw exception text to standard error before the credential check; (2) a refused cleanup could still end with exit 0 and "passed"; (3) the port check connected to an existing listener before refusing the port. The scope stays connector compatibility ([ML1-008](#ml1-008--fides-2862-install-and-mysql-connection-test)). |
| Approach | (1) Errors are now fixed codes, or exception type names with the stage that failed, never messages. Fides' connector errors are recorded by type only. While Fides runs, its own log output, which includes local file paths, is discarded at the Python and the file-descriptor level, so standard output holds only the JSON summary. A final check withholds all output that contains a password, the temporary folder's path or the home folder's path (exit 5). (2) The summary has separate `connection` and `cleanup` sections. The temporary folder is removed only after the server is confirmed stopped (its process has exited and its socket accepts nothing) and the marker check passes. Filesystem errors are reported by error name. Any cleanup failure gives exit 4 and the result `cleanup_failed`. `--keep` still keeps a stopped server's folder. (3) Port checks only bind a fresh socket on 127.0.0.1 and on all addresses, and never connect. The closed-port control is checked the same way again just before Fides runs. Holding the control port bound but not listening was tried with local sockets and rejected: on macOS, connections to such a port time out instead of being refused, which would change the control. Summary schema version 2. Tests: 47 standard-library tests, 21 of them new. They check synthetic credentials and private paths on standard output, standard error and the saved JSON, and that a listener receives no connection from the port check. 18 of 18 reintroduced bugs were caught (14 new, 4 repeated from ML1-008). These are implementation evidence, not research results. Rerun: [`fides-mysql-002`](../../experiments/ml1/fides-mysql-002/run.yaml) with the final script (SHA-256 `0330afce…5efa`), the same safeguards and the same isolated environment as fides-mysql-001. Its package list was identical to that run's. |
| Data and seeds | No data. Synthetic users, an empty database, random passwords held in memory only. No canaries, app data, deletion or erasure. |
| Result | Exit 0 in 10.5 s. All six cases matched, as in fides-mysql-001: `test_connection()` succeeded with `ssl_mode` unset, `required`, `disabled` and empty, and the wrong-password and closed-port controls raised `ConnectionException`. The probe user authenticated with `caching_sha2_password`, and every identity check matched. The server was confirmed stopped, and its folder was removed. Standard output was the JSON alone, and standard error was empty. The existing MySQL server's PID and the number of PostgreSQL processes were unchanged. Limitations as in ML1-008: only the connector layer; one MySQL version (9.6.0) with its default TLS settings, on one machine; encryption enforcement was not evaluated, and no security property is claimed. Fides' warnings are no longer recorded. Open: the full Fides server with PostgreSQL and Redis for the comparison; the MySQL versions the audited apps use. |
| Assessment | Yes |
| Decision | Keep |
| Paper use | Methods |
| Superseded by | |

## ML1-010 · Correction: a missing retained canary is potential over-deletion

| Field | Value |
| --- | --- |
| Entry id | ML1-010 |
| Owner | ML 1 Nehal |
| Date | 2026-12-24 |
| Week | 2 |
| Question or goal | Correct the control reasoning in [ML1-006](#ml1-006--canary-design-reasoning-and-limits-p03-methods-record), which said that for a retained canary "a miss means over-deletion". Raised by the independent P04 review on 2026-12-24. |
| Approach | Wording correction only. No new observation. ML1-006 otherwise stands as written. |
| Data and seeds | None. |
| Result | Corrected statement: a retained canary that is missing after a deletion is potential over-deletion, which needs investigation before it is reported. A scanner failure, an indexing delay or failure, or a canary that was never stored can also explain a miss. Before calling it over-deletion, confirm that the canary was found before the deletion (the pre-delete hit planned for P05) and rule out scan and index problems. The [canaries guide](../../ml/apps-audit/canaries/README.md) now says the same. |
| Assessment | Yes |
| Decision | Keep |
| Paper use | Methods |
| Superseded by | |

## ML1-011 · Open WebUI candidate version and deployment design

| Field | Value |
| --- | --- |
| Entry id | ML1-011 |
| Owner | ML 1 Nehal |
| Date | 2026-12-24 |
| Week | 2 |
| Question or goal | Which Open WebUI version and configuration should ML 1 prepare for the first audited deployment (P02, R01), and where does that version keep user data? The team's records disagree: the Notion plan says v0.12.0, while Java 1's adapter and fixtures assume v0.13.5. The repository holds no agreed pin. |
| Approach | Read-only, before any deployment. Sources: the GitHub releases API for Open WebUI, Dify and RAGFlow; the ghcr.io registry (image index, `linux/arm64` manifest and image configuration for v0.12.0, v0.13.5, v0.13.5-slim and v0.14.3, read with an anonymous token, nothing pulled); the Open WebUI source at tag v0.13.5 (Dockerfile, `start.sh`, `env.py`, `config.py`, `main.py`, `models/config.py`, `routers/auths.py`, the Chroma client, requirements) and its v0.12.0 to v0.13.5 history; Hugging Face file metadata for the built-in models; Docker Hub tag metadata for Dify and RAGFlow. Compared v0.12.0, v0.13.5 and v0.14.3 on four criteria: consistency with Java 1's adapter, native arm64 image, an immutable digest, and store layout. |
| Data and seeds | None. No app, image, dataset or model was used. |
| Result | Documentation-based expectations, not runtime observations. All three versions exist; v0.13.5 was released on 2026-11-25. Its full image index is `sha256:e0dc5a8bf5c71cadf339d1e7b9408b357da75fb2854f82cad57a1609fadf2a22`, with a native linux/arm64 image (1.48 GB compressed); v0.12.0 and v0.14.3 also have arm64 images. v0.13.5 keeps everything under `/app/backend/data`: SQLite `webui.db`, embedded Chroma 1.5.9 in `vector_db/` (the same Chroma version in all three), uploaded files in `uploads/`, and built-in models in `cache/`. A migration between v0.12.0 and v0.13.5 stores chat messages in a `chat_message` table, so a deletion scan must cover more than the chat record. The slim image defaults to pgvector, so the full image is needed for Chroma. Startup contacts Hugging Face unless `OFFLINE_MODE` is on. The other apps also have newer releases than both records (Dify 1.21.0, RAGFlow v1.1.0). RAGFlow v0.27.2 has no arm64 image, and v1.0.0 is a rewrite with different stores; those pins stay open. |
| Assessment | Partly |
| Decision | Keep. v0.13.5 is the provisional candidate (Nehal, 2026-12-24), prepared as a proposed configuration in [the runbook](../../ml/apps-audit/deployments/open-webui/README.md); it is not yet a verified pin or a team decision. Next: one disposable deployment to observe the real stores, then `pin.yaml`. |
| Paper use | Methods |
| Superseded by | |

## ML1-012 · Correction: inventory completeness, snapshot state and published ports

| Field | Value |
| --- | --- |
| Entry id | ML1-012 |
| Owner | ML 1 Nehal |
| Date | 2026-12-24 |
| Week | 2 |
| Question or goal | Correct three defects in the Open WebUI deployment checks prepared with [ML1-011](#ml1-011--open-webui-candidate-version-and-deployment-design). An independent review on 2026-12-24 at baseline `977f1d0` reproduced all three. (1) The inventory called a snapshot quiesced whenever the app was not confirmed running, even after a Docker error, with more than one matching container, or with an unknown state. (2) An inventory with unreadable files or database errors still counted as successful, so a later deletion analysis could take an unreadable store for one where no data survived. (3) The identity check verified the expected port but ignored any other published port. |
| Approach | Offline, before any deployment. **Snapshot:** before and after the probe, the inventory asks Docker which containers mount the volume and in which state. Errors, ambiguity and unknown states are passed on as checks. Quiesced requires every writable user to be confirmed `exited` or `created`, with all activity flags false, at both moments, and with unchanged start and finish times. Running, paused and restarting count as live; anything else is unknown. **Completeness:** the probe and the checker derive `complete`, `partial` or `unavailable` from the inventory's own fields, and the checker recomputes rather than trusting the probe. A new `partial` status exits 4. Two silent gaps were also fixed: a file whose header could not be read was skipped, and an empty Chroma collection was reported as unknown (`null`) instead of 0. **Identity:** every host publication on every container port is checked, in the configuration and, while running, in the live bindings; publish-all and host or shared network modes fail. |
| Data and seeds | None. Synthetic Docker objects and synthetic SQLite files only. No app, image, dataset or model. |
| Result | Engineering: 120 offline tests pass in the deployments folder; all 35 defects reintroduced into scratch copies were caught, including the three reviewed behaviours. Methods: an inventory now states `observation.absence_claims.supported`. It is true only for a complete inventory of a quiesced snapshot. While it is false, anything the inventory does not show is recorded as not observed, never as absent. Quiesced is verified only as far as Docker's container list shows. The v0.13.5 source says `cache/` can hold tool outputs and user-generated HTML (`main.py:3258-3263`); `cache/` is listed as totals only, so it cannot support file-level deletion claims until it is itemized. Still no runtime observation. ML1-011 stands as written: its result did not depend on the corrected checks. |
| Assessment | Yes |
| Decision | Keep. Applies to every later inventory and deletion analysis: partial, unavailable or non-quiesced results are reported as not observed. |
| Paper use | Methods |
| Superseded by | |

## ML1-013 · Edge-case hardening of Open WebUI deployment checks

| Field | Value |
| --- | --- |
| Entry id | ML1-013 |
| Owner | ML 1 Nehal |
| Date | 2026-12-25 |
| Week | 2 |
| Question or goal | Close four minor edge cases found during the project takeover audit of `c53031d` before pushing it to `main`, without changing scope or touching runtime deployment. |
| Approach | Offline only. (1) `deploycheck.find_repo_root()` now also recognises a source export without `.git` via `CODEOWNERS`, `DOCUMENTATION.md` and `ml/apps-audit/`; `openwebui_check.run_evidence()` refuses to write (exit 2) when no project root can be established. (2) `deploycheck.verify_identity()` now requires `HostConfig.PublishAllPorts` to be explicitly `false`, requires known container state with a boolean `State.Running`, safely handles non-mapping `State` or `Health`, and checks live published ports whenever container state is live, unknown, or live bindings exist. (3) `openwebui_check.run_inventory()` preserves the 100-entry `completeness.issues` cap when adding `self_report_mismatch`, setting `issues_truncated` while keeping `issue_counts` accurate and status `partial` (exit 4). (4) Updated the Open WebUI `cache/` source line reference in the runbook from `main.py:3258-3263` to `main.py:3258-3267` (the full `serve_cache_file` docstring covering user-generated HTML). Historical entry ML1-012 is preserved unchanged. Added focused regression tests in `test_deploycheck.py` and `test_openwebui_check.py`. |
| Data and seeds | None. Synthetic Docker objects and temporary directories only. No app, image, dataset or model. |
| Result | Engineering: 144 script tests, 59 canary tests and 122 deployment tests (325 total) passed with `-W error` on Python 3.11.15 and Python 3.13.7; layout check passed (73 work areas); offline `docker compose config --quiet` passed valid input (exit 0) and rejected empty secret and non-numeric port (exit 1) with no daemon contacted. An earlier run inside a restrictive macOS sandbox reported `PermissionError` (`EPERM`) instead of `FileNotFoundError` for two nonexistent-executable subprocess tests; normal local execution passed both without altering the tests or weakening error mapping. Limitations: no runtime observation yet; `cache/` remains summarized only (excluded from deletion claims); Docker's `--filter volume=` behaviour for stopped containers and real `State`/`Mounts` shapes remain unverified until the first disposable deployment. |
| Assessment | Yes |
| Decision | Keep. Ready for integration with `c53031d` via fast-forward to `main`. |
| Paper use | Methods |
| Superseded by | |

## ML1-014 · First disposable Open WebUI v0.13.5 runtime deployment and inventory

| Field | Value |
| --- | --- |
| Entry id | ML1-014 |
| Owner | ML 1 Nehal |
| Date | 2026-12-27 |
| Week | 2 |
| Question or goal | Verify the provisional Open WebUI v0.13.5 full candidate deployment (P02, R01) on real Docker on Apple Silicon: actual image size, startup time, RAM, offline model loading, store inventory (live and quiesced), read-only helper safety, and Docker inspect assumptions. No users, uploads, canaries or deletion tests. |
| Approach | After freeing host disk to 17.68–17.94 GiB (general `doctor.py` 20 GiB precaution failed separately at 17.7 GiB; app-specific 15 GiB preflight passed), generated an ignored local `.env` (`chmod 600`, random secret never printed), verified `compose.yaml` offline and with Docker Desktop running (`29.3.1`, `linux/aarch64`, `io.containerd.snapshotter.v1`, 10 CPUs, 7.7 GiB VM RAM). Pulled `ghcr.io/open-webui/open-webui:v0.13.5@sha256:e0dc5a8bf5c71cadf339d1e7b9408b357da75fb2854f82cad57a1609fadf2a22`, started only `ml1-open-webui` with a fresh volume `ml1-open-webui_data`, ran `openwebui_check.py` (`health`, `version`, `identity`, `evidence` live), inspected logs/packages/Docker metadata, stopped only `ml1-open-webui`, ran `inventory`, quiesced `evidence`, `docker diff`, and a SHA-256 + mtime check across all 117 volume entries before and after the helper probe. Run record: [`open-webui-p02-001`](../../experiments/ml1/open-webui-p02-001/run.yaml). |
| Data and seeds | None. Empty fresh instance: 0 users, 0 chats, 0 uploads, 0 Chroma collections. No canaries, datasets or deletion. |
| Result | **Measured (macOS 27.0 arm64, commit `d613a37`):** Pull (`2026-12-27T07:33:49Z`–`07:36:26Z`) exit 0 in **156.24 s** (19 layers). Three distinct image/storage figures: compressed download **1.494 GB** (`docker image inspect .Size`: **1,484,165,769 B** / 1.48 GB compressed content size under `io.containerd.snapshotter.v1`); Docker-reported image storage **5.84 GB** (tag shown as `<none>` when pulled by digest), volume **278.1 MB** (`278,143,499` B, 87 regular files + 30 symlinks), and writable layer **59.23 MB**; actual VM/host allocation showed `Docker.raw` increasing **+5.75 GiB** (`4.10 -> 8.95 -> 9.80 -> 9.85 GiB`, exact `5.7501 GiB`) while host free disk fell **8.03 GiB** (`17.68 -> 10.87 -> 9.71 -> 9.66 GiB`, exact `8.0286 GiB` from KiB counts; `8.02 GiB` using rounded endpoints). The remaining **~2.28 GiB** (`2.2785 GiB`; `2.27 GiB` from rounded `8.02 - 5.75`) host difference is unexplained and is **not** attributed to Open WebUI. Image `Id`/digest matches `sha256:e0dc5a8bf5c7...2a22`, arch `arm64`, revision `926f826e...5975`. Startup `up -d --wait` reached healthy in **21.66 s**; idle RAM **710 MiB / 3 GiB** (`23.11%`). **Verified versions:** `chromadb 1.5.9`, `sentence-transformers 5.5.1`, `torch 2.9.1+cpu`, `faster-whisper 1.2.1`, `tiktoken 0.13.0`, `fastapi 0.136.3`, `uvicorn 0.54.0`, SQLite `3.46.1`, Python `3.12.16` in container; baked models (`all-MiniLM-L6-v2`, `bge-micro-v2`, `faster-whisper-base`, `tiktoken`) present under `/app/backend/data/cache`. Logs showed offline load of `all-MiniLM-L6-v2` with zero errors/downloads, Alembic migration through `5e7a2c9d4b13` (`chat_message`), `Offline mode enabled`, `WARNING: CORS_ALLOW_ORIGIN IS SET TO '*'`, and an Ollama reachability probe (`host.docker.internal` ports 11434 and 12434 unreachable) despite `ENABLE_OLLAMA_API=false` (cause not established). **Checks:** Live (`07:38:35Z`–`07:38:36Z`) `health`/`db health`/`readiness`/`version` (`0.13.5`)/`identity` (40/40) all passed; live `evidence` exit 0 (`overall: warn`, `completeness: complete`, `snapshot: live`, `absence_claims.supported: false`). After clean stop (`07:40:55Z`, `ExitCode 0`), `docker ps --all --no-trunc --filter volume=ml1-open-webui_data` **confirmed** listing the exited container; `State.Health.Status` switched to `"unhealthy"` (Docker stop behavior) while `NetworkSettings.Ports` became `{}` and stopped `identity` passed **39/39**. Quiesced (`07:40:56Z`–`07:40:57Z`) `inventory` exit 0 (`complete`, `quiesced`, `absence_claims.supported: true` within the inspected scope only, `not_itemized_areas: ["cache"]`); quiesced `evidence` exit 3 (health/version unreachable while stopped, expected). **Stores:** `webui.db` (876,544 B, WAL mode, `-shm` 32,768 B and `-wal` 0 B kept after stop, 55 tables, `alembic_version=1`, `config=0` — consistent with `ENABLE_PERSISTENT_CONFIG=false`, though an empty `config` table alone does not independently prove all effective settings — and all 54 data tables 0 rows); `vector_db/chroma.sqlite3` (188,416 B, rollback journal, 21 tables, 0 collections, 0 segment folders yet); `uploads/` (empty dir); `cache/` (83 files, 277.0 MB, 30 symlinks skipped). Helper read-only check: 117/117 entries identical (size, mtime_ns, SHA-256 of non-`cache/` files) before and after `inventory`. `docker diff` (4,035 lines): only non-`__pycache__`/`.pyc` added path was `/tmp/open-webui-flkzfkc4` (purpose not inspected); no `.webui_secret_key` outside volume. Unrelated containers/volumes unchanged. **Limitations:** Empty app only; this run does **not** establish successful deletion, complete network isolation, complete `cache/` coverage, absence of user data outside inspected stores, custom embedding endpoint integration, or a final team-approved pin. `absence_claims.supported` applies solely within the itemized scope of `ml1-open-webui_data` (excluding `cache/`, `/tmp`, logs, and non-Docker processes), and a complete inventory of an empty instance is not deletion evidence. **Open:** Final pin coordination with Java 1 (B11) and per-app port (B07); check populated `uploads/`/`vector_db/` segments, `/tmp/open-webui-*`, and Ollama probe behavior in later work. |
| Assessment | Yes |
| Decision | Keep. Candidate v0.13.5 full operates cleanly offline on arm64 with all deployment checks matching real Docker output; left stopped with volume preserved for review before pin confirmation and P05. |
| Paper use | Methods |
| Superseded by | |
