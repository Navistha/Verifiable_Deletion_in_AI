"""Open WebUI deployment checks for ML 1 (Python standard library only).

Candidate: Open WebUI v0.13.5, full image, as configured in open-webui/compose.yaml. This is a
proposed configuration, not a verified pin. The constants below must match compose.yaml;
test_openwebui_check.py fails if they drift apart.

Run from the repository root:
    python3 ml/apps-audit/deployments/openwebui_check.py preflight [--env-file PATH] [--disk-path PATH]
    python3 ml/apps-audit/deployments/openwebui_check.py health    [--port N]
    python3 ml/apps-audit/deployments/openwebui_check.py version   [--port N]
    python3 ml/apps-audit/deployments/openwebui_check.py identity  [--project NAME] [--port N] [--arch ARCH]
    python3 ml/apps-audit/deployments/openwebui_check.py inventory [--project NAME]
    python3 ml/apps-audit/deployments/openwebui_check.py evidence  --out DIR [--project NAME] [--port N] [--arch ARCH]
Add --json to print the JSON report instead of text.

preflight  before deploying: .env holds a usable secret and port, the port is free, disk space,
           Docker reachable, whether the image and volume already exist
health     GET /health, /health/db and /ready each answer {"status": true}
version    GET /api/version reports 0.13.5
identity   the container uses the candidate digest, Compose project, loopback port, named volume
           and settings
inventory  read-only listing of the data volume through a helper container (store_probe.py),
           with its completeness and whether the snapshot was live, quiesced or unknown
evidence   health, version, identity and inventory as sanitized JSON files with MANIFEST.sha256

Exit status: 0 passed (warnings allowed, such as a live snapshot); 1 a check failed; 2 invalid
usage or the evidence folder was refused; 3 something needed was unavailable (Docker off,
nothing deployed, app not answering, or the app state needed to classify a snapshot) and
nothing failed; 4 an observation was partial (the inventory could not read everything) and
nothing failed or was unavailable. Exit 0 means the checks passed, not that the evidence is
enough for a research claim: see `observation` in the inventory report and the runbook.

It never starts, stops or changes the deployment and never pulls an image. Only `inventory`
and `evidence` create a container: the read-only, network-less store-probe helper, which
Docker removes when it exits.
"""
from __future__ import annotations

import argparse
import dataclasses
import platform
import shutil
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

import deploycheck as dc
import store_probe as sp

HERE = Path(__file__).resolve().parent
DEPLOY_DIR = HERE / "open-webui"
COMPOSE_FILE = DEPLOY_DIR / "compose.yaml"
DEFAULT_ENV_FILE = DEPLOY_DIR / ".env"
PROBE_SCRIPT = HERE / "store_probe.py"

# Candidate image, checked on ghcr.io on 2026-12-24 (registry metadata only, nothing pulled).
REPOSITORY = "ghcr.io/open-webui/open-webui"
TAG = "v0.13.5"
INDEX_DIGEST = "sha256:e0dc5a8bf5c71cadf339d1e7b9408b357da75fb2854f82cad57a1609fadf2a22"
PLATFORM_DIGESTS = {
    "arm64": "sha256:25d838c7d9a8bfa6a2e58dafa9d7cfd788d9794dd1e19e43c3bbe466c5246498",
    "amd64": "sha256:ef26f62787fd9b350cf9f9554f20e8d0caf2d0e6f6c351d1558b24c98633986a",
}
IMAGE_REF = f"{REPOSITORY}:{TAG}@{INDEX_DIGEST}"
SOURCE_REVISION = "926f826eaef6179c092a936eede6c7363e425975"  # v0.13.5 release commit
APP_VERSION = "0.13.5"

PROJECT = "ml1-open-webui"
SERVICE = "open-webui"
CONTAINER_PORT = "8080/tcp"
HOST_IP = "127.0.0.1"
DEFAULT_HOST_PORT = 8310
PORT_BLOCK = (8300, 8399)  # ML 1 block assigned in infra/.env.example; the per-app port is provisional
PORT_VARIABLE = "ML1_OPEN_WEBUI_PORT"
SECRET_VARIABLE = "WEBUI_SECRET_KEY"
DATA_TARGET = "/app/backend/data"
VOLUME_KEY = "data"

# Settings compose.yaml gives the container. Names checked against the v0.13.5 source.
COMPOSE_ENV = {
    "OFFLINE_MODE": "true",
    "HF_HUB_OFFLINE": "1",
    "ENABLE_VERSION_UPDATE_CHECK": "false",
    "ENABLE_OLLAMA_API": "false",
    "ENABLE_OPENAI_API": "false",
    "VECTOR_DB": "chroma",
    "RAG_EMBEDDING_ENGINE": "",
    "RAG_EMBEDDING_MODEL": "sentence-transformers/all-MiniLM-L6-v2",
    "ENABLE_PERSISTENT_CONFIG": "false",
    "WEBUI_AUTH": "true",
    "ENABLE_SIGNUP": "false",
    "DEFAULT_USER_ROLE": "pending",
    "ENABLE_COMMUNITY_SHARING": "false",
    "ENABLE_WEB_SEARCH": "false",
    "ENABLE_IMAGE_GENERATION": "false",
    "ENABLE_GOOGLE_DRIVE_INTEGRATION": "false",
    "ENABLE_ONEDRIVE_INTEGRATION": "false",
    "ENABLE_OTEL": "false",
}
# Settings the image itself sets (read from its configuration on the registry).
IMAGE_ENV = {
    "PORT": "8080",
    "SCARF_NO_ANALYTICS": "true",
    "DO_NOT_TRACK": "true",
    "ANONYMIZED_TELEMETRY": "false",
    "USE_SLIM_DOCKER": "false",
    "WEBUI_BUILD_HASH": SOURCE_REVISION,
}

# Estimates from the read-only P02 investigation, to be replaced by measured values.
MIN_FREE_GIB = 11.0
RECOMMENDED_FREE_GIB = 15.0

# Where v0.13.5's source puts its stores inside the data volume (expectations, not observations).
EXPECTED_STORES = {
    "webui.db": ("file", "metadata database (SQLite): users, chats and chat_message rows, file records, knowledge"),
    "vector_db": ("dir", "vector store (embedded Chroma 1.5.9): chroma.sqlite3 plus one folder per segment"),
    "uploads": ("dir", "uploaded file bytes (STORAGE_PROVIDER=local)"),
    "cache": ("dir", "built-in models and caches copied from the image"),
}

HTTP_TIMEOUT_S = 5.0
DOCKER_TIMEOUT_S = 30.0
PROBE_TIMEOUT_S = 180.0
ENDPOINTS = (("health", "/health"), ("db health", "/health/db"), ("readiness", "/ready"))


@dataclasses.dataclass
class Deps:
    """Everything that touches the outside world, replaceable in tests."""

    run: dc.Runner = dc.run_command
    opener: Any = None
    port_probe: Callable[[int], bool] = dc.port_is_free
    disk_usage: Callable[[Path], Any] = shutil.disk_usage
    machine: Callable[[], str] = platform.machine


def native_architecture(machine: str) -> str:
    name = machine.lower()
    return {"aarch64": "arm64", "arm64": "arm64", "x86_64": "amd64", "amd64": "amd64"}.get(name, name)


def volume_name(project: str) -> str:
    return f"{project}_{VOLUME_KEY}"


def base_url(port: int) -> str:
    return f"http://{HOST_IP}:{port}"


def read_env_file(path: Path) -> tuple[dc.Check | None, dict[str, str]]:
    """Read the local .env. Returns (problem, values); values are never reported."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return dc.Check("env file", dc.FAIL, "env_missing",
                        "no .env next to compose.yaml; copy .env.example to .env and fill it in"), {}
    except OSError:
        return dc.Check("env file", dc.FAIL, "env_unreadable", ".env cannot be read"), {}
    try:
        return None, dc.parse_env_file(text)
    except dc.EnvFileError as exc:
        return dc.Check("env file", dc.FAIL, "env_malformed", f".env: {exc}"), {}


def resolve_port(raw_port: str | None, env_file: Path) -> tuple[dc.Check, int | None]:
    """--port, else ML1_OPEN_WEBUI_PORT from .env, else 8310 (as compose.yaml does)."""
    raw = raw_port
    if raw is None and env_file.exists():
        problem, values = read_env_file(env_file)
        if problem is None:
            raw = values.get(PORT_VARIABLE)
    return dc.check_host_port("host port", raw, DEFAULT_HOST_PORT, PORT_BLOCK)


def expected_identity(project: str, port: int, architecture: str) -> dc.ExpectedIdentity:
    return dc.ExpectedIdentity(
        image_ref=IMAGE_REF, repository=REPOSITORY, index_digest=INDEX_DIGEST,
        architecture=architecture, revision=SOURCE_REVISION, project=project, service=SERVICE,
        container_port=CONTAINER_PORT, host_ip=HOST_IP, host_port=port, data_target=DATA_TARGET,
        volume_name=volume_name(project), env_values={**COMPOSE_ENV, **IMAGE_ENV},
        secret_env=(SECRET_VARIABLE,),
    )


# ---------------------------------------------------------------- commands

def run_preflight(env_file: Path, raw_port: str | None, disk_path: Path, project: str, deps: Deps) -> list[dc.Check]:
    checks: list[dc.Check] = []
    problem, values = read_env_file(env_file)
    if problem:
        checks.append(problem)
    else:
        checks.append(dc.Check("env file", dc.PASS, "ok", ".env found (values not shown)"))
    checks.append(dc.check_secret("secret", values.get(SECRET_VARIABLE), SECRET_VARIABLE))
    port_check, port = dc.check_host_port(
        "host port", raw_port if raw_port is not None else values.get(PORT_VARIABLE), DEFAULT_HOST_PORT, PORT_BLOCK)
    checks.append(port_check)
    if port is not None:
        checks.append(dc.check_port_free("port free", port, deps.port_probe))
    checks.append(dc.check_disk("disk", disk_path, MIN_FREE_GIB, RECOMMENDED_FREE_GIB, deps.disk_usage))
    if not COMPOSE_FILE.is_file():
        checks.append(dc.Check("compose file", dc.FAIL, "compose_missing", "open-webui/compose.yaml is missing"))
    server = deps.run(["docker", "version", "--format", "{{.Server.Version}}"], DOCKER_TIMEOUT_S)
    version = dc.allowed(server.stdout.strip(), dc.VERSION_RE) if server.succeeded else None
    if not server.succeeded or version is None:
        if server.succeeded:
            checks.append(dc.Check("docker", dc.UNAVAILABLE, "daemon_not_running",
                                   "Docker is not reachable; is Docker Desktop running?"))
        else:
            checks.append(dc.docker_failure("docker", server, "asking Docker for its version"))
        return checks
    checks.append(dc.Check("docker", dc.PASS, "ok", f"Docker server {version}", {"server_version": version}))
    image = deps.run(["docker", "image", "inspect", "--format", "{{.Id}}", IMAGE_REF], DOCKER_TIMEOUT_S)
    if image.succeeded:
        checks.append(dc.Check("image", dc.PASS, "image_present", "candidate image already present; no pull needed"))
    elif dc.classify_docker_error(image.stderr) in ("image_missing", "not_found"):
        checks.append(dc.Check("image", dc.WARN, "image_missing",
                               "candidate image not present; the first start pulls about 1.48 GB (arm64, compressed)"))
    else:
        checks.append(dc.docker_failure("image", image, "inspecting the candidate image"))
    volume = deps.run(["docker", "volume", "inspect", "--format", "{{.Name}}", volume_name(project)], DOCKER_TIMEOUT_S)
    if volume.succeeded:
        checks.append(dc.Check("volume", dc.WARN, "volume_exists",
                               f"volume {volume_name(project)} already exists: not a fresh instance (use a new project name)"))
    elif dc.classify_docker_error(volume.stderr) in ("volume_missing", "not_found"):
        checks.append(dc.Check("volume", dc.PASS, "fresh", f"no volume {volume_name(project)} yet: a fresh instance"))
    else:
        checks.append(dc.docker_failure("volume", volume, "inspecting the volume"))
    return checks


def run_health(port: int, deps: Deps) -> list[dc.Check]:
    url = base_url(port)
    return [dc.check_status_true(name, f"{path} endpoint", dc.get_json(url + path, HTTP_TIMEOUT_S, deps.opener))
            for name, path in ENDPOINTS]


def run_version(port: int, deps: Deps) -> list[dc.Check]:
    answer = dc.get_json(base_url(port) + "/api/version", HTTP_TIMEOUT_S, deps.opener)
    return [dc.check_version("version", answer, APP_VERSION)]


def run_identity(project: str, port: int, architecture: str, deps: Deps) -> list[dc.Check]:
    found, container_id = dc.find_container("container", project, SERVICE, deps.run, DOCKER_TIMEOUT_S)
    if container_id is None:
        return [found]
    checks = [found]
    inspected, container = dc.docker_inspect("container inspect", "container", container_id, deps.run, DOCKER_TIMEOUT_S)
    if container is None:
        return checks + [inspected]
    image_id = dc.allowed(container.get("Image"), dc.DIGEST_RE)
    if image_id is None:
        return checks + [dc.Check("image inspect", dc.FAIL, "unparseable_output", "container has no image id")]
    inspected_image, image = dc.docker_inspect("image inspect", "image", image_id, deps.run, DOCKER_TIMEOUT_S)
    if image is None:
        return checks + [inspected_image]
    checks.append(dc.verify_identity("identity", container, image, expected_identity(project, port, architecture)))
    inspected_volume, volume = dc.docker_inspect("volume inspect", "volume", volume_name(project), deps.run, DOCKER_TIMEOUT_S)
    checks.append(dc.verify_volume("volume", volume, volume_name(project), project) if volume is not None else inspected_volume)
    return checks


def expected_store_checks(inventory: dict[str, Any], assessment: dict[str, Any]) -> list[dc.Check]:
    """Compare the top of the volume with the source's expectations.

    A store that is not there is a finding only if the top of the volume was listed; otherwise
    it was not observed, which says nothing about whether it exists.
    """
    top = inventory.get("top_level")
    present = {entry.get("name"): entry.get("type") for entry in top if isinstance(entry, dict)} if isinstance(top, list) else {}
    unreadable = inventory.get("unreadable") if isinstance(inventory.get("unreadable"), list) else []
    root_listed = (not any(issue.get("field") == "top_level" for issue in assessment["issues"])
                   and not any(isinstance(entry, dict) and entry.get("path") == "." for entry in unreadable))
    checks = []
    for name, (kind, meaning) in EXPECTED_STORES.items():
        if present.get(name) == kind:
            checks.append(dc.Check(f"store {name}", dc.PASS, "present", f"{name} present: {meaning}"))
        elif root_listed:
            checks.append(dc.Check(f"store {name}", dc.WARN, "expected_store_missing",
                                   f"{name} ({kind}) not found; the source says: {meaning}"))
        else:
            checks.append(dc.Check(f"store {name}", dc.PARTIAL, "not_observed",
                                   f"{name} not observed: the top of the volume could not be listed"))
    return checks


# ---------------------------------------------------------------- snapshot state

SNAPSHOT_LIMITS = (
    "Only containers known to this Docker engine were checked, once before and once after the probe. "
    "Processes outside Docker's container list (for example inside the Docker Desktop VM, or another engine "
    "using the same storage) cannot be seen, and a container created, run and removed between the two checks "
    "would not be seen."
)


@dataclasses.dataclass
class WriterObservation:
    """Who could write to the data volume at one moment, as Docker reports it."""

    problems: list[dc.Check]  # Docker errors or ambiguity, passed on as checks
    app: str  # absent, stopped, live, transitional or unknown
    users: list[dict[str, Any]] | None  # containers mounting the volume; None if Docker could not say
    fingerprint: tuple[Any, ...] | None  # None if anything is unknown

    @property
    def state(self) -> str:
        """quiesced, live or unknown. Not confirmed stopped is never taken as quiesced."""
        if self.app in ("unknown", "transitional") or self.users is None:
            return "unknown"
        writers = [user for user in self.users if user["writable"]]
        if self.app == "live" or any(user["activity"] == "live" for user in writers):
            return "live"
        if any(user["activity"] != "stopped" for user in writers):
            return "unknown"
        return "quiesced"

    def record(self) -> dict[str, Any]:
        return {"app_container": self.app, "volume_users": self.users}


def observe_writers(project: str, phase: str, deps: Deps) -> WriterObservation:
    problems: list[dc.Check] = []
    app_fingerprint = None
    found, container_id = dc.find_container(f"app container ({phase})", project, SERVICE, deps.run, DOCKER_TIMEOUT_S)
    if container_id is not None:
        inspected, container = dc.docker_inspect(f"app container inspect ({phase})", "container", container_id,
                                                 deps.run, DOCKER_TIMEOUT_S)
        if container is None:
            problems.append(inspected)
            app = "unknown"
        else:
            app = dc.container_activity(container.get("State"))
            app_fingerprint = dc.activity_fingerprint(container)
    elif found.code == "not_deployed":
        app = "absent"
    else:  # Docker error, unparseable answer or more than one matching container
        problems.append(found)
        app = "unknown"
    users_check, users, users_fingerprint = dc.volume_users(f"volume users ({phase})", volume_name(project),
                                                            deps.run, DOCKER_TIMEOUT_S)
    if users is None:
        problems.append(users_check)
    fingerprint = None if app == "unknown" or users is None else (app, app_fingerprint, users_fingerprint)
    return WriterObservation(problems, app, users, fingerprint)


def classify_snapshot(before: WriterObservation, after: WriterObservation) -> tuple[str, str]:
    """(state, reason) for the probe that ran between two observations."""
    states = {before.state, after.state}
    if "unknown" in states:
        if before.problems or after.problems:
            return "unknown", "state_not_observed"
        if "transitional" in {before.app, after.app} or any(
                user["activity"] == "transitional" for obs in (before, after) for user in obs.users or []):
            return "unknown", "transitional_state"
        return "unknown", "unrecognized_state"
    if "live" in states:
        return "live", "writer_active"
    if before.fingerprint != after.fingerprint:
        return "unknown", "changed_during_probe"
    return "quiesced", "no_active_writer"


SNAPSHOT_MESSAGES = {
    "no_active_writer": "quiesced snapshot: before and after the probe, no container could write to the volume "
                        "while running, paused or restarting (as far as Docker shows)",
    "writer_active": "live snapshot: a container that can write to the volume was running, paused or restarting; "
                     "counts may be inconsistent",
    "state_not_observed": "snapshot state unknown: Docker could not say which containers use the volume",
    "transitional_state": "snapshot state unknown: a container was being removed or is dead; run again later",
    "unrecognized_state": "snapshot state unknown: a container state was missing, contradictory or unrecognized",
    "changed_during_probe": "snapshot state unknown: a container using the volume changed state during the probe",
}


def snapshot_check(state: str, reason: str) -> dc.Check:
    status = {"quiesced": dc.PASS, "live": dc.WARN}.get(state, dc.UNAVAILABLE)
    code = {"quiesced": "quiesced", "live": "live_snapshot"}.get(state, "snapshot_unknown")
    return dc.Check("snapshot", status, code, SNAPSHOT_MESSAGES[reason], {"state": state, "reason": reason})


# ---------------------------------------------------------------- inventory

def completeness_check(assessment: dict[str, Any]) -> dc.Check:
    details = {"status": assessment["status"], "issue_counts": assessment["issue_counts"]}
    if assessment["status"] == "complete":
        return dc.Check("inventory completeness", dc.PASS, "complete", "every entry the inventory covers was read", details)
    if assessment["status"] == "partial":
        counts = ", ".join(f"{count} {kind}" for kind, count in assessment["issue_counts"].items())
        return dc.Check("inventory completeness", dc.PARTIAL, "partial",
                        f"partial inventory ({counts}); stores named in the issues were not fully read, "
                        "so nothing missing from them may be taken as absent", details)
    return dc.Check("inventory completeness", dc.FAIL, "inventory_unusable",
                    "the probe output is not a store_probe inventory of the expected schema", details)


def absence_claims(completeness: str, snapshot: str, assessment: dict[str, Any]) -> dict[str, Any]:
    """Whether this inventory may support "X is not stored here". Identity is checked separately."""
    reasons = []
    if completeness != "complete":
        reasons.append(f"inventory {completeness}")
    if snapshot != "quiesced":
        reasons.append(f"snapshot {snapshot}")
    return {
        "supported": not reasons,
        "reasons": reasons,
        "scope": "files, SQLite tables and Chroma collections in the itemized areas of this volume, as listed "
                 "through Docker; the deployment identity must pass separately",
        "not_itemized_areas": assessment.get("not_itemized_areas", []),
    }


def run_inventory(project: str, deps: Deps) -> tuple[list[dc.Check], dict[str, Any]]:
    """Inventory the data volume and say how far the result can be trusted.

    Returns (checks, record). record holds `observation` (completeness complete, partial or
    unavailable; snapshot quiesced, live or unknown; absence_claims), the recomputed
    `completeness`, the `snapshot` basis and the probe's `inventory` (None if it did not run).
    """
    unavailable = {"status": "unavailable", "issue_counts": {}, "issues": [], "issues_truncated": False,
                   "not_itemized_areas": []}

    def result(assessment: dict[str, Any], snapshot: dict[str, Any], inventory: dict[str, Any] | None) -> dict[str, Any]:
        observation = {"completeness": assessment["status"], "snapshot": snapshot["state"],
                       "absence_claims": absence_claims(assessment["status"], snapshot["state"], assessment)}
        return {"observation": observation, "completeness": assessment, "snapshot": snapshot, "inventory": inventory}

    not_taken = {"state": "unknown", "reason": "no_inventory", "before_probe": None, "after_probe": None,
                 "limits": SNAPSHOT_LIMITS}
    inspected, volume = dc.docker_inspect("volume inspect", "volume", volume_name(project), deps.run, DOCKER_TIMEOUT_S)
    if volume is None:
        return [inspected], result(unavailable, not_taken, None)
    volume_check = dc.verify_volume("volume", volume, volume_name(project), project)
    if volume_check.status != dc.PASS:
        return [volume_check], result(unavailable, not_taken, None)
    checks = [volume_check]
    try:
        probe_source = PROBE_SCRIPT.read_text(encoding="utf-8")
    except OSError:
        return checks + [dc.Check("store probe", dc.FAIL, "probe_missing", "store_probe.py cannot be read")], \
            result(unavailable, not_taken, None)

    before = observe_writers(project, "before probe", deps)
    checks.extend(before.problems)
    probed, inventory = dc.run_store_probe("store probe", IMAGE_REF, volume_name(project), probe_source, deps.run, PROBE_TIMEOUT_S)
    checks.append(probed)
    if inventory is None:
        checks.append(dc.Check("inventory completeness", dc.UNAVAILABLE, "no_inventory", "no inventory was obtained"))
        return checks, result(unavailable, {**not_taken, "before_probe": before.record()}, None)
    after = observe_writers(project, "after probe", deps)
    checks.extend(after.problems)

    # Recomputed from the fields, not trusted. A differing self-report means the output did
    # not come from this version of store_probe.py, so it is at best partial.
    assessment = sp.assess_completeness(inventory)
    reported = inventory.get("completeness")
    if assessment["status"] != "unavailable" and (not isinstance(reported, dict) or reported.get("status") != assessment["status"]):
        if len(assessment["issues"]) < sp.ISSUE_LIST_LIMIT:
            assessment["issues"].append({"kind": "self_report_mismatch"})
        else:
            assessment["issues_truncated"] = True
        assessment["issue_counts"] = dict(sorted({**assessment["issue_counts"], "self_report_mismatch": 1}.items()))
        assessment["status"] = "partial"
    checks.append(completeness_check(assessment))
    state, reason = classify_snapshot(before, after)
    checks.append(snapshot_check(state, reason))
    if assessment["status"] != "unavailable":
        checks.extend(expected_store_checks(inventory, assessment))
    snapshot = {"state": state, "reason": reason, "before_probe": before.record(), "after_probe": after.record(),
                "limits": SNAPSHOT_LIMITS}
    return checks, result(assessment, snapshot, inventory)


def tool_record(deps: Deps) -> dict[str, Any]:
    """Who and what produced the evidence: versions and checksums, never raw command output."""
    record: dict[str, Any] = {
        "tool": "openwebui_check",
        "host": {"system": dc.shown(platform.system(), dc.WORD_RE), "machine": dc.shown(deps.machine(), dc.WORD_RE),
                 "python": platform.python_version()},
        "sha256": {
            "compose.yaml": dc.sha256_file(COMPOSE_FILE),
            "openwebui_check.py": dc.sha256_file(Path(__file__)),
            "deploycheck.py": dc.sha256_file(HERE / "deploycheck.py"),
            "store_probe.py": dc.sha256_file(PROBE_SCRIPT),
        },
    }
    versions = deps.run(["docker", "version", "--format", "{{.Client.Version}} {{.Server.Version}}"], DOCKER_TIMEOUT_S)
    parts = versions.stdout.split() if versions.succeeded else []
    record["docker"] = {
        "client": dc.allowed(parts[0], dc.VERSION_RE) if len(parts) > 0 else None,
        "server": dc.allowed(parts[1], dc.VERSION_RE) if len(parts) > 1 else None,
    }
    commit = deps.run(["git", "-C", str(HERE), "rev-parse", "HEAD"], DOCKER_TIMEOUT_S)
    status = deps.run(["git", "-C", str(HERE), "status", "--porcelain", "--", "."], DOCKER_TIMEOUT_S)
    record["git"] = {
        "commit": dc.allowed(commit.stdout.strip(), dc.COMMIT_RE) if commit.succeeded else None,
        "deployments_folder_clean": (status.stdout.strip() == "") if status.succeeded else None,
    }
    return record


def candidate_record(project: str, port: int, architecture: str) -> dict[str, Any]:
    return {
        "status": "candidate (proposed configuration, not a verified pin)",
        "image": IMAGE_REF, "index_digest": INDEX_DIGEST, "platform_digests": PLATFORM_DIGESTS,
        "source_revision": SOURCE_REVISION, "app_version": APP_VERSION, "project": project,
        "service": SERVICE, "host": f"{HOST_IP}:{port}", "volume": volume_name(project),
        "expected_architecture": architecture,
    }


def run_evidence(out: Path, project: str, port: int, architecture: str, env_file: Path, deps: Deps,
                 repo_root: Path | None) -> tuple[list[dc.Check], Path]:
    if repo_root is None:
        raise dc.OutputRefused("cannot determine repository root; refusing to write evidence")
    out_dir = dc.resolve_output_dir(out, repo_root)  # raises OutputRefused before anything runs
    forbidden = []
    if env_file.exists():
        problem, values = read_env_file(env_file)
        if problem is None and values.get(SECRET_VARIABLE):
            forbidden.append(values[SECRET_VARIABLE])
    started = dc.utc_now()
    health = run_health(port, deps)
    version = run_version(port, deps)
    identity = run_identity(project, port, architecture, deps)
    inventory_checks, inventory_record = run_inventory(project, deps)
    all_checks = health + version + identity + inventory_checks
    documents = {
        "summary.json": {
            "schema": 1, "started_utc": started, "finished_utc": dc.utc_now(),
            "overall": dc.overall_status(all_checks),
            "candidate": candidate_record(project, port, architecture),
            "producer": tool_record(deps),
            "checks": [check.to_dict() for check in all_checks],
            "inventory_observation": inventory_record["observation"],
            "note": "Observations from this run only. Expectations from source are in the runbook. A run that "
                    "finished is not complete evidence: see inventory_observation and the runbook.",
        },
        "health.json": {"checks": [check.to_dict() for check in health]},
        "version.json": {"checks": [check.to_dict() for check in version]},
        "identity.json": {"checks": [check.to_dict() for check in identity]},
        "inventory.json": {"checks": [check.to_dict() for check in inventory_checks], **inventory_record},
    }
    dc.write_evidence(out_dir, documents, forbidden)
    return all_checks, out_dir


# ---------------------------------------------------------------- output and arguments

def render_text(command: str, checks: Sequence[dc.Check]) -> str:
    lines = [f"Open WebUI {command} (candidate {TAG}, {INDEX_DIGEST[:19]}...)"]
    for check in checks:
        lines.append(f"  [{check.status.upper():11}] {check.name}: {check.message}")
    lines.append(f"Overall: {dc.overall_status(checks)}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="print the JSON report")
    port = argparse.ArgumentParser(add_help=False)
    port.add_argument("--port", help=f"host port (default: {PORT_VARIABLE} in .env, else {DEFAULT_HOST_PORT})")
    port.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE, help="local settings file (default: open-webui/.env)")
    project = argparse.ArgumentParser(add_help=False)
    project.add_argument("--project", default=PROJECT, help=f"Compose project name (default: {PROJECT})")
    arch = argparse.ArgumentParser(add_help=False)
    arch.add_argument("--arch", help="expected image architecture, arm64 or amd64 (default: this machine's)")

    parser = argparse.ArgumentParser(description="Read-only checks for the ML 1 Open WebUI candidate deployment.")
    sub = parser.add_subparsers(dest="command", required=True)
    preflight = sub.add_parser("preflight", parents=[common, port, project], help="check readiness before deploying")
    preflight.add_argument("--disk-path", type=Path, default=Path.home(),
                           help="a folder on the disk that holds Docker's data (default: your home folder)")
    sub.add_parser("health", parents=[common, port], help="check /health, /health/db and /ready")
    sub.add_parser("version", parents=[common, port], help="check /api/version")
    sub.add_parser("identity", parents=[common, port, project, arch], help="check the running deployment's identity")
    sub.add_parser("inventory", parents=[common, project], help="read-only listing of the data volume")
    evidence = sub.add_parser("evidence", parents=[common, port, project, arch], help="write sanitized evidence files")
    evidence.add_argument("--out", type=Path, required=True,
                          help="new or empty folder outside the repository, or under shared/")
    return parser


def main(argv: Sequence[str] | None = None, deps: Deps | None = None) -> int:
    deps = deps or Deps()
    args = build_parser().parse_args(argv)
    if hasattr(args, "project") and not dc.allowed(args.project, dc.NAME_RE):
        print("openwebui_check: --project may hold letters, digits, '_', '.' and '-' only", file=sys.stderr)
        return dc.EXIT_USAGE
    architecture = native_architecture(getattr(args, "arch", None) or deps.machine())
    report: dict[str, Any] = {"tool": "openwebui_check", "command": args.command, "generated_utc": dc.utc_now()}

    if args.command == "preflight":
        checks = run_preflight(args.env_file, args.port, args.disk_path, args.project, deps)
    elif args.command == "inventory":
        checks, inventory_record = run_inventory(args.project, deps)
        report.update(inventory_record)
    else:
        port_check, port = resolve_port(args.port, args.env_file)
        if port is None:
            checks = [port_check]
        elif args.command == "health":
            checks = run_health(port, deps)
        elif args.command == "version":
            checks = run_version(port, deps)
        elif args.command == "identity":
            checks = run_identity(args.project, port, architecture, deps)
        else:
            try:
                checks, out_dir = run_evidence(args.out, args.project, port, architecture, args.env_file, deps,
                                               dc.find_repo_root(HERE))
            except dc.OutputRefused as exc:
                print(f"openwebui_check: evidence folder refused: {exc}", file=sys.stderr)
                return dc.EXIT_USAGE
            except dc.UnsafeEvidence as exc:
                print(f"openwebui_check: nothing written: {exc}", file=sys.stderr)
                return dc.EXIT_FAIL
            report["evidence_folder"] = dc.sanitize_text(str(out_dir))

    report["overall"] = dc.overall_status(checks)
    report["checks"] = [check.to_dict() for check in checks]
    if args.json:
        text = dc.sanitize_text(dc.render_json(report))
        dc.assert_clean(text)
        sys.stdout.write(text)
    else:
        print(dc.sanitize_text(render_text(args.command, checks)))
        if "observation" in report:
            observation = report["observation"]
            supported = "yes" if observation["absence_claims"]["supported"] else "no"
            print(f"Inventory: {observation['completeness']}; snapshot: {observation['snapshot']}; "
                  f"supports absence claims: {supported}")
        if "evidence_folder" in report:
            print(f"Evidence written to {report['evidence_folder']}")
    return dc.exit_code(checks)


if __name__ == "__main__":
    sys.exit(main())
