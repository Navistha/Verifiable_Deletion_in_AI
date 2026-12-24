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

## Fides compatibility check

`fides_mysql_check.py` checks that Fides 2.86.2 can connect to MySQL. It starts a throwaway MySQL server, then runs Fides' own connection test against it. Nothing is deleted or erased, and no app data is used.

**Prerequisites.**
- macOS or Linux, with [uv](https://docs.astral.sh/uv/) and a uv-managed CPython 3.13 (Fides 2.86.2 needs Python 3.13 or newer).
- An existing `mysqld` binary. The default is Homebrew's `/opt/homebrew/bin/mysqld` (tested with 9.6.0).
- A C compiler, because `pyahocorasick` and `bitarray-hardbyte` build from source. On the Mac this is Apple clang from the Xcode command line tools.
- About 1.5 GiB of free disk during the install: 581 MB for the environment, plus a download cache of about 761 MB that can be deleted afterwards.

**Install Fides in its own environment.** The environment lives outside the repository and is not shared with anything else. `--no-config` ignores any user-level uv settings, and `--no-python-downloads` stops uv from fetching another Python.

```sh
uv venv --no-config --no-python-downloads --python 3.13 ~/.venvs/ml1-fides-2.86.2
uv pip install --no-config --no-python-downloads --python ~/.venvs/ml1-fides-2.86.2/bin/python "ethyca-fides==2.86.2"
uv pip check --no-config --python ~/.venvs/ml1-fides-2.86.2/bin/python
FIDES__USER__ANALYTICS_OPT_OUT=true ~/.venvs/ml1-fides-2.86.2/bin/fides --version   # fides, version 2.86.2
```

On the development Mac, `--python` named uv's `~/.local/bin/python3.13` (CPython 3.13.7), and the install used `--cache-dir` with a temporary folder so the cache could be deleted afterwards.

`FIDES__USER__ANALYTICS_OPT_OUT=true` stops Fides from sending usage analytics. Set it for every Fides command.

**Run the check** from the repository root, with the Fides environment's Python:

```sh
mkdir -p shared/ml1/fides                                 # ignored by Git
FIDES__USER__ANALYTICS_OPT_OUT=true ~/.venvs/ml1-fides-2.86.2/bin/python \
  scripts/ml1/fides_mysql_check.py --output "shared/ml1/fides/$(date -u +%Y%m%dT%H%M%SZ)-mysql.json"
```

Options: `--mysqld` (binary path), `--port` (default 13306; the next port up must also be free because it is the closed-port control), `--timeout` (1–3600 s per server step, default 120), `--keep` (keep the stopped server's temporary folder, named `ml1-fides-mysql-*` in the system temporary folder, for debugging).

**What it does.**
1. Checks that the port and the next one are free by binding a fresh socket on 127.0.0.1 and on all addresses. It never connects, so an existing service receives nothing; a port in use is refused (exit 2).
2. Creates a private temporary folder (mode 700) holding the server's data folder, socket, PID file and option file.
3. The server reads only that option file (`--defaults-file`), never `~/.my.cnf` or other MySQL settings. The X Protocol and the binary log are off.
4. It starts the server with networking off and gives the administrator account a random password before TCP is enabled. It creates an empty database and a probe user with `SELECT` only.
5. It restarts the server listening on 127.0.0.1 only.
6. Before Fides runs, it checks that the server it reached is its own: data folder, socket, server UUID, port and bind address, then the UUID again over TCP.
7. It checks again, by binding only, that the closed-port control is still free. Then it runs `MySQLConnector.test_connection()` (`select 1`) with four `ssl_mode` settings (unset, `required`, `disabled` and empty), which should succeed, and two controls that must fail with `ConnectionException`: a wrong password and a closed port.
8. It stops only the server it started. It deletes the folder only after the server is confirmed stopped (its process has exited and its socket accepts nothing) and a random marker written inside the folder matches.

Passwords exist only in memory. Errors are reported as fixed codes, or as an exception type name and the stage that failed, never as messages. While Fides runs, its own log output is discarded, because it includes local file paths, so standard output holds only the JSON summary. If anything to be printed or saved contains a password, the temporary folder's path or your home folder's path, the script prints nothing and exits 5. The `mysqld` path is shown with `~` for the home folder.

**Summary.** `connection.result` is `passed`, `failed` or `not_tested`, with `connection.error` (`kind`, `stage`, then `code` and `details` or `type`) when something failed. `cleanup` reports `result` (`ok` or `failed`), `server_stopped`, `temporary_folder` (`removed`, `kept` or `not_removed`) and, on failure, `problem` and possibly `errno`, `stop_error` or `stop_check_error`. `tests` lists each case with `expected`, `observed` (a status or exception type name), `seconds` and `passed`. The top-level `result` combines both outcomes.

**Scope.** This is a compatibility check. The `ssl_mode` cases show only that each setting is accepted and the connection test succeeds. The check does not evaluate whether encryption is used or enforced, and it makes no security claim about Fides or the connection.

| Exit status | Meaning |
| --- | --- |
| 0 | the server was verified, all six cases matched expectations, and cleanup succeeded |
| 1 | the server was verified but at least one case did not match; cleanup succeeded |
| 2 | refused before starting anything: a port that is reserved, in use or out of range, a missing `mysqld`, an `--output` that exists, or a bad `--timeout` |
| 3 | not tested: the server could not be set up or verified, or an unexpected error occurred; cleanup succeeded |
| 4 | cleanup failed, whatever the connection result: the server was not confirmed stopped, or the folder failed its checks or could not be removed, so it was left in place. Look for a leftover `mysqld` or `ml1-fides-mysql-*` folder |
| 5 | output withheld because it contained a password or private path, or the `--output` file could not be written when nothing else had failed |

`--output` never replaces an existing file.

Tests use temporary folders, loopback sockets, stand-ins for the server and for Fides, and synthetic credentials. They need no MySQL, no Fides and no network:

```sh
python3.11 -m unittest scripts/ml1/test_fides_mysql_check.py -v
```

Observed on the development Mac on 2026-12-24: all six cases matched in both runs (exit 0). [`fides-mysql-002`](../../experiments/ml1/fides-mysql-002/run.yaml) used the current script; [`fides-mysql-001`](../../experiments/ml1/fides-mysql-001/run.yaml) used an earlier version. See [research log ML1-007 to ML1-009](../../docs/ml1/research-log.md). Limits: only the connector layer was tested, with no Fides server, PostgreSQL, Redis, privacy request or erasure. One MySQL version (9.6.0) with its default TLS settings, on one machine.

## Automated checks (CI)

[`ci-ml1.yml`](../../.github/workflows/ci-ml1.yml) runs on GitHub's standard Ubuntu runner (`ubuntu-24.04`), once with Python 3.11 and once with Python 3.13. It starts for pull requests and pushes to `main` that change ML 1's scripts, `ml/apps-audit`, `ml/early-ml`, ML 1's docs, experiments, registry or paper files, the layout script or the workflow itself. It can also be started by hand from the Actions tab. Each run does:

```sh
python -m unittest discover -s scripts/ml1 -v
python -m unittest discover -s ml/apps-audit/canaries -v
python -m unittest discover -s ml/apps-audit/deployments -v
python scripts/prepare-layout.py
```

Expected: the three test steps end with `OK`, and the layout step prints `Checked … work areas. All contain files.` A test step also fails when unittest reports `Ran 0 tests`, because Python 3.11 treats finding no tests as success. The number of tests is not fixed.

The workflow can only read the repository (`contents: read`), and the checkout does not keep the access token. It installs nothing beyond Python and starts no databases or containers. It downloads no data and runs no experiments. So it does not run the environment doctor, which checks the machine it runs on, or the Fides check. A new push to a pull request cancels that pull request's older run; runs on `main` are never cancelled. Actions are pinned to full commit SHAs. To update a pin, take the commit of an official `actions/` release and put its version in the trailing comment.

The deployment check tests use fake HTTP and Docker answers only.

To reproduce locally, run the four commands from the repository root with `python3.11`, and with `python3.13` if installed, in place of `python`.
