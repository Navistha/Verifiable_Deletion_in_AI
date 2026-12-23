# ML 1 research log

[ML 1 · Nehal](README.md)

One entry per real attempt, including failed ones. Append only: never edit a past entry's result. To correct one, add a new entry and fill the old entry's `Superseded by`. Fields match the team Research Log in Notion. Entry ids were checked against this file only.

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
