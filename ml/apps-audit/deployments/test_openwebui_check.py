"""Offline tests for openwebui_check.py and the Open WebUI candidate configuration files.

No Docker, network or app: commands go through fake runners, HTTP through fake openers, and
Docker objects are the synthetic fixtures in synthetic_fixtures.py.
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import json
import re
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace

from unittest import mock

import deploycheck as dc
import openwebui_check as ow
import store_probe as sp
import synthetic_fixtures as fx

# Every variable compose.yaml sets, with where the v0.13.5 source reads it
# (backend/open_webui/<file>:<line> at tag v0.13.5, commit 926f826e). A new variable needs a
# source reference here before it can be added to compose.yaml.
VERIFIED_IN_SOURCE = {
    "WEBUI_SECRET_KEY": "env.py:776 (rejected when empty and WEBUI_AUTH is on, env.py:793)",
    "OFFLINE_MODE": "env.py:1200",
    "HF_HUB_OFFLINE": "env.py:1203 (set by OFFLINE_MODE; read by huggingface_hub)",
    "ENABLE_VERSION_UPDATE_CHECK": "env.py:1199",
    "ENABLE_OLLAMA_API": "config.py:225",
    "ENABLE_OPENAI_API": "config.py:305",
    "VECTOR_DB": "config.py:481",
    "RAG_EMBEDDING_ENGINE": "config.py:1013",
    "RAG_EMBEDDING_MODEL": "config.py:1019",
    "ENABLE_PERSISTENT_CONFIG": "config.py:3429 (models/config.py: off means env values only)",
    "WEBUI_AUTH": "env.py:766",
    "ENABLE_SIGNUP": "config.py:1682 (first admin not gated, routers/auths.py:867)",
    "DEFAULT_USER_ROLE": "config.py:1744",
    "ENABLE_COMMUNITY_SHARING": "config.py:2160",
    "ENABLE_WEB_SEARCH": "config.py:1156",
    "ENABLE_IMAGE_GENERATION": "config.py:1346",
    "ENABLE_GOOGLE_DRIVE_INTEGRATION": "config.py:820",
    "ENABLE_ONEDRIVE_INTEGRATION": "config.py:826",
    "ENABLE_OTEL": "env.py:1261",
}

COMPOSE_TEXT = ow.COMPOSE_FILE.read_text(encoding="utf-8")
ENV_EXAMPLE = ow.DEPLOY_DIR / ".env.example"


def compose_environment() -> dict[str, str]:
    block = COMPOSE_TEXT.split("    environment:\n", 1)[1].split("    healthcheck:\n", 1)[0]
    values = {}
    for line in block.splitlines():
        match = re.fullmatch(r"      ([A-Z_]+): (.*)", line)
        if match:
            raw = match.group(2)
            values[match.group(1)] = raw[1:-1] if raw.startswith('"') and raw.endswith('"') else raw
    return values


class ComposeFileTests(unittest.TestCase):
    def test_image_is_the_candidate_with_a_full_digest(self):
        images = re.findall(r"^\s+image: (\S+)$", COMPOSE_TEXT, flags=re.M)
        self.assertEqual(images, [ow.IMAGE_REF])
        self.assertRegex(ow.IMAGE_REF, r"^ghcr\.io/open-webui/open-webui:v0\.13\.5@sha256:[0-9a-f]{64}$")
        self.assertNotIn(":latest", COMPOSE_TEXT)
        self.assertNotIn(":main", COMPOSE_TEXT)
        for digest in ow.PLATFORM_DIGESTS.values():
            self.assertRegex(digest, r"^sha256:[0-9a-f]{64}$")
            self.assertIn(digest, COMPOSE_TEXT)

    def test_expected_version_matches_the_image_tag(self):
        self.assertEqual((ow.APP_VERSION, ow.TAG), ("0.13.5", "v0.13.5"))
        self.assertIn(f":v{ow.APP_VERSION}@", ow.IMAGE_REF)
        literal = {url: answer for url, answer in fx.healthy_routes().items()}
        literal["http://127.0.0.1:8310/api/version"] = (200, b'{"version": "0.13.5", "deployment_id": ""}')
        checks = ow.run_version(8310, ow.Deps(opener=fx.FakeOpener(literal)))
        self.assertEqual(checks[0].status, dc.PASS)

    def test_project_port_volume_and_no_shared_services(self):
        self.assertIn(f"name: {ow.PROJECT}\n", COMPOSE_TEXT)
        self.assertIn('- "127.0.0.1:${ML1_OPEN_WEBUI_PORT:-8310}:8080"', COMPOSE_TEXT)
        self.assertIn(f"- data:{ow.DATA_TARGET}", COMPOSE_TEXT)
        self.assertIn("\nvolumes:\n  data: {}\n", COMPOSE_TEXT)
        services = re.findall(r"^  ([a-z0-9-]+):$", COMPOSE_TEXT.split("\nvolumes:\n")[0], flags=re.M)
        self.assertEqual(services, [ow.SERVICE])
        self.assertNotIn("0.0.0.0", COMPOSE_TEXT)
        self.assertNotIn("privileged", COMPOSE_TEXT)

    def test_secret_is_required_and_not_written(self):
        self.assertRegex(COMPOSE_TEXT, r"\n      WEBUI_SECRET_KEY: \$\{WEBUI_SECRET_KEY:\?[^}]+\}\n")

    def test_environment_matches_profile_and_source(self):
        environment = compose_environment()
        secret = environment.pop(ow.SECRET_VARIABLE)
        self.assertTrue(secret.startswith("${WEBUI_SECRET_KEY:?"))
        self.assertEqual(environment, ow.COMPOSE_ENV)
        self.assertEqual(set(environment) | {ow.SECRET_VARIABLE}, set(VERIFIED_IN_SOURCE))

    def test_health_check_is_the_image_test(self):
        self.assertIn("curl --silent --fail http://localhost:$${PORT:-8080}/health | jq -ne 'input.status == true'",
                      COMPOSE_TEXT)

    def test_env_example_has_no_secret(self):
        values = dc.parse_env_file(ENV_EXAMPLE.read_text(encoding="utf-8"))
        self.assertEqual(values[ow.SECRET_VARIABLE], "")
        self.assertEqual(values[ow.PORT_VARIABLE], str(ow.DEFAULT_HOST_PORT))
        self.assertTrue(all(len(value) < dc.MIN_SECRET_CHARS for value in values.values()))
        self.assertEqual(set(values), {ow.SECRET_VARIABLE, ow.PORT_VARIABLE, "ML1_OPEN_WEBUI_MEM_LIMIT"})


class IdentityTests(unittest.TestCase):
    def verify(self, container=None, image=None, port=8310, arch="arm64"):
        return dc.verify_identity("identity", container or fx.container(), image or fx.image(),
                                  ow.expected_identity(ow.PROJECT, port, arch))

    def failed_items(self, check):
        return [entry["item"] for entry in check.details["items"] if not entry["ok"]]

    def test_matching_deployment_passes(self):
        check = self.verify()
        self.assertEqual(check.status, dc.PASS, self.failed_items(check))
        self.assertEqual((check.details["state"], check.details["health"]), ("running", "healthy"))

    def test_secret_value_never_reported(self):
        for check in (self.verify(), self.verify(arch="amd64")):
            self.assertNotIn(fx.SYNTHETIC_SECRET, json.dumps(check.to_dict()))

    def test_mismatches(self):
        def changed(edit, target="container"):
            container, image = fx.container(), fx.image()
            edit(container if target == "container" else image)
            return self.failed_items(self.verify(container, image))

        other = "sha256:" + "9" * 64
        self.assertEqual(changed(lambda c: c["Config"].update(Image=f"{ow.REPOSITORY}:{ow.TAG}")),
                         ["container image reference"])
        self.assertEqual(changed(lambda i: i.update(RepoDigests=[f"{ow.REPOSITORY}@{other}"]), "image"),
                         ["image repository digest"])
        self.assertEqual(changed(lambda i: i.update(Architecture="amd64"), "image"), ["image architecture"])
        self.assertEqual(changed(lambda i: i["Config"]["Labels"].update({"org.opencontainers.image.revision": "0" * 40}),
                                 "image"), ["image source revision"])
        self.assertEqual(changed(lambda c: c["Config"]["Labels"].update({"com.docker.compose.project": "other"})),
                         ["compose project"])
        self.assertEqual(changed(lambda c: c["NetworkSettings"]["Ports"][ow.CONTAINER_PORT][0].update(HostIp="0.0.0.0")),
                         ["published ports (live)"])
        self.assertEqual(changed(lambda c: c["NetworkSettings"]["Ports"][ow.CONTAINER_PORT].append(
            {"HostIp": "::", "HostPort": "8310"})), ["published ports (live)"])
        self.assertEqual(changed(lambda c: c["Mounts"][0].update(Type="bind", Name="")),
                         ["data volume", "no host-folder mounts"])
        self.assertEqual(changed(lambda c: c["Mounts"][0].update(Name="ml1-open-webui_other")), ["data volume"])
        self.assertEqual(changed(lambda c: c["HostConfig"].update(Privileged=True)), ["not privileged"])
        self.assertEqual(changed(lambda c: c["Config"]["Env"].remove("OFFLINE_MODE=true")), ["setting OFFLINE_MODE"])
        self.assertEqual(changed(lambda c: c["Config"].update(
            Env=[e for e in c["Config"]["Env"] if not e.startswith("WEBUI_SECRET_KEY=")])), ["secret WEBUI_SECRET_KEY"])

    def test_wrong_port_and_stopped_container(self):
        self.assertEqual(self.failed_items(self.verify(port=8311)), ["published ports (configured)", "published ports (live)"])
        check = self.verify(fx.container(status="exited"))
        self.assertEqual(check.status, dc.PASS, self.failed_items(check))
        items = [entry["item"] for entry in check.details["items"]]
        self.assertIn("published ports (configured)", items)
        self.assertNotIn("published ports (live)", items)

    def test_unexpected_values_are_masked(self):
        container = fx.container()
        container["Config"]["Image"] = "evil image; $(whoami)"
        observed = self.verify(container).details["items"][0]["observed"]
        self.assertEqual(observed, "<unrecognized>")


class PublishedPortTests(unittest.TestCase):
    """Every host publication must be 127.0.0.1:<port> -> 8080/tcp; internal ports are allowed."""

    def failed(self, container):
        check = dc.verify_identity("identity", container, fx.image(), ow.expected_identity(ow.PROJECT, 8310, "arm64"))
        return [entry["item"] for entry in check.details["items"] if not entry["ok"]]

    def both(self, container, port, bindings):
        container["HostConfig"]["PortBindings"][port] = copy.deepcopy(bindings)
        container["NetworkSettings"]["Ports"][port] = copy.deepcopy(bindings)
        return container

    def test_extra_ports_are_rejected_running(self):
        public = self.both(fx.container(), "9000/tcp", [{"HostIp": "0.0.0.0", "HostPort": "9000"}])
        self.assertEqual(self.failed(public), ["published ports (configured)", "published ports (live)"])
        loopback = self.both(fx.container(), "9000/tcp", [{"HostIp": "127.0.0.1", "HostPort": "8399"}])
        self.assertEqual(self.failed(loopback), ["published ports (configured)", "published ports (live)"])
        udp = self.both(fx.container(), "8080/udp", [{"HostIp": "127.0.0.1", "HostPort": "8310"}])
        self.assertEqual(self.failed(udp), ["published ports (configured)", "published ports (live)"])

    def test_extra_address_on_the_expected_port_is_rejected(self):
        container = fx.container()
        for source in (container["HostConfig"]["PortBindings"], container["NetworkSettings"]["Ports"]):
            source[ow.CONTAINER_PORT].append({"HostIp": "::1", "HostPort": "8310"})
        self.assertEqual(self.failed(container), ["published ports (configured)", "published ports (live)"])

    def test_internal_ports_without_publication_are_allowed(self):
        container = fx.container()
        container["Config"]["ExposedPorts"]["9000/tcp"] = {}
        container["NetworkSettings"]["Ports"]["9000/tcp"] = None
        container["HostConfig"]["PortBindings"]["9001/tcp"] = []
        self.assertEqual(self.failed(container), [])

    def test_stopped_container_configuration_is_checked(self):
        self.assertEqual(self.failed(fx.container(status="exited")), [])
        stopped = fx.container(status="exited")
        stopped["HostConfig"]["PortBindings"]["9000/tcp"] = [{"HostIp": "", "HostPort": "9000"}]
        self.assertEqual(self.failed(stopped), ["published ports (configured)"])
        stale = fx.container(status="exited")
        stale["NetworkSettings"]["Ports"] = {"9000/tcp": [{"HostIp": "0.0.0.0", "HostPort": "9000"}]}
        self.assertEqual(self.failed(stale), ["published ports (live)"])

    def test_live_bindings_must_match_while_running(self):
        extra_live = fx.container()
        extra_live["NetworkSettings"]["Ports"]["9000/tcp"] = [{"HostIp": "0.0.0.0", "HostPort": "32768"}]
        self.assertEqual(self.failed(extra_live), ["published ports (live)"])
        missing_live = fx.container()
        missing_live["NetworkSettings"]["Ports"] = {}
        self.assertEqual(self.failed(missing_live), ["published ports (live)"])

    def test_publish_all_host_network_and_malformed_maps(self):
        publish_all = fx.container()
        publish_all["HostConfig"]["PublishAllPorts"] = True
        self.assertEqual(self.failed(publish_all), ["publish-all off"])
        for mode in ("host", "container:" + "e" * 64):
            shared = fx.container()
            shared["HostConfig"]["NetworkMode"] = mode
            self.assertEqual(self.failed(shared), ["own network namespace"], mode)
        malformed = fx.container()
        malformed["HostConfig"]["PortBindings"] = [["8080/tcp", "8310"]]
        self.assertEqual(self.failed(malformed), ["published ports (configured)"])
        odd = fx.container()
        odd["NetworkSettings"]["Ports"][ow.CONTAINER_PORT] = "127.0.0.1:8310"
        self.assertEqual(self.failed(odd), ["published ports (live)"])

    def test_missing_or_malformed_publish_all_and_state_fail_closed(self):
        for bad_value in (None, "false", 0):
            container = fx.container()
            if bad_value is None:
                del container["HostConfig"]["PublishAllPorts"]
            else:
                container["HostConfig"]["PublishAllPorts"] = bad_value
            self.assertEqual(self.failed(container), ["publish-all off"], bad_value)
        for bad_state in (None, {}, {"Status": "exited"}, {"Status": "running", "Running": "true"}, "running"):
            container = fx.container(status="exited")
            if bad_state is None:
                del container["State"]
            else:
                container["State"] = bad_state
            container["NetworkSettings"]["Ports"] = {}
            self.assertEqual(self.failed(container), ["container state known", "published ports (live)"], bad_state)


def run_main(argv, deps):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = ow.main(argv, deps)
    return code, out.getvalue(), err.getvalue()


PS_APP = ("docker", "ps", "--all", "--no-trunc", "--filter", f"label=com.docker.compose.project={ow.PROJECT}")
PS_USERS = ("docker", "ps", "--all", "--no-trunc", "--filter", f"volume={ow.volume_name(ow.PROJECT)}")
INSPECT_CONTAINER = ("docker", "inspect", "--type", "container")


def inspected(*objects):
    return fx.ok(json.dumps(list(objects)))


def docker_table(**overrides):
    cid = fx.SYNTHETIC_CONTAINER_ID
    table = {
        "ps": (PS_APP, fx.ok(cid + "\n")),
        "users": (PS_USERS, fx.ok(cid + "\n")),
        "container": (INSPECT_CONTAINER, inspected(fx.container())),
        "image": (("docker", "inspect", "--type", "image"), fx.ok(json.dumps([fx.image()]))),
        "volume": (("docker", "inspect", "--type", "volume"), fx.ok(json.dumps([fx.volume()]))),
        "run": (("docker", "run"), fx.ok(json.dumps(fx.inventory()))),
        "server_version": (("docker", "version", "--format", "{{.Server.Version}}"), fx.ok("29.3.1\n")),
        "version": (("docker", "version"), fx.ok("29.3.1 29.3.1\n")),
        "image_inspect": (("docker", "image", "inspect"), fx.ok("sha256:" + "1" * 64 + "\n")),
        "volume_inspect": (("docker", "volume", "inspect"), fx.failed("Error response from daemon: get x: no such volume")),
        "git": (("git",), fx.ok("a" * 40 + "\n")),
    }
    table.update(overrides)
    return fx.FakeRunner(list(table.values()))


def state_table(app_states=("exited", "exited"), others=(), **overrides):
    """Fake Docker for the two app-state observations around the probe (before, after).

    app_states: the app container's state at each observation, as a status name or a container
    object; None when no app container exists. others: other containers mounting the volume.
    """
    cid = fx.SYNTHETIC_CONTAINER_ID
    table = {}
    if app_states is None:
        table["ps"] = (PS_APP, fx.ok(""))
        ids = [other["Id"] for other in others]
    else:
        table["ps"] = (PS_APP, fx.ok(cid + "\n"))
        ids = [cid] + [other["Id"] for other in others]
        apps = [fx.container(status=s) if isinstance(s, str) else s for s in app_states]
        if others:
            table["app_inspect"] = ((*INSPECT_CONTAINER, cid), [inspected(app) for app in apps])
            table["users_inspect"] = ((*INSPECT_CONTAINER, *ids), [inspected(app, *others) for app in apps])
        else:  # the app container is the only user: inspected twice per observation
            table["app_inspect"] = ((*INSPECT_CONTAINER, cid), [inspected(app) for app in apps for _ in (1, 2)])
    if app_states is None and others:
        table["users_inspect"] = ((*INSPECT_CONTAINER, *ids), inspected(*others))
    table["users"] = (PS_USERS, fx.ok("".join(item + "\n" for item in ids)))
    table.update(overrides)
    return docker_table(**table)


class CommandTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="ml1-owui-check-")
        self.addCleanup(holder.cleanup)
        self.tmp = Path(holder.name)
        self.env_file = self.tmp / ".env"
        self.env_file.write_text(f"WEBUI_SECRET_KEY={fx.SYNTHETIC_SECRET}\nML1_OPEN_WEBUI_PORT=8310\n")

    def deps(self, runner=None, routes=None, free=True, free_gib=40.0):
        return ow.Deps(
            run=runner or docker_table(),
            opener=fx.FakeOpener(routes if routes is not None else fx.healthy_routes()),
            port_probe=lambda port: free,
            disk_usage=lambda path: SimpleNamespace(free=free_gib * dc.GIB),
            machine=lambda: "arm64",
        )

    def main(self, *argv, **deps):
        return run_main([*argv, "--json"], self.deps(**deps))

    # health and version
    def test_health_all_pass(self):
        code, out, _ = self.main("health", "--env-file", str(self.env_file))
        self.assertEqual(code, 0)
        self.assertEqual([c["status"] for c in json.loads(out)["checks"]], ["pass"] * 3)

    def test_health_unavailable_and_failing(self):
        routes = {url: urllib.error.URLError(ConnectionRefusedError()) for url in fx.healthy_routes()}
        self.assertEqual(self.main("health", "--env-file", str(self.env_file), routes=routes)[0], dc.EXIT_UNAVAILABLE)
        routes = fx.healthy_routes()
        routes["http://127.0.0.1:8310/ready"] = (503, b'{"detail": "Startup not complete"}')
        self.assertEqual(self.main("health", "--env-file", str(self.env_file), routes=routes)[0], dc.EXIT_FAIL)
        routes = fx.healthy_routes()
        routes["http://127.0.0.1:8310/health/db"] = (200, b"not json")
        self.assertEqual(self.main("health", "--env-file", str(self.env_file), routes=routes)[0], dc.EXIT_FAIL)

    def test_port_comes_from_argument_then_env_file(self):
        routes = fx.healthy_routes(port=8311)
        self.assertEqual(self.main("health", "--port", "8311", "--env-file", str(self.env_file), routes=routes)[0], 0)
        self.env_file.write_text(f"WEBUI_SECRET_KEY={fx.SYNTHETIC_SECRET}\nML1_OPEN_WEBUI_PORT=8311\n")
        self.assertEqual(self.main("health", "--env-file", str(self.env_file), routes=routes)[0], 0)

    def test_invalid_port_fails_before_any_request(self):
        opener_routes: dict = {}
        code, out, _ = self.main("health", "--port", "abc", "--env-file", str(self.env_file), routes=opener_routes)
        self.assertEqual(code, dc.EXIT_FAIL)
        self.assertEqual(json.loads(out)["checks"][0]["code"], "port_not_a_number")

    def test_version(self):
        self.assertEqual(self.main("version", "--env-file", str(self.env_file))[0], 0)
        code, out, _ = self.main("version", "--env-file", str(self.env_file), routes=fx.healthy_routes(version="0.12.0"))
        self.assertEqual((code, json.loads(out)["checks"][0]["code"]), (dc.EXIT_FAIL, "version_mismatch"))

    # identity
    def test_identity_pass(self):
        code, out, _ = self.main("identity", "--env-file", str(self.env_file))
        self.assertEqual(code, 0, out)
        self.assertNotIn(fx.SYNTHETIC_SECRET, out)

    def test_identity_not_deployed_docker_off_and_mismatch(self):
        code, _, _ = self.main("identity", "--env-file", str(self.env_file), runner=docker_table(ps=(("docker", "ps"), fx.ok(""))))
        self.assertEqual(code, dc.EXIT_UNAVAILABLE)
        code, _, _ = self.main("identity", "--env-file", str(self.env_file), runner=docker_table(ps=(("docker", "ps"), fx.DAEMON_OFF)))
        self.assertEqual(code, dc.EXIT_UNAVAILABLE)
        wrong = fx.image()
        wrong["RepoDigests"] = [f"{ow.REPOSITORY}@sha256:" + "9" * 64]
        runner = docker_table(image=(("docker", "inspect", "--type", "image"), fx.ok(json.dumps([wrong]))))
        code, out, _ = self.main("identity", "--env-file", str(self.env_file), runner=runner)
        self.assertEqual(code, dc.EXIT_FAIL)
        self.assertIn("image repository digest", out)

    def test_identity_uses_expected_architecture(self):
        code, _, _ = self.main("identity", "--arch", "amd64", "--env-file", str(self.env_file))
        self.assertEqual(code, dc.EXIT_FAIL)

    def test_bad_project_name_is_usage_error(self):
        self.assertEqual(self.main("identity", "--project", "a b;c", "--env-file", str(self.env_file))[0], dc.EXIT_USAGE)

    # inventory
    def test_inventory_runs_read_only_helper(self):
        runner = docker_table()
        code, out, _ = self.main("inventory", runner=runner)
        self.assertEqual(code, 0, out)
        report = json.loads(out)
        self.assertEqual(report["overall"], "warn")  # the app runs: a live snapshot
        self.assertEqual((report["observation"]["completeness"], report["observation"]["snapshot"]), ("complete", "live"))
        self.assertFalse(report["observation"]["absence_claims"]["supported"])
        store_codes = [c["code"] for c in report["checks"] if c["name"].startswith("store ") and c["name"] != "store probe"]
        self.assertEqual(store_codes, ["present"] * 4)
        helper = [call for call in runner.calls if call[0][:2] == ["docker", "run"]]
        self.assertEqual(len(helper), 1)
        argv, stdin = helper[0]
        self.assertIn("never", argv)
        self.assertIn("none", argv)
        self.assertIn(ow.IMAGE_REF, argv)
        self.assertEqual(stdin, ow.PROBE_SCRIPT.read_text(encoding="utf-8"))

    def test_inventory_missing_volume_and_store(self):
        missing = docker_table(volume=(("docker", "inspect", "--type", "volume"), fx.failed("Error: No such volume: x")))
        self.assertEqual(self.main("inventory", runner=missing)[0], dc.EXIT_UNAVAILABLE)
        top = [entry for entry in fx.inventory()["top_level"] if entry["name"] != "vector_db"]
        output = fx.inventory(top_level=top)
        code, out, _ = self.main("inventory", runner=docker_table(run=(("docker", "run"), fx.ok(json.dumps(output)))))
        self.assertEqual(code, 0)
        self.assertIn("expected_store_missing", out)

    def test_inventory_bad_output_and_missing_image(self):
        code, _, _ = self.main("inventory", runner=docker_table(run=(("docker", "run"), fx.ok("not json"))))
        self.assertEqual(code, dc.EXIT_FAIL)
        code, _, _ = self.main("inventory", runner=docker_table(run=(("docker", "run"), fx.failed("docker: Error response from daemon: No such image: x"))))
        self.assertEqual(code, dc.EXIT_UNAVAILABLE)
        foreign = fx.volume(project="someone-else")
        foreign["Name"] = "ml1-open-webui_data"
        code, _, _ = self.main("inventory", runner=docker_table(volume=(("docker", "inspect", "--type", "volume"), fx.ok(json.dumps([foreign])))))
        self.assertEqual(code, dc.EXIT_FAIL)

    # preflight
    def preflight(self, **deps):
        return self.main("preflight", "--env-file", str(self.env_file), "--disk-path", str(self.tmp), **deps)

    def codes(self, out):
        return {check["name"]: check["code"] for check in json.loads(out)["checks"]}

    def test_preflight_ready(self):
        code, out, _ = self.preflight()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.codes(out)["image"], "image_present")
        self.assertEqual(self.codes(out)["volume"], "fresh")
        self.assertNotIn(fx.SYNTHETIC_SECRET, out)

    def test_preflight_failures(self):
        self.env_file.write_text("WEBUI_SECRET_KEY=short\n")
        code, out, _ = self.preflight()
        self.assertEqual((code, self.codes(out)["secret"]), (dc.EXIT_FAIL, "secret_too_short"))
        self.env_file.write_text(f"WEBUI_SECRET_KEY={fx.SYNTHETIC_SECRET}\nML1_OPEN_WEBUI_PORT=80\n")
        code, out, _ = self.preflight()
        self.assertEqual((code, self.codes(out)["host port"]), (dc.EXIT_FAIL, "port_out_of_range"))
        self.env_file.write_text(f"WEBUI_SECRET_KEY={fx.SYNTHETIC_SECRET}\n")
        code, out, _ = self.preflight(free=False)
        self.assertEqual((code, self.codes(out)["port free"]), (dc.EXIT_FAIL, "port_in_use"))
        code, out, _ = self.preflight(free_gib=2.8)
        self.assertEqual((code, self.codes(out)["disk"]), (dc.EXIT_FAIL, "insufficient_disk"))
        self.env_file.unlink()
        code, out, _ = self.preflight()
        self.assertEqual((code, self.codes(out)["env file"], self.codes(out)["secret"]),
                         (dc.EXIT_FAIL, "env_missing", "secret_missing"))

    def test_preflight_warnings_and_docker_off(self):
        code, out, _ = self.preflight(free_gib=12.0, runner=docker_table(
            image_inspect=(("docker", "image", "inspect"), fx.failed("Error response from daemon: No such image: x")),
            volume_inspect=(("docker", "volume", "inspect"), fx.ok("ml1-open-webui_data\n"))))
        self.assertEqual(code, 0)
        codes = self.codes(out)
        self.assertEqual((codes["disk"], codes["image"], codes["volume"]), ("below_recommended", "image_missing", "volume_exists"))
        code, out, _ = self.preflight(runner=docker_table(
            server_version=(("docker", "version", "--format", "{{.Server.Version}}"), fx.DAEMON_OFF)))
        self.assertEqual((code, self.codes(out)["docker"]), (dc.EXIT_UNAVAILABLE, "daemon_not_running"))

    # evidence
    def test_evidence_writes_sanitized_files(self):
        out_dir = self.tmp / "evidence-run"
        code, out, _ = self.main("evidence", "--out", str(out_dir), "--env-file", str(self.env_file))
        self.assertEqual(code, 0, out)
        names = sorted(path.name for path in out_dir.iterdir())
        self.assertEqual(names, ["MANIFEST.sha256", "health.json", "identity.json", "inventory.json", "summary.json", "version.json"])
        for line in (out_dir / "MANIFEST.sha256").read_text().splitlines():
            digest, name = line.split("  ")
            self.assertEqual(hashlib.sha256((out_dir / name).read_bytes()).hexdigest(), digest)
        everything = "".join(path.read_text() for path in out_dir.iterdir())
        self.assertNotIn(fx.SYNTHETIC_SECRET, everything)
        self.assertNotIn("/Users/someone", everything)
        summary = json.loads((out_dir / "summary.json").read_text())
        self.assertEqual(summary["candidate"]["image"], ow.IMAGE_REF)
        self.assertTrue(summary["candidate"]["status"].startswith("candidate"))
        self.assertEqual(summary["overall"], "warn")  # the app runs, so the inventory is a live snapshot
        self.assertEqual(summary["inventory_observation"]["snapshot"], "live")
        inventory = json.loads((out_dir / "inventory.json").read_text())
        self.assertEqual(sorted(inventory), ["checks", "completeness", "inventory", "observation", "snapshot"])

    def test_evidence_with_stopped_app_supports_absence_claims(self):
        out_dir = self.tmp / "quiesced"
        routes = {url: urllib.error.URLError(ConnectionRefusedError()) for url in fx.healthy_routes()}
        code, _, _ = self.main("evidence", "--out", str(out_dir), "--env-file", str(self.env_file),
                               runner=state_table(), routes=routes)
        self.assertEqual(code, dc.EXIT_UNAVAILABLE)  # health and version cannot answer while stopped
        summary = json.loads((out_dir / "summary.json").read_text())
        self.assertEqual(summary["inventory_observation"]["absence_claims"]["supported"], True)
        identity = json.loads((out_dir / "identity.json").read_text())
        self.assertEqual(dc.overall_status(dc.Check(**c) for c in identity["checks"]), dc.PASS)

    def test_evidence_refusals_write_nothing(self):
        busy = self.tmp / "busy"
        busy.mkdir()
        (busy / "keep.txt").write_text("earlier evidence")
        self.assertEqual(self.main("evidence", "--out", str(busy), "--env-file", str(self.env_file))[0], dc.EXIT_USAGE)
        self.assertEqual(sorted(p.name for p in busy.iterdir()), ["keep.txt"])
        inside = ow.HERE / "ml1-evidence-test-should-not-exist"
        self.assertEqual(self.main("evidence", "--out", str(inside), "--env-file", str(self.env_file))[0], dc.EXIT_USAGE)
        self.assertFalse(inside.exists())
        unknown_root = self.tmp / "unknown-root-out"
        with mock.patch.object(dc, "find_repo_root", return_value=None):
            code, _, err = self.main("evidence", "--out", str(unknown_root), "--env-file", str(self.env_file))
        self.assertEqual(code, dc.EXIT_USAGE)
        self.assertIn("repository root", err)
        self.assertFalse(unknown_root.exists())

    def test_evidence_guard_stops_a_leaking_document(self):
        leaking = fx.inventory(sqlite=[{"path": "webui.db", "side_files": [], "open_mode": "ro",
                                        "tables": {fx.SYNTHETIC_SECRET: 1}}])
        out_dir = self.tmp / "leak"
        code, _, err = self.main("evidence", "--out", str(out_dir), "--env-file", str(self.env_file),
                                 runner=docker_table(run=(("docker", "run"), fx.ok(json.dumps(leaking)))))
        self.assertEqual(code, dc.EXIT_FAIL)
        self.assertFalse(out_dir.exists())
        self.assertNotIn(fx.SYNTHETIC_SECRET, err)

    def test_evidence_records_unavailable_app(self):
        routes = {url: urllib.error.URLError(ConnectionRefusedError()) for url in fx.healthy_routes()}
        out_dir = self.tmp / "down"
        code, _, _ = self.main("evidence", "--out", str(out_dir), "--env-file", str(self.env_file), routes=routes)
        self.assertEqual(code, dc.EXIT_UNAVAILABLE)
        self.assertEqual(json.loads((out_dir / "summary.json").read_text())["overall"], "unavailable")

    def test_text_output(self):
        code, out, _ = run_main(["health", "--env-file", str(self.env_file)], self.deps())
        self.assertEqual(code, 0)
        self.assertIn("Overall: pass", out)


class ContainerActivityTests(unittest.TestCase):
    def test_classification(self):
        for name, expected in (("running", "live"), ("paused", "live"), ("restarting", "live"),
                               ("exited", "stopped"), ("created", "stopped"),
                               ("removing", "transitional"), ("dead", "transitional")):
            self.assertEqual(dc.container_activity(fx.state(name)), expected, name)

    def test_unknown_is_never_stopped(self):
        contradictory = {**fx.state("exited"), "Running": True}
        missing_flags = {"Status": "exited"}
        odd_flag = {**fx.state("exited"), "Paused": "no"}
        for state in (None, {}, {"Status": "weird"}, contradictory, missing_flags, odd_flag, ["exited"]):
            self.assertEqual(dc.container_activity(state), "unknown", state)


class SnapshotTests(unittest.TestCase):
    def inventory(self, runner):
        checks, record = ow.run_inventory(ow.PROJECT, ow.Deps(run=runner))
        snapshot = [check for check in checks if check.name == "snapshot"]
        return checks, record, snapshot[0] if snapshot else None

    def assert_snapshot(self, runner, state, reason, status, exit_status=None):
        checks, record, snapshot = self.inventory(runner)
        self.assertEqual((snapshot.details["state"], snapshot.details["reason"], snapshot.status),
                         (state, reason, status), [c.to_dict() for c in checks])
        self.assertEqual(record["observation"]["snapshot"], state)
        self.assertEqual(record["observation"]["absence_claims"]["supported"], state == "quiesced")
        self.assertIsNotNone(record["inventory"])  # the read-only probe still ran
        if exit_status is not None:
            self.assertEqual(dc.exit_code(checks), exit_status)
        return checks, record

    def test_live_states(self):
        for status in ("running", "paused", "restarting"):
            self.assert_snapshot(state_table((status, status)), "live", "writer_active", dc.WARN, dc.EXIT_OK)

    def test_confirmed_stopped_or_absent_is_quiesced(self):
        for status in ("exited", "created"):
            self.assert_snapshot(state_table((status, status)), "quiesced", "no_active_writer", dc.PASS, dc.EXIT_OK)
        _, record = self.assert_snapshot(state_table(None), "quiesced", "no_active_writer", dc.PASS, dc.EXIT_OK)
        self.assertEqual(record["snapshot"]["before_probe"], {"app_container": "absent", "volume_users": []})
        self.assertIn("Docker Desktop VM", record["snapshot"]["limits"])

    def test_transitional_and_unrecognized_states_are_unknown(self):
        for status in ("removing", "dead"):
            self.assert_snapshot(state_table((status, status)), "unknown", "transitional_state", dc.UNAVAILABLE,
                                 dc.EXIT_UNAVAILABLE)
        for state in ({"Status": "weird", "Running": False, "Paused": False, "Restarting": False},
                      {**fx.state("exited"), "Running": True}, {"Status": "exited"}):
            app = fx.container(status="exited")
            app["State"] = state
            self.assert_snapshot(state_table((app, app)), "unknown", "unrecognized_state", dc.UNAVAILABLE)

    def test_discovery_errors_are_passed_on(self):
        cases = {
            "ambiguous": (state_table(ps=(PS_APP, fx.ok(fx.SYNTHETIC_CONTAINER_ID + "\n" + "b" * 64 + "\n"))),
                          "ambiguous_container", dc.FAIL),
            "unrecognized": (state_table(ps=(PS_APP, fx.failed("weird failure"))), "docker_unrecognized", dc.FAIL),
            "garbled": (state_table(ps=(PS_APP, fx.ok("WARNING: not an id"))), "unparseable_output", dc.FAIL),
            "inspect gone": (state_table(app_inspect=((*INSPECT_CONTAINER, fx.SYNTHETIC_CONTAINER_ID),
                                                      fx.failed("Error: No such container: x"))),
                             "not_found", dc.UNAVAILABLE),
            "users error": (state_table(users=(PS_USERS, fx.failed("weird failure"))), "docker_unrecognized", dc.FAIL),
        }
        for label, (runner, code, status) in cases.items():
            checks, record, snapshot = self.inventory(runner)
            problems = [c for c in checks if c.name.endswith("(before probe)")]
            self.assertEqual([(c.code, c.status) for c in problems][:1], [(code, status)], label)
            self.assertEqual((snapshot.details["state"], snapshot.details["reason"]), ("unknown", "state_not_observed"), label)
            self.assertEqual(dc.exit_code(checks), dc.EXIT_FAIL if status == dc.FAIL else dc.EXIT_UNAVAILABLE, label)
            self.assertFalse(record["observation"]["absence_claims"]["supported"], label)

    def test_malformed_users_inspect_is_unknown(self):
        runner = state_table(others=(fx.other_container("exited"),),
                             users_inspect=((*INSPECT_CONTAINER, fx.SYNTHETIC_CONTAINER_ID, fx.OTHER_CONTAINER_ID),
                                            inspected(fx.container(status="exited"))))
        self.assert_snapshot(runner, "unknown", "state_not_observed", dc.UNAVAILABLE, dc.EXIT_FAIL)

    def test_other_writers_and_readers(self):
        self.assert_snapshot(state_table(others=(fx.other_container("running"),)), "live", "writer_active", dc.WARN)
        self.assert_snapshot(state_table(None, others=(fx.other_container("paused"),)), "live", "writer_active", dc.WARN)
        _, record = self.assert_snapshot(state_table(others=(fx.other_container("running", writable=False),)),
                                         "quiesced", "no_active_writer", dc.PASS)
        reader = record["snapshot"]["before_probe"]["volume_users"][1]
        self.assertEqual((reader["compose_project"], reader["activity"], reader["writable"]), ("someone-else", "live", False))
        self.assert_snapshot(state_table(others=(fx.other_container("removing"),)), "unknown", "transitional_state",
                             dc.UNAVAILABLE)
        undescribed = fx.other_container("running")
        undescribed["Mounts"] = []
        self.assert_snapshot(state_table(others=(undescribed,)), "live", "writer_active", dc.WARN)

    def test_state_change_during_probe(self):
        before = fx.container(status="exited")
        after = fx.container(status="exited")
        after["State"] = {**after["State"], "StartedAt": "2026-12-24T01:00:00Z", "FinishedAt": "2026-12-24T01:00:05Z"}
        self.assert_snapshot(state_table((before, after)), "unknown", "changed_during_probe", dc.UNAVAILABLE)
        self.assert_snapshot(state_table(("exited", "running")), "live", "writer_active", dc.WARN)
        self.assert_snapshot(state_table(("running", "exited")), "live", "writer_active", dc.WARN)
        runner = state_table(None, users=(PS_USERS, [fx.ok(""), fx.ok(fx.OTHER_CONTAINER_ID + "\n")]),
                             users_inspect=((*INSPECT_CONTAINER, fx.OTHER_CONTAINER_ID),
                                            inspected(fx.other_container("exited"))))
        self.assert_snapshot(runner, "unknown", "changed_during_probe", dc.UNAVAILABLE)

    def test_unknown_app_is_not_quiesced_even_without_users(self):
        runner = state_table(app_inspect=((*INSPECT_CONTAINER, fx.SYNTHETIC_CONTAINER_ID), fx.failed("weird failure")),
                             users=(PS_USERS, fx.ok("")))
        self.assert_snapshot(runner, "unknown", "state_not_observed", dc.UNAVAILABLE, dc.EXIT_FAIL)


class InventoryCompletenessTests(unittest.TestCase):
    def run_with(self, output, app_states=("exited", "exited")):
        runner = state_table(app_states, run=(("docker", "run"), fx.ok(json.dumps(output))))
        checks, record = ow.run_inventory(ow.PROJECT, ow.Deps(run=runner))
        return checks, record, {c.name: c for c in checks}

    def test_complete_quiesced_inventory_passes(self):
        checks, record, named = self.run_with(fx.inventory())
        self.assertEqual(named["inventory completeness"].status, dc.PASS)
        self.assertEqual(dc.exit_code(checks), dc.EXIT_OK)
        self.assertEqual(record["observation"]["absence_claims"]["supported"], True)
        self.assertEqual(record["observation"]["absence_claims"]["not_itemized_areas"], ["cache"])

    def test_partial_inventory_keeps_observations_and_exits_4(self):
        output = fx.inventory(unreadable=[{"path": "vector_db/seg-1", "error": "PermissionError"}],
                              sqlite=[{"path": "webui.db", "journal": "wal", "side_files": ["-wal"],
                                       "open_mode": "immutable", "tables": {"chat": 1, "file": {"error": "DatabaseError"}}},
                                      {"path": "vector_db/chroma.sqlite3", "journal": "wal", "side_files": [],
                                       "open_mode": None, "error": "DatabaseError"}])
        checks, record, named = self.run_with(output)
        check = named["inventory completeness"]
        self.assertEqual((check.status, check.code), (dc.PARTIAL, "partial"))
        self.assertEqual(check.details["issue_counts"], {"sqlite_open_failed": 1, "sqlite_table_failed": 1,
                                                         "unreadable": 1, "wal_not_read": 1})
        self.assertEqual(dc.exit_code(checks), dc.EXIT_PARTIAL)
        self.assertEqual(record["observation"]["completeness"], "partial")
        self.assertEqual(record["observation"]["absence_claims"]["reasons"], ["inventory partial"])
        self.assertEqual(record["inventory"]["sqlite"][0]["tables"]["chat"], 1)  # what was read is kept
        issue_paths = {issue.get("path") for issue in record["completeness"]["issues"]}
        self.assertEqual(issue_paths, {"vector_db/seg-1", "webui.db", "vector_db/chroma.sqlite3"})

    def test_missing_and_malformed_fields_are_partial(self):
        missing = fx.inventory()
        del missing["files_truncated"]
        missing["completeness"] = {"status": "partial"}
        for output, kind in ((fx.inventory(totals={"files": "many", "bytes": 1}), "field_malformed"),
                             (missing, "field_missing"),
                             (fx.inventory(sqlite=[{"path": "webui.db", "side_files": [], "open_mode": "ro"}]),
                              "field_malformed")):
            checks, record, named = self.run_with(output)
            self.assertEqual(named["inventory completeness"].status, dc.PARTIAL, kind)
            self.assertIn(kind, record["completeness"]["issue_counts"])

    def test_untrusted_self_report_and_unusable_output(self):
        lying = fx.inventory(unreadable=[{"path": "uploads/sha256:0123456789abcdef", "error": "PermissionError"}])
        lying["completeness"] = {"status": "complete"}
        _, record, named = self.run_with(lying)
        self.assertEqual(named["inventory completeness"].status, dc.PARTIAL)
        self.assertIn("self_report_mismatch", record["completeness"]["issue_counts"])
        many = fx.inventory(unreadable=[{"path": f"f{i}", "error": "PermissionError"} for i in range(sp.ISSUE_LIST_LIMIT)])
        many["completeness"] = {"status": "complete"}
        checks, record, named = self.run_with(many)
        self.assertEqual(dc.exit_code(checks), dc.EXIT_PARTIAL)
        self.assertEqual(len(record["completeness"]["issues"]), sp.ISSUE_LIST_LIMIT)
        self.assertTrue(record["completeness"]["issues_truncated"])
        self.assertEqual(record["completeness"]["issue_counts"], {"self_report_mismatch": 1, "unreadable": sp.ISSUE_LIST_LIMIT})
        old = fx.inventory(schema=1)
        checks, record, named = self.run_with(old)
        self.assertEqual((named["inventory completeness"].status, named["inventory completeness"].code),
                         (dc.FAIL, "inventory_unusable"))
        self.assertFalse(any(name.startswith("store ") and name != "store probe" for name in named))
        self.assertEqual(record["observation"]["completeness"], "unavailable")

    def test_no_inventory_is_unavailable(self):
        runner = state_table(run=(("docker", "run"), fx.failed("docker: Error response from daemon: No such image: x")))
        checks, record = ow.run_inventory(ow.PROJECT, ow.Deps(run=runner))
        named = {c.name: c for c in checks}
        self.assertEqual((named["inventory completeness"].status, named["inventory completeness"].code),
                         (dc.UNAVAILABLE, "no_inventory"))
        self.assertEqual(record["observation"], {**record["observation"], "completeness": "unavailable", "snapshot": "unknown"})
        self.assertEqual(record["snapshot"]["reason"], "no_inventory")
        self.assertIsNone(record["inventory"])

    def test_unlisted_root_means_not_observed_not_missing(self):
        output = fx.inventory(top_level=[], unreadable=[{"path": ".", "error": "PermissionError"}])
        checks, _, named = self.run_with(output)
        self.assertEqual({named[f"store {n}"].code for n in ow.EXPECTED_STORES}, {"not_observed"})
        self.assertEqual(dc.exit_code(checks), dc.EXIT_PARTIAL)

    def test_exit_precedence(self):
        partial = fx.inventory(files_truncated=True)
        checks, _, _ = self.run_with(partial, ("running", "running"))
        self.assertEqual(dc.exit_code(checks), dc.EXIT_PARTIAL)  # partial outranks a live-snapshot warning
        checks, _, _ = self.run_with(partial, ("removing", "removing"))
        self.assertEqual(dc.exit_code(checks), dc.EXIT_UNAVAILABLE)  # unknown state outranks partial

    def test_probe_counts_are_filtered(self):
        output = fx.inventory()
        output["totals"] = {"files": "ML1_TEST_TOKEN_DO_NOT_LOG", "bytes": True}
        _, _, named = self.run_with(output)
        self.assertEqual(named["store probe"].details, {"files": None, "bytes": None})

    def test_text_output_states_the_observation(self):
        runner = state_table()
        code, out, _ = run_main(["inventory"], ow.Deps(run=runner))
        self.assertEqual(code, dc.EXIT_OK, out)
        self.assertIn("Inventory: complete; snapshot: quiesced; supports absence claims: yes", out)


if __name__ == "__main__":
    unittest.main()
