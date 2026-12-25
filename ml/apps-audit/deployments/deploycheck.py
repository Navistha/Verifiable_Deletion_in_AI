"""Reusable read-only checks for ML 1 app deployments (Python standard library only).

The per-app scripts in this folder, such as openwebui_check.py, build on these functions.

What it does: asks a local app's HTTP endpoints for small JSON answers, reads `docker inspect`
output for one container, its image and its volume, compares them with an expected identity
(including every published port), lists the containers that mount a volume and whether they
are live, stopped or in an unknown state, and writes sanitized evidence files with a SHA-256
manifest.

What it never does: start, stop, change or remove an app container, image or volume; pull an
image; send a request anywhere except 127.0.0.1, localhost or ::1; print or store a secret.
Docker runs with fixed argument lists, never through a shell. The one container it can create
is the store-probe helper (run_store_probe): it never pulls, has no network, mounts the volume
read-only and is removed by Docker when it exits.

Reports follow the rule of scripts/ml1/doctor.py: raw command output is never copied. Values
enter a report only through allowlists or strict patterns, and errors become fixed codes, so
credentials in error messages, environment variables or DOCKER_HOST cannot reach a report.
"""
from __future__ import annotations

import dataclasses
import datetime
import errno
import hashlib
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

# partial: something was observed, but not everything it covers (for example an inventory
# with unreadable files). It is never a pass: what was not read is not evidence of absence.
PASS, WARN, PARTIAL, UNAVAILABLE, FAIL = "pass", "warn", "partial", "unavailable", "fail"
_SEVERITY = {PASS: 0, WARN: 1, PARTIAL: 2, UNAVAILABLE: 3, FAIL: 4}

EXIT_OK, EXIT_FAIL, EXIT_USAGE, EXIT_UNAVAILABLE, EXIT_PARTIAL = 0, 1, 2, 3, 4

GIB = 2**30
MAX_BODY_BYTES = 64 * 1024
MAX_COMMAND_OUTPUT_CHARS = 4 * 1024 * 1024
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MIN_SECRET_CHARS = 32

# Values may enter a report only if they fully match one of these patterns.
VERSION_RE = re.compile(r"v?[0-9]+(?:\.[0-9]+){1,3}(?:[-+][0-9A-Za-z.]{1,40})?")
DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
CONTAINER_ID_RE = re.compile(r"[0-9a-f]{64}")
IMAGE_REF_RE = re.compile(r"[a-z0-9][a-z0-9._/-]{0,200}(?::[A-Za-z0-9._-]{1,128})?(?:@sha256:[0-9a-f]{64})?")
REPO_DIGEST_RE = re.compile(r"[a-z0-9][a-z0-9._/-]{0,200}@sha256:[0-9a-f]{64}")
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
WORD_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
PATH_RE = re.compile(r"/[A-Za-z0-9_./-]{0,200}")
IP_RE = re.compile(r"[0-9a-fA-F.:]{1,45}")
PORT_RE = re.compile(r"[0-9]{1,5}")
PORT_KEY_RE = re.compile(r"[0-9]{1,5}/(?:tcp|udp|sctp)")
ENV_VALUE_RE = re.compile(r"[A-Za-z0-9_./:@+-]{0,200}")
ENV_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
TIMESTAMP_RE = re.compile(r"[0-9TZ:.+-]{10,40}")
EVIDENCE_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}\.json")

# Phrases in Docker's error output, mapped to fixed codes. The output itself is never reported.
DOCKER_ERROR_KINDS = (
    ("is the docker daemon running", "daemon_not_running"),
    ("cannot connect", "cannot_connect"),
    ("failed to connect", "cannot_connect"),
    ("error during connect", "cannot_connect"),
    ("connection refused", "connection_refused"),
    ("no such file or directory", "socket_missing"),
    ("permission denied", "permission_denied"),
    ("deadline exceeded", "connect_timeout"),
    ("i/o timeout", "connect_timeout"),
    ("no such image", "image_missing"),
    ("unable to find image", "image_missing"),
    ("no such volume", "volume_missing"),
    ("no such container", "not_found"),
    ("no such object", "not_found"),
)
DOCKER_UNREACHABLE = frozenset(
    {"daemon_not_running", "cannot_connect", "connection_refused", "socket_missing", "connect_timeout"}
)

# Shapes that must never appear in evidence, whatever produced the text.
_URL_USERINFO_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s:@]+(?::[^/\s@]*)?@")
# A token must hold at least one digit or symbol, so ordinary words after "basic" stay readable.
_AUTH_SCHEME_RE = re.compile(r"(?i)\b(bearer|basic)\s+(?=[a-z0-9._~+/=-]*[0-9._~+/=-])[a-z0-9._~+/=-]{8,}")
# Covers "Authorization: Bearer <token>" as a whole: the scheme word and the value.
_AUTH_HEADER_RE = re.compile(r"(?i)\b(authorization|proxy-authorization)\s*[:=]\s*(?:[A-Za-z]+\s+)?\S+")
_DOCKER_HOST_RE = re.compile(r"(?i)\b(DOCKER_HOST\s*[=:]\s*)\S+")
# The same shapes once sanitize_text has run: anything except the <redacted> marker is a leak.
_LEFT_URL_USERINFO_RE = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://(?!<redacted>@)[^/\s:@]+(?::[^/\s@]*)?@")
_LEFT_AUTH_HEADER_RE = re.compile(r"(?i)\b(?:authorization|proxy-authorization)\s*[:=]\s*(?!<redacted>)\S")
_LEFT_DOCKER_HOST_RE = re.compile(r"(?i)\bDOCKER_HOST\s*[=:]\s*(?!<redacted>)\S")


@dataclasses.dataclass
class Check:
    """One check outcome. `message` is written by this code, never copied from a command."""

    name: str
    status: str
    code: str
    message: str
    details: dict[str, Any] = dataclasses.field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def overall_status(checks: Iterable[Check]) -> str:
    worst = PASS
    for check in checks:
        if _SEVERITY[check.status] > _SEVERITY[worst]:
            worst = check.status
    return worst


def exit_code(checks: Iterable[Check]) -> int:
    status = overall_status(checks)
    if status == FAIL:
        return EXIT_FAIL
    if status == UNAVAILABLE:
        return EXIT_UNAVAILABLE
    if status == PARTIAL:
        return EXIT_PARTIAL
    return EXIT_OK


def utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def allowed(value: object, pattern: re.Pattern[str]) -> str | None:
    """Return the value only if it is a string that fully matches the pattern."""
    if isinstance(value, str) and pattern.fullmatch(value):
        return value
    return None


def shown(value: object, pattern: re.Pattern[str]) -> str | None:
    """Like allowed(), but marks a present value that fails the pattern instead of dropping it."""
    if value is None:
        return None
    match = allowed(value, pattern)
    return match if match is not None else "<unrecognized>"


# ---------------------------------------------------------------- HTTP

@dataclasses.dataclass(frozen=True)
class HttpAnswer:
    status: int | None  # HTTP status code, or None when there was no HTTP answer
    body: Any  # parsed JSON, or None
    error: str | None  # None, or a fixed code: bad_url, unreachable, timeout, http_error,
    #                    bad_response, too_large, not_json


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Treat any redirect as an answer, so a request can never be sent on to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401, N802
        return None


def _default_opener() -> urllib.request.OpenerDirector:
    # An empty ProxyHandler ignores HTTP_PROXY and friends: checks go straight to loopback.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def is_loopback_url(url: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(url)
        return parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS and parts.username is None
    except ValueError:
        return False


def _reject_constant(token: str) -> None:
    raise ValueError(f"non-finite number {token}")


def _parse_json(raw: bytes) -> Any:
    return json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)


def get_json(url: str, timeout_s: float, opener: Any = None) -> HttpAnswer:
    """GET a small JSON document from a loopback URL. Never raises for network problems."""
    if not is_loopback_url(url):
        return HttpAnswer(None, None, "bad_url")
    opener = opener or _default_opener()
    request = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    try:
        with opener.open(request, timeout=timeout_s) as response:
            status = getattr(response, "status", None)
            raw = response.read(MAX_BODY_BYTES + 1)
    except urllib.error.HTTPError as exc:
        body = None
        try:
            body = _parse_json(exc.read(MAX_BODY_BYTES))
        except (ValueError, OSError, http.client.HTTPException):
            body = None
        finally:
            exc.close()
        return HttpAnswer(exc.code, body, "http_error")
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, (socket.timeout, TimeoutError)):
            return HttpAnswer(None, None, "timeout")
        return HttpAnswer(None, None, "unreachable")
    except (socket.timeout, TimeoutError):
        return HttpAnswer(None, None, "timeout")
    except http.client.HTTPException:
        return HttpAnswer(None, None, "bad_response")
    except OSError:
        return HttpAnswer(None, None, "unreachable")
    if len(raw) > MAX_BODY_BYTES:
        return HttpAnswer(status, None, "too_large")
    try:
        body = _parse_json(raw)
    except (ValueError, UnicodeDecodeError):
        return HttpAnswer(status, None, "not_json")
    if status != 200:
        return HttpAnswer(status, body, "http_error")
    return HttpAnswer(status, body, None)


def _answer_problem(name: str, what: str, answer: HttpAnswer) -> Check | None:
    """Shared handling for an answer that is not a 200 JSON body."""
    details: dict[str, Any] = {"http_status": answer.status}
    if answer.error in ("unreachable", "timeout"):
        return Check(name, UNAVAILABLE, answer.error, f"{what}: no answer ({answer.error})", details)
    if answer.error == "bad_url":
        return Check(name, FAIL, "bad_url", f"{what}: refused, only http on 127.0.0.1, localhost or ::1 is checked", details)
    if answer.error == "http_error":
        return Check(name, FAIL, f"http_{answer.status}", f"{what}: HTTP {answer.status}", details)
    if answer.error is not None:
        return Check(name, FAIL, answer.error, f"{what}: unusable answer ({answer.error})", details)
    return None


def check_status_true(name: str, what: str, answer: HttpAnswer) -> Check:
    """Pass only for HTTP 200 with a JSON object whose "status" is exactly true."""
    problem = _answer_problem(name, what, answer)
    if problem:
        return problem
    body = answer.body
    if not isinstance(body, dict) or body.get("status") is not True:
        return Check(name, FAIL, "unexpected_body", f'{what}: answer is not {{"status": true}}', {"http_status": answer.status})
    return Check(name, PASS, "ok", f"{what}: status true", {"http_status": answer.status})


def check_version(name: str, answer: HttpAnswer, expected: str) -> Check:
    """Pass only when the JSON object's "version" equals the expected version string."""
    problem = _answer_problem(name, "version endpoint", answer)
    if problem:
        return problem
    body = answer.body
    observed = body.get("version") if isinstance(body, dict) else None
    details = {"expected": expected, "observed": shown(observed, VERSION_RE)}
    if not isinstance(observed, str):
        return Check(name, FAIL, "version_missing", "version endpoint: no version string in the answer", details)
    if observed != expected:
        return Check(name, FAIL, "version_mismatch", f"running version differs from the candidate {expected}", details)
    return Check(name, PASS, "ok", f"running version {expected}", details)


# ---------------------------------------------------------------- local settings

class EnvFileError(ValueError):
    """A line of an env file could not be read. The message never contains a value."""


def parse_env_file(text: str) -> dict[str, str]:
    """Read KEY=VALUE lines the way Docker Compose reads a simple .env file.

    Blank lines and lines starting with # are skipped, an `export ` prefix is allowed, matching
    single or double quotes around a value are removed, and an unquoted value ends at ` #`.
    Later lines win. Error messages name the line number only, never its content.
    """
    values: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[len("export "):].lstrip()
        key, sep, value = stripped.partition("=")
        key = key.strip()
        if not sep or not ENV_KEY_RE.fullmatch(key):
            raise EnvFileError(f"line {number} is not KEY=VALUE")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        values[key] = value
    return values


def check_secret(name: str, value: str | None, variable: str) -> Check:
    """Check that a secret is present and plausible. Neither the value nor its length is reported."""
    if not value:
        return Check(name, FAIL, "secret_missing", f"{variable} is not set; generate one as .env.example shows")
    if any(char.isspace() for char in value):
        return Check(name, FAIL, "secret_whitespace", f"{variable} contains whitespace")
    if len(value) < MIN_SECRET_CHARS:
        return Check(name, FAIL, "secret_too_short", f"{variable} is shorter than {MIN_SECRET_CHARS} characters")
    return Check(name, PASS, "secret_set", f"{variable} is set (value not shown)")


def check_host_port(name: str, raw: str | None, default: int, block: tuple[int, int]) -> tuple[Check, int | None]:
    """Validate a host port setting. Empty or missing means the default, as in compose.yaml."""
    text = (raw or "").strip()
    if not text:
        port = default
    elif PORT_RE.fullmatch(text):
        port = int(text)
    else:
        return Check(name, FAIL, "port_not_a_number", "host port setting is not a whole number"), None
    if not 1024 <= port <= 65535:
        return Check(name, FAIL, "port_out_of_range", f"host port {port} is outside 1024-65535", {"port": port}), None
    low, high = block
    if not low <= port <= high:
        return (
            Check(name, WARN, "port_outside_block", f"host port {port} is outside the ML 1 block {low}-{high}", {"port": port}),
            port,
        )
    return Check(name, PASS, "ok", f"host port {port}", {"port": port}), port


def port_is_free(port: int) -> bool:
    """True if this process could bind the port on 127.0.0.1. Nothing listens or connects."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                return False
            raise
    return True


def check_port_free(name: str, port: int, probe: Callable[[int], bool] = port_is_free) -> Check:
    try:
        free = probe(port)
    except OSError as exc:
        code = errno.errorcode.get(exc.errno or 0, "unknown")
        return Check(name, FAIL, "port_check_error", f"cannot test port {port} ({code})", {"port": port})
    if not free:
        return Check(
            name, FAIL, "port_in_use",
            f"127.0.0.1:{port} is in use (another program, or this deployment already running)", {"port": port},
        )
    return Check(name, PASS, "ok", f"127.0.0.1:{port} is free", {"port": port})


def check_disk(
    name: str, path: Path, minimum_gib: float, recommended_gib: float,
    usage: Callable[[Path], Any] = shutil.disk_usage,
) -> Check:
    try:
        result = usage(path)
    except OSError as exc:
        code = errno.errorcode.get(exc.errno or 0, "unknown")
        return Check(name, FAIL, "disk_check_error", f"cannot read free space ({code})")
    free = round(result.free / GIB, 2)
    details = {"free_gib": free, "minimum_gib": minimum_gib, "recommended_gib": recommended_gib}
    if result.free < minimum_gib * GIB:
        return Check(name, FAIL, "insufficient_disk", f"{free} GiB free; at least {minimum_gib} GiB needed", details)
    if result.free < recommended_gib * GIB:
        return Check(name, WARN, "below_recommended", f"{free} GiB free; {recommended_gib} GiB recommended", details)
    return Check(name, PASS, "ok", f"{free} GiB free", details)


# ---------------------------------------------------------------- commands and Docker

@dataclasses.dataclass(frozen=True)
class CommandResult:
    """Outcome of one command. stdout and stderr are parsed or classified, never reported."""

    returncode: int | None  # None when the command could not run at all
    stdout: str
    stderr: str
    error: str | None = None  # None, "command_missing", "timeout" or "cannot_run"

    @property
    def succeeded(self) -> bool:
        return self.error is None and self.returncode == 0


Runner = Callable[..., CommandResult]


def run_command(argv: Sequence[str], timeout_s: float, input_text: str | None = None) -> CommandResult:
    """Run one command as an argv list (never through a shell) with a time limit."""
    try:
        completed = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            input=input_text,
            stdin=None if input_text is not None else subprocess.DEVNULL,
            check=False,
        )
    except FileNotFoundError:
        return CommandResult(None, "", "", "command_missing")
    except subprocess.TimeoutExpired:
        return CommandResult(None, "", "", "timeout")
    except OSError:
        return CommandResult(None, "", "", "cannot_run")
    return CommandResult(
        completed.returncode,
        completed.stdout[:MAX_COMMAND_OUTPUT_CHARS],
        completed.stderr[:MAX_COMMAND_OUTPUT_CHARS],
    )


def classify_docker_error(text: str) -> str:
    lowered = text.lower()
    for phrase, kind in DOCKER_ERROR_KINDS:
        if phrase in lowered:
            return kind
    return "unrecognized"


def docker_failure(name: str, result: CommandResult, what: str) -> Check:
    """Describe why a Docker command did not succeed without repeating anything it printed."""
    if result.error == "command_missing":
        return Check(name, UNAVAILABLE, "docker_cli_missing", f"{what}: the docker command was not found")
    if result.error == "timeout":
        return Check(name, UNAVAILABLE, "timeout", f"{what}: no answer before the time limit")
    if result.error is not None:
        return Check(name, FAIL, "cannot_run", f"{what}: the docker command could not start")
    kind = classify_docker_error(result.stderr)
    if kind in DOCKER_UNREACHABLE:
        return Check(name, UNAVAILABLE, kind, f"{what}: Docker is not reachable ({kind}); is Docker Desktop running?")
    if kind in ("image_missing", "volume_missing", "not_found"):
        return Check(name, UNAVAILABLE, kind, f"{what}: {kind.replace('_', ' ')}")
    return Check(name, FAIL, f"docker_{kind}", f"{what}: docker exited {result.returncode}; run it directly to see why",
                 {"returncode": result.returncode})


def find_container(name: str, project: str, service: str, run: Runner, timeout_s: float) -> tuple[Check, str | None]:
    """Find the one container of a Compose service, running or stopped, by its Compose labels."""
    argv = [
        "docker", "ps", "--all", "--no-trunc",
        "--filter", f"label=com.docker.compose.project={project}",
        "--filter", f"label=com.docker.compose.service={service}",
        "--format", "{{.ID}}",
    ]
    result = run(argv, timeout_s)
    if not result.succeeded:
        return docker_failure(name, result, "listing containers"), None
    ids = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if not all(CONTAINER_ID_RE.fullmatch(item) for item in ids):
        return Check(name, FAIL, "unparseable_output", "listing containers: unexpected output"), None
    if not ids:
        return Check(name, UNAVAILABLE, "not_deployed", f"no container for project {project}, service {service}"), None
    if len(ids) > 1:
        return Check(name, FAIL, "ambiguous_container", f"{len(ids)} containers match project {project}, service {service}",
                     {"count": len(ids)}), None
    return Check(name, PASS, "ok", "one container found", {"container_id": ids[0]}), ids[0]


def docker_inspect_all(name: str, kind: str, refs: Sequence[str], run: Runner,
                       timeout_s: float) -> tuple[Check, list[dict[str, Any]] | None]:
    """`docker inspect --type KIND REF...`, returning exactly one JSON object per reference."""
    if kind not in ("container", "image", "volume"):
        raise ValueError("kind must be container, image or volume")
    if not refs:
        raise ValueError("at least one reference is needed")
    result = run(["docker", "inspect", "--type", kind, *refs], timeout_s)
    if not result.succeeded:
        return docker_failure(name, result, f"inspecting the {kind}"), None
    try:
        data = json.loads(result.stdout, parse_constant=_reject_constant)
    except ValueError:
        return Check(name, FAIL, "unparseable_output", f"inspecting the {kind}: output is not JSON"), None
    if not isinstance(data, list) or len(data) != len(refs) or not all(isinstance(item, dict) for item in data):
        return Check(name, FAIL, "unparseable_output", f"inspecting the {kind}: expected {len(refs)} object(s)"), None
    return Check(name, PASS, "ok", f"{kind} inspected"), data


def docker_inspect(name: str, kind: str, ref: str, run: Runner, timeout_s: float) -> tuple[Check, dict[str, Any] | None]:
    """`docker inspect --type KIND REF`, returning the single JSON object."""
    check, data = docker_inspect_all(name, kind, [ref], run, timeout_s)
    return check, (data[0] if data is not None else None)


# ---------------------------------------------------------------- container activity

# Docker's container states (State.Status). Only these two can count as stopped.
STOPPED_STATES = frozenset({"created", "exited"})
# A paused process can resume mid-write and a restarting one is about to write.
LIVE_STATES = frozenset({"running", "paused", "restarting"})
TRANSITIONAL_STATES = frozenset({"removing", "dead"})
ACTIVITY_FLAGS = ("Running", "Paused", "Restarting")


def container_activity(state: Any) -> str:
    """Classify a container's State object as "live", "stopped", "transitional" or "unknown".

    Stopped needs a status of created or exited with Running, Paused and Restarting all false.
    Missing, malformed or contradictory values give "unknown", never "stopped".
    """
    if not isinstance(state, Mapping):
        return "unknown"
    status = state.get("Status")
    if status in LIVE_STATES:
        return "live"
    flags = [state.get(flag) for flag in ACTIVITY_FLAGS]
    if not all(isinstance(flag, bool) for flag in flags) or any(flags):
        return "unknown"
    if status in STOPPED_STATES:
        return "stopped"
    if status in TRANSITIONAL_STATES:
        return "transitional"
    return "unknown"


def activity_fingerprint(container: Mapping[str, Any]) -> tuple[Any, ...]:
    """Values that change whenever a container starts, stops or changes state. Compared, never reported."""
    state = container.get("State") if isinstance(container.get("State"), Mapping) else {}
    return (container.get("Id"), state.get("Status"), state.get("StartedAt"), state.get("FinishedAt"))


def volume_users(name: str, volume_name: str, run: Runner,
                 timeout_s: float) -> tuple[Check, list[dict[str, Any]] | None, tuple[Any, ...] | None]:
    """Every container, running or not, that mounts a named volume.

    Returns (check, users, fingerprint). Each user records its Compose labels, its activity
    (container_activity) and whether its mount is writable; a mount Docker does not describe
    counts as writable. The fingerprint covers the writable users only, so a read-only reader
    such as the store-probe helper does not change it. users and fingerprint are None when
    Docker could not answer.
    """
    argv = ["docker", "ps", "--all", "--no-trunc", "--filter", f"volume={volume_name}", "--format", "{{.ID}}"]
    result = run(argv, timeout_s)
    if not result.succeeded:
        return docker_failure(name, result, "listing containers that mount the volume"), None, None
    ids = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if not all(CONTAINER_ID_RE.fullmatch(item) for item in ids):
        return Check(name, FAIL, "unparseable_output", "listing containers that mount the volume: unexpected output"), None, None
    if not ids:
        return Check(name, PASS, "ok", "no container mounts the volume", {"count": 0}), [], ()
    inspected, objects = docker_inspect_all(name, "container", ids, run, timeout_s)
    if objects is None:
        return inspected, None, None
    users: list[dict[str, Any]] = []
    writers: list[tuple[Any, ...]] = []
    for obj in objects:
        config = obj.get("Config") if isinstance(obj.get("Config"), Mapping) else {}
        labels = config.get("Labels") if isinstance(config.get("Labels"), Mapping) else {}
        state = obj.get("State")
        mounts = [m for m in (obj.get("Mounts") if isinstance(obj.get("Mounts"), list) else [])
                  if isinstance(m, Mapping) and m.get("Type") == "volume" and m.get("Name") == volume_name]
        writable = not mounts or any(m.get("RW") is not False for m in mounts)
        users.append({
            "container_id": shown(obj.get("Id"), CONTAINER_ID_RE),
            "compose_project": shown(labels.get("com.docker.compose.project"), NAME_RE),
            "compose_service": shown(labels.get("com.docker.compose.service"), NAME_RE),
            "status": shown(state.get("Status") if isinstance(state, Mapping) else None, WORD_RE),
            "activity": container_activity(state),
            "writable": writable,
        })
        if writable:
            writers.append(activity_fingerprint(obj) + (writable,))
    return (Check(name, PASS, "ok", f"{len(users)} container(s) mount the volume", {"count": len(users)}),
            users, tuple(sorted(writers, key=repr)))


# ---------------------------------------------------------------- deployment identity

@dataclasses.dataclass(frozen=True)
class ExpectedIdentity:
    image_ref: str  # repository:tag@sha256:... exactly as in compose.yaml
    repository: str
    index_digest: str
    architecture: str  # Docker's name: arm64 or amd64
    revision: str | None  # org.opencontainers.image.revision label of the image
    project: str
    service: str
    container_port: str  # e.g. "8080/tcp"
    host_ip: str
    host_port: int
    data_target: str
    volume_name: str
    env_values: Mapping[str, str]  # must be present with exactly these values
    secret_env: tuple[str, ...]  # must be present and non-empty; values never recorded


def _env_map(container: Mapping[str, Any]) -> dict[str, str]:
    env: dict[str, str] = {}
    for item in (container.get("Config") or {}).get("Env") or []:
        if isinstance(item, str) and "=" in item:
            key, _, value = item.partition("=")
            env[key] = value
    return env


def _publications(port_map: Any) -> list[tuple[Any, Any, Any]]:
    """(container port, host address, host port) for every host publication in a port map.

    A container port whose value is null or an empty list is exposed only inside Docker and
    is not a publication. Anything malformed becomes an entry that can never match.
    """
    if port_map is None:
        return []
    if not isinstance(port_map, Mapping):
        return [(None, None, None)]
    found = []
    for container_port, bindings in port_map.items():
        if bindings is None:
            continue
        if not isinstance(bindings, list):
            found.append((container_port, None, None))
            continue
        for binding in bindings:
            if isinstance(binding, Mapping):
                found.append((container_port, binding.get("HostIp"), binding.get("HostPort")))
            else:
                found.append((container_port, None, None))
    return found


def _shown_publications(publications: list[tuple[Any, Any, Any]]) -> list[dict[str, Any]]:
    return [{"container_port": shown(port, PORT_KEY_RE), "host_ip": shown(ip, IP_RE), "host_port": shown(host_port, PORT_RE)}
            for port, ip, host_port in publications]


def verify_identity(name: str, container: Mapping[str, Any], image: Mapping[str, Any], expected: ExpectedIdentity) -> Check:
    """Compare one container and its image with the expected deployment, item by item.

    Every item records what was expected and what was observed, with observed values passed
    through strict patterns. Secret variables are reported as set or missing, never by value.
    """
    items: list[dict[str, Any]] = []

    def item(label: str, ok: bool, observed: Any, wanted: Any) -> None:
        items.append({"item": label, "ok": bool(ok), "observed": observed, "expected": wanted})

    config = container.get("Config") or {}
    image_config = image.get("Config") or {}
    labels = config.get("Labels") or {}
    image_labels = image_config.get("Labels") or {}

    configured_ref = config.get("Image")
    item("container image reference", configured_ref == expected.image_ref,
         shown(configured_ref, IMAGE_REF_RE), expected.image_ref)

    wanted_digest = f"{expected.repository}@{expected.index_digest}"
    repo_digests = [d for d in (image.get("RepoDigests") or []) if isinstance(d, str)]
    item("image repository digest", wanted_digest in repo_digests,
         [shown(d, REPO_DIGEST_RE) for d in repo_digests], wanted_digest)

    image_id = image.get("Id")

    item("image architecture", image.get("Architecture") == expected.architecture,
         shown(image.get("Architecture"), WORD_RE), expected.architecture)
    item("image operating system", image.get("Os") == "linux", shown(image.get("Os"), WORD_RE), "linux")
    if expected.revision:
        observed_revision = image_labels.get("org.opencontainers.image.revision")
        item("image source revision", observed_revision == expected.revision,
             shown(observed_revision, COMMIT_RE), expected.revision)

    item("compose project", labels.get("com.docker.compose.project") == expected.project,
         shown(labels.get("com.docker.compose.project"), NAME_RE), expected.project)
    item("compose service", labels.get("com.docker.compose.service") == expected.service,
         shown(labels.get("com.docker.compose.service"), NAME_RE), expected.service)

    # Every host publication, on every container port, must be the one expected. Internal
    # ports without a host publication are allowed. The configuration is always checked
    # (it applies at the next start); the live bindings too whenever the container is live,
    # its state is unknown, or live bindings are present.
    host_config = container.get("HostConfig") if isinstance(container.get("HostConfig"), Mapping) else {}
    raw_state = container.get("State")
    state = raw_state if isinstance(raw_state, Mapping) else {}
    activity = container_activity(raw_state)
    state_known = activity != "unknown" and isinstance(state.get("Running"), bool)
    item("container state known", state_known, activity if state_known else "unknown",
         "live, stopped or transitional")
    wanted_publication = [(expected.container_port, expected.host_ip, str(expected.host_port))]
    wanted_shown = _shown_publications(wanted_publication)
    configured = _publications(host_config.get("PortBindings"))
    item("published ports (configured)", configured == wanted_publication, _shown_publications(configured), wanted_shown)
    live = _publications((container.get("NetworkSettings") or {}).get("Ports"))
    if not state_known or activity == "live" or live:
        item("published ports (live)", live == wanted_publication, _shown_publications(live), wanted_shown)
    publish_all = host_config.get("PublishAllPorts")
    item("publish-all off", publish_all is False, publish_all if isinstance(publish_all, bool) else None, False)
    # Host networking or another container's namespace would expose ports without any binding.
    network_mode = host_config.get("NetworkMode")
    own_namespace = isinstance(network_mode, str) and network_mode != "host" and not network_mode.startswith("container:")
    item("own network namespace", own_namespace, shown(network_mode, ENV_VALUE_RE), "not host or container:")

    mounts = [m for m in (container.get("Mounts") or []) if isinstance(m, dict)]
    data_mounts = [m for m in mounts if m.get("Destination") == expected.data_target]
    data_ok = (len(data_mounts) == 1 and data_mounts[0].get("Type") == "volume"
               and data_mounts[0].get("Name") == expected.volume_name)
    item("data volume", data_ok,
         [{"type": shown(m.get("Type"), WORD_RE), "name": shown(m.get("Name"), NAME_RE)} for m in data_mounts],
         {"type": "volume", "name": expected.volume_name, "target": expected.data_target})
    bind_targets = [shown(m.get("Destination"), PATH_RE) for m in mounts if m.get("Type") == "bind"]
    item("no host-folder mounts", not bind_targets, bind_targets, [])

    privileged = (container.get("HostConfig") or {}).get("Privileged")
    item("not privileged", privileged is False, privileged if isinstance(privileged, bool) else None, False)

    env = _env_map(container)
    for key, wanted in sorted(expected.env_values.items()):
        observed = env.get(key)
        item(f"setting {key}", observed == wanted, shown(observed, ENV_VALUE_RE), wanted)
    for key in expected.secret_env:
        is_set = bool(env.get(key))
        item(f"secret {key}", is_set, "set" if is_set else "missing", "set")

    health = state.get("Health") if isinstance(state.get("Health"), Mapping) else {}
    details = {
        "items": items,
        "container_id": shown(container.get("Id"), CONTAINER_ID_RE),
        "image_id": shown(image_id, DIGEST_RE),
        "state": shown(state.get("Status"), WORD_RE),
        "health": shown(health.get("Status"), WORD_RE),
        "started_at": shown(state.get("StartedAt"), TIMESTAMP_RE),
    }
    failed = [entry["item"] for entry in items if not entry["ok"]]
    if failed:
        return Check(name, FAIL, "identity_mismatch", f"{len(failed)} identity item(s) differ: " + ", ".join(failed), details)
    return Check(name, PASS, "ok", f"all {len(items)} identity items match", details)


def verify_volume(name: str, volume: Mapping[str, Any], expected_name: str, project: str) -> Check:
    """Check a volume's name and Compose project label. The host-side mount point is not recorded."""
    labels = volume.get("Labels") or {}
    details = {
        "name": shown(volume.get("Name"), NAME_RE),
        "driver": shown(volume.get("Driver"), WORD_RE),
        "created_at": shown(volume.get("CreatedAt"), TIMESTAMP_RE),
        "compose_project": shown(labels.get("com.docker.compose.project"), NAME_RE),
    }
    if volume.get("Name") != expected_name or labels.get("com.docker.compose.project") != project:
        return Check(name, FAIL, "volume_mismatch", f"volume is not {expected_name} of project {project}", details)
    return Check(name, PASS, "ok", f"volume {expected_name} belongs to project {project}", details)


# ---------------------------------------------------------------- store probe helper

def store_probe_argv(image_ref: str, volume_name: str, mount_point: str = "/data",
                     hash_areas: Sequence[str] = ("uploads",), summarize_areas: Sequence[str] = ("cache",)) -> list[str]:
    """Arguments for the helper container that runs store_probe.py against a volume.

    --pull never: use only the image already present. --network none: no network at all.
    The volume is mounted read-only with volume-nocopy, and the container's own filesystem is
    read-only. --rm: Docker removes the helper when it exits. The probe script arrives on stdin.
    """
    if not allowed(volume_name, NAME_RE):
        raise ValueError("volume name has unexpected characters")
    if not allowed(image_ref, IMAGE_REF_RE) or "@sha256:" not in image_ref:
        raise ValueError("image reference must include a full sha256 digest")
    argv = [
        "docker", "run", "--rm", "-i",
        "--pull", "never",
        "--network", "none",
        "--read-only", "--tmpfs", "/tmp",
        "--label", "ml1.purpose=store-probe",
        "--env", "PYTHONDONTWRITEBYTECODE=1",
        "--mount", f"type=volume,source={volume_name},target={mount_point},readonly,volume-nocopy",
        "--entrypoint", "python3",
        image_ref,
        "-", "--root", mount_point,
    ]
    for area in hash_areas:
        argv += ["--hash-names-under", area]
    for area in summarize_areas:
        argv += ["--summarize", area]
    return argv


def run_store_probe(name: str, image_ref: str, volume_name: str, probe_source: str, run: Runner,
                    timeout_s: float) -> tuple[Check, dict[str, Any] | None]:
    """Run store_probe.py in the helper container and return its parsed, checked inventory."""
    result = run(store_probe_argv(image_ref, volume_name), timeout_s, probe_source)
    if not result.succeeded:
        return docker_failure(name, result, "running the store probe"), None
    try:
        inventory = json.loads(result.stdout, parse_constant=_reject_constant)
    except ValueError:
        return Check(name, FAIL, "unparseable_output", "store probe: output is not JSON"), None
    if not isinstance(inventory, dict) or inventory.get("probe") != "store_probe":
        return Check(name, FAIL, "unexpected_output", "store probe: output is not a store_probe inventory"), None
    totals = inventory.get("totals") if isinstance(inventory.get("totals"), dict) else {}

    def count(value: Any) -> int | None:
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None

    # This says the helper ran and printed an inventory, nothing about how complete it is.
    return Check(name, PASS, "ok", "store probe ran read-only (completeness is checked separately)",
                 {"files": count(totals.get("files")), "bytes": count(totals.get("bytes"))}), inventory


# ---------------------------------------------------------------- sanitizing and evidence

def sanitize_text(text: str, home: str | None = None) -> str:
    """Mask credentials in URLs, authorization values and DOCKER_HOST, and shorten the home folder."""
    text = _URL_USERINFO_RE.sub(r"\1<redacted>@", text)
    text = _AUTH_SCHEME_RE.sub(r"\1 <redacted>", text)
    text = _AUTH_HEADER_RE.sub(r"\1: <redacted>", text)
    text = _DOCKER_HOST_RE.sub(r"\1<redacted>", text)
    home = os.path.expanduser("~") if home is None else home
    if home and home != "/":
        text = text.replace(home, "~")
    return text


class UnsafeEvidence(ValueError):
    """Evidence text contained something that must never be written."""


def assert_clean(text: str, forbidden: Iterable[str] = ()) -> None:
    """Raise UnsafeEvidence if text holds a forbidden literal or a credential shape.

    The exception names the kind of problem only, never the matching text.
    """
    for secret in forbidden:
        if secret and len(secret) >= 8 and secret in text:
            raise UnsafeEvidence("a known secret value appears in the evidence")
    if _LEFT_URL_USERINFO_RE.search(text):
        raise UnsafeEvidence("a URL with credentials appears in the evidence")
    if _LEFT_AUTH_HEADER_RE.search(text) or _AUTH_SCHEME_RE.search(text):
        raise UnsafeEvidence("an authorization value appears in the evidence")
    if _LEFT_DOCKER_HOST_RE.search(text):
        raise UnsafeEvidence("a DOCKER_HOST value appears in the evidence")


class OutputRefused(ValueError):
    """The evidence folder may not be used."""


def find_repo_root(start: Path) -> Path | None:
    """Return the repository root, matching .git or, in a source export, project markers."""
    for candidate in (start, *start.parents):
        if (candidate / ".git").exists():
            return candidate
        if ((candidate / "CODEOWNERS").is_file()
                and (candidate / "DOCUMENTATION.md").is_file()
                and (candidate / "ml" / "apps-audit").is_dir()):
            return candidate
    return None


def resolve_output_dir(path: Path, repo_root: Path | None) -> Path:
    """Refuse an evidence folder inside the repository (except shared/) or one that has files."""
    target = Path(os.path.abspath(path.expanduser()))
    resolved = target.resolve()
    if repo_root is not None:
        root = repo_root.resolve()
        inside = resolved == root or root in resolved.parents
        shared = root / "shared"
        if inside and not (shared == resolved or shared in resolved.parents):
            raise OutputRefused("inside the repository but outside shared/, so Git could pick it up")
    if resolved.exists():
        if not resolved.is_dir():
            raise OutputRefused("exists and is not a folder")
        if any(resolved.iterdir()):
            raise OutputRefused("exists and is not empty; evidence is never overwritten")
    return resolved


def render_json(data: Any) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"


def write_evidence(out_dir: Path, documents: Mapping[str, Any], forbidden: Iterable[str] = (),
                   home: str | None = None) -> dict[str, str]:
    """Write each document as sanitized JSON plus MANIFEST.sha256; return {file name: sha256}.

    Every document is rendered, sanitized and checked before anything is written, so a check
    failure leaves no partial evidence. Files are created exclusively and never overwritten.
    """
    forbidden = [value for value in forbidden if value]
    rendered: dict[str, bytes] = {}
    for file_name, document in documents.items():
        if not EVIDENCE_NAME_RE.fullmatch(file_name):
            raise ValueError("evidence file names are lower-case words ending in .json")
        text = sanitize_text(render_json(document), home)
        assert_clean(text, forbidden)
        rendered[file_name] = text.encode("utf-8")
    out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    digests: dict[str, str] = {}
    for file_name, payload in sorted(rendered.items()):
        with open(out_dir / file_name, "xb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        digests[file_name] = hashlib.sha256(payload).hexdigest()
    manifest = "".join(f"{digest}  {file_name}\n" for file_name, digest in sorted(digests.items()))
    with open(out_dir / "MANIFEST.sha256", "x", encoding="utf-8") as handle:
        handle.write(manifest)
    return digests


def sha256_file(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None
