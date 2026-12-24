"""Check that Fides can connect to MySQL, using a throwaway local MySQL server.

Run it with the Python of the isolated Fides environment, from the repository root:

    ~/.venvs/ml1-fides-2.86.2/bin/python scripts/ml1/fides_mysql_check.py

The script starts a temporary mysqld from an existing binary. The server gets its own data folder,
socket, PID file, option file and a non-default port bound to 127.0.0.1. It never reads the user's
MySQL option files and stops only the process it started. Port checks only bind a fresh socket; they
never connect to an existing service. The temporary folder is deleted only after the server is
confirmed stopped and the marker written there by this run is found.

The administrator account gets a random password while the server accepts socket connections only.
TCP is enabled afterwards, and the server's identity is checked before Fides runs its real
connection test (`MySQLConnector.test_connection`, which runs `select 1`). No data is changed and
no deletion or erasure is attempted.

Passwords exist only in memory. Errors are reported as fixed codes and exception type names, never as
exception messages. Nothing is printed or saved if it contains a password or a private path.
"""
from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime as dt
import errno
import io
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

TOOL = "ml1-fides-mysql-check"
SCHEMA_VERSION = 2  # 2: separate connection and cleanup outcomes; errors as codes and type names only
DEFAULT_MYSQLD = "/opt/homebrew/bin/mysqld"
DEFAULT_PORT = 13306
RESERVED_PORTS = frozenset({3306, 33060, 33062})  # MySQL classic, X Protocol and admin defaults
WORKDIR_PREFIX = "ml1-fides-mysql-"
MARKER_NAME = ".ml1-fides-mysql-check"
DATABASE = "ml1_fides_probe"
PROBE_USER = "ml1_fides_probe"
LOOPBACK = "127.0.0.1"
TLS_MODES = ("default", "required", "disabled", "empty")  # how Fides' ssl_mode secret is set

EXIT_PASSED = 0
EXIT_FAILED = 1
EXIT_REFUSED = 2
EXIT_NOT_TESTED = 3
EXIT_CLEANUP_FAILED = 4
EXIT_OUTPUT_WITHHELD = 5

CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
TYPE_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")


def _safe_details(details: Iterable[object]) -> list[str | int]:
    safe: list[str | int] = []
    for item in details:
        if isinstance(item, int) and not isinstance(item, bool):
            safe.append(item)
        elif isinstance(item, str) and CODE_RE.fullmatch(item):
            safe.append(item)
        else:
            safe.append("invalid_detail")
    return safe


class CodedError(Exception):
    """An error described only by a fixed code and details that are codes or integers, never free text."""

    def __init__(self, code: str, *details: object) -> None:
        self.code = code if isinstance(code, str) and CODE_RE.fullmatch(code) else "invalid_code"
        self.details = _safe_details(details)
        super().__init__(self.code)

    def describe(self) -> str:
        return " ".join([self.code, *map(str, self.details)])


class CheckError(CodedError):
    """The temporary server could not be set up, verified or cleaned up."""


class UsageError(CodedError):
    """Invalid arguments or an unsafe starting state; nothing was started."""


def safe_type_name(exc: BaseException) -> str:
    """The exception's class name if it is a plain identifier. The message is never used."""
    name = type(exc).__name__
    return name if TYPE_NAME_RE.fullmatch(name) else "Exception"


def errno_name(exc: OSError) -> str:
    return errno.errorcode.get(exc.errno, "unknown") if isinstance(exc.errno, int) else "unknown"


@dataclasses.dataclass(frozen=True)
class Layout:
    """Paths of one temporary server. Everything lives inside `workdir`."""

    workdir: Path

    @property
    def datadir(self) -> Path:
        return self.workdir / "data"

    @property
    def socket(self) -> Path:
        return self.workdir / "s.sock"

    @property
    def pid_file(self) -> Path:
        return self.workdir / "mysqld.pid"

    @property
    def options(self) -> Path:
        return self.workdir / "my.cnf"

    @property
    def error_log(self) -> Path:
        return self.workdir / "mysqld.err"

    @property
    def marker(self) -> Path:
        return self.workdir / MARKER_NAME


def validate_port(port: object) -> int:
    if isinstance(port, bool) or not isinstance(port, int):
        raise UsageError("port_not_integer")
    if not 1024 <= port <= 65534:
        raise UsageError("port_out_of_range")
    if port in RESERVED_PORTS or port + 1 in RESERVED_PORTS:
        raise UsageError("port_reserved")  # port and port + 1 must avoid 3306, 33060 and 33062
    return port


def port_is_free(port: int) -> bool:
    """True if a fresh socket can bind the port on 127.0.0.1 and on all addresses.

    Only binds and closes; it never connects, so an existing listener receives nothing. The bind uses
    no SO_REUSEADDR, so it fails while any socket holds the port. A port still in TIME_WAIT may also
    count as unavailable, which errs on the safe side.
    """
    for address in (LOOPBACK, "0.0.0.0"):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind((address, port))
            except OSError:
                return False
    return True


def render_options(layout: Layout, port: int, networking: bool) -> str:
    """Option file for the temporary server. Passed with --defaults-file, so no other file is read."""
    lines = [
        "[mysqld]",
        f"datadir={layout.datadir}",
        f"socket={layout.socket}",
        f"pid-file={layout.pid_file}",
        f"log-error={layout.error_log}",
        f"port={port}",
        f"bind-address={LOOPBACK}",
        "mysqlx=OFF",
        "skip-log-bin",
        "performance_schema=OFF",
        "innodb_redo_log_capacity=8M",
        "local_infile=OFF",
    ]
    if not networking:
        lines.append("skip-networking=ON")
    return "\n".join(lines) + "\n"


def read_server_uuid(datadir: Path) -> str:
    """The server UUID that mysqld wrote into auto.cnf when the data folder was initialized."""
    for line in (datadir / "auto.cnf").read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        if key.strip() == "server-uuid" and value.strip():
            return value.strip()
    raise CheckError("server_uuid_missing")


def identity_problems(observed: dict[str, Any], layout: Layout, server_uuid: str,
                      port: int | None) -> list[str]:
    """Compare what the server reports about itself with the temporary server we created."""
    problems = []
    if Path(str(observed.get("datadir", ""))).resolve() != layout.datadir.resolve():
        problems.append("datadir_differs")
    if observed.get("server_uuid") != server_uuid:
        problems.append("server_uuid_differs")
    if Path(str(observed.get("socket", ""))).resolve() != layout.socket.resolve():
        problems.append("socket_differs")
    if port is None:
        if str(observed.get("skip_networking")) not in ("1", "ON"):
            problems.append("networking_enabled_before_securing")
    else:
        if str(observed.get("skip_networking")) not in ("0", "OFF"):
            problems.append("networking_disabled")
        try:
            observed_port = int(observed.get("port", -1))
        except (TypeError, ValueError):
            observed_port = -1
        if observed_port != port:
            problems.append("port_differs")
        if observed.get("bind_address") != LOOPBACK:
            problems.append("bind_address_not_loopback")
    return problems


def check_cleanup_target(workdir: Path, token: str) -> None:
    """Refuse to delete anything except the temporary folder this run created."""
    temp_root = Path(tempfile.gettempdir()).resolve()
    if workdir.is_symlink() or not workdir.is_dir():
        raise CheckError("cleanup_not_a_real_folder")
    resolved = workdir.resolve()
    if resolved.parent != temp_root or not resolved.name.startswith(WORKDIR_PREFIX):
        raise CheckError("cleanup_not_this_tool")
    marker = resolved / MARKER_NAME
    if marker.is_symlink() or not marker.is_file() or marker.read_text(encoding="utf-8") != token:
        raise CheckError("cleanup_marker_mismatch")


def disk_free_gib(path: Path) -> float:
    return round(shutil.disk_usage(path).free / 1024**3, 2)


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def display_path(path: str) -> str:
    """Show a path under the home folder as ~/..., so the summary carries no user name."""
    home = str(Path.home())
    if len(home) > 1 and (path == home or path.startswith(home + os.sep)):
        return "~" + path[len(home):]
    return path


def private_paths(workdir: Path) -> list[str]:
    paths = [str(workdir), str(workdir.resolve())]
    home = str(Path.home())
    if len(home) > 1:
        paths.append(home)
    return paths


def leaks(text: str, credentials: Iterable[str], paths: Iterable[str]) -> bool:
    """True if `text` contains a credential, or one of `paths` as a whole path component."""
    if any(value and value in text for value in credentials):
        return True
    return any(re.search(re.escape(path) + r"(?![A-Za-z0-9._-])", text) for path in paths if path)


def _flush(streams: Iterable[Any]) -> None:
    for stream in streams:
        if stream is None:
            continue
        try:
            stream.flush()
        except (OSError, ValueError):
            pass


@contextlib.contextmanager
def quiet_output() -> Iterator[None]:
    """Discard third-party output at the Python and the file-descriptor level.

    Fides logs warnings that include local file paths to standard output. Discarding them keeps
    standard output for the JSON summary and keeps those paths out of it.
    """
    streams = (sys.stdout, sys.stderr, sys.__stdout__, sys.__stderr__)
    _flush(streams)
    saved = (os.dup(1), os.dup(2))
    devnull = os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(devnull, 1)
        os.dup2(devnull, 2)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            try:
                yield
            finally:
                _flush(streams)
    finally:
        os.dup2(saved[0], 1)
        os.dup2(saved[1], 2)
        for fd in (*saved, devnull):
            os.close(fd)


class TemporaryServer:
    """One mysqld process started by this script, and only that process."""

    def __init__(self, mysqld: str, layout: Layout, port: int, timeout_s: float) -> None:
        self.mysqld, self.layout, self.port, self.timeout_s = mysqld, layout, port, timeout_s
        self.process: subprocess.Popen[bytes] | None = None

    def _env(self) -> dict[str, str]:
        return {k: v for k, v in os.environ.items() if not k.startswith("MYSQL")}

    def write_options(self, networking: bool) -> None:
        self.layout.options.write_text(render_options(self.layout, self.port, networking), encoding="utf-8")
        self.layout.options.chmod(0o600)

    def initialize(self) -> None:
        result = subprocess.run([self.mysqld, f"--defaults-file={self.layout.options}", "--initialize-insecure"],
                                env=self._env(), capture_output=True, timeout=self.timeout_s, check=False)
        if result.returncode != 0:
            raise CheckError("initialize_failed", result.returncode)

    def start(self) -> None:
        self.process = subprocess.Popen([self.mysqld, f"--defaults-file={self.layout.options}"], env=self._env(),
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + self.timeout_s
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise CheckError("server_exited_early", self.process.returncode)
            if self.layout.socket.exists() and self.layout.pid_file.exists():
                pid_text = self.layout.pid_file.read_text(encoding="utf-8").strip()
                if pid_text and pid_text != str(self.process.pid):
                    raise CheckError("pid_file_mismatch")
                if pid_text and socket_accepts(self.layout.socket):
                    return
            time.sleep(0.2)
        raise CheckError("server_not_ready")

    def stop(self, admin_password: str | None) -> None:
        """Stop our own process: SHUTDOWN over our socket, then terminate the child if needed."""
        if self.process is None or self.process.poll() is not None:
            return
        try:
            connection = connect_socket(self.layout, admin_password)
            with connection.cursor() as cursor:
                cursor.execute("SHUTDOWN")
            connection.close()
        except Exception:  # noqa: BLE001 - fall back to signalling our own child below
            pass
        try:
            self.process.wait(timeout=self.timeout_s)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=10)

    def confirmed_stopped(self) -> bool:
        """True only if our child has exited (or never started) and our own socket accepts nothing."""
        if self.process is not None and self.process.poll() is None:
            return False
        return not (self.layout.socket.exists() and socket_accepts(self.layout.socket))


def socket_accepts(path: Path) -> bool:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.settimeout(1.0)
        return probe.connect_ex(str(path)) == 0


def connect_socket(layout: Layout, password: str | None) -> Any:
    import pymysql  # available in the Fides environment

    return pymysql.connect(unix_socket=str(layout.socket), user="root", password=password or "",
                           connect_timeout=5, autocommit=True)


def server_identity(connection: Any) -> dict[str, Any]:
    with connection.cursor() as cursor:
        cursor.execute("SELECT @@datadir, @@server_uuid, @@socket, @@skip_networking, @@port, @@bind_address, VERSION()")
        row = cursor.fetchone()
    keys = ("datadir", "server_uuid", "socket", "skip_networking", "port", "bind_address", "version")
    return dict(zip(keys, row))


def secure_server(connection: Any, admin_password: str, probe_password: str) -> str:
    """Give root a password and create the dedicated probe user. Returns the probe user's auth plugin."""
    with connection.cursor() as cursor:
        cursor.execute("ALTER USER 'root'@'localhost' IDENTIFIED BY %s", (admin_password,))
        cursor.execute(f"CREATE DATABASE `{DATABASE}`")
        cursor.execute(f"CREATE USER '{PROBE_USER}'@'{LOOPBACK}' IDENTIFIED BY %s", (probe_password,))
        cursor.execute(f"GRANT SELECT ON `{DATABASE}`.* TO '{PROBE_USER}'@'{LOOPBACK}'")
        cursor.execute("SELECT plugin FROM mysql.user WHERE user = %s AND host = %s", (PROBE_USER, LOOPBACK))
        return str(cursor.fetchone()[0])


def tcp_server_uuid(port: int, password: str) -> str:
    import pymysql

    connection = pymysql.connect(host=LOOPBACK, port=port, user=PROBE_USER, password=password,
                                 database=DATABASE, connect_timeout=5)
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT @@server_uuid")
            return str(cursor.fetchone()[0])
    finally:
        connection.close()


def run_fides_tests(port: int, closed_port: int, password: str) -> list[dict[str, Any]]:
    """Fides' own MySQL connection test for each ssl_mode setting, plus controls that must fail.

    Only checks that each setting is accepted and the connection test succeeds. It does not evaluate
    whether encryption is used or enforced. Each outcome is a status value or an exception type name.
    """
    import fides.api.db.base  # noqa: F401 - registers every Fides model, as the Fides worker does
    from fides.api.models.connectionconfig import AccessLevel, ConnectionConfig, ConnectionType
    from fides.api.service.connectors import get_connector

    def connector(secrets_: dict[str, Any]) -> Any:
        config = ConnectionConfig(key="ml1_fides_probe", connection_type=ConnectionType.mysql,
                                  access=AccessLevel.read, secrets=secrets_)
        return get_connector(config)

    base = {"host": LOOPBACK, "port": port, "username": PROBE_USER, "password": password, "dbname": DATABASE}
    cases: list[tuple[str, dict[str, Any], str]] = []
    for mode in TLS_MODES:
        secrets_ = dict(base)
        if mode == "empty":
            secrets_["ssl_mode"] = ""
        elif mode != "default":
            secrets_["ssl_mode"] = mode
        cases.append((f"connect_ssl_mode_{mode}", secrets_, "succeeded"))
    cases.append(("control_wrong_password", {**base, "password": password + "x"}, "ConnectionException"))
    cases.append(("control_closed_port", {**base, "port": closed_port}, "ConnectionException"))

    results = []
    for name, secrets_, expected in cases:
        item: dict[str, Any] = {"name": name, "expected": expected}
        conn = connector(secrets_)
        started = time.monotonic()
        try:
            status = getattr(conn.test_connection(), "value", None)
            item["observed"] = status if isinstance(status, str) and CODE_RE.fullmatch(status) else "unexpected_status"
        except Exception as exc:  # noqa: BLE001 - the exception type is the observation; its message is not kept
            item["observed"] = safe_type_name(exc)
        item["seconds"] = round(time.monotonic() - started, 3)
        item["passed"] = item["observed"] == expected
        results.append(item)
    return results


def package_versions() -> dict[str, str]:
    import importlib.metadata as metadata
    import platform

    versions = {"python": platform.python_version(), "machine": platform.machine()}
    for name in ("ethyca-fides", "sqlalchemy", "pymysql", "cryptography"):
        versions[name] = metadata.version(name)
    return versions


def clean_up(server: Any, admin_password: str | None, workdir: Path, token: str, keep: bool) -> dict[str, Any]:
    """Stop the owned server, then remove the temporary folder only if that is confirmed safe."""
    outcome: dict[str, Any] = {"result": "failed", "server_stopped": False, "temporary_folder": "not_removed"}
    try:
        server.stop(admin_password)
    except Exception as exc:  # noqa: BLE001 - reported by type only
        outcome["stop_error"] = safe_type_name(exc)
    try:
        outcome["server_stopped"] = server.confirmed_stopped() is True
    except Exception as exc:  # noqa: BLE001 - an unverifiable stop counts as not stopped
        outcome["stop_check_error"] = safe_type_name(exc)
    if not outcome["server_stopped"]:
        outcome["problem"] = "server_not_confirmed_stopped"
        return outcome
    if keep:
        outcome.update(result="ok", temporary_folder="kept")
        return outcome
    try:
        check_cleanup_target(workdir, token)
    except CheckError as exc:
        outcome["problem"] = exc.code
        return outcome
    except OSError as exc:
        outcome.update(problem="cleanup_check_failed", errno=errno_name(exc))
        return outcome
    try:
        shutil.rmtree(workdir)
    except OSError as exc:
        outcome.update(problem="remove_failed", errno=errno_name(exc))
        return outcome
    outcome.update(result="ok", temporary_folder="removed")
    return outcome


def describe_error(error: dict[str, Any]) -> str:
    if error.get("kind") == "check":
        return " ".join(["stage=" + error["stage"], "code=" + error["code"], *map(str, error["details"])])
    return f"stage={error['stage']} unexpected={error['type']}"


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mysqld", default=DEFAULT_MYSQLD, help=f"mysqld binary (default {DEFAULT_MYSQLD})")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help=f"loopback port for the temporary server; port + 1 must be free too (default {DEFAULT_PORT})")
    parser.add_argument("--output", type=Path, help="also save the JSON summary here; never overwrites")
    parser.add_argument("--timeout", type=float, default=120.0, help="seconds to wait for mysqld steps (default 120)")
    parser.add_argument("--keep", action="store_true", help="keep the stopped server's temporary folder for debugging")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        port = validate_port(args.port)
        if not 1 <= args.timeout <= 3600:
            raise UsageError("timeout_out_of_range")
        if not (Path(args.mysqld).is_file() and os.access(args.mysqld, os.X_OK)):
            raise UsageError("mysqld_not_executable")
        if args.output is not None and (args.output.exists() or not args.output.parent.is_dir()):
            raise UsageError("output_exists_or_folder_missing")
        for candidate in (port, port + 1):
            if not port_is_free(candidate):
                raise UsageError("port_unavailable", candidate)
    except UsageError as exc:
        print(f"refused: {exc.describe()}", file=sys.stderr)
        return EXIT_REFUSED
    except (OSError, ValueError) as exc:
        print(f"refused: preflight_failed {safe_type_name(exc)}", file=sys.stderr)
        return EXIT_REFUSED

    summary: dict[str, Any] = {"tool": TOOL, "schema_version": SCHEMA_VERSION, "started_at": utc_now(),
                               "mysqld": display_path(args.mysqld), "port": port, "closed_port_control": port + 1,
                               "disk_free_gib_before": disk_free_gib(Path.cwd())}
    workdir = Path(tempfile.mkdtemp(prefix=WORKDIR_PREFIX))
    workdir.chmod(0o700)
    forbidden_paths = private_paths(workdir)
    token = secrets.token_hex(16)
    layout = Layout(workdir)
    layout.marker.write_text(token, encoding="utf-8")
    admin_password, probe_password = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    server = TemporaryServer(args.mysqld, layout, port, args.timeout)
    admin_secured = False
    connection: dict[str, Any] = {"result": "not_tested"}
    stage = "initialize"
    try:
        server.write_options(networking=False)
        server.initialize()
        server_uuid = read_server_uuid(layout.datadir)
        stage = "start_socket_only"
        server.start()
        stage = "verify_socket_only"
        client = connect_socket(layout, None)
        problems = identity_problems(server_identity(client), layout, server_uuid, port=None)
        if problems:
            raise CheckError("identity_mismatch", *problems)
        stage = "secure"
        summary["probe_user_auth_plugin"] = secure_server(client, admin_password, probe_password)
        admin_secured = True
        client.close()

        stage = "restart_with_tcp"
        server.stop(admin_password)
        server.write_options(networking=True)
        server.start()
        stage = "verify_tcp"
        client = connect_socket(layout, admin_password)
        observed = server_identity(client)
        client.close()
        problems = identity_problems(observed, layout, server_uuid, port=port)
        if problems:
            raise CheckError("identity_mismatch", *problems)
        if tcp_server_uuid(port, probe_password) != server_uuid:
            raise CheckError("tcp_reached_different_server")
        summary["server"] = {"version": observed["version"], "bind_address": observed["bind_address"],
                             "identity_checks": "datadir, socket, server_uuid, port, bind_address and TCP server_uuid matched"}
        summary["versions"] = package_versions()

        stage = "fides_tests"
        if not port_is_free(port + 1):
            raise CheckError("closed_port_control_unavailable", port + 1)
        with quiet_output():
            tests = run_fides_tests(port, port + 1, probe_password)
        summary["tests"] = tests
        connection["result"] = "passed" if tests and all(item["passed"] for item in tests) else "failed"
    except CheckError as exc:
        connection["error"] = {"kind": "check", "stage": stage, "code": exc.code, "details": exc.details}
    except Exception as exc:  # noqa: BLE001 - reported by stage and type only, never by message
        connection["error"] = {"kind": "unexpected", "stage": stage, "type": safe_type_name(exc)}
    finally:
        cleanup = clean_up(server, admin_password if admin_secured else None, workdir, token, keep=args.keep)

    summary["connection"] = connection
    summary["cleanup"] = cleanup
    summary["finished_at"] = utc_now()
    summary["disk_free_gib_after"] = disk_free_gib(Path.cwd())
    if cleanup["result"] != "ok":
        exit_code, result = EXIT_CLEANUP_FAILED, "cleanup_failed"
    elif connection["result"] == "passed":
        exit_code, result = EXIT_PASSED, "passed"
    elif connection["result"] == "failed":
        exit_code, result = EXIT_FAILED, "failed"
    else:
        exit_code, result = EXIT_NOT_TESTED, "not_tested"
    summary["result"] = result

    messages = []
    if "error" in connection:
        messages.append("not tested: " + describe_error(connection["error"]))
    if cleanup["result"] != "ok":
        messages.append(f"cleanup failed: {cleanup.get('problem', 'unknown')}; look for a leftover mysqld "
                        f"or a folder named {WORKDIR_PREFIX}* in the system temporary folder")
    rendered = json.dumps(summary, indent=2, sort_keys=True)
    if leaks(rendered + "\n" + "\n".join(messages), (admin_password, probe_password), forbidden_paths):
        print("output withheld: it contained a credential or a private path", file=sys.stderr)
        return EXIT_OUTPUT_WITHHELD
    for message in messages:
        print(message, file=sys.stderr)
    print(rendered)
    if args.output is not None:
        try:
            with open(args.output, "x", encoding="utf-8") as handle:
                handle.write(rendered + "\n")
        except OSError as exc:
            print(f"output not saved: {errno_name(exc)}", file=sys.stderr)
            return exit_code if exit_code != EXIT_PASSED else EXIT_OUTPUT_WITHHELD
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
