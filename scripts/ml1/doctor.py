"""Read-only environment preflight for ML 1 work on macOS or Linux.

Checks the host platform and memory, Python 3.11, the Docker CLI, the Docker daemon,
Docker Compose, free disk space, ports and the Git working tree. It never installs, starts,
stops, pulls or edits anything. Side effects: a momentary bind on 127.0.0.1 to test each
port, and an optional new report file.

Reports never copy raw command output. Errors become fixed codes, and values such as
versions and names are kept only when they match a strict pattern. Credentials inside error
messages or DOCKER_HOST therefore cannot reach a report or the screen.

Exit status:
    0  every check passed or only warned
    1  a check failed or was skipped, so the machine is not ready
    2  invalid usage, or the --output file already exists or its folder cannot be checked
    3  the checks ran but the report file could not be saved

Usage from the repository root:
    python3.11 scripts/ml1/doctor.py [--json] [--output PATH] [--ports SPEC] [--require-ports SPEC]
"""
from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime
import errno
import json
import math
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

SCHEMA_VERSION = 2
REPO_ROOT = Path(__file__).resolve().parents[2]
# README.md and infra/.env.example reserve 8300-8399 for ml1. Per-app ports are not agreed
# yet, so this default scan only warns about busy ports. --require-ports names ports that
# must be free.
DEFAULT_PORTS = "8300-8399"
# Proposed reserve before pulling app images on the Mac. Revisit after measuring real images.
DEFAULT_MIN_FREE_GIB = 20.0
DEFAULT_TIMEOUT_S = 15.0
# subprocess raises OverflowError for huge timeouts; one hour per command is ample.
MAX_TIMEOUT_S = 3600.0
REQUIRED_PYTHON = "3.11"
MAX_MESSAGE_CHARS = 200
GIB = 2**30
# Docker reports sizes as signed 64-bit integers, so a larger byte count cannot be real.
INT64_MAX = 2**63 - 1

OK, WARN, FAIL, SKIPPED = "ok", "warn", "fail", "skipped"

PYTHON_PROBE = "import platform; print(platform.python_version(), platform.machine())"
# Ask the daemon for named fields only, so the hostname, IDs and labels are never captured.
DOCKER_INFO_FORMAT = (
    '{"server_version":{{json .ServerVersion}},"operating_system":{{json .OperatingSystem}},'
    '"os_type":{{json .OSType}},"architecture":{{json .Architecture}},"cpus":{{json .NCPU}},'
    '"memory_bytes":{{json .MemTotal}},"server_errors":{{json .ServerErrors}}}'
)

# Values may enter a report only if they fully match one of these patterns.
VERSION_RE = re.compile(r"v?[0-9]+(?:\.[0-9]+){1,3}(?:[-+][0-9A-Za-z.]{1,40})?")
PYTHON_VERSION_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+[0-9A-Za-z+]{0,10}")
ARCH_RE = re.compile(r"[a-z0-9_]{1,20}")
# The Docker CLI validates context names against this pattern.
CONTEXT_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.+-]{1,62}")
OS_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._()+-]{0,59}")
BRANCH_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/+-]{0,99}")
COMMIT_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

# Docker error text is reduced to one of these labels; the text itself is never reported.
# The first phrase in this list that occurs in the message decides the label.
DOCKER_ERROR_KINDS = (
    ("no such file or directory", "socket_missing"),
    ("permission denied", "permission_denied"),
    ("connection refused", "connection_refused"),
    ("deadline exceeded", "connect_timeout"),
    ("i/o timeout", "connect_timeout"),
    ("x509", "tls_error"),
    ("certificate", "tls_error"),
    ("is the docker daemon running", "daemon_not_running"),
    ("failed to connect", "cannot_connect"),
    ("cannot connect", "cannot_connect"),
)


@dataclasses.dataclass(frozen=True)
class CommandResult:
    """Outcome of one command. stdout and stderr are parsed or classified, never reported."""

    returncode: int | None  # None when the command could not run at all
    stdout: str
    stderr: str
    error: str | None = None  # "command_missing", "timeout" or "cannot_run"
    errno_name: str | None = None  # e.g. "EACCES" when the command could not start

    @property
    def succeeded(self) -> bool:
        return self.error is None and self.returncode == 0


def errno_name(exc: OSError) -> str:
    return errno.errorcode.get(exc.errno, "unknown") if exc.errno is not None else "unknown"


def run_command(argv: Sequence[str], timeout_s: float) -> CommandResult:
    """Run one command as an argv list (never through a shell) with a time limit."""
    try:
        completed = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except FileNotFoundError:
        return CommandResult(None, "", "", "command_missing")
    except subprocess.TimeoutExpired:
        return CommandResult(None, "", "", "timeout")
    except OSError as exc:
        return CommandResult(None, "", "", "cannot_run", errno_name(exc))
    return CommandResult(completed.returncode, completed.stdout, completed.stderr)


def port_is_free(port: int) -> bool:
    """Return True if this process could bind the port on loopback. Nothing listens or connects."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                return False
            raise
    return True


def _os_version() -> str:
    if platform.system() == "Darwin":
        return platform.mac_ver()[0]
    return platform.release()


def _physical_memory_bytes() -> int | None:
    """Installed RAM as reported by the C library; None where the platform does not say."""
    try:
        pages, page_size = os.sysconf("SC_PHYS_PAGES"), os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, ValueError, OSError):
        return None
    return pages * page_size if pages > 0 and page_size > 0 else None


@dataclasses.dataclass(frozen=True)
class Host:
    """Everything the checks read from the machine. Tests replace these with fixtures."""

    run: Callable[[Sequence[str], float], CommandResult] = run_command
    which: Callable[[str], str | None] = shutil.which
    disk_usage: Callable[[Path], Any] = shutil.disk_usage
    port_is_free: Callable[[int], bool] = port_is_free
    system: str = dataclasses.field(default_factory=platform.system)
    machine: str = dataclasses.field(default_factory=platform.machine)
    os_version: str = dataclasses.field(default_factory=_os_version)
    memory_bytes: int | None = dataclasses.field(default_factory=_physical_memory_bytes)
    home: str = dataclasses.field(default_factory=lambda: str(Path.home()))
    environ: Mapping[str, str] = dataclasses.field(default_factory=lambda: dict(os.environ))


@dataclasses.dataclass(frozen=True)
class DoctorConfig:
    repo: Path
    ports: tuple[int, ...]
    min_free_gib: float
    timeout_s: float
    required_ports: tuple[int, ...] = ()


@dataclasses.dataclass(frozen=True)
class Check:
    name: str
    status: str  # OK, WARN, FAIL or SKIPPED
    code: str  # short machine-readable reason
    summary: str  # one line for people, built from fixed text and validated values
    details: dict[str, Any] = dataclasses.field(default_factory=dict)


def sanitize(text: str, home: str) -> str:
    """Shorten a local path for display: first line, home folder as ~, capped length."""
    lines = text.strip().splitlines()
    line = lines[0] if lines else ""
    if home and home != "/":
        line = line.replace(home, "~")
    return line[:MAX_MESSAGE_CHARS]


def allowed(value: object, pattern: re.Pattern[str]) -> str | None:
    """Return the value only if it is a string that fully matches the pattern."""
    if isinstance(value, str) and pattern.fullmatch(value):
        return value
    return None


def whole_number(value: object, minimum: int, maximum: int | None = None) -> int | None:
    """Return a real integer (not a bool) from minimum to maximum inclusive, otherwise None."""
    if not isinstance(value, int) or isinstance(value, bool):
        return None
    if value < minimum or (maximum is not None and value > maximum):
        return None
    return value


def gib(value: int | None) -> float | None:
    return round(value / GIB, 1) if value is not None else None


def normalize_arch(machine: str) -> str:
    name = machine.lower()
    return {"aarch64": "arm64", "amd64": "x86_64"}.get(name, name)


def classify_docker_error(text: str) -> str:
    lowered = text.lower()
    for phrase, kind in DOCKER_ERROR_KINDS:
        if phrase in lowered:
            return kind
    return "unrecognized"


def command_failure(name: str, result: CommandResult, what: str) -> Check:
    """Describe why a command did not succeed without repeating anything it printed."""
    if result.error == "command_missing":
        return Check(name, FAIL, "command_missing", f"{what}: command not found")
    if result.error == "timeout":
        return Check(name, FAIL, "timeout", f"{what}: no answer before the time limit")
    if result.error is not None:
        return Check(
            name, FAIL, "cannot_run", f"{what}: could not start ({result.errno_name})",
            {"errno": result.errno_name},
        )
    return Check(
        name, FAIL, "nonzero_exit", f"{what}: exit {result.returncode}; run it directly to see why",
        {"returncode": result.returncode},
    )


def detect_native_arch(host: Host, timeout_s: float) -> str:
    """Hardware architecture. On a Mac this sees through Rosetta translation."""
    if host.system == "Darwin":
        result = host.run(["sysctl", "-n", "hw.optional.arm64"], timeout_s)
        if result.succeeded and result.stdout.strip() == "1":
            return "arm64"
    return normalize_arch(host.machine)


def check_platform(host: Host, native_arch: str) -> Check:
    process_arch = normalize_arch(host.machine)
    memory = whole_number(host.memory_bytes, 1, INT64_MAX)
    details: dict[str, Any] = {
        "system": host.system,
        "os_version": host.os_version,
        "native_arch": native_arch,
        "process_arch": process_arch,
        "translated": process_arch != native_arch,
        # Installed RAM of the machine itself. No minimum is applied.
        "host_memory_gib": gib(memory),
    }
    if host.system == "Darwin":
        details["wsl"] = "not_applicable"
    elif host.system == "Linux":
        details["wsl"] = "microsoft" in host.os_version.lower()
    else:
        return Check("platform", WARN, "untested_os", f"{host.system} is not a tested ML 1 platform", details)
    label = "macOS" if host.system == "Darwin" else "Linux"
    if process_arch != native_arch:
        return Check(
            "platform", FAIL, "wrong_architecture",
            f"this process runs as {process_arch} on {native_arch} hardware (translated); use a native interpreter",
            details,
        )
    memory_text = f"{details['host_memory_gib']} GiB RAM" if memory else "RAM unknown"
    return Check("platform", OK, "ok", f"{label} {host.os_version} {native_arch}, {memory_text}", details)


def check_python(host: Host, native_arch: str, timeout_s: float) -> Check:
    name = f"python{REQUIRED_PYTHON}"
    path = host.which(name)
    if path is None:
        return Check("python", FAIL, "command_missing", f"{name} not found on PATH")
    result = host.run([path, "-c", PYTHON_PROBE], timeout_s)
    if not result.succeeded:
        return command_failure("python", result, name)
    details = {"path": sanitize(path, host.home), "doctor_interpreter": platform.python_version()}
    parts = result.stdout.split()
    version = allowed(parts[0], PYTHON_VERSION_RE) if len(parts) == 2 else None
    machine = allowed(normalize_arch(parts[1]), ARCH_RE) if len(parts) == 2 else None
    if version is None or machine is None:
        return Check("python", FAIL, "unexpected_output", f"{name} printed unexpected output", details)
    details.update(version=version, arch=machine)
    if not version.startswith(REQUIRED_PYTHON + "."):
        return Check("python", FAIL, "wrong_version", f"{name} reports Python {version}", details)
    if machine != native_arch:
        return Check(
            "python", FAIL, "wrong_architecture",
            f"Python {version} is {machine} but the hardware is {native_arch}", details,
        )
    return Check("python", OK, "ok", f"Python {version} {machine} at {details['path']}", details)


def check_docker_cli(host: Host, timeout_s: float) -> Check:
    if host.which("docker") is None:
        return Check("docker_cli", FAIL, "command_missing", "Docker CLI not found on PATH")
    result = host.run(["docker", "--version"], timeout_s)
    if not result.succeeded:
        return command_failure("docker_cli", result, "docker --version")
    match = re.search(r"\bversion\s+([^\s,]+)", result.stdout)
    context = host.run(["docker", "context", "show"], timeout_s)
    details: dict[str, Any] = {
        "client_version": allowed(match.group(1), VERSION_RE) if match else None,
        "context": allowed(context.stdout.strip(), CONTEXT_RE) if context.succeeded else None,
        # The value can hold credentials in a URL, so only record whether it is set.
        "docker_host_env_set": bool(host.environ.get("DOCKER_HOST")),
    }
    if details["context"] is None:
        return Check("docker_cli", WARN, "context_unknown", "Docker CLI found but the active context could not be read", details)
    if details["client_version"] is None:
        return Check("docker_cli", WARN, "version_unknown", "Docker CLI found but its version could not be read", details)
    summary = f"Docker CLI {details['client_version']}, context {details['context']}"
    if details["docker_host_env_set"]:
        summary += " (DOCKER_HOST overrides it)"
    return Check("docker_cli", OK, "ok", summary, details)


def _reject_non_finite(token: str) -> None:
    raise ValueError(f"non-finite number {token}")


def _parse_json_int(text: str) -> int | None:
    """Integers with more digits than any 64-bit value become None (unreadable) without conversion.

    This keeps huge numbers away from Python's digit limit and from slow conversions.
    """
    return int(text) if len(text.lstrip("-")) <= len(str(INT64_MAX)) else None


def check_docker_daemon(host: Host, native_arch: str, timeout_s: float) -> Check:
    name = "docker_daemon"
    result = host.run(["docker", "info", "--format", DOCKER_INFO_FORMAT], timeout_s)
    if result.error is not None:
        return command_failure(name, result, "docker info")
    unavailable = "the daemon is not reachable; start Docker Desktop or the engine, then run `docker info` to see why"
    if result.returncode != 0:
        details = {"returncode": result.returncode, "error_kind": classify_docker_error(result.stderr)}
        return Check(name, FAIL, "daemon_unavailable", unavailable, details)
    try:
        info = json.loads(result.stdout, parse_constant=_reject_non_finite, parse_int=_parse_json_int)
    except (ValueError, RecursionError):  # RecursionError: nesting deeper than the parser can follow
        return Check(name, FAIL, "unexpected_output", "docker info printed output that is not valid JSON")
    if not isinstance(info, dict):
        return Check(name, FAIL, "unexpected_output", "docker info did not return a JSON object")
    errors = info.get("server_errors")
    if errors is not None and not isinstance(errors, list):
        return Check(name, FAIL, "unexpected_output", "docker info returned server errors in an unexpected form")
    if errors:
        details = {
            "error_kind": classify_docker_error(" ".join(str(error) for error in errors)),
            "server_error_count": len(errors),
        }
        return Check(name, FAIL, "daemon_unavailable", unavailable, details)
    raw_version = info.get("server_version")
    if raw_version is None or raw_version == "":
        return Check(name, FAIL, "daemon_unavailable", unavailable, {"error_kind": "no_server_version"})
    server_version = allowed(raw_version, VERSION_RE)
    if server_version is None:
        return Check(name, FAIL, "unexpected_output", "docker info returned an unrecognized server version")
    raw_arch = info.get("architecture")
    arch = allowed(normalize_arch(raw_arch), ARCH_RE) if isinstance(raw_arch, str) else None
    details = {
        "server_version": server_version,
        "operating_system": allowed(info.get("operating_system"), OS_NAME_RE),
        "os_type": allowed(info.get("os_type"), ARCH_RE),
        "architecture": arch,
        "cpus": whole_number(info.get("cpus"), 1),
        # Memory the daemon can give containers: the Docker Desktop VM on a Mac, the host on Linux.
        "daemon_memory_gib": gib(whole_number(info.get("memory_bytes"), 0, INT64_MAX)),
    }
    unreadable = sorted(key for key, value in details.items() if value is None)
    if unreadable:
        details["unreadable_fields"] = unreadable
        return Check(
            name, WARN, "incomplete_output",
            f"server {server_version} answered but these fields were missing or malformed: {', '.join(unreadable)}",
            details,
        )
    if arch != native_arch:
        return Check(
            name, WARN, "emulated_architecture",
            f"daemon reports {arch} on {native_arch} hardware; images may run under emulation", details,
        )
    summary = (
        f"server {server_version} ({details['operating_system']}, {arch}, "
        f"{details['cpus']} CPUs, {details['daemon_memory_gib']} GiB for containers)"
    )
    return Check(name, OK, "ok", summary, details)


def check_docker_compose(host: Host, timeout_s: float) -> Check:
    result = host.run(["docker", "compose", "version", "--short"], timeout_s)
    if result.error is not None:
        return command_failure("docker_compose", result, "docker compose")
    if result.returncode != 0:
        return Check(
            "docker_compose", FAIL, "compose_missing", "the docker compose plugin is not available",
            {"returncode": result.returncode},
        )
    version = allowed(result.stdout.strip(), VERSION_RE)
    if version is None:
        return Check("docker_compose", WARN, "version_unknown", "docker compose works but printed an unrecognized version")
    return Check("docker_compose", OK, "ok", f"Compose {version}", {"version": version})


def check_disk(host: Host, path: Path, min_free_gib: float) -> Check:
    try:
        usage = host.disk_usage(path)
    except OSError as exc:
        reason = errno_name(exc)
        return Check("disk", FAIL, "disk_check_error", f"cannot read free space on the repository volume ({reason})", {"errno": reason})
    free_gib = round(usage.free / GIB, 1)
    details = {"free_gib": free_gib, "total_gib": round(usage.total / GIB, 1), "min_free_gib": min_free_gib}
    if usage.free < min_free_gib * GIB:
        return Check(
            "disk", FAIL, "insufficient_disk",
            f"{free_gib} GiB free on the repository volume; at least {min_free_gib} GiB required", details,
        )
    return Check("disk", OK, "ok", f"{free_gib} GiB free of {details['total_gib']} GiB", details)


def check_ports(host: Host, ports: Sequence[int], required: bool = False) -> Check:
    """Exploratory scan (busy ports warn) or required ports (a busy port fails)."""
    name = "required_ports" if required else "ports"
    in_use, unchecked = [], []
    for port in ports:
        try:
            if not host.port_is_free(port):
                in_use.append(port)
        except OSError:
            unchecked.append(port)
    details = {"checked": len(ports), "first": min(ports), "last": max(ports), "in_use": in_use, "unchecked": unchecked}
    if unchecked:
        return Check(name, FAIL, "port_check_error", f"could not test {len(unchecked)} port(s)", details)
    listed = ", ".join(str(port) for port in in_use[:10])
    if in_use and required:
        return Check(name, FAIL, "required_port_in_use", f"required port(s) already in use: {listed}", details)
    if in_use:
        return Check(name, WARN, "port_in_use", f"{len(in_use)} of {len(ports)} port(s) already in use: {listed}", details)
    return Check(name, OK, "ok", f"all {len(ports)} port(s) free on 127.0.0.1 ({min(ports)}-{max(ports)})", details)


def check_git(host: Host, repo: Path, timeout_s: float) -> Check:
    if host.which("git") is None:
        return Check("git", FAIL, "command_missing", "git not found on PATH")
    git = ["git", "-C", str(repo)]
    top = host.run(git + ["rev-parse", "--show-toplevel"], timeout_s)
    if top.error is not None:
        return command_failure("git", top, "git rev-parse")
    if top.returncode != 0:
        return Check("git", FAIL, "not_a_repository", "the repository path is not a Git working tree")
    branch = host.run(git + ["branch", "--show-current"], timeout_s)
    head = host.run(git + ["rev-parse", "HEAD"], timeout_s)
    status = host.run(git + ["status", "--porcelain=v1"], timeout_s)
    for result, what in ((branch, "git branch"), (head, "git rev-parse HEAD"), (status, "git status")):
        if not result.succeeded:
            return command_failure("git", result, what)
    commit = allowed(head.stdout.strip(), COMMIT_RE)
    if commit is None:
        return Check("git", FAIL, "unexpected_output", "git returned an unrecognized commit id")
    raw_branch = branch.stdout.strip()
    entries = [line for line in status.stdout.splitlines() if line.strip()]
    untracked = sum(1 for line in entries if line.startswith("??"))
    details = {
        "branch": (allowed(raw_branch, BRANCH_RE) or "(unrecognized)") if raw_branch else "(detached)",
        "head": commit,
        "changed": len(entries) - untracked,
        "untracked": untracked,
    }
    where = f"{details['branch']} at {commit[:12]}"
    if entries:
        return Check(
            "git", WARN, "dirty_tree",
            f"{where}: {details['changed']} changed, {untracked} untracked; measured runs need a clean tree",
            details,
        )
    return Check("git", OK, "ok", f"{where}, clean", details)


def skipped(name: str, reason: str) -> Check:
    return Check(name, SKIPPED, "prerequisite_missing", reason)


def run_checks(config: DoctorConfig, host: Host) -> list[Check]:
    native_arch = detect_native_arch(host, config.timeout_s)
    checks = [
        check_platform(host, native_arch),
        check_python(host, native_arch, config.timeout_s),
    ]
    cli = check_docker_cli(host, config.timeout_s)
    checks.append(cli)
    if cli.status == FAIL:
        reason = "skipped because the Docker CLI is not usable"
        checks += [skipped("docker_daemon", reason), skipped("docker_compose", reason)]
    else:
        checks += [
            check_docker_daemon(host, native_arch, config.timeout_s),
            check_docker_compose(host, config.timeout_s),
        ]
    checks += [
        check_disk(host, config.repo, config.min_free_gib),
        check_ports(host, config.ports),
    ]
    if config.required_ports:
        checks.append(check_ports(host, config.required_ports, required=True))
    checks.append(check_git(host, config.repo, config.timeout_s))
    return checks


def overall_status(checks: Sequence[Check]) -> str:
    return "ready" if all(check.status in (OK, WARN) for check in checks) else "blocked"


def utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def check_to_dict(check: Check) -> dict[str, Any]:
    return dataclasses.asdict(check)


def build_report(checks: Sequence[Check], now: datetime.datetime) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "tool": "ml1-doctor",
        "generated_at": now.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "overall": overall_status(checks),
        "checks": [check_to_dict(check) for check in checks],
    }


def render_json(report: Mapping[str, Any]) -> str:
    """Strict JSON: NaN or Infinity raise ValueError instead of producing invalid output."""
    return json.dumps(report, indent=2, allow_nan=False)


def render_text(report: Mapping[str, Any]) -> str:
    lines = [f"ML 1 preflight {report['generated_at']}"]
    for check in report["checks"]:
        lines.append(f"[{check['status']:^7}] {check['name']:<15} {check['summary']}")
    attention = sum(1 for check in report["checks"] if check["status"] not in (OK, WARN))
    suffix = f" ({attention} check(s) need attention)" if attention else ""
    lines.append(f"Overall: {report['overall']}{suffix}")
    return "\n".join(lines)


def write_report(path: Path, report: Mapping[str, Any]) -> None:
    """Publish the report atomically, never replacing an existing file.

    The JSON goes to a private temporary file in the same folder, is flushed to disk, then
    hard-linked to the final name. link() refuses with FileExistsError when the name already
    exists, so earlier evidence or a simultaneous writer's report is never overwritten and
    nobody sees half a file. The temporary file is removed whatever happens.
    """
    text = render_json(report) + "\n"
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with open(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temporary, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)


def parse_ports(spec: str) -> tuple[int, ...]:
    """Parse '8300-8399' or '8310,8320' (or both) into sorted unique port numbers."""
    ports: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"empty entry in port list {spec!r}")
        low_text, _, high_text = part.partition("-")
        try:
            low = int(low_text)
            high = int(high_text) if high_text else low
        except ValueError:
            raise ValueError(f"not a port or range: {part!r}") from None
        if part.endswith("-") or not 1 <= low <= high <= 65535:
            raise ValueError(f"invalid port range: {part!r}")
        ports.update(range(low, high + 1))
    return tuple(sorted(ports))


def _port_spec(value: str) -> tuple[int, ...]:
    try:
        return parse_ports(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def _finite(value: str) -> float:
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {value!r}") from None
    if not math.isfinite(number):
        raise argparse.ArgumentTypeError(f"must be a finite number: {value!r}")
    return number


def _non_negative(value: str) -> float:
    number = _finite(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must be zero or more")
    return number


def _timeout(value: str) -> float:
    number = _finite(value)
    if not 0 < number <= MAX_TIMEOUT_S:
        raise argparse.ArgumentTypeError(f"must be more than 0 and at most {MAX_TIMEOUT_S:g} seconds")
    return number


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Read-only ML 1 environment preflight. Changes nothing.")
    parser.add_argument("--repo", type=Path, default=REPO_ROOT, help="repository to inspect (default: this checkout)")
    parser.add_argument("--ports", type=_port_spec, default=parse_ports(DEFAULT_PORTS),
                        help=f"ports to scan on 127.0.0.1; busy ones only warn (default: {DEFAULT_PORTS})")
    parser.add_argument("--require-ports", type=_port_spec, default=(),
                        help="ports that must be free, e.g. 8310,8320; a busy one makes the result blocked")
    parser.add_argument("--min-free-gib", type=_non_negative, default=DEFAULT_MIN_FREE_GIB,
                        help=f"free space required on the repository volume (default: {DEFAULT_MIN_FREE_GIB})")
    parser.add_argument("--timeout", type=_timeout, default=DEFAULT_TIMEOUT_S,
                        help=f"seconds allowed per command, at most {MAX_TIMEOUT_S:g} (default: {DEFAULT_TIMEOUT_S})")
    parser.add_argument("--json", action="store_true", help="print the JSON report instead of text")
    parser.add_argument("--output", type=Path, help="also save the JSON report here; never overwrites")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None, host: Host | None = None) -> int:
    args = parse_args(argv)
    if args.output is not None:
        # A quick early refusal. write_report is what guarantees nothing is overwritten.
        try:
            taken = args.output.exists() or args.output.is_symlink()
            folder_ok = args.output.parent.is_dir()
        except OSError as exc:  # e.g. a folder this user may not enter
            print(f"error: cannot check the --output path ({errno_name(exc)})", file=sys.stderr)
            return 2
        if taken:
            print(f"error: {args.output} already exists; choose a new file name", file=sys.stderr)
            return 2
        if not folder_ok:
            print(f"error: folder {args.output.parent} does not exist", file=sys.stderr)
            return 2
    host = host if host is not None else Host()
    config = DoctorConfig(
        repo=args.repo, ports=args.ports, min_free_gib=args.min_free_gib,
        timeout_s=args.timeout, required_ports=args.require_ports,
    )
    report = build_report(run_checks(config, host), utc_now())
    print(render_json(report) if args.json else render_text(report))
    if args.output is not None:
        try:
            write_report(args.output, report)
        except FileExistsError:
            print(f"error: {args.output} was created by another run meanwhile; it was not overwritten", file=sys.stderr)
            return 2
        except OSError as exc:
            print(f"error: could not save the report ({errno_name(exc)}); no partial file was left", file=sys.stderr)
            return 3
    return 0 if report["overall"] == "ready" else 1


if __name__ == "__main__":
    sys.exit(main())
