"""Disposable functional integration checker: Open WebUI v0.13.5 <-> local gtr-t5-base (P08b v4).

Python 3.11 standard library only. Strictly functional embedding compatibility:
- Refuses existing pilot projects/volumes/ports (ml1-open-webui, p05a, p05f, p02, 8310-8317).
- Reuses deploycheck.py, openwebui_check.py, and openwebui_seed.py verification helpers
  without weakening deploycheck's ability to audit stopped historical containers.
- Requires valid pre-creation resource-absence freshness evidence (--freshness-report from
  --check-absent-only) BEFORE sending any application mutation, validating schema version,
  project/volume/network identity, all four unique absence checks (zero counts), timezone-aware
  UTC timestamps (checked_utc <= volume.CreatedAt <= run_time + 5s, lead <= 1800s default to
  prevent stale reuse). Missing or invalid freshness evidence => 0 mutations.
- Verifies running, healthy, non-paused, non-restarting, non-dead, non-OOMKilled disposable
  container/image/volume identity, exact live loopback publication 127.0.0.1:<port>:8080/tcp,
  single writable mount of the exact expected volume, and exclusive volume ownership.
- Strictly GET and POST only (NO DELETE, PUT, or PATCH requests).
- Uses newly generated harmless synthetic sentences only (zero experimental canaries/seeds).
- Requires distinct nonempty file IDs, bounded processing completion with zero error,
  authenticated ownership, hash agreement, strict retrieval response validation (nonempty
  chunk IDs, dict metadata, equal array lengths, finite numeric distances, no foreign
  file_id, no cross-document contamination), fresh dedicated endpoint JSONL logs read only
  through complete newline-terminated lines, unique nonempty request_id within and across
  the entire run, declared CPU/float32/512/normalization readiness checks, endpoint output
  dimension (768) distinct from stored vector dimension, and honest observed batching.
- Preserves distinct outcome classes: confirmed failure (exit 1) always takes precedence
  over bounded timeout / missing log evidence (exit 3).
- Explicitly records that Open WebUI v0.13.5 does not send ML1 correlation headers, so
  phase-to-event linkage is temporal/byte-offset association on a dedicated sequential log,
  not independently proven per-request correlation.
- Never retries uncertain mutating requests automatically. Never prints or stores secrets,
  bearer tokens, document text, or raw vectors.

Exit codes:
  0  passed (all identity, freshness, ingestion, retrieval, and endpoint-log checks passed)
  1  failed (identity/freshness failure, API/processing/retrieval failure, or invalid log proof)
  2  refused (invalid target, non-local URL, missing --freshness-report, non-fresh log, existing out)
  3  incomplete (bounded processing wait or missing complete log events timed out, zero failures)
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import datetime
import hashlib
import http.client
import json
import math
from pathlib import Path
import re
import secrets
import sys
import time
from typing import Any, Callable
from urllib.parse import urlparse
import uuid

HERE = Path(__file__).resolve().parent
DEPLOYMENTS_DIR = HERE.parent
if str(DEPLOYMENTS_DIR) not in sys.path:
    sys.path.insert(0, str(DEPLOYMENTS_DIR))

import deploycheck as dc  # noqa: E402
import openwebui_check as ow  # noqa: E402
import openwebui_seed as seed  # noqa: E402

ALLOWED_METHODS = frozenset({"GET", "POST"})
FORBIDDEN_PROJECT_SUBSTRINGS = ("ml1-open-webui", "p05a", "p05f", "p02")
PILOT_VOLUME_NAMES = frozenset({
    "ml1-open-webui_data",
    "ml1-open-webui-p05f-c_data",
    "ml1-open-webui-p05f-d_data",
    "ml1-open-webui-p05f-d1_data",
})
RESERVED_PILOT_PORTS = frozenset(range(8310, 8318))
EXPECTED_ENGINE = "openai"
EXPECTED_MODEL = "sentence-transformers/gtr-t5-base"
EXPECTED_MODEL_REVISION = "9801579ce813fb37541e6098dffd17959fffcd6e"
EXPECTED_DIM = 768
EXPECTED_DEVICE = "cpu"
EXPECTED_DTYPE = "float32"
EXPECTED_MAX_SEQ_LENGTH = 512
EXPECTED_NORMALIZATION = "l2_normalized_by_pipeline_and_encode"
EXPECTED_PROVENANCE = "matched_recorded_hf_lfs_digests"
EXPECTED_BATCH_SIZE_CFG = "8"
EXPECTED_PORT_BLOCK = range(8300, 8400)
FILE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
CHUNK_ID_RE = re.compile(r"^\S{1,256}$")
DEFAULT_EMBED_BASE_URL = "http://host.docker.internal:8340/v1"
DEFAULT_MAX_FRESHNESS_LEAD_S = 1800.0  # 30 min max pre-creation gap (blocks stale reuse, allows staging)
MAX_CLOCK_SKEW_S = 5.0
EXPECTED_FRESHNESS_CHECKS = frozenset({
    "project_containers_absent",
    "volume_absent",
    "volume_users_absent",
    "network_absent",
})

ATTRIBUTION_METHOD = "temporal_window_only_not_correlation_header"
ATTRIBUTION_LIMITATION = (
    "Open WebUI v0.13.5 does not forward ML1 request-correlation headers to the embedding "
    "endpoint. Events are associated with ingestion and query phases by non-overlapping "
    "newline-terminated byte offsets on a dedicated fresh log during single-client sequential "
    "execution; this is temporal association, not independently proven per-request attribution."
)

# Integration compose environment matching compose.embeddings-integration.yaml exactly.
INTEGRATION_COMPOSE_ENV: dict[str, str] = {
    "OFFLINE_MODE": "true",
    "HF_HUB_OFFLINE": "1",
    "ENABLE_VERSION_UPDATE_CHECK": "false",
    "ENABLE_OLLAMA_API": "false",
    "ENABLE_OPENAI_API": "false",
    "VECTOR_DB": "chroma",
    "RAG_EMBEDDING_ENGINE": EXPECTED_ENGINE,
    "RAG_EMBEDDING_MODEL": EXPECTED_MODEL,
    "RAG_EMBEDDING_BATCH_SIZE": EXPECTED_BATCH_SIZE_CFG,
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

# Newly generated harmless functional-integration texts (zero pilot canaries or seeds).
INTEGRATION_DOCS: tuple[dict[str, str], ...] = (
    {
        "doc_key": "astronomy",
        "filename": "p08b_int_astronomy_note.txt",
        "title": "Observatory Dome Calibration Note",
        "required_phrase": "bronze rail cleaned every Tuesday",
        "text": (
            "The rooftop refractor dome rotates along a bronze rail cleaned every Tuesday. "
            "Brass counterweight plates keep the optical tube balanced during twilight alignment."
        ),
        "query": "rooftop refractor dome bronze rail counterweight",
    },
    {
        "doc_key": "bakery",
        "filename": "p08b_int_bakery_note.txt",
        "title": "Hearth Oven Flour Log",
        "required_phrase": "cool cedar shelf beside linen proofing baskets",
        "text": (
            "Rye starter jars rest on the cool cedar shelf beside linen proofing baskets. "
            "Deck stone temperature stabilizes after steam vents clear before dawn."
        ),
        "query": "rye starter cedar shelf linen proofing baskets",
    },
)


@dataclass(frozen=True)
class IntegrationConfig:
    project: str
    volume: str
    owui_port: int
    embed_base_url: str
    embed_log_path: Path
    out_path: Path
    expected_model: str = EXPECTED_MODEL
    expected_revision: str = EXPECTED_MODEL_REVISION
    expected_dim: int = EXPECTED_DIM
    expected_device: str = EXPECTED_DEVICE
    expected_dtype: str = EXPECTED_DTYPE
    expected_max_seq_length: int = EXPECTED_MAX_SEQ_LENGTH
    http_timeout_s: float = 60.0
    process_poll_limit_s: float = 60.0
    process_poll_interval_s: float = 0.5
    log_flush_wait_s: float = 5.0
    log_flush_interval_s: float = 0.1
    max_freshness_lead_s: float = DEFAULT_MAX_FRESHNESS_LEAD_S
    require_fresh_log: bool = True
    require_distances: bool = True


def _parse_utc_timestamp(raw: Any) -> datetime.datetime | None:
    """Parse a timezone-aware ISO-8601 timestamp into UTC; reject naive or malformed values."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return None
    return dt.astimezone(datetime.timezone.utc)


def validate_freshness_evidence(
    freshness_evidence: Any,
    *,
    project: str,
    volume: str,
    volume_created_at: str | None,
    reference_utc: datetime.datetime | None = None,
    max_lead_s: float = DEFAULT_MAX_FRESHNESS_LEAD_S,
) -> tuple[bool, list[str], dict[str, Any]]:
    """Strictly validate pre-creation resource-absence freshness evidence against volume creation."""
    errors: list[str] = []
    if not _is_finite_number(max_lead_s) or float(max_lead_s) <= 0.0:
        return False, ["invalid_max_freshness_lead_s"], {}
    max_lead_f = float(max_lead_s)
    if freshness_evidence is None:
        return False, ["freshness_evidence_missing"], {}
    if not isinstance(freshness_evidence, dict):
        return False, ["freshness_evidence_not_dict"], {}

    sv = freshness_evidence.get("schema_version")
    if not _is_strict_int(sv) or sv != 1:
        errors.append("freshness_schema_invalid")
    if freshness_evidence.get("project") != project:
        errors.append("freshness_project_mismatch")
    if freshness_evidence.get("volume") != volume:
        errors.append("freshness_volume_mismatch")
    expected_net = f"{project}_default"
    if freshness_evidence.get("network") != expected_net:
        errors.append("freshness_network_mismatch")
    if freshness_evidence.get("all_absent") is not True:
        errors.append("freshness_all_absent_not_true")
    ev_errors = freshness_evidence.get("errors")
    if not isinstance(ev_errors, list) or ev_errors != []:
        errors.append("freshness_errors_nonempty")

    checks_raw = freshness_evidence.get("checks")
    seen_names: set[str] = set()
    if not isinstance(checks_raw, list):
        errors.append("freshness_checks_not_list")
    else:
        for entry in checks_raw:
            if not isinstance(entry, dict):
                errors.append("freshness_check_entry_malformed")
                continue
            cname = entry.get("check")
            if not isinstance(cname, str) or not cname:
                errors.append("freshness_check_name_invalid")
                continue
            if cname in seen_names:
                errors.append(f"freshness_duplicate_check:{cname}")
                continue
            seen_names.add(cname)
            if cname not in EXPECTED_FRESHNESS_CHECKS:
                errors.append(f"freshness_unexpected_check:{cname}")
                continue
            if entry.get("ok") is not True:
                errors.append(f"freshness_check_failed:{cname}")
            if cname in ("project_containers_absent", "volume_users_absent"):
                cnt = entry.get("count")
                if not _is_strict_int(cnt):
                    errors.append(f"freshness_count_invalid:{cname}")
                elif cnt != 0:
                    errors.append(f"freshness_nonzero_count:{cname}")
            elif cname == "network_absent":
                if entry.get("network") != expected_net:
                    errors.append("freshness_network_check_mismatch")
            elif cname == "volume_absent" and "count" in entry:
                cnt = entry.get("count")
                if not _is_strict_int(cnt) or cnt != 0:
                    errors.append("freshness_nonzero_count:volume_absent")
        for missing_name in sorted(EXPECTED_FRESHNESS_CHECKS - seen_names):
            errors.append(f"freshness_missing_check:{missing_name}")

    checked_dt = _parse_utc_timestamp(freshness_evidence.get("checked_utc"))
    if checked_dt is None:
        errors.append("freshness_checked_utc_invalid")
    vol_dt = _parse_utc_timestamp(volume_created_at)
    if vol_dt is None:
        errors.append("freshness_volume_created_at_invalid")

    ref_dt = (
        datetime.datetime.now(datetime.timezone.utc)
        if reference_utc is None
        else reference_utc.astimezone(datetime.timezone.utc)
        if reference_utc.tzinfo is not None and reference_utc.utcoffset() is not None
        else None
    )
    if ref_dt is None:
        errors.append("reference_utc_invalid")

    lead_time_s: float | None = None
    if checked_dt is not None and ref_dt is not None:
        if (checked_dt - ref_dt).total_seconds() > MAX_CLOCK_SKEW_S:
            errors.append("freshness_checked_in_future")
    if vol_dt is not None and ref_dt is not None:
        if (vol_dt - ref_dt).total_seconds() > MAX_CLOCK_SKEW_S:
            errors.append("volume_created_in_future")
    if checked_dt is not None and vol_dt is not None:
        lead_time_s = round((vol_dt - checked_dt).total_seconds(), 3)
        if checked_dt > vol_dt:
            errors.append("freshness_checked_after_volume_created")
        elif lead_time_s > max_lead_f:
            errors.append("freshness_evidence_stale")

    details = {
        "schema_version": sv if _is_strict_int(sv) else None,
        "checked_utc": checked_dt.strftime("%Y-%m-%dT%H:%M:%SZ") if checked_dt is not None else None,
        "volume_created_at": vol_dt.strftime("%Y-%m-%dT%H:%M:%SZ") if vol_dt is not None else None,
        "lead_time_s": lead_time_s,
        "max_freshness_lead_s": max_lead_f,
        "validated_checks_count": len(seen_names & EXPECTED_FRESHNESS_CHECKS),
    }
    return (not errors), errors, details


def _is_strict_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_finite_number(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))


def verify_isolated_target(project: str, volume: str, owui_port: int) -> list[str]:
    """Fail closed if project, volume, or host port could collide with existing pilot resources."""
    errors: list[str] = []
    proj_low = project.strip().lower()
    vol_low = volume.strip().lower()
    if not proj_low or any(tok in proj_low for tok in FORBIDDEN_PROJECT_SUBSTRINGS):
        errors.append("forbidden_or_empty_project")
    if not vol_low or any(tok in vol_low for tok in FORBIDDEN_PROJECT_SUBSTRINGS):
        errors.append("forbidden_or_empty_volume")
    if vol_low in PILOT_VOLUME_NAMES:
        errors.append("pilot_volume_forbidden")
    if not proj_low.startswith("ml1-owui-embed-int"):
        errors.append("project_must_use_ml1_owui_embed_int_prefix")
    if not vol_low.startswith(f"{proj_low}_"):
        errors.append("volume_must_belong_to_isolated_project")
    if not _is_strict_int(owui_port):
        errors.append("invalid_owui_port_type")
    elif owui_port in RESERVED_PILOT_PORTS or owui_port not in EXPECTED_PORT_BLOCK:
        errors.append("owui_port_not_in_allowed_integration_range")
    return errors


def verify_local_embed_base_url(base_url: str) -> list[str]:
    """Require an explicit local/host.docker.internal HTTP /v1 base URL (never external hosts)."""
    errors: list[str] = []
    parsed = urlparse(base_url)
    if parsed.scheme != "http":
        errors.append("embed_base_url_must_be_http")
    if (parsed.hostname or "").lower() not in {"host.docker.internal", "127.0.0.1", "localhost"}:
        errors.append("embed_base_url_host_not_local_or_docker_gateway")
    if parsed.path.rstrip("/") != "/v1":
        errors.append("embed_base_url_must_end_with_v1")
    if parsed.port is None or parsed.port not in EXPECTED_PORT_BLOCK:
        errors.append("embed_base_url_port_not_in_ml1_block")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        errors.append("embed_base_url_disallowed_components")
    return errors


def expected_integration_identity(
    project: str,
    owui_port: int,
    architecture: str,
    embed_base_url: str,
) -> dc.ExpectedIdentity:
    """Build deploycheck.ExpectedIdentity for the isolated integration Open WebUI container."""
    env_values = {
        **INTEGRATION_COMPOSE_ENV,
        "RAG_OPENAI_API_BASE_URL": embed_base_url,
        **ow.IMAGE_ENV,
    }
    return dc.ExpectedIdentity(
        image_ref=ow.IMAGE_REF,
        repository=ow.REPOSITORY,
        index_digest=ow.INDEX_DIGEST,
        architecture=architecture,
        revision=ow.SOURCE_REVISION,
        project=project,
        service=ow.SERVICE,
        container_port=ow.CONTAINER_PORT,
        host_ip=ow.HOST_IP,
        host_port=owui_port,
        data_target=ow.DATA_TARGET,
        volume_name=ow.volume_name(project),
        env_values=env_values,
        secret_env=(ow.SECRET_VARIABLE, "RAG_OPENAI_API_KEY"),
    )


def verify_integration_resources_absent(
    project: str,
    volume: str,
    *,
    deps: ow.Deps | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Pre-creation freshness check proving no container, volume, or default network pre-exists."""
    d = deps or ow.Deps()
    errors: list[str] = []
    checks: list[dict[str, Any]] = []

    res_c = d.run(
        ["docker", "ps", "--all", "--no-trunc", "--filter", f"label=com.docker.compose.project={project}", "--format", "{{.ID}}"],
        ow.DOCKER_TIMEOUT_S,
    )
    if not res_c.succeeded:
        errors.append(f"project_containers_check_failed:{dc.docker_failure('project containers', res_c, 'listing project containers').code}")
        checks.append({"check": "project_containers_absent", "ok": False})
    else:
        cids = [ln.strip() for ln in res_c.stdout.splitlines() if ln.strip()]
        ok_c = not cids
        if not ok_c:
            errors.append("project_container_already_exists")
        checks.append({"check": "project_containers_absent", "ok": ok_c, "count": len(cids)})

    res_v = d.run(["docker", "volume", "inspect", "--format", "{{.Name}}", volume], ow.DOCKER_TIMEOUT_S)
    if res_v.succeeded:
        errors.append("volume_already_exists")
        checks.append({"check": "volume_absent", "ok": False})
    else:
        v_kind = dc.classify_docker_error(res_v.stderr)
        ok_v = res_v.error is None and v_kind in ("volume_missing", "not_found")
        if not ok_v:
            errors.append(f"volume_check_failed:{dc.docker_failure('volume absent', res_v, 'inspecting volume').code}")
        checks.append({"check": "volume_absent", "ok": ok_v})

    res_vu = d.run(
        ["docker", "ps", "--all", "--no-trunc", "--filter", f"volume={volume}", "--format", "{{.ID}}"],
        ow.DOCKER_TIMEOUT_S,
    )
    if not res_vu.succeeded:
        errors.append(f"volume_users_check_failed:{dc.docker_failure('volume users', res_vu, 'listing volume users').code}")
        checks.append({"check": "volume_users_absent", "ok": False})
    else:
        vuids = [ln.strip() for ln in res_vu.stdout.splitlines() if ln.strip()]
        ok_vu = not vuids
        if not ok_vu:
            errors.append("volume_user_already_exists")
        checks.append({"check": "volume_users_absent", "ok": ok_vu, "count": len(vuids)})

    net_name = f"{project}_default"
    res_n = d.run(["docker", "network", "inspect", "--format", "{{.Name}}", net_name], ow.DOCKER_TIMEOUT_S)
    if res_n.succeeded:
        errors.append("network_already_exists")
        checks.append({"check": "network_absent", "ok": False, "network": net_name})
    else:
        n_low = res_n.stderr.lower()
        ok_n = res_n.error is None and (
            "no such network" in n_low
            or f"network {net_name.lower()} not found" in n_low
            or dc.classify_docker_error(res_n.stderr) == "not_found"
        )
        if not ok_n:
            errors.append(f"network_check_failed:{dc.docker_failure('network absent', res_n, 'inspecting network').code}")
        checks.append({"check": "network_absent", "ok": ok_n, "network": net_name})

    all_absent = not errors
    return all_absent, {
        "schema_version": 1,
        "checked_utc": dc.utc_now(),
        "project": project,
        "volume": volume,
        "network": net_name,
        "all_absent": all_absent,
        "errors": errors,
        "checks": checks,
    }


def _exact_live_publications(port_map: Any) -> tuple[bool, list[tuple[str, str, str]]]:
    """Parse NetworkSettings.Ports strictly; reject malformed entries or missing mappings."""
    if not isinstance(port_map, dict):
        return False, []
    found: list[tuple[str, str, str]] = []
    for cport, bindings in port_map.items():
        if bindings is None:
            continue
        if not isinstance(cport, str) or not isinstance(bindings, list):
            return False, []
        for binding in bindings:
            if not isinstance(binding, dict):
                return False, []
            hip = binding.get("HostIp")
            hport = binding.get("HostPort")
            if not isinstance(hip, str) or not isinstance(hport, str):
                return False, []
            found.append((cport, hip, hport))
    return True, found


def verify_deployment_before_mutations(
    cfg: IntegrationConfig,
    *,
    deps: ow.Deps | None = None,
    architecture: str | None = None,
    freshness_evidence: dict[str, Any] | None = None,
    reference_utc: datetime.datetime | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Verify running, healthy, isolated Open WebUI identity, mandatory freshness, and version pre-mutation."""
    d = deps or ow.Deps()
    arch = architecture or ow.native_architecture(d.machine())
    embed_port = urlparse(cfg.embed_base_url).port
    errors: list[str] = []
    if embed_port is not None and cfg.owui_port == embed_port:
        errors.append("owui_port_collides_with_embed_port")
    if errors:
        return False, {"ok": False, "errors": errors, "checks": []}

    found, container_id = dc.find_container("container", cfg.project, ow.SERVICE, d.run, ow.DOCKER_TIMEOUT_S)
    checks: list[dc.Check] = [found]
    if container_id is None:
        return False, {"ok": False, "errors": [found.code], "checks": [found.to_dict()]}

    insp_c, container = dc.docker_inspect("container inspect", "container", container_id, d.run, ow.DOCKER_TIMEOUT_S)
    checks.append(insp_c)
    if container is None:
        return False, {"ok": False, "errors": [insp_c.code], "checks": [c.to_dict() for c in checks]}

    if container.get("Id") != container_id:
        errors.append("container_id_mismatch")

    # Stricter live-state check than deploycheck (which intentionally allows stopped containers for audits).
    state = container.get("State")
    if not isinstance(state, dict):
        errors.append("container_state_missing_or_malformed")
        checks.append(dc.Check("live state", dc.FAIL, "state_malformed", "container State is missing or malformed"))
    else:
        health_obj = state.get("Health")
        health_status = health_obj.get("Status") if isinstance(health_obj, dict) else None
        state_checks = (
            (state.get("Status") == "running", "container_not_running"),
            (state.get("Running") is True, "container_running_flag_not_true"),
            (state.get("Paused") is False, "container_paused_or_unknown"),
            (state.get("Restarting") is False, "container_restarting_or_unknown"),
            (state.get("Dead") is False, "container_dead_or_unknown"),
            (state.get("OOMKilled") is False, "container_oom_killed_or_unknown"),
            (health_status == "healthy", "container_not_healthy"),
        )
        state_errs = [code for ok_flag, code in state_checks if not ok_flag]
        errors.extend(state_errs)
        checks.append(dc.Check(
            "live state",
            dc.PASS if not state_errs else dc.FAIL,
            "ok" if not state_errs else "live_state_invalid",
            "container running and healthy" if not state_errs else "container live state failed checks",
            {
                "status": dc.shown(state.get("Status"), dc.WORD_RE),
                "health": dc.shown(health_status, dc.WORD_RE),
                "errors": state_errs,
            },
        ))

    # Require exact live loopback publication on 127.0.0.1:<owui_port>:8080/tcp (no missing/extra ports).
    net_settings = container.get("NetworkSettings")
    ports_raw = net_settings.get("Ports") if isinstance(net_settings, dict) else None
    ports_ok, live_pubs = _exact_live_publications(ports_raw)
    wanted_pubs = [(ow.CONTAINER_PORT, ow.HOST_IP, str(cfg.owui_port))]
    live_port_match = ports_ok and live_pubs == wanted_pubs
    if not live_port_match:
        errors.append("live_port_publication_mismatch")
    checks.append(dc.Check(
        "live port publication",
        dc.PASS if live_port_match else dc.FAIL,
        "ok" if live_port_match else "live_port_mismatch",
        "exact loopback live port publication verified" if live_port_match else "live port publication missing or mismatched",
        {"expected": wanted_pubs, "observed_count": len(live_pubs), "parse_ok": ports_ok},
    ))

    # Explicitly verify exactly one writable mount matching the exact expected isolated volume.
    mounts = container.get("Mounts")
    if not isinstance(mounts, list):
        errors.append("container_mounts_missing_or_malformed")
    else:
        for m in mounts:
            m_name = str(m.get("Name", "")).lower() if isinstance(m, dict) else ""
            if m_name in PILOT_VOLUME_NAMES or any(tok in m_name for tok in ("p05f", "p05a", "p02")):
                errors.append(f"pilot_volume_mounted:{m_name}")
        if len(mounts) != 1:
            errors.append("unexpected_mount_count")
        else:
            m0 = mounts[0]
            if not isinstance(m0, dict):
                errors.append("mount_entry_malformed")
            else:
                if m0.get("Type") != "volume":
                    errors.append("mount_type_not_volume")
                if m0.get("Name") != cfg.volume:
                    errors.append("mounted_volume_name_mismatch")
                if m0.get("Destination") != ow.DATA_TARGET:
                    errors.append("mounted_volume_destination_mismatch")
                if m0.get("RW") is not True:
                    errors.append("mounted_volume_not_writable")

    image_id = dc.allowed(container.get("Image"), dc.DIGEST_RE)
    if image_id is None:
        return False, {"ok": False, "errors": [*errors, "container_image_id_missing"], "checks": [c.to_dict() for c in checks]}

    insp_img, image = dc.docker_inspect("image inspect", "image", image_id, d.run, ow.DOCKER_TIMEOUT_S)
    checks.append(insp_img)
    if image is None:
        return False, {"ok": False, "errors": [*errors, insp_img.code], "checks": [c.to_dict() for c in checks]}
    if image.get("Id") != image_id:
        errors.append("image_id_mismatch")

    exp = expected_integration_identity(cfg.project, cfg.owui_port, arch, cfg.embed_base_url)
    id_chk = dc.verify_identity("identity", container, image, exp)
    checks.append(id_chk)
    if id_chk.status != dc.PASS:
        errors.append(f"identity_failed:{id_chk.code}")

    insp_vol, volume = dc.docker_inspect("volume inspect", "volume", cfg.volume, d.run, ow.DOCKER_TIMEOUT_S)
    checks.append(insp_vol)
    vol_created_at: str | None = None
    if volume is None:
        errors.append(f"volume_inspect_failed:{insp_vol.code}")
    else:
        if volume.get("Name") != cfg.volume:
            errors.append("volume_name_mismatch")
        vol_created_at = dc.allowed(volume.get("CreatedAt"), dc.TIMESTAMP_RE)
        if vol_created_at is None:
            errors.append("volume_created_at_missing_or_invalid")
        vol_chk = dc.verify_volume("volume", volume, cfg.volume, cfg.project)
        checks.append(vol_chk)
        if vol_chk.status != dc.PASS:
            errors.append(f"volume_verification_failed:{vol_chk.code}")

    # Confirm exclusive volume ownership (only this running container mounts cfg.volume).
    vu_chk, users, _ = dc.volume_users("volume users", cfg.volume, d.run, ow.DOCKER_TIMEOUT_S)
    checks.append(vu_chk)
    if vu_chk.status != dc.PASS or users is None:
        errors.append(f"volume_users_check_failed:{vu_chk.code}")
    elif len(users) != 1:
        errors.append("volume_not_exclusively_mounted")
    elif users[0].get("container_id") != container_id or users[0].get("writable") is not True:
        errors.append("volume_user_mismatch")

    freshness_verified, f_errs, f_details = validate_freshness_evidence(
        freshness_evidence,
        project=cfg.project,
        volume=cfg.volume,
        volume_created_at=vol_created_at,
        reference_utc=reference_utc,
        max_lead_s=cfg.max_freshness_lead_s,
    )
    if not freshness_verified:
        errors.extend(f_errs)
        freshness_note = "Pre-creation resource-absence freshness evidence missing or invalid; refusing mutations."
    else:
        freshness_note = (
            "Pre-creation resource-absence check validated against schema, all four unique absence checks, "
            "volume creation timestamp, and max freshness lead window."
        )
    checks.append(dc.Check(
        "pre-creation freshness",
        dc.PASS if freshness_verified else dc.FAIL,
        "ok" if freshness_verified else "freshness_invalid",
        freshness_note,
        {**f_details, "errors": f_errs},
    ))

    health_checks = ow.run_health(cfg.owui_port, d)
    checks.extend(health_checks)
    for hc in health_checks:
        if hc.status != dc.PASS:
            errors.append(f"health_failed:{hc.name}:{hc.code}")

    ver_checks = ow.run_version(cfg.owui_port, d)
    checks.extend(ver_checks)
    for vc in ver_checks:
        if vc.status != dc.PASS:
            errors.append(f"version_failed:{vc.code}")

    ok = not errors
    return ok, {
        "ok": ok,
        "architecture": arch,
        "container_id_short": container_id[:12],
        "image_id": image_id,
        "volume_name": cfg.volume,
        "volume_created_at": vol_created_at,
        "pre_creation_freshness_verified": freshness_verified,
        "freshness_validation": f_details,
        "freshness_note": freshness_note,
        "errors": errors,
        "checks": [c.to_dict() for c in checks],
    }


def verify_endpoint_readiness(
    payload: Any,
    *,
    expected_model: str = EXPECTED_MODEL,
    expected_revision: str = EXPECTED_MODEL_REVISION,
    expected_dim: int = EXPECTED_DIM,
    expected_device: str = EXPECTED_DEVICE,
    expected_dtype: str = EXPECTED_DTYPE,
    expected_max_seq_length: int = EXPECTED_MAX_SEQ_LENGTH,
) -> list[str]:
    """Validate local gtr-t5-base GET /ready payload against declared experiment policy."""
    if not isinstance(payload, dict):
        return ["endpoint_ready_not_dict"]
    errors: list[str] = []
    str_expected = {
        "status": "ready",
        "load_state": "ready",
        "execution_mode": "research",
        "auth_mode": "bearer",
        "local_file_integrity": "verified",
        "manifest_completeness": "complete",
        "model_source_provenance": EXPECTED_PROVENANCE,
        "model_id": expected_model,
        "model_revision": expected_revision,
        "effective_normalization": EXPECTED_NORMALIZATION,
        "device": expected_device,
        "requested_dtype": expected_dtype,
    }
    for key, exp in str_expected.items():
        if payload.get(key) != exp:
            errors.append(f"endpoint_ready_mismatch:{key}")
    bool_expected = {
        "offline_mode": True,
        "synthetic_only": False,
        "shutting_down": False,
        "manifest_verified": True,
        "research_ready": True,
        "upstream_revision_verified": False,
        "pipeline_has_normalize_module": True,
        "requested_normalize_embeddings": True,
    }
    for key, exp in bool_expected.items():
        if payload.get(key) is not exp:
            errors.append(f"endpoint_ready_mismatch:{key}")
    if not _is_strict_int(payload.get("dimension")) or payload["dimension"] != expected_dim:
        errors.append("endpoint_ready_dimension_mismatch")
    if not _is_strict_int(payload.get("max_seq_length")) or payload["max_seq_length"] != expected_max_seq_length:
        errors.append("endpoint_ready_max_seq_length_mismatch")
    return errors


def verify_retrieval_embedding_config(
    payload: Any,
    *,
    expected_base_url: str,
    expected_model: str = EXPECTED_MODEL,
) -> list[str]:
    """Check GET /api/v1/retrieval/embedding response without leaking secrets or api keys."""
    if not isinstance(payload, dict):
        return ["embedding_config_not_dict"]
    errors: list[str] = []
    if "status" in payload and payload.get("status") is not True:
        errors.append("embedding_config_status_not_true")
    if payload.get("RAG_EMBEDDING_ENGINE") != EXPECTED_ENGINE:
        errors.append("unexpected_rag_embedding_engine")
    if payload.get("RAG_EMBEDDING_MODEL") != expected_model:
        errors.append("unexpected_rag_embedding_model")
    openai_cfg = payload.get("openai_config")
    if not isinstance(openai_cfg, dict):
        errors.append("missing_openai_config")
    else:
        got_url = str(openai_cfg.get("url", "")).rstrip("/")
        if got_url != expected_base_url.rstrip("/"):
            errors.append("openai_config_url_mismatch")
    return errors


def verify_endpoint_log_proof(
    log_text: str,
    *,
    min_embed_requests: int = 1,
    expected_norm: str = EXPECTED_NORMALIZATION,
    readiness: dict[str, Any] | None = None,
    phase: str = "combined",
    seen_request_ids: set[str] | frozenset[str] | None = None,
    require_request_id: bool = True,
) -> dict[str, Any]:
    """Strictly verify sanitized endpoint JSONL logs for one bounded operation window.

    Rejects: missing/invalid/duplicate request_id (within phase and across run), non-200
    /v1/embeddings events, synthetic_only != False, manifest_verified != True,
    execution_mode != "research", wrong effective_normalization, invalid batch_size /
    prompt_tokens, missing or out-of-tolerance norms, corrupted JSON-object lines starting
    with '{', and contradictions with the verified /ready snapshot.
    Harmless third-party tqdm/transformers non-JSON lines (not starting with '{') are counted
    separately.
    """
    embed_events: list[dict[str, Any]] = []
    corrupted_json_object_lines = 0
    third_party_non_json_lines = 0
    issues: list[str] = []

    for raw in log_text.splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            if line.startswith("{"):
                corrupted_json_object_lines += 1
                issues.append("corrupted_json_log_line")
            else:
                third_party_non_json_lines += 1
            continue
        if not isinstance(obj, dict):
            third_party_non_json_lines += 1
            continue
        if (
            obj.get("event") == "http_request"
            and obj.get("method") == "POST"
            and obj.get("path") == "/v1/embeddings"
        ):
            embed_events.append(obj)

    ok_events: list[dict[str, Any]] = []
    non_200 = 0
    batch_sizes: list[int] = []
    prompt_tokens: list[int] = []
    norms_seen: list[float] = []
    observed_request_ids: list[str] = []
    local_ids: set[str] = set()

    for idx, ev in enumerate(embed_events):
        rid = ev.get("request_id")
        if require_request_id:
            if not isinstance(rid, str) or not REQUEST_ID_RE.fullmatch(rid):
                issues.append(f"embed_event_missing_or_invalid_request_id:{idx}")
            elif rid in local_ids:
                issues.append(f"duplicate_request_id_in_phase:{idx}")
            elif seen_request_ids is not None and rid in seen_request_ids:
                issues.append(f"duplicate_request_id_across_run:{idx}")
            else:
                local_ids.add(rid)
                observed_request_ids.append(rid)

        if ev.get("status") != 200:
            non_200 += 1
            issues.append(f"non_200_embed_event:{idx}")
            continue
        if ev.get("execution_mode") != "research":
            issues.append(f"embed_event_non_research_mode:{idx}")
        if ev.get("synthetic_only") is not False:
            issues.append(f"embed_event_synthetic_or_missing:{idx}")
        if ev.get("manifest_verified") is not True:
            issues.append(f"embed_event_manifest_unverified:{idx}")
        if ev.get("effective_normalization") != expected_norm:
            issues.append(f"embed_event_normalization_mismatch:{idx}")
        bsz = ev.get("batch_size")
        ptok = ev.get("prompt_tokens")
        nmin = ev.get("norm_min")
        nmax = ev.get("norm_max")
        if not _is_strict_int(bsz) or bsz < 1:
            issues.append(f"embed_event_invalid_batch_size:{idx}")
        else:
            batch_sizes.append(bsz)
        if not _is_strict_int(ptok) or ptok < 1:
            issues.append(f"embed_event_invalid_prompt_tokens:{idx}")
        else:
            prompt_tokens.append(ptok)
        if not (_is_finite_number(nmin) and _is_finite_number(nmax)):
            issues.append(f"embed_event_missing_or_nonfinite_norms:{idx}")
        else:
            nmin_f, nmax_f = float(nmin), float(nmax)
            if nmin_f > nmax_f or abs(nmin_f - 1.0) > 1e-3 or abs(nmax_f - 1.0) > 1e-3:
                issues.append(f"embed_event_norm_out_of_tolerance:{idx}")
            norms_seen.extend([nmin_f, nmax_f])
        if readiness is not None:
            if ev.get("synthetic_only") is not readiness.get("synthetic_only"):
                issues.append(f"contradicts_readiness_synthetic_only:{idx}")
            if ev.get("manifest_verified") is not readiness.get("manifest_verified"):
                issues.append(f"contradicts_readiness_manifest_verified:{idx}")
        ok_events.append(ev)

    if len(ok_events) < min_embed_requests:
        issues.append(f"insufficient_embed_events:{phase}:{len(ok_events)}<{min_embed_requests}")

    passed = not issues
    return {
        "phase": phase,
        "passed": passed,
        "issues": issues,
        "total_embed_events": len(embed_events),
        "http_200_embed_events": len(ok_events),
        "non_200_embed_events": non_200,
        "observed_request_ids": observed_request_ids,
        "observed_batch_sizes": batch_sizes,
        "multi_input_batching_observed": any(b > 1 for b in batch_sizes),
        "observed_prompt_tokens": prompt_tokens,
        "norm_min_observed": min(norms_seen) if norms_seen else None,
        "norm_max_observed": max(norms_seen) if norms_seen else None,
        "corrupted_json_object_lines": corrupted_json_object_lines,
        "third_party_non_json_lines": third_party_non_json_lines,
        "attribution_method": ATTRIBUTION_METHOD,
    }


def _http_json(
    port: int,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout_s: float = 60.0,
) -> tuple[int | None, Any, str | None]:
    if method not in ALLOWED_METHODS:
        raise ValueError(f"Disallowed HTTP method in integration check: {method}")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout_s)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        raw = resp.read()
        try:
            parsed = json.loads(raw.decode("utf-8")) if raw else None
        except (UnicodeDecodeError, json.JSONDecodeError):
            return resp.status, None, "not_json"
        err = "http_error" if resp.status >= 400 else None
        return resp.status, parsed, err
    except ConnectionRefusedError:
        return None, None, "connection_refused"
    except TimeoutError:
        return None, None, "timeout"
    except OSError:
        return None, None, "connection_error"
    finally:
        conn.close()


def _multipart_text_file(filename: str, content: bytes) -> tuple[bytes, str]:
    boundary = f"----ml1p08bint{uuid.uuid4().hex}"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        "Content-Type: text/plain; charset=utf-8\r\n\r\n"
    ).encode("utf-8") + content + f"\r\n--{boundary}--\r\n".encode("utf-8")
    return body, f"multipart/form-data; boundary={boundary}"


def _read_complete_log_since(log_path: Path, offset: int) -> tuple[str, int, bool, bool]:
    """Read only complete newline-terminated lines from offset; never skip partial trailing lines.

    Note: designed for small dedicated integration JSONL logs (kilobytes), not multi-GiB streams.
    Returns (complete_text, new_offset, truncated, has_incomplete_trailing_line).
    """
    data = log_path.read_bytes()
    if len(data) < offset:
        return "", offset, True, False
    tail = data[offset:]
    last_nl = tail.rfind(b"\n")
    if last_nl == -1:
        return "", offset, False, bool(tail)
    complete_bytes = tail[: last_nl + 1]
    new_offset = offset + last_nl + 1
    has_incomplete = (last_nl + 1) < len(tail)
    return complete_bytes.decode("utf-8", errors="replace"), new_offset, False, has_incomplete


def _empty_log_proof(phase: str, issue: str) -> dict[str, Any]:
    return {
        "phase": phase,
        "passed": False,
        "issues": [issue],
        "total_embed_events": 0,
        "http_200_embed_events": 0,
        "non_200_embed_events": 0,
        "observed_request_ids": [],
        "observed_batch_sizes": [],
        "multi_input_batching_observed": False,
        "observed_prompt_tokens": [],
        "norm_min_observed": None,
        "norm_max_observed": None,
        "corrupted_json_object_lines": 0,
        "third_party_non_json_lines": 0,
        "attribution_method": ATTRIBUTION_METHOD,
    }


def _wait_for_phase_logs(
    log_path: Path,
    offset: int,
    *,
    phase: str,
    readiness: dict[str, Any] | None,
    wait_s: float,
    interval_s: float,
    sleep_fn: Callable[[float], None],
    seen_request_ids: set[str] | frozenset[str] | None = None,
) -> tuple[dict[str, Any], int, bool]:
    """Bounded poll for complete newline-terminated JSONL lines within one isolated window."""
    deadline = time.monotonic() + max(0.0, wait_s)
    while True:
        chunk, new_offset, truncated, has_incomplete = _read_complete_log_since(log_path, offset)
        if truncated:
            return _empty_log_proof(phase, "embed_log_truncated"), offset, True
        proof = verify_endpoint_log_proof(
            chunk,
            min_embed_requests=1,
            readiness=readiness,
            phase=phase,
            seen_request_ids=seen_request_ids,
        )
        hard_error = proof["non_200_embed_events"] > 0 or any(
            not i.startswith("insufficient_embed_events:") for i in proof["issues"]
        )
        if hard_error:
            if has_incomplete:
                proof["has_incomplete_trailing_line"] = True
            return proof, new_offset, False
        if proof["passed"] and not has_incomplete:
            return proof, new_offset, False
        if time.monotonic() >= deadline:
            if has_incomplete:
                proof["passed"] = False
                proof["issues"].append("incomplete_trailing_log_line")
                proof["has_incomplete_trailing_line"] = True
            return proof, new_offset, False
        sleep_fn(interval_s)


def _classify_upload_result(status: int | None, body: Any, err: str | None) -> str:
    hr = seed.HttpResult(status=status, body=body, error=err)
    return seed._classify_mutation_outcome(hr)


def _verify_integration_file_detail(
    detail: Any,
    *,
    file_id: str,
    app_user_id: str,
    content_sha256: str,
    required_phrase: str,
    forbidden_other_phrases: list[str],
) -> dict[str, Any]:
    if not isinstance(detail, dict):
        return {"verified": False, "reasons": ["detail_not_dict"]}
    meta = detail.get("meta") if isinstance(detail.get("meta"), dict) else None
    data = detail.get("data") if isinstance(detail.get("data"), dict) else None
    extracted = data.get("content") if (data is not None and isinstance(data.get("content"), str)) else None
    raw_hash = meta.get("file_hash") if meta is not None else None
    app_hash = detail.get("hash")
    extracted_sha256 = hashlib.sha256(extracted.encode("utf-8")).hexdigest() if extracted is not None else None

    reasons: list[str] = []
    if detail.get("id") != file_id:
        reasons.append("file_id_mismatch")
    if detail.get("user_id") != app_user_id:
        reasons.append("owner_user_id_mismatch")
    if meta is None or meta.get("collection_name") != f"file-{file_id}":
        reasons.append("collection_name_mismatch")
    if data is None or data.get("status") != "completed":
        reasons.append("processing_status_not_completed")
    if data is None or ("error" in data and data.get("error") is not None):
        reasons.append("processing_error_present")
    if not (isinstance(raw_hash, str) and raw_hash == content_sha256):
        reasons.append("meta_file_hash_mismatch")
    if not extracted:
        reasons.append("extracted_content_empty")
    else:
        if required_phrase not in extracted:
            reasons.append("required_phrase_missing_from_extracted_content")
        if any(p in extracted for p in forbidden_other_phrases):
            reasons.append("other_doc_phrase_in_extracted_content")
        if not (isinstance(app_hash, str) and app_hash == extracted_sha256):
            reasons.append("app_file_hash_mismatch_extracted")
    return {
        "verified": not reasons,
        "reasons": reasons,
        "process_status": data.get("status") if data is not None else None,
        "meta_file_hash_matches_upload": isinstance(raw_hash, str) and raw_hash == content_sha256,
        "app_file_hash_matches_extracted": extracted_sha256 is not None and app_hash == extracted_sha256,
    }


def _verify_integration_retrieval_response(
    body: Any,
    expected_file_id: str,
    required_phrase: str,
    forbidden_other_phrases: list[str],
    *,
    require_distances: bool = True,
) -> dict[str, Any]:
    """Strictly validate Open WebUI /api/v1/retrieval/query/doc Chroma-shaped response."""
    def _fail(reason: str, **extra: Any) -> dict[str, Any]:
        return {"status": "failed", "ok": False, "reason": reason, **extra}

    if not isinstance(body, dict):
        return _fail("body_not_object")
    ids_outer = body.get("ids")
    docs_outer = body.get("documents")
    metas_outer = body.get("metadatas")
    if not (
        isinstance(ids_outer, list) and ids_outer and isinstance(ids_outer[0], list) and ids_outer[0]
        and isinstance(docs_outer, list) and docs_outer and isinstance(docs_outer[0], list)
        and isinstance(metas_outer, list) and metas_outer and isinstance(metas_outer[0], list)
    ):
        return _fail("no_results_or_missing_arrays")
    ids = ids_outer[0]
    docs = docs_outer[0]
    metas = metas_outer[0]
    if not (len(ids) == len(docs) == len(metas)):
        return _fail(
            "result_array_length_mismatch",
            ids_len=len(ids), docs_len=len(docs), metas_len=len(metas),
        )

    has_distances = "distances" in body
    dists: list[Any] | None = None
    if require_distances or has_distances:
        dists_outer = body.get("distances")
        if not (isinstance(dists_outer, list) and dists_outer and isinstance(dists_outer[0], list)):
            return _fail("distances_missing")
        dists = dists_outer[0]
        if len(dists) != len(ids):
            return _fail("distances_length_mismatch", ids_len=len(ids), distances_len=len(dists))
        if not all(_is_finite_number(d) for d in dists):
            return _fail("invalid_distance")

    matched_ids: list[str] = []
    matched_distances: list[float] = []
    phrase_hits = 0
    for idx, cid in enumerate(ids):
        if not isinstance(cid, str) or not CHUNK_ID_RE.fullmatch(cid):
            return _fail("invalid_chunk_id", index=idx)
        meta = metas[idx]
        text = docs[idx]
        if not isinstance(meta, dict):
            return _fail("metadata_not_dict", index=idx)
        if not isinstance(text, str):
            return _fail("document_not_str", index=idx)
        if any(p in text for p in forbidden_other_phrases):
            return _fail("cross_document_contamination", index=idx)
        if meta.get("file_id") != expected_file_id:
            return _fail("foreign_file_id_in_collection", index=idx)
        matched_ids.append(cid)
        if required_phrase in text:
            phrase_hits += 1
        if dists is not None:
            matched_distances.append(float(dists[idx]))

    if not matched_ids or phrase_hits < 1:
        return _fail(
            "required_phrase_not_found_in_retrieved_text",
            result_count=len(ids),
            matched_file_chunk_count=len(matched_ids),
            phrase_hit_chunk_count=phrase_hits,
        )
    return {
        "status": "passed",
        "ok": True,
        "result_count": len(ids),
        "matched_file_chunk_count": len(matched_ids),
        "matched_chunk_ids": matched_ids,
        "marker_found_in_retrieved_text": True,
        "marker_hit_chunk_count": phrase_hits,
        "distances": matched_distances if dists is not None else None,
        "distances_present": dists is not None,
    }


def _poll_processing_completed(
    owui_port: int,
    file_id: str,
    auth_hdr: dict[str, str],
    *,
    http_fn: Callable[..., tuple[int | None, Any, str | None]],
    poll_limit_s: float,
    poll_interval_s: float,
    sleep_fn: Callable[[float], None],
    timeout_s: float,
) -> tuple[str, list[str]]:
    """Bounded poll of GET /api/v1/files/{id}/process/status."""
    deadline = time.monotonic() + max(0.0, poll_limit_s)
    last_status: str | None = None
    while True:
        st, body, err = http_fn(
            owui_port,
            "GET",
            f"/api/v1/files/{file_id}/process/status",
            headers=auth_hdr,
            timeout_s=timeout_s,
        )
        if err is None and st == 200 and isinstance(body, dict):
            proc_st = body.get("status")
            proc_err = body.get("error")
            last_status = str(proc_st) if proc_st is not None else None
            if proc_st == "completed":
                if proc_err is not None:
                    return "failed", ["process_status_completed_with_error"]
                return "completed", []
            if proc_st == "failed":
                return "failed", ["process_status_failed"]
            if proc_st not in ("pending", "processing", "queued", None):
                return "failed", [f"process_status_unexpected:{proc_st}"]
        elif st is not None and st >= 400:
            return "failed", [f"process_status_http_{st}"]
        if time.monotonic() >= deadline:
            return "incomplete", [f"process_status_timeout:last={last_status}"]
        sleep_fn(poll_interval_s)


def _classify_log_proof_state(proof: dict[str, Any], truncated: bool) -> str:
    """Classify one phase log proof as 'passed', 'incomplete', or 'failed'."""
    if truncated:
        return "failed"
    if proof.get("passed") is True and not proof.get("issues"):
        return "passed"
    issues = proof.get("issues") or []
    if (
        issues
        and all(isinstance(i, str) and i.startswith("insufficient_embed_events:") for i in issues)
        and not proof.get("has_incomplete_trailing_line")
        and proof.get("non_200_embed_events", 0) == 0
        and proof.get("corrupted_json_object_lines", 0) == 0
    ):
        return "incomplete"
    return "failed"


def run_live_integration(
    cfg: IntegrationConfig,
    *,
    deps: ow.Deps | None = None,
    http_fn: Callable[..., tuple[int | None, Any, str | None]] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    architecture: str | None = None,
    freshness_evidence: dict[str, Any] | None = None,
    reference_utc: datetime.datetime | None = None,
) -> tuple[int, dict[str, Any]]:
    """Run verified, isolated functional Open WebUI <-> local gtr-t5-base check (GET/POST only)."""
    iso_errs = verify_isolated_target(cfg.project, cfg.volume, cfg.owui_port)
    url_errs = verify_local_embed_base_url(cfg.embed_base_url)
    if iso_errs or url_errs:
        return 2, {"verdict": "refused", "mutations_sent": 0, "errors": [*iso_errs, *url_errs]}
    if cfg.out_path.exists() or cfg.out_path.is_symlink():
        return 2, {"verdict": "refused", "mutations_sent": 0, "errors": ["output_path_already_exists"]}
    if not cfg.embed_log_path.is_file():
        return 2, {"verdict": "refused", "mutations_sent": 0, "errors": ["embed_log_path_missing"]}
    if cfg.require_fresh_log:
        existing_complete, _, _, existing_incomplete = _read_complete_log_since(cfg.embed_log_path, 0)
        if existing_incomplete:
            return 2, {
                "verdict": "refused",
                "mutations_sent": 0,
                "errors": ["embed_log_not_fresh_incomplete_trailing_line"],
            }
        prior_embed = verify_endpoint_log_proof(
            existing_complete, min_embed_requests=0, phase="preexisting", require_request_id=False,
        )
        if prior_embed["total_embed_events"] > 0 or prior_embed["corrupted_json_object_lines"] > 0:
            return 2, {
                "verdict": "refused",
                "mutations_sent": 0,
                "errors": ["embed_log_not_fresh_contains_prior_embed_events"],
            }

    d = deps or ow.Deps()
    do_http = _http_json if http_fn is None else http_fn
    do_sleep = time.sleep if sleep_fn is None else sleep_fn
    mutations_sent = 0

    def _save_and_return(code: int, report: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cfg.out_path.parent.mkdir(parents=True, exist_ok=True)
        with cfg.out_path.open("x", encoding="utf-8") as handle:
            handle.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
        return code, report

    # Gate 1: Verify live, healthy, isolated Open WebUI container/image/volume/port/env and mandatory freshness BEFORE ANY mutation.
    id_ok, id_report = verify_deployment_before_mutations(
        cfg, deps=d, architecture=architecture, freshness_evidence=freshness_evidence, reference_utc=reference_utc,
    )
    if not id_ok:
        return _save_and_return(1, {
            "schema_version": 4,
            "verdict": "deployment_identity_unverified",
            "mutations_sent": 0,
            "deployment_identity": id_report,
            "functional_compatibility_only": True,
            "cross_app_compatibility_claimed": False,
        })

    # Gate 2: Verify local gtr-t5-base endpoint /ready on host loopback BEFORE ANY mutation.
    embed_port = urlparse(cfg.embed_base_url).port
    assert embed_port is not None
    st_rdy, rdy_body, rdy_err = do_http(embed_port, "GET", "/ready", timeout_s=15.0)
    rdy_errs = verify_endpoint_readiness(
        rdy_body,
        expected_model=cfg.expected_model,
        expected_revision=cfg.expected_revision,
        expected_dim=cfg.expected_dim,
        expected_device=cfg.expected_device,
        expected_dtype=cfg.expected_dtype,
        expected_max_seq_length=cfg.expected_max_seq_length,
    )
    if rdy_err is not None or st_rdy != 200 or rdy_errs:
        return _save_and_return(1, {
            "schema_version": 4,
            "verdict": "endpoint_readiness_unverified",
            "mutations_sent": 0,
            "deployment_identity": id_report,
            "endpoint_readiness_errors": rdy_errs if rdy_errs else [f"ready_http_{st_rdy}_{rdy_err}"],
            "functional_compatibility_only": True,
            "cross_app_compatibility_claimed": False,
        })

    # Step 1: Create fresh disposable synthetic admin (first account on fresh instance).
    email = f"p08b-int-{uuid.uuid4().hex[:8]}@example.invalid"
    password = secrets.token_urlsafe(24)
    mutations_sent += 1
    st_su, su_body, su_err = do_http(
        cfg.owui_port,
        "POST",
        "/api/v1/auths/signup",
        body=json.dumps({"name": "P08b Int Admin", "email": email, "password": password}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        timeout_s=cfg.http_timeout_s,
    )
    if su_err is not None or st_su != 200 or not isinstance(su_body, dict):
        return _save_and_return(1, {
            "schema_version": 4,
            "verdict": "failed",
            "stage": "signup",
            "mutations_sent": mutations_sent,
            "signup_status": st_su,
            "signup_error": su_err,
        })
    token = su_body.get("token")
    app_user_id = su_body.get("id")
    role = su_body.get("role")
    if not (isinstance(token, str) and token and isinstance(app_user_id, str) and app_user_id and role == "admin"):
        return _save_and_return(1, {
            "schema_version": 4,
            "verdict": "failed",
            "stage": "signup_unexpected_account",
            "mutations_sent": mutations_sent,
            "role": role,
            "has_token": bool(token),
            "has_user_id": bool(app_user_id),
        })
    auth_hdr = {"Authorization": f"Bearer {token}"}

    # Step 2: Verify Open WebUI effective embedding configuration (keys only, never api key values).
    st_cfg, emb_cfg, cfg_io_err = do_http(
        cfg.owui_port,
        "GET",
        "/api/v1/retrieval/embedding",
        headers=auth_hdr,
        timeout_s=cfg.http_timeout_s,
    )
    cfg_errs = verify_retrieval_embedding_config(
        emb_cfg,
        expected_base_url=cfg.embed_base_url,
        expected_model=cfg.expected_model,
    )
    emb_cfg_keys = sorted(str(k) for k in emb_cfg.keys()) if isinstance(emb_cfg, dict) else []
    emb_cfg_status_present = isinstance(emb_cfg, dict) and "status" in emb_cfg
    if cfg_io_err is not None or st_cfg != 200 or cfg_errs:
        return _save_and_return(1, {
            "schema_version": 4,
            "verdict": "failed",
            "stage": "embedding_config",
            "mutations_sent": mutations_sent,
            "status": st_cfg,
            "errors": cfg_errs if cfg_errs else [cfg_io_err],
            "embedding_config_keys": emb_cfg_keys,
        })

    # Step 3: Upload, await bounded processing, verify ownership/content, query, and link logs per phase.
    seen_file_ids: set[str] = set()
    seen_request_ids: set[str] = set()
    observed_request_ids_all: list[str] = []
    doc_results: list[dict[str, Any]] = []
    all_batch_sizes: list[int] = []
    incomplete_any = False
    failed_any = False
    _, log_cursor, pre_trunc, _ = _read_complete_log_since(cfg.embed_log_path, 0)
    if pre_trunc:
        return _save_and_return(1, {
            "schema_version": 4,
            "verdict": "failed",
            "stage": "log_cursor_init",
            "mutations_sent": mutations_sent,
            "errors": ["embed_log_truncated"],
        })

    for doc in INTEGRATION_DOCS:
        other_phrases = [d["required_phrase"] for d in INTEGRATION_DOCS if d["doc_key"] != doc["doc_key"]]
        content = f"{doc['title']}\n\n{doc['text']}\n".encode("utf-8")
        content_sha = hashlib.sha256(content).hexdigest()
        mp_body, ctype = _multipart_text_file(doc["filename"], content)

        ingest_offset = log_cursor
        mutations_sent += 1
        st_up, up_body, up_err = do_http(
            cfg.owui_port,
            "POST",
            "/api/v1/files/?process=true&process_in_background=false",
            body=mp_body,
            headers={**auth_hdr, "Content-Type": ctype},
            timeout_s=180.0,
        )
        upload_outcome = _classify_upload_result(st_up, up_body, up_err)
        if upload_outcome != "acknowledged":
            failed_any = True
            doc_results.append({
                "doc_key": doc["doc_key"],
                "filename": doc["filename"],
                "content_sha256": content_sha,
                "upload_status": st_up,
                "upload_outcome": upload_outcome,
                "reconciliation_required": upload_outcome == "uncertain",
                "ok": False,
            })
            if upload_outcome == "uncertain":
                # Fail closed: never continue or retry after uncertain mutation outcome.
                break
            continue

        file_id = up_body.get("id") if isinstance(up_body, dict) else None
        if not isinstance(file_id, str) or not FILE_ID_RE.fullmatch(file_id):
            failed_any = True
            doc_results.append({
                "doc_key": doc["doc_key"],
                "filename": doc["filename"],
                "upload_outcome": "malformed_file_id",
                "ok": False,
            })
            continue
        if file_id in seen_file_ids:
            failed_any = True
            doc_results.append({
                "doc_key": doc["doc_key"],
                "filename": doc["filename"],
                "file_id": file_id,
                "upload_outcome": "duplicate_file_id",
                "ok": False,
            })
            continue
        seen_file_ids.add(file_id)

        # Bounded processing status check
        proc_state, proc_issues = _poll_processing_completed(
            cfg.owui_port,
            file_id,
            auth_hdr,
            http_fn=do_http,
            poll_limit_s=cfg.process_poll_limit_s,
            poll_interval_s=cfg.process_poll_interval_s,
            sleep_fn=do_sleep,
            timeout_s=cfg.http_timeout_s,
        )
        if proc_state == "incomplete":
            incomplete_any = True
        elif proc_state != "completed":
            failed_any = True

        # Fetch full file detail & verify ownership, hash, status, error, and extracted text
        st_det, det_body, det_err = do_http(
            cfg.owui_port,
            "GET",
            f"/api/v1/files/{file_id}",
            headers=auth_hdr,
            timeout_s=cfg.http_timeout_s,
        )
        detail_check = (
            _verify_integration_file_detail(
                det_body,
                file_id=file_id,
                app_user_id=app_user_id,
                content_sha256=content_sha,
                required_phrase=doc["required_phrase"],
                forbidden_other_phrases=other_phrases,
            )
            if det_err is None and st_det == 200
            else {"verified": False, "reasons": [f"detail_http_{st_det}_{det_err}"]}
        )

        # Ingestion phase endpoint log proof (complete newline-terminated lines only)
        ingest_proof, after_ingest_offset, ingest_trunc = _wait_for_phase_logs(
            cfg.embed_log_path,
            ingest_offset,
            phase=f"ingest:{doc['doc_key']}",
            readiness=rdy_body,
            wait_s=cfg.log_flush_wait_s,
            interval_s=cfg.log_flush_interval_s,
            sleep_fn=do_sleep,
            seen_request_ids=seen_request_ids,
        )
        seen_request_ids.update(ingest_proof["observed_request_ids"])
        observed_request_ids_all.extend(ingest_proof["observed_request_ids"])
        all_batch_sizes.extend(ingest_proof["observed_batch_sizes"])
        log_cursor = after_ingest_offset
        ingest_log_state = _classify_log_proof_state(ingest_proof, ingest_trunc)

        # Retrieval query + strict contract/correspondence verification
        query_offset = log_cursor
        st_q, q_body, q_err = do_http(
            cfg.owui_port,
            "POST",
            "/api/v1/retrieval/query/doc",
            body=json.dumps({"collection_name": f"file-{file_id}", "query": doc["query"], "k": 1}).encode("utf-8"),
            headers={**auth_hdr, "Content-Type": "application/json"},
            timeout_s=cfg.http_timeout_s,
        )
        q_keys = sorted(str(k) for k in q_body.keys()) if isinstance(q_body, dict) else []
        if q_err is None and st_q == 200:
            hit_summary = _verify_integration_retrieval_response(
                q_body,
                file_id,
                doc["required_phrase"],
                other_phrases,
                require_distances=cfg.require_distances,
            )
        else:
            hit_summary = {"status": "failed", "ok": False, "reason": f"query_http_{st_q}_{q_err}"}

        # Query phase endpoint log proof
        query_proof, after_query_offset, query_trunc = _wait_for_phase_logs(
            cfg.embed_log_path,
            query_offset,
            phase=f"query:{doc['doc_key']}",
            readiness=rdy_body,
            wait_s=cfg.log_flush_wait_s,
            interval_s=cfg.log_flush_interval_s,
            sleep_fn=do_sleep,
            seen_request_ids=seen_request_ids,
        )
        seen_request_ids.update(query_proof["observed_request_ids"])
        observed_request_ids_all.extend(query_proof["observed_request_ids"])
        all_batch_sizes.extend(query_proof["observed_batch_sizes"])
        log_cursor = after_query_offset
        query_log_state = _classify_log_proof_state(query_proof, query_trunc)

        stage_states = (
            "passed" if proc_state == "completed" else proc_state,
            "passed" if detail_check["verified"] else "failed",
            "passed" if hit_summary["ok"] else "failed",
            ingest_log_state,
            query_log_state,
        )
        if "failed" in stage_states:
            doc_status = "failed"
            failed_any = True
        elif "incomplete" in stage_states:
            doc_status = "incomplete"
            incomplete_any = True
        else:
            doc_status = "passed"
        doc_ok = doc_status == "passed"

        doc_results.append({
            "doc_key": doc["doc_key"],
            "filename": doc["filename"],
            "file_id": file_id,
            "content_sha256": content_sha,
            "upload_status": st_up,
            "upload_outcome": upload_outcome,
            "processing_state": proc_state,
            "processing_issues": proc_issues,
            "file_detail_verification": detail_check,
            "query_status": st_q,
            "query_response_keys": q_keys,
            "retrieval_verification": hit_summary,
            "ingestion_log_state": ingest_log_state,
            "ingestion_log_proof": ingest_proof,
            "query_log_state": query_log_state,
            "query_log_proof": query_proof,
            "doc_status": doc_status,
            "ok": doc_ok,
        })

    docs_all_ok = len(doc_results) == len(INTEGRATION_DOCS) and all(r["ok"] for r in doc_results)
    if failed_any:
        verdict = "failed"
        exit_code = 1
    elif incomplete_any:
        verdict = "incomplete"
        exit_code = 3
    elif docs_all_ok:
        verdict = "passed"
        exit_code = 0
    else:
        verdict = "failed"
        exit_code = 1

    report = {
        "schema_version": 4,
        "verdict": verdict,
        "functional_compatibility_only": True,
        "cross_app_compatibility_claimed": False,
        "retrieval_quality_claimed": False,
        "deletion_effectiveness_claimed": False,
        "attribution_method": ATTRIBUTION_METHOD,
        "attribution_limitation": ATTRIBUTION_LIMITATION,
        "mutations_sent": mutations_sent,
        "project": cfg.project,
        "volume": cfg.volume,
        "owui_port": cfg.owui_port,
        "embed_base_url": cfg.embed_base_url,
        "expected_model": cfg.expected_model,
        "expected_revision": cfg.expected_revision,
        "expected_device": cfg.expected_device,
        "expected_dtype": cfg.expected_dtype,
        "expected_max_seq_length": cfg.expected_max_seq_length,
        "endpoint_output_dim": rdy_body.get("dimension"),
        "stored_vector_dim": None,
        "stored_vector_dim_note": "Not inspected online; verify via read-only store_probe.py on quiesced volume.",
        "observed_request_ids": observed_request_ids_all,
        "observed_batch_sizes_all": all_batch_sizes,
        "multi_input_batching_observed": any(b > 1 for b in all_batch_sizes),
        "embedding_config_keys": emb_cfg_keys,
        "embedding_config_status_present": emb_cfg_status_present,
        "deployment_identity": id_report,
        "embedding_config_errors": cfg_errs,
        "documents": doc_results,
    }
    return _save_and_return(exit_code, report)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Open WebUI v0.13.5 <-> local gtr-t5-base functional check (v4).")
    parser.add_argument("--check-absent-only", action="store_true", help="Record pre-creation resource absence JSON and exit.")
    parser.add_argument("--project", default="ml1-owui-embed-int-01")
    parser.add_argument("--volume", default="ml1-owui-embed-int-01_data")
    parser.add_argument("--owui-port", type=int, default=8318)
    parser.add_argument("--embed-base-url", default=DEFAULT_EMBED_BASE_URL)
    parser.add_argument("--embed-log", type=Path, default=None)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--freshness-report",
        type=Path,
        default=None,
        help="Required JSON from --check-absent-only for live runs (refused with exit 2 if omitted).",
    )
    parser.add_argument(
        "--max-freshness-lead-s",
        type=float,
        default=DEFAULT_MAX_FRESHNESS_LEAD_S,
        help=f"Maximum allowed seconds between checked_utc and volume CreatedAt (default {DEFAULT_MAX_FRESHNESS_LEAD_S:.0f}s).",
    )
    parser.add_argument("--allow-nonempty-log", action="store_true", help="Disable fresh-log requirement (diagnostic only).")
    args = parser.parse_args(argv)

    if args.check_absent_only:
        iso_errs = verify_isolated_target(args.project, args.volume, args.owui_port)
        if iso_errs:
            print(json.dumps({"verdict": "refused", "errors": iso_errs}, indent=2, sort_keys=True))
            return 2
        if args.out.exists() or args.out.is_symlink():
            print(json.dumps({"verdict": "refused", "errors": ["output_path_already_exists"]}, indent=2, sort_keys=True))
            return 2
        ok, payload = verify_integration_resources_absent(args.project, args.volume)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("x", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0 if ok else 1

    if args.embed_log is None:
        print(json.dumps({"verdict": "refused", "mutations_sent": 0, "errors": ["embed_log_required"]}))
        return 2
    if args.freshness_report is None:
        print(json.dumps({"verdict": "refused", "mutations_sent": 0, "errors": ["freshness_report_required"]}))
        return 2

    try:
        loaded = json.loads(args.freshness_report.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"verdict": "refused", "mutations_sent": 0, "errors": [f"freshness_report_unreadable:{type(exc).__name__}"]}))
        return 2
    if not isinstance(loaded, dict):
        print(json.dumps({"verdict": "refused", "mutations_sent": 0, "errors": ["freshness_report_not_object"]}))
        return 2

    cfg = IntegrationConfig(
        project=args.project,
        volume=args.volume,
        owui_port=args.owui_port,
        embed_base_url=args.embed_base_url,
        embed_log_path=args.embed_log,
        out_path=args.out,
        max_freshness_lead_s=args.max_freshness_lead_s,
        require_fresh_log=not args.allow_nonempty_log,
    )
    code, payload = run_live_integration(cfg, freshness_evidence=loaded)
    print(json.dumps(payload, indent=2, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
