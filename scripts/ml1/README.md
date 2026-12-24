# ML 1 scripts

[ML 1 · Nehal](../../docs/ml1/README.md)

## Environment preflight

`doctor.py` checks whether this machine is ready for ML 1 Docker work. It is read-only: it installs, starts, pulls and edits nothing. It needs only Python's standard library.

| Check | Fails when |
| --- | --- |
| platform | the interpreter runs translated, e.g. x86_64 Python under Rosetta on an Apple-silicon Mac. Also reports installed RAM, with no minimum applied |
| python | `python3.11` is missing, reports another version or the wrong architecture |
| docker_cli | the `docker` command is missing (an unreadable context or version only warns) |
| docker_daemon | the CLI exists but the daemon does not answer, or answers with output that cannot be trusted; skipped if the CLI is missing. Reports the memory available to containers: on a Mac that is the Docker Desktop VM, not the Mac's RAM |
| docker_compose | the `docker compose` plugin is missing; skipped if the CLI is missing |
| disk | free space on the repository volume is below `--min-free-gib` (default 20, a proposal to revisit after measuring real images) |
| ports | a port could not be tested. This is an exploratory scan of `--ports` (default 8300-8399): a busy port only warns, because per-app ports are not agreed yet |
| required_ports | only with `--require-ports`: any listed port is busy or could not be tested. Use it for the ports a deployment will publish |
| git | Git is missing, the path is not a working tree or Git output is unrecognized; uncommitted changes only warn |

Run from the repository root:

```sh
python3.11 scripts/ml1/doctor.py                          # text report
python3.11 scripts/ml1/doctor.py --json                   # JSON report
python3.11 scripts/ml1/doctor.py --require-ports 8310     # 8310 must be free
mkdir -p shared/ml1/preflight                             # ignored by Git
python3.11 scripts/ml1/doctor.py --output "shared/ml1/preflight/$(date -u +%Y%m%dT%H%M%SZ)-doctor.json"
```

| Exit status | Meaning |
| --- | --- |
| 0 | every check passed or only warned |
| 1 | a check failed or was skipped, so the machine is not ready |
| 2 | invalid usage (including non-finite numbers such as `nan` or `inf`), or the `--output` file already exists or its folder cannot be checked |
| 3 | the checks ran but the report could not be saved; no partial file is left |

`--timeout` accepts more than 0 and up to 3600 seconds per command. `--output` never replaces an existing file, even when two runs save to the same name at once: the report is written to a temporary file and then linked into place, so exactly one run saves it. The folder must be on a filesystem that supports hard links, such as the Mac's internal disk.

Known limits: the disk check measures the repository's volume, not the Docker Desktop disk-image limit. The port check cannot see listeners inside other network namespaces. RAM is the installed total, not free memory.

Reports never copy command output. Errors become fixed codes such as `daemon_unavailable` with `error_kind: socket_missing`. Versions and names are kept only if they match a strict pattern. The home folder appears as `~`, and `DOCKER_HOST` is recorded only as set or not set. The hostname and Docker IDs are not collected. To see a full error message, run the failing command yourself, e.g. `docker info`.

Tests use fixtures for the machine, plus a few real local processes, threads, temporary folders and loopback sockets. They need no Docker or network:

```sh
python3.11 -m unittest discover -s scripts/ml1 -v
```

Observed on the development Mac: [research log ML1-001 to ML1-003](../../docs/ml1/research-log.md). On 2026-12-23 every check passed except disk, so the result was `blocked`.

## App seeding (planned)

Add reusable commands for app seeding here. Read a pinned app configuration and a seed. Create synthetic users and print the registry path. Repeating the seed should reproduce the same markers.

The canary registry that seeding will read already exists; see [the canaries guide](../../ml/apps-audit/canaries/README.md). Seeding should take markers only from `load_plantable`, so negative controls are never uploaded.

Include prerequisites, an invocation and expected output with the first script. Record run-specific results in [experiments](../../experiments/ml1/).
