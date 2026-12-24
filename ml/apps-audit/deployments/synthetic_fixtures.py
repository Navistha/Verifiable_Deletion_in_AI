"""Synthetic Docker inspect objects and fakes for the offline deployment-check tests.

Nothing here was observed on a real deployment. The shapes follow the field names of the
Docker Engine API (container, image and volume inspect), and the values follow
open-webui/compose.yaml, so tests can check the comparison logic without Docker. Replace
nothing here with real output: real observations belong in evidence folders, not tests.
"""
from __future__ import annotations

import copy
import io
import urllib.error
from typing import Any

import deploycheck as dc
import openwebui_check as ow
import store_probe as sp

SYNTHETIC_SECRET = "synthetic-test-secret-not-real-0123456789abcdef"
SYNTHETIC_IMAGE_ID = "sha256:" + "1" * 64
SYNTHETIC_CONTAINER_ID = "c" * 64
OTHER_CONTAINER_ID = "d" * 64

# State objects with Docker's field names. Only "exited" and "created" count as stopped.
STATES = {
    "running": {"Status": "running", "Running": True, "Paused": False, "Restarting": False},
    "paused": {"Status": "paused", "Running": True, "Paused": True, "Restarting": False},
    "restarting": {"Status": "restarting", "Running": True, "Paused": False, "Restarting": True},
    "exited": {"Status": "exited", "Running": False, "Paused": False, "Restarting": False},
    "created": {"Status": "created", "Running": False, "Paused": False, "Restarting": False},
    "removing": {"Status": "removing", "Running": False, "Paused": False, "Restarting": False},
    "dead": {"Status": "dead", "Running": False, "Paused": False, "Restarting": False},
}


def state(name: str, started: str = "2026-12-24T00:00:00.000000000Z", finished: str = "0001-01-01T00:00:00Z") -> dict[str, Any]:
    return {**STATES[name], "StartedAt": started, "FinishedAt": finished}


def container(port: int = 8310, project: str = ow.PROJECT, status: str = "running") -> dict[str, Any]:
    env = [f"{key}={value}" for key, value in {**ow.COMPOSE_ENV, **ow.IMAGE_ENV}.items()]
    env += [f"{ow.SECRET_VARIABLE}={SYNTHETIC_SECRET}", "PATH=/usr/local/bin:/usr/bin:/bin", "LANG=C.UTF-8"]
    binding = [{"HostIp": "127.0.0.1", "HostPort": str(port)}]
    running = STATES[status]["Running"]
    return {
        "Id": SYNTHETIC_CONTAINER_ID,
        "Image": SYNTHETIC_IMAGE_ID,
        "State": {**state(status), "Health": {"Status": "healthy" if running else "unhealthy"}},
        "Config": {
            "Image": ow.IMAGE_REF,
            "Env": env,
            "ExposedPorts": {ow.CONTAINER_PORT: {}},
            "Labels": {
                "com.docker.compose.project": project,
                "com.docker.compose.service": ow.SERVICE,
                "com.docker.compose.project.working_dir": "/Users/someone/repo/ml/apps-audit/deployments/open-webui",
            },
        },
        "HostConfig": {"PortBindings": {ow.CONTAINER_PORT: copy.deepcopy(binding)}, "Privileged": False,
                       "PublishAllPorts": False, "NetworkMode": f"{project}_default"},
        "NetworkSettings": {"Ports": {ow.CONTAINER_PORT: copy.deepcopy(binding)} if running else {}},
        "Mounts": [{
            "Type": "volume", "Name": f"{project}_data", "Source": "/var/lib/docker/volumes/x/_data",
            "Destination": ow.DATA_TARGET, "Driver": "local", "Mode": "z", "RW": True, "Propagation": "",
        }],
    }


def image(architecture: str = "arm64") -> dict[str, Any]:
    return {
        "Id": SYNTHETIC_IMAGE_ID,
        "RepoTags": [f"{ow.REPOSITORY}:{ow.TAG}"],
        "RepoDigests": [f"{ow.REPOSITORY}@{ow.INDEX_DIGEST}"],
        "Architecture": architecture,
        "Os": "linux",
        "Config": {"Labels": {"org.opencontainers.image.revision": ow.SOURCE_REVISION}},
    }


def other_container(status: str = "running", writable: bool = True, project: str = "someone-else") -> dict[str, Any]:
    """A container of another project that mounts the Open WebUI volume."""
    return {
        "Id": OTHER_CONTAINER_ID,
        "State": state(status),
        "Config": {"Labels": {"com.docker.compose.project": project, "com.docker.compose.service": "tool"}},
        "Mounts": [{"Type": "volume", "Name": ow.volume_name(ow.PROJECT), "Destination": "/mnt", "RW": writable}],
    }


def inventory(**changes: Any) -> dict[str, Any]:
    """A synthetic store_probe inventory of the current schema; completeness is computed last."""
    report: dict[str, Any] = {
        "probe": "store_probe", "schema": sp.SCHEMA_VERSION, "root": "/data", "generated_utc": "2026-12-24T00:00:00Z",
        "python": "3.12.16", "sqlite_library": "3.46.1",
        "totals": {"files": 6, "bytes": 1000},
        "top_level": [{"name": "cache", "type": "dir"}, {"name": "uploads", "type": "dir"},
                      {"name": "vector_db", "type": "dir"}, {"name": "webui.db", "type": "file"}],
        "areas": {}, "files": [], "files_truncated": False,
        "sqlite": [{"path": "webui.db", "journal": "wal", "side_files": ["-shm", "-wal"], "open_mode": "ro",
                    "tables": {"chat": 1, "chat_message": 2, "user": 2}}],
        "symlinks_skipped": 0, "special_files_skipped": 0, "unreadable": [],
        "hashed_areas": ["uploads"], "summarized_areas": ["cache"],
    }
    report.update(changes)
    report["completeness"] = sp.assess_completeness(report)
    return report


def volume(project: str = ow.PROJECT) -> dict[str, Any]:
    return {
        "Name": f"{project}_data", "Driver": "local", "Mountpoint": "/var/lib/docker/volumes/x/_data",
        "CreatedAt": "2026-12-24T00:00:00Z", "Scope": "local",
        "Labels": {"com.docker.compose.project": project, "com.docker.compose.volume": "data"},
    }


def ok(stdout: str = "") -> dc.CommandResult:
    return dc.CommandResult(0, stdout, "")


def failed(stderr: str, code: int = 1) -> dc.CommandResult:
    return dc.CommandResult(code, "", stderr)


DAEMON_OFF = failed("Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?")


class FakeRunner:
    """Answers commands by the longest matching argv prefix; records every call and stdin text.

    An answer may be a list of results, given out one per call; the last one then repeats.
    """

    def __init__(self, table: list[tuple[tuple[str, ...], Any]]):
        self.table = [(prefix, list(answer) if isinstance(answer, list) else answer) for prefix, answer in table]
        self.calls: list[tuple[list[str], str | None]] = []

    def __call__(self, argv, timeout_s, input_text=None):  # noqa: ARG002
        argv = list(argv)
        self.calls.append((argv, input_text))
        matches = [(prefix, answer) for prefix, answer in self.table if tuple(argv[: len(prefix)]) == prefix]
        if not matches:
            raise AssertionError(f"unexpected command: {argv[:4]}")
        _, answer = max(matches, key=lambda match: len(match[0]))
        if isinstance(answer, list):
            return answer.pop(0) if len(answer) > 1 else answer[0]
        return answer


class FakeResponse:
    def __init__(self, status: int, body: bytes):
        self.status = status
        self._body = body

    def read(self, limit: int = -1) -> bytes:
        return self._body if limit < 0 else self._body[:limit]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    """Maps full URLs to (status, body bytes) or to an exception to raise."""

    def __init__(self, routes: dict[str, Any]):
        self.routes = routes
        self.calls: list[str] = []

    def open(self, request, timeout=None):  # noqa: ARG002
        url = request.full_url
        self.calls.append(url)
        outcome = self.routes[url]
        if isinstance(outcome, BaseException):
            raise outcome
        status, body = outcome
        if status >= 300:
            raise urllib.error.HTTPError(url, status, "synthetic", {}, io.BytesIO(body))
        return FakeResponse(status, body)


def healthy_routes(port: int = 8310, version: str = ow.APP_VERSION) -> dict[str, Any]:
    base = f"http://127.0.0.1:{port}"
    return {
        base + "/health": (200, b'{"status": true}'),
        base + "/health/db": (200, b'{"status": true}'),
        base + "/ready": (200, b'{"status": true}'),
        base + "/api/version": (200, ('{"version": "%s", "deployment_id": ""}' % version).encode()),
    }
