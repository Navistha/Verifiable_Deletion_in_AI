"""Offline sanitized Compose configuration verifier with strict allowlisting (ML1 P05F2A v2).

Python 3.11 standard library only. Accepts synthetic or externally supplied pre-parsed Compose
configuration dictionaries. NEVER executes `docker` or `docker compose` (not even
`docker compose config`), and NEVER returns, prints, logs, or persists secret values or
secret SHA-256 fingerprints.

Configuration contract (classified allowlist; unknown fields fail closed):
- Approved top-level keys: `name`, `services`, `volumes`, `networks`.
- Required service keys: `image`, `restart`, `volumes`, `ports`, `networks`, `environment`
  (plus explicit `mem_limit` or `deploy.resources.limits.memory`).
- Optional approved service keys (strictly typed & parity-checked across C/D except
  `container_name`, which must differ and never match baseline): `healthcheck`,
  `stop_grace_period`, `logging`, `labels`, `container_name`, `privileged` (strict `False`
  only), `read_only`, `init`, `stdin_open`, `tty`, `security_opt`.
- Branch-specific differences allowed: top-level `name`, `ports[0].published`,
  `volumes.<logical>.name`, `networks.<logical>.name`, and distinct `container_name`.
- Everything else (e.g., `volumes_from`, `tmpfs`, `command`, `entrypoint`, `user`,
  `env_file`, `extra_hosts`, `build`, `cap_add`, `devices`, `pid`, `ipc`, `userns_mode`,
  `network_mode`, `expose`, `secrets`, `configs`, extra env vars) is rejected.

Secret handling:
- Private internal helper `_verify_branch_compose_internal` computes an in-memory SHA-256
  digest of `WEBUI_SECRET_KEY`. Public `verify_branch_compose_config` and
  `verify_pair_compose_configs` NEVER return `_secret_fp`, `_env_snapshot`, raw secrets,
  secret prefixes, lengths, or digests — booleans only.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from typing import Any

import prep_model as pm

EXPECTED_DATA_TARGET = "/app/backend/data"
EXPECTED_CONTAINER_PORT = 8080
EXPECTED_MIN_SECRET_CHARS = 32
EXPECTED_MEM_LIMIT_BYTES = 3 * 1024**3  # 3g

EXPECTED_BRANCH_ENV: dict[str, str] = {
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

ALLOWED_TOP_LEVEL_KEYS = frozenset({"name", "services", "volumes", "networks"})
ALLOWED_SERVICE_KEYS = frozenset({
    "image",
    "restart",
    "mem_limit",
    "deploy",
    "volumes",
    "ports",
    "networks",
    "environment",
    "healthcheck",
    "stop_grace_period",
    "logging",
    "labels",
    "container_name",
    "privileged",
    "read_only",
    "init",
    "stdin_open",
    "tty",
    "security_opt",
})
ALLOWED_MOUNT_KEYS = frozenset({"type", "source", "target", "read_only", "volume"})
ALLOWED_MOUNT_VOLUME_KEYS = frozenset({"nocopy"})
ALLOWED_VOLUME_TOP_KEYS = frozenset({"external", "name"})
ALLOWED_NETWORK_TOP_KEYS = frozenset({"name", "external", "driver"})
ALLOWED_PORT_KEYS = frozenset({"mode", "host_ip", "published", "target", "protocol"})

_EXPLICIT_DISALLOWED_REASON: dict[str, str] = {
    "build": "unexpected_build_config",
    "volumes_from": "volumes_from_refused",
    "tmpfs": "tmpfs_overlay_refused",
    "command": "command_override_refused",
    "entrypoint": "entrypoint_override_refused",
    "user": "user_override_refused",
    "cap_add": "extra_capabilities_refused",
    "devices": "host_devices_refused",
    "expose": "unexpected_expose_directive",
    "network_mode": "unsafe_network_mode",
    "pid": "host_namespace_refused",
    "ipc": "host_namespace_refused",
    "userns_mode": "host_namespace_refused",
}

_PARITY_SERVICE_FIELDS = (
    "healthcheck",
    "stop_grace_period",
    "logging",
    "labels",
    "privileged",
    "read_only",
    "init",
    "stdin_open",
    "tty",
    "security_opt",
)

_SENSITIVE_ENV_RE = re.compile(r"(SECRET|TOKEN|PASSWORD|API_KEY|PRIVATE_KEY|CREDENTIAL)", re.IGNORECASE)
_MEM_SIZE_RE = re.compile(r"^([1-9][0-9]*)([bBkKmMgG]?)$")
_UNIT_MULT = {"": 1, "b": 1, "k": 1024, "m": 1024**2, "g": 1024**3}
_UNSAFE_NETWORK_MODES = ("host", "container:")


def _parse_memory_bytes(raw: Any) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw > 0 else None
    if not isinstance(raw, str):
        return None
    m = _MEM_SIZE_RE.match(raw.strip())
    if not m:
        return None
    return int(m.group(1)) * _UNIT_MULT[m.group(2).lower()]


def _extract_env_map(raw_env: Any, scope: str, findings: list[pm.PrepFinding]) -> dict[str, str] | None:
    if isinstance(raw_env, Mapping):
        out: dict[str, str] = {}
        for k, v in raw_env.items():
            if not isinstance(k, str) or not k:
                findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "invalid_env_entry", "environment keys must be non-empty strings", scope))
                return None
            if v is None:
                out[k] = ""
            elif isinstance(v, str):
                out[k] = v
            else:
                findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "invalid_env_value_type", f"environment value must be string or null: {k}", scope))
                return None
        return out
    if isinstance(raw_env, list):
        out = {}
        for item in raw_env:
            if not isinstance(item, str) or "=" not in item:
                findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "invalid_env_entry", "list environment entries must be KEY=VALUE strings", scope))
                return None
            k, v = item.split("=", 1)
            if not k:
                findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "invalid_env_entry", "environment key cannot be empty", scope))
                return None
            if k in out:
                findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "duplicate_env_key", f"duplicate environment key: {k}", scope))
                return None
            out[k] = v
        return out
    findings.append(pm.PrepFinding(pm.STATUS_INSUFFICIENT_EVIDENCE, "environment_missing_or_invalid", "service environment mapping or list is required", scope))
    return None


def _secret_fingerprint(env_map: Mapping[str, str]) -> tuple[bool, str | None]:
    """Compute an in-memory SHA-256 fingerprint of WEBUI_SECRET_KEY without exposing it."""
    val = env_map.get("WEBUI_SECRET_KEY")
    if not isinstance(val, str) or len(val) < EXPECTED_MIN_SECRET_CHARS:
        return False, None
    return True, hashlib.sha256(val.encode("utf-8")).hexdigest()


def _normalize_value(val: Any) -> Any:
    if isinstance(val, Mapping):
        return {str(k): _normalize_value(val[k]) for k in sorted(val.keys(), key=str)}
    if isinstance(val, list):
        return [_normalize_value(x) for x in val]
    return val


def _check_mounts(
    svc: Mapping[str, Any],
    volumes_top: Mapping[str, Any],
    branch: pm.BranchSpec,
    baseline_volume_name: str,
    expect_read_only: bool,
    scope: str,
    findings: list[pm.PrepFinding],
    *,
    compose_cli_json_defaults: bool = False,
    normalized_defaults: list[str] | None = None,
) -> dict[str, Any]:
    meta: dict[str, Any] = {"read_only": None, "nocopy": None}
    vols = svc.get("volumes")
    if not isinstance(vols, list) or len(vols) != 1:
        findings.append(
            pm.PrepFinding(
                pm.STATUS_CONFIG_MISMATCH,
                "unexpected_volume_mount_count",
                "service must define exactly one volume mount targeting /app/backend/data",
                scope,
            )
        )
        return meta

    mount = vols[0]
    if not isinstance(mount, Mapping):
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "invalid_volume_mount_entry", "volume mount must be a structured mapping (type/source/target/read_only)", scope))
        return meta

    extra_m_keys = sorted(str(k) for k in set(mount.keys()) - ALLOWED_MOUNT_KEYS)
    if extra_m_keys:
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_mount_field", f"unexpected mount field(s): {','.join(extra_m_keys)}", scope))

    mtype = mount.get("type")
    source = mount.get("source")
    target = mount.get("target")
    read_only = mount.get("read_only")
    vol_opts = mount.get("volume")

    if mtype != "volume":
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "non_volume_mount_refused", "bind/tmpfs/npipe mounts are not permitted for /app/backend/data", scope))
    if target != EXPECTED_DATA_TARGET:
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_mount_target", f"mount target must be {EXPECTED_DATA_TARGET}", scope))
    if "read_only" not in mount and compose_cli_json_defaults and expect_read_only is False:
        # Docker Compose v5.1.0 `config --format json` omits default `read_only: false` on rw mounts.
        meta["read_only"] = False
        if normalized_defaults is not None:
            normalized_defaults.append("mount.read_only_omitted_default_false")
    elif not isinstance(read_only, bool) or read_only != expect_read_only:
        findings.append(
            pm.PrepFinding(
                pm.STATUS_CONFIG_MISMATCH,
                "mount_readonly_role_mismatch",
                f"mount read_only must explicitly be boolean {expect_read_only}",
                scope,
            )
        )
    else:
        meta["read_only"] = read_only

    if vol_opts is not None:
        if not isinstance(vol_opts, Mapping):
            findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "invalid_mount_volume_options", "mount.volume must be a mapping", scope))
        else:
            extra_vo = sorted(str(k) for k in set(vol_opts.keys()) - ALLOWED_MOUNT_VOLUME_KEYS)
            if extra_vo:
                findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_mount_volume_option", f"unexpected mount.volume option(s): {','.join(extra_vo)}", scope))
            if "nocopy" in vol_opts:
                if not isinstance(vol_opts["nocopy"], bool):
                    findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "invalid_boolean_setting", "mount.volume.nocopy must be a boolean", scope))
                else:
                    meta["nocopy"] = vol_opts["nocopy"]

    if not isinstance(source, str) or not source:
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "missing_mount_source", "mount source logical volume name is required", scope))
        return meta
    if source.lower() == baseline_volume_name.lower() and not expect_read_only:
        findings.append(pm.PrepFinding(pm.STATUS_RESOURCE_CONFLICT, "baseline_mounted_writable", "original baseline volume must never be mounted writable", scope))

    if "docker.sock" in source.lower() or "docker.sock" in str(target).lower():
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "docker_socket_mount_refused", "mounting docker.sock is forbidden", scope))

    if set(volumes_top.keys()) != {source}:
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_top_level_volume_set", "top-level volumes must contain only the mounted branch volume", scope))

    vdef = volumes_top.get(source)
    if not isinstance(vdef, Mapping):
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "volume_definition_missing", "top-level volumes definition missing for mounted source", scope))
        return meta
    extra_vk = sorted(str(k) for k in set(vdef.keys()) - ALLOWED_VOLUME_TOP_KEYS)
    if extra_vk:
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_volume_definition_field", f"unexpected top-level volume field(s): {','.join(extra_vk)}", scope))
    if vdef.get("external") is not True:
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "volume_not_external", "branch volume override must set external: true", scope))
    actual_name = vdef.get("name")
    if actual_name != branch.volume_name:
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "volume_name_mismatch", "effective external volume name does not match branch plan", scope))
    if isinstance(actual_name, str) and actual_name.lower() == baseline_volume_name.lower() and not expect_read_only:
        findings.append(pm.PrepFinding(pm.STATUS_RESOURCE_CONFLICT, "baseline_volume_adopted_by_branch", "experimental branch must never adopt original baseline volume", scope))
    return meta


def _check_ports(
    svc: Mapping[str, Any],
    expected_port: int,
    scope: str,
    findings: list[pm.PrepFinding],
) -> dict[str, Any]:
    meta: dict[str, Any] = {"host_ip": None, "target": None, "protocol": None}
    ports = svc.get("ports")
    if not isinstance(ports, list) or len(ports) != 1:
        findings.append(
            pm.PrepFinding(
                pm.STATUS_CONFIG_MISMATCH,
                "unexpected_published_port_count",
                "service must publish exactly one loopback port mapping",
                scope,
            )
        )
        return meta
    p = ports[0]
    if not isinstance(p, Mapping):
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "invalid_port_entry", "port mapping must be a structured mapping", scope))
        return meta
    extra_pk = sorted(str(k) for k in set(p.keys()) - ALLOWED_PORT_KEYS)
    if extra_pk:
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_port_field", f"unexpected port field(s): {','.join(extra_pk)}", scope))

    mode = p.get("mode", "ingress")
    if mode != "ingress":
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_port_mode", "port mode must be 'ingress'", scope))
    host_ip = p.get("host_ip")
    published = p.get("published")
    target = p.get("target")
    protocol = p.get("protocol", "tcp")
    meta = {"host_ip": host_ip, "target": target, "protocol": protocol}

    if host_ip != "127.0.0.1":
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "non_loopback_port_binding", "published host_ip must strictly be 127.0.0.1", scope))
    pub_int: int | None = None
    if not isinstance(published, bool):
        if isinstance(published, int):
            pub_int = published
        elif isinstance(published, str) and published.isdigit():
            pub_int = int(published)
    if pub_int != expected_port:
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_host_port", "published host port does not match branch plan", scope))
    if isinstance(target, bool) or target != EXPECTED_CONTAINER_PORT:
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_container_port", f"target container port must be {EXPECTED_CONTAINER_PORT}", scope))
    if protocol != "tcp":
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_port_protocol", "port protocol must be tcp", scope))
    return meta


def _check_networks(
    config: Mapping[str, Any],
    svc: Mapping[str, Any],
    branch: pm.BranchSpec,
    scope: str,
    findings: list[pm.PrepFinding],
    *,
    compose_cli_json_defaults: bool = False,
    normalized_defaults: list[str] | None = None,
) -> tuple[set[str], dict[str, Any]]:
    effective_net_names: set[str] = set()
    net_meta: dict[str, Any] = {"driver": None}
    svc_nets = svc.get("networks")
    top_nets = config.get("networks")
    if not isinstance(svc_nets, Mapping) or len(svc_nets) != 1:
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_service_networks", "service must attach to exactly one isolated branch network", scope))
        return effective_net_names, net_meta
    if not isinstance(top_nets, Mapping):
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "missing_top_level_networks", "top-level networks mapping is required", scope))
        return effective_net_names, net_meta

    logical_net = next(iter(svc_nets))
    if set(top_nets.keys()) != {logical_net}:
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_top_level_network_set", "top-level networks must contain only the attached branch network", scope))
    if svc_nets[logical_net] is not None:
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_service_network_options", "service network attachment options are not permitted", scope))

    ndef = top_nets.get(logical_net)
    if not isinstance(ndef, Mapping):
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "network_definition_missing", "attached network missing from top-level networks", scope))
        return effective_net_names, net_meta
    extra_nk = sorted(str(k) for k in set(ndef.keys()) - ALLOWED_NETWORK_TOP_KEYS)
    if compose_cli_json_defaults and "ipam" in extra_nk and isinstance(ndef.get("ipam"), Mapping) and len(ndef["ipam"]) == 0:
        # Docker Compose v5.1.0 `config --format json` synthesizes empty `"ipam": {}` on default bridge networks.
        extra_nk = [k for k in extra_nk if k != "ipam"]
        if normalized_defaults is not None:
            normalized_defaults.append("network.ipam_empty_default")
    if extra_nk:
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_network_field", f"unexpected top-level network field(s): {','.join(extra_nk)}", scope))
    if "external" in ndef:
        if not isinstance(ndef["external"], bool):
            findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "invalid_boolean_setting", "network.external must be a boolean", scope))
        elif ndef["external"] is True:
            findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "external_network_refused", "experimental branch network must not be external/shared", scope))
    if "driver" in ndef:
        drv = ndef["driver"]
        if drv != "bridge":
            findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_network_driver", "branch network driver must be 'bridge'", scope))
        net_meta["driver"] = drv

    eff_name = ndef.get("name")
    if eff_name != branch.network_name:
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "network_name_mismatch", "effective network name does not match branch plan", scope))
    if isinstance(eff_name, str):
        effective_net_names.add(eff_name)
    return effective_net_names, net_meta


def _check_optional_service_fields(
    svc: Mapping[str, Any],
    baseline_volume_name: str,
    branch: pm.BranchSpec,
    scope: str,
    findings: list[pm.PrepFinding],
) -> tuple[dict[str, Any], str | None]:
    """Validate optional approved service keys strictly and collect normalized parity snapshot."""
    parity_extra: dict[str, Any] = {}
    container_name: str | None = None

    for key in _PARITY_SERVICE_FIELDS:
        if key not in svc:
            parity_extra[key] = None
            continue
        val = svc[key]
        if key == "privileged":
            if not isinstance(val, bool):
                findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "invalid_boolean_setting", "privileged must be strict boolean false if present", scope))
            elif val is True:
                findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "privileged_container_refused", "privileged containers are forbidden", scope))
            parity_extra[key] = val
        elif key in ("read_only", "init", "stdin_open", "tty"):
            if not isinstance(val, bool):
                findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "invalid_boolean_setting", f"{key} must be a strict boolean", scope))
            parity_extra[key] = val
        elif key in ("healthcheck", "logging"):
            if not isinstance(val, Mapping):
                findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, f"invalid_{key}_setting", f"{key} must be a mapping", scope))
            parity_extra[key] = _normalize_value(val)
        elif key == "labels":
            if not isinstance(val, Mapping) or not all(isinstance(k, str) and isinstance(v, str) for k, v in val.items()):
                findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "invalid_labels_setting", "labels must be a string-to-string mapping", scope))
            parity_extra[key] = _normalize_value(val)
        elif key == "security_opt":
            if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "invalid_security_opt_setting", "security_opt must be a list of strings", scope))
            parity_extra[key] = list(val) if isinstance(val, list) else None
        elif key == "stop_grace_period":
            if not isinstance(val, str) or not val.strip():
                findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "invalid_stop_grace_period", "stop_grace_period must be a non-empty duration string", scope))
            parity_extra[key] = val.strip() if isinstance(val, str) else None

    if "container_name" in svc:
        cn = svc["container_name"]
        if not isinstance(cn, str) or not cn.strip():
            findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "invalid_container_name", "container_name must be a non-empty string", scope))
        else:
            container_name = cn.strip()
            if baseline_volume_name.lower().removesuffix("_data") == container_name.lower():
                findings.append(pm.PrepFinding(pm.STATUS_RESOURCE_CONFLICT, "container_name_collides_with_baseline", "container_name must not match baseline project", scope))

    return parity_extra, container_name


def _verify_branch_compose_internal(
    config: Any,
    branch: Any,
    *,
    baseline_volume_name: Any,
    expect_read_only: bool = False,
    expected_mem_bytes: int = EXPECTED_MEM_LIMIT_BYTES,
    compose_cli_json_defaults: bool = False,
) -> tuple[dict[str, Any], str | None, dict[str, Any]]:
    """Internal branch verifier keeping secret fingerprint and parity snapshot off public return dicts."""
    findings: list[pm.PrepFinding] = []
    normalized_defaults: list[str] = []
    if not isinstance(branch, pm.BranchSpec):
        findings.append(pm.PrepFinding(pm.STATUS_MANUAL_INTERVENTION, "invalid_branch_spec_type", "branch must be a BranchSpec", "branch"))
        return _compose_public_result("branch", findings, False, set(), None), None, {}
    scope = branch.role if branch.role in ("control", "treatment") else "branch"
    if not isinstance(baseline_volume_name, str) or not baseline_volume_name:
        findings.append(pm.PrepFinding(pm.STATUS_MANUAL_INTERVENTION, "invalid_baseline_volume_name", "baseline_volume_name must be a non-empty string", scope))
        return _compose_public_result(scope, findings, False, set(), None), None, {}
    if not pm.is_strict_int(expected_mem_bytes) or expected_mem_bytes <= 0:
        findings.append(pm.PrepFinding(pm.STATUS_MANUAL_INTERVENTION, "invalid_expected_mem_bytes", "expected_mem_bytes must be a positive integer", scope))
        return _compose_public_result(scope, findings, False, set(), None), None, {}
    if not isinstance(expect_read_only, bool):
        findings.append(pm.PrepFinding(pm.STATUS_MANUAL_INTERVENTION, "invalid_expect_read_only", "expect_read_only must be a boolean", scope))
        return _compose_public_result(scope, findings, False, set(), None), None, {}
    if not isinstance(compose_cli_json_defaults, bool):
        findings.append(pm.PrepFinding(pm.STATUS_MANUAL_INTERVENTION, "invalid_compose_cli_json_defaults", "compose_cli_json_defaults must be a boolean", scope))
        return _compose_public_result(scope, findings, False, set(), None), None, {}

    secret_strong = False
    secret_fp: str | None = None
    effective_nets: set[str] = set()
    parsed_mem: int | None = None
    parity_snapshot: dict[str, Any] = {}

    if not isinstance(config, Mapping):
        findings.append(pm.PrepFinding(pm.STATUS_INSUFFICIENT_EVIDENCE, "compose_config_missing_or_invalid", "compose configuration must be a mapping", scope))
        return _compose_public_result(scope, findings, False, set(), None), None, {}

    # Top-level key allowlist.
    extra_top = sorted(str(k) for k in set(config.keys()) - ALLOWED_TOP_LEVEL_KEYS)
    if extra_top:
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_top_level_compose_key", f"unexpected top-level key(s): {','.join(extra_top)}", scope))

    if config.get("name") != branch.project_name:
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "project_name_mismatch", "compose project name does not match branch plan", scope))

    services = config.get("services")
    if not isinstance(services, Mapping) or set(services.keys()) != {branch.service_name}:
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_service_set", "compose config must contain only the expected branch service", scope))
        return _compose_public_result(scope, findings, False, set(), None), None, {}

    svc = services[branch.service_name]
    if not isinstance(svc, Mapping):
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "invalid_service_definition", "service definition must be a mapping", scope))
        return _compose_public_result(scope, findings, False, set(), None), None, {}

    # Strict service-key allowlist with specific codes for well-known disallowed fields.
    extra_svc_keys = sorted(str(k) for k in set(svc.keys()) - ALLOWED_SERVICE_KEYS)
    for k in extra_svc_keys:
        if compose_cli_json_defaults and k in ("command", "entrypoint") and svc.get(k) is None:
            # Docker Compose v5.1.0 `config --format json` emits explicit `null` when unset.
            normalized_defaults.append(f"service.{k}_null_unset")
            continue
        if k in ("pid", "ipc", "userns_mode"):
            val = svc.get(k)
            if val == "host":
                findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "host_namespace_refused", f"host {k} namespace is forbidden", scope))
            else:
                findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_service_field", f"unapproved service field: {k}", scope))
        elif k == "network_mode":
            val = svc.get(k)
            if not isinstance(val, str) or any(val == p or val.startswith(p) for p in _UNSAFE_NETWORK_MODES):
                findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unsafe_network_mode", "host or shared container network_mode is forbidden", scope))
            else:
                findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_network_mode", "custom network_mode is not permitted for matched branches", scope))
        elif k in _EXPLICIT_DISALLOWED_REASON:
            findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, _EXPLICIT_DISALLOWED_REASON[k], f"disallowed service field present: {k}", scope))
        else:
            findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_service_field", f"unapproved service field present: {k}", scope))

    # Image pinning and restart policy.
    if svc.get("image") != branch.pinned_image:
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "image_digest_mismatch", "service image does not match exact pinned digest", scope))
    if svc.get("restart") != "no":
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_restart_policy", "restart policy must explicitly be 'no'", scope))

    # Memory limit check (disallow conflicting mem_limit vs deploy.resources.limits.memory).
    raw_mem = svc.get("mem_limit")
    deploy_mem: Any = None
    if "deploy" in svc:
        dep = svc["deploy"]
        if not isinstance(dep, Mapping) or set(dep.keys()) - {"resources"}:
            findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_deploy_field", "deploy may only contain resources.limits.memory", scope))
        else:
            res = dep.get("resources")
            if not isinstance(res, Mapping) or set(res.keys()) - {"limits"}:
                findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_deploy_field", "deploy.resources may only contain limits.memory", scope))
            else:
                lim = res.get("limits")
                if not isinstance(lim, Mapping) or set(lim.keys()) - {"memory"}:
                    findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_deploy_field", "deploy.resources.limits may only contain memory", scope))
                else:
                    deploy_mem = lim.get("memory")
    parsed_mem_direct = _parse_memory_bytes(raw_mem) if raw_mem is not None else None
    parsed_mem_deploy = _parse_memory_bytes(deploy_mem) if deploy_mem is not None else None
    if raw_mem is not None and deploy_mem is not None and parsed_mem_direct != parsed_mem_deploy:
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "conflicting_mem_limits", "mem_limit and deploy.resources.limits.memory conflict", scope))
    parsed_mem = parsed_mem_direct if raw_mem is not None else parsed_mem_deploy
    if parsed_mem is None:
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "missing_or_invalid_mem_limit", "valid explicit memory limit is required", scope))
    elif parsed_mem != expected_mem_bytes:
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "mem_limit_mismatch", "memory limit does not match expected experimental constraint", scope))

    # Optional approved service fields.
    parity_extra, container_name = _check_optional_service_fields(svc, baseline_volume_name, branch, scope, findings)

    # Volumes, ports, networks.
    volumes_top = config.get("volumes")
    if not isinstance(volumes_top, Mapping):
        findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "missing_top_level_volumes", "top-level volumes mapping is required", scope))
        volumes_top = {}
    mount_meta = _check_mounts(
        svc,
        volumes_top,
        branch,
        baseline_volume_name,
        expect_read_only,
        scope,
        findings,
        compose_cli_json_defaults=compose_cli_json_defaults,
        normalized_defaults=normalized_defaults,
    )
    port_meta = _check_ports(svc, branch.port, scope, findings)
    effective_nets, net_meta = _check_networks(
        config,
        svc,
        branch,
        scope,
        findings,
        compose_cli_json_defaults=compose_cli_json_defaults,
        normalized_defaults=normalized_defaults,
    )

    # Environment allowlist + exact values + secret-safe handling.
    env_snapshot: dict[str, str] = {}
    env_map = _extract_env_map(svc.get("environment"), scope, findings)
    if env_map is not None:
        secret_strong, secret_fp = _secret_fingerprint(env_map)
        if not secret_strong:
            findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "secret_missing_or_weak", "WEBUI_SECRET_KEY must be present and meet minimum length (value not logged)", scope))
        for key, expected_val in EXPECTED_BRANCH_ENV.items():
            if key not in env_map:
                findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "required_env_missing", f"required environment variable missing: {key}", scope))
            elif env_map[key] != expected_val:
                findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "required_env_mismatch", f"environment variable differs from protocol default: {key}", scope))
            else:
                env_snapshot[key] = env_map[key]
        # Reject ALL unexpected env vars (flagging sensitive names specifically; never logging values).
        extra_env_keys = sorted(set(env_map.keys()) - set(EXPECTED_BRANCH_ENV.keys()) - {"WEBUI_SECRET_KEY"})
        for key in extra_env_keys:
            if _SENSITIVE_ENV_RE.search(key) and env_map[key] != "":
                findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_sensitive_env_set", f"unexpected non-empty sensitive setting: {key}", scope))
            else:
                findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "unexpected_env_setting", f"unexpected environment variable present: {key}", scope))
            env_snapshot[key] = "<unexpected>"

    parity_snapshot = {
        "image": svc.get("image"),
        "restart": svc.get("restart"),
        "mem_limit_bytes": parsed_mem,
        "env": env_snapshot,
        "mount": mount_meta,
        "port": port_meta,
        "network": net_meta,
        "optional": parity_extra,
        "container_name": container_name,
    }
    return (
        _compose_public_result(
            scope,
            findings,
            secret_strong,
            effective_nets,
            parsed_mem,
            compose_cli_json_defaults=compose_cli_json_defaults,
            normalized_defaults=normalized_defaults,
        ),
        secret_fp,
        parity_snapshot,
    )


def _compose_public_result(
    scope: str,
    findings: list[pm.PrepFinding],
    secret_strong: bool,
    effective_nets: set[str],
    mem_bytes: int | None,
    *,
    compose_cli_json_defaults: bool = False,
    normalized_defaults: list[str] | None = None,
) -> dict[str, Any]:
    st = pm.worst_status([f.status for f in findings])
    out: dict[str, Any] = {
        "scope": scope,
        "status": st,
        "config_ok": st == pm.STATUS_READY,
        "secret_present_and_strong": secret_strong,
        "effective_networks": sorted(effective_nets),
        "mem_limit_bytes": mem_bytes,
        "findings": [f.to_dict() for f in findings],
        "reasons": sorted({f.code for f in findings}),
    }
    if compose_cli_json_defaults:
        out["compose_verification_profile"] = "compose_v5_cli_json"
        out["compose_cli_defaults_normalized"] = sorted(set(normalized_defaults or ()))
    return out


def verify_branch_compose_config(
    config: Any,
    branch: Any,
    *,
    baseline_volume_name: Any,
    expect_read_only: bool = False,
    expected_mem_bytes: int = EXPECTED_MEM_LIMIT_BYTES,
    compose_cli_json_defaults: bool = False,
) -> dict[str, Any]:
    """Verify one sanitized Compose config dict without invoking Docker/Compose or returning secrets/digests."""
    public_res, _secret_fp, _parity = _verify_branch_compose_internal(
        config,
        branch,
        baseline_volume_name=baseline_volume_name,
        expect_read_only=expect_read_only,
        expected_mem_bytes=expected_mem_bytes,
        compose_cli_json_defaults=compose_cli_json_defaults,
    )
    return public_res


def verify_pair_compose_configs(
    plan: Any,
    control_config: Any,
    treatment_config: Any,
    *,
    expected_baseline_secret_sha256: str | None = None,
    require_baseline_secret_match: bool = False,
    expected_mem_bytes: int = EXPECTED_MEM_LIMIT_BYTES,
    compose_cli_json_defaults: bool = False,
) -> dict[str, Any]:
    """Verify control and treatment Compose configs independently and across the pair.

    When `require_baseline_secret_match=True` (enforced by `evaluate_preparation`), omitting
    `expected_baseline_secret_sha256` fails closed with `insufficient_evidence`. Standalone
    diagnostic comparisons may leave it `False` (`diagnostic_only: True` when omitted).
    """
    struct_ok, struct_findings = pm.has_valid_plan_structure(plan)
    if not struct_ok:
        st = pm.worst_status([f.status for f in struct_findings])
        return {
            "format": pm.PREP_FORMAT,
            "schema_version": pm.PREP_SCHEMA_VERSION,
            "section": "compose",
            "status": st,
            "exit_code": pm.exit_code_for_status(st),
            "compose_pair_ok": False,
            "diagnostic_only": False,
            "execution_authorized": False,
            "commands_executed": [],
            "secret_fingerprint_matches_between_branches": None,
            "secret_fingerprint_matches_baseline": None,
            "control": None,
            "treatment": None,
            "pair_findings": [f.to_dict() for f in struct_findings],
            "reasons": sorted({f.code for f in struct_findings}),
        }

    c_res, c_fp, c_par = _verify_branch_compose_internal(
        control_config,
        plan.control,
        baseline_volume_name=plan.baseline.volume_name,
        expect_read_only=False,
        expected_mem_bytes=expected_mem_bytes,
        compose_cli_json_defaults=compose_cli_json_defaults,
    )
    d_res, d_fp, d_par = _verify_branch_compose_internal(
        treatment_config,
        plan.treatment,
        baseline_volume_name=plan.baseline.volume_name,
        expect_read_only=False,
        expected_mem_bytes=expected_mem_bytes,
        compose_cli_json_defaults=compose_cli_json_defaults,
    )

    pair_findings: list[pm.PrepFinding] = []
    # Cross-branch network isolation.
    shared_nets = set(c_res["effective_networks"]) & set(d_res["effective_networks"])
    if shared_nets:
        pair_findings.append(pm.PrepFinding(pm.STATUS_RESOURCE_CONFLICT, "branches_share_network", "control and treatment must not share a network", "pair"))

    # Cross-branch container_name collision check (if specified).
    c_cn = c_par.get("container_name")
    d_cn = d_par.get("container_name")
    if c_cn is not None and d_cn is not None and c_cn.lower() == d_cn.lower():
        pair_findings.append(pm.PrepFinding(pm.STATUS_RESOURCE_CONFLICT, "branches_share_container_name", "control and treatment container_name must be distinct", "pair"))

    # Cross-branch normalized parity on all non-branch-specific settings.
    for field, code, msg in (
        ("image", "branch_image_mismatch", "control and treatment image digests must match"),
        ("restart", "branch_restart_mismatch", "control and treatment restart policies must match"),
        ("mem_limit_bytes", "branch_mem_limit_mismatch", "control and treatment memory limits must match"),
        ("env", "branch_env_mismatch", "control and treatment non-sensitive environment settings must match"),
        ("mount", "branch_mount_options_mismatch", "control and treatment mount options must match"),
        ("port", "branch_port_policy_mismatch", "control and treatment port host_ip/target/protocol must match"),
        ("network", "branch_network_options_mismatch", "control and treatment network driver options must match"),
        ("optional", "branch_optional_service_mismatch", "control and treatment optional service settings must match"),
    ):
        if c_par and d_par and c_par.get(field) != d_par.get(field):
            pair_findings.append(pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, code, msg, "pair"))

    # Secret consistency by in-memory SHA-256 comparison only (never expose fingerprint or raw secret).
    secret_pair_match: bool | None = None
    secret_baseline_match: bool | None = None
    diagnostic_only = False
    if c_fp is not None and d_fp is not None:
        secret_pair_match = (c_fp == d_fp)
        if not secret_pair_match:
            pair_findings.append(
                pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "secret_fingerprint_mismatch_between_branches", "control and treatment WEBUI_SECRET_KEY digests differ", "pair")
            )

    if expected_baseline_secret_sha256 is None:
        if require_baseline_secret_match:
            pair_findings.append(
                pm.PrepFinding(pm.STATUS_INSUFFICIENT_EVIDENCE, "baseline_secret_fingerprint_missing", "expected baseline WEBUI_SECRET_KEY SHA-256 is required for matched-pair readiness", "pair")
            )
        else:
            diagnostic_only = True
    elif not pm.is_hex64(expected_baseline_secret_sha256):
        secret_baseline_match = False
        pair_findings.append(
            pm.PrepFinding(pm.STATUS_INSUFFICIENT_EVIDENCE, "baseline_secret_fingerprint_invalid", "expected_baseline_secret_sha256 must be lowercase 64-hex", "pair")
        )
    elif c_fp is None or d_fp is None:
        secret_baseline_match = False
    else:
        secret_baseline_match = (c_fp == expected_baseline_secret_sha256 and d_fp == expected_baseline_secret_sha256)
        if not secret_baseline_match:
            pair_findings.append(
                pm.PrepFinding(pm.STATUS_CONFIG_MISMATCH, "secret_fingerprint_mismatch_vs_baseline", "branch WEBUI_SECRET_KEY digest does not match baseline", "pair")
            )

    all_statuses = [c_res["status"], d_res["status"]] + [f.status for f in pair_findings]
    st = pm.worst_status(all_statuses)
    return {
        "format": pm.PREP_FORMAT,
        "schema_version": pm.PREP_SCHEMA_VERSION,
        "section": "compose",
        "status": st,
        "exit_code": pm.exit_code_for_status(st),
        "compose_pair_ok": st == pm.STATUS_READY and not diagnostic_only,
        "diagnostic_only": diagnostic_only,
        "execution_authorized": False,
        "commands_executed": [],
        "secret_fingerprint_matches_between_branches": secret_pair_match,
        "secret_fingerprint_matches_baseline": secret_baseline_match,
        "control": c_res,
        "treatment": d_res,
        "pair_findings": [f.to_dict() for f in pair_findings],
        "reasons": sorted(set(c_res["reasons"]) | set(d_res["reasons"]) | {f.code for f in pair_findings}),
    }
