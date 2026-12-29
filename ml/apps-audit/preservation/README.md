# ML 1 offline baseline preservation utilities

[ML 1 · Nehal](../../../docs/ml1/README.md) · [apps-audit](../README.md) · [Matched deletion protocol](../../../docs/ml1/open-webui-matched-deletion-protocol.md)

Offline, Python 3.11 standard-library utilities (P05F1, review round 3 / v4) for creating deterministic filesystem manifests, building uncompressed tar archives without modifying the source tree, defensively validating archives before extraction, restoring into isolated empty directories, and classifying both interior archive-content differences and root-directory equivalence.

> **Scope status (2026-12-29):** Tested against **synthetic temporary fixtures only**. Not yet integrated with Docker, Compose, `openwebui_seed.py`, `openwebui_scan.py`, or `qualify_baseline.py`, and **not** yet executed against real application data or experimental volumes. Internal formats (`ml1-fs-manifest` `schema_version: 2` and `ml1-preservation-comparison` `schema_version: 2`) are local ML1 utilities, not shared Contracts 5 or 6. Earlier unpublished `schema_version: 1` manifests are cleanly rejected with `manifest_schema_unsupported` (exit `2`).

## Modules and how they work together

The toolkit keeps the standalone script layout (`package = false` in [`ml/apps-audit/pyproject.toml`](../pyproject.toml)) and splits responsibilities across four small modules plus tests:

```text
preserve_cli.py  (thin CLI dispatcher, pre-validated disjoint paths, exit codes 0-4, sanitized JSON)
   ├── manifest.py   (walk tree without following symlinks -> ml1-fs-manifest v2 + root_metadata)
   ├── archive.py    (PAX/ustar interior tar create, read-only validate, 3-pass safe extract)
   └── compare.py    (7-way content diff + 5-way ownership + 5-way root_equivalence -> comparison v2)
```

| File | Responsibility | Key guarantees |
| --- | --- | --- |
| [`manifest.py`](manifest.py) | Walks a directory tree with `os.lstat` and `O_NOFOLLOW`, records interior entries separately from `root_metadata` (`mode`, `uid`/`gid`, `mtime`, `fs_info`), computes streamed SHA-256 hashes, validates structural/semantic integrity, and writes atomically (`mkstemp` + `fsync` + `os.link`). | Deterministic sorted entries; `fstat` before/after read + second-pass root and tree fingerprint recheck; never silently reports incomplete evidence as complete; rejects malformed manifests with `PreservationError` and rejects `schema_version: 1`. |
| [`archive.py`](archive.py) | Creates uncompressed tar archives of interior members (`pax` default or `ustar`), validates untrusted archives read-only against `ArchiveLimits`, checks pairwise disjoint paths (`validate_roundtrip_paths`), and extracts member-by-member into an isolated empty directory. | Never calls `tar.extractall()`. Explicit decimal `pax_headers["mtime"]` parsed with `decimal.Decimal`. Refuses overlapping source/archive/restore/report paths before creating outputs. Rechecks both `entries_sha256` and `root_metadata_sha256` after archiving. Preserves restrictive `0700` defaults for newly created destinations without auto-`chmod`/`chown`ing existing directories. |
| [`compare.py`](compare.py) | Compares two `ml1-fs-manifest` v2 documents using strict worst-case precedence, 5-way ownership verification, and 5-way root-directory equivalence, accepting explicit `archive_mtime_precision` provenance (`"ns"` or `"s"`). | Separates `archive_content_equal` (`mandatory_equal`) from `full_volume_equivalence_eligible`; never silently skips `uid`/`gid` or root metadata; rejects operational-vs-sanitized comparisons; always emits `application_equivalence_established: false`; SHA-256-redacts paths and symlink targets by default. |
| [`preserve_cli.py`](preserve_cli.py) | Exposes `manifest`, `archive`, `validate`, `compare`, and `roundtrip` subcommands with upfront path validation, explicit `--require-root-equivalence` gate, sanitized JSON output, and fixed exit codes. | Refuses unsafe paths, overlaps, overwrites, and `validate --require-root-equivalence` without `--expected-manifest` (`exit 2`); separates nested snapshot comparison from top-level `roundtrip` operation eligibility (`full_volume_equivalence_eligible` requires `source_unchanged: true`); runs `deploycheck.assert_clean()` before saving JSON reports (`0o600`). |
| [`test_preservation.py`](test_preservation.py) | 20 synthetic `unittest` cases in isolated temporary directories. | Covers rich trees, Unicode/spaces, empty/binary/read-only files, symlinks, PAX ns vs `ustar` precision loss, CLI `pax`/`ustar` roundtrips, `1.25 MiB` streaming, diffs/redaction, Linux-safe `atime_ns` handling, roundtrip/API path isolation + full-operation source recheck, 11 manifest semantic/integrity rejections, 5-way ownership states, root metadata equivalence/policies/empty roots/v1 rejection, full privacy contract across all artifacts, strict `validate` flag refusal + precedence, `roundtrip` eligibility vs source immutability consistency, FIFO/unreadable fail-closed, no-overwrite, interrupted cleanup, malformed/malicious/truncated tars, and manifest tampering. |

### Reused vs new primitives

- **Reused:** `scanners/snapshot_io.py` (`open_regular_nofollow`, `errno_code`, `short_sha256`) and `deployments/deploycheck.py` (`render_json`, `sanitize_text`, `assert_clean`, `find_repo_root`). Modules locate these siblings via a temporary `sys.path` context manager to stay aligned with `package = false`.
- **Intentionally not reused:** `deploycheck.sha256_file` loads an entire file with `read_bytes()` (unsuitable for large baseline archives), and `openwebui_scan.discover_files` is Open WebUI-specific and skips directories and symlinks.

## Manifest format (`ml1-fs-manifest`, `schema_version: 2`)

- **Schema compatibility:** Bumped from unpublished `schema_version: 1` to `2` to add top-level required `root_metadata` and `root_metadata_sha256`. Any v1 manifest is rejected explicitly with `manifest_schema_unsupported` (exit `2`).
- **Operational vs sanitized report manifests:**
  - `manifest_mode: "operational"` (`paths_redacted: false`, `restorable: complete`): **private evidence** storing exact relative POSIX paths and raw symlink targets needed for archive verification and restoration.
  - `manifest_mode: "sanitized_report"` (`paths_redacted: true`, `restorable: false`): emitted by `manifest --redact-paths`. Hashes entry `path`, symlink `link_target`, and `issue.path_ref` to `sha256:<16-hex>` tokens. Cannot be used for restoration or compared against an `operational` manifest (`manifest_mode_mismatch`, exit `2`). `root_metadata` carries no path strings.
- **Interior mandatory fields (hashed into `entries_sha256`):** `path`, `type` (`file`, `dir`, `symlink`), `size`, `sha256` (64-hex lowercase, streamed), `mode` (4-digit octal), `uid`, `gid` (both non-negative ints or both `null`), `link_target` (non-empty string for symlinks, `null` otherwise), `mtime_s`, `mtime_ns`, and `mtime_precision` (`"ns"` or `"s"`).
- **Separate `root_metadata` object (filesystem manifests; `null` on archive manifests):** `mode`, `uid`, `gid`, `mtime_s`, `mtime_ns`, `mtime_precision`, and `fs_info`. Mandatory fields (`mode`, `uid`, `gid`, `mtime_s`, `mtime_ns`, `mtime_precision`) are hashed into `root_metadata_sha256` when `complete: true` (`null` when incomplete or on archive manifests).
- **Informational metadata (`fs_info`, excluded from digests):** `ino`, `atime_ns`, `ctime_ns`, `dir_size` (non-negative int for filesystem dirs, `null` otherwise), and `nlink`. All five must be `null` on archive manifests.
- **Structural and semantic validation (`validate_manifest_document`):** Enforces strict non-boolean integer `schema_version`, all required top-level/root/summary/entry/`fs_info` keys, mode format, ownership/type nullability, `mtime_ns // 1_000_000_000 == mtime_s`, zero fractional subseconds for `"s"`-precision entries/root, precision consistency, `issue` schema matching `source_kind`, summary counts and `total_file_bytes` matching actual `entries`, `issue_count == len(issues)`, and `complete` consistency with both `entries_sha256` and `root_metadata_sha256`.

## Root directory metadata and experimental equivalence

Archive creation (`create_archive`) archives interior members only, and `extract_archive_safe` creates missing destination directories with restrictive `0700` permissions (never auto-`chmod`/`chown`ing existing source roots, pre-existing destinations, or Docker volumes).

### Alternatives evaluated (design & synthetic analysis)

| Option | Approach | Verdict & rationale |
| --- | --- | --- |
| A. Put root `.` inside `entries` | Hash root inside `entries_sha256` | **Not selected.** Breaks tar-member parity (`validate_archive` skips `.`/`./`), conflates archive content with mount/staging root permissions, and forces either auto-`chmod` or failing routine `0700` staging restores. |
| B. Separate `root_metadata` + separate `root_equivalence` verdict (**Selected**) | Keep `entries_sha256` for interior content; track root `mode`, `uid`/`gid`, `mtime`, and `fs_info` in `root_metadata` (`schema_version: 2`); emit `root_equivalence` and `full_volume_equivalence_eligible` separately | **Selected.** Preserves archive parity and restrictive `0700` defaults, makes root differences impossible to hide, detects root-only edits during `source_unchanged` checks, and gates full-volume equivalence explicitly via `--require-root-equivalence`. |
| C. Exclude root metadata offline; check only at Docker runtime | Leave manifest without root fields until P05F2 | **Not selected.** Leaves offline tools unable to detect root-only permission/ownership changes (`0755` vs `0700`) and splits evidence across unlinked checks. |

### Root policy and `root_equivalence` states

- **Mandatory for `full_volume_equivalence_eligible`:** root `mode` and numeric `uid`/`gid` (plus interior `archive_content_equal: true` and verified ownership).
- **Root timestamp policy:** root `mtime` is recorded **observationally** (`root_mtime_status`: `matched`, `precision_loss`, `different`, or `unavailable`) inside `root_differences.informational`, because extracting interior members into a staging directory updates the parent root directory's `mtime` on POSIX. During **source immutability** checks (`create_archive`, `roundtrip`), root `mtime` **is** checked via `root_metadata_sha256`.
- **Never auto-mutated:** `extract_archive_safe` never runs `chmod` or `chown` on the root destination or source directory. New private destinations default to `0700`.

| `root_equivalence` | Condition | `full_volume_equivalence_eligible` |
| --- | --- | --- |
| `verified_equal` | Both sides supply `root_metadata`, both declare `ownership_supported: true`, and root `mode`, `uid`, and `gid` match. | `true` only if `archive_content_equal` and ownership checks also pass. |
| `verified_different` | Both sides supply `root_metadata` and root `mode`, `uid`, or `gid` differs (`root_differences.mandatory`). | `false` (`--require-root-equivalence` exits `1`). |
| `unsupported` | At least one side declares `ownership_supported: false` with `null` root `uid`/`gid`. | `false` (`--require-root-equivalence` exits `3`). |
| `contradictory` | At least one side declares `ownership_supported: false` while carrying numeric root `uid`/`gid`. | `false` (`--require-root-equivalence` exits `3`; mismatches still listed). |
| `unavailable_or_unverified` | One or both sides lack `root_metadata` (e.g., archive manifest) or comparison short-circuited (`invalid_archive`). | `false` (`--require-root-equivalence` exits `3`). |

*Protocol note:* The published Step D design ([`docs/ml1/open-webui-matched-deletion-protocol.md`](../../../docs/ml1/open-webui-matched-deletion-protocol.md)) is kept unchanged here; when Step F / P05F2 updates it for execution, §3.1 and §3.3 should explicitly distinguish volume-root metadata (`/data` `mode` and numeric `uid`/`gid`) from interior archive members and require `root_equivalence: "verified_equal"` before treating `MC0`/`MD0` as full-volume clones of `M0`.

## Ownership verification policy

`compare_manifests` never skips mandatory interior `uid`/`gid` checks silently. Every report emits `ownership_verification`:

| `ownership_verification` | Condition | Effect on comparison verdict |
| --- | --- | --- |
| `verified_equal` | Both sides declare `ownership_supported: true` and all shared entries match `uid` and `gid`. | Mandatory interior ownership passes. |
| `verified_different` | Both sides declare `ownership_supported: true` and at least one entry differs in `uid` or `gid`. | `confirmed_difference`, `mandatory_equal: false`, exit `1`. |
| `unsupported` | At least one side declares `ownership_supported: false` and carries all-`null` `uid`/`gid`. | `incomplete_verification`, `mandatory_equal: false`, exit `3` (never `verified_equal`). |
| `contradictory` | At least one side declares `ownership_supported: false` while carrying numeric `uid`/`gid` (entries or root). | `incomplete_verification`, `mandatory_equal: false`, exit `3`; numeric mismatches still recorded. |
| `unavailable_or_unverified` | Comparison skipped (`invalid_archive`) or no shared entries existed to compare ownership (e.g., empty roots; empty roots with matching `ownership_supported: true` and `root_equivalence: "verified_equal"` still qualify for `full_volume_equivalence_eligible: true`). | Recorded explicitly in report and `checked.ownership_verification`. |

## Privacy and output contract

The ineffective `archive --show-paths` flag from earlier drafts has been **removed** so callers cannot assume it controls `--manifest-out`. Operational manifests and `.tar` archives are **private evidence** and must remain outside public Git repositories.

| Artifact / stream | Raw paths? | Symlink targets? | File contents? | Privacy flag effect | Public sharing suitability |
| --- | --- | --- | --- | --- | --- |
| **Standard output (`stdout`)** | `manifest`/`archive`: no. `validate`/`compare`/`roundtrip`: only with `--show-paths`. | `manifest`/`archive`: no. Others: only with `--show-paths`. | Never. | `--show-paths` applies to `validate`, `compare`, and `roundtrip` only (removed from `archive`). | Safe without `--show-paths` if numeric metadata/hashes/counts are acceptable. |
| **Standard error (`stderr`)** | Never for handled `PreservationError`; `argparse` echoes invalid flag values only. | Same. | Never. | N/A. | Safe (do not pass sensitive strings as bad CLI values). |
| **Operational manifest** (`manifest` default, `archive --manifest-out`) | **Yes** (`manifest_mode: "operational"`, `restorable: complete`). | **Yes**. | No (hashes/sizes only). | `--redact-paths` applies to `manifest` only; `archive --manifest-out` is always operational. | **No — private evidence only.** |
| **Sanitized manifest** (`manifest --redact-paths`) | **No** (`sha256:<16-hex>`). | **No** (`sha256:<16-hex>`). | No. | `--redact-paths` produces `manifest_mode: "sanitized_report"`, `restorable: false`. | Conditional: only if `--label` is non-sensitive and numeric metadata (`uid`/`gid`/sizes/timestamps) is acceptable. |
| **Archive payload (`.tar`)** | **Yes**. | **Yes**. | **Yes (full bytes)**. | None (unencrypted preservation artifact). | **No — private evidence only.** |
| **Comparison report** (`compare` stdout / `--out`) | Only with `--show-paths`. | Only with `--show-paths`. | No. | Default hashes `path_ref` and symlink `link_target` `left`/`right` to `sha256:<16-hex>`; refuses operational-vs-sanitized (`exit 2`). | Safe without `--show-paths` if numeric metadata/hashes are acceptable. |
| **Validation report** (`validate` stdout / `--out`) | Only with `--show-paths`. | Only with `--show-paths`. | No. | Default hashes `issues[*].path_ref` and embedded `comparison`; never emits raw `archive_manifest`. | Safe without `--show-paths` if numeric metadata/hashes are acceptable. |
| **Roundtrip report** (`roundtrip` stdout / `--report`) | Only with `--show-paths`. | Only with `--show-paths`. | No. | Default hashes embedded `comparison`; never emits raw source/restored manifests. | Safe without `--show-paths` if numeric metadata/hashes are acceptable. |
| **Caller-supplied `--label`** | Stored **verbatim** in `source_label` inside manifests (NOT echoed in `archive`/`validate`/`compare`/`roundtrip` stdout). | N/A. | N/A. | **NOT hashed** even with `--redact-paths`. | Pass non-sensitive labels only (never filenames, markers, credentials, or personal IDs). |

## Archive format decision and trade-offs

| Format | Timestamp precision | Metadata & streaming | Trade-offs / status |
| --- | --- | --- | --- |
| Uncompressed POSIX.1-2001 PAX (`--format pax`, default) | Exact nanoseconds via explicit decimal `pax_headers["mtime"]` parsed with `decimal.Decimal` (avoids float64 rounding) | Numeric `uid`/`gid`, POSIX modes, symlinks, UTF-8 names, sequential streaming, stdlib-only | Larger than compressed formats; emits `x`/`g` extended headers that validators must handle safely. **Selected default.** |
| Uncompressed `ustar` (`--format ustar`) | Whole seconds only | Numeric `uid`/`gid`, POSIX modes, symlinks, streaming, stdlib-only | Truncates subsecond `mtime` and has stricter legacy path/encoding limits. Retained so precision-loss classification can be exercised explicitly. |
| ZIP (`zipfile`) | Coarse / platform-dependent (`mtime` often 2 s granularity in standard headers) | Central directory at end complicates pure sequential streaming; weaker stdlib POSIX symlink/`uid`/`gid` handling | Compression adds CPU/decompression-bomb surface without aiding forensic byte equality. **Not selected.** |

Evidence basis: Python standard library `tarfile`/`zipfile` specification and synthetic roundtrip tests (not benchmarked on Docker volumes). GNU `tar` 1.35 Linux behavior (`ustar` whole seconds vs POSIX/PAX nanoseconds) was externally reported during P05 Step D review and has **not** yet been verified inside the pinned Open WebUI Docker runtime.

### Authentic `ustar` roundtrip comparison

`preserve_cli.py roundtrip` never alters the restored filesystem manifest or bypasses `entries_sha256`. Instead, it passes `archive_mtime_precision="s"` (for `ustar`) or `"ns"` (for `pax`) explicitly into `compare_manifests`. Subsecond drift with equal `mtime_s` classifies as `expected_archive_precision_loss` (exit `4`) only when either manifest entry is `"s"`-precision **or** `archive_mtime_precision == "s"` and the restored entry has zero fractional seconds (`mtime_ns % 1_000_000_000 == 0`). Nonzero fractional drift and any subsecond drift under `archive_mtime_precision="ns"` remain `confirmed_difference` (exit `1`).

### Streaming behavior

`chunk_size` (default `64 KiB`) controls incremental SHA-256 reads in `manifest.py`, `_stream_file_sha256`, `validate_archive`, and `extract_archive_safe`. During archive creation, `tarfile.addfile(tarinfo, fileobj=handle)` copies file payloads in bounded stdlib buffers (`tarfile.COPY_BUFSIZE`) rather than reading whole files into memory.

## Defensive archive validation and safe extraction

`validate_archive` runs read-only before any extraction and checks:

- File sanity: exists, readable, regular non-symlink, non-empty, `st_size % 512 == 0`, valid headers, two-block zero EOF trailer after the last member payload (catches silent truncation even below tar blocking factors).
- Paths: rejects empty/NUL, backslashes, absolute paths, Windows drive prefixes, `..` traversal, duplicate normalized paths, case-insensitive collisions, and ancestor-not-directory conflicts.
- Types and modes: allows only regular files, directories, symlinks (configurable via `allow_symlinks`), and tar `XHDTYPE`/`XGLTYPE` headers; refuses hard links, FIFOs, sockets, block/char devices, unknown types, out-of-range modes, setuid/setgid (`0o6000`), and negative `uid`/`gid`.
- Timestamps and links: validates PAX `mtime` as finite non-negative decimal or legacy `mtime` as non-negative number; refuses empty/NUL targets and escaping absolute/backslash/`..` symlinks (`allow_external_symlinks=False`).
- Limits (`ArchiveLimits` defaults): `10,000` members, `2 GiB` total bytes, `1 GiB` per member, `4,096`-char paths, depth `64`.

`extract_archive_safe` validates destination safety and `forbidden_overlaps` first, validates the entire archive read-only, and extracts in three passes: (1) create directories at `0o700`, (2) extract regular files with `O_CREAT | O_EXCL`, `fsync`, streamed SHA-256 verification, mode/`utime` (and `chown` only when `geteuid() == 0`), and create symlinks (`utime(..., follow_symlinks=False)` when supported, `lchown` when root), (3) apply directory ownership (if root), `utime`, and final modes deepest-first. Any failure cleans up created paths (or removes a freshly created destination directory).

## Comparison classifications and exit codes

Precedence runs from worst/blocking condition to exact equality for interior archive content (`mandatory_equal` / `archive_content_equal`). `invalid_archive` short-circuits before entry comparison.

| Classification | `archive_content_equal` | Meaning | Default CLI exit |
| --- | --- | --- | --- |
| `invalid_archive` | `false` | Archive failed structural, safety, metadata, or truncation validation | `1` |
| `unsupported_condition` | `false` | Unsupported type (e.g., FIFO, hard link, disallowed symlink) present | `4` |
| `incomplete_verification` | `false` | Unreadable entry, mid-inventory change, incomplete manifest, unsupported/contradictory ownership declaration, or exceeded archive limit | `3` |
| `confirmed_difference` | `false` | Added, missing, or mismatched mandatory interior field (incl. `mtime_s`, `ns`-vs-`ns` `mtime_ns`, or nonzero subsec under `ustar`) | `1` |
| `expected_archive_precision_loss` | `false` | Matching `mtime_s` with zero-subsecond truncation attributable to `"s"` precision or `ustar` roundtrip | `4` |
| `informational_metadata_difference` | `true` | All mandatory interior fields match and ownership verified; only `fs_info` differs | `0` (`1`/`3` if `--require-root-equivalence` fails) |
| `verified_equal` | `true` | Every mandatory and compared informational interior field matches (ownership verified) | `0` (`1`/`3` if `--require-root-equivalence` fails) |

Exit code `2` indicates pre-flight refusal (invalid arguments, `validate --require-root-equivalence` without `--expected-manifest`, unsupported `schema_version`, existing output path, symlink root, overlapping source/archive/restore/report paths, operational-vs-sanitized comparison mismatch, or tracked repository output/restore destination). Every comparison report sets `application_equivalence_established: false`.

### Strict-flag and operation eligibility truth table (`validate` / `roundtrip`)

| Command / scenario | `source_unchanged` | Nested `comparison` | Top-level `full_volume_equivalence_eligible` | Exit code |
| --- | --- | --- | --- | --- |
| `validate --archive <valid>` (no `--expected-manifest`) | N/A | `null` (`root_equivalence_checked: false`) | `false` | `0` |
| `validate --archive <any> --require-root-equivalence` (no `--expected-manifest`) | N/A | Refused before scan (`--out` not written) | N/A (error JSON) | `2` |
| `validate --archive <valid> --expected-manifest <m> --require-root-equivalence` | N/A | `archive_content_equal: true`, `root_equivalence: "unavailable_or_unverified"` | `false` | `3` |
| `validate --archive <invalid/diff> --expected-manifest <m> --require-root-equivalence` | N/A | `invalid_archive` / `confirmed_difference` (precedence preserved) | `false` | `1` |
| `validate --archive <fifo> --expected-manifest <m> --require-root-equivalence` | N/A | `unsupported_condition` (precedence preserved) | `false` | `4` |
| `roundtrip` (`0700` -> `0700`, PAX, source unchanged) | `true` | `verified_equal` / info diff, `root_equivalence: "verified_equal"` | **`true`** | `0` |
| `roundtrip` (`0700` -> `0700`, PAX, source mutated or incomplete post-extract) | **`false`** | May remain `true` (truthful original-vs-restored record) | **`false`** (`source_immutability_not_preserved`) | `3` |
| `roundtrip` (`0755` -> `0700`, PAX, source unchanged) | `true` | `archive_content_equal: true`, `root_equivalence: "verified_different"` | `false` | `0` default / `1` strict |
| `roundtrip` (`0700` -> `0700`, `ustar`, ns source mtimes, source unchanged) | `true` | `expected_archive_precision_loss`, `root_equivalence: "verified_equal"` | `false` | `4` |

*(For `roundtrip`, `snapshot_comparison_full_volume_eligible` mirrors `comparison["full_volume_equivalence_eligible"]`, while top-level `full_volume_equivalence_eligible` requires **both** `source_unchanged: true` and `comparison["full_volume_equivalence_eligible"]: true`. Any ineligible condition populates `operation_ineligible_reasons`; any source mutation populates `source_immutability_reasons`.)*

## Source immutability and path isolation safeguards

- Source roots must be non-symlink directories outside filesystem root, home directory, and tracked repository directories (except ignored `shared/` subdirectories).
- `resolve_path_lexical` resolves existing parent symlinks (such as macOS `/var` -> `/private/var`) without dereferencing a final symlink, so overlap checks catch nested/equal paths consistently.
- `validate_roundtrip_paths` checks all four paths (`source`, `archive`, `restore_dir`, optional `report`) are safe and pairwise disjoint **before** creating any file or directory. `manifest`, `archive --manifest-out`, `validate --out`, and `compare --out` likewise pre-validate output paths before running.
- `create_archive` and `roundtrip` recheck both `entries_sha256` and `root_metadata_sha256` (including root `mode`, `uid`, `gid`, and `mtime`) after completion; any source change reports `source_unchanged: false` and exits `3`.

## CLI usage (synthetic temporary directories only)

Run from the repository root with Python 3.11+:

```sh
python3.11 ml/apps-audit/preservation/preserve_cli.py manifest \
  --root /tmp/ml1-synth-src --out /tmp/ml1-synth.manifest.json

python3.11 ml/apps-audit/preservation/preserve_cli.py manifest \
  --root /tmp/ml1-synth-src --out /tmp/ml1-synth.sanitized.json --redact-paths

python3.11 ml/apps-audit/preservation/preserve_cli.py archive \
  --root /tmp/ml1-synth-src --out /tmp/ml1-synth.tar \
  --manifest-out /tmp/ml1-synth.src.json --format pax

python3.11 ml/apps-audit/preservation/preserve_cli.py validate \
  --archive /tmp/ml1-synth.tar --expected-manifest /tmp/ml1-synth.src.json \
  --out /tmp/ml1-synth.validate.json

python3.11 ml/apps-audit/preservation/preserve_cli.py compare \
  --left /tmp/ml1-synth.src.json --right /tmp/ml1-other.json \
  --require-root-equivalence --out /tmp/ml1-synth.compare.json

python3.11 ml/apps-audit/preservation/preserve_cli.py roundtrip \
  --root /tmp/ml1-synth-src --archive /tmp/ml1-synth-rt.tar \
  --restore-dir /tmp/ml1-synth-restore --report /tmp/ml1-synth-rt.json
```

Run the unit tests:

```sh
python3.11 -m unittest discover -s ml/apps-audit/preservation -v
```

## Known limitations and future Docker integration requirements

- **Synthetic testing only:** No Docker volume export, Open WebUI data, or real `t0-full-volume.tar` has been tested.
- **Root metadata on Docker volumes:** Future P05F2 Docker helpers must record `root_metadata` from `/data` inside the read-only `volume-nocopy` helper, initialize or verify target named-volume root `mode` and numeric `uid`/`gid` explicitly inside the authorized container context (never blindly `chmod`ing host/source roots), and run `compare --require-root-equivalence` before starting Branch `C` or `D`.
- **Non-root ownership restoration:** When `geteuid() != 0`, `extract_archive_safe` cannot invoke `chown`/`lchown` and reports `ownership_applied: false` while still checking `uid`/`gid` in manifests and archive headers.
- **Multi-hop symlinks:** Each symlink target is checked lexically against the archive root; chained multi-hop symlinks across multiple links are not resolved together.
- **Extended filesystem metadata:** Extended attributes (xattrs), ACLs, sparse holes, macOS resource forks, and immutable file flags are not captured or restored.
- **Two-pass archive validation:** `validate_archive` reads the archive once for full-file SHA-256 and once sequentially through `tarfile`; acceptable offline today, revisit if very large archives make single-pass hashing preferable.
- **No application-level claim:** File-hash and root-metadata equality never establish SQLite WAL consistency, Chroma collection completeness, or application-level equivalence (`application_equivalence_established: false`).
- **Platform coverage:** Developed and tested on macOS arm64 (Python 3.11.15 and 3.13.7); prior v3 review was externally reported passing `420/420` on Linux Python 3.12.16; v4 Linux re-check pending external review; CI targets `ubuntu-24.04` (Python 3.11 and 3.13). Windows is untested.
- **Unhashed `--label`:** `source_label` is caller-supplied and stored verbatim inside manifests; pass non-sensitive labels only.
