"""Offline tests for deploycheck.py: HTTP answers, settings, Docker errors, sanitizing, evidence.

No network, Docker or app is used: HTTP goes through fake openers, commands through fake runners.
Run from the repository root: python -m unittest discover -s ml/apps-audit/deployments -v
"""
from __future__ import annotations

import hashlib
import json
import socket
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import deploycheck as dc
import synthetic_fixtures as fx

URL = "http://127.0.0.1:8310/health"


def answer(routes):
    return dc.get_json(URL, 1.0, fx.FakeOpener(routes))


class GetJsonTests(unittest.TestCase):
    def test_valid_json(self):
        result = answer({URL: (200, b'{"status": true}')})
        self.assertEqual((result.status, result.body, result.error), (200, {"status": True}, None))

    def test_connection_refused_is_unreachable(self):
        result = answer({URL: urllib.error.URLError(ConnectionRefusedError(61, "refused"))})
        self.assertEqual(result.error, "unreachable")

    def test_timeout(self):
        self.assertEqual(answer({URL: urllib.error.URLError(socket.timeout("timed out"))}).error, "timeout")
        self.assertEqual(answer({URL: TimeoutError()}).error, "timeout")

    def test_reset_connection_is_unreachable(self):
        self.assertEqual(answer({URL: ConnectionResetError()}).error, "unreachable")

    def test_http_error_keeps_status(self):
        result = answer({URL: (503, b'{"detail": "Startup not complete"}')})
        self.assertEqual((result.status, result.error), (503, "http_error"))

    def test_not_json(self):
        self.assertEqual(answer({URL: (200, b"<html>hi</html>")}).error, "not_json")

    def test_non_finite_number_rejected(self):
        self.assertEqual(answer({URL: (200, b'{"status": NaN}')}).error, "not_json")

    def test_too_large(self):
        body = b'{"status": true, "pad": "' + b"x" * dc.MAX_BODY_BYTES + b'"}'
        self.assertEqual(answer({URL: (200, body)}).error, "too_large")

    def test_only_loopback_http_is_contacted(self):
        opener = fx.FakeOpener({})
        for url in ("http://example.com/health", "https://127.0.0.1:8310/health",
                    "http://user:pw@127.0.0.1:8310/health", "http://10.0.0.5:8310/health"):
            self.assertEqual(dc.get_json(url, 1.0, opener).error, "bad_url", url)
        self.assertEqual(opener.calls, [])
        self.assertTrue(dc.is_loopback_url("http://[::1]:8310/health"))
        self.assertTrue(dc.is_loopback_url("http://localhost:8310/health"))

    def test_default_opener_ignores_proxies_and_redirects(self):
        proxy = {"http_proxy": "http://proxy.invalid:3128", "HTTP_PROXY": "http://proxy.invalid:3128"}
        with mock.patch.dict("os.environ", proxy):
            opener = dc._default_opener()
        self.assertFalse([h for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler) and h.proxies])
        redirects = [h for h in opener.handlers if isinstance(h, urllib.request.HTTPRedirectHandler)]
        self.assertEqual([type(h) for h in redirects], [dc._NoRedirect])
        handler = dc._NoRedirect()
        self.assertIsNone(handler.redirect_request(None, None, 302, "Found", {}, "http://example.com/"))


class StatusAndVersionTests(unittest.TestCase):
    def check(self, routes):
        return dc.check_status_true("health", "/health", answer(routes))

    def test_status_true_passes(self):
        self.assertEqual(self.check({URL: (200, b'{"status": true}')}).status, dc.PASS)

    def test_wrong_bodies_fail(self):
        for body in (b'{"status": "true"}', b'{"status": false}', b'{}', b'[true]', b'true', b'{"status": 1}'):
            check = self.check({URL: (200, body)})
            self.assertEqual((check.status, check.code), (dc.FAIL, "unexpected_body"), body)

    def test_unavailable_and_http_errors(self):
        self.assertEqual(self.check({URL: urllib.error.URLError(ConnectionRefusedError())}).status, dc.UNAVAILABLE)
        failed = self.check({URL: (500, b"")})
        self.assertEqual((failed.status, failed.code), (dc.FAIL, "http_500"))
        self.assertEqual(self.check({URL: (302, b"")}).code, "http_302")

    def test_version(self):
        def version(body):
            return dc.check_version("version", answer({URL: (200, body)}), "0.13.5")
        self.assertEqual(version(b'{"version": "0.13.5"}').status, dc.PASS)
        mismatch = version(b'{"version": "0.12.0"}')
        self.assertEqual((mismatch.code, mismatch.details["observed"]), ("version_mismatch", "0.12.0"))
        self.assertEqual(version(b'{"deployment_id": ""}').code, "version_missing")
        odd = version(b'{"version": "0.13.5; rm -rf"}')
        self.assertEqual((odd.code, odd.details["observed"]), ("version_mismatch", "<unrecognized>"))


class SettingsTests(unittest.TestCase):
    def test_parse_env_file(self):
        values = dc.parse_env_file(
            "# comment\n\nexport A=1\nB = two \nC='three # kept'\nD=\"four\"\nE=five # dropped\nF=\nA=again\n")
        self.assertEqual(values, {"A": "again", "B": "two", "C": "three # kept", "D": "four", "E": "five", "F": ""})

    def test_parse_env_file_errors_never_echo_values(self):
        with self.assertRaises(dc.EnvFileError) as caught:
            dc.parse_env_file("GOOD=1\nthis-line-holds-a-secret-value\n")
        self.assertIn("line 2", str(caught.exception))
        self.assertNotIn("secret-value", str(caught.exception))

    def test_secret(self):
        self.assertEqual(dc.check_secret("s", None, "K").code, "secret_missing")
        self.assertEqual(dc.check_secret("s", "", "K").code, "secret_missing")
        self.assertEqual(dc.check_secret("s", "short", "K").code, "secret_too_short")
        self.assertEqual(dc.check_secret("s", "a" * 20 + " " + "b" * 20, "K").code, "secret_whitespace")
        good = dc.check_secret("s", fx.SYNTHETIC_SECRET, "K")
        self.assertEqual(good.status, dc.PASS)
        self.assertNotIn(fx.SYNTHETIC_SECRET, str(good.to_dict()))

    def test_host_port(self):
        def port(raw):
            check, value = dc.check_host_port("p", raw, 8310, (8300, 8399))
            return check.status, check.code, value
        self.assertEqual(port(None), (dc.PASS, "ok", 8310))
        self.assertEqual(port(""), (dc.PASS, "ok", 8310))
        self.assertEqual(port("8311"), (dc.PASS, "ok", 8311))
        self.assertEqual(port("9000"), (dc.WARN, "port_outside_block", 9000))
        for raw in ("abc", "-1", "8310.5", "0x2076", " 83 10"):
            self.assertEqual(port(raw)[:2], (dc.FAIL, "port_not_a_number"), raw)
        for raw in ("0", "80", "1023", "65536", "70000"):
            self.assertEqual(port(raw)[:2], (dc.FAIL, "port_out_of_range"), raw)

    def test_port_free(self):
        self.assertEqual(dc.check_port_free("p", 8310, lambda port: True).status, dc.PASS)
        self.assertEqual(dc.check_port_free("p", 8310, lambda port: False).code, "port_in_use")

        def broken(port):
            raise PermissionError(13, "denied")
        self.assertEqual(dc.check_port_free("p", 8310, broken).code, "port_check_error")

    def test_port_is_free_detects_a_listener(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            self.assertFalse(dc.port_is_free(listener.getsockname()[1]))

    def test_disk(self):
        def disk(free_gib):
            return dc.check_disk("d", Path("."), 11.0, 15.0, lambda path: SimpleNamespace(free=free_gib * dc.GIB))
        self.assertEqual(disk(2.8).code, "insufficient_disk")
        self.assertEqual(disk(12).code, "below_recommended")
        self.assertEqual(disk(20).status, dc.PASS)


class CommandTests(unittest.TestCase):
    def test_run_command_missing_and_timeout(self):
        self.assertEqual(dc.run_command(["definitely-not-a-command-ml1"], 5).error, "command_missing")
        with mock.patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 1)):
            self.assertEqual(dc.run_command(["x"], 1).error, "timeout")

    def test_docker_failures_never_echo_output(self):
        secretish = "tcp://user:hunter2-password@10.0.0.1:2376"
        cases = {
            fx.DAEMON_OFF: (dc.UNAVAILABLE, "daemon_not_running"),
            fx.failed(f"error during connect: {secretish}"): (dc.UNAVAILABLE, "cannot_connect"),
            fx.failed("Error: No such image: x"): (dc.UNAVAILABLE, "image_missing"),
            fx.failed("Error: No such volume: x"): (dc.UNAVAILABLE, "volume_missing"),
            fx.failed(f"weird failure {secretish}"): (dc.FAIL, "docker_unrecognized"),
            dc.CommandResult(None, "", "", "command_missing"): (dc.UNAVAILABLE, "docker_cli_missing"),
            dc.CommandResult(None, "", "", "timeout"): (dc.UNAVAILABLE, "timeout"),
        }
        for result, (status, code) in cases.items():
            check = dc.docker_failure("d", result, "doing it")
            self.assertEqual((check.status, check.code), (status, code))
            self.assertNotIn("hunter2", str(check.to_dict()))

    def test_find_container(self):
        cid = "a" * 64
        found, value = dc.find_container("c", "p", "s", fx.FakeRunner([(("docker",), fx.ok(cid + "\n"))]), 5)
        self.assertEqual((found.status, value), (dc.PASS, cid))
        none, value = dc.find_container("c", "p", "s", fx.FakeRunner([(("docker",), fx.ok(""))]), 5)
        self.assertEqual((none.status, none.code, value), (dc.UNAVAILABLE, "not_deployed", None))
        two, _ = dc.find_container("c", "p", "s", fx.FakeRunner([(("docker",), fx.ok(cid + "\n" + "b" * 64))]), 5)
        self.assertEqual(two.code, "ambiguous_container")
        junk, _ = dc.find_container("c", "p", "s", fx.FakeRunner([(("docker",), fx.ok("WARNING: something"))]), 5)
        self.assertEqual(junk.code, "unparseable_output")
        off, _ = dc.find_container("c", "p", "s", fx.FakeRunner([(("docker",), fx.DAEMON_OFF)]), 5)
        self.assertEqual(off.status, dc.UNAVAILABLE)

    def test_docker_inspect_shapes(self):
        def inspect(stdout):
            return dc.docker_inspect("i", "container", "x", fx.FakeRunner([(("docker",), fx.ok(stdout))]), 5)
        self.assertEqual(inspect('[{"Id": "x"}]')[1], {"Id": "x"})
        for bad in ("not json", "[]", '[{"a":1},{"b":2}]', '{"Id": "x"}', "[1]"):
            self.assertEqual(inspect(bad)[0].code, "unparseable_output", bad)
        with self.assertRaises(ValueError):
            dc.docker_inspect("i", "network", "x", fx.FakeRunner([]), 5)


class StatusTests(unittest.TestCase):
    def test_exit_codes_and_precedence(self):
        def exit_for(*statuses):
            return dc.exit_code([dc.Check("c", status, "x", "m") for status in statuses])
        self.assertEqual(exit_for(), dc.EXIT_OK)
        self.assertEqual(exit_for(dc.PASS, dc.WARN), dc.EXIT_OK)
        self.assertEqual(exit_for(dc.WARN, dc.PARTIAL), dc.EXIT_PARTIAL)
        self.assertEqual(exit_for(dc.PARTIAL, dc.UNAVAILABLE), dc.EXIT_UNAVAILABLE)
        self.assertEqual(exit_for(dc.UNAVAILABLE, dc.FAIL, dc.PARTIAL), dc.EXIT_FAIL)
        self.assertEqual(len({dc.EXIT_OK, dc.EXIT_FAIL, dc.EXIT_USAGE, dc.EXIT_UNAVAILABLE, dc.EXIT_PARTIAL}), 5)


class VolumeUsersTests(unittest.TestCase):
    PS = ("docker", "ps", "--all", "--no-trunc", "--filter", "volume=proj_data")

    def users(self, table):
        return dc.volume_users("u", "proj_data", fx.FakeRunner(table), 5)

    def holder(self, cid, status, rw=True, mounts=True):
        return {"Id": cid, "State": fx.state(status), "Config": {"Labels": {"com.docker.compose.project": "p"}},
                "Mounts": [{"Type": "volume", "Name": "proj_data", "RW": rw}] if mounts else []}

    def test_none_readers_and_writers(self):
        check, users, fingerprint = self.users([(self.PS, fx.ok(""))])
        self.assertEqual((check.status, users, fingerprint), (dc.PASS, [], ()))
        a, b = "a" * 64, "b" * 64
        objects = [self.holder(a, "running", rw=False), self.holder(b, "exited", mounts=False)]
        check, users, fingerprint = self.users([(self.PS, fx.ok(f"{a}\n{b}\n")),
                                                (("docker", "inspect"), fx.ok(json.dumps(objects)))])
        self.assertEqual([(u["activity"], u["writable"]) for u in users], [("live", False), ("stopped", True)])
        self.assertEqual(len(fingerprint), 1)  # the read-only reader is left out

    def test_errors(self):
        check, users, _ = self.users([(self.PS, fx.DAEMON_OFF)])
        self.assertEqual((check.status, users), (dc.UNAVAILABLE, None))
        check, users, _ = self.users([(self.PS, fx.ok("not-an-id\n"))])
        self.assertEqual((check.code, users), ("unparseable_output", None))
        check, users, _ = self.users([(self.PS, fx.ok("a" * 64 + "\n" + "b" * 64)),
                                      (("docker", "inspect"), fx.ok(json.dumps([self.holder("a" * 64, "exited")])))])
        self.assertEqual((check.code, users), ("unparseable_output", None))
        check, users, _ = self.users([(self.PS, fx.ok("a" * 64)), (("docker", "inspect"), fx.failed("Error: No such object: a"))])
        self.assertEqual((check.status, users), (dc.UNAVAILABLE, None))


class StoreProbeArgvTests(unittest.TestCase):
    def test_helper_is_read_only_offline_and_never_pulls(self):
        argv = dc.store_probe_argv("repo/img:v1@sha256:" + "a" * 64, "proj_data")
        joined = " ".join(argv)
        for expected in ("--rm", "--pull never", "--network none", "--read-only",
                         "type=volume,source=proj_data,target=/data,readonly,volume-nocopy", "--entrypoint python3"):
            self.assertIn(expected, joined)
        self.assertNotIn("--privileged", joined)

    def test_rejects_unpinned_image_and_odd_volume(self):
        with self.assertRaises(ValueError):
            dc.store_probe_argv("repo/img:latest", "proj_data")
        with self.assertRaises(ValueError):
            dc.store_probe_argv("repo/img:v1@sha256:" + "a" * 64, "data,readonly=false")


class SanitizeTests(unittest.TestCase):
    def test_masks_credentials(self):
        text = ("url https://user:pa55w0rd@example.com/x DOCKER_HOST=tcp://10.1.1.1:2376 "
                "Authorization: Bearer abc.def.ghi123 and /home/tester/repo")
        clean = dc.sanitize_text(text, home="/home/tester")
        for leaked in ("pa55w0rd", "10.1.1.1", "abc.def.ghi123", "/home/tester"):
            self.assertNotIn(leaked, clean)
        self.assertIn("~/repo", clean)
        dc.assert_clean(clean)

    def test_ordinary_words_stay_readable(self):
        self.assertEqual(dc.sanitize_text("basic information", home=""), "basic information")

    def test_assert_clean_catches_known_secret_and_shapes(self):
        with self.assertRaises(dc.UnsafeEvidence) as caught:
            dc.assert_clean(f"value {fx.SYNTHETIC_SECRET}", [fx.SYNTHETIC_SECRET])
        self.assertNotIn(fx.SYNTHETIC_SECRET, str(caught.exception))
        for bad in ("http://u:p@host/", "authorization: x", "DOCKER_HOST=tcp://h:1", "Bearer abcdefgh123"):
            with self.assertRaises(dc.UnsafeEvidence, msg=bad):
                dc.assert_clean(bad)


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="ml1-deploycheck-")
        self.addCleanup(holder.cleanup)
        self.tmp = Path(holder.name)

    def test_writes_files_and_manifest(self):
        out = self.tmp / "run"
        digests = dc.write_evidence(out, {"a.json": {"x": 1}, "b.json": [1, 2]})
        self.assertEqual(sorted(p.name for p in out.iterdir()), ["MANIFEST.sha256", "a.json", "b.json"])
        for line in (out / "MANIFEST.sha256").read_text().splitlines():
            digest, name = line.split("  ")
            self.assertEqual(hashlib.sha256((out / name).read_bytes()).hexdigest(), digest)
            self.assertEqual(digests[name], digest)

    def test_unsafe_document_writes_nothing(self):
        out = self.tmp / "run"
        with self.assertRaises(dc.UnsafeEvidence):
            dc.write_evidence(out, {"a.json": {"ok": 1}, "b.json": {"leak": fx.SYNTHETIC_SECRET}}, [fx.SYNTHETIC_SECRET])
        self.assertFalse(out.exists())

    def test_bad_file_name_rejected(self):
        with self.assertRaises(ValueError):
            dc.write_evidence(self.tmp / "run", {"../x.json": {}})

    def test_output_folder_rules(self):
        repo = self.tmp / "repo"
        (repo / ".git").mkdir(parents=True)
        (repo / "shared").mkdir()
        self.assertEqual(dc.find_repo_root(repo / "a" / "b"), repo)
        with self.assertRaises(dc.OutputRefused):
            dc.resolve_output_dir(repo / "experiments" / "x", repo)
        with self.assertRaises(dc.OutputRefused):
            dc.resolve_output_dir(repo, repo)
        self.assertEqual(dc.resolve_output_dir(repo / "shared" / "ml1" / "x", repo),
                         (repo / "shared" / "ml1" / "x").resolve())
        busy = self.tmp / "busy"
        busy.mkdir()
        (busy / "old.json").write_text("{}")
        with self.assertRaises(dc.OutputRefused):
            dc.resolve_output_dir(busy, None)
        with self.assertRaises(dc.OutputRefused):
            dc.resolve_output_dir(busy / "old.json", None)
        empty = self.tmp / "empty"
        empty.mkdir()
        self.assertEqual(dc.resolve_output_dir(empty, None), empty.resolve())

    def test_repo_root_markers_without_git(self):
        export = self.tmp / "export"
        (export / "ml" / "apps-audit" / "deployments").mkdir(parents=True)
        (export / "CODEOWNERS").write_text("# markers\n")
        (export / "DOCUMENTATION.md").write_text("# docs\n")
        self.assertEqual(dc.find_repo_root(export / "ml" / "apps-audit" / "deployments"), export)
        with self.assertRaises(dc.OutputRefused):
            dc.resolve_output_dir(export / "experiments" / "x", dc.find_repo_root(export / "ml" / "apps-audit"))
        self.assertEqual(dc.resolve_output_dir(export / "shared" / "ml1" / "x", dc.find_repo_root(export / "ml" / "apps-audit")),
                         (export / "shared" / "ml1" / "x").resolve())
        partial = self.tmp / "partial"
        (partial / "nested").mkdir(parents=True)
        (partial / "CODEOWNERS").write_text("# incomplete\n")
        self.assertIsNone(dc.find_repo_root(partial / "nested"))


if __name__ == "__main__":
    unittest.main()
