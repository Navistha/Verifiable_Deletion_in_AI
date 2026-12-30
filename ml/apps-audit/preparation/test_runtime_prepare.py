"""Offline unit and regression tests for Compose v5 CLI normalization and runtime_prepare.py.

Uses synthetic temporary archives and fake command runners only — zero Docker, zero HTTP,
zero real volumes, zero shared/ml1/ reads, and fake secret sentinels only.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import compose_verify as cv
import prep_model as pm
import runtime_prepare as rp

FAKE_SECRET = "FAKE_SYNTHETIC_R1_SECRET_0123456789abcdef_DO_NOT_LEAK"


def _make_branch(role: str = "control", port: int = 8311) -> pm.BranchSpec:
    suffix = "c" if role == "control" else "d"
    return pm.BranchSpec(
        role=role,
        project_name=f"ml1-open-webui-p05f-{suffix}",
        service_name="open-webui",
        volume_name=f"ml1-open-webui-p05f-{suffix}_data",
        network_name=f"ml1-open-webui-p05f-{suffix}_default",
        port=port,
        pinned_image=pm.PINNED_OPEN_WEBUI_IMAGE,
        source_archive_sha256="a" * 64,
        source_run_id="open-webui-p05a-001",
    )


def _compose_v5_cli_config(branch: pm.BranchSpec) -> dict[str, Any]:
    env = dict(cv.EXPECTED_BRANCH_ENV)
    env["WEBUI_SECRET_KEY"] = FAKE_SECRET
    return {
        "name": branch.project_name,
        "networks": {"default": {"ipam": {}, "name": branch.network_name}},
        "services": {
            branch.service_name: {
                "command": None,
                "entrypoint": None,
                "environment": env,
                "healthcheck": {"interval": "15s", "retries": 5, "start_period": "2m0s", "timeout": "5s"},
                "image": branch.pinned_image,
                "logging": {"driver": "json-file", "options": {"max-file": "3", "max-size": "10m"}},
                "mem_limit": "3221225472",
                "networks": {"default": None},
                "ports": [{"host_ip": "127.0.0.1", "mode": "ingress", "protocol": "tcp", "published": str(branch.port), "target": 8080}],
                "restart": "no",
                "stop_grace_period": "30s",
                "volumes": [{"source": "data", "target": "/app/backend/data", "type": "volume", "volume": {}}],
            }
        },
        "volumes": {"data": {"external": True, "name": branch.volume_name}},
    }


class ComposeV5CliDefaultsTest(unittest.TestCase):
    def test_strict_default_still_rejects_v5_cli_keys(self) -> None:
        branch = _make_branch()
        cfg = _compose_v5_cli_config(branch)
        res = cv.verify_branch_compose_config(cfg, branch, baseline_volume_name="ml1-open-webui_data")
        self.assertFalse(res["config_ok"])
        self.assertIn("command_override_refused", res["reasons"])
        self.assertIn("entrypoint_override_refused", res["reasons"])
        self.assertIn("mount_readonly_role_mismatch", res["reasons"])
        self.assertIn("unexpected_network_field", res["reasons"])

    def test_opt_in_cli_json_defaults_accepts_exact_benign_v5_shape_without_leaking_secret(self) -> None:
        branch = _make_branch()
        cfg = _compose_v5_cli_config(branch)
        res = cv.verify_branch_compose_config(
            cfg, branch, baseline_volume_name="ml1-open-webui_data", compose_cli_json_defaults=True
        )
        self.assertTrue(res["config_ok"], res)
        self.assertEqual(res["compose_verification_profile"], "compose_v5_cli_json")
        self.assertEqual(
            res["compose_cli_defaults_normalized"],
            [
                "mount.read_only_omitted_default_false",
                "network.ipam_empty_default",
                "service.command_null_unset",
                "service.entrypoint_null_unset",
            ],
        )
        self.assertNotIn(FAKE_SECRET, json.dumps(res))

    def test_opt_in_still_refuses_real_overrides_and_nonempty_ipam(self) -> None:
        branch = _make_branch()
        cfg = _compose_v5_cli_config(branch)
        svc = cfg["services"]["open-webui"]
        svc["command"] = []
        svc["entrypoint"] = ""
        cfg["networks"]["default"]["ipam"] = {"driver": "default"}
        res = cv.verify_branch_compose_config(
            cfg, branch, baseline_volume_name="ml1-open-webui_data", compose_cli_json_defaults=True
        )
        self.assertFalse(res["config_ok"])
        self.assertIn("command_override_refused", res["reasons"])
        self.assertIn("entrypoint_override_refused", res["reasons"])
        self.assertIn("unexpected_network_field", res["reasons"])

    def test_opt_in_refuses_omitted_read_only_when_read_only_expected_or_truthy(self) -> None:
        branch = _make_branch()
        cfg = _compose_v5_cli_config(branch)
        res_ro = cv.verify_branch_compose_config(
            cfg, branch, baseline_volume_name="ml1-open-webui_data",
            expect_read_only=True, compose_cli_json_defaults=True,
        )
        self.assertFalse(res_ro["config_ok"])
        self.assertIn("mount_readonly_role_mismatch", res_ro["reasons"])

        cfg["services"]["open-webui"]["volumes"][0]["read_only"] = "false"
        res_str = cv.verify_branch_compose_config(
            cfg, branch, baseline_volume_name="ml1-open-webui_data", compose_cli_json_defaults=True
        )
        self.assertFalse(res_str["config_ok"])
        self.assertIn("mount_readonly_role_mismatch", res_str["reasons"])


class RuntimePrepareSafetyTest(unittest.TestCase):
    def test_refuses_baseline_volume_project_and_port(self) -> None:
        with self.assertRaises(rp.RuntimePrepError):
            rp.refuse_baseline_mutation(volume_name="ml1-open-webui_data")
        with self.assertRaises(rp.RuntimePrepError):
            rp.refuse_baseline_mutation(project_name="ML1-OPEN-WEBUI")
        with self.assertRaises(rp.RuntimePrepError):
            rp.refuse_baseline_mutation(port=8310)
        rp.refuse_baseline_mutation(volume_name="ml1-open-webui-p05f-cal1_data", project_name="ml1-open-webui-p05f-cal1", port=8311)

    def test_extract_noncache_and_audit_cache_in_tar(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # Build synthetic canary registry with seed 999999.
            sys.path.insert(0, str(rp.CANARIES_DIR))
            try:
                import registry as reg
                reg_path = reg.create_registry(root / "canaries", "r1-test", seed=999999, targets=1, retained=1, negative_controls=1)
                reg_doc = reg.load_registry(reg_path)
            finally:
                sys.path.remove(str(rp.CANARIES_DIR))

            neg_marker = next(r["marker"] for r in reg_doc["records"] if r["kind"] == "negative_control").encode("utf-8")
            tar_path = root / "synth.tar"
            cache_bytes = b"clean model bytes"
            cache_sha = hashlib.sha256(cache_bytes).hexdigest()

            def _add_bytes(tf: tarfile.TarFile, name: str, data: bytes) -> None:
                ti = tarfile.TarInfo(name)
                ti.size = len(data)
                ti.mtime = 1700000000
                ti.pax_headers = {"mtime": "1700000000.123456789"}
                tf.addfile(ti, io.BytesIO(data))

            with tarfile.open(tar_path, "w|", format=tarfile.PAX_FORMAT) as tf:
                _add_bytes(tf, "uploads/doc.txt", b"hello")
                _add_bytes(tf, "webui.db", b"db")
                _add_bytes(tf, "cache/model.bin", cache_bytes)
                sym = tarfile.TarInfo("cache/current.bin")
                sym.type = tarfile.SYMTYPE
                sym.linkname = "model.bin"
                tf.addfile(sym)

            tar_sha = hashlib.sha256(tar_path.read_bytes()).hexdigest()
            out_copy = root / "noncache"
            ext = rp.extract_noncache_scan_copy(tar_path=tar_path, expected_archive_sha256=tar_sha, out_dir=out_copy)
            self.assertEqual(ext["extracted_files"], 2)
            self.assertEqual(ext["skipped_cache_entries"], 2)
            self.assertFalse((out_copy / "cache").exists())

            m0_fake = {
                "entries": [
                    {"path": "cache/model.bin", "type": "file", "size": len(cache_bytes), "sha256": cache_sha},
                    {"path": "cache/current.bin", "type": "symlink", "link_target": "model.bin"},
                ]
            }
            audit = rp.audit_cache_in_tar(tar_path=tar_path, m0_manifest=m0_fake, registry_path=reg_path)
            self.assertEqual(audit["status"], "clean_and_hash_verified")
            self.assertTrue(audit["negative_control_clean"])

            # Verify negative-control marker inside cache/ is detected.
            dirty_tar = root / "dirty.tar"
            dirty_bytes = b"xx" + neg_marker + b"yy"
            with tarfile.open(dirty_tar, "w|", format=tarfile.PAX_FORMAT) as tf:
                _add_bytes(tf, "cache/model.bin", dirty_bytes)
            m0_dirty = {"entries": [{"path": "cache/model.bin", "type": "file", "size": len(dirty_bytes), "sha256": hashlib.sha256(dirty_bytes).hexdigest()}]}
            dirty_audit = rp.audit_cache_in_tar(tar_path=dirty_tar, m0_manifest=m0_dirty, registry_path=reg_path)
            self.assertEqual(dirty_audit["status"], "mismatch_or_hit_detected")
            self.assertFalse(dirty_audit["negative_control_clean"])
            self.assertEqual(dirty_audit["raw_hits_by_kind"]["negative_control"], 1)

    def test_extract_noncache_refuses_traversal_and_noncache_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bad_tar = root / "bad.tar"
            with tarfile.open(bad_tar, "w|", format=tarfile.PAX_FORMAT) as tf:
                sym = tarfile.TarInfo("uploads/evil")
                sym.type = tarfile.SYMTYPE
                sym.linkname = "/etc/passwd"
                tf.addfile(sym)
            sha = hashlib.sha256(bad_tar.read_bytes()).hexdigest()
            with self.assertRaises(rp.RuntimePrepError) as ctx:
                rp.extract_noncache_scan_copy(tar_path=bad_tar, expected_archive_sha256=sha, out_dir=root / "out")
            self.assertEqual(ctx.exception.code, "unexpected_noncache_link")

    def test_create_clone_refuses_ambiguous_or_existing_volume_before_create(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tar_path = root / "t0.tar"
            tar_path.write_bytes(b"synthetic-tar-bytes")
            tar_sha = hashlib.sha256(tar_path.read_bytes()).hexdigest()

            cases = [
                ("existing_volume", rp.CmdOutcome(0, "ml1-open-webui-p05f-c_data\n", ""), "clone_volume_exists"),
                ("existing_empty_stdout", rp.CmdOutcome(0, "", ""), "clone_volume_exists"),
                ("daemon_unavailable", rp.CmdOutcome(1, "", "Cannot connect to the Docker daemon. Is the docker daemon running?"), "volume_inspect_failed"),
                ("permission_denied", rp.CmdOutcome(1, "", "permission denied while trying to connect to Docker"), "volume_inspect_failed"),
                ("inspect_timeout", rp.CmdOutcome(-1, "", "command_timed_out", timed_out=True), "volume_inspect_timeout"),
                ("unrecognized_error", rp.CmdOutcome(1, "", "unexpected storage driver error"), "volume_inspect_failed"),
                ("empty_stderr", rp.CmdOutcome(1, "", ""), "volume_inspect_failed"),
                ("no_such_container_not_volume", rp.CmdOutcome(1, "", "Error: No such container: foo"), "volume_inspect_failed"),
            ]
            for label, inspect_outcome, expected_code in cases:
                with self.subTest(label=label):
                    calls: list[list[str]] = []

                    def runner(argv: Any, timeout_s: float) -> rp.CmdOutcome:
                        cmd = list(argv)
                        calls.append(cmd)
                        if cmd[:3] == ["docker", "volume", "inspect"]:
                            return inspect_outcome
                        return rp.CmdOutcome(0, "", "")

                    with self.assertRaises(rp.RuntimePrepError) as ctx:
                        rp.create_and_populate_clone_volume(
                            tar_path=tar_path,
                            expected_archive_sha256=tar_sha,
                            volume_name="ml1-open-webui-p05f-c_data",
                            image_ref=pm.PINNED_OPEN_WEBUI_IMAGE,
                            expected_root_mode="0755",
                            expected_root_uid=0,
                            expected_root_gid=0,
                            disk_path=root,
                            runner=runner,
                        )
                    self.assertEqual(ctx.exception.code, expected_code, label)
                    self.assertFalse(
                        any(c[:3] == ["docker", "volume", "create"] for c in calls),
                        f"{label} invoked docker volume create despite unconfirmed absence",
                    )

    def test_create_clone_confirmed_absence_reaches_create_and_checks_empty(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tar_path = root / "t0.tar"
            tar_path.write_bytes(b"synthetic-tar-bytes")
            tar_sha = hashlib.sha256(tar_path.read_bytes()).hexdigest()
            calls: list[list[str]] = []

            def runner(argv: Any, timeout_s: float) -> rp.CmdOutcome:
                cmd = list(argv)
                calls.append(cmd)
                if cmd[:3] == ["docker", "volume", "inspect"]:
                    return rp.CmdOutcome(1, "", "Error response from daemon: get ml1-open-webui-p05f-c_data: no such volume")
                if cmd[:3] == ["docker", "volume", "create"]:
                    return rp.CmdOutcome(0, "ml1-open-webui-p05f-c_data\n", "")
                if cmd[:2] == ["docker", "run"]:
                    # Stop cleanly right at empty check so subprocess.run is never invoked.
                    return rp.CmdOutcome(9, "", "")
                return rp.CmdOutcome(1, "", "unexpected")

            with self.assertRaises(rp.RuntimePrepError) as ctx:
                rp.create_and_populate_clone_volume(
                    tar_path=tar_path,
                    expected_archive_sha256=tar_sha,
                    volume_name="ml1-open-webui-p05f-c_data",
                    image_ref=pm.PINNED_OPEN_WEBUI_IMAGE,
                    expected_root_mode="0755",
                    expected_root_uid=0,
                    expected_root_gid=0,
                    disk_path=root,
                    runner=runner,
                )
            self.assertEqual(ctx.exception.code, "clone_volume_not_empty")
            self.assertEqual([c[:3] for c in calls], [
                ["docker", "volume", "inspect"],
                ["docker", "volume", "create"],
                ["docker", "run", "--rm"],
            ])

    def test_create_clone_validates_root_metadata_and_compose_project_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tar_path = root / "t0.tar"
            tar_path.write_bytes(b"synthetic-tar-bytes")
            tar_sha = hashlib.sha256(tar_path.read_bytes()).hexdigest()
            with self.assertRaises(rp.RuntimePrepError) as ctx:
                rp.create_and_populate_clone_volume(
                    tar_path=tar_path,
                    expected_archive_sha256=tar_sha,
                    volume_name="ml1-open-webui-p05f-c_data",
                    image_ref=pm.PINNED_OPEN_WEBUI_IMAGE,
                    expected_root_mode="755",
                    expected_root_uid=0,
                    expected_root_gid=0,
                    disk_path=root,
                )
            self.assertEqual(ctx.exception.code, "root_mode_invalid")
            with self.assertRaises(rp.RuntimePrepError) as ctx2:
                rp.create_and_populate_clone_volume(
                    tar_path=tar_path,
                    expected_archive_sha256=tar_sha,
                    volume_name="ml1-open-webui-p05f-c_data",
                    image_ref=pm.PINNED_OPEN_WEBUI_IMAGE,
                    expected_root_mode="0755",
                    expected_root_uid=True,
                    expected_root_gid=0,
                    disk_path=root,
                )
            self.assertEqual(ctx2.exception.code, "root_uid_invalid")
            branch = _make_branch()
            with self.assertRaises(rp.RuntimePrepError) as ctx3:
                rp.check_compose_config_in_memory(
                    project_name="wrong-project",
                    env_file=root / ".env",
                    compose_file=root / "compose.yaml",
                    override_file=root / "override.yaml",
                    branch=branch,
                )
            self.assertEqual(ctx3.exception.code, "project_name_mismatch")
            with self.assertRaises(rp.RuntimePrepError) as ctx4:
                rp.capture_volume_manifest(
                    "ml1-open-webui-p05f-c_data",
                    pm.PINNED_OPEN_WEBUI_IMAGE,
                    "timeout-test",
                    runner=lambda argv, timeout_s: rp.CmdOutcome(-1, "", "command_timed_out", timed_out=True),
                )
            self.assertEqual(ctx4.exception.code, "manifest_capture_timeout")

    def test_embedded_manifest_script_produces_valid_schema_v2(self) -> None:
        # Execute manifest script logic locally on a small temp tree by patching ROOT = "/data".
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "vol"
            src.mkdir()
            (src / "a.txt").write_bytes(b"abc")
            os.symlink("a.txt", src / "link.txt")
            script = rp._IN_CONTAINER_MANIFEST_SCRIPT.replace('ROOT = "/data"', f'ROOT = {str(src)!r}')
            import subprocess
            proc = subprocess.run([sys.executable, "-c", script, "unit-test"], capture_output=True, text=True, check=True)
            doc = json.loads(proc.stdout)
            validated = rp.mf.validate_manifest_document(doc)
            self.assertTrue(validated["complete"])
            self.assertEqual(validated["schema_version"], 2)
            self.assertEqual(validated["summary"]["files"], 1)
            self.assertEqual(validated["summary"]["symlinks"], 1)


if __name__ == "__main__":
    unittest.main()
