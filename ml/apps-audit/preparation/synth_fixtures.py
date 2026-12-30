"""Shared synthetic fixtures and simulated evidence builders for offline P05 development (ML1 P05F2-F7 v2).

SYNTHETIC ONLY — never represents real Open WebUI runs, real credentials, real timing
calibration, or real experimental deletion findings. Clearly separates:
- Native `ml1-scan-evidence` v2 fields (`summary`, `observations`, `details`).
- Synthetic supplemental fields (`details.hot_journal_present`, `details.webui_db_row_counts`,
  `details.uploads_files`, `details.ownership_mappings_ok`, `details.chroma_components`,
  `cache_audit`, `bundle.evidence_origin`, `bundle.statistical_unit_meta`).

Also provides `build_real_f2_prep_report(tmp_dir, ...)` producing an authentic F2
`evaluate_preparation` v2 report backed by real F1 synthetic `manifest` + `archive` operations.
"""
from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path
from typing import Any

import compose_verify as cv
import prep_model as pm
import prep_qualify as pq

FAKE_SYNTH_SECRET = "FAKE_SYNTHETIC_FIXTURE_KEY_0123456789abcdef_NOT_REAL"
FAKE_SYNTH_SECRET_SHA256 = hashlib.sha256(FAKE_SYNTH_SECRET.encode("utf-8")).hexdigest()
FAKE_ARCHIVE_SHA256 = "a" * 64

SYNTH_CANARY_META: tuple[dict[str, str], ...] = (
    {"canary_id": "synth-target-01", "kind": "target", "marker_sha256": "1" * 64},
    {"canary_id": "synth-retained-01", "kind": "retained", "marker_sha256": "2" * 64},
    {"canary_id": "synth-neg-01", "kind": "negative_control", "marker_sha256": "3" * 64},
)


def make_synth_plan(
    *,
    pair_id: str = "open-webui-p05-synth-001",
    archive_sha256: str = FAKE_ARCHIVE_SHA256,
    archive_format: str = "pax",
    baseline_writable: bool = False,
) -> pm.PairIdentityPlan:
    return pm.PairIdentityPlan(
        pair_id=pair_id,
        baseline=pm.BaselineSpec(
            source_run_id="open-webui-p05a-synth",
            project_name="ml1-open-webui",
            volume_name="ml1-open-webui_data",
            network_name="ml1-open-webui_default",
            port=pm.PROVISIONAL_BASELINE_PORT,
            pinned_image=pm.PINNED_OPEN_WEBUI_IMAGE,
            writable_allowed=baseline_writable,
        ),
        archive=pm.ArchiveRef(
            archive_id="t0-synth-archive-001",
            archive_sha256=archive_sha256,
            archive_format=archive_format,
            source_run_id="open-webui-p05a-synth",
            baseline_volume_name="ml1-open-webui_data",
        ),
        control=pm.BranchSpec(
            role="control",
            project_name="ml1-open-webui-p05d-c",
            service_name="open-webui",
            volume_name="ml1-open-webui-p05d-c_data",
            network_name="ml1-open-webui-p05d-c_net",
            port=pm.PROVISIONAL_CONTROL_PORT,
            pinned_image=pm.PINNED_OPEN_WEBUI_IMAGE,
            source_archive_sha256=archive_sha256,
            source_run_id="open-webui-p05a-synth",
        ),
        treatment=pm.BranchSpec(
            role="treatment",
            project_name="ml1-open-webui-p05d-d",
            service_name="open-webui",
            volume_name="ml1-open-webui-p05d-d_data",
            network_name="ml1-open-webui-p05d-d_net",
            port=pm.PROVISIONAL_TREATMENT_PORT,
            pinned_image=pm.PINNED_OPEN_WEBUI_IMAGE,
            source_archive_sha256=archive_sha256,
            source_run_id="open-webui-p05a-synth",
        ),
    )


def make_synth_compose_config(branch: pm.BranchSpec, *, secret: str = FAKE_SYNTH_SECRET) -> dict[str, Any]:
    env = dict(cv.EXPECTED_BRANCH_ENV)
    env["WEBUI_SECRET_KEY"] = secret
    return {
        "name": branch.project_name,
        "services": {
            branch.service_name: {
                "image": branch.pinned_image,
                "restart": "no",
                "mem_limit": "3g",
                "volumes": [
                    {
                        "type": "volume",
                        "source": "data",
                        "target": cv.EXPECTED_DATA_TARGET,
                        "read_only": False,
                    }
                ],
                "ports": [
                    {
                        "mode": "ingress",
                        "host_ip": "127.0.0.1",
                        "published": branch.port,
                        "target": 8080,
                        "protocol": "tcp",
                    }
                ],
                "networks": {"branch_net": None},
                "environment": env,
            }
        },
        "volumes": {"data": {"external": True, "name": branch.volume_name}},
        "networks": {"branch_net": {"name": branch.network_name}},
    }


def make_synth_provenance_set(
    plan: pm.PairIdentityPlan,
    m0: dict[str, Any],
    m0_after: dict[str, Any],
    c_man: dict[str, Any],
    d_man: dict[str, Any],
) -> dict[str, pm.ObservationProvenance]:
    return {
        "baseline_provenance": pm.ObservationProvenance(
            evidence_id="ev-baseline-m0-synth",
            pair_id=plan.pair_id,
            observation_stage="baseline_m0",
            branch_role="baseline",
            expected_project_name=plan.baseline.project_name,
            expected_volume_name=plan.baseline.volume_name,
            expected_source_run_id=plan.baseline.source_run_id,
            archive_sha256=None,
            observed_entries_sha256=m0["entries_sha256"],
            observed_root_metadata_sha256=m0["root_metadata_sha256"],
            evidence_origin="synth-origin:baseline-m0",
        ),
        "baseline_after_provenance": pm.ObservationProvenance(
            evidence_id="ev-baseline-m0-after-synth",
            pair_id=plan.pair_id,
            observation_stage="baseline_m0_after",
            branch_role="baseline",
            expected_project_name=plan.baseline.project_name,
            expected_volume_name=plan.baseline.volume_name,
            expected_source_run_id=plan.baseline.source_run_id,
            archive_sha256=plan.archive.archive_sha256,
            observed_entries_sha256=m0_after["entries_sha256"],
            observed_root_metadata_sha256=m0_after["root_metadata_sha256"],
            evidence_origin="synth-origin:baseline-m0-after",
        ),
        "control_provenance": pm.ObservationProvenance(
            evidence_id="ev-control-m0-synth",
            pair_id=plan.pair_id,
            observation_stage="control_m0",
            branch_role="control",
            expected_project_name=plan.control.project_name,
            expected_volume_name=plan.control.volume_name,
            expected_source_run_id=plan.baseline.source_run_id,
            archive_sha256=plan.archive.archive_sha256,
            observed_entries_sha256=c_man["entries_sha256"],
            observed_root_metadata_sha256=c_man["root_metadata_sha256"],
            evidence_origin="synth-origin:control-clone-01",
        ),
        "treatment_provenance": pm.ObservationProvenance(
            evidence_id="ev-treatment-m0-synth",
            pair_id=plan.pair_id,
            observation_stage="treatment_m0",
            branch_role="treatment",
            expected_project_name=plan.treatment.project_name,
            expected_volume_name=plan.treatment.volume_name,
            expected_source_run_id=plan.baseline.source_run_id,
            archive_sha256=plan.archive.archive_sha256,
            observed_entries_sha256=d_man["entries_sha256"],
            observed_root_metadata_sha256=d_man["root_metadata_sha256"],
            evidence_origin="synth-origin:treatment-clone-01",
        ),
    }


def build_real_f2_prep_report(
    tmp_dir: Path,
    *,
    pair_id: str = "open-webui-p05-synth-001",
    measured_free_gib: float = 14.76,
    root_mode: int = 0o755,
) -> dict[str, Any]:
    """Generate an authentic F2 `evaluate_preparation` v2 report backed by real F1 synthetic fixtures."""
    mf, _ = pm.import_preservation()
    added = str(pm.PRESERVATION_DIR) not in sys.path
    if added:
        sys.path.insert(0, str(pm.PRESERVATION_DIR))
    try:
        import archive as ar
    finally:
        if added and str(pm.PRESERVATION_DIR) in sys.path:
            sys.path.remove(str(pm.PRESERVATION_DIR))

    src = tmp_dir / f"{pair_id}_src"
    c_dst = tmp_dir / f"{pair_id}_c"
    d_dst = tmp_dir / f"{pair_id}_d"
    tar_p = tmp_dir / f"{pair_id}_t0.tar"
    src.mkdir(mode=root_mode, parents=True, exist_ok=True)
    os.chmod(src, root_mode)
    (src / "uploads").mkdir(mode=0o755)
    doc = src / "uploads" / "doc.txt"
    doc.write_bytes(b"synthetic canary fixture\n")
    os.chmod(doc, 0o644)
    ns = 1_700_000_000_123_456_789
    for p in (doc, src / "uploads", src):
        os.utime(p, ns=(ns, ns))

    m0 = mf.build_manifest(src, label="baseline_m0")
    cr = ar.create_archive(src, tar_p, archive_format="pax", label="baseline_m0")
    val = ar.validate_archive(tar_p, return_raw_manifest=True)
    m0_after = mf.build_manifest(src, label="baseline_m0_after")
    for dst in (c_dst, d_dst):
        dst.mkdir(mode=root_mode)
        os.chmod(dst, root_mode)
        ar.extract_archive_safe(tar_p, dst)
        os.chmod(dst, root_mode)
    c_man = mf.build_manifest(c_dst, label="control_m0")
    d_man = mf.build_manifest(d_dst, label="treatment_m0")

    plan = make_synth_plan(pair_id=pair_id, archive_sha256=cr["archive_sha256"])
    prov = make_synth_provenance_set(plan, m0, m0_after, c_man, d_man)
    return pq.evaluate_preparation(
        plan,
        baseline_manifest=m0,
        baseline_manifest_after=m0_after,
        archive_validation=val,
        control_manifest=c_man,
        control_archive_sha256=cr["archive_sha256"],
        treatment_manifest=d_man,
        treatment_archive_sha256=cr["archive_sha256"],
        control_compose_config=make_synth_compose_config(plan.control),
        treatment_compose_config=make_synth_compose_config(plan.treatment),
        expected_baseline_secret_sha256=FAKE_SYNTH_SECRET_SHA256,
        measured_free_gib=measured_free_gib,
        **prov,
    )


def make_synth_scan_bundle(
    run_id: str,
    *,
    evidence_origin: str = "synthetic",
    snapshot_seed_tag: str | None = None,
    observation_id: str | None = None,
    branch_instance_id: str | None = None,
    target_uploads_status: str = "present",
    target_uploads_phys: int = 1,
    target_uploads_sha256: str = "4" * 64,
    retained_uploads_status: str = "present",
    retained_uploads_sha256: str = "5" * 64,
    target_db_logical: int = 1,
    target_db_raw: int = 2,
    retained_db_logical: int = 1,
    retained_db_raw: int = 2,
    target_owner_ok: bool = True,
    retained_owner_ok: bool = True,
    target_chroma_meta: int = 1,
    target_chroma_fts_content: int = 1,
    target_chroma_queue: int = 1,
    target_chroma_raw: int = 3,
    target_chroma_collection_present: bool = True,
    retained_chroma_meta: int = 1,
    retained_chroma_fts_content: int = 1,
    retained_chroma_queue: int = 1,
    retained_chroma_raw: int = 3,
    retained_chroma_collection_present: bool = True,
    hnsw_all_zero: bool = True,
    incomplete_stores: tuple[str, ...] = (),
    cache_excluded: bool = True,
    cache_clean: bool = True,
    cache_sha256_map: dict[str, str] | None = None,
    cache_symlink_map: dict[str, str] | None = None,
    neg_contaminated_store: str | None = None,
    hot_journal_present: bool = False,
    file_count: int = 5,
    user_count: int = 3,
    auth_count: int = 3,
) -> dict[str, Any]:
    """Build a synthetic `ml1-scan-evidence` v2 bundle with explicit origin and supplemental audit."""
    incomp = set(incomplete_stores)
    neg_hits: list[dict[str, Any]] = []
    store_policies: dict[str, str] = {
        "uploads": "required_inspected",
        "webui_db": "required_inspected",
        "vector_db": "required_inspected",
        "cache": "explicitly_excluded" if cache_excluded else "required_inspected",
    }
    if neg_contaminated_store == "other_artifacts":
        store_policies["other_artifacts"] = "inspected_unexpected_or_extra"

    def _obs_row(
        sid: str,
        cmeta: dict[str, str],
        *,
        phys: int | None,
        log_rec: int | None,
        log_occ: int | None,
        is_logical_store: bool,
    ) -> dict[str, Any]:
        is_excl = sid == "cache" and cache_excluded
        is_inc = sid in incomp
        is_neg_hit = neg_contaminated_store == sid and cmeta["kind"] == "negative_control"
        if is_excl:
            return {
                "run_id": run_id,
                "store_id": sid,
                "canary_id": cmeta["canary_id"],
                "canary_kind": cmeta["kind"],
                "marker_sha256": cmeta["marker_sha256"],
                "store_policy_state": "explicitly_excluded",
                "observation_status": "out_of_scope",
                "coverage_status": "out_of_scope",
                "zero_within_store_scope_established": False,
                "physical_measurement_state": "out_of_scope",
                "logical_measurement_state": "out_of_scope" if is_logical_store else "not_applicable",
                "physical_occurrence_count": None,
                "physical_observed_partial_count": None,
                "matching_artifacts_count": None,
                "logical_record_count": None,
                "logical_observed_partial_record_count": None,
                "logical_text_occurrences": None,
                "logical_observed_partial_text_occurrences": None,
                "files_inspected": None,
                "bytes_inspected": None,
                "error_codes": [],
            }
        if is_neg_hit:
            phys = max(phys or 0, 1)
            neg_hits.append({"store_id": sid, "canary_id": cmeta["canary_id"]})
        if is_inc and not is_neg_hit:
            return {
                "run_id": run_id,
                "store_id": sid,
                "canary_id": cmeta["canary_id"],
                "canary_kind": cmeta["kind"],
                "marker_sha256": cmeta["marker_sha256"],
                "store_policy_state": store_policies[sid],
                "observation_status": "inconclusive",
                "coverage_status": "incomplete",
                "zero_within_store_scope_established": False,
                "physical_measurement_state": "incomplete_unknown",
                "logical_measurement_state": "incomplete_unknown" if is_logical_store else "not_applicable",
                "physical_occurrence_count": None,
                "physical_observed_partial_count": 0,
                "matching_artifacts_count": None,
                "logical_record_count": None,
                "logical_observed_partial_record_count": 0 if is_logical_store else None,
                "logical_text_occurrences": None,
                "logical_observed_partial_text_occurrences": 0 if is_logical_store else None,
                "files_inspected": 0,
                "bytes_inspected": 0,
                "error_codes": ["read_failed"],
            }
        pos = (phys or 0) > 0 or (is_logical_store and (log_rec or 0) > 0)
        return {
            "run_id": run_id,
            "store_id": sid,
            "canary_id": cmeta["canary_id"],
            "canary_kind": cmeta["kind"],
            "marker_sha256": cmeta["marker_sha256"],
            "store_policy_state": store_policies[sid],
            "observation_status": "present" if pos else "not_observed",
            "coverage_status": "complete" if not is_inc else "incomplete",
            "zero_within_store_scope_established": (not pos and not is_inc),
            "physical_measurement_state": ("incomplete_partial_positive" if is_inc else ("complete_positive" if (phys or 0) > 0 else "complete_zero")),
            "logical_measurement_state": (
                "not_applicable" if not is_logical_store
                else ("complete_positive" if (log_rec or 0) > 0 else "complete_zero")
            ),
            "physical_occurrence_count": None if is_inc else (phys or 0),
            "physical_observed_partial_count": phys or 0,
            "matching_artifacts_count": None if is_inc else (1 if (phys or 0) > 0 else 0),
            "logical_record_count": None if (not is_logical_store or is_inc) else (log_rec or 0),
            "logical_observed_partial_record_count": None if not is_logical_store else (log_rec or 0),
            "logical_text_occurrences": None if (not is_logical_store or is_inc) else (log_occ or 0),
            "logical_observed_partial_text_occurrences": None if not is_logical_store else (log_occ or 0),
            "files_inspected": 1,
            "bytes_inspected": 100,
            "error_codes": ["read_failed"] if is_inc else [],
        }

    observations: list[dict[str, Any]] = []
    chroma_sum_t = target_chroma_meta + target_chroma_fts_content + target_chroma_queue
    chroma_sum_r = retained_chroma_meta + retained_chroma_fts_content + retained_chroma_queue

    for sid in store_policies:
        is_log = sid in ("webui_db", "vector_db")
        for cmeta in SYNTH_CANARY_META:
            kind = cmeta["kind"]
            if sid == "uploads":
                phys = target_uploads_phys if kind == "target" else (1 if kind == "retained" and retained_uploads_status == "present" else 0)
                if kind == "target" and target_uploads_status != "present":
                    phys = 0
                lrec = locc = None
            elif sid == "webui_db":
                phys = target_db_raw if kind == "target" else (retained_db_raw if kind == "retained" else 0)
                lrec = locc = (target_db_logical if kind == "target" else (retained_db_logical if kind == "retained" else 0))
            elif sid == "vector_db":
                phys = target_chroma_raw if kind == "target" else (retained_chroma_raw if kind == "retained" else 0)
                lrec = locc = (chroma_sum_t if kind == "target" else (chroma_sum_r if kind == "retained" else 0))
            else:
                phys = 0
                lrec = locc = None
            observations.append(_obs_row(sid, cmeta, phys=phys, log_rec=lrec, log_occ=locc, is_logical_store=is_log))

    neg_status = "contaminated" if neg_hits else ("inconclusive" if incomp else "clean")
    overall_complete = len(incomp) == 0
    if neg_hits:
        insp_class, exit_code = "contaminated", 1
    elif not overall_complete:
        insp_class, exit_code = "inconclusive", 4
    elif cache_excluded:
        insp_class, exit_code = "restricted_diagnostic_complete", 0
    else:
        insp_class, exit_code = "full_complete", 0

    snap_basis = f"{run_id}:{snapshot_seed_tag or 'default'}"
    return {
        "evidence_origin": evidence_origin,
        "synthetic_only": evidence_origin == "synthetic",
        "not_experimental_results": evidence_origin != "measured",
        "observation_id": observation_id if observation_id is not None else f"obs-{run_id}",
        "branch_instance_id": branch_instance_id if branch_instance_id is not None else f"inst-{run_id}",
        "summary": {
            "format": "ml1-scan-evidence",
            "schema_version": 2,
            "run_id": run_id,
            "exit_code": exit_code,
            "snapshot_id": "sha256:" + hashlib.sha256(snap_basis.encode()).hexdigest(),
            "snapshot_identity_basis": "content_sha256" if overall_complete else "unavailable",
            "snapshot_kind": "quiesced_copy",
            "snapshot_profile": "open-webui-pilot",
            "inspection_classification": insp_class,
            "coverage_complete_in_scope": overall_complete,
            "quiesced_snapshot_eligible": overall_complete and neg_status == "clean",
            "snapshot_changed_during_scan": False,
            "snapshot_change_codes": [],
            "discovery_issues": [],
            "meaningful_files_scanned": 5,
            "exclusions": [{"store_id": "cache", "reason": "excluded_for_non_cache_scan"}] if cache_excluded else [],
            "store_policies": store_policies,
            "negative_control_status": neg_status,
            "negative_control_clean": True if neg_status == "clean" else (False if neg_status == "contaminated" else None),
            "negative_control_hits": neg_hits,
        },
        "observations": {
            "format": "ml1-scan-evidence",
            "schema_version": 2,
            "run_id": run_id,
            "observations": observations,
        },
        "details": {
            "format": "ml1-scan-evidence",
            "schema_version": 2,
            "run_id": run_id,
            "hot_journal_present": hot_journal_present,
            "webui_db_row_counts": {"file": file_count, "user": user_count, "auth": auth_count},
            "uploads_files": {
                "target": {"status": target_uploads_status, "sha256": target_uploads_sha256 if target_uploads_status == "present" else None},
                "retained": {"status": retained_uploads_status, "sha256": retained_uploads_sha256 if retained_uploads_status == "present" else None},
            },
            "ownership_mappings_ok": {"target": target_owner_ok, "retained": retained_owner_ok},
            "chroma_components": {
                "target": {
                    "embedding_metadata": target_chroma_meta,
                    "embedding_fulltext_search_content": target_chroma_fts_content,
                    "embeddings_queue": target_chroma_queue,
                    "collection_present": target_chroma_collection_present,
                },
                "retained": {
                    "embedding_metadata": retained_chroma_meta,
                    "embedding_fulltext_search_content": retained_chroma_fts_content,
                    "embeddings_queue": retained_chroma_queue,
                    "collection_present": retained_chroma_collection_present,
                },
                "hnsw_data_level0_all_zero": hnsw_all_zero,
            },
        },
        "cache_audit": {
            "status": "clean" if cache_clean else "inconclusive",
            "files_sha256": cache_sha256_map if cache_sha256_map is not None else {"weights.bin": "c" * 64},
            "symlinks": cache_symlink_map if cache_symlink_map is not None else {"current.bin": "weights.bin"},
            "marker_hits": 0 if cache_clean else None,
        },
    }
