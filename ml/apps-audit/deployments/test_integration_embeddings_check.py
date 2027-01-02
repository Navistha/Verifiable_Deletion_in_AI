"""Offline stdlib unit and regression tests for Open WebUI <-> gtr-t5-base integration checker (v3)."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

_DEPLOY_DIR = Path(__file__).resolve().parent
if str(_DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(_DEPLOY_DIR))

import deploycheck as dc  # noqa: E402
import openwebui_check as ow  # noqa: E402

_MOD_PATH = _DEPLOY_DIR / "open-webui" / "integration_embeddings_check.py"
if "integration_embeddings_check" in sys.modules:
    iec = sys.modules["integration_embeddings_check"]
else:
    _SPEC = importlib.util.spec_from_file_location("integration_embeddings_check", _MOD_PATH)
    assert _SPEC and _SPEC.loader
    iec = importlib.util.module_from_spec(_SPEC)
    sys.modules["integration_embeddings_check"] = iec
    _SPEC.loader.exec_module(iec)

GOOD_READY = {
    "status": "ready",
    "load_state": "ready",
    "execution_mode": "research",
    "auth_mode": "bearer",
    "offline_mode": True,
    "synthetic_only": False,
    "shutting_down": False,
    "manifest_verified": True,
    "research_ready": True,
    "local_file_integrity": "verified",
    "manifest_completeness": "complete",
    "model_source_provenance": "matched_recorded_hf_lfs_digests",
    "upstream_revision_verified": False,
    "model_id": iec.EXPECTED_MODEL,
    "model_revision": iec.EXPECTED_MODEL_REVISION,
    "dimension": 768,
    "device": "cpu",
    "requested_dtype": "float32",
    "max_seq_length": 512,
    "pipeline_has_normalize_module": True,
    "requested_normalize_embeddings": True,
    "effective_normalization": iec.EXPECTED_NORMALIZATION,
}

_CID = "a" * 64
_IMG_ID = "sha256:" + "b" * 64
_REQ_SEQ = 0
_REF_UTC = "2027-01-02T09:12:00Z"
_VOL_CREATED_UTC = "2027-01-02T09:11:34Z"
_CHECKED_UTC = "2027-01-02T09:11:11Z"


def _good_freshness(
    *,
    project: str = "ml1-owui-embed-int-01",
    volume: str = "ml1-owui-embed-int-01_data",
    checked_utc: str = _CHECKED_UTC,
    all_absent: bool = True,
    errors: list | None = None,
    schema_version: object = 1,
    checks: list | None = None,
) -> dict:
    net = f"{project}_default"
    return {
        "schema_version": schema_version,
        "checked_utc": checked_utc,
        "project": project,
        "volume": volume,
        "network": net,
        "all_absent": all_absent,
        "errors": [] if errors is None else errors,
        "checks": [
            {"check": "project_containers_absent", "ok": True, "count": 0},
            {"check": "volume_absent", "ok": True},
            {"check": "volume_users_absent", "ok": True, "count": 0},
            {"check": "network_absent", "ok": True, "network": net},
        ] if checks is None else checks,
    }


def _next_req_id(prefix: str = "req") -> str:
    global _REQ_SEQ
    _REQ_SEQ += 1
    return f"{prefix}-{_REQ_SEQ:06d}"


def _good_log_event(*, batch_size: int = 1, prompt_tokens: int = 24, request_id: str | None = None) -> str:
    return json.dumps({
        "event": "http_request",
        "request_id": _next_req_id() if request_id is None else request_id,
        "method": "POST",
        "path": "/v1/embeddings",
        "status": 200,
        "batch_size": batch_size,
        "prompt_tokens": prompt_tokens,
        "execution_mode": "research",
        "synthetic_only": False,
        "manifest_verified": True,
        "effective_normalization": iec.EXPECTED_NORMALIZATION,
        "norm_min": 0.999999,
        "norm_max": 1.000001,
    })


def _make_docker_fixtures(
    *,
    project: str = "ml1-owui-embed-int-01",
    volume_name: str = "ml1-owui-embed-int-01_data",
    owui_port: int = 8318,
    embed_base_url: str = "http://host.docker.internal:8340/v1",
    container_id: str = _CID,
    container_json_id: str | None = None,
    image_id: str = _IMG_ID,
    image_json_id: str | None = None,
    status: str = "running",
    running: bool = True,
    paused: bool = False,
    restarting: bool = False,
    dead: bool = False,
    oom_killed: bool = False,
    health: str | None = "healthy",
    live_ports: object = "match",
    mounts: list[dict] | None = None,
    volume_label_project: str | None = None,
    extra_volume_user_id: str | None = None,
) -> tuple[dict, dict, dict, ow.Deps]:
    env_map = {
        **iec.INTEGRATION_COMPOSE_ENV,
        "RAG_OPENAI_API_BASE_URL": embed_base_url,
        **ow.IMAGE_ENV,
        "WEBUI_SECRET_KEY": "s" * 40,
        "RAG_OPENAI_API_KEY": "k" * 40,
    }
    state: dict = {
        "Status": status,
        "Running": running,
        "Paused": paused,
        "Restarting": restarting,
        "Dead": dead,
        "OOMKilled": oom_killed,
        "StartedAt": "2027-01-02T09:00:00Z",
        "FinishedAt": "0001-01-01T00:00:00Z",
    }
    if health is not None:
        state["Health"] = {"Status": health}
    if live_ports == "match":
        net_ports: object = {"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(owui_port)}]}
    else:
        net_ports = live_ports
    if mounts is None:
        mounts = [{"Type": "volume", "Name": volume_name, "Destination": "/app/backend/data", "RW": True}]
    container = {
        "Id": container_id if container_json_id is None else container_json_id,
        "Image": image_id,
        "Config": {
            "Image": ow.IMAGE_REF,
            "Labels": {"com.docker.compose.project": project, "com.docker.compose.service": "open-webui"},
            "Env": [f"{k}={v}" for k, v in env_map.items()],
        },
        "State": state,
        "HostConfig": {
            "PortBindings": {"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(owui_port)}]},
            "PublishAllPorts": False,
            "NetworkMode": f"{project}_default",
            "Privileged": False,
        },
        "NetworkSettings": {"Ports": net_ports},
        "Mounts": mounts,
    }
    image = {
        "Id": image_id if image_json_id is None else image_json_id,
        "RepoDigests": [f"{ow.REPOSITORY}@{ow.INDEX_DIGEST}"],
        "Architecture": "arm64",
        "Os": "linux",
        "Config": {"Labels": {"org.opencontainers.image.revision": ow.SOURCE_REVISION}},
    }
    volume = {
        "Name": volume_name,
        "Driver": "local",
        "CreatedAt": _VOL_CREATED_UTC,
        "Labels": {"com.docker.compose.project": project if volume_label_project is None else volume_label_project},
    }
    extra_user = {
        **container,
        "Id": extra_volume_user_id,
        "Config": {
            **container["Config"],
            "Labels": {"com.docker.compose.project": "other-project", "com.docker.compose.service": "other"},
        },
    } if extra_volume_user_id else None

    def fake_run(argv, timeout_s, input_text=None):
        if argv[:2] == ["docker", "ps"]:
            if any(a == f"volume={volume_name}" for a in argv):
                ids = [container_id] + ([extra_volume_user_id] if extra_volume_user_id else [])
                return dc.CommandResult(0, "\n".join(ids) + "\n", "")
            return dc.CommandResult(0, f"{container_id}\n", "")
        if argv[:4] == ["docker", "inspect", "--type", "container"]:
            refs = argv[4:]
            objs = []
            for r in refs:
                if extra_user and r == extra_volume_user_id:
                    objs.append(extra_user)
                else:
                    objs.append(container)
            return dc.CommandResult(0, json.dumps(objs), "")
        if argv[:4] == ["docker", "inspect", "--type", "image"]:
            return dc.CommandResult(0, json.dumps([image]), "")
        if argv[:4] == ["docker", "inspect", "--type", "volume"]:
            return dc.CommandResult(0, json.dumps([volume]), "")
        return dc.CommandResult(1, "", "unexpected docker argv")

    deps = ow.Deps(run=fake_run, machine=lambda: "arm64")
    return container, image, volume, deps


def _fake_get_json_ok(url: str, timeout_s: float = 5.0, opener=None) -> dc.HttpAnswer:
    if url.endswith("/api/version"):
        return dc.HttpAnswer(200, {"version": "0.13.5"}, None)
    return dc.HttpAnswer(200, {"status": True}, None)


def _make_valid_http(log_path: Path, *, batch_size: int = 1, doc_override=None, query_override=None):
    uploads: dict[str, dict] = {}
    counter = {"n": 0}

    def fake_http(port, method, path, *, body=None, headers=None, timeout_s=60.0):
        if port == 8340 and path == "/ready":
            return 200, dict(GOOD_READY), None
        if path == "/api/v1/auths/signup":
            return 200, {"token": "tok-admin", "id": "user-admin-1", "role": "admin"}, None
        if path == "/api/v1/retrieval/embedding":
            return 200, {
                "RAG_EMBEDDING_ENGINE": "openai",
                "RAG_EMBEDDING_MODEL": iec.EXPECTED_MODEL,
                "openai_config": {"url": "http://host.docker.internal:8340/v1"},
            }, None
        if path.startswith("/api/v1/files/?"):
            doc = iec.INTEGRATION_DOCS[counter["n"]]
            counter["n"] += 1
            fid = f"fid-{doc['doc_key']}"
            content = f"{doc['title']}\n\n{doc['text']}\n"
            cbytes = content.encode("utf-8")
            uploads[fid] = {
                "id": fid,
                "user_id": "user-admin-1",
                "hash": hashlib.sha256(cbytes).hexdigest(),
                "meta": {
                    "collection_name": f"file-{fid}",
                    "file_hash": hashlib.sha256(cbytes).hexdigest(),
                },
                "data": {"status": "completed", "error": None, "content": content},
            }
            if doc_override is not None:
                fid, uploads[fid] = doc_override(doc, fid, uploads[fid], log_path)
            else:
                with log_path.open("a", encoding="utf-8") as fh:
                    fh.write(_good_log_event(batch_size=batch_size, prompt_tokens=22) + "\n")
            return 200, {"id": fid}, None
        if path.endswith("/process/status"):
            return 200, {"status": "completed", "error": None}, None
        if path.startswith("/api/v1/files/"):
            fid = path.rsplit("/", 1)[-1]
            return 200, uploads[fid], None
        if path == "/api/v1/retrieval/query/doc":
            req = json.loads(body.decode("utf-8"))
            fid = req["collection_name"].removeprefix("file-")
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(_good_log_event(batch_size=1, prompt_tokens=9) + "\n")
            resp = {
                "ids": [[f"chunk-{fid}"]],
                "documents": [[uploads[fid]["data"]["content"]]],
                "metadatas": [[{"file_id": fid}]],
                "distances": [[0.18]],
            }
            if query_override is not None:
                resp = query_override(fid, resp)
            return 200, resp, None
        return 404, None, "http_error"

    return fake_http


class TestDeploymentIdentityRealChecks(unittest.TestCase):
    def _cfg(self, td: str) -> iec.IntegrationConfig:
        lp = Path(td) / "embed.jsonl"
        lp.write_text("", encoding="utf-8")
        return iec.IntegrationConfig(
            project="ml1-owui-embed-int-01",
            volume="ml1-owui-embed-int-01_data",
            owui_port=8318,
            embed_base_url="http://host.docker.internal:8340/v1",
            embed_log_path=lp,
            out_path=Path(td) / "out.json",
        )

    def test_verify_deployment_real_check_objects_pass_and_serialize(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _, _, _, deps = _make_docker_fixtures()
            with mock.patch.object(dc, "get_json", side_effect=_fake_get_json_ok):
                ok, rep = iec.verify_deployment_before_mutations(
                    self._cfg(td), deps=deps, architecture="arm64",
                    freshness_evidence=_good_freshness(),
                    reference_utc=iec._parse_utc_timestamp(_REF_UTC),
                )
            self.assertTrue(ok, rep)
            self.assertEqual(rep["errors"], [])
            self.assertTrue(rep["pre_creation_freshness_verified"])
            self.assertEqual(rep["freshness_validation"]["lead_time_s"], 23.0)
            self.assertTrue(rep["checks"])
            encoded = json.dumps(rep)
            self.assertIn("ml1-owui-embed-int-01_data", encoded)

    def test_freshness_evidence_mandatory_and_strictly_validated(self) -> None:
        import datetime
        ref_dt = datetime.datetime(2027, 1, 2, 9, 12, 0, tzinfo=datetime.timezone.utc)
        bad_cases = [
            ("none_missing", None, "freshness_evidence_missing"),
            ("volume_absent_false", _good_freshness(checks=[
                {"check": "project_containers_absent", "ok": True, "count": 0},
                {"check": "volume_absent", "ok": False},
                {"check": "volume_users_absent", "ok": True, "count": 0},
                {"check": "network_absent", "ok": True, "network": "ml1-owui-embed-int-01_default"},
            ]), "freshness_check_failed:volume_absent"),
            ("future_2099", _good_freshness(checked_utc="2099-01-01T00:00:00Z"), "freshness_checked_after_volume_created"),
            ("stale_over_window", _good_freshness(checked_utc="2027-01-02T08:00:00Z"), "freshness_evidence_stale"),
            ("naive_timestamp", _good_freshness(checked_utc="2027-01-02T09:11:11"), "freshness_checked_utc_invalid"),
            ("wrong_schema", _good_freshness(schema_version=2), "freshness_schema_invalid"),
            ("bool_schema", _good_freshness(schema_version=True), "freshness_schema_invalid"),
            ("wrong_project", _good_freshness(project="ml1-owui-embed-int-99"), "freshness_project_mismatch"),
            ("wrong_volume", _good_freshness(volume="other_data"), "freshness_volume_mismatch"),
            ("all_absent_false", _good_freshness(all_absent=False), "freshness_all_absent_not_true"),
            ("nonempty_errors", _good_freshness(errors=["volume_already_exists"]), "freshness_errors_nonempty"),
            ("nonzero_count", _good_freshness(checks=[
                {"check": "project_containers_absent", "ok": True, "count": 1},
                {"check": "volume_absent", "ok": True},
                {"check": "volume_users_absent", "ok": True, "count": 0},
                {"check": "network_absent", "ok": True, "network": "ml1-owui-embed-int-01_default"},
            ]), "freshness_nonzero_count:project_containers_absent"),
            ("duplicate_check", _good_freshness(checks=[
                {"check": "project_containers_absent", "ok": True, "count": 0},
                {"check": "volume_absent", "ok": True},
                {"check": "volume_absent", "ok": True},
                {"check": "volume_users_absent", "ok": True, "count": 0},
                {"check": "network_absent", "ok": True, "network": "ml1-owui-embed-int-01_default"},
            ]), "freshness_duplicate_check:volume_absent"),
            ("missing_check", _good_freshness(checks=[
                {"check": "project_containers_absent", "ok": True, "count": 0},
                {"check": "volume_absent", "ok": True},
                {"check": "volume_users_absent", "ok": True, "count": 0},
            ]), "freshness_missing_check:network_absent"),
            ("unexpected_check", _good_freshness(checks=[
                {"check": "project_containers_absent", "ok": True, "count": 0},
                {"check": "volume_absent", "ok": True},
                {"check": "volume_users_absent", "ok": True, "count": 0},
                {"check": "network_absent", "ok": True, "network": "ml1-owui-embed-int-01_default"},
                {"check": "extra", "ok": True},
            ]), "freshness_unexpected_check:extra"),
            ("wrong_network_in_check", _good_freshness(checks=[
                {"check": "project_containers_absent", "ok": True, "count": 0},
                {"check": "volume_absent", "ok": True},
                {"check": "volume_users_absent", "ok": True, "count": 0},
                {"check": "network_absent", "ok": True, "network": "wrong_default"},
            ]), "freshness_network_check_mismatch"),
        ]
        with tempfile.TemporaryDirectory() as td:
            for label, fev, expected_err in bad_cases:
                with self.subTest(label=label):
                    log_p = Path(td) / f"{label}.jsonl"
                    log_p.write_text("", encoding="utf-8")
                    cfg = iec.IntegrationConfig(
                        project="ml1-owui-embed-int-01",
                        volume="ml1-owui-embed-int-01_data",
                        owui_port=8318,
                        embed_base_url="http://host.docker.internal:8340/v1",
                        embed_log_path=log_p,
                        out_path=Path(td) / f"{label}.json",
                    )
                    _, _, _, deps = _make_docker_fixtures()
                    calls: list[tuple[str, str]] = []

                    def spy_http(port, method, path, **kw):
                        calls.append((method, path))
                        return 200, {}, None

                    with mock.patch.object(dc, "get_json", side_effect=_fake_get_json_ok):
                        rc, rep = iec.run_live_integration(
                            cfg, deps=deps, http_fn=spy_http, architecture="arm64",
                            freshness_evidence=fev, reference_utc=ref_dt,
                        )
                    self.assertEqual(rc, 1, f"{label}: {rep}")
                    self.assertEqual(rep["verdict"], "deployment_identity_unverified", label)
                    self.assertEqual(rep["mutations_sent"], 0, label)
                    self.assertEqual(calls, [], label)
                    self.assertIn(expected_err, rep["deployment_identity"]["errors"], label)

            # CLI without --freshness-report must refuse with exit 2 and create no output
            import contextlib, io
            log_cli = Path(td) / "cli.jsonl"
            log_cli.write_text("", encoding="utf-8")
            out_cli = Path(td) / "cli_out.json"
            with contextlib.redirect_stdout(io.StringIO()):
                rc_cli = iec.main(["--embed-log", str(log_cli), "--out", str(out_cli)])
            self.assertEqual(rc_cli, 2)
            self.assertFalse(out_cli.exists())

    def test_verify_deployment_rejects_stopped_transitional_unhealthy_and_wrong_mount(self) -> None:
        cases = [
            ("stopped", {"status": "exited", "running": False, "live_ports": {}}),
            ("paused", {"status": "paused", "running": True, "paused": True}),
            ("restarting", {"status": "restarting", "running": True, "restarting": True}),
            ("dead", {"status": "dead", "running": False, "dead": True}),
            ("oom", {"status": "running", "running": True, "oom_killed": True}),
            ("unhealthy", {"health": "unhealthy"}),
            ("health_starting", {"health": "starting"}),
            ("health_missing", {"health": None}),
            ("empty_live_ports", {"live_ports": {}}),
            ("extra_live_port", {"live_ports": {
                "8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8318"}],
                "9090/tcp": [{"HostIp": "0.0.0.0", "HostPort": "9090"}],
            }}),
            ("wrong_volume_mount", {"mounts": [{"Type": "volume", "Name": "wrong_data", "Destination": "/app/backend/data", "RW": True}]}),
            ("readonly_mount", {"mounts": [{"Type": "volume", "Name": "ml1-owui-embed-int-01_data", "Destination": "/app/backend/data", "RW": False}]}),
            ("contradictory_container_id", {"container_json_id": "c" * 64}),
            ("contradictory_image_id", {"image_json_id": "sha256:" + "d" * 64}),
            ("wrong_volume_label", {"volume_label_project": "other-proj"}),
            ("shared_volume_user", {"extra_volume_user_id": "f" * 64}),
        ]
        with tempfile.TemporaryDirectory() as td:
            for label, kwargs in cases:
                with self.subTest(label=label):
                    cfg = self._cfg(td)
                    cfg = iec.IntegrationConfig(
                        project=cfg.project, volume=cfg.volume, owui_port=cfg.owui_port,
                        embed_base_url=cfg.embed_base_url, embed_log_path=cfg.embed_log_path,
                        out_path=Path(td) / f"{label}.json",
                    )
                    _, _, _, deps = _make_docker_fixtures(**kwargs)
                    calls: list[tuple[str, str]] = []

                    def spy_http(port, method, path, **kw):
                        calls.append((method, path))
                        return 200, {}, None

                    with mock.patch.object(dc, "get_json", side_effect=_fake_get_json_ok):
                        ok, rep = iec.verify_deployment_before_mutations(
                            cfg, deps=deps, architecture="arm64",
                            freshness_evidence=_good_freshness(),
                            reference_utc=iec._parse_utc_timestamp(_REF_UTC),
                        )
                        self.assertFalse(ok, f"{label} unexpectedly passed: {rep}")
                        self.assertTrue(rep["errors"], label)
                        json.dumps(rep)
                        rc, full = iec.run_live_integration(
                            cfg, deps=deps, http_fn=spy_http, architecture="arm64",
                            freshness_evidence=_good_freshness(),
                            reference_utc=iec._parse_utc_timestamp(_REF_UTC),
                        )
                    self.assertEqual(rc, 1, label)
                    self.assertEqual(full["mutations_sent"], 0, label)
                    self.assertEqual(calls, [], label)

    def test_verify_deployment_handles_missing_container_and_failed_inspect(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = self._cfg(td)

            def missing_run(argv, timeout_s, input_text=None):
                return dc.CommandResult(0, "", "")

            ok, rep = iec.verify_deployment_before_mutations(
                cfg, deps=ow.Deps(run=missing_run, machine=lambda: "arm64"), architecture="arm64"
            )
            self.assertFalse(ok)
            self.assertEqual(rep["errors"], ["not_deployed"])
            json.dumps(rep)

            def bad_inspect_run(argv, timeout_s, input_text=None):
                if argv[:2] == ["docker", "ps"]:
                    return dc.CommandResult(0, _CID + "\n", "")
                return dc.CommandResult(1, "", "Error: no such container")

            ok2, rep2 = iec.verify_deployment_before_mutations(
                cfg, deps=ow.Deps(run=bad_inspect_run, machine=lambda: "arm64"), architecture="arm64"
            )
            self.assertFalse(ok2)
            self.assertIn("not_found", rep2["errors"])
            json.dumps(rep2)

    def test_verify_integration_resources_absent(self) -> None:
        def all_absent(argv, timeout_s, input_text=None):
            if argv[:2] == ["docker", "ps"]:
                return dc.CommandResult(0, "", "")
            if argv[:3] == ["docker", "volume", "inspect"]:
                return dc.CommandResult(1, "", "Error response from daemon: no such volume")
            if argv[:3] == ["docker", "network", "inspect"]:
                return dc.CommandResult(1, "", "Error response from daemon: no such network")
            return dc.CommandResult(1, "", "unexpected")

        ok, rep = iec.verify_integration_resources_absent(
            "ml1-owui-embed-int-01", "ml1-owui-embed-int-01_data",
            deps=ow.Deps(run=all_absent, machine=lambda: "arm64"),
        )
        self.assertTrue(ok, rep)
        self.assertTrue(rep["all_absent"])

        def vol_exists(argv, timeout_s, input_text=None):
            if argv[:3] == ["docker", "volume", "inspect"]:
                return dc.CommandResult(0, "ml1-owui-embed-int-01_data\n", "")
            return all_absent(argv, timeout_s, input_text)

        ok2, rep2 = iec.verify_integration_resources_absent(
            "ml1-owui-embed-int-01", "ml1-owui-embed-int-01_data",
            deps=ow.Deps(run=vol_exists, machine=lambda: "arm64"),
        )
        self.assertFalse(ok2)
        self.assertIn("volume_already_exists", rep2["errors"])

        # Docker 29 wording: "Error response from daemon: network <name> not found"
        def docker29_absent(argv, timeout_s, input_text=None):
            if argv[:3] == ["docker", "network", "inspect"]:
                return dc.CommandResult(1, "", f"Error response from daemon: network {argv[-1]} not found")
            return all_absent(argv, timeout_s, input_text)

        ok3, rep3 = iec.verify_integration_resources_absent(
            "ml1-owui-embed-int-01", "ml1-owui-embed-int-01_data",
            deps=ow.Deps(run=docker29_absent, machine=lambda: "arm64"),
        )
        self.assertTrue(ok3, rep3)

        # Wrong network name in error must still fail closed
        def wrong_net_err(argv, timeout_s, input_text=None):
            if argv[:3] == ["docker", "network", "inspect"]:
                return dc.CommandResult(1, "", "Error response from daemon: network unrelated_net not found")
            return all_absent(argv, timeout_s, input_text)

        ok4, rep4 = iec.verify_integration_resources_absent(
            "ml1-owui-embed-int-01", "ml1-owui-embed-int-01_data",
            deps=ow.Deps(run=wrong_net_err, machine=lambda: "arm64"),
        )
        self.assertFalse(ok4)
        self.assertIn("network_check_failed:docker_unrecognized", rep4["errors"])


class TestIntegrationHelpers(unittest.TestCase):
    def test_verify_isolated_target(self) -> None:
        self.assertEqual(iec.verify_isolated_target("ml1-owui-embed-int-01", "ml1-owui-embed-int-01_data", 8318), [])
        self.assertIn("forbidden_or_empty_project", iec.verify_isolated_target("ml1-open-webui", "ml1-open-webui_data", 8318))
        self.assertIn("forbidden_or_empty_project", iec.verify_isolated_target("ml1-owui-embed-p05f", "ml1-owui-embed-p05f_data", 8318))
        self.assertIn("owui_port_not_in_allowed_integration_range", iec.verify_isolated_target("ml1-owui-embed-int-01", "ml1-owui-embed-int-01_data", 8310))
        self.assertIn("owui_port_not_in_allowed_integration_range", iec.verify_isolated_target("ml1-owui-embed-int-01", "ml1-owui-embed-int-01_data", 8312))
        self.assertIn("volume_must_belong_to_isolated_project", iec.verify_isolated_target("ml1-owui-embed-int-01", "other_data", 8318))
        self.assertIn("invalid_owui_port_type", iec.verify_isolated_target("ml1-owui-embed-int-01", "ml1-owui-embed-int-01_data", True))  # type: ignore[arg-type]

    def test_verify_local_embed_base_url(self) -> None:
        self.assertEqual(iec.verify_local_embed_base_url("http://host.docker.internal:8340/v1"), [])
        self.assertEqual(iec.verify_local_embed_base_url("http://127.0.0.1:8340/v1"), [])
        self.assertIn("embed_base_url_host_not_local_or_docker_gateway", iec.verify_local_embed_base_url("http://api.openai.com:8340/v1"))
        self.assertIn("embed_base_url_must_be_http", iec.verify_local_embed_base_url("https://host.docker.internal:8340/v1"))
        self.assertIn("embed_base_url_must_end_with_v1", iec.verify_local_embed_base_url("http://host.docker.internal:8340/api"))
        self.assertIn("embed_base_url_port_not_in_ml1_block", iec.verify_local_embed_base_url("http://host.docker.internal:9999/v1"))

    def test_verify_retrieval_embedding_config_rejects_status_false(self) -> None:
        good = {
            "RAG_EMBEDDING_ENGINE": "openai",
            "RAG_EMBEDDING_MODEL": iec.EXPECTED_MODEL,
            "openai_config": {"url": "http://host.docker.internal:8340/v1", "key": "redacted"},
        }
        self.assertEqual(iec.verify_retrieval_embedding_config(good, expected_base_url="http://host.docker.internal:8340/v1"), [])
        good_status = {**good, "status": True}
        self.assertEqual(iec.verify_retrieval_embedding_config(good_status, expected_base_url="http://host.docker.internal:8340/v1"), [])
        bad_status = {**good, "status": False}
        self.assertIn(
            "embedding_config_status_not_true",
            iec.verify_retrieval_embedding_config(bad_status, expected_base_url="http://host.docker.internal:8340/v1"),
        )
        bad = {
            "RAG_EMBEDDING_ENGINE": "",
            "RAG_EMBEDDING_MODEL": "sentence-transformers/all-MiniLM-L6-v2",
            "openai_config": {"url": "https://api.openai.com/v1"},
        }
        errs = iec.verify_retrieval_embedding_config(bad, expected_base_url="http://host.docker.internal:8340/v1")
        self.assertIn("unexpected_rag_embedding_engine", errs)
        self.assertIn("unexpected_rag_embedding_model", errs)
        self.assertIn("openai_config_url_mismatch", errs)

    def test_verify_endpoint_log_proof_request_id_and_strict_checks(self) -> None:
        logs = "\n".join([
            "Loading weights: 100%|##| 2/2",
            _good_log_event(batch_size=2, prompt_tokens=41, request_id="r-a"),
            json.dumps({"event": "http_request", "method": "GET", "path": "/v1/models", "status": 200}),
            _good_log_event(batch_size=1, prompt_tokens=12, request_id="r-b"),
        ])
        proof = iec.verify_endpoint_log_proof(logs, min_embed_requests=2, readiness=GOOD_READY)
        self.assertTrue(proof["passed"], proof)
        self.assertTrue(proof["multi_input_batching_observed"])
        self.assertEqual(proof["third_party_non_json_lines"], 1)
        self.assertEqual(proof["observed_request_ids"], ["r-a", "r-b"])
        self.assertFalse(iec.verify_endpoint_log_proof(logs, min_embed_requests=3)["passed"])

        # Duplicate request_id within phase
        dup_in_phase = _good_log_event(request_id="dup-1") + "\n" + _good_log_event(request_id="dup-1") + "\n"
        pd = iec.verify_endpoint_log_proof(dup_in_phase, min_embed_requests=2)
        self.assertFalse(pd["passed"])
        self.assertIn("duplicate_request_id_in_phase:1", pd["issues"])

        # Duplicate request_id across run
        pa = iec.verify_endpoint_log_proof(_good_log_event(request_id="shared-1") + "\n", seen_request_ids={"shared-1"})
        self.assertFalse(pa["passed"])
        self.assertIn("duplicate_request_id_across_run:0", pa["issues"])

        # Missing or blank request_id
        no_id_obj = json.loads(_good_log_event())
        del no_id_obj["request_id"]
        self.assertIn("embed_event_missing_or_invalid_request_id:0", iec.verify_endpoint_log_proof(json.dumps(no_id_obj))["issues"])
        blank_id_obj = {**no_id_obj, "request_id": "   "}
        self.assertIn("embed_event_missing_or_invalid_request_id:0", iec.verify_endpoint_log_proof(json.dumps(blank_id_obj))["issues"])

        # Synthetic, unverified manifest, corrupted JSON object line, non-200, bad norm
        bad_synth = json.dumps({**json.loads(_good_log_event()), "synthetic_only": True, "manifest_verified": False})
        ps = iec.verify_endpoint_log_proof(bad_synth, readiness=GOOD_READY)
        self.assertFalse(ps["passed"])
        self.assertIn("embed_event_synthetic_or_missing:0", ps["issues"])
        self.assertIn("embed_event_manifest_unverified:0", ps["issues"])

        bad_corrupt = "{not valid json\n" + _good_log_event()
        pc = iec.verify_endpoint_log_proof(bad_corrupt)
        self.assertFalse(pc["passed"])
        self.assertEqual(pc["corrupted_json_object_lines"], 1)

        bad_500 = json.dumps({**json.loads(_good_log_event()), "status": 500}) + "\n" + _good_log_event()
        p5 = iec.verify_endpoint_log_proof(bad_500)
        self.assertFalse(p5["passed"])
        self.assertEqual(p5["non_200_embed_events"], 1)

        bad_norm = json.dumps({**json.loads(_good_log_event()), "norm_max": 1.2})
        self.assertFalse(iec.verify_endpoint_log_proof(bad_norm)["passed"])

    def test_partial_trailing_log_line_does_not_advance_offset(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log_p = Path(td) / "stream.jsonl"
            ev1 = _good_log_event(request_id="stream-1")
            ev2 = _good_log_event(request_id="stream-2")
            partial = ev2[:25]
            log_p.write_bytes((ev1 + "\n" + partial).encode("utf-8"))
            # Wait expires with incomplete trailing line: offset stays at len(ev1 + "\n")
            proof1, off1, trunc1 = iec._wait_for_phase_logs(
                log_p, 0, phase="ingest:a", readiness=GOOD_READY, wait_s=0.0, interval_s=0.01, sleep_fn=lambda _: None,
            )
            self.assertFalse(trunc1)
            self.assertEqual(off1, len((ev1 + "\n").encode("utf-8")))
            self.assertFalse(proof1["passed"])
            self.assertIn("incomplete_trailing_log_line", proof1["issues"])

            # Once the trailing line finishes arriving, reading from off1 captures ev2 intact
            with log_p.open("ab") as fh:
                fh.write((ev2[25:] + "\n").encode("utf-8"))
            proof2, off2, trunc2 = iec._wait_for_phase_logs(
                log_p, off1, phase="query:a", readiness=GOOD_READY, wait_s=0.05, interval_s=0.01, sleep_fn=lambda _: None,
                seen_request_ids={"stream-1"},
            )
            self.assertFalse(trunc2)
            self.assertTrue(proof2["passed"], proof2)
            self.assertEqual(proof2["observed_request_ids"], ["stream-2"])
            self.assertEqual(off2, len(log_p.read_bytes()))

            # Truncation detected cleanly
            log_p.write_bytes(b"")
            proof3, off3, trunc3 = iec._wait_for_phase_logs(
                log_p, off2, phase="trunc", readiness=GOOD_READY, wait_s=0.0, interval_s=0.01, sleep_fn=lambda _: None,
            )
            self.assertTrue(trunc3)
            self.assertFalse(proof3["passed"])
            self.assertEqual(off3, off2)

    def test_retrieval_validation_rejects_null_chunk_id_and_bad_distances(self) -> None:
        base_text = "The dome rotates along a bronze rail cleaned every Tuesday."
        phrase = "bronze rail cleaned every Tuesday"
        good = {
            "ids": [["chunk-1"]],
            "documents": [[base_text]],
            "metadatas": [[{"file_id": "f1"}]],
            "distances": [[0.25]],
        }
        res_ok = iec._verify_integration_retrieval_response(good, "f1", phrase, ["cedar shelf"])
        self.assertTrue(res_ok["ok"], res_ok)

        bad_cases = [
            ("chunk_id_none", {**good, "ids": [[None]]}, "invalid_chunk_id"),
            ("chunk_id_blank", {**good, "ids": [["   "]]}, "invalid_chunk_id"),
            ("missing_distances", {"ids": good["ids"], "documents": good["documents"], "metadatas": good["metadatas"]}, "distances_missing"),
            ("nan_distance", {**good, "distances": [[float("nan")]]}, "invalid_distance"),
            ("inf_distance", {**good, "distances": [[float("inf")]]}, "invalid_distance"),
            ("bool_distance", {**good, "distances": [[True]]}, "invalid_distance"),
            ("length_mismatch_meta", {**good, "metadatas": [[]]}, "result_array_length_mismatch"),
            ("length_mismatch_dist", {**good, "distances": [[0.1, 0.2]]}, "distances_length_mismatch"),
            ("foreign_file_id", {**good, "metadatas": [[{"file_id": "other"}]]}, "foreign_file_id_in_collection"),
            ("cross_doc", {**good, "documents": [[base_text + " cedar shelf"]]}, "cross_document_contamination"),
        ]
        for label, payload, expected_reason in bad_cases:
            with self.subTest(label=label):
                res = iec._verify_integration_retrieval_response(payload, "f1", phrase, ["cedar shelf"])
                self.assertFalse(res["ok"], f"{label}: {res}")
                self.assertEqual(res["reason"], expected_reason, f"{label}: {res}")

    def test_valid_live_flow_passes_and_end_to_end_real_docker_checks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log_p = Path(td) / "embed.jsonl"
            log_p.write_text("", encoding="utf-8")
            cfg = iec.IntegrationConfig(
                project="ml1-owui-embed-int-01",
                volume="ml1-owui-embed-int-01_data",
                owui_port=8318,
                embed_base_url="http://host.docker.internal:8340/v1",
                embed_log_path=log_p,
                out_path=Path(td) / "report.json",
                log_flush_wait_s=0.05,
            )
            _, _, _, deps = _make_docker_fixtures()
            with mock.patch.object(dc, "get_json", side_effect=_fake_get_json_ok):
                rc, rep = iec.run_live_integration(
                    cfg, deps=deps, http_fn=_make_valid_http(log_p, batch_size=1),
                    sleep_fn=lambda _: None, architecture="arm64",
                    freshness_evidence=_good_freshness(),
                    reference_utc=iec._parse_utc_timestamp(_REF_UTC),
                )
            self.assertEqual(rc, 0, rep)
            self.assertEqual(rep["verdict"], "passed")
            self.assertEqual(rep["endpoint_output_dim"], 768)
            self.assertIsNone(rep["stored_vector_dim"])
            self.assertFalse(rep["multi_input_batching_observed"])
            self.assertFalse(rep["cross_app_compatibility_claimed"])
            self.assertEqual(rep["attribution_method"], "temporal_window_only_not_correlation_header")
            self.assertEqual(len(rep["observed_request_ids"]), 4)
            self.assertEqual(len(set(rep["observed_request_ids"])), 4)

    def test_missing_log_events_classify_incomplete_and_failures_win(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # 1. Both query embedding events absent -> incomplete, exit 3 (reviewer repro!)
            log_q = Path(td) / "no_query_logs.jsonl"
            log_q.write_text("", encoding="utf-8")
            cfg_q = iec.IntegrationConfig(
                project="ml1-owui-embed-int-01",
                volume="ml1-owui-embed-int-01_data",
                owui_port=8318,
                embed_base_url="http://host.docker.internal:8340/v1",
                embed_log_path=log_q,
                out_path=Path(td) / "no_q.json",
                log_flush_wait_s=0.0,
            )
            base_q = _make_valid_http(log_q)

            def drop_query_logs(port, method, path, **kw):
                res = base_q(port, method, path, **kw)
                if path == "/api/v1/retrieval/query/doc":
                    lines = log_q.read_text(encoding="utf-8").splitlines()
                    log_q.write_text("\n".join(lines[:-1]) + ("\n" if lines[:-1] else ""), encoding="utf-8")
                return res

            _, _, _, deps = _make_docker_fixtures()
            with mock.patch.object(dc, "get_json", side_effect=_fake_get_json_ok):
                rc_q, rep_q = iec.run_live_integration(
                    cfg_q, deps=deps, http_fn=drop_query_logs, sleep_fn=lambda _: None, architecture="arm64",
                    freshness_evidence=_good_freshness(), reference_utc=iec._parse_utc_timestamp(_REF_UTC),
                )
            self.assertEqual(rc_q, 3, rep_q)
            self.assertEqual(rep_q["verdict"], "incomplete", rep_q)
            self.assertTrue(all(d["doc_status"] == "incomplete" for d in rep_q["documents"]))

            # 2. Missing ingestion embedding events -> incomplete, exit 3
            log_i = Path(td) / "no_ingest_logs.jsonl"
            log_i.write_text("", encoding="utf-8")
            cfg_i = iec.IntegrationConfig(
                project="ml1-owui-embed-int-01",
                volume="ml1-owui-embed-int-01_data",
                owui_port=8318,
                embed_base_url="http://host.docker.internal:8340/v1",
                embed_log_path=log_i,
                out_path=Path(td) / "no_i.json",
                log_flush_wait_s=0.0,
            )
            base_i = _make_valid_http(log_i)

            def drop_ingest_logs(port, method, path, **kw):
                res = base_i(port, method, path, **kw)
                if path.startswith("/api/v1/files/?"):
                    lines = log_i.read_text(encoding="utf-8").splitlines()
                    log_i.write_text("\n".join(lines[:-1]) + ("\n" if lines[:-1] else ""), encoding="utf-8")
                return res

            with mock.patch.object(dc, "get_json", side_effect=_fake_get_json_ok):
                rc_i, rep_i = iec.run_live_integration(
                    cfg_i, deps=deps, http_fn=drop_ingest_logs, sleep_fn=lambda _: None, architecture="arm64",
                    freshness_evidence=_good_freshness(), reference_utc=iec._parse_utc_timestamp(_REF_UTC),
                )
            self.assertEqual(rc_i, 3, rep_i)
            self.assertEqual(rep_i["verdict"], "incomplete", rep_i)

            # 3. Missing query logs PLUS confirmed retrieval failure -> failed, exit 1 (failure takes precedence!)
            log_m = Path(td) / "mixed.jsonl"
            log_m.write_text("", encoding="utf-8")
            cfg_m = iec.IntegrationConfig(
                project="ml1-owui-embed-int-01",
                volume="ml1-owui-embed-int-01_data",
                owui_port=8318,
                embed_base_url="http://host.docker.internal:8340/v1",
                embed_log_path=log_m,
                out_path=Path(td) / "mixed.json",
                log_flush_wait_s=0.0,
            )
            base_m = _make_valid_http(
                log_m,
                query_override=lambda fid, resp: {**resp, "documents": [["unrelated text"]]},
            )

            def mixed_http(port, method, path, **kw):
                res = base_m(port, method, path, **kw)
                if path == "/api/v1/retrieval/query/doc":
                    lines = log_m.read_text(encoding="utf-8").splitlines()
                    log_m.write_text("\n".join(lines[:-1]) + ("\n" if lines[:-1] else ""), encoding="utf-8")
                return res

            with mock.patch.object(dc, "get_json", side_effect=_fake_get_json_ok):
                rc_m, rep_m = iec.run_live_integration(
                    cfg_m, deps=deps, http_fn=mixed_http, sleep_fn=lambda _: None, architecture="arm64",
                    freshness_evidence=_good_freshness(), reference_utc=iec._parse_utc_timestamp(_REF_UTC),
                )
            self.assertEqual(rc_m, 1, rep_m)
            self.assertEqual(rep_m["verdict"], "failed", rep_m)

    def test_duplicate_request_id_across_ingestion_and_query_fails_run(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log_p = Path(td) / "embed.jsonl"
            log_p.write_text("", encoding="utf-8")
            cfg = iec.IntegrationConfig(
                project="ml1-owui-embed-int-01",
                volume="ml1-owui-embed-int-01_data",
                owui_port=8318,
                embed_base_url="http://host.docker.internal:8340/v1",
                embed_log_path=log_p,
                out_path=Path(td) / "dup.json",
                log_flush_wait_s=0.05,
            )
            base_http = _make_valid_http(log_p)

            def dup_http(port, method, path, **kw):
                res = base_http(port, method, path, **kw)
                if path == "/api/v1/retrieval/query/doc":
                    # Overwrite the last appended event's request_id with the first event's request_id
                    lines = log_p.read_text(encoding="utf-8").splitlines()
                    first_id = json.loads(lines[0])["request_id"]
                    last_ev = json.loads(lines[-1])
                    last_ev["request_id"] = first_id
                    lines[-1] = json.dumps(last_ev)
                    log_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
                return res

            _, _, _, deps = _make_docker_fixtures()
            with mock.patch.object(dc, "get_json", side_effect=_fake_get_json_ok):
                rc, rep = iec.run_live_integration(
                    cfg, deps=deps, http_fn=dup_http, sleep_fn=lambda _: None, architecture="arm64",
                    freshness_evidence=_good_freshness(), reference_utc=iec._parse_utc_timestamp(_REF_UTC),
                )
            self.assertEqual(rc, 1)
            self.assertEqual(rep["verdict"], "failed")
            self.assertIn("duplicate_request_id_across_run:0", rep["documents"][0]["query_log_proof"]["issues"])

    def test_reviewer_false_positive_repro_now_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log_p = Path(td) / "embed.jsonl"
            log_p.write_text("", encoding="utf-8")
            cfg = iec.IntegrationConfig(
                project="ml1-owui-embed-int-01",
                volume="ml1-owui-embed-int-01_data",
                owui_port=8318,
                embed_base_url="http://host.docker.internal:8340/v1",
                embed_log_path=log_p,
                out_path=Path(td) / "fp.json",
                process_poll_limit_s=0.05,
                log_flush_wait_s=0.05,
            )

            def fake_http(port, method, path, *, body=None, headers=None, timeout_s=60.0):
                if port == 8340 and path == "/ready":
                    return 200, dict(GOOD_READY), None
                if path == "/api/v1/auths/signup":
                    return 200, {"token": "tok-admin", "id": "u1", "role": "admin"}, None
                if path == "/api/v1/retrieval/embedding":
                    return 200, {"RAG_EMBEDDING_ENGINE": "openai", "RAG_EMBEDDING_MODEL": iec.EXPECTED_MODEL, "openai_config": {"url": "http://host.docker.internal:8340/v1"}}, None
                if path.startswith("/api/v1/files/?"):
                    with log_p.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps({**json.loads(_good_log_event()), "synthetic_only": True, "manifest_verified": False}) + "\n")
                    return 200, {"id": "dup-file-id", "data": {"status": "failed", "error": "boom"}}, None
                if path.endswith("/process/status"):
                    return 200, {"status": "failed", "error": "boom"}, None
                if path.startswith("/api/v1/files/"):
                    return 200, {"id": "dup-file-id", "user_id": "other-user", "data": {"status": "failed", "error": "boom"}, "meta": {}}, None
                if path == "/api/v1/retrieval/query/doc":
                    return 200, {"ids": [[None]], "documents": [["completely unrelated text"]], "metadatas": [[{"file_id": "wrong"}]]}, None
                return 404, None, "http_error"

            _, _, _, deps = _make_docker_fixtures()
            with mock.patch.object(dc, "get_json", side_effect=_fake_get_json_ok):
                rc, rep = iec.run_live_integration(
                    cfg, deps=deps, http_fn=fake_http, sleep_fn=lambda _: None, architecture="arm64",
                    freshness_evidence=_good_freshness(), reference_utc=iec._parse_utc_timestamp(_REF_UTC),
                )
            self.assertEqual(rc, 1)
            self.assertEqual(rep["verdict"], "failed")
            self.assertEqual(rep["documents"][1]["upload_outcome"], "duplicate_file_id")

    def test_fresh_log_and_uncertain_upload_and_compose_env_sync(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dirty_log = Path(td) / "dirty.jsonl"
            dirty_log.write_text(_good_log_event() + "\n", encoding="utf-8")
            cfg_dirty = iec.IntegrationConfig(
                project="ml1-owui-embed-int-01",
                volume="ml1-owui-embed-int-01_data",
                owui_port=8318,
                embed_base_url="http://host.docker.internal:8340/v1",
                embed_log_path=dirty_log,
                out_path=Path(td) / "d.json",
            )
            rc, rep = iec.run_live_integration(cfg_dirty)
            self.assertEqual(rc, 2)
            self.assertIn("embed_log_not_fresh_contains_prior_embed_events", rep["errors"])

            # Uncertain 500 stops without retry
            log2 = Path(td) / "l2.jsonl"
            log2.write_text("", encoding="utf-8")
            cfg2 = iec.IntegrationConfig(
                project="ml1-owui-embed-int-01",
                volume="ml1-owui-embed-int-01_data",
                owui_port=8318,
                embed_base_url="http://host.docker.internal:8340/v1",
                embed_log_path=log2,
                out_path=Path(td) / "u.json",
            )
            uploads_seen = 0

            def unc_http(port, method, path, **kw):
                nonlocal uploads_seen
                if port == 8340 and path == "/ready":
                    return 200, dict(GOOD_READY), None
                if path == "/api/v1/auths/signup":
                    return 200, {"token": "t", "id": "u", "role": "admin"}, None
                if path == "/api/v1/retrieval/embedding":
                    return 200, {"RAG_EMBEDDING_ENGINE": "openai", "RAG_EMBEDDING_MODEL": iec.EXPECTED_MODEL, "openai_config": {"url": "http://host.docker.internal:8340/v1"}}, None
                if path.startswith("/api/v1/files/?"):
                    uploads_seen += 1
                    return 500, None, "http_error"
                return 404, None, "http_error"

            _, _, _, deps = _make_docker_fixtures()
            with mock.patch.object(dc, "get_json", side_effect=_fake_get_json_ok):
                rc2, rep2 = iec.run_live_integration(
                    cfg2, deps=deps, http_fn=unc_http, architecture="arm64",
                    freshness_evidence=_good_freshness(), reference_utc=iec._parse_utc_timestamp(_REF_UTC),
                )
            self.assertEqual(rc2, 1)
            self.assertEqual(uploads_seen, 1)
            self.assertEqual(rep2["mutations_sent"], 2)
            self.assertTrue(rep2["documents"][0]["reconciliation_required"])

            # Compose env matches INTEGRATION_COMPOSE_ENV exactly
            compose_path = _DEPLOY_DIR / "open-webui" / "compose.embeddings-integration.yaml"
            compose_text = compose_path.read_text(encoding="utf-8")
            for k, v in iec.INTEGRATION_COMPOSE_ENV.items():
                self.assertIn(f'{k}: "{v}"', compose_text)

    def test_endpoint_readiness_policy_and_processing_timeout(self) -> None:
        self.assertEqual(iec.verify_endpoint_readiness(GOOD_READY), [])
        for field, bad_val, code in (
            ("upstream_revision_verified", True, "endpoint_ready_mismatch:upstream_revision_verified"),
            ("synthetic_only", True, "endpoint_ready_mismatch:synthetic_only"),
            ("dimension", 384, "endpoint_ready_dimension_mismatch"),
            ("device", "mps", "endpoint_ready_mismatch:device"),
            ("requested_dtype", "float16", "endpoint_ready_mismatch:requested_dtype"),
            ("max_seq_length", 256, "endpoint_ready_max_seq_length_mismatch"),
            ("pipeline_has_normalize_module", False, "endpoint_ready_mismatch:pipeline_has_normalize_module"),
            ("requested_normalize_embeddings", False, "endpoint_ready_mismatch:requested_normalize_embeddings"),
        ):
            r = dict(GOOD_READY)
            r[field] = bad_val
            self.assertIn(code, iec.verify_endpoint_readiness(r))

        with tempfile.TemporaryDirectory() as td:
            log_p = Path(td) / "embed.jsonl"
            log_p.write_text("", encoding="utf-8")
            cfg = iec.IntegrationConfig(
                project="ml1-owui-embed-int-01",
                volume="ml1-owui-embed-int-01_data",
                owui_port=8318,
                embed_base_url="http://host.docker.internal:8340/v1",
                embed_log_path=log_p,
                out_path=Path(td) / "to.json",
                process_poll_limit_s=0.0,
                log_flush_wait_s=0.05,
            )
            base_http = _make_valid_http(log_p, batch_size=2)

            def pending_http(port, method, path, **kw):
                if path.endswith("/process/status"):
                    return 200, {"status": "pending", "error": None}, None
                return base_http(port, method, path, **kw)

            _, _, _, deps = _make_docker_fixtures()
            with mock.patch.object(dc, "get_json", side_effect=_fake_get_json_ok):
                rc, rep = iec.run_live_integration(
                    cfg, deps=deps, http_fn=pending_http, sleep_fn=lambda _: None, architecture="arm64",
                    freshness_evidence=_good_freshness(), reference_utc=iec._parse_utc_timestamp(_REF_UTC),
                )
            self.assertEqual(rc, 3)
            self.assertEqual(rep["verdict"], "incomplete")
            self.assertTrue(rep["multi_input_batching_observed"])


if __name__ == "__main__":
    unittest.main()
