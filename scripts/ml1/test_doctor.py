"""Tests for scripts/ml1/doctor.py.

Most tests replace the machine with fixtures: canned command results and fake disk or
port answers. They are not observations of a real host. The RunCommandTest and the
loopback port test start real local processes and sockets only. No Docker, network or
downloads are needed.

Run from the repository root:  python3.11 -m unittest discover -s scripts/ml1 -v
"""
from __future__ import annotations

import collections
import contextlib
import dataclasses
import errno
import io
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import doctor

HOME = "/Users/fixture-user"
REPO = Path("/fixture/repo")
GIB = 2**30
DiskUsage = collections.namedtuple("DiskUsage", "total used free")
CONFIG = doctor.DoctorConfig(repo=REPO, ports=(8300, 8301), min_free_gib=20.0, timeout_s=5.0)

PYTHON_PATH = "/opt/fixture/bin/python3.11"
PYTHON_ARGV = (PYTHON_PATH, "-c", doctor.PYTHON_PROBE)
DOCKER_INFO_ARGV = ("docker", "info", "--format", doctor.DOCKER_INFO_FORMAT)
GIT_STATUS_ARGV = ("git", "-C", str(REPO), "status", "--porcelain=v1")


def ok(stdout: str = "") -> doctor.CommandResult:
    return doctor.CommandResult(returncode=0, stdout=stdout, stderr="")


def exit_with(code: int, stderr: str = "", stdout: str = "") -> doctor.CommandResult:
    return doctor.CommandResult(returncode=code, stdout=stdout, stderr=stderr)


TIMED_OUT = doctor.CommandResult(returncode=None, stdout="", stderr="", error="timeout")


def docker_info(**overrides: object) -> doctor.CommandResult:
    fields = {
        "server_version": "29.3.1",
        "operating_system": "Docker Desktop",
        "os_type": "linux",
        "architecture": "aarch64",
        "cpus": 10,
        "memory_bytes": 8 * GIB,
        "server_errors": None,
    }
    fields.update(overrides)
    return ok(json.dumps(fields) + "\n")


def raw_docker_info(**raw_fields: str) -> doctor.CommandResult:
    """Like docker_info, but each override is raw JSON text, so any number or nesting can be sent."""
    fields = {key: json.dumps(value) for key, value in json.loads(docker_info().stdout).items()}
    fields.update(raw_fields)
    return ok("{" + ", ".join(f"{json.dumps(key)}: {text}" for key, text in fields.items()) + "}\n")


def strict_json(text: str) -> object:
    """Parse JSON the way a strict reader would: NaN and Infinity are refused."""
    def refuse(token: str) -> None:
        raise AssertionError(f"invalid JSON number {token}")
    return json.loads(text, parse_constant=refuse)


def healthy_commands() -> dict[tuple[str, ...], doctor.CommandResult]:
    """Fixture results for a healthy Apple-silicon Mac."""
    return {
        ("sysctl", "-n", "hw.optional.arm64"): ok("1\n"),
        PYTHON_ARGV: ok("3.11.15 arm64\n"),
        ("docker", "--version"): ok("Docker version 29.3.1, build c2be9cc\n"),
        ("docker", "context", "show"): ok("desktop-linux\n"),
        DOCKER_INFO_ARGV: docker_info(),
        ("docker", "compose", "version", "--short"): ok("5.1.0\n"),
        ("git", "-C", str(REPO), "rev-parse", "--show-toplevel"): ok(f"{REPO}\n"),
        ("git", "-C", str(REPO), "branch", "--show-current"): ok("ml1/foundation\n"),
        ("git", "-C", str(REPO), "rev-parse", "HEAD"): ok("7ec54f78579e63f36beec78fa0fe3725507dafe0\n"),
        GIT_STATUS_ARGV: ok(""),
    }


def make_host(commands=None, tools=None, free_gib: float = 100.0, busy_ports=(), **fields) -> doctor.Host:
    """Build a fixture Host. Unknown commands raise, so tests notice unexpected calls."""
    results = healthy_commands()
    results.update(commands or {})
    available = {"python3.11": PYTHON_PATH, "docker": "/usr/local/bin/docker", "git": "/usr/bin/git"}
    available.update(tools or {})

    def run(argv, timeout_s):
        key = tuple(argv)
        if key not in results:
            raise AssertionError(f"unexpected command: {key}")
        return results[key]

    host_fields = dict(
        run=run,
        which=available.get,
        disk_usage=lambda path: DiskUsage(500 * GIB, 0, int(free_gib * GIB)),
        port_is_free=lambda port: port not in busy_ports,
        system="Darwin",
        machine="arm64",
        os_version="27.0",
        memory_bytes=16 * GIB,
        home=HOME,
        environ={},
    )
    host_fields.update(fields)
    return doctor.Host(**host_fields)


def checks_by_name(host: doctor.Host, config: doctor.DoctorConfig = CONFIG) -> dict[str, doctor.Check]:
    return {check.name: check for check in doctor.run_checks(config, host)}


class HealthyHostTest(unittest.TestCase):
    def test_every_check_passes_and_host_is_ready(self):
        checks = doctor.run_checks(CONFIG, make_host())
        self.assertEqual(
            [c.name for c in checks],
            ["platform", "python", "docker_cli", "docker_daemon", "docker_compose", "disk", "ports", "git"],
        )
        self.assertEqual({c.status for c in checks}, {doctor.OK})
        self.assertEqual(doctor.overall_status(checks), "ready")


class PlatformTest(unittest.TestCase):
    def test_rosetta_translated_python_on_apple_silicon_fails(self):
        host = make_host(machine="x86_64")
        check = checks_by_name(host)["platform"]
        self.assertEqual((check.status, check.code), (doctor.FAIL, "wrong_architecture"))
        self.assertTrue(check.details["translated"])

    def test_intel_mac_is_native_x86_64(self):
        host = make_host(
            machine="x86_64",
            commands={
                ("sysctl", "-n", "hw.optional.arm64"): exit_with(1, "unknown oid"),
                PYTHON_ARGV: ok("3.11.15 x86_64\n"),
                DOCKER_INFO_ARGV: docker_info(architecture="x86_64"),
            },
        )
        checks = checks_by_name(host)
        self.assertEqual(checks["platform"].status, doctor.OK)
        self.assertEqual(checks["platform"].details["native_arch"], "x86_64")
        self.assertEqual(checks["python"].status, doctor.OK)

    def test_linux_records_wsl_without_failing(self):
        host = make_host(system="Linux", machine="x86_64", os_version="5.15.153.1-microsoft-standard-WSL2")
        check = doctor.check_platform(host, "x86_64")
        self.assertEqual(check.status, doctor.OK)
        self.assertTrue(check.details["wsl"])

    def test_macos_marks_wsl_not_applicable(self):
        check = doctor.check_platform(make_host(), "arm64")
        self.assertEqual(check.details["wsl"], "not_applicable")

    def test_untested_operating_system_warns(self):
        check = doctor.check_platform(make_host(system="Windows", machine="AMD64"), "x86_64")
        self.assertEqual((check.status, check.code), (doctor.WARN, "untested_os"))

    def test_normalize_arch(self):
        self.assertEqual(doctor.normalize_arch("aarch64"), "arm64")
        self.assertEqual(doctor.normalize_arch("AMD64"), "x86_64")
        self.assertEqual(doctor.normalize_arch("arm64"), "arm64")


class PythonTest(unittest.TestCase):
    def check(self, **kwargs) -> doctor.Check:
        return checks_by_name(make_host(**kwargs))["python"]

    def test_missing_python311(self):
        check = self.check(tools={"python3.11": None})
        self.assertEqual((check.status, check.code), (doctor.FAIL, "command_missing"))

    def test_wrong_version(self):
        check = self.check(commands={PYTHON_ARGV: ok("3.12.1 arm64\n")})
        self.assertEqual((check.status, check.code), (doctor.FAIL, "wrong_version"))

    def test_x86_python_on_arm_mac_is_wrong_architecture(self):
        check = self.check(commands={PYTHON_ARGV: ok("3.11.15 x86_64\n")})
        self.assertEqual((check.status, check.code), (doctor.FAIL, "wrong_architecture"))

    def test_timeout(self):
        check = self.check(commands={PYTHON_ARGV: TIMED_OUT})
        self.assertEqual((check.status, check.code), (doctor.FAIL, "timeout"))

    def test_nonzero_exit(self):
        check = self.check(commands={PYTHON_ARGV: exit_with(1, "boom")})
        self.assertEqual((check.status, check.code), (doctor.FAIL, "nonzero_exit"))

    def test_unexpected_output(self):
        check = self.check(commands={PYTHON_ARGV: ok("garbage\n")})
        self.assertEqual((check.status, check.code), (doctor.FAIL, "unexpected_output"))

    def test_path_is_reported_relative_to_home(self):
        home_python = f"{HOME}/.local/bin/python3.11"
        host = make_host(
            tools={"python3.11": home_python},
            commands={(home_python, "-c", doctor.PYTHON_PROBE): ok("3.11.15 arm64\n")},
        )
        check = checks_by_name(host)["python"]
        self.assertEqual(check.details["path"], "~/.local/bin/python3.11")


class DockerTest(unittest.TestCase):
    def test_missing_cli_fails_and_dependent_checks_are_skipped(self):
        checks = checks_by_name(make_host(tools={"docker": None}))
        self.assertEqual((checks["docker_cli"].status, checks["docker_cli"].code), (doctor.FAIL, "command_missing"))
        self.assertEqual(checks["docker_daemon"].status, doctor.SKIPPED)
        self.assertEqual(checks["docker_compose"].status, doctor.SKIPPED)
        self.assertEqual(doctor.overall_status(list(checks.values())), "blocked")

    def test_installed_cli_with_stopped_daemon_is_distinct_from_missing_cli(self):
        stderr = (
            f"failed to connect to the docker API at unix://{HOME}/.docker/run/docker.sock; "
            "check if the path is correct and if the daemon is running"
        )
        checks = checks_by_name(make_host(commands={DOCKER_INFO_ARGV: exit_with(1, stderr, '{"server_version":""}')}))
        self.assertEqual(checks["docker_cli"].status, doctor.OK)
        self.assertEqual(checks["docker_compose"].status, doctor.OK)
        daemon = checks["docker_daemon"]
        self.assertEqual((daemon.status, daemon.code), (doctor.FAIL, "daemon_unavailable"))
        self.assertNotIn(HOME, json.dumps(doctor.check_to_dict(daemon)))
        # The raw message is no longer reported; only a fixed label derived from it.
        self.assertEqual(daemon.details["error_kind"], "cannot_connect")
        self.assertNotIn("docker.sock", json.dumps(doctor.check_to_dict(daemon)))

    def test_empty_server_version_with_zero_exit_is_unavailable(self):
        check = checks_by_name(make_host(commands={DOCKER_INFO_ARGV: docker_info(server_version="")}))["docker_daemon"]
        self.assertEqual((check.status, check.code), (doctor.FAIL, "daemon_unavailable"))

    def test_server_errors_are_unavailable(self):
        info = docker_info(server_errors=["daemon is starting"])
        check = checks_by_name(make_host(commands={DOCKER_INFO_ARGV: info}))["docker_daemon"]
        self.assertEqual((check.status, check.code), (doctor.FAIL, "daemon_unavailable"))

    def test_daemon_timeout(self):
        check = checks_by_name(make_host(commands={DOCKER_INFO_ARGV: TIMED_OUT}))["docker_daemon"]
        self.assertEqual((check.status, check.code), (doctor.FAIL, "timeout"))

    def test_malformed_daemon_output(self):
        check = checks_by_name(make_host(commands={DOCKER_INFO_ARGV: ok("not json")}))["docker_daemon"]
        self.assertEqual((check.status, check.code), (doctor.FAIL, "unexpected_output"))

    def test_daemon_architecture_differs_from_host(self):
        info = docker_info(architecture="x86_64")
        check = checks_by_name(make_host(commands={DOCKER_INFO_ARGV: info}))["docker_daemon"]
        self.assertEqual((check.status, check.code), (doctor.WARN, "emulated_architecture"))

    def test_healthy_daemon_details(self):
        check = checks_by_name(make_host())["docker_daemon"]
        self.assertEqual(check.details["server_version"], "29.3.1")
        self.assertEqual(check.details["architecture"], "arm64")
        self.assertEqual(check.details["daemon_memory_gib"], 8.0)

    def test_missing_compose_plugin(self):
        result = exit_with(1, "docker: 'compose' is not a docker command.")
        check = checks_by_name(make_host(commands={("docker", "compose", "version", "--short"): result}))["docker_compose"]
        self.assertEqual((check.status, check.code), (doctor.FAIL, "compose_missing"))

    def test_unknown_context_warns(self):
        check = checks_by_name(make_host(commands={("docker", "context", "show"): exit_with(1, "bad config")}))["docker_cli"]
        self.assertEqual((check.status, check.code), (doctor.WARN, "context_unknown"))

    def test_docker_host_value_is_never_reported(self):
        host = make_host(environ={"DOCKER_HOST": "ssh://someone:s3cret-token@example.invalid"})
        checks = doctor.run_checks(CONFIG, host)
        report = json.dumps(doctor.build_report(checks, doctor.utc_now()))
        self.assertNotIn("s3cret-token", report)
        cli = {c.name: c for c in checks}["docker_cli"]
        self.assertTrue(cli.details["docker_host_env_set"])


class DiskTest(unittest.TestCase):
    def test_below_threshold_fails(self):
        check = checks_by_name(make_host(free_gib=4.7))["disk"]
        self.assertEqual((check.status, check.code), (doctor.FAIL, "insufficient_disk"))
        self.assertEqual(check.details["free_gib"], 4.7)

    def test_exactly_threshold_passes(self):
        self.assertEqual(checks_by_name(make_host(free_gib=20.0))["disk"].status, doctor.OK)

    def test_unreadable_path_fails(self):
        def raise_missing(path):
            raise FileNotFoundError(2, "No such file or directory", f"{HOME}/missing")

        check = checks_by_name(make_host(disk_usage=raise_missing))["disk"]
        self.assertEqual((check.status, check.code), (doctor.FAIL, "disk_check_error"))
        self.assertNotIn(HOME, check.summary)


class PortsTest(unittest.TestCase):
    def test_busy_port_warns_with_list(self):
        check = checks_by_name(make_host(busy_ports=(8301,)))["ports"]
        self.assertEqual((check.status, check.code), (doctor.WARN, "port_in_use"))
        self.assertEqual(check.details["in_use"], [8301])

    def test_probe_error_fails(self):
        def refuse(port):
            raise PermissionError(errno.EACCES, "Permission denied")

        check = checks_by_name(make_host(port_is_free=refuse))["ports"]
        self.assertEqual((check.status, check.code), (doctor.FAIL, "port_check_error"))
        self.assertEqual(check.details["unchecked"], [8300, 8301])

    def test_real_loopback_listener_is_detected(self):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        try:
            self.assertFalse(doctor.port_is_free(port))
        finally:
            listener.close()
        self.assertTrue(doctor.port_is_free(port))

    def test_parse_ports(self):
        self.assertEqual(doctor.parse_ports("8302,8300-8301,8300"), (8300, 8301, 8302))

    def test_parse_ports_rejects_bad_input(self):
        for spec in ("", "8399-8300", "0", "70000", "abc", "8300-", ",", "8300-70000"):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                doctor.parse_ports(spec)


class GitTest(unittest.TestCase):
    def test_dirty_tree_warns_with_counts_but_no_file_names(self):
        status = ok(" M README.md\nA  staged.py\n?? notes.txt\n?? other/\n")
        check = checks_by_name(make_host(commands={GIT_STATUS_ARGV: status}))["git"]
        self.assertEqual((check.status, check.code), (doctor.WARN, "dirty_tree"))
        self.assertEqual((check.details["changed"], check.details["untracked"]), (2, 2))
        self.assertNotIn("notes.txt", json.dumps(doctor.check_to_dict(check)))

    def test_not_a_repository(self):
        result = exit_with(128, "fatal: not a git repository")
        check = checks_by_name(make_host(commands={("git", "-C", str(REPO), "rev-parse", "--show-toplevel"): result}))["git"]
        self.assertEqual((check.status, check.code), (doctor.FAIL, "not_a_repository"))

    def test_git_missing(self):
        check = checks_by_name(make_host(tools={"git": None}))["git"]
        self.assertEqual((check.status, check.code), (doctor.FAIL, "command_missing"))

    def test_detached_head(self):
        check = checks_by_name(make_host(commands={("git", "-C", str(REPO), "branch", "--show-current"): ok("\n")}))["git"]
        self.assertEqual(check.details["branch"], "(detached)")


class RunCommandTest(unittest.TestCase):
    """Real subprocesses using the current interpreter; no network."""

    def test_missing_command(self):
        result = doctor.run_command(["ml1-doctor-no-such-command"], 5)
        self.assertEqual(result.error, "command_missing")
        self.assertFalse(result.succeeded)

    def test_success(self):
        result = doctor.run_command([sys.executable, "-c", "print('hello')"], 10)
        self.assertTrue(result.succeeded)
        self.assertEqual(result.stdout.strip(), "hello")

    def test_nonzero_exit(self):
        result = doctor.run_command([sys.executable, "-c", "import sys; sys.exit(3)"], 10)
        self.assertEqual(result.returncode, 3)
        self.assertFalse(result.succeeded)

    def test_timeout(self):
        result = doctor.run_command([sys.executable, "-c", "import time; time.sleep(10)"], 0.3)
        self.assertEqual(result.error, "timeout")


class ReportTest(unittest.TestCase):
    def test_overall_status(self):
        def make(status):
            return doctor.Check("x", status, "c", "s")

        self.assertEqual(doctor.overall_status([make(doctor.OK), make(doctor.WARN)]), "ready")
        self.assertEqual(doctor.overall_status([make(doctor.OK), make(doctor.SKIPPED)]), "blocked")
        self.assertEqual(doctor.overall_status([make(doctor.FAIL)]), "blocked")

    def test_sanitize(self):
        self.assertEqual(doctor.sanitize(f"bad {HOME}/x\nsecond line", HOME), "bad ~/x")
        self.assertEqual(len(doctor.sanitize("a" * 500, HOME)), 200)
        self.assertEqual(doctor.sanitize("/usr/bin", "/"), "/usr/bin")

    def test_text_report_lists_every_check(self):
        checks = doctor.run_checks(CONFIG, make_host(free_gib=4.7))
        text = doctor.render_text(doctor.build_report(checks, doctor.utc_now()))
        for check in checks:
            self.assertIn(check.name, text)
        self.assertIn("Overall: blocked", text)

    def test_timestamp_is_utc(self):
        report = doctor.build_report([], doctor.utc_now())
        self.assertTrue(report["generated_at"].endswith("Z"))


class MainTest(unittest.TestCase):
    def run_main(self, argv, host):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = doctor.main(argv, host=host)
        return code, out.getvalue()

    def test_refuses_to_overwrite_existing_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "report.json"
            target.write_text("earlier evidence", encoding="utf-8")
            code, _ = self.run_main(["--output", str(target), "--repo", str(REPO)], make_host())
            self.assertEqual(code, 2)
            self.assertEqual(target.read_text(encoding="utf-8"), "earlier evidence")

    def test_write_report_itself_never_overwrites(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "report.json"
            target.write_text("earlier evidence", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                doctor.write_report(target, {"overall": "ready"})
            self.assertEqual(target.read_text(encoding="utf-8"), "earlier evidence")

    def test_refuses_missing_output_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _ = self.run_main(["--output", str(Path(tmp) / "absent" / "r.json")], make_host())
            self.assertEqual(code, 2)

    def test_writes_blocked_report_and_returns_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "report.json"
            argv = ["--output", str(target), "--repo", str(REPO), "--ports", "8300-8301"]
            code, _ = self.run_main(argv, make_host(free_gib=4.7))
            self.assertEqual(code, 1)
            report = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual(report["overall"], "blocked")
            self.assertEqual(report["schema_version"], 2)
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["report.json"])

    def test_ready_host_returns_zero_and_json_flag_prints_json(self):
        code, out = self.run_main(["--json", "--repo", str(REPO), "--ports", "8300-8301"], make_host())
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["overall"], "ready")

    def test_invalid_ports_is_usage_error(self):
        with self.assertRaises(SystemExit) as raised:
            self.run_main(["--ports", "9000-8000"], make_host())
        self.assertEqual(raised.exception.code, 2)


def run_main_full(argv, host):
    """Run main and return (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = doctor.main(argv, host=host)
    return code, out.getvalue(), err.getvalue()


# Synthetic credentials. None of these is real; each must never reach a report or the screen.
SECRET_PASSWORD = "SYNTH-PASS-7f3a9c"
SECRET_TOKEN = "ML1_TEST_TOKEN_DO_NOT_LOG"
SECRET_BEARER = "eyJSYNTHETIC.payload.signature"
SECRET_URL = f"tcp://synth-user:{SECRET_PASSWORD}@10.20.30.40:2376"
CREDENTIAL_TEXT = (
    f"failed to connect to {SECRET_URL}: Authorization: Bearer {SECRET_BEARER} "
    f"token={SECRET_TOKEN} permission denied"
)
SECRETS = (SECRET_PASSWORD, SECRET_TOKEN, SECRET_BEARER, "synth-user", "10.20.30.40", "Authorization", "Bearer")
GIT_TOPLEVEL_ARGV = ("git", "-C", str(REPO), "rev-parse", "--show-toplevel")
GIT_BRANCH_ARGV = ("git", "-C", str(REPO), "branch", "--show-current")
GIT_HEAD_ARGV = ("git", "-C", str(REPO), "rev-parse", "HEAD")
COMPOSE_ARGV = ("docker", "compose", "version", "--short")


class PrivacyTest(unittest.TestCase):
    """Credentials in command output, errors or DOCKER_HOST must never be reported."""

    def assert_clean(self, *texts):
        for text in texts:
            for secret in SECRETS:
                self.assertNotIn(secret, text)

    def rendered(self, host):
        report = doctor.build_report(doctor.run_checks(CONFIG, host), doctor.utc_now())
        return doctor.render_json(report), doctor.render_text(report)

    def test_every_command_error_path_drops_credentials(self):
        failure = exit_with(1, CREDENTIAL_TEXT, CREDENTIAL_TEXT)
        output = ok(CREDENTIAL_TEXT)
        cases = {
            "docker info exit": {DOCKER_INFO_ARGV: failure},
            "docker info server_errors": {DOCKER_INFO_ARGV: docker_info(server_errors=[CREDENTIAL_TEXT])},
            "docker info server_version": {DOCKER_INFO_ARGV: docker_info(server_version=CREDENTIAL_TEXT)},
            "docker info text fields": {
                DOCKER_INFO_ARGV: docker_info(operating_system=CREDENTIAL_TEXT, os_type=CREDENTIAL_TEXT, architecture=CREDENTIAL_TEXT)
            },
            "docker info not json": {DOCKER_INFO_ARGV: output},
            "docker --version exit": {("docker", "--version"): failure},
            "docker --version output": {("docker", "--version"): output},
            "docker context output": {("docker", "context", "show"): output},
            "docker context exit": {("docker", "context", "show"): failure},
            "compose exit": {COMPOSE_ARGV: failure},
            "compose output": {COMPOSE_ARGV: output},
            "python exit": {PYTHON_ARGV: failure},
            "python output": {PYTHON_ARGV: output},
            "python cannot start": {PYTHON_ARGV: doctor.CommandResult(None, CREDENTIAL_TEXT, CREDENTIAL_TEXT, "cannot_run", "EACCES")},
            "sysctl output": {("sysctl", "-n", "hw.optional.arm64"): output},
            "git rev-parse exit": {GIT_TOPLEVEL_ARGV: failure},
            "git branch output": {GIT_BRANCH_ARGV: output},
            "git branch exit": {GIT_BRANCH_ARGV: failure},
            "git head output": {GIT_HEAD_ARGV: output},
            "git status exit": {GIT_STATUS_ARGV: failure},
        }
        for label, commands in cases.items():
            with self.subTest(label):
                self.assert_clean(*self.rendered(make_host(commands=commands)))

    def test_disk_error_text_is_dropped(self):
        def fail(path):
            raise OSError(errno.EIO, CREDENTIAL_TEXT, CREDENTIAL_TEXT)

        json_text, text = self.rendered(make_host(disk_usage=fail))
        self.assert_clean(json_text, text)
        self.assertIn("EIO", text)

    def test_docker_host_value_is_dropped_even_when_the_daemon_repeats_it(self):
        host = make_host(
            environ={"DOCKER_HOST": SECRET_URL},
            commands={DOCKER_INFO_ARGV: exit_with(1, f"Cannot connect to the Docker daemon at {SECRET_URL}. Is the docker daemon running?")},
        )
        json_text, text = self.rendered(host)
        self.assert_clean(json_text, text)
        daemon = json.loads(json_text)["checks"][3]
        self.assertEqual(daemon["details"]["error_kind"], "daemon_not_running")

    def test_fully_poisoned_machine_through_main(self):
        def disk(path):
            raise OSError(errno.EIO, CREDENTIAL_TEXT)

        runners = {
            "every command fails": lambda argv, timeout_s: exit_with(1, CREDENTIAL_TEXT, CREDENTIAL_TEXT),
            "every command succeeds with poisoned output": lambda argv, timeout_s: ok(CREDENTIAL_TEXT),
        }
        for label, run in runners.items():
            host = make_host(run=run, disk_usage=disk, environ={"DOCKER_HOST": SECRET_URL})
            for extra in ([], ["--json"]):
                with self.subTest(label, flags=extra):
                    code, out, err = run_main_full(extra + ["--repo", str(REPO), "--ports", "8300"], host)
                    self.assertEqual(code, 1)
                    self.assert_clean(out, err)

    def test_docker_error_classification(self):
        cases = {
            "dial unix /x/docker.sock: connect: no such file or directory": "socket_missing",
            "permission denied while trying to connect to the Docker daemon socket": "permission_denied",
            "dial tcp 127.0.0.1:1: connect: connection refused": "connection_refused",
            "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?": "daemon_not_running",
            "tls: failed to verify certificate: x509: unknown authority": "tls_error",
            "something entirely new": "unrecognized",
        }
        for text, kind in cases.items():
            with self.subTest(text):
                self.assertEqual(doctor.classify_docker_error(text), kind)


class NumericInputTest(unittest.TestCase):
    def assert_usage_error(self, argv):
        with self.assertRaises(SystemExit) as raised:
            run_main_full(argv, make_host())
        self.assertEqual(raised.exception.code, 2)

    def test_non_finite_and_non_numeric_values_are_usage_errors(self):
        for flag in ("--min-free-gib", "--timeout"):
            for value in ("nan", "NaN", "inf", "-inf", "+inf", "Infinity", "-Infinity", "1e309", "-1e309", "abc", ""):
                with self.subTest(flag=flag, value=value):
                    self.assert_usage_error([f"{flag}={value}"])

    def test_out_of_range_values_are_usage_errors(self):
        for argv in (["--timeout=0"], ["--timeout=-1"], ["--timeout=3600.5"], ["--timeout=1e300"], ["--min-free-gib=-0.5"]):
            with self.subTest(argv=argv):
                self.assert_usage_error(argv)

    def test_boundary_values_are_accepted(self):
        argv = ["--timeout=3600", "--min-free-gib=0", "--repo", str(REPO), "--ports", "8300"]
        code, _, _ = run_main_full(argv, make_host())
        self.assertEqual(code, 0)

    def test_json_report_contains_only_valid_json_numbers(self):
        def reject(token):
            raise AssertionError(f"invalid JSON number {token}")

        code, out, _ = run_main_full(["--json", "--min-free-gib=0.5", "--repo", str(REPO), "--ports", "8300"], make_host())
        self.assertEqual(code, 0)
        json.loads(out, parse_constant=reject)

    def test_non_finite_numbers_from_docker_are_rejected(self):
        for token in ("NaN", "Infinity", "-Infinity"):
            stdout = f'{{"server_version":"29.3.1","architecture":"aarch64","cpus":10,"memory_bytes":{token}}}'
            with self.subTest(token=token):
                check = checks_by_name(make_host(commands={DOCKER_INFO_ARGV: ok(stdout)}))["docker_daemon"]
                self.assertEqual((check.status, check.code), (doctor.FAIL, "unexpected_output"))

    def test_render_json_refuses_non_finite_values(self):
        with self.assertRaises(ValueError):
            doctor.render_json({"value": float("nan")})


class PublishTest(unittest.TestCase):
    """write_report must never overwrite, never leave temporary files and fail cleanly."""

    def test_existing_file_is_kept_and_nothing_is_left_behind(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "report.json"
            target.write_text("earlier evidence", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                doctor.write_report(target, {"overall": "ready"})
            self.assertEqual(target.read_text(encoding="utf-8"), "earlier evidence")
            self.assertEqual(os.listdir(tmp), ["report.json"])

    def test_writer_that_loses_the_race_keeps_the_winners_report(self):
        """Deterministic interleaving: another run publishes between our write and our link."""
        real_link = os.link

        def competitor_publishes_first(source, destination):
            Path(destination).write_text("competitor evidence", encoding="utf-8")
            return real_link(source, destination)

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "report.json"
            with mock.patch.object(doctor.os, "link", side_effect=competitor_publishes_first):
                with self.assertRaises(FileExistsError):
                    doctor.write_report(target, {"overall": "ready"})
            self.assertEqual(target.read_text(encoding="utf-8"), "competitor evidence")
            self.assertEqual(os.listdir(tmp), ["report.json"])

    def test_simultaneous_writers_publish_exactly_one_report(self):
        writers = 16
        for round_number in range(5):
            with self.subTest(round=round_number), tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp) / "report.json"
                barrier = threading.Barrier(writers)
                outcomes = [None] * writers

                def publish(index):
                    barrier.wait()
                    try:
                        doctor.write_report(target, {"writer": index})
                        outcomes[index] = "saved"
                    except FileExistsError:
                        outcomes[index] = "exists"

                threads = [threading.Thread(target=publish, args=(index,)) for index in range(writers)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
                self.assertEqual(outcomes.count("saved"), 1)
                self.assertEqual(outcomes.count("exists"), writers - 1)
                self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"writer": outcomes.index("saved")})
                self.assertEqual(os.listdir(tmp), ["report.json"])

    def test_failed_flush_leaves_no_report_and_no_temporary_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "report.json"
            with mock.patch.object(doctor.os, "fsync", side_effect=OSError(errno.ENOSPC, "No space left on device")):
                with self.assertRaises(OSError):
                    doctor.write_report(target, {"overall": "ready"})
            self.assertEqual(os.listdir(tmp), [])

    def test_filesystem_without_hard_links_fails_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "report.json"
            with mock.patch.object(doctor.os, "link", side_effect=OSError(errno.EPERM, "Operation not permitted")):
                with self.assertRaises(OSError):
                    doctor.write_report(target, {"overall": "ready"})
            self.assertEqual(os.listdir(tmp), [])

    def test_invalid_number_creates_no_temporary_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                doctor.write_report(Path(tmp) / "report.json", {"value": float("inf")})
            self.assertEqual(os.listdir(tmp), [])

    def test_main_returns_three_with_a_controlled_message_when_saving_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "report.json"
            failure = OSError(errno.ENOSPC, f"No space left at {HOME} {SECRET_TOKEN}")
            with mock.patch.object(doctor.os, "fsync", side_effect=failure):
                code, out, err = run_main_full(["--output", str(target), "--repo", str(REPO), "--ports", "8300"], make_host())
            self.assertEqual(code, 3)
            self.assertIn("ENOSPC", err)
            self.assertNotIn(SECRET_TOKEN, err)
            self.assertNotIn(HOME, err)
            self.assertIn("Overall: ready", out)
            self.assertEqual(os.listdir(tmp), [])

    def test_main_returns_two_when_another_run_saves_first(self):
        real_link = os.link

        def competitor_publishes_first(source, destination):
            Path(destination).write_text("competitor evidence", encoding="utf-8")
            return real_link(source, destination)

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "report.json"
            with mock.patch.object(doctor.os, "link", side_effect=competitor_publishes_first):
                code, _, err = run_main_full(["--output", str(target), "--repo", str(REPO), "--ports", "8300"], make_host())
            self.assertEqual(code, 2)
            self.assertIn("not overwritten", err)
            self.assertEqual(target.read_text(encoding="utf-8"), "competitor evidence")

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root ignores folder permissions")
    def test_output_inside_a_folder_that_cannot_be_entered_is_a_usage_error(self):
        """Real folder with no permissions: exists() raises, which must not crash main()."""
        with tempfile.TemporaryDirectory() as tmp:
            locked = Path(tmp) / "locked"
            locked.mkdir()
            locked.chmod(0)
            try:
                code, out, err = run_main_full(["--output", str(locked / "r.json"), "--repo", str(REPO)], make_host())
            finally:
                locked.chmod(0o700)
            self.assertEqual(code, 2)
            self.assertIn("EACCES", err)
            self.assertEqual(out, "")
            self.assertEqual(os.listdir(locked), [])

    def test_dangling_symlink_at_target_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "report.json"
            target.symlink_to(Path(tmp) / "missing")
            code, _, _ = run_main_full(["--output", str(target), "--repo", str(REPO)], make_host())
            self.assertEqual(code, 2)
            self.assertTrue(target.is_symlink())


class RequiredPortsTest(unittest.TestCase):
    def test_busy_exploratory_port_warns_but_stays_ready(self):
        checks = doctor.run_checks(CONFIG, make_host(busy_ports=(8301,)))
        self.assertEqual({c.name: c.status for c in checks}["ports"], doctor.WARN)
        self.assertEqual(doctor.overall_status(checks), "ready")

    def test_busy_required_port_blocks(self):
        config = dataclasses.replace(CONFIG, required_ports=(8310,))
        checks = doctor.run_checks(config, make_host(busy_ports=(8310,)))
        required = {c.name: c for c in checks}["required_ports"]
        self.assertEqual((required.status, required.code), (doctor.FAIL, "required_port_in_use"))
        self.assertEqual(required.details["in_use"], [8310])
        self.assertEqual(doctor.overall_status(checks), "blocked")

    def test_free_required_port_passes(self):
        config = dataclasses.replace(CONFIG, required_ports=(8310, 8320))
        checks = doctor.run_checks(config, make_host())
        self.assertEqual([c.name for c in checks][-3:], ["ports", "required_ports", "git"])
        self.assertEqual(doctor.overall_status(checks), "ready")

    def test_required_check_is_absent_by_default(self):
        self.assertNotIn("required_ports", checks_by_name(make_host()))

    def test_required_port_probe_error_fails(self):
        def refuse(port):
            raise PermissionError(errno.EACCES, "Permission denied")

        config = dataclasses.replace(CONFIG, required_ports=(8310,))
        required = {c.name: c for c in doctor.run_checks(config, make_host(port_is_free=refuse))}["required_ports"]
        self.assertEqual((required.status, required.code), (doctor.FAIL, "port_check_error"))

    def test_require_ports_flag_through_main(self):
        argv = ["--json", "--repo", str(REPO), "--ports", "8300-8301", "--require-ports", "8310"]
        code, out, _ = run_main_full(argv, make_host(busy_ports=(8310,)))
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["overall"], "blocked")
        code, _, _ = run_main_full(argv, make_host(busy_ports=(8301,)))
        self.assertEqual(code, 0)


class MemoryTest(unittest.TestCase):
    def test_host_memory_is_reported_without_any_minimum(self):
        for memory, expected in ((16 * GIB, 16.0), (1 * GIB, 1.0)):
            with self.subTest(memory=memory):
                check = checks_by_name(make_host(memory_bytes=memory))["platform"]
                self.assertEqual(check.status, doctor.OK)
                self.assertEqual(check.details["host_memory_gib"], expected)

    def test_unknown_host_memory_is_not_a_failure(self):
        check = checks_by_name(make_host(memory_bytes=None))["platform"]
        self.assertEqual(check.status, doctor.OK)
        self.assertIsNone(check.details["host_memory_gib"])
        self.assertIn("RAM unknown", check.summary)

    def test_host_and_daemon_memory_are_reported_separately(self):
        checks = checks_by_name(make_host(memory_bytes=16 * GIB))
        self.assertEqual(checks["platform"].details["host_memory_gib"], 16.0)
        self.assertEqual(checks["docker_daemon"].details["daemon_memory_gib"], 8.0)

    def test_physical_memory_on_this_machine(self):
        """Real host read, not a fixture: either unknown or a positive byte count."""
        memory = doctor._physical_memory_bytes()
        self.assertTrue(memory is None or (isinstance(memory, int) and memory > 0))


class MemoryBoundTest(unittest.TestCase):
    """ML1-D027: a memory value beyond a signed 64-bit integer is unreadable, never a crash."""

    def daemon(self, raw_memory: str) -> doctor.Check:
        result = raw_docker_info(memory_bytes=raw_memory)
        return checks_by_name(make_host(commands={DOCKER_INFO_ARGV: result}))["docker_daemon"]

    def assert_unreadable(self, check: doctor.Check) -> None:
        self.assertEqual((check.status, check.code), (doctor.WARN, "incomplete_output"))
        self.assertIsNone(check.details["daemon_memory_gib"])
        self.assertEqual(check.details["unreadable_fields"], ["daemon_memory_gib"])

    def test_daemon_memory_boundary(self):
        self.assertEqual(doctor.INT64_MAX, 9223372036854775807)
        check = self.daemon(str(doctor.INT64_MAX))
        self.assertEqual(check.status, doctor.OK)
        self.assertEqual(check.details["daemon_memory_gib"], 8589934592.0)
        self.assert_unreadable(self.daemon(str(doctor.INT64_MAX + 1)))

    def test_oversized_daemon_memory_is_unreadable(self):
        oversized = (
            "9" * 19,           # same digit count as the limit, but larger
            str(2**64),
            str(10**308),
            str(2 * 10**317),   # crashed the committed version with OverflowError
            str(10**400),
            "1e400",            # a float too large for Python: becomes infinity
            "-1e400",
            "-1",
        )
        for raw in oversized:
            with self.subTest(value=raw if len(raw) <= 20 else f"{len(raw)}-digit integer"):
                self.assert_unreadable(self.daemon(raw))

    def test_extremely_large_integers_are_unreadable_whatever_the_digit_limit(self):
        """Python normally refuses integers over 4300 digits; the result must not depend on that setting."""
        default_limit = sys.get_int_max_str_digits()
        for limit in (default_limit, 0):  # 0 means no limit
            for raw in ("9" * 5000, "-" + "9" * 5000, "9" * 100_000):
                with self.subTest(limit=limit, digits=len(raw)):
                    sys.set_int_max_str_digits(limit)
                    try:
                        check = self.daemon(raw)
                    finally:
                        sys.set_int_max_str_digits(default_limit)
                    self.assert_unreadable(check)

    def test_host_memory_beyond_int64_is_unknown(self):
        check = checks_by_name(make_host(memory_bytes=doctor.INT64_MAX))["platform"]
        self.assertEqual(check.details["host_memory_gib"], 8589934592.0)
        for memory in (doctor.INT64_MAX + 1, 10**400):
            with self.subTest(digits=len(str(memory))):
                check = checks_by_name(make_host(memory_bytes=memory))["platform"]
                self.assertEqual(check.status, doctor.OK)
                self.assertIsNone(check.details["host_memory_gib"])
                self.assertIn("RAM unknown", check.summary)

    def test_oversized_memory_still_gives_a_complete_strict_json_report(self):
        """End to end: the doctor finishes, exits 0 (a warning does not block) and prints valid JSON."""
        host = make_host(memory_bytes=10**400, commands={DOCKER_INFO_ARGV: raw_docker_info(memory_bytes="9" * 5000)})
        code, out, _ = run_main_full(["--json", "--repo", str(REPO), "--ports", "8300"], host)
        self.assertEqual(code, 0)
        checks = {check["name"]: check for check in strict_json(out)["checks"]}
        self.assertIsNone(checks["platform"]["details"]["host_memory_gib"])
        self.assertEqual(checks["docker_daemon"]["code"], "incomplete_output")
        self.assertIsNone(checks["docker_daemon"]["details"]["daemon_memory_gib"])


class MalformedOutputTest(unittest.TestCase):
    def daemon(self, result):
        return checks_by_name(make_host(commands={DOCKER_INFO_ARGV: result}))["docker_daemon"]

    def test_unusable_docker_info_is_unexpected_output(self):
        cases = {
            "json list": ok("[1, 2]"),
            "empty output": ok(""),
            "server_errors as text": docker_info(server_errors="daemon down"),
            "server_version as number": docker_info(server_version=29),
            "server_version as text": docker_info(server_version="latest and greatest"),
        }
        for label, result in cases.items():
            with self.subTest(label):
                check = self.daemon(result)
                self.assertEqual((check.status, check.code), (doctor.FAIL, "unexpected_output"))

    def test_missing_or_mistyped_fields_warn_and_name_the_fields(self):
        info = json.loads(docker_info().stdout)
        del info["architecture"]
        info.update(cpus=True, memory_bytes="8GB", operating_system=None)
        check = self.daemon(ok(json.dumps(info)))
        self.assertEqual((check.status, check.code), (doctor.WARN, "incomplete_output"))
        self.assertEqual(check.details["unreadable_fields"], ["architecture", "cpus", "daemon_memory_gib", "operating_system"])

    def test_empty_server_errors_list_is_fine(self):
        self.assertEqual(self.daemon(docker_info(server_errors=[])).status, doctor.OK)

    def test_deeply_nested_docker_info_is_unexpected_output(self):
        """Nesting deeper than the JSON parser can follow raises RecursionError, not ValueError."""
        depth = 100_000
        cases = {
            "nested lists": ok("[" * depth + "]" * depth),
            "nested server_errors": raw_docker_info(server_errors="[" * depth + "]" * depth),
        }
        for label, result in cases.items():
            with self.subTest(label):
                check = self.daemon(result)
                self.assertEqual((check.status, check.code), (doctor.FAIL, "unexpected_output"))

    def test_no_odd_docker_info_value_crashes_the_doctor(self):
        """Every field gets every odd JSON value: the run must finish, exit 0 or 1 and print strict JSON."""
        odd_values = (
            "null", "true", "-1", "0", "1.5", str(doctor.INT64_MAX + 1), "9" * 5000, "1e400", "-1e400",
            '"' + "x" * 10_000 + '"', '"\\ud800"', '"\\u0000"', "[]", "{}", '[[["a"]]]', '{"a": {"b": [1e400]}}',
        )
        for field in json.loads(docker_info().stdout):
            for raw in odd_values:
                with self.subTest(field=field, value=raw[:24]):
                    host = make_host(commands={DOCKER_INFO_ARGV: raw_docker_info(**{field: raw})})
                    code, out, _ = run_main_full(["--json", "--repo", str(REPO), "--ports", "8300"], host)
                    self.assertIn(code, (0, 1))
                    self.assertIn(strict_json(out)["overall"], ("ready", "blocked"))

    def test_unrecognized_cli_and_compose_versions_warn(self):
        checks = checks_by_name(make_host(commands={
            ("docker", "--version"): ok("Docker, build unknown\n"),
            COMPOSE_ARGV: ok("dev-build\n"),
        }))
        self.assertEqual((checks["docker_cli"].status, checks["docker_cli"].code), (doctor.WARN, "version_unknown"))
        self.assertEqual((checks["docker_compose"].status, checks["docker_compose"].code), (doctor.WARN, "version_unknown"))

    def test_cannot_run_reports_only_the_errno_name(self):
        result = doctor.CommandResult(None, "", "", "cannot_run", "EACCES")
        check = checks_by_name(make_host(commands={PYTHON_ARGV: result}))["python"]
        self.assertEqual((check.status, check.code, check.details), (doctor.FAIL, "cannot_run", {"errno": "EACCES"}))

    def test_malformed_commit_fails(self):
        check = checks_by_name(make_host(commands={GIT_HEAD_ARGV: ok("not-a-commit\n")}))["git"]
        self.assertEqual((check.status, check.code), (doctor.FAIL, "unexpected_output"))

    def test_strange_branch_name_is_not_echoed(self):
        check = checks_by_name(make_host(commands={GIT_BRANCH_ARGV: ok("weird branch;name\n")}))["git"]
        self.assertEqual(check.details["branch"], "(unrecognized)")

    def test_real_unstartable_command_reports_errno(self):
        """Real subprocess: a directory cannot be executed."""
        with tempfile.TemporaryDirectory() as tmp:
            result = doctor.run_command([tmp], 5)
        self.assertEqual(result.error, "cannot_run")
        self.assertEqual(result.errno_name, "EACCES")


if __name__ == "__main__":
    unittest.main()
