"""Tests for the safety rules of fides_mysql_check.py. They need no MySQL, Fides or network.

End-to-end tests run main() with a stand-in server class and stand-in database functions, so no
process is started. Synthetic credentials and synthetic private paths check that nothing secret
reaches standard output, standard error or the saved JSON file.
"""
import contextlib
import io
import json
import os
import select
import shutil
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fides_mysql_check as check  # noqa: E402

ADMIN = "SYNTHETIC-ADMIN-CREDENTIAL-7f3a"
PROBE = "SYNTHETIC-PROBE-CREDENTIAL-91bc"
UUID = "8d6f2c1e-0000-11ef-9a00-000000000001"
PRIVATE_PATH = str(Path.home() / "synthetic-private-folder")


def listening_socket(address: str = "127.0.0.1") -> socket.socket:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind((address, 0))
    server.listen(1)
    server.setblocking(False)
    return server


def received_connection(listener: socket.socket) -> bool:
    readable, _, _ = select.select([listener], [], [], 0.3)
    return bool(readable)


def free_port_pair() -> int:
    for _ in range(200):
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        if 1024 <= port <= 65533 and check.port_is_free(port) and check.port_is_free(port + 1):
            return port
    raise RuntimeError("no free port pair found")


@contextlib.contextmanager
def captured_output():
    """Capture standard output and error at the Python and the file-descriptor level."""
    result = {"stdout": "", "stderr": ""}
    out, err = io.StringIO(), io.StringIO()
    with tempfile.TemporaryFile() as fd_out, tempfile.TemporaryFile() as fd_err:
        sys.stdout.flush()
        sys.stderr.flush()
        saved = (os.dup(1), os.dup(2))
        os.dup2(fd_out.fileno(), 1)
        os.dup2(fd_err.fileno(), 2)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                yield result
        finally:
            os.dup2(saved[0], 1)
            os.dup2(saved[1], 2)
            for fd in saved:
                os.close(fd)
            fd_out.seek(0)
            fd_err.seek(0)
            result["stdout"] = out.getvalue() + fd_out.read().decode(errors="replace")
            result["stderr"] = err.getvalue() + fd_err.read().decode(errors="replace")


def fake_server_class(stop_leaves_running=False, stop_raises=None, on_start=None):
    class FakeServer:
        """Stands in for TemporaryServer: no process is started."""

        def __init__(self, mysqld, layout, port, timeout_s):
            self.layout, self.running = layout, False

        def write_options(self, networking):
            pass

        def initialize(self):
            pass

        def start(self):
            self.running = True
            if on_start:
                on_start(self.layout)

        def stop(self, admin_password):
            if stop_raises is not None:
                raise stop_raises
            if not stop_leaves_running:
                self.running = False

        def confirmed_stopped(self):
            return not self.running

    return FakeServer


class FakeClient:
    def close(self):
        pass


def passing_tests(port, closed_port, password):
    return [{"name": "connect_ssl_mode_default", "expected": "succeeded", "observed": "succeeded",
             "seconds": 0.01, "passed": True}]


class MainHarness(unittest.TestCase):
    """Runs main() with stand-ins and removes any temporary folder a test leaves behind."""

    def setUp(self):
        self.before = set(Path(tempfile.gettempdir()).glob(check.WORKDIR_PREFIX + "*"))
        self.output = Path(tempfile.mkdtemp()) / "summary.json"

    def tearDown(self):
        shutil.rmtree(self.output.parent)
        for folder in set(Path(tempfile.gettempdir()).glob(check.WORKDIR_PREFIX + "*")) - self.before:
            shutil.rmtree(folder)

    def new_folders(self):
        return set(Path(tempfile.gettempdir()).glob(check.WORKDIR_PREFIX + "*")) - self.before

    def run_main(self, *extra, server=None, fides=passing_tests, versions=None, secure=None, port=None):
        server = server or fake_server_class()
        port = port or free_port_pair()
        patches = [
            mock.patch.object(check, "TemporaryServer", server),
            mock.patch.object(check, "connect_socket", lambda layout, password: FakeClient()),
            mock.patch.object(check, "server_identity", lambda client: {"version": "9.6.0", "bind_address": "127.0.0.1"}),
            mock.patch.object(check, "identity_problems", lambda *args, **kwargs: []),
            mock.patch.object(check, "read_server_uuid", lambda datadir: UUID),
            mock.patch.object(check, "secure_server", secure or (lambda client, admin, probe: "caching_sha2_password")),
            mock.patch.object(check, "tcp_server_uuid", lambda port, password: UUID),
            mock.patch.object(check, "package_versions", versions or (lambda: {"python": "3"})),
            mock.patch.object(check, "run_fides_tests", fides),
            mock.patch.object(check.secrets, "token_urlsafe", side_effect=[ADMIN, PROBE]),
        ]
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            with captured_output() as output:
                code = check.main(["--mysqld", sys.executable, "--port", str(port),
                                   "--output", str(self.output), *extra])
        saved = self.output.read_text(encoding="utf-8") if self.output.exists() else ""
        return code, output["stdout"], output["stderr"], saved

    def assert_nothing_secret(self, *texts):
        for text in texts:
            for secret in (ADMIN, PROBE, PRIVATE_PATH, str(Path.home()) + os.sep):
                self.assertNotIn(secret, text)
            for folder in self.new_folders():
                self.assertNotIn(str(folder), text)
            self.assertNotIn(tempfile.gettempdir().rstrip(os.sep) + os.sep + check.WORKDIR_PREFIX, text)


class PortTests(unittest.TestCase):
    def test_accepts_default_port(self):
        self.assertEqual(check.validate_port(13306), 13306)

    def test_refuses_mysql_default_ports_for_port_or_closed_control(self):
        for port in (3306, 3305, 33060, 33059, 33061, 33062):
            with self.subTest(port=port), self.assertRaises(check.UsageError):
                check.validate_port(port)

    def test_refuses_out_of_range_and_non_integers(self):
        for port in (80, 1023, 65535, True, "13306", 13306.0, None):
            with self.subTest(port=port), self.assertRaises(check.UsageError):
                check.validate_port(port)

    def test_busy_port_is_not_free(self):
        with contextlib.closing(listening_socket()) as server:
            self.assertFalse(check.port_is_free(server.getsockname()[1]))

    def test_unused_port_is_free(self):
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        self.assertTrue(check.port_is_free(port))

    def test_availability_check_sends_no_connection_to_an_existing_listener(self):
        for address in ("127.0.0.1", "0.0.0.0"):
            with self.subTest(address=address), contextlib.closing(listening_socket(address)) as server:
                self.assertFalse(check.port_is_free(server.getsockname()[1]))
                self.assertFalse(received_connection(server), "the availability check connected to the listener")
                with self.assertRaises(BlockingIOError):
                    server.accept()

    def test_bound_port_without_listener_is_not_free(self):
        with socket.socket() as holder:
            holder.bind(("127.0.0.1", 0))
            self.assertFalse(check.port_is_free(holder.getsockname()[1]))


class OptionFileTests(unittest.TestCase):
    def setUp(self):
        self.layout = check.Layout(Path("/tmp/ml1-fides-mysql-test"))

    def test_socket_only_phase_disables_networking(self):
        text = check.render_options(self.layout, 13306, networking=False)
        self.assertIn("skip-networking=ON", text.splitlines())

    def test_tcp_phase_binds_loopback_only(self):
        lines = check.render_options(self.layout, 13306, networking=True).splitlines()
        self.assertNotIn("skip-networking=ON", lines)
        self.assertIn("bind-address=127.0.0.1", lines)
        self.assertIn("port=13306", lines)

    def test_every_path_is_inside_the_workdir_and_x_protocol_is_off(self):
        lines = check.render_options(self.layout, 13306, networking=True).splitlines()
        self.assertEqual(lines[0], "[mysqld]")
        self.assertIn("mysqlx=OFF", lines)
        for key in ("datadir", "socket", "pid-file", "log-error"):
            value = next(line.split("=", 1)[1] for line in lines if line.startswith(key + "="))
            self.assertTrue(value.startswith(str(self.layout.workdir) + "/"), key)

    def test_no_credentials_in_option_file(self):
        text = check.render_options(self.layout, 13306, networking=True).lower()
        self.assertNotIn("password", text)
        self.assertNotIn("user=", text)


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.layout = check.Layout(self.tmp)
        self.layout.datadir.mkdir()
        (self.layout.datadir / "auto.cnf").write_text(f"[auto]\nserver-uuid={UUID}\n", encoding="utf-8")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def observed(self, **changes):
        values = {"datadir": str(self.layout.datadir) + "/", "server_uuid": UUID,
                  "socket": str(self.layout.socket), "skip_networking": 0, "port": 13306,
                  "bind_address": "127.0.0.1"}
        values.update(changes)
        return values

    def test_reads_server_uuid(self):
        self.assertEqual(check.read_server_uuid(self.layout.datadir), UUID)

    def test_missing_server_uuid_is_an_error(self):
        (self.layout.datadir / "auto.cnf").write_text("[auto]\n", encoding="utf-8")
        with self.assertRaises(check.CheckError):
            check.read_server_uuid(self.layout.datadir)

    def test_matching_tcp_server_has_no_problems(self):
        self.assertEqual(check.identity_problems(self.observed(), self.layout, UUID, 13306), [])

    def test_matching_socket_only_server_has_no_problems(self):
        observed = self.observed(skip_networking=1)
        self.assertEqual(check.identity_problems(observed, self.layout, UUID, None), [])

    def test_each_difference_is_reported(self):
        cases = {
            "datadir_differs": {"datadir": "/opt/homebrew/var/mysql/"},
            "server_uuid_differs": {"server_uuid": "other"},
            "socket_differs": {"socket": "/tmp/mysql.sock"},
            "port_differs": {"port": 3306},
            "bind_address_not_loopback": {"bind_address": "*"},
            "networking_disabled": {"skip_networking": 1},
        }
        for problem, change in cases.items():
            with self.subTest(problem=problem):
                self.assertIn(problem, check.identity_problems(self.observed(**change), self.layout, UUID, 13306))

    def test_unreadable_port_is_a_difference_not_a_crash(self):
        problems = check.identity_problems(self.observed(port="not a number"), self.layout, UUID, 13306)
        self.assertIn("port_differs", problems)

    def test_networking_before_securing_is_a_problem(self):
        problems = check.identity_problems(self.observed(skip_networking=0), self.layout, UUID, None)
        self.assertIn("networking_enabled_before_securing", problems)


class CleanupTargetTests(unittest.TestCase):
    def setUp(self):
        self.workdir = Path(tempfile.mkdtemp(prefix=check.WORKDIR_PREFIX))
        self.token = "abc123"
        (self.workdir / check.MARKER_NAME).write_text(self.token, encoding="utf-8")
        self.extra = []

    def tearDown(self):
        for path in [*self.extra, self.workdir]:
            if path.is_symlink():
                path.unlink()
            elif path.exists():
                shutil.rmtree(path)

    def test_accepts_own_marked_folder(self):
        check.check_cleanup_target(self.workdir, self.token)

    def test_refuses_wrong_or_missing_marker(self):
        with self.assertRaises(check.CheckError):
            check.check_cleanup_target(self.workdir, "different")
        (self.workdir / check.MARKER_NAME).unlink()
        with self.assertRaises(check.CheckError):
            check.check_cleanup_target(self.workdir, self.token)

    def test_refuses_marker_symlink(self):
        target = Path(tempfile.mkdtemp()) / "token"
        self.extra.append(target.parent)
        target.write_text(self.token, encoding="utf-8")
        (self.workdir / check.MARKER_NAME).unlink()
        os.symlink(target, self.workdir / check.MARKER_NAME)
        with self.assertRaises(check.CheckError):
            check.check_cleanup_target(self.workdir, self.token)

    def test_refuses_folder_without_tool_prefix(self):
        other = Path(tempfile.mkdtemp(prefix="other-"))
        self.extra.append(other)
        (other / check.MARKER_NAME).write_text(self.token, encoding="utf-8")
        with self.assertRaises(check.CheckError):
            check.check_cleanup_target(other, self.token)

    def test_refuses_folder_outside_the_temp_root(self):
        nested = self.workdir / (check.WORKDIR_PREFIX + "nested")
        nested.mkdir()
        (nested / check.MARKER_NAME).write_text(self.token, encoding="utf-8")
        with self.assertRaises(check.CheckError):
            check.check_cleanup_target(nested, self.token)

    def test_refuses_symlink_to_a_valid_folder(self):
        link = Path(tempfile.gettempdir()) / (check.WORKDIR_PREFIX + "link-test")
        os.symlink(self.workdir, link)
        self.extra.append(link)
        with self.assertRaises(check.CheckError):
            check.check_cleanup_target(link, self.token)


class SafeDescriptionTests(unittest.TestCase):
    def test_coded_errors_keep_only_codes_and_integers(self):
        error = check.CheckError("Bad Code", "ok_detail", 5, f"password={ADMIN}", True, PRIVATE_PATH)
        self.assertEqual(error.code, "invalid_code")
        self.assertEqual(error.details, ["ok_detail", 5, "invalid_detail", "invalid_detail", "invalid_detail"])
        self.assertNotIn(ADMIN, str(error) + error.describe())

    def test_type_name_is_used_never_the_message(self):
        self.assertEqual(check.safe_type_name(RuntimeError(ADMIN)), "RuntimeError")
        odd = type("Odd Name!", (Exception,), {})
        self.assertEqual(check.safe_type_name(odd(ADMIN)), "Exception")

    def test_home_paths_are_shown_with_a_tilde(self):
        self.assertEqual(check.display_path(str(Path.home() / "bin" / "mysqld")), "~/bin/mysqld")
        self.assertEqual(check.display_path("/opt/homebrew/bin/mysqld"), "/opt/homebrew/bin/mysqld")

    def test_leak_check_matches_whole_path_components_only(self):
        self.assertTrue(check.leaks(f'"{PRIVATE_PATH}"', [], [str(Path.home())]))
        self.assertTrue(check.leaks(f"x {ADMIN} y", [ADMIN], []))
        self.assertFalse(check.leaks(str(Path.home()) + "x/other", [], [str(Path.home())]))

    def test_quiet_output_discards_python_and_descriptor_output(self):
        with captured_output() as output:
            with check.quiet_output():
                print(f"python-level {ADMIN}")
                print(f"python-level {ADMIN}", file=sys.stderr)
                os.write(1, f"fd-level {ADMIN}\n".encode())
                os.write(2, f"fd-level {ADMIN}\n".encode())
            print("visible again")
        self.assertNotIn(ADMIN, output["stdout"] + output["stderr"])
        self.assertIn("visible again", output["stdout"])


class FidesCaseTests(unittest.TestCase):
    """run_fides_tests with stand-in Fides modules: outcomes are status values or type names only."""

    def fake_fides(self, port, closed_port):
        import types

        class ConnectionException(Exception):
            pass

        class Status:
            value = "succeeded"

        class Connector:
            def __init__(self, secrets_):
                self.secrets = secrets_

            def test_connection(self):
                if self.secrets["port"] == closed_port:
                    raise ConnectionException(f"cannot reach port {closed_port} with {self.secrets['password']}")
                if self.secrets["password"] != PROBE:
                    raise ConnectionException(f"Access denied for {self.secrets['password']} at {PRIVATE_PATH}")
                return Status()

        class ConnectionConfig:
            def __init__(self, **kwargs):
                self.secrets = kwargs["secrets"]

        modules = {name: types.ModuleType(name) for name in (
            "fides", "fides.api", "fides.api.db", "fides.api.db.base", "fides.api.models",
            "fides.api.models.connectionconfig", "fides.api.service", "fides.api.service.connectors")}
        config = modules["fides.api.models.connectionconfig"]
        config.ConnectionConfig = ConnectionConfig
        config.ConnectionType = types.SimpleNamespace(mysql="mysql")
        config.AccessLevel = types.SimpleNamespace(read="read")
        modules["fides.api.service.connectors"].get_connector = lambda cfg: Connector(cfg.secrets)
        return modules

    def test_outcomes_never_keep_exception_messages(self):
        with mock.patch.dict(sys.modules, self.fake_fides(13306, 13307)):
            results = check.run_fides_tests(13306, 13307, PROBE)
        self.assertEqual([item["observed"] for item in results],
                         ["succeeded"] * 4 + ["ConnectionException", "ConnectionException"])
        self.assertTrue(all(item["passed"] for item in results))
        self.assertEqual({key for item in results for key in item},
                         {"name", "expected", "observed", "seconds", "passed"})
        text = json.dumps(results)
        for secret in (PROBE, PRIVATE_PATH):
            self.assertNotIn(secret, text)


class CredentialOutputTests(MainHarness):
    def test_error_text_never_reaches_stdout_stderr_or_saved_json(self):
        def leaky_fides(port, closed_port, password):
            print("library log", password, PRIVATE_PATH)
            print("library warning", password, PRIVATE_PATH, file=sys.stderr)
            os.write(1, f"fd log {password} {PRIVATE_PATH}\n".encode())
            os.write(2, f"fd warning {password}\n".encode())
            raise RuntimeError(f"connection failed for password={password} at {PRIVATE_PATH}")

        code, stdout, stderr, saved = self.run_main(fides=leaky_fides)
        self.assertEqual(code, check.EXIT_NOT_TESTED)
        self.assert_nothing_secret(stdout, stderr, saved)
        summary = json.loads(saved)
        self.assertEqual(summary["connection"]["error"],
                         {"kind": "unexpected", "stage": "fides_tests", "type": "RuntimeError"})
        self.assertEqual(json.loads(stdout), summary)
        self.assertIn("unexpected=RuntimeError", stderr)

    def test_setup_error_with_credential_is_reported_by_type_and_stage(self):
        def failing_secure(client, admin, probe):
            raise OSError(f"Access denied using {admin} for {PRIVATE_PATH}")

        code, stdout, stderr, saved = self.run_main(secure=failing_secure)
        self.assertEqual(code, check.EXIT_NOT_TESTED)
        self.assert_nothing_secret(stdout, stderr, saved)
        self.assertEqual(json.loads(saved)["connection"]["error"],
                         {"kind": "unexpected", "stage": "secure", "type": "OSError"})

    def test_summary_containing_a_credential_is_withheld(self):
        code, stdout, stderr, saved = self.run_main(versions=lambda: {"leak": ADMIN})
        self.assertEqual(code, check.EXIT_OUTPUT_WITHHELD)
        self.assertEqual((stdout, saved), ("", ""))
        self.assertIn("output withheld", stderr)
        self.assert_nothing_secret(stderr)

    def test_summary_containing_a_private_path_is_withheld(self):
        code, stdout, _, saved = self.run_main(versions=lambda: {"path": PRIVATE_PATH})
        self.assertEqual(code, check.EXIT_OUTPUT_WITHHELD)
        self.assertEqual((stdout, saved), ("", ""))


class CleanupOutcomeTests(MainHarness):
    def test_success_stops_server_removes_folder_and_passes(self):
        code, stdout, stderr, saved = self.run_main()
        summary = json.loads(saved)
        self.assertEqual(code, check.EXIT_PASSED)
        self.assertEqual(summary["result"], "passed")
        self.assertEqual(summary["connection"], {"result": "passed"})
        self.assertEqual(summary["cleanup"], {"result": "ok", "server_stopped": True, "temporary_folder": "removed"})
        self.assertEqual(self.new_folders(), set())
        self.assertEqual(stderr, "")

    def test_refused_cleanup_is_not_a_pass(self):
        def change_marker(layout):
            layout.marker.write_text("someone else's marker", encoding="utf-8")

        code, _, stderr, saved = self.run_main(server=fake_server_class(on_start=change_marker))
        summary = json.loads(saved)
        self.assertEqual(code, check.EXIT_CLEANUP_FAILED)
        self.assertEqual(summary["result"], "cleanup_failed")
        self.assertEqual(summary["connection"]["result"], "passed")
        self.assertEqual(summary["cleanup"]["problem"], "cleanup_marker_mismatch")
        self.assertEqual(len(self.new_folders()), 1, "the folder must be left in place")
        self.assertIn("cleanup failed", stderr)

    def test_folder_is_not_removed_while_the_server_may_be_running(self):
        with mock.patch.object(check, "check_cleanup_target") as target_check, \
                mock.patch.object(check.shutil, "rmtree") as remove:
            code, _, _, saved = self.run_main(server=fake_server_class(stop_leaves_running=True))
        summary = json.loads(saved)
        self.assertEqual(code, check.EXIT_CLEANUP_FAILED)
        self.assertEqual(summary["cleanup"]["problem"], "server_not_confirmed_stopped")
        self.assertFalse(summary["cleanup"]["server_stopped"])
        target_check.assert_not_called()
        remove.assert_not_called()
        self.assertEqual(len(self.new_folders()), 1)

    def test_stop_error_is_reported_by_type_and_keeps_the_folder(self):
        server = fake_server_class(stop_raises=RuntimeError(f"cannot stop {ADMIN} {PRIVATE_PATH}"))
        code, stdout, stderr, saved = self.run_main(server=server)
        summary = json.loads(saved)
        self.assertEqual(code, check.EXIT_CLEANUP_FAILED)
        self.assertEqual(summary["cleanup"]["stop_error"], "RuntimeError")
        self.assertEqual(len(self.new_folders()), 1)
        self.assert_nothing_secret(stdout, stderr, saved)

    def test_filesystem_error_during_removal_is_reported_safely(self):
        def failing_rmtree(path, *args, **kwargs):
            raise PermissionError(13, f"Permission denied: {path} {PRIVATE_PATH}")

        with mock.patch.object(check.shutil, "rmtree", failing_rmtree):
            code, stdout, stderr, saved = self.run_main()
        summary = json.loads(saved)
        self.assertEqual(code, check.EXIT_CLEANUP_FAILED)
        self.assertEqual(summary["cleanup"]["problem"], "remove_failed")
        self.assertEqual(summary["cleanup"]["errno"], "EACCES")
        self.assertEqual(summary["connection"]["result"], "passed")
        self.assert_nothing_secret(stdout, stderr, saved)

    def test_keep_preserves_the_stopped_servers_folder(self):
        code, _, _, saved = self.run_main("--keep")
        summary = json.loads(saved)
        self.assertEqual(code, check.EXIT_PASSED)
        self.assertEqual(summary["cleanup"], {"result": "ok", "server_stopped": True, "temporary_folder": "kept"})
        self.assertEqual(len(self.new_folders()), 1)

    def test_keep_still_fails_if_the_server_is_not_stopped(self):
        code, _, _, saved = self.run_main("--keep", server=fake_server_class(stop_leaves_running=True))
        self.assertEqual(code, check.EXIT_CLEANUP_FAILED)
        self.assertEqual(json.loads(saved)["cleanup"]["problem"], "server_not_confirmed_stopped")

    def test_closed_port_control_taken_after_preflight_is_not_contacted(self):
        port = free_port_pair()
        listener = socket.socket()
        fides = mock.Mock(side_effect=AssertionError("Fides must not run"))

        def occupy_control_port(layout):
            if listener.getsockname()[1] == 0:  # first start only
                listener.bind(("127.0.0.1", port + 1))
                listener.listen(1)
                listener.setblocking(False)

        try:
            code, _, _, saved = self.run_main(server=fake_server_class(on_start=occupy_control_port),
                                              fides=fides, port=port)
            summary = json.loads(saved)
            self.assertEqual(code, check.EXIT_NOT_TESTED)
            self.assertEqual(summary["connection"]["error"]["code"], "closed_port_control_unavailable")
            fides.assert_not_called()
            self.assertFalse(received_connection(listener))
        finally:
            listener.close()


class MainRefusalTests(unittest.TestCase):
    """Refusals happen before any folder is created or mysqld is started."""

    def run_main(self, *argv):
        stderr = io.StringIO()
        before = set(Path(tempfile.gettempdir()).glob(check.WORKDIR_PREFIX + "*"))
        with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(io.StringIO()):
            code = check.main(list(argv))
        after = set(Path(tempfile.gettempdir()).glob(check.WORKDIR_PREFIX + "*"))
        self.assertEqual(before, after, "a temporary folder was created")
        return code, stderr.getvalue()

    def test_refuses_default_mysql_port(self):
        code, message = self.run_main("--mysqld", sys.executable, "--port", "3306")
        self.assertEqual(code, check.EXIT_REFUSED)
        self.assertIn("refused: port_reserved", message)

    def test_refuses_missing_mysqld(self):
        code, message = self.run_main("--mysqld", "/nonexistent/mysqld")
        self.assertEqual(code, check.EXIT_REFUSED)
        self.assertIn("mysqld_not_executable", message)

    def test_refuses_existing_output(self):
        with tempfile.NamedTemporaryFile() as existing:
            code, message = self.run_main("--mysqld", sys.executable, "--output", existing.name)
        self.assertEqual(code, check.EXIT_REFUSED)
        self.assertNotIn(existing.name, message)

    def test_refuses_busy_port_without_connecting_to_it(self):
        with contextlib.closing(listening_socket()) as server:
            port = server.getsockname()[1]
            code, message = self.run_main("--mysqld", sys.executable, "--port", str(port))
            self.assertFalse(received_connection(server))
        self.assertEqual(code, check.EXIT_REFUSED)
        self.assertIn("refused: port_", message)

    def test_refuses_out_of_range_timeout(self):
        code, _ = self.run_main("--mysqld", sys.executable, "--timeout", "0")
        self.assertEqual(code, check.EXIT_REFUSED)


if __name__ == "__main__":
    unittest.main()
