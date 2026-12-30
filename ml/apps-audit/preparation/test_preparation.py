"""Offline synthetic unit and integration tests for ML1 P05F2A v2 preparation helpers.

Uses temporary synthetic directories, real F1 preservation roundtrip/validate reports,
and in-memory Compose config dicts only. Zero Docker, zero Compose CLI execution, zero
network access, zero real data or shared/ml1/ reads, and fake secret sentinels only.
"""
from __future__ import annotations

import argparse
import ast
import contextlib
import copy
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import compose_verify as cv
import prep_model as pm
import prep_qualify as pq
import storage_gate as sg

# Synthetic secret sentinels (never real credentials). Assert NONE leak anywhere in outputs.
FAKE_SECRET = "FAKE_SYNTHETIC_SENTINEL_KEY_0123456789abcdef_DO_NOT_LEAK"
FAKE_SECRET_SHA256 = hashlib.sha256(FAKE_SECRET.encode("utf-8")).hexdigest()
ALT_FAKE_SECRET = "ALT_SYNTHETIC_SENTINEL_KEY_fedcba9876543210_DIFFERENT"
FAKE_API_KEY = "sk-FAKE-SYNTHETIC-SENTINEL-OPENAI-KEY-NEVER-LOG"
FAKE_ARCHIVE_SHA = "a" * 64


def _import_f1_cli() -> tuple[Any, Any, Any]:
    added = str(pm.PRESERVATION_DIR) not in sys.path
    if added:
        sys.path.insert(0, str(pm.PRESERVATION_DIR))
    try:
        import archive
        import manifest
        import preserve_cli
    finally:
        if added and str(pm.PRESERVATION_DIR) in sys.path:
            sys.path.remove(str(pm.PRESERVATION_DIR))
    return manifest, archive, preserve_cli


def _make_plan(
    *,
    archive_sha256: str = FAKE_ARCHIVE_SHA,
    archive_format: str = "pax",
    baseline_writable: bool = False,
) -> pm.PairIdentityPlan:
    return pm.PairIdentityPlan(
        pair_id="open-webui-p05d-synth-001",
        baseline=pm.BaselineSpec(
            source_run_id="open-webui-p05a-001",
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
            source_run_id="open-webui-p05a-001",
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
            source_run_id="open-webui-p05a-001",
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
            source_run_id="open-webui-p05a-001",
        ),
    )


def _make_compose_config(
    branch: pm.BranchSpec,
    *,
    secret: str = FAKE_SECRET,
    published_as_str: bool = False,
) -> dict[str, Any]:
    env = dict(cv.EXPECTED_BRANCH_ENV)
    env["WEBUI_SECRET_KEY"] = secret
    published: int | str = str(branch.port) if published_as_str else branch.port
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
                        "published": published,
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


def _make_provenance_set(
    plan: pm.PairIdentityPlan,
    m0: dict[str, Any],
    m0_after: dict[str, Any],
    c_man: dict[str, Any],
    d_man: dict[str, Any],
) -> dict[str, pm.ObservationProvenance]:
    return {
        "baseline_provenance": pm.ObservationProvenance(
            evidence_id="ev-baseline-m0-001",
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
            evidence_id="ev-baseline-m0-after-001",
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
            evidence_id="ev-control-m0-001",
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
            evidence_id="ev-treatment-m0-001",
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


def _build_synthetic_tree(root: Path, *, root_mode: int = 0o755, subsecond: bool = True) -> None:
    root.mkdir(mode=root_mode, parents=True, exist_ok=True)
    os.chmod(root, root_mode)
    uploads = root / "uploads"
    uploads.mkdir(mode=0o755)
    f1 = uploads / "doc.txt"
    f1.write_bytes(b"synthetic canary payload\n")
    os.chmod(f1, 0o644)
    cache = root / "cache"
    cache.mkdir(mode=0o755)
    blob = cache / "weights.bin"
    blob.write_bytes(b"\x00\x01\x02\x03" * 32)
    os.chmod(blob, 0o644)
    link = cache / "current.bin"
    os.symlink("weights.bin", link)
    ns = 1_700_000_000_123_456_789 if subsecond else 1_700_000_000_000_000_000
    for p in (f1, blob, uploads, cache, root):
        os.utime(p, ns=(ns, ns))


def _make_unsupported_ownership_manifest(base: dict[str, Any]) -> dict[str, Any]:
    mf, _ = pm.import_preservation()
    doc = copy.deepcopy(base)
    doc["ownership_supported"] = False
    doc["root_metadata"]["uid"] = None
    doc["root_metadata"]["gid"] = None
    for entry in doc["entries"]:
        entry["uid"] = None
        entry["gid"] = None
    doc["root_metadata_sha256"] = mf.compute_root_metadata_sha256(doc["root_metadata"])
    doc["entries_sha256"] = mf.compute_entries_sha256(doc["entries"])
    return doc


def _run_real_f1_roundtrip(
    pcli: Any, src: Path, tar_path: Path, restore_dir: Path, report_path: Path, fmt: str = "pax"
) -> dict[str, Any]:
    buf = io.StringIO()
    args = argparse.Namespace(
        root=str(src),
        archive=str(tar_path),
        restore_dir=str(restore_dir),
        report=str(report_path),
        format=fmt,
        label="synth-rt",
        chunk_size=65536,
        require_root_equivalence=True,
        show_paths=False,
    )
    with contextlib.redirect_stdout(buf):
        pcli._cmd_roundtrip(args)
    return json.loads(buf.getvalue())


def _prepare_f1_roundtrip_bundle(
    tmp: Path,
    *,
    archive_format: str = "pax",
    root_mode: int = 0o755,
    subsecond: bool = True,
) -> dict[str, Any]:
    mf, ar, pcli = _import_f1_cli()
    src = tmp / "baseline_src"
    c_dst = tmp / "control_vol"
    d_dst = tmp / "treatment_vol"
    tar_path = tmp / "t0.tar"

    _build_synthetic_tree(src, root_mode=root_mode, subsecond=subsecond)
    m0 = mf.build_manifest(src, label="baseline_m0")
    cr = ar.create_archive(src, tar_path, archive_format=archive_format, label="baseline_m0")
    val = ar.validate_archive(tar_path, return_raw_manifest=True)
    m0_after = mf.build_manifest(src, label="baseline_m0_after")

    c_dst.mkdir(mode=root_mode)
    os.chmod(c_dst, root_mode)
    ar.extract_archive_safe(tar_path, c_dst)
    os.chmod(c_dst, root_mode)
    c_man = mf.build_manifest(c_dst, label="control_m0")

    d_dst.mkdir(mode=root_mode)
    os.chmod(d_dst, root_mode)
    ar.extract_archive_safe(tar_path, d_dst)
    os.chmod(d_dst, root_mode)
    d_man = mf.build_manifest(d_dst, label="treatment_m0")

    plan = _make_plan(archive_sha256=cr["archive_sha256"], archive_format=archive_format)
    prov = _make_provenance_set(plan, m0, m0_after, c_man, d_man)
    return {
        "plan": plan,
        "src": src,
        "c_dst": c_dst,
        "d_dst": d_dst,
        "tar_path": tar_path,
        "m0": m0,
        "m0_after": m0_after,
        "archive_validation": val,
        "archive_sha256": cr["archive_sha256"],
        "c_man": c_man,
        "d_man": d_man,
        "prov": prov,
        "c_cfg": _make_compose_config(plan.control),
        "d_cfg": _make_compose_config(plan.treatment),
        "mf": mf,
        "ar": ar,
        "pcli": pcli,
    }


def _assert_decision_consistency(tc: unittest.TestCase, res: dict[str, Any]) -> None:
    """Assert invariant consistency across status, exit_code, verdicts, and safety flags."""
    tc.assertFalse(res["execution_authorized"])
    tc.assertEqual(res["commands_executed"], [])
    tc.assertFalse(res["application_equivalence_established"])
    tc.assertEqual(res["exit_code"], pm.exit_code_for_status(res["status"]))
    v = res["verdicts"]
    tc.assertFalse(v["archive_implies_full_volume_equivalence"])
    tc.assertFalse(v["physical_resource_independence_verified"])
    if v["matched_pair_eligible"]:
        tc.assertEqual(res["status"], pm.STATUS_READY)
        tc.assertEqual(res["exit_code"], 0)
        for k in (
            "identity_ok",
            "baseline_protected_read_only",
            "provenance_ok",
            "archive_structural_valid",
            "source_immutability_ok",
            "control_branch_eligible",
            "treatment_branch_eligible",
            "compose_pair_ok",
            "storage_gate_ok",
        ):
            tc.assertTrue(v[k], f"matched_pair_eligible=True but {k} is False")
    if res["status"] == pm.STATUS_READY:
        tc.assertTrue(v["matched_pair_eligible"])


class IdentityIsolationTest(unittest.TestCase):
    def test_valid_pair_identity(self) -> None:
        res = pm.validate_pair_identity(_make_plan())
        self.assertEqual(res["status"], pm.STATUS_READY)
        self.assertEqual(res["exit_code"], 0)
        self.assertTrue(res["identity_ok"])
        self.assertTrue(res["baseline_protected_read_only"])
        self.assertFalse(res["execution_authorized"])
        self.assertEqual(res["commands_executed"], [])

    def test_baseline_writable_refused(self) -> None:
        res = pm.validate_pair_identity(_make_plan(baseline_writable=True))
        self.assertEqual(res["status"], pm.STATUS_RESOURCE_CONFLICT)
        self.assertIn("baseline_marked_writable", res["reasons"])
        self.assertFalse(res["baseline_protected_read_only"])

    def test_case_insensitive_collisions_with_baseline_and_between_branches(self) -> None:
        base = _make_plan()
        p_proj = pm.PairIdentityPlan(
            pair_id=base.pair_id,
            baseline=base.baseline,
            archive=base.archive,
            control=pm.BranchSpec(**{**base.control.__dict__, "project_name": "ML1-OPEN-WEBUI"}),
            treatment=base.treatment,
        )
        r1 = pm.validate_pair_identity(p_proj)
        self.assertIn("project_collides_with_baseline", r1["reasons"])
        self.assertEqual(r1["status"], pm.STATUS_RESOURCE_CONFLICT)

        p_vol = pm.PairIdentityPlan(
            pair_id=base.pair_id,
            baseline=base.baseline,
            archive=base.archive,
            control=base.control,
            treatment=pm.BranchSpec(**{**base.treatment.__dict__, "volume_name": "ML1-OPEN-WEBUI-P05D-C_DATA"}),
        )
        self.assertIn("volume_shared_between_branches", pm.validate_pair_identity(p_vol)["reasons"])

        p_net = pm.PairIdentityPlan(
            pair_id=base.pair_id,
            baseline=base.baseline,
            archive=base.archive,
            control=base.control,
            treatment=pm.BranchSpec(**{**base.treatment.__dict__, "network_name": base.control.network_name.upper()}),
        )
        self.assertIn("network_shared_between_branches", pm.validate_pair_identity(p_net)["reasons"])

    def test_ports_unpinned_image_provenance_and_service_mismatch(self) -> None:
        base = _make_plan()
        bad_port = pm.PairIdentityPlan(
            pair_id=base.pair_id,
            baseline=base.baseline,
            archive=base.archive,
            control=pm.BranchSpec(**{**base.control.__dict__, "port": True}),  # type: ignore[arg-type]
            treatment=pm.BranchSpec(**{**base.treatment.__dict__, "port": 8310}),
        )
        r1 = pm.validate_pair_identity(bad_port)
        self.assertIn("invalid_control_port", r1["reasons"])
        self.assertIn("port_collision", r1["reasons"])

        out_of_block = pm.PairIdentityPlan(
            pair_id=base.pair_id,
            baseline=base.baseline,
            archive=base.archive,
            control=pm.BranchSpec(**{**base.control.__dict__, "port": 9000}),
            treatment=base.treatment,
        )
        self.assertIn("invalid_control_port", pm.validate_pair_identity(out_of_block)["reasons"])

        unpinned = pm.PairIdentityPlan(
            pair_id=base.pair_id,
            baseline=base.baseline,
            archive=base.archive,
            control=pm.BranchSpec(**{**base.control.__dict__, "pinned_image": "ghcr.io/open-webui/open-webui:latest"}),
            treatment=pm.BranchSpec(**{**base.treatment.__dict__, "service_name": "other-svc"}),
        )
        r2 = pm.validate_pair_identity(unpinned)
        self.assertIn("invalid_control_image", r2["reasons"])
        self.assertIn("control_image_mismatch", r2["reasons"])
        self.assertIn("service_name_mismatch_between_branches", r2["reasons"])

        bad_arch = pm.PairIdentityPlan(
            pair_id=base.pair_id,
            baseline=base.baseline,
            archive=pm.ArchiveRef(
                archive_id="bad-arch",
                archive_sha256="b" * 64,
                archive_format="zip",
                source_run_id="other-run-001",
                baseline_volume_name="other_vol",
            ),
            control=base.control,
            treatment=base.treatment,
        )
        r3 = pm.validate_pair_identity(bad_arch)
        self.assertIn("archive_source_run_mismatch", r3["reasons"])
        self.assertIn("archive_source_volume_mismatch", r3["reasons"])
        self.assertIn("unsupported_archive_format", r3["reasons"])
        self.assertIn("control_archive_provenance_mismatch", r3["reasons"])


class ComposeVerifyTest(unittest.TestCase):
    def test_valid_pair_compose_with_legitimate_fields_and_zero_secret_leak(self) -> None:
        plan = _make_plan()
        c_cfg = _make_compose_config(plan.control, published_as_str=True)
        d_cfg = _make_compose_config(plan.treatment)
        # Add legitimate fields from committed open-webui/compose.yaml.
        for cfg, cname in ((c_cfg, "ml1-ow-c"), (d_cfg, "ml1-ow-d")):
            svc = cfg["services"]["open-webui"]
            svc["healthcheck"] = {"test": ["CMD-SHELL", "curl -sf http://localhost:8080/health"], "interval": "15s"}
            svc["stop_grace_period"] = "30s"
            svc["logging"] = {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}}
            svc["privileged"] = False
            svc["container_name"] = cname
            svc["volumes"][0]["volume"] = {"nocopy": True}
            cfg["networks"]["branch_net"]["external"] = False
            cfg["networks"]["branch_net"]["driver"] = "bridge"
        d_svc = d_cfg["services"]["open-webui"]
        del d_svc["mem_limit"]
        d_svc["deploy"] = {"resources": {"limits": {"memory": "3G"}}}
        d_svc["environment"] = [f"{k}={v}" for k, v in d_svc["environment"].items()]

        res = cv.verify_pair_compose_configs(
            plan,
            c_cfg,
            d_cfg,
            expected_baseline_secret_sha256=FAKE_SECRET_SHA256,
            require_baseline_secret_match=True,
        )
        self.assertEqual(res["status"], pm.STATUS_READY)
        self.assertTrue(res["compose_pair_ok"])
        self.assertFalse(res["diagnostic_only"])
        self.assertTrue(res["secret_fingerprint_matches_between_branches"])
        self.assertTrue(res["secret_fingerprint_matches_baseline"])
        raw_json = json.dumps(res)
        rendered = pm.sanitize_report_dict(res)
        for text in (raw_json, rendered):
            self.assertNotIn(FAKE_SECRET, text)
            self.assertNotIn(FAKE_SECRET_SHA256, text)
            self.assertNotIn("_secret_fp", text)
            self.assertNotIn("_env_snapshot", text)

    def test_finding1_all_six_compose_overrides_and_extra_env_refused(self) -> None:
        plan = _make_plan()
        cases = [
            ("volumes_from", lambda s: s.__setitem__("volumes_from", ["other"]), "volumes_from_refused"),
            ("tmpfs", lambda s: s.__setitem__("tmpfs", ["/app/backend/data/cache"]), "tmpfs_overlay_refused"),
            ("command", lambda s: s.__setitem__("command", ["sh", "-c", "sleep 1"]), "command_override_refused"),
            ("user", lambda s: s.__setitem__("user", "1000:1000"), "user_override_refused"),
            ("privileged_str", lambda s: s.__setitem__("privileged", "true"), "invalid_boolean_setting"),
            ("extra_env", lambda s: s["environment"].__setitem__("UNEXPECTED_SETTING", "1"), "unexpected_env_setting"),
            ("entrypoint", lambda s: s.__setitem__("entrypoint", ["/bin/sh"]), "entrypoint_override_refused"),
            ("env_file", lambda s: s.__setitem__("env_file", [".env.evil"]), "unexpected_service_field"),
        ]
        for label, mutate, expected_code in cases:
            with self.subTest(case=label):
                c_cfg = _make_compose_config(plan.control)
                d_cfg = _make_compose_config(plan.treatment)
                mutate(c_cfg["services"]["open-webui"])
                res = cv.verify_pair_compose_configs(
                    plan, c_cfg, d_cfg, expected_baseline_secret_sha256=FAKE_SECRET_SHA256, require_baseline_secret_match=True
                )
                self.assertFalse(res["compose_pair_ok"], label)
                self.assertEqual(res["status"], pm.STATUS_CONFIG_MISMATCH, label)
                self.assertIn(expected_code, res["reasons"], label)

    def test_finding5_single_and_pair_never_expose_secret_fp_and_baseline_required(self) -> None:
        plan = _make_plan()
        c_cfg = _make_compose_config(plan.control)
        d_cfg = _make_compose_config(plan.treatment)

        single = cv.verify_branch_compose_config(c_cfg, plan.control, baseline_volume_name=plan.baseline.volume_name)
        self.assertNotIn("_secret_fp", single)
        self.assertNotIn("_env_snapshot", single)
        for text in (json.dumps(single), pm.sanitize_report_dict(single)):
            self.assertNotIn(FAKE_SECRET, text)
            self.assertNotIn(FAKE_SECRET_SHA256, text)

        # Malformed single-branch call also leaks nothing.
        bad_single = cv.verify_branch_compose_config({"services": {"open-webui": {"environment": {"WEBUI_SECRET_KEY": FAKE_SECRET}}}}, plan.control, baseline_volume_name=plan.baseline.volume_name)
        self.assertNotIn("_secret_fp", bad_single)
        self.assertNotIn(FAKE_SECRET, json.dumps(bad_single))
        self.assertNotIn(FAKE_SECRET_SHA256, json.dumps(bad_single))

        # Diagnostic mode (baseline digest omitted) marks diagnostic_only=True and compose_pair_ok=False.
        diag = cv.verify_pair_compose_configs(plan, c_cfg, d_cfg)
        self.assertTrue(diag["diagnostic_only"])
        self.assertFalse(diag["compose_pair_ok"])
        self.assertIsNone(diag["secret_fingerprint_matches_baseline"])

        # Strict mode (used by evaluate_preparation) fails closed on missing baseline digest.
        strict_miss = cv.verify_pair_compose_configs(plan, c_cfg, d_cfg, require_baseline_secret_match=True)
        self.assertEqual(strict_miss["status"], pm.STATUS_INSUFFICIENT_EVIDENCE)
        self.assertIn("baseline_secret_fingerprint_missing", strict_miss["reasons"])
        self.assertFalse(strict_miss["compose_pair_ok"])

        # Invalid baseline digest format rejected cleanly.
        strict_bad = cv.verify_pair_compose_configs(
            plan, c_cfg, d_cfg, expected_baseline_secret_sha256="NOT_A_SHA", require_baseline_secret_match=True
        )
        self.assertIn("baseline_secret_fingerprint_invalid", strict_bad["reasons"])
        self.assertFalse(strict_bad["compose_pair_ok"])

    def test_volume_mount_and_baseline_adoption_guards(self) -> None:
        plan = _make_plan()
        c_cfg = _make_compose_config(plan.control)
        d_cfg = _make_compose_config(plan.treatment)
        c_cfg["services"]["open-webui"]["volumes"][0]["type"] = "bind"
        c_cfg["services"]["open-webui"]["volumes"][0]["read_only"] = True
        c_cfg["volumes"]["data"]["external"] = False
        d_cfg["volumes"]["data"]["name"] = "ML1-OPEN-WEBUI_DATA"

        res = cv.verify_pair_compose_configs(plan, c_cfg, d_cfg, expected_baseline_secret_sha256=FAKE_SECRET_SHA256)
        for code in ("non_volume_mount_refused", "mount_readonly_role_mismatch", "volume_not_external", "baseline_volume_adopted_by_branch"):
            self.assertIn(code, res["reasons"])
        self.assertEqual(res["status"], pm.STATUS_RESOURCE_CONFLICT)

        sock_cfg = _make_compose_config(plan.control)
        sock_cfg["services"]["open-webui"]["volumes"][0]["target"] = "/var/run/docker.sock"
        rs = cv.verify_branch_compose_config(sock_cfg, plan.control, baseline_volume_name=plan.baseline.volume_name)
        self.assertIn("docker_socket_mount_refused", rs["reasons"])
        self.assertIn("unexpected_mount_target", rs["reasons"])

    def test_ports_networks_privileges_build_mem_and_cross_branch_parity_guards(self) -> None:
        plan = _make_plan()
        c_cfg = _make_compose_config(plan.control)
        d_cfg = _make_compose_config(plan.treatment)
        cs = c_cfg["services"]["open-webui"]
        cs["build"] = {"context": "."}
        cs["restart"] = "always"
        cs["privileged"] = True
        cs["pid"] = "host"
        cs["cap_add"] = ["NET_ADMIN"]
        cs["devices"] = ["/dev/fuse:/dev/fuse"]
        cs["mem_limit"] = "6g"
        cs["expose"] = ["9999"]
        cs["ports"][0]["host_ip"] = "0.0.0.0"
        cs["ports"][0]["protocol"] = "udp"
        cs["network_mode"] = "host"
        cs["stop_grace_period"] = "60s"
        d_cfg["services"]["open-webui"]["stop_grace_period"] = "30s"
        d_cfg["networks"]["branch_net"]["name"] = plan.control.network_name
        d_cfg["networks"]["branch_net"]["external"] = True
        c_cfg["extra_top"] = {}

        res = cv.verify_pair_compose_configs(plan, c_cfg, d_cfg, expected_baseline_secret_sha256=FAKE_SECRET_SHA256)
        for code in (
            "unexpected_top_level_compose_key",
            "unexpected_build_config",
            "unexpected_restart_policy",
            "privileged_container_refused",
            "host_namespace_refused",
            "extra_capabilities_refused",
            "host_devices_refused",
            "mem_limit_mismatch",
            "unexpected_expose_directive",
            "non_loopback_port_binding",
            "unexpected_port_protocol",
            "unsafe_network_mode",
            "external_network_refused",
            "branches_share_network",
            "branch_mem_limit_mismatch",
            "branch_optional_service_mismatch",
        ):
            self.assertIn(code, res["reasons"])

    def test_env_secret_mismatch_and_sensitive_key_never_leak(self) -> None:
        plan = _make_plan()
        c_cfg = _make_compose_config(plan.control, secret=FAKE_SECRET)
        d_cfg = _make_compose_config(plan.treatment, secret=ALT_FAKE_SECRET)
        c_cfg["services"]["open-webui"]["environment"]["OPENAI_API_KEY"] = FAKE_API_KEY
        del d_cfg["services"]["open-webui"]["environment"]["OFFLINE_MODE"]
        d_cfg["services"]["open-webui"]["environment"]["ENABLE_OPENAI_API"] = "true"

        res = cv.verify_pair_compose_configs(
            plan, c_cfg, d_cfg, expected_baseline_secret_sha256=FAKE_SECRET_SHA256, require_baseline_secret_match=True
        )
        self.assertFalse(res["compose_pair_ok"])
        self.assertFalse(res["secret_fingerprint_matches_between_branches"])
        self.assertFalse(res["secret_fingerprint_matches_baseline"])
        for code in ("unexpected_sensitive_env_set", "required_env_missing", "required_env_mismatch", "secret_fingerprint_mismatch_between_branches", "secret_fingerprint_mismatch_vs_baseline"):
            self.assertIn(code, res["reasons"])
        rendered = pm.sanitize_report_dict(res)
        for sentinel in (FAKE_SECRET, ALT_FAKE_SECRET, FAKE_API_KEY, FAKE_SECRET_SHA256):
            self.assertNotIn(sentinel, rendered)
            self.assertNotIn(sentinel, json.dumps(res))


class StorageGateTest(unittest.TestCase):
    def test_exact_thresholds_and_just_below_for_every_supported_stage(self) -> None:
        # Exact published Option A Lean sequential expectations:
        # min = 5.0 + 3.5 + peak, pref = min + 1.0 (fresh stage uses published rounded peak 2.0).
        remaining = 0.97
        for idx, (stage_id, delta) in enumerate(sg.OPTION_A_LEAN_STAGES):
            preds = sg.STAGE_IDS[:idx]
            peak = 2.0 if idx == 0 else round(remaining + 1.0, 4)
            expected_min = round(5.0 + 3.5 + peak, 4)
            expected_pref = round(expected_min + 1.0, 4)
            with self.subTest(stage=stage_id):
                r_below_min = sg.evaluate_storage_gate(round(expected_min - 0.01, 4), stage_id=stage_id, completed_stages=preds)
                self.assertFalse(r_below_min["storage_gate_ok"])
                self.assertEqual(r_below_min["readiness"], "insufficient_storage")

                r_min = sg.evaluate_storage_gate(expected_min, stage_id=stage_id, completed_stages=preds)
                self.assertTrue(r_min["storage_gate_ok"])
                self.assertEqual(r_min["readiness"], "minimum_borderline")
                self.assertEqual(r_min["policy_estimates"]["required_minimum_gib"], expected_min)

                r_below_pref = sg.evaluate_storage_gate(round(expected_pref - 0.01, 4), stage_id=stage_id, completed_stages=preds)
                self.assertTrue(r_below_pref["storage_gate_ok"])
                self.assertEqual(r_below_pref["readiness"], "minimum_borderline")

                r_pref = sg.evaluate_storage_gate(expected_pref, stage_id=stage_id, completed_stages=preds)
                self.assertTrue(r_pref["storage_gate_ok"])
                self.assertEqual(r_pref["readiness"], "preferred")
            remaining = round(remaining - delta, 4)

    def test_finding4_stage_history_rejections_and_policy_floor_enforcement(self) -> None:
        # Future stages marked completed at initial stage.
        r_fut = sg.evaluate_storage_gate(9.8, stage_id="t0_archive_export", completed_stages=sg.STAGE_IDS[1:])
        self.assertFalse(r_fut["storage_gate_ok"])
        self.assertFalse(r_fut["stage_history_valid"])
        self.assertEqual(r_fut["status"], pm.STATUS_MANUAL_INTERVENTION)
        self.assertIn("future_stage_marked_completed", r_fut["reasons"])

        # Final stage with missing predecessors.
        r_miss = sg.evaluate_storage_gate(10.48, stage_id="offline_scan_and_audit", completed_stages=())
        self.assertFalse(r_miss["storage_gate_ok"])
        self.assertIn("missing_predecessor_stage", r_miss["reasons"])

        # Out-of-order prefix.
        r_order = sg.evaluate_storage_gate(14.76, stage_id="start_control_container", completed_stages=("extract_control_volume", "t0_archive_export"))
        self.assertFalse(r_order["storage_gate_ok"])
        self.assertIn("contradictory_stage_order", r_order["reasons"])

        # Wrong container types (no TypeError!).
        for bad_hist in (None, "t0_archive_export", b"t0", {"t0_archive_export"}, {"a": 1}, 123):
            r_type = sg.evaluate_storage_gate(14.76, completed_stages=bad_hist)
            self.assertFalse(r_type["storage_gate_ok"])
            self.assertEqual(r_type["status"], pm.STATUS_UNSUPPORTED_ENV)
            self.assertIn("invalid_completed_stages_type", r_type["reasons"])

        # Policy threshold weakening refused; tightening allowed.
        r_weak = sg.evaluate_storage_gate(14.76, hard_floor_gib=4.0)
        self.assertFalse(r_weak["storage_gate_ok"])
        self.assertIn("policy_threshold_weakened", r_weak["reasons"])
        r_tight = sg.evaluate_storage_gate(11.0, hard_floor_gib=6.0)
        self.assertFalse(r_tight["storage_gate_ok"])
        self.assertEqual(r_tight["policy_estimates"]["required_minimum_gib"], 11.5)

    def test_no_reclamation_credit_invalid_numerics_and_disk_usage_mock(self) -> None:
        r_reclaim = sg.evaluate_storage_gate(10.0, unverified_reclaimed_docker_gib=5.0)
        self.assertFalse(r_reclaim["storage_gate_ok"])
        self.assertTrue(r_reclaim["measured_values"]["reclamation_credit_refused"])
        self.assertEqual(r_reclaim["measured_values"]["measured_free_gib"], 10.0)

        for bad in (True, False, -1.0, float("nan"), float("inf"), "12.0", None):
            r = sg.evaluate_storage_gate(bad)
            self.assertFalse(r["storage_gate_ok"])
            self.assertEqual(r["status"], pm.STATUS_UNSUPPORTED_ENV)
        self.assertEqual(sg.evaluate_storage_gate(15.0, stage_id="bogus")["status"], pm.STATUS_UNSUPPORTED_ENV)
        self.assertEqual(sg.evaluate_storage_gate(15.0, completed_stages=("t0_archive_export", "t0_archive_export"))["status"], pm.STATUS_MANUAL_INTERVENTION)
        self.assertEqual(sg.evaluate_storage_gate(15.0, stage_id="t0_archive_export", completed_stages=("t0_archive_export",))["status"], pm.STATUS_MANUAL_INTERVENTION)
        self.assertEqual(sg.evaluate_storage_gate(4.99)["readiness"], "hard_floor_breached")

        fake_usage = mock.Mock(free=int(14.76 * 1024**3))
        with mock.patch("shutil.disk_usage", return_value=fake_usage):
            self.assertAlmostEqual(sg.measure_host_free_gib(Path("/nonexistent-synth")), 14.76, places=2)


class QualificationTest(unittest.TestCase):
    def test_happy_path_with_real_f1_roundtrip_and_distinct_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            b = _prepare_f1_roundtrip_bundle(tmp, archive_format="pax", root_mode=0o755)
            c_rt_dir = tmp / "c_rt_dir"
            c_rt_dir.mkdir(mode=0o755)
            os.chmod(c_rt_dir, 0o755)
            c_rt = _run_real_f1_roundtrip(b["pcli"], b["src"], tmp / "c_rt.tar", c_rt_dir, tmp / "c_rt.json")
            # Build control manifest & provenance from the exact directory produced by c_rt (zero alignment hacks).
            c_man_real = b["mf"].build_manifest(c_rt_dir, label="control_m0")
            prov_real = _make_provenance_set(b["plan"], b["m0"], b["m0_after"], c_man_real, b["d_man"])

            res = pq.evaluate_preparation(
                b["plan"],
                baseline_manifest=b["m0"],
                baseline_manifest_after=b["m0_after"],
                archive_validation=b["archive_validation"],
                control_manifest=c_man_real,
                control_archive_sha256=b["archive_sha256"],
                control_roundtrip_report=c_rt,
                treatment_manifest=b["d_man"],
                treatment_archive_sha256=b["archive_sha256"],
                control_compose_config=b["c_cfg"],
                treatment_compose_config=b["d_cfg"],
                expected_baseline_secret_sha256=FAKE_SECRET_SHA256,
                measured_free_gib=14.76,
                **prov_real,
            )
            _assert_decision_consistency(self, res)
            self.assertEqual(res["status"], pm.STATUS_READY)
            self.assertTrue(res["verdicts"]["matched_pair_eligible"])
            self.assertFalse(res["verdicts"]["physical_resource_independence_verified"])
            self.assertTrue(res["control"]["roundtrip_ok"])
            self.assertIsNone(res["treatment"]["roundtrip_ok"])  # Optional absent report stays None.
            for text in (json.dumps(res), pm.sanitize_report_dict(res)):
                self.assertNotIn(FAKE_SECRET, text)
                self.assertNotIn(FAKE_SECRET_SHA256, text)

    def test_finding2_contradictory_roundtrip_and_archive_reports_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            b = _prepare_f1_roundtrip_bundle(tmp)
            real_rt = _run_real_f1_roundtrip(b["pcli"], b["src"], tmp / "rt.tar", tmp / "rt_dir", tmp / "rt.json")
            bad_rt = copy.deepcopy(real_rt)
            bad_rt.update({
                "archive_sha256": b["archive_sha256"],
                "source_unchanged": True,
                "full_volume_equivalence_eligible": True,
                "root_equivalence": "verified_different",
                "archive_content_equal": False,
                "restored_entries_sha256": "f" * 64,
                "operation_ineligible_reasons": ["failure"],
            })
            bad_val = copy.deepcopy(b["archive_validation"])
            bad_val["archive_bytes"] = 0
            bad_val["issues"] = [{"code": "corrupt", "category": "invalid_archive", "path_ref": "", "detail": "bad"}]

            res = pq.evaluate_preparation(
                b["plan"],
                baseline_manifest=b["m0"],
                baseline_manifest_after=b["m0_after"],
                archive_validation=bad_val,
                control_manifest=b["c_man"],
                control_archive_sha256=b["archive_sha256"],
                control_roundtrip_report=bad_rt,
                treatment_manifest=b["d_man"],
                treatment_archive_sha256=b["archive_sha256"],
                control_compose_config=b["c_cfg"],
                treatment_compose_config=b["d_cfg"],
                expected_baseline_secret_sha256=FAKE_SECRET_SHA256,
                measured_free_gib=14.76,
                **b["prov"],
            )
            _assert_decision_consistency(self, res)
            self.assertFalse(res["verdicts"]["matched_pair_eligible"])
            self.assertFalse(res["verdicts"]["archive_structural_valid"])
            self.assertFalse(res["control"]["roundtrip_ok"])
            for code in (
                "archive_bytes_invalid",
                "archive_issues_nonempty_on_valid",
                "control_roundtrip_root_not_equal",
                "control_roundtrip_content_not_equal",
                "control_roundtrip_restored_manifest_mismatch",
                "control_roundtrip_ineligible_reasons_present",
                "control_roundtrip_comparison_contradiction",
            ):
                self.assertIn(code, res["reasons"])

            # Direct check: source_unchanged=False in an F1 roundtrip report emits source_immutability_failure.
            src_changed_rt = copy.deepcopy(real_rt)
            src_changed_rt.update({
                "archive_sha256": b["archive_sha256"],
                "source_unchanged": False,
                "source_immutability_reasons": ["source_entries_changed_during_roundtrip"],
                "full_volume_equivalence_eligible": False,
                "operation_ineligible_reasons": ["source_immutability_not_preserved"],
            })
            r_sc = pq.evaluate_preparation(
                b["plan"],
                baseline_manifest=b["m0"],
                baseline_manifest_after=b["m0_after"],
                archive_validation=b["archive_validation"],
                control_manifest=b["c_man"],
                control_archive_sha256=b["archive_sha256"],
                control_roundtrip_report=src_changed_rt,
                treatment_manifest=b["d_man"],
                treatment_archive_sha256=b["archive_sha256"],
                control_compose_config=b["c_cfg"],
                treatment_compose_config=b["d_cfg"],
                expected_baseline_secret_sha256=FAKE_SECRET_SHA256,
                measured_free_gib=14.76,
                **b["prov"],
            )
            _assert_decision_consistency(self, r_sc)
            self.assertEqual(r_sc["status"], pm.STATUS_SOURCE_IMMUTABILITY_FAILURE)
            self.assertIn("control_roundtrip_source_changed", r_sc["reasons"])

    def test_finding3_reused_m0_and_swapped_provenance_rejected_while_identical_hashes_pass(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            b = _prepare_f1_roundtrip_bundle(Path(td))
            # Missing provenance fails closed.
            r_miss = pq.evaluate_preparation(
                b["plan"],
                baseline_manifest=b["m0"],
                baseline_manifest_after=b["m0_after"],
                archive_validation=b["archive_validation"],
                control_manifest=b["c_man"],
                control_archive_sha256=b["archive_sha256"],
                treatment_manifest=b["d_man"],
                treatment_archive_sha256=b["archive_sha256"],
                control_compose_config=b["c_cfg"],
                treatment_compose_config=b["d_cfg"],
                expected_baseline_secret_sha256=FAKE_SECRET_SHA256,
                measured_free_gib=14.76,
            )
            _assert_decision_consistency(self, r_miss)
            self.assertEqual(r_miss["status"], pm.STATUS_INSUFFICIENT_EVIDENCE)
            self.assertFalse(r_miss["verdicts"]["provenance_ok"])

            # Reusing baseline M0 provenance for control and treatment fails closed.
            reused_prov = dict(b["prov"])
            reused_prov["control_provenance"] = b["prov"]["baseline_provenance"]
            reused_prov["treatment_provenance"] = b["prov"]["baseline_provenance"]
            r_reuse = pq.evaluate_preparation(
                b["plan"],
                baseline_manifest=b["m0"],
                baseline_manifest_after=b["m0_after"],
                archive_validation=b["archive_validation"],
                control_manifest=b["m0"],
                control_archive_sha256=b["archive_sha256"],
                treatment_manifest=b["m0"],
                treatment_archive_sha256=b["archive_sha256"],
                control_compose_config=b["c_cfg"],
                treatment_compose_config=b["d_cfg"],
                expected_baseline_secret_sha256=FAKE_SECRET_SHA256,
                measured_free_gib=14.76,
                **reused_prov,
            )
            _assert_decision_consistency(self, r_reuse)
            self.assertFalse(r_reuse["verdicts"]["matched_pair_eligible"])
            self.assertIn("control_m0_reuses_baseline_evidence", r_reuse["reasons"])
            self.assertIn("control_m0_reuses_baseline_origin", r_reuse["reasons"])

            # Swapped control/treatment provenance rejected.
            swapped = dict(b["prov"])
            swapped["control_provenance"] = b["prov"]["treatment_provenance"]
            swapped["treatment_provenance"] = b["prov"]["control_provenance"]
            r_swap = pq.evaluate_preparation(
                b["plan"],
                baseline_manifest=b["m0"],
                baseline_manifest_after=b["m0_after"],
                archive_validation=b["archive_validation"],
                control_manifest=b["c_man"],
                control_archive_sha256=b["archive_sha256"],
                treatment_manifest=b["d_man"],
                treatment_archive_sha256=b["archive_sha256"],
                control_compose_config=b["c_cfg"],
                treatment_compose_config=b["d_cfg"],
                expected_baseline_secret_sha256=FAKE_SECRET_SHA256,
                measured_free_gib=14.76,
                **swapped,
            )
            _assert_decision_consistency(self, r_swap)
            self.assertEqual(r_swap["status"], pm.STATUS_RESOURCE_CONFLICT)
            self.assertIn("control_m0_branch_role_mismatch", r_swap["reasons"])

    def test_finding5_evaluate_preparation_requires_baseline_secret_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            b = _prepare_f1_roundtrip_bundle(Path(td))
            res = pq.evaluate_preparation(
                b["plan"],
                baseline_manifest=b["m0"],
                baseline_manifest_after=b["m0_after"],
                archive_validation=b["archive_validation"],
                control_manifest=b["c_man"],
                control_archive_sha256=b["archive_sha256"],
                treatment_manifest=b["d_man"],
                treatment_archive_sha256=b["archive_sha256"],
                control_compose_config=b["c_cfg"],
                treatment_compose_config=b["d_cfg"],
                measured_free_gib=14.76,
                **b["prov"],
            )
            _assert_decision_consistency(self, res)
            self.assertEqual(res["status"], pm.STATUS_INSUFFICIENT_EVIDENCE)
            self.assertIn("baseline_secret_fingerprint_missing", res["reasons"])
            self.assertFalse(res["verdicts"]["compose_pair_ok"])
            self.assertFalse(res["verdicts"]["matched_pair_eligible"])

    def test_finding6_malformed_plan_and_nested_specs_handled_without_exceptions(self) -> None:
        for bad_plan in (None, "not-a-plan", {"pair_id": "x"}, 123):
            res = pq.evaluate_preparation(bad_plan)
            _assert_decision_consistency(self, res)
            self.assertEqual(res["status"], pm.STATUS_MANUAL_INTERVENTION)
            self.assertIn("invalid_plan_type", res["reasons"])

        base = _make_plan()
        bad_nested = pm.PairIdentityPlan(
            pair_id=base.pair_id,
            baseline=None,  # type: ignore[arg-type]
            archive=base.archive,
            control=base.control,
            treatment="bad",  # type: ignore[arg-type]
        )
        res_n = pq.evaluate_preparation(bad_nested)
        _assert_decision_consistency(self, res_n)
        self.assertEqual(res_n["status"], pm.STATUS_MANUAL_INTERVENTION)
        self.assertIn("invalid_baseline_spec_type", res_n["reasons"])
        self.assertIn("invalid_treatment_spec_type", res_n["reasons"])
        self.assertFalse(cv.verify_pair_compose_configs(None, {}, {})["compose_pair_ok"])

    def test_source_immutability_interior_root_mode_and_root_mtime_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            b = _prepare_f1_roundtrip_bundle(Path(td))
            (b["src"] / "uploads" / "doc.txt").write_bytes(b"MUTATED\n")
            m0a = b["mf"].build_manifest(b["src"], label="mutated")
            r1 = pq.evaluate_preparation(
                b["plan"],
                baseline_manifest=b["m0"],
                baseline_manifest_after=m0a,
                archive_validation=b["archive_validation"],
                control_manifest=b["c_man"],
                control_archive_sha256=b["archive_sha256"],
                treatment_manifest=b["d_man"],
                treatment_archive_sha256=b["archive_sha256"],
                control_compose_config=b["c_cfg"],
                treatment_compose_config=b["d_cfg"],
                expected_baseline_secret_sha256=FAKE_SECRET_SHA256,
                measured_free_gib=14.76,
                **b["prov"],
            )
            _assert_decision_consistency(self, r1)
            self.assertEqual(r1["status"], pm.STATUS_SOURCE_IMMUTABILITY_FAILURE)
            self.assertIn("source_entries_mutated", r1["reasons"])

        with tempfile.TemporaryDirectory() as td:
            b = _prepare_f1_roundtrip_bundle(Path(td), root_mode=0o755)
            os.chmod(b["src"], 0o700)
            m0a = b["mf"].build_manifest(b["src"], label="root_mode")
            r2 = pq.evaluate_preparation(
                b["plan"],
                baseline_manifest=b["m0"],
                baseline_manifest_after=m0a,
                archive_validation=b["archive_validation"],
                control_manifest=b["c_man"],
                control_archive_sha256=b["archive_sha256"],
                treatment_manifest=b["d_man"],
                treatment_archive_sha256=b["archive_sha256"],
                control_compose_config=b["c_cfg"],
                treatment_compose_config=b["d_cfg"],
                expected_baseline_secret_sha256=FAKE_SECRET_SHA256,
                measured_free_gib=14.76,
                **b["prov"],
            )
            _assert_decision_consistency(self, r2)
            self.assertEqual(r2["status"], pm.STATUS_SOURCE_IMMUTABILITY_FAILURE)
            self.assertIn("source_root_mutated", r2["reasons"])

        with tempfile.TemporaryDirectory() as td:
            b = _prepare_f1_roundtrip_bundle(Path(td), root_mode=0o755)
            new_ns = 1_700_000_001_500_000_000
            os.utime(b["src"], ns=(new_ns, new_ns))
            m0a = b["mf"].build_manifest(b["src"], label="root_mtime")
            r3 = pq.evaluate_preparation(
                b["plan"],
                baseline_manifest=b["m0"],
                baseline_manifest_after=m0a,
                archive_validation=b["archive_validation"],
                control_manifest=b["c_man"],
                control_archive_sha256=b["archive_sha256"],
                treatment_manifest=b["d_man"],
                treatment_archive_sha256=b["archive_sha256"],
                control_compose_config=b["c_cfg"],
                treatment_compose_config=b["d_cfg"],
                expected_baseline_secret_sha256=FAKE_SECRET_SHA256,
                measured_free_gib=14.76,
                **b["prov"],
            )
            _assert_decision_consistency(self, r3)
            self.assertEqual(r3["status"], pm.STATUS_SOURCE_IMMUTABILITY_FAILURE)
            self.assertIn("source_root_mutated", r3["reasons"])

    def test_archive_only_redacted_corrupt_ustar_root_drift_and_ownership_states(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            b = _prepare_f1_roundtrip_bundle(Path(td))
            arch_only = b["archive_validation"]["archive_manifest"]
            redacted = b["mf"].build_manifest(b["c_dst"], label="redacted", redact_paths=True)
            r_kind = pq.evaluate_preparation(
                b["plan"],
                baseline_manifest=b["m0"],
                baseline_manifest_after=b["m0_after"],
                archive_validation=b["archive_validation"],
                control_manifest=arch_only,
                control_archive_sha256=b["archive_sha256"],
                treatment_manifest=redacted,
                treatment_archive_sha256=b["archive_sha256"],
                control_compose_config=b["c_cfg"],
                treatment_compose_config=b["d_cfg"],
                expected_baseline_secret_sha256=FAKE_SECRET_SHA256,
                measured_free_gib=14.76,
                **b["prov"],
            )
            _assert_decision_consistency(self, r_kind)
            self.assertIn("control_not_filesystem_manifest", r_kind["reasons"])
            self.assertIn("treatment_not_operational_manifest", r_kind["reasons"])

            os.chmod(b["d_dst"], 0o700)
            d_drift = b["mf"].build_manifest(b["d_dst"], label="drift")
            r_drift = pq.evaluate_preparation(
                b["plan"],
                baseline_manifest=b["m0"],
                baseline_manifest_after=b["m0_after"],
                archive_validation=b["archive_validation"],
                control_manifest=b["c_man"],
                control_archive_sha256=b["archive_sha256"],
                treatment_manifest=d_drift,
                treatment_archive_sha256=b["archive_sha256"],
                control_compose_config=b["c_cfg"],
                treatment_compose_config=b["d_cfg"],
                expected_baseline_secret_sha256=FAKE_SECRET_SHA256,
                measured_free_gib=14.76,
                **b["prov"],
            )
            _assert_decision_consistency(self, r_drift)
            self.assertTrue(r_drift["verdicts"]["control_branch_eligible"])
            self.assertFalse(r_drift["verdicts"]["treatment_branch_eligible"])
            self.assertIn("treatment_root_metadata_mismatch", r_drift["reasons"])
            self.assertIn("partial_branch_preparation", r_drift["reasons"])

            unsup_m0 = _make_unsupported_ownership_manifest(b["m0"])
            unsup_c = _make_unsupported_ownership_manifest(b["c_man"])
            unsup_d = _make_unsupported_ownership_manifest(b["d_man"])
            unsup_prov = _make_provenance_set(b["plan"], unsup_m0, unsup_m0, unsup_c, unsup_d)
            unsup_val = dict(b["archive_validation"], entries_sha256=unsup_m0["entries_sha256"], archive_manifest=None)
            r_unsup = pq.evaluate_preparation(
                b["plan"],
                baseline_manifest=unsup_m0,
                baseline_manifest_after=copy.deepcopy(unsup_m0),
                archive_validation=unsup_val,
                control_manifest=unsup_c,
                control_archive_sha256=b["archive_sha256"],
                treatment_manifest=unsup_d,
                treatment_archive_sha256=b["archive_sha256"],
                control_compose_config=b["c_cfg"],
                treatment_compose_config=b["d_cfg"],
                expected_baseline_secret_sha256=FAKE_SECRET_SHA256,
                measured_free_gib=14.76,
                **unsup_prov,
            )
            _assert_decision_consistency(self, r_unsup)
            self.assertEqual(r_unsup["status"], pm.STATUS_UNSUPPORTED_ENV)
            self.assertNotIn("source_root_mutated", r_unsup["reasons"])

            # Branch-only unsupported ownership emits control_ownership_unsupported.
            br_unsup_prov = dict(b["prov"])
            br_unsup_prov["control_provenance"] = unsup_prov["control_provenance"]
            r_b_unsup = pq.evaluate_preparation(
                b["plan"],
                baseline_manifest=b["m0"],
                baseline_manifest_after=b["m0_after"],
                archive_validation=b["archive_validation"],
                control_manifest=unsup_c,
                control_archive_sha256=b["archive_sha256"],
                treatment_manifest=b["d_man"],
                treatment_archive_sha256=b["archive_sha256"],
                control_compose_config=b["c_cfg"],
                treatment_compose_config=b["d_cfg"],
                expected_baseline_secret_sha256=FAKE_SECRET_SHA256,
                measured_free_gib=14.76,
                **br_unsup_prov,
            )
            _assert_decision_consistency(self, r_b_unsup)
            self.assertIn("control_ownership_unsupported", r_b_unsup["reasons"])

            # Contradictory ownership declaration.
            contra_c = copy.deepcopy(b["c_man"])
            contra_c["ownership_supported"] = False
            r_contra = pq.evaluate_preparation(
                b["plan"],
                baseline_manifest=b["m0"],
                baseline_manifest_after=b["m0_after"],
                archive_validation=b["archive_validation"],
                control_manifest=contra_c,
                control_archive_sha256=b["archive_sha256"],
                treatment_manifest=b["d_man"],
                treatment_archive_sha256=b["archive_sha256"],
                control_compose_config=b["c_cfg"],
                treatment_compose_config=b["d_cfg"],
                expected_baseline_secret_sha256=FAKE_SECRET_SHA256,
                measured_free_gib=14.76,
                **b["prov"],
            )
            _assert_decision_consistency(self, r_contra)
            self.assertEqual(r_contra["status"], pm.STATUS_MANUAL_INTERVENTION)

        with tempfile.TemporaryDirectory() as td:
            b_u = _prepare_f1_roundtrip_bundle(Path(td), archive_format="ustar", subsecond=True)
            r_u = pq.evaluate_preparation(
                b_u["plan"],
                baseline_manifest=b_u["m0"],
                baseline_manifest_after=b_u["m0_after"],
                archive_validation=b_u["archive_validation"],
                control_manifest=b_u["c_man"],
                control_archive_sha256=b_u["archive_sha256"],
                treatment_manifest=b_u["d_man"],
                treatment_archive_sha256=b_u["archive_sha256"],
                control_compose_config=b_u["c_cfg"],
                treatment_compose_config=b_u["d_cfg"],
                expected_baseline_secret_sha256=FAKE_SECRET_SHA256,
                measured_free_gib=14.76,
                **b_u["prov"],
            )
            _assert_decision_consistency(self, r_u)
            self.assertFalse(r_u["control"]["interior_content_equal"])
            self.assertIn("control_interior_expected_archive_precision_loss", r_u["reasons"])
            self.assertEqual(r_u["status"], pm.STATUS_BASELINE_MISMATCH)


class StaticSafetyInvariantTest(unittest.TestCase):
    def test_no_docker_subprocess_network_or_destructive_calls(self) -> None:
        forbidden_imports = {
            "subprocess",
            "socket",
            "urllib",
            "http",
            "requests",
            "httpx",
            "docker",
            "asyncio",
        }
        forbidden_attrs = {"rmtree", "unlink", "chmod", "chown", "system", "popen"}
        for filename in ("prep_model.py", "compose_verify.py", "storage_gate.py", "prep_qualify.py"):
            src = (HERE / filename).read_text(encoding="utf-8")
            tree = ast.parse(src, filename=filename)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name.split(".", 1)[0], forbidden_imports, filename)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(node.module.split(".", 1)[0], forbidden_imports, filename)
                elif isinstance(node, ast.Attribute):
                    if node.attr == "remove":
                        is_sys_path = (
                            isinstance(node.value, ast.Attribute)
                            and node.value.attr == "path"
                            and isinstance(node.value.value, ast.Name)
                            and node.value.value.id == "sys"
                        )
                        self.assertTrue(is_sys_path, f"{filename} calls non-sys.path .remove")
                    else:
                        self.assertNotIn(node.attr, forbidden_attrs, f"{filename} references .{node.attr}")


if __name__ == "__main__":
    unittest.main()
