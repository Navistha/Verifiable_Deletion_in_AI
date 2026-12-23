"""Write-once JSON registry of synthetic canaries (registry v0), with a small command line.

A registry is one seeded canary set. Save it before anything is uploaded, then reuse the
same file for every tool (native deletion, Fides, the bus) so each recreates the same
baseline. The file is never changed after it is written; later facts such as vendor
document IDs belong in separate append-only records.

This is an internal ML 1 format, not Contract 6. Markers are private: never commit, paste
or log them. Commands print counts and hashes only.

Usage from the repository root:
  python3.11 ml/apps-audit/canaries/registry.py create --seed 20261223 --name w2-example
  python3.11 ml/apps-audit/canaries/registry.py verify shared/ml1/canaries/w2-example.json

Python 3.11 standard library only; macOS or Linux (file locking uses fcntl).
"""
from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime as dt
import errno
import fcntl
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import uuid
from collections.abc import Iterator, Sequence
from pathlib import Path

import generator
from generator import CanaryCollisionError, Canary

FORMAT = "ml1-canary-registry"
SCHEMA_VERSION = 1
REPO_ROOT = Path(__file__).resolve().parents[3]
# Inside the repository, registries may only live in the ignored ML 1 data folder.
ALLOWED_REPO_AREA = REPO_ROOT / "shared" / "ml1"
DEFAULT_ROOT = ALLOWED_REPO_AREA / "canaries"
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
TIMESTAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
SHA256_RE = re.compile(r"[0-9a-f]{64}")
TOP_LEVEL_KEYS = ("format", "schema_version", "generator", "name", "seed", "counts", "created_at",
                  "records_sha256", "records")
RECORD_KEYS = tuple(field.name for field in dataclasses.fields(Canary))
MAX_REGISTRY_BYTES = 8 * 2**20
LOCK_FILE = ".registry.lock"
LOCK_TIMEOUT_S = 10.0


class RegistryError(Exception):
    """The registry could not be created, read or trusted. Messages never contain markers."""


class RegistryFormatError(RegistryError):
    """The file is not a valid registry of this format."""


class RegistryExistsError(RegistryError):
    """A registry with this name already exists; it is never overwritten."""


class RegistryBusyError(RegistryError):
    """Another process held the registry folder lock for too long."""


class RegistryUnconfirmedError(RegistryError):
    """The registry was published complete, but flushing its folder failed, so durability is unconfirmed."""


def errno_name(exc: OSError) -> str:
    return errno.errorcode.get(exc.errno, "unknown") if exc.errno else type(exc).__name__


def records_sha256(records: list[dict[str, object]]) -> str:
    canonical = json.dumps(records, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def build_registry(name: str, seed: int, canaries: list[Canary], created_at: dt.datetime) -> dict[str, object]:
    records = [canary.to_dict() for canary in canaries]
    return {
        "format": FORMAT,
        "schema_version": SCHEMA_VERSION,
        "generator": generator.GENERATOR,
        "name": name,
        "seed": seed,
        "counts": {kind: sum(1 for c in canaries if c.kind == kind) for kind in generator.KINDS},
        "created_at": created_at.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "records_sha256": records_sha256(records),
        "records": records,
    }


def render(document: dict[str, object]) -> str:
    return json.dumps(document, indent=2, ensure_ascii=True, allow_nan=False) + "\n"


# --- validation -------------------------------------------------------------------------

def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _require(condition: bool, problem: str) -> None:
    if not condition:
        raise RegistryFormatError(problem)


def _is_v5_uuid(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        return False
    return str(parsed) == value and parsed.version == 5


def _record_to_canary(record: object, position: int) -> Canary:
    where = f"record {position}"
    _require(isinstance(record, dict), f"{where} is not an object")
    _require(tuple(sorted(record)) == tuple(sorted(RECORD_KEYS)), f"{where} has missing or unknown fields")
    _require(record["kind"] in generator.KINDS, f"{where} has an unknown kind")
    _require(_is_int(record["index"]) and record["index"] >= 0, f"{where} has an invalid index")
    for field in ("canary_id", "synthetic_user_id", "synthetic_document_id"):
        _require(_is_v5_uuid(record[field]), f"{where} has an invalid {field}")
    marker = record["marker"]
    _require(isinstance(marker, str) and generator.MARKER_RE.fullmatch(marker) is not None,
             f"{where} has an invalid marker")
    _require(record["marker_sha256"] == generator.sha256_text(marker), f"{where} marker_sha256 does not match its marker")
    _require(record["plant"] is (record["kind"] != "negative_control"),
             f"{where} plant flag is wrong for its kind (negative controls are never planted)")
    return Canary(**record)


def validate_registry(document: object) -> list[Canary]:
    """Check structure, types, hashes, counts and uniqueness. Returns the canaries."""
    _require(isinstance(document, dict), "the registry is not a JSON object")
    _require(tuple(sorted(document)) == tuple(sorted(TOP_LEVEL_KEYS)), "the registry has missing or unknown fields")
    _require(document["format"] == FORMAT, "this is not an ML 1 canary registry")
    _require(_is_int(document["schema_version"]) and document["schema_version"] == SCHEMA_VERSION,
             f"unsupported schema_version (this code reads {SCHEMA_VERSION})")
    _require(document["generator"] == generator.GENERATOR, f"unsupported generator (this code knows {generator.GENERATOR})")
    _require(isinstance(document["name"], str) and NAME_RE.fullmatch(document["name"]) is not None, "invalid name")
    try:
        generator.validate_seed(document["seed"])
    except ValueError as exc:
        raise RegistryFormatError(str(exc)) from None
    _require(isinstance(document["created_at"], str) and TIMESTAMP_RE.fullmatch(document["created_at"]) is not None,
             "created_at is not a UTC timestamp like 2026-12-23T10:00:00Z")
    counts = document["counts"]
    _require(isinstance(counts, dict) and tuple(sorted(counts)) == tuple(sorted(generator.KINDS)),
             "counts must name exactly target, retained and negative_control")
    for kind in generator.KINDS:
        try:
            generator.validate_count(counts[kind], kind)
        except ValueError as exc:
            raise RegistryFormatError(str(exc)) from None
    records = document["records"]
    _require(isinstance(records, list), "records is not a list")
    canaries = [_record_to_canary(record, position) for position, record in enumerate(records)]
    expected_order = [(kind, index) for kind in generator.KINDS for index in range(counts[kind])]
    _require([(c.kind, c.index) for c in canaries] == expected_order,
             "records do not match counts (expected targets, retained, negative controls, each numbered from 0)")
    try:
        generator.check_unique(canaries)
    except CanaryCollisionError as exc:
        raise RegistryFormatError(str(exc)) from None
    _require(isinstance(document["records_sha256"], str) and SHA256_RE.fullmatch(document["records_sha256"]) is not None
             and document["records_sha256"] == records_sha256(records), "records_sha256 does not match the records")
    return canaries


def verify_registry(document: object) -> list[Canary]:
    """Validate, then check that the seed reproduces exactly these canaries."""
    canaries = validate_registry(document)
    counts = document["counts"]
    expected = generator.generate(document["seed"], counts["target"], counts["retained"], counts["negative_control"])
    _require(canaries == expected, "the records are not what this seed reproduces")
    return canaries


def _reject_constant(token: str) -> None:
    raise ValueError(f"non-finite number {token}")


def read_document(path: Path) -> object:
    """Read and parse one file without validating it. Size is bounded; NaN and Infinity are refused."""
    try:
        size = path.stat().st_size
        if size > MAX_REGISTRY_BYTES:
            raise RegistryFormatError(f"{path.name} is larger than {MAX_REGISTRY_BYTES} bytes")
        text = path.read_bytes().decode("utf-8")
    except OSError as exc:
        raise RegistryError(f"cannot read {path.name} ({errno_name(exc)})") from None
    except UnicodeDecodeError:
        raise RegistryFormatError(f"{path.name} is not UTF-8 text") from None
    try:
        document = json.loads(text, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise RegistryFormatError(f"{path.name} is not valid JSON") from None
    return document


def load_registry(path: Path) -> dict[str, object]:
    """Read one registry file and validate it."""
    document = read_document(path)
    validate_registry(document)
    return document


def plantable(document: dict[str, object]) -> list[Canary]:
    """The canaries that may be sent to an app: targets and retained, never negative controls.

    The document must also be what its seed reproduces, so edited kinds or markers are refused.
    """
    return [canary for canary in verify_registry(document) if canary.plant]


def load_plantable(path: Path) -> list[Canary]:
    """Markers for upload come only from a registry already saved on disk (recorded before upload)."""
    return plantable(load_registry(path))


# --- saving -----------------------------------------------------------------------------

def check_root(root: Path) -> Path:
    """Resolve the registry folder. Inside the repository it must be under shared/ml1 (ignored by Git)."""
    resolved = root.resolve()
    if resolved.is_relative_to(REPO_ROOT) and not resolved.is_relative_to(ALLOWED_REPO_AREA):
        raise RegistryError("inside the repository, registries may only be saved under shared/ml1/ (ignored by Git)")
    return resolved


@contextlib.contextmanager
def registry_lock(root: Path, timeout_s: float = LOCK_TIMEOUT_S) -> Iterator[None]:
    """Hold an exclusive lock on the folder so collision checks and saving cannot interleave."""
    fd = os.open(root / LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise RegistryBusyError(f"another process kept the registry folder locked for {timeout_s:g} s") from None
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)  # closing the descriptor releases the lock


def check_against_existing(root: Path, canaries: list[Canary]) -> None:
    """Reject the new set if any identifier or marker is already in another registry in this folder."""
    new_values = {getattr(c, field): field for c in canaries for field in generator.ID_FIELDS}
    for path in sorted(root.glob("*.json")):
        try:
            existing = validate_registry(read_document(path))
        except RegistryError as exc:
            raise RegistryError(f"cannot check for collisions because {path.name} is not a valid registry: {exc}") from None
        for canary in existing:
            for field in generator.ID_FIELDS:
                if getattr(canary, field) in new_values:
                    raise CanaryCollisionError(
                        f"a {field} is already used in {path.name}; reuse that registry for every tool "
                        "instead of creating a copy, or choose another seed"
                    )


def _fsync_folder(folder: Path) -> None:
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_once(target: Path, text: str) -> None:
    """Publish complete bytes under a new name, durably, without ever replacing a file.

    The data goes to a private temporary file in the same folder and is flushed to disk.
    os.link then gives it its final name and fails if that name exists, so a reader sees
    either nothing or the whole file. The folder is flushed too, so the new name survives
    a crash. The temporary name is always removed. If only the folder flush fails, the
    complete file stays published and RegistryUnconfirmedError says so.
    """
    fd, temp_name = tempfile.mkstemp(prefix=f".{target.stem}.", suffix=".tmp", dir=target.parent)
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temp, target)
        except FileExistsError:
            raise RegistryExistsError(f"{target.name} already exists; registries are never overwritten") from None
        try:
            _fsync_folder(target.parent)
        except OSError as exc:
            raise RegistryUnconfirmedError(
                f"{target.name} was published complete, but durability could not be confirmed because flushing "
                f"its folder failed ({errno_name(exc)}); run verify on it before retrying, and reuse it if it is valid"
            ) from None
    finally:
        temp.unlink(missing_ok=True)


def create_registry(root: Path, name: str, seed: int, targets: int = 1, retained: int = 1,
                    negative_controls: int = 1, now: dt.datetime | None = None,
                    lock_timeout_s: float = LOCK_TIMEOUT_S) -> Path:
    """Generate a canary set and save it as <root>/<name>.json. Returns the path once it is durable."""
    if not isinstance(name, str) or NAME_RE.fullmatch(name) is None:
        raise ValueError("name must be 1-63 lowercase letters, digits or hyphens, starting with a letter or digit")
    canaries = generator.generate(seed, targets, retained, negative_controls)
    folder = check_root(root)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{name}.json"
    created_at = now or dt.datetime.now(dt.timezone.utc)
    with registry_lock(folder, lock_timeout_s):
        if target.exists() or target.is_symlink():
            raise RegistryExistsError(f"{target.name} already exists; registries are never overwritten")
        check_against_existing(folder, canaries)
        write_once(target, render(build_registry(name, seed, canaries, created_at)))
    return target


# --- command line -----------------------------------------------------------------------

def _display(path: Path) -> str:
    resolved = path.resolve()
    return str(resolved.relative_to(REPO_ROOT)) if resolved.is_relative_to(REPO_ROOT) else str(path)


def _summary(document: dict[str, object]) -> str:
    counts = document["counts"]
    return (f"{counts['target']} target, {counts['retained']} retained, "
            f"{counts['negative_control']} negative control (seed {document['seed']}, {document['generator']})")


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Create or verify a write-once canary registry. Markers are never printed.")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="generate a seeded canary set and save it")
    create.add_argument("--seed", type=int, required=True, help="whole number; record it with the run")
    create.add_argument("--name", help="registry name (default: seed-<seed>)")
    create.add_argument("--targets", type=int, default=1, help="canaries to plant and then delete (default 1)")
    create.add_argument("--retained", type=int, default=1, help="canaries to plant and keep (default 1)")
    create.add_argument("--negative-controls", type=int, default=1, help="canaries never planted (default 1)")
    create.add_argument("--root", type=Path, default=DEFAULT_ROOT,
                        help=f"registry folder (default: {_display(DEFAULT_ROOT)})")
    verify = commands.add_parser("verify", help="check a registry and that its seed reproduces it")
    verify.add_argument("path", type=Path)
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Exit 0 on success. create: 2 refused (bad input, name exists, collision), 3 not saved,
    4 published but durability unconfirmed (verify before retrying). verify: 1 invalid."""
    args = parse_args(argv)
    if args.command == "verify":
        try:
            document = load_registry(args.path)
            verify_registry(document)
        except RegistryError as exc:
            print(f"invalid: {exc}", file=sys.stderr)
            return 1
        print(f"Registry {document['name']} is valid and reproducible: {_summary(document)}")
        print(f"records_sha256 {document['records_sha256']}")
        return 0

    name = args.name if args.name is not None else f"seed-{args.seed}"
    try:
        path = create_registry(args.root, name, args.seed, args.targets, args.retained, args.negative_controls)
    except (ValueError, RegistryExistsError) as exc:  # CanaryCollisionError is a ValueError
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    except RegistryBusyError as exc:
        print(f"not saved: {exc}", file=sys.stderr)
        return 3
    except RegistryUnconfirmedError as exc:
        print(f"published, durability unconfirmed: {exc}", file=sys.stderr)
        return 4
    except RegistryError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"not saved: {errno_name(exc)}; no partial registry was left", file=sys.stderr)
        return 3
    document = load_registry(path)
    print(f"Saved registry {name}: {_summary(document)}")
    print(f"path {_display(path)}")
    print(f"records_sha256 {document['records_sha256']}")
    print("Markers are private: do not commit, paste or log them.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
