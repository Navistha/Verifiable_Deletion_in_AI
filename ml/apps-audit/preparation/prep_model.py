"""Experimental resource identity, observation provenance, isolation invariants, and status taxonomy (ML1 P05F2A v2).

Python 3.11 standard library only. Pure offline models and validation — zero Docker,
zero Compose execution, zero subprocesses, zero network calls, and zero real-data access.

Execution remains permanently disabled in F2A (`execution_authorized: False`).
Internal format only (NOT shared Contracts 5 or 6).
"""
from __future__ import annotations

import contextlib
import dataclasses
import re
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
APPS_AUDIT_DIR = HERE.parent
PRESERVATION_DIR = APPS_AUDIT_DIR / "preservation"
DEPLOYMENTS_DIR = APPS_AUDIT_DIR / "deployments"

PREP_FORMAT = "ml1-p05f2a-preparation"
PREP_SCHEMA_VERSION = 2

PINNED_OPEN_WEBUI_IMAGE = (
    "ghcr.io/open-webui/open-webui:v0.13.5"
    "@sha256:e0dc5a8bf5c71cadf339d1e7b9408b357da75fb2854f82cad57a1609fadf2a22"
)
ML1_PORT_BLOCK_MIN = 8300
ML1_PORT_BLOCK_MAX = 8399
PROVISIONAL_BASELINE_PORT = 8310
PROVISIONAL_CONTROL_PORT = 8311
PROVISIONAL_TREATMENT_PORT = 8312

OBSERVATION_STAGES = ("baseline_m0", "baseline_m0_after", "control_m0", "treatment_m0")
VALID_BRANCH_ROLES = ("baseline", "control", "treatment")

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_PINNED_IMAGE_RE = re.compile(r"^[a-z0-9._/:+-]+@sha256:[0-9a-f]{64}$")
_PAIR_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,62}$")
_ORIGIN_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:/-]{2,127}$")

# Canonical F2A status classifications and deterministic exit codes.
STATUS_READY = "ready_for_next_preparation_stage"
STATUS_INSUFFICIENT_EVIDENCE = "insufficient_evidence"
STATUS_INSUFFICIENT_STORAGE = "insufficient_storage"
STATUS_RESOURCE_CONFLICT = "resource_conflict"
STATUS_CONFIG_MISMATCH = "configuration_mismatch"
STATUS_BASELINE_MISMATCH = "baseline_mismatch"
STATUS_SOURCE_IMMUTABILITY_FAILURE = "source_immutability_failure"
STATUS_UNSUPPORTED_ENV = "unsupported_environment"
STATUS_PARTIAL_PREPARATION = "partial_preparation"
STATUS_MANUAL_INTERVENTION = "manual_intervention_required"

ALL_STATUSES = (
    STATUS_READY,
    STATUS_INSUFFICIENT_EVIDENCE,
    STATUS_INSUFFICIENT_STORAGE,
    STATUS_RESOURCE_CONFLICT,
    STATUS_CONFIG_MISMATCH,
    STATUS_BASELINE_MISMATCH,
    STATUS_SOURCE_IMMUTABILITY_FAILURE,
    STATUS_UNSUPPORTED_ENV,
    STATUS_PARTIAL_PREPARATION,
    STATUS_MANUAL_INTERVENTION,
)

STATUS_EXIT_CODES: dict[str, int] = {
    STATUS_READY: 0,
    STATUS_CONFIG_MISMATCH: 1,
    STATUS_BASELINE_MISMATCH: 1,
    STATUS_SOURCE_IMMUTABILITY_FAILURE: 1,
    STATUS_RESOURCE_CONFLICT: 2,
    STATUS_INSUFFICIENT_EVIDENCE: 3,
    STATUS_PARTIAL_PREPARATION: 3,
    STATUS_INSUFFICIENT_STORAGE: 4,
    STATUS_UNSUPPORTED_ENV: 4,
    STATUS_MANUAL_INTERVENTION: 5,
}

# Higher index = stronger precedence when combining multiple findings.
STATUS_PRECEDENCE = (
    STATUS_READY,
    STATUS_INSUFFICIENT_EVIDENCE,
    STATUS_PARTIAL_PREPARATION,
    STATUS_INSUFFICIENT_STORAGE,
    STATUS_UNSUPPORTED_ENV,
    STATUS_CONFIG_MISMATCH,
    STATUS_BASELINE_MISMATCH,
    STATUS_SOURCE_IMMUTABILITY_FAILURE,
    STATUS_RESOURCE_CONFLICT,
    STATUS_MANUAL_INTERVENTION,
)


def worst_status(statuses: list[str]) -> str:
    if not statuses:
        return STATUS_READY
    best = STATUS_READY
    best_rank = 0
    for st in statuses:
        if st not in STATUS_PRECEDENCE:
            return STATUS_MANUAL_INTERVENTION
        rank = STATUS_PRECEDENCE.index(st)
        if rank > best_rank:
            best = st
            best_rank = rank
    return best


def exit_code_for_status(status: str) -> int:
    return STATUS_EXIT_CODES.get(status, 5)


@contextlib.contextmanager
def _temp_sys_path(directory: Path) -> Iterator[None]:
    entry = str(directory)
    inserted = False
    if entry not in sys.path:
        sys.path.insert(0, entry)
        inserted = True
    try:
        yield
    finally:
        if inserted and entry in sys.path:
            sys.path.remove(entry)


def import_preservation() -> tuple[Any, Any]:
    """Import published F1 preservation `manifest` and `compare` modules read-only."""
    with _temp_sys_path(PRESERVATION_DIR):
        import compare
        import manifest
    return manifest, compare


def import_deploycheck() -> Any:
    """Import pure helper functions from `deploycheck` (never call Docker runners)."""
    with _temp_sys_path(DEPLOYMENTS_DIR):
        import deploycheck
    return deploycheck


def is_strict_int(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, int)


def is_hex64(value: Any) -> bool:
    return isinstance(value, str) and bool(_HEX64_RE.match(value))


@dataclasses.dataclass(frozen=True)
class PrepFinding:
    status: str
    code: str
    detail: str
    scope: str = "pair"

    def to_dict(self) -> dict[str, str]:
        return {
            "status": self.status,
            "code": self.code,
            "scope": self.scope,
            "detail": self.detail,
        }


@dataclasses.dataclass(frozen=True)
class BaselineSpec:
    source_run_id: str
    project_name: str
    volume_name: str
    network_name: str
    port: int
    pinned_image: str = PINNED_OPEN_WEBUI_IMAGE
    writable_allowed: bool = False  # Original baseline is protected evidence; never writable.


@dataclasses.dataclass(frozen=True)
class ArchiveRef:
    archive_id: str
    archive_sha256: str
    archive_format: str  # "pax" or "ustar"
    source_run_id: str
    baseline_volume_name: str


@dataclasses.dataclass(frozen=True)
class BranchSpec:
    role: str  # "control" or "treatment"
    project_name: str
    service_name: str
    volume_name: str
    network_name: str
    port: int
    pinned_image: str
    source_archive_sha256: str
    source_run_id: str
    writable: bool = True
    port_provisional: bool = True


@dataclasses.dataclass(frozen=True)
class PairIdentityPlan:
    pair_id: str
    baseline: BaselineSpec
    archive: ArchiveRef
    control: BranchSpec
    treatment: BranchSpec


@dataclasses.dataclass(frozen=True)
class ObservationProvenance:
    """Explicit offline provenance envelope binding a manifest observation to its intended resource.

    Distinguishes legitimately identical content hashes from reused/swapped/baseline-substituted
    evidence records. Does NOT prove independent physical Docker volumes exist — physical
    resource independence remains deferred to authorized runtime inspection (P05F2B / Step F).
    """

    evidence_id: str
    pair_id: str
    observation_stage: str  # one of OBSERVATION_STAGES
    branch_role: str  # "baseline" | "control" | "treatment"
    expected_project_name: str
    expected_volume_name: str
    expected_source_run_id: str
    archive_sha256: str | None  # None permitted only for baseline_m0 prior to export
    observed_entries_sha256: str
    observed_root_metadata_sha256: str
    evidence_origin: str  # opaque distinct capture origin identifier (never Python id/timestamp)


def _check_name(val: Any, code: str, scope: str, findings: list[PrepFinding]) -> None:
    if not isinstance(val, str) or not _NAME_RE.match(val):
        findings.append(PrepFinding(STATUS_RESOURCE_CONFLICT, code, "invalid or missing resource identifier", scope))


def _check_port(val: Any, code: str, scope: str, findings: list[PrepFinding]) -> None:
    if not is_strict_int(val) or not (ML1_PORT_BLOCK_MIN <= val <= ML1_PORT_BLOCK_MAX):
        findings.append(
            PrepFinding(
                STATUS_RESOURCE_CONFLICT,
                code,
                f"port must be an integer inside the assigned ML1 block {ML1_PORT_BLOCK_MIN}-{ML1_PORT_BLOCK_MAX}",
                scope,
            )
        )


def _check_image(val: Any, code: str, scope: str, findings: list[PrepFinding]) -> None:
    if not isinstance(val, str) or not _PINNED_IMAGE_RE.match(val):
        findings.append(
            PrepFinding(
                STATUS_CONFIG_MISMATCH,
                code,
                "image reference must be pinned with an immutable @sha256:<64-hex> digest",
                scope,
            )
        )


def _check_hex64(val: Any, code: str, scope: str, findings: list[PrepFinding]) -> None:
    if not is_hex64(val):
        findings.append(
            PrepFinding(
                STATUS_INSUFFICIENT_EVIDENCE,
                code,
                "expected lowercase 64-character SHA-256 hex digest",
                scope,
            )
        )


def has_valid_plan_structure(plan: Any) -> tuple[bool, list[PrepFinding]]:
    """Validate top-level and nested dataclass types before dereferencing any attribute."""
    findings: list[PrepFinding] = []
    if not isinstance(plan, PairIdentityPlan):
        findings.append(PrepFinding(STATUS_MANUAL_INTERVENTION, "invalid_plan_type", "plan must be a PairIdentityPlan"))
        return False, findings
    if not isinstance(plan.baseline, BaselineSpec):
        findings.append(PrepFinding(STATUS_MANUAL_INTERVENTION, "invalid_baseline_spec_type", "plan.baseline must be a BaselineSpec", "baseline"))
    if not isinstance(plan.archive, ArchiveRef):
        findings.append(PrepFinding(STATUS_MANUAL_INTERVENTION, "invalid_archive_ref_type", "plan.archive must be an ArchiveRef", "archive"))
    if not isinstance(plan.control, BranchSpec):
        findings.append(PrepFinding(STATUS_MANUAL_INTERVENTION, "invalid_control_spec_type", "plan.control must be a BranchSpec", "control"))
    if not isinstance(plan.treatment, BranchSpec):
        findings.append(PrepFinding(STATUS_MANUAL_INTERVENTION, "invalid_treatment_spec_type", "plan.treatment must be a BranchSpec", "treatment"))
    return len(findings) == 0, findings


def validate_pair_identity(plan: Any) -> dict[str, Any]:
    """Validate identity, digest pinning, provenance, and strict isolation of baseline/C/D."""
    struct_ok, findings = has_valid_plan_structure(plan)
    if not struct_ok:
        return _identity_report(findings, None)

    if not isinstance(plan.pair_id, str) or not _PAIR_ID_RE.match(plan.pair_id):
        findings.append(PrepFinding(STATUS_RESOURCE_CONFLICT, "invalid_pair_id", "pair_id must match lowercase identifier pattern"))

    b = plan.baseline
    a = plan.archive
    c = plan.control
    d = plan.treatment

    # Baseline protection invariant: never allow baseline to be marked writable.
    if b.writable_allowed is not False:
        findings.append(
            PrepFinding(
                STATUS_RESOURCE_CONFLICT,
                "baseline_marked_writable",
                "original baseline volume is protected evidence and must never be marked writable",
                "baseline",
            )
        )
    if not isinstance(b.source_run_id, str) or not _PAIR_ID_RE.match(b.source_run_id):
        findings.append(PrepFinding(STATUS_RESOURCE_CONFLICT, "invalid_baseline_run_id", "invalid baseline source_run_id", "baseline"))
    _check_name(b.project_name, "invalid_baseline_project", "baseline", findings)
    _check_name(b.volume_name, "invalid_baseline_volume", "baseline", findings)
    _check_name(b.network_name, "invalid_baseline_network", "baseline", findings)
    _check_port(b.port, "invalid_baseline_port", "baseline", findings)
    _check_image(b.pinned_image, "invalid_baseline_image", "baseline", findings)

    # Archive identity and provenance.
    if not isinstance(a.archive_id, str) or not _PAIR_ID_RE.match(a.archive_id):
        findings.append(PrepFinding(STATUS_INSUFFICIENT_EVIDENCE, "invalid_archive_id", "invalid archive_id", "archive"))
    _check_hex64(a.archive_sha256, "invalid_archive_sha256", "archive", findings)
    if a.archive_format not in ("pax", "ustar"):
        findings.append(PrepFinding(STATUS_UNSUPPORTED_ENV, "unsupported_archive_format", "archive_format must be 'pax' or 'ustar'", "archive"))
    if a.source_run_id != b.source_run_id:
        findings.append(PrepFinding(STATUS_BASELINE_MISMATCH, "archive_source_run_mismatch", "archive source_run_id does not match baseline", "archive"))
    if a.baseline_volume_name != b.volume_name:
        findings.append(PrepFinding(STATUS_BASELINE_MISMATCH, "archive_source_volume_mismatch", "archive baseline_volume_name does not match baseline", "archive"))

    # Per-branch identity, pinned image, and provenance checks.
    for expected_role, branch in (("control", c), ("treatment", d)):
        if branch.role != expected_role:
            findings.append(PrepFinding(STATUS_RESOURCE_CONFLICT, f"{expected_role}_role_mismatch", f"expected role '{expected_role}'", expected_role))
        _check_name(branch.project_name, f"invalid_{expected_role}_project", expected_role, findings)
        _check_name(branch.service_name, f"invalid_{expected_role}_service", expected_role, findings)
        _check_name(branch.volume_name, f"invalid_{expected_role}_volume", expected_role, findings)
        _check_name(branch.network_name, f"invalid_{expected_role}_network", expected_role, findings)
        _check_port(branch.port, f"invalid_{expected_role}_port", expected_role, findings)
        _check_image(branch.pinned_image, f"invalid_{expected_role}_image", expected_role, findings)
        if not isinstance(branch.writable, bool) or not branch.writable:
            findings.append(PrepFinding(STATUS_CONFIG_MISMATCH, f"{expected_role}_not_writable", "experimental branch clone must be writable", expected_role))
        if not isinstance(branch.port_provisional, bool):
            findings.append(PrepFinding(STATUS_CONFIG_MISMATCH, f"{expected_role}_port_provisional_invalid", "port_provisional must be boolean", expected_role))
        if branch.pinned_image != b.pinned_image:
            findings.append(PrepFinding(STATUS_CONFIG_MISMATCH, f"{expected_role}_image_mismatch", "branch pinned_image must match baseline pinned_image", expected_role))
        if branch.source_archive_sha256 != a.archive_sha256:
            findings.append(PrepFinding(STATUS_BASELINE_MISMATCH, f"{expected_role}_archive_provenance_mismatch", "branch must reference the exact shared archive SHA-256", expected_role))
        if branch.source_run_id != b.source_run_id:
            findings.append(PrepFinding(STATUS_BASELINE_MISMATCH, f"{expected_role}_source_run_mismatch", "branch source_run_id must match baseline", expected_role))

    # Pairwise uniqueness / isolation across baseline, control, and treatment (case-insensitive).
    for resource_kind, vals in (
        ("project", (("baseline", b.project_name), ("control", c.project_name), ("treatment", d.project_name))),
        ("volume", (("baseline", b.volume_name), ("control", c.volume_name), ("treatment", d.volume_name))),
        ("network", (("baseline", b.network_name), ("control", c.network_name), ("treatment", d.network_name))),
    ):
        seen: dict[str, str] = {}
        for owner, raw_name in vals:
            if not isinstance(raw_name, str):
                continue
            key = raw_name.lower()
            if key in seen:
                code = (
                    f"{resource_kind}_collides_with_baseline"
                    if "baseline" in (seen[key], owner)
                    else f"{resource_kind}_shared_between_branches"
                )
                findings.append(
                    PrepFinding(
                        STATUS_RESOURCE_CONFLICT,
                        code,
                        f"{resource_kind} name collides between {seen[key]} and {owner}",
                        "pair",
                    )
                )
            else:
                seen[key] = owner

    # Port uniqueness across baseline, control, and treatment.
    port_seen: dict[int, str] = {}
    for owner, port in (("baseline", b.port), ("control", c.port), ("treatment", d.port)):
        if not is_strict_int(port):
            continue
        if port in port_seen:
            findings.append(
                PrepFinding(
                    STATUS_RESOURCE_CONFLICT,
                    "port_collision",
                    f"host port collides between {port_seen[port]} and {owner}",
                    "pair",
                )
            )
        else:
            port_seen[port] = owner

    # Service identity must match between control and treatment.
    if c.service_name != d.service_name:
        findings.append(
            PrepFinding(
                STATUS_CONFIG_MISMATCH,
                "service_name_mismatch_between_branches",
                "control and treatment must use the same service identity",
                "pair",
            )
        )

    return _identity_report(findings, plan)


def validate_observation_provenance_set(
    plan: PairIdentityPlan,
    envelopes: Mapping[str, Any],
    manifests: Mapping[str, Mapping[str, Any] | None],
) -> tuple[bool, dict[str, bool], list[PrepFinding]]:
    """Validate explicit observation provenance across baseline_m0, baseline_m0_after, control_m0, treatment_m0.

    Legitimately identical content hashes pass when every observation has a distinct evidence_id,
    distinct evidence_origin (across baseline vs C vs D), and exact matching pair/stage/role/
    resource/archive/digest fields. Reused, missing, swapped, duplicated, or baseline-substituted
    evidence records are rejected.
    """
    expected_specs: dict[str, tuple[str, str, str, bool]] = {
        "baseline_m0": ("baseline", plan.baseline.project_name, plan.baseline.volume_name, False),
        "baseline_m0_after": ("baseline", plan.baseline.project_name, plan.baseline.volume_name, True),
        "control_m0": ("control", plan.control.project_name, plan.control.volume_name, True),
        "treatment_m0": ("treatment", plan.treatment.project_name, plan.treatment.volume_name, True),
    }
    findings: list[PrepFinding] = []
    stage_ok: dict[str, bool] = {st: False for st in OBSERVATION_STAGES}
    seen_evidence_ids: dict[str, str] = {}
    seen_origins: dict[str, str] = {}

    for stage in OBSERVATION_STAGES:
        raw_env = envelopes.get(stage)
        exp_role, exp_proj, exp_vol, require_archive = expected_specs[stage]
        stage_findings: list[PrepFinding] = []

        if raw_env is None:
            stage_findings.append(
                PrepFinding(STATUS_INSUFFICIENT_EVIDENCE, f"{stage}_provenance_missing", f"observation provenance required for {stage}", stage)
            )
            findings.extend(stage_findings)
            continue
        if not isinstance(raw_env, ObservationProvenance):
            stage_findings.append(
                PrepFinding(STATUS_MANUAL_INTERVENTION, f"{stage}_provenance_invalid_type", f"{stage} provenance must be an ObservationProvenance", stage)
            )
            findings.extend(stage_findings)
            continue

        if not isinstance(raw_env.evidence_id, str) or not _PAIR_ID_RE.match(raw_env.evidence_id):
            stage_findings.append(PrepFinding(STATUS_INSUFFICIENT_EVIDENCE, f"{stage}_invalid_evidence_id", "invalid evidence_id format", stage))
        else:
            eid_key = raw_env.evidence_id.lower()
            if eid_key in seen_evidence_ids:
                prev = seen_evidence_ids[eid_key]
                code = f"{stage}_reuses_baseline_evidence" if prev.startswith("baseline_") and exp_role != "baseline" else "duplicate_evidence_id"
                stage_findings.append(PrepFinding(STATUS_BASELINE_MISMATCH, code, f"evidence_id duplicated between {prev} and {stage}", stage))
            else:
                seen_evidence_ids[eid_key] = stage

        if not isinstance(raw_env.evidence_origin, str) or not _ORIGIN_RE.match(raw_env.evidence_origin):
            stage_findings.append(PrepFinding(STATUS_INSUFFICIENT_EVIDENCE, f"{stage}_invalid_evidence_origin", "invalid evidence_origin format", stage))
        else:
            orig_key = raw_env.evidence_origin.lower()
            if orig_key in seen_origins:
                prev = seen_origins[orig_key]
                code = f"{stage}_reuses_baseline_origin" if prev.startswith("baseline_") and exp_role != "baseline" else "duplicate_evidence_origin"
                stage_findings.append(PrepFinding(STATUS_BASELINE_MISMATCH, code, f"evidence_origin duplicated between {prev} and {stage}", stage))
            else:
                seen_origins[orig_key] = stage

        if raw_env.pair_id != plan.pair_id:
            stage_findings.append(PrepFinding(STATUS_BASELINE_MISMATCH, f"{stage}_pair_id_mismatch", "provenance pair_id does not match plan", stage))
        if raw_env.observation_stage != stage:
            stage_findings.append(PrepFinding(STATUS_BASELINE_MISMATCH, f"{stage}_observation_stage_mismatch", "provenance observation_stage does not match slot", stage))
        if raw_env.branch_role != exp_role:
            stage_findings.append(PrepFinding(STATUS_RESOURCE_CONFLICT, f"{stage}_branch_role_mismatch", f"expected branch_role '{exp_role}'", stage))
        if raw_env.expected_project_name != exp_proj:
            stage_findings.append(PrepFinding(STATUS_RESOURCE_CONFLICT, f"{stage}_project_mismatch", "provenance project does not match expected resource", stage))
        if raw_env.expected_volume_name != exp_vol:
            stage_findings.append(PrepFinding(STATUS_RESOURCE_CONFLICT, f"{stage}_volume_mismatch", "provenance volume does not match expected resource", stage))
        if raw_env.expected_source_run_id != plan.baseline.source_run_id:
            stage_findings.append(PrepFinding(STATUS_BASELINE_MISMATCH, f"{stage}_source_run_mismatch", "provenance source_run_id does not match baseline", stage))

        if require_archive:
            if raw_env.archive_sha256 is None:
                stage_findings.append(PrepFinding(STATUS_INSUFFICIENT_EVIDENCE, f"{stage}_provenance_archive_missing", "archive_sha256 required in provenance", stage))
            elif raw_env.archive_sha256 != plan.archive.archive_sha256:
                stage_findings.append(PrepFinding(STATUS_BASELINE_MISMATCH, f"{stage}_provenance_archive_mismatch", "provenance archive_sha256 does not match shared archive", stage))
        elif raw_env.archive_sha256 is not None and raw_env.archive_sha256 != plan.archive.archive_sha256:
            stage_findings.append(PrepFinding(STATUS_BASELINE_MISMATCH, f"{stage}_provenance_archive_mismatch", "baseline_m0 archive_sha256 does not match shared archive", stage))

        if not is_hex64(raw_env.observed_entries_sha256) or not is_hex64(raw_env.observed_root_metadata_sha256):
            stage_findings.append(PrepFinding(STATUS_INSUFFICIENT_EVIDENCE, f"{stage}_provenance_digest_invalid", "provenance manifest digests must be lowercase 64-hex", stage))
        else:
            man_doc = manifests.get(stage)
            if man_doc is not None:
                if raw_env.observed_entries_sha256 != man_doc.get("entries_sha256"):
                    stage_findings.append(PrepFinding(STATUS_BASELINE_MISMATCH, f"{stage}_provenance_entries_mismatch", "provenance entries_sha256 does not match supplied manifest", stage))
                if raw_env.observed_root_metadata_sha256 != man_doc.get("root_metadata_sha256"):
                    stage_findings.append(PrepFinding(STATUS_BASELINE_MISMATCH, f"{stage}_provenance_root_mismatch", "provenance root_metadata_sha256 does not match supplied manifest", stage))

        if not stage_findings:
            stage_ok[stage] = True
        findings.extend(stage_findings)

    return all(stage_ok.values()) and len(findings) == 0, stage_ok, findings


def _identity_report(findings: list[PrepFinding], plan: PairIdentityPlan | None) -> dict[str, Any]:
    st = worst_status([f.status for f in findings])
    return {
        "format": PREP_FORMAT,
        "schema_version": PREP_SCHEMA_VERSION,
        "section": "identity",
        "status": st,
        "exit_code": exit_code_for_status(st),
        "identity_ok": st == STATUS_READY,
        "execution_authorized": False,
        "commands_executed": [],
        "pair_id": plan.pair_id if isinstance(plan, PairIdentityPlan) else None,
        "baseline_protected_read_only": bool(
            isinstance(plan, PairIdentityPlan)
            and isinstance(plan.baseline, BaselineSpec)
            and plan.baseline.writable_allowed is False
        ),
        "findings": [f.to_dict() for f in findings],
        "reasons": sorted({f.code for f in findings}),
    }


def _strip_private_keys(obj: Any) -> Any:
    """Recursively drop any internal underscore-prefixed diagnostic keys before serialization."""
    if isinstance(obj, Mapping):
        return {k: _strip_private_keys(v) for k, v in obj.items() if not (isinstance(k, str) and k.startswith("_"))}
    if isinstance(obj, list):
        return [_strip_private_keys(item) for item in obj]
    return obj


def sanitize_report_dict(data: Mapping[str, Any]) -> str:
    """Render sanitized JSON via deploycheck (never executes external commands or exposes private keys)."""
    if not isinstance(data, Mapping):
        raise ValueError("sanitize_report_dict requires a mapping")
    dc = import_deploycheck()
    return str(dc.sanitize_text(dc.render_json(_strip_private_keys(data))))
