#!/usr/bin/env python3
"""Command-line interface for ML1 offline baseline preservation utilities (P05F1).

Python 3.11 standard library only. Synthetic / offline directories only — no Docker,
no network, no application interaction, no real database or volume access.

Exit codes:
  0  OK (valid manifest/archive, verified_equal, or informational_metadata_difference)
  1  confirmed_difference or invalid_archive
  2  refused (invalid args, unsafe/overlapping path, no-overwrite violation)
  3  incomplete_verification (unreadable file, truncated read, mid-scan change)
  4  expected_archive_precision_loss or unsupported_condition
"""
from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import archive as ar  # noqa: E402
import compare as cmp  # noqa: E402
import manifest as mf  # noqa: E402


def _emit_json(data: Any) -> None:
    dc = mf.import_deploycheck()
    sys.stdout.write(dc.sanitize_text(dc.render_json(data)))


def _save_report(
    data: dict[str, Any],
    out_path: Path | None,
    *,
    forbidden_overlap: Path | None = None,
    forbidden_overlaps: tuple[Path, ...] = (),
) -> None:
    if out_path is None:
        return
    dc = mf.import_deploycheck()
    target = mf.validate_output_file_location(
        out_path,
        forbidden_overlap=forbidden_overlap,
        forbidden_overlaps=forbidden_overlaps,
    )
    text = dc.sanitize_text(dc.render_json(data))
    dc.assert_clean(text)
    mf.atomic_write_exclusive(target, text.encode("utf-8"), mode=0o600)


def _cmd_manifest(args: argparse.Namespace) -> int:
    # Pre-validate output path before walking source.
    resolved_root = mf.validate_source_dir(Path(args.root))
    mf.validate_output_file_location(Path(args.out), forbidden_overlap=resolved_root)
    doc = mf.build_manifest(
        resolved_root,
        label=args.label,
        chunk_size=args.chunk_size,
        redact_paths=args.redact_paths,
    )
    sha, dir_ok = mf.write_manifest_exclusive(doc, Path(args.out), forbidden_overlap=resolved_root)
    _emit_json({
        "command": "manifest",
        "manifest_mode": doc["manifest_mode"],
        "paths_redacted": doc["paths_redacted"],
        "restorable": doc["restorable"],
        "complete": doc["complete"],
        "manifest_sha256": sha,
        "entries_sha256": doc["entries_sha256"],
        "dir_fsync_ok": dir_ok,
        "summary": doc["summary"],
    })
    if not doc["complete"]:
        kinds = {i["kind"] for i in doc["issues"]}
        return mf.EXIT_PRECISION_OR_UNSUPPORTED if "unsupported_type" in kinds else mf.EXIT_INCOMPLETE
    return mf.EXIT_OK


def _cmd_archive(args: argparse.Namespace) -> int:
    # Validate all output destinations up front so no partial archive is written on bad manifest_out.
    resolved_root = mf.validate_source_dir(Path(args.root))
    extra: tuple[Path, ...] = (Path(args.manifest_out),) if args.manifest_out else ()
    resolved_out = mf.validate_output_file_location(
        Path(args.out),
        forbidden_overlaps=(resolved_root,) + extra,
    )
    if args.manifest_out:
        mf.validate_output_file_location(
            Path(args.manifest_out),
            forbidden_overlaps=(resolved_root, resolved_out),
        )
    result = ar.create_archive(
        resolved_root,
        resolved_out,
        archive_format=args.format,
        label=args.label,
        chunk_size=args.chunk_size,
    )
    manifest_sha = None
    manifest_mode = None
    if args.manifest_out:
        manifest_sha, _ = mf.write_manifest_exclusive(
            result["source_manifest"],
            Path(args.manifest_out),
            forbidden_overlaps=(resolved_root, resolved_out),
        )
        manifest_mode = result["source_manifest"]["manifest_mode"]
    _emit_json({
        "command": "archive",
        "archive_format": result["archive_format"],
        "archive_sha256": result["archive_sha256"],
        "archive_bytes": result["archive_bytes"],
        "archive_privacy_class": "private_evidence",
        "manifest_sha256": manifest_sha,
        "manifest_mode": manifest_mode,
        "manifest_paths_redacted": False if args.manifest_out else None,
        "manifest_restorable": result["source_manifest"]["restorable"] if args.manifest_out else None,
        "manifest_privacy_class": "private_evidence" if args.manifest_out else None,
        "dir_fsync_ok": result["dir_fsync_ok"],
        "source_unchanged": result["source_unchanged"],
        "summary": result["summary"],
    })
    return mf.EXIT_OK


def _cmd_validate(args: argparse.Namespace) -> int:
    if args.require_root_equivalence and not args.expected_manifest:
        raise mf.PreservationError(
            "require_root_equivalence_requires_expected_manifest",
            "--require-root-equivalence requires --expected-manifest",
            mf.EXIT_REFUSED,
        )
    if args.out:
        protected = (Path(args.archive),) + ((Path(args.expected_manifest),) if args.expected_manifest else ())
        mf.validate_output_file_location(Path(args.out), forbidden_overlaps=protected)
    limits = ar.ArchiveLimits(
        max_members=args.max_members,
        max_total_bytes=args.max_total_bytes,
        max_member_bytes=args.max_member_bytes,
        max_path_length=args.max_path_length,
        max_depth=args.max_depth,
        chunk_size=args.chunk_size,
        allow_symlinks=not args.disallow_symlinks,
        allow_external_symlinks=False,
    )
    result = ar.validate_archive(
        Path(args.archive),
        limits=limits,
        redact_paths=not args.show_paths,
        return_raw_manifest=bool(args.expected_manifest),
    )
    comparison = None
    rc = mf.EXIT_OK
    if not result["valid"]:
        rc = (
            mf.EXIT_DIFF_OR_INVALID if result["status"] == "invalid_archive"
            else (mf.EXIT_INCOMPLETE if result["status"] == "incomplete_verification" else mf.EXIT_PRECISION_OR_UNSUPPORTED)
        )
    elif args.expected_manifest:
        expected = mf.load_manifest(Path(args.expected_manifest))
        comparison = cmp.compare_manifests(
            expected,
            result["archive_manifest"],
            redact_paths=not args.show_paths,
            left_label="expected_manifest",
            right_label="archive",
        )
        rc = cmp.exit_code_for_report(comparison, require_root_equivalence=args.require_root_equivalence)

    report = {
        "command": "validate",
        "status": result["status"],
        "valid": result["valid"],
        "archive_sha256": result["archive_sha256"],
        "archive_bytes": result["archive_bytes"],
        "archive_format": result["archive_format"],
        "entries_sha256": result["entries_sha256"],
        "root_equivalence_checked": comparison is not None,
        "full_volume_equivalence_eligible": bool(comparison["full_volume_equivalence_eligible"]) if comparison is not None else False,
        "summary": result["summary"],
        "issues": result["issues"],
        "comparison": comparison,
    }
    _save_report(
        report,
        Path(args.out) if args.out else None,
        forbidden_overlaps=(Path(args.archive),) + ((Path(args.expected_manifest),) if args.expected_manifest else ()),
    )
    _emit_json(report)
    return rc


def _cmd_compare(args: argparse.Namespace) -> int:
    if args.out:
        mf.validate_output_file_location(Path(args.out), forbidden_overlaps=(Path(args.left), Path(args.right)))
    left = mf.load_manifest(Path(args.left))
    right = mf.load_manifest(Path(args.right))
    report = cmp.compare_manifests(
        left,
        right,
        redact_paths=not args.show_paths,
        left_label="left",
        right_label="right",
    )
    _save_report(
        report,
        Path(args.out) if args.out else None,
        forbidden_overlaps=(Path(args.left), Path(args.right)),
    )
    _emit_json(report)
    return cmp.exit_code_for_report(report, require_root_equivalence=args.require_root_equivalence)


def _cmd_roundtrip(args: argparse.Namespace) -> int:
    # Validate all four paths are safe and pairwise disjoint before creating any output.
    resolved_src, resolved_archive, resolved_restore, resolved_report = ar.validate_roundtrip_paths(
        Path(args.root),
        Path(args.archive),
        Path(args.restore_dir),
        report_path=Path(args.report) if args.report else None,
    )
    created = ar.create_archive(
        resolved_src,
        resolved_archive,
        archive_format=args.format,
        label=args.label,
        chunk_size=args.chunk_size,
        forbidden_overlaps=(resolved_restore,) + ((resolved_report,) if resolved_report is not None else ()),
    )
    limits = ar.ArchiveLimits(chunk_size=args.chunk_size)
    ar.extract_archive_safe(
        resolved_archive,
        resolved_restore,
        limits=limits,
        forbidden_overlaps=(resolved_src,) + ((resolved_report,) if resolved_report is not None else ()),
    )
    restored = mf.build_manifest(
        resolved_restore,
        label=f"{args.label}-restored",
        chunk_size=args.chunk_size,
        redact_paths=False,
    )
    # Full-operation source preservation check after archiving, extraction, and restored inventory.
    source_after = mf.build_manifest(
        resolved_src,
        label=f"{args.label}-post-roundtrip",
        chunk_size=args.chunk_size,
        redact_paths=False,
    )
    source_immutability_reasons: list[str] = []
    if not created["source_unchanged"]:
        source_immutability_reasons.append("source_changed_during_archive_creation")
    if not source_after["complete"]:
        source_immutability_reasons.append("source_post_roundtrip_inventory_incomplete")
    if source_after["entries_sha256"] != created["source_manifest"]["entries_sha256"]:
        source_immutability_reasons.append("source_entries_changed_during_roundtrip")
    if source_after["root_metadata_sha256"] != created["source_manifest"]["root_metadata_sha256"]:
        source_immutability_reasons.append("source_root_metadata_changed_during_roundtrip")
    source_unchanged_full = len(source_immutability_reasons) == 0

    # Preserve the authentic restored manifest unchanged; pass archive precision explicitly.
    archive_mtime_precision = "s" if created["archive_format"] == "ustar" else "ns"
    comparison = cmp.compare_manifests(
        created["source_manifest"],
        restored,
        redact_paths=not args.show_paths,
        left_label="source",
        right_label="restored",
        archive_mtime_precision=archive_mtime_precision,
    )
    operation_full_volume_eligible = bool(
        source_unchanged_full and comparison["full_volume_equivalence_eligible"]
    )
    operation_ineligible_reasons: list[str] = []
    if not source_unchanged_full:
        operation_ineligible_reasons.append("source_immutability_not_preserved")
        operation_ineligible_reasons.extend(source_immutability_reasons)
    if not comparison["archive_content_equal"]:
        operation_ineligible_reasons.append(f"archive_content:{comparison['classification']}")
    if comparison["root_equivalence"] != cmp.ROOT_EQUIV_VERIFIED_EQUAL:
        operation_ineligible_reasons.append(f"root_equivalence:{comparison['root_equivalence']}")
    if not comparison["full_volume_equivalence_eligible"] and not operation_ineligible_reasons:
        operation_ineligible_reasons.append("snapshot_comparison_not_full_volume_eligible")

    report = {
        "command": "roundtrip",
        "archive_format": created["archive_format"],
        "archive_mtime_precision": archive_mtime_precision,
        "archive_sha256": created["archive_sha256"],
        "archive_bytes": created["archive_bytes"],
        "source_unchanged": source_unchanged_full,
        "source_immutability_reasons": source_immutability_reasons,
        "source_entries_sha256_before": created["source_manifest"]["entries_sha256"],
        "source_entries_sha256_after": source_after["entries_sha256"],
        "source_root_metadata_sha256_before": created["source_manifest"]["root_metadata_sha256"],
        "source_root_metadata_sha256_after": source_after["root_metadata_sha256"],
        "restored_entries_sha256": restored["entries_sha256"],
        "restored_root_metadata_sha256": restored["root_metadata_sha256"],
        "archive_content_equal": comparison["archive_content_equal"],
        "root_equivalence": comparison["root_equivalence"],
        "snapshot_comparison_full_volume_eligible": comparison["full_volume_equivalence_eligible"],
        "full_volume_equivalence_eligible": operation_full_volume_eligible,
        "operation_ineligible_reasons": operation_ineligible_reasons,
        "comparison": comparison,
    }
    _save_report(
        report,
        resolved_report,
        forbidden_overlaps=(resolved_src, resolved_archive, resolved_restore),
    )
    _emit_json(report)
    if not source_unchanged_full:
        return mf.EXIT_INCOMPLETE
    return cmp.exit_code_for_report(comparison, require_root_equivalence=args.require_root_equivalence)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="ML1 offline baseline preservation & archive verification utilities.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_man = sub.add_parser("manifest", help="Generate a deterministic manifest from a synthetic directory tree.")
    p_man.add_argument("--root", required=True)
    p_man.add_argument("--out", required=True)
    p_man.add_argument("--label", default="synthetic")
    p_man.add_argument("--chunk-size", type=int, default=mf.DEFAULT_CHUNK_BYTES)
    p_man.add_argument("--redact-paths", action="store_true")
    p_man.set_defaults(func=_cmd_manifest)

    p_arc = sub.add_parser("archive", help="Create an uncompressed tar archive (PAX default or ustar) without modifying source.")
    p_arc.add_argument("--root", required=True)
    p_arc.add_argument("--out", required=True)
    p_arc.add_argument("--manifest-out", help="Write private operational manifest (raw paths; required for validation/restoration).")
    p_arc.add_argument("--format", choices=sorted(ar.SUPPORTED_ARCHIVE_FORMATS), default="pax")
    p_arc.add_argument("--label", default="synthetic")
    p_arc.add_argument("--chunk-size", type=int, default=mf.DEFAULT_CHUNK_BYTES)
    p_arc.set_defaults(func=_cmd_archive)

    p_val = sub.add_parser("validate", help="Defensively validate an archive without extracting it.")
    p_val.add_argument("--archive", required=True)
    p_val.add_argument("--expected-manifest")
    p_val.add_argument("--out")
    p_val.add_argument("--max-members", type=int, default=10_000)
    p_val.add_argument("--max-total-bytes", type=int, default=2 * 1024**3)
    p_val.add_argument("--max-member-bytes", type=int, default=1 * 1024**3)
    p_val.add_argument("--max-path-length", type=int, default=4096)
    p_val.add_argument("--max-depth", type=int, default=64)
    p_val.add_argument("--chunk-size", type=int, default=mf.DEFAULT_CHUNK_BYTES)
    p_val.add_argument("--disallow-symlinks", action="store_true")
    p_val.add_argument("--require-root-equivalence", action="store_true")
    p_val.add_argument("--show-paths", action="store_true")
    p_val.set_defaults(func=_cmd_validate)

    p_cmp = sub.add_parser("compare", help="Compare two ml1-fs-manifest v2 files.")
    p_cmp.add_argument("--left", required=True)
    p_cmp.add_argument("--right", required=True)
    p_cmp.add_argument("--out")
    p_cmp.add_argument("--require-root-equivalence", action="store_true")
    p_cmp.add_argument("--show-paths", action="store_true")
    p_cmp.set_defaults(func=_cmd_compare)

    p_rt = sub.add_parser("roundtrip", help="Archive, validate, restore into an isolated empty dir, and compare.")
    p_rt.add_argument("--root", required=True)
    p_rt.add_argument("--archive", required=True)
    p_rt.add_argument("--restore-dir", required=True)
    p_rt.add_argument("--report")
    p_rt.add_argument("--format", choices=sorted(ar.SUPPORTED_ARCHIVE_FORMATS), default="pax")
    p_rt.add_argument("--label", default="synthetic")
    p_rt.add_argument("--chunk-size", type=int, default=mf.DEFAULT_CHUNK_BYTES)
    p_rt.add_argument("--require-root-equivalence", action="store_true")
    p_rt.add_argument("--show-paths", action="store_true")
    p_rt.set_defaults(func=_cmd_roundtrip)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except mf.PreservationError as exc:
        _emit_json({"error": exc.code, "message": str(exc), "exit_code": exc.exit_code})
        return exc.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
