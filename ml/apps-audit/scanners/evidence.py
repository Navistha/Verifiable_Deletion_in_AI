"""Versioned internal ML 1 scan evidence builder and owner-only writer (scanner v0).

Schema version 2 (`ml1-scan-evidence`): bumped from unpublished v1 to remove the scientifically
unjustified `unclassified_raw_minus_logical` subtraction across mismatched units, separate
physical byte occurrences from logical text occurrences and distinct matching logical records,
separate complete totals (null when incomplete) from observed partial counts, and add explicit
per-method measurement states and store-policy classifications.

NOT Contract 5 or Contract 6 (both remain pending).

Observation semantics:
- present       positive hit detected (complete or partial; kept even when coverage is incomplete)
- not_observed  clean, complete scan with zero hits within this store's scope (never deletion proof)
- inconclusive  zero hits, but scan was incomplete, missing/unexpected, corrupt, or changed
- out_of_scope  explicitly excluded whole store unit or optional absent store (counts always null)

Per-method measurement_state:
- complete_zero
- complete_positive
- incomplete_partial_positive
- incomplete_unknown
- out_of_scope
"""
from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import snapshot_io as sio

EVIDENCE_FORMAT = "ml1-scan-evidence"
SCHEMA_VERSION = 2
SCANNER_VERSION = "ml1-openwebui-scanner-v0"
OUTCOMES = ("present", "not_observed", "inconclusive", "out_of_scope")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def build_observation_status(
    *,
    in_scope: bool,
    positive_hit: bool,
    coverage_complete: bool,
) -> str:
    """Derive observation status while keeping positive hits visible under partial coverage."""
    if not in_scope:
        return "out_of_scope"
    if positive_hit:
        return "present"
    if coverage_complete:
        return "not_observed"
    return "inconclusive"


def classify_measurement_state(
    *,
    in_scope: bool,
    complete: bool,
    complete_total: int | None,
    observed_partial: int | None,
) -> str:
    """Classify one method's count into the five explicit scientific measurement states."""
    if not in_scope:
        return "out_of_scope"
    if complete and complete_total is not None:
        return "complete_positive" if complete_total > 0 else "complete_zero"
    if observed_partial is not None and observed_partial > 0:
        return "incomplete_partial_positive"
    return "incomplete_unknown"


def write_private_evidence(
    out_dir: Path,
    documents: Mapping[str, Any],
    *,
    forbidden: Iterable[str] = (),
    home: str | None = None,
) -> dict[str, str]:
    """Sanitize, leak-check, and exclusively write owner-only 0600 JSON files + MANIFEST.sha256."""
    dc = sio.import_deploycheck()
    forbidden_list = [value for value in forbidden if value]
    rendered: dict[str, bytes] = {}
    for file_name, document in documents.items():
        if not dc.EVIDENCE_NAME_RE.fullmatch(file_name):
            raise ValueError("evidence file names must be lowercase words ending in .json")
        text = dc.sanitize_text(dc.render_json(document), home)
        dc.assert_clean(text, forbidden_list)
        if _EMAIL_RE.search(text):
            raise dc.UnsafeEvidence("an email-shaped value appears in the evidence")
        rendered[file_name] = text.encode("utf-8")

    out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(out_dir, 0o700)
    digests: dict[str, str] = {}
    for file_name, payload in sorted(rendered.items()):
        target = out_dir / file_name
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        digests[file_name] = hashlib.sha256(payload).hexdigest()

    manifest = "".join(f"{digest}  {file_name}\n" for file_name, digest in sorted(digests.items()))
    manifest_path = out_dir / "MANIFEST.sha256"
    mfd = os.open(manifest_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(mfd, "wb") as handle:
        handle.write(manifest.encode("utf-8"))
        handle.flush()
        os.fsync(handle.fileno())
    return digests


def build_store_observations(
    *,
    run_id: str,
    store_id: str,
    store_policy_state: str,
    inspection_method: str,
    canaries: tuple[Any, ...],
    in_scope: bool,
    coverage_complete: bool,
    has_raw: bool,
    has_logical: bool,
    files_inspected: int | None,
    bytes_inspected: int | None,
    physical_complete_by_canary: Mapping[str, int | None] | None,
    physical_partial_by_canary: Mapping[str, int | None] | None,
    matching_artifacts_by_canary: Mapping[str, int | None] | None = None,
    logical_occ_complete_by_canary: Mapping[str, int | None] | None = None,
    logical_occ_partial_by_canary: Mapping[str, int | None] | None = None,
    logical_rec_complete_by_canary: Mapping[str, int | None] | None = None,
    logical_rec_partial_by_canary: Mapping[str, int | None] | None = None,
    raw_complete: bool = False,
    logical_complete: bool = False,
    raw_breakdown_by_canary: Mapping[str, Mapping[str, int | None]] | None = None,
    error_codes: list[str] | None = None,
    limitations: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Build one observation record per canary with independent units and measurement states."""
    records: list[dict[str, Any]] = []
    for canary in canaries:
        cid = canary.canary_id
        phys_tot = physical_complete_by_canary.get(cid) if (in_scope and has_raw and raw_complete and physical_complete_by_canary) else None
        phys_part = physical_partial_by_canary.get(cid) if (in_scope and has_raw and physical_partial_by_canary) else None
        match_art = matching_artifacts_by_canary.get(cid) if (in_scope and has_raw and matching_artifacts_by_canary) else None

        logi_occ_tot = logical_occ_complete_by_canary.get(cid) if (in_scope and has_logical and logical_complete and logical_occ_complete_by_canary) else None
        logi_occ_part = logical_occ_partial_by_canary.get(cid) if (in_scope and has_logical and logical_occ_partial_by_canary) else None
        logi_rec_tot = logical_rec_complete_by_canary.get(cid) if (in_scope and has_logical and logical_complete and logical_rec_complete_by_canary) else None
        logi_rec_part = logical_rec_partial_by_canary.get(cid) if (in_scope and has_logical and logical_rec_partial_by_canary) else None

        phys_state = (
            classify_measurement_state(
                in_scope=in_scope,
                complete=raw_complete,
                complete_total=phys_tot,
                observed_partial=phys_part,
            )
            if has_raw
            else "not_applicable"
        )
        logi_state = (
            classify_measurement_state(
                in_scope=in_scope,
                complete=logical_complete,
                complete_total=logi_rec_tot,
                observed_partial=logi_rec_part,
            )
            if has_logical
            else "not_applicable"
        )

        positive = any(
            val is not None and val > 0
            for val in (phys_tot, phys_part, logi_occ_tot, logi_occ_part, logi_rec_tot, logi_rec_part)
        )
        status = build_observation_status(
            in_scope=in_scope,
            positive_hit=positive,
            coverage_complete=coverage_complete,
        )
        zero_established = bool(
            in_scope
            and coverage_complete
            and not positive
            and (not has_raw or phys_state == "complete_zero")
            and (not has_logical or logi_state == "complete_zero")
        )
        record: dict[str, Any] = {
            "run_id": run_id,
            "store_id": store_id,
            "store_policy_state": store_policy_state,
            "inspection_method": inspection_method,
            "canary_id": cid,
            "canary_kind": canary.kind,
            "marker_sha256": canary.marker_sha256,
            "observation_status": status,
            "coverage_status": "out_of_scope" if not in_scope else ("complete" if coverage_complete else "incomplete"),
            "zero_within_store_scope_established": zero_established,
            "physical_measurement_state": phys_state,
            "physical_occurrence_count": phys_tot,
            "physical_observed_partial_count": phys_part,
            "matching_artifacts_count": match_art,
            "logical_measurement_state": logi_state,
            "logical_text_occurrences": logi_occ_tot,
            "logical_observed_partial_text_occurrences": logi_occ_part,
            "logical_record_count": logi_rec_tot,
            "logical_observed_partial_record_count": logi_rec_part,
            "files_inspected": files_inspected if in_scope else None,
            "bytes_inspected": bytes_inspected if in_scope else None,
            "error_codes": list(error_codes or []),
            "limitations": list(limitations or []),
        }
        if in_scope and raw_breakdown_by_canary is not None and cid in raw_breakdown_by_canary:
            record["raw_breakdown"] = dict(raw_breakdown_by_canary[cid])
        records.append(record)
    return records


def aggregate_raw_store(
    raw_items: list[Any],
    canary_ids: list[str],
) -> tuple[dict[str, int | None], dict[str, int | None], dict[str, int | None], int, int, bool, list[str]]:
    """Aggregate raw file scan results without ever converting unknowns into zero totals.

    Returns (complete_totals, observed_partials, matching_artifacts, file_count, bytes_total, complete, errors).
    """
    errors: list[str] = []
    complete = True
    bytes_total = 0
    for item in raw_items:
        bytes_total += item.bytes_inspected
        if item.status != "ok":
            complete = False
            errors.append(f"{item.status}:{item.error_code or 'unknown'}")

    complete_totals: dict[str, int | None] = {}
    observed_partials: dict[str, int | None] = {}
    matching_artifacts: dict[str, int | None] = {}

    for cid in canary_ids:
        partial_sum = 0
        any_partial_known = False
        matched_files = 0
        for item in raw_items:
            p_val = item.partial_counts.get(cid)
            if p_val is not None:
                any_partial_known = True
                partial_sum += p_val
                if p_val > 0:
                    matched_files += 1
        if not raw_items:
            # Legitimate empty directory when raw_items == [] and complete is True.
            observed_partials[cid] = 0 if complete else None
            complete_totals[cid] = 0 if complete else None
            matching_artifacts[cid] = 0 if complete else None
        else:
            observed_partials[cid] = partial_sum if any_partial_known else None
            complete_totals[cid] = partial_sum if complete else None
            matching_artifacts[cid] = matched_files if (complete or matched_files > 0) else None

    return complete_totals, observed_partials, matching_artifacts, len(raw_items), bytes_total, complete, sorted(set(errors))
