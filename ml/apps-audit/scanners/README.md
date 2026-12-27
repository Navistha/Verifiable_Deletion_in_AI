# Independent scans

[ML 1 · Nehal](../../../docs/ml1/README.md) · [Canaries](../canaries/README.md) · [Apps-audit environment](../README.md) · [Survival rows](../audit-runs/survival.csv)

**Status (2026-12-27): Open WebUI offline read-only scanner v0 (evidence schema `2`) tested on synthetic fixtures only (`ML1-018`–`ML1-020`).** It has **not** yet been run against real P05A evidence (P05 Step C). Weaviate/pgvector scanners, nearest-neighbour probes, HNSW binary graph decoding, `chromadb` API cross-checks, the rebuild worker, and bus integration remain **planned**.

## Module layout and call flow

Python 3.11 standard library only (no `chromadb` or external dependencies in `ml/apps-audit`). Reuses `canaries/registry.py`, `deployments/deploycheck.py`, and `deployments/store_probe.py`.

```text
openwebui_scan.py (CLI / run_scan)
  -> snapshot_io.py      validates paths, overlaps, symlinks, broad roots; builds ONE
                         authoritative InspectionScope (profile open-webui-pilot; whole
                         store exclusions only); loads ALL canaries (incl. negative_control)
                         and optional duplicate-checked mappings.json; walks snapshot
                         without following links, classifying symlinks and special files;
                         fingerprints metadata before/after scan
  -> raw_bytes.py        bounded-memory streaming exact-marker scan over every discovered
                         regular file (incl. unreferenced/misplaced files); overlap-safe;
                         single-pass SHA-256 + all_zero; complete totals null if incomplete,
                         observed partial counts kept separate
  -> sqlite_inspect.py   WAL-aware logical scan on an isolated 0700 working copy of
                         webui.db (+ -wal, -shm, -journal); copy SHA-256 cross-checked
                         against raw scan; refuses immutable=1 on WAL snapshots; skips
                         `auth`, reads only `user.id`, hashes unknown labels; separates
                         text occurrences from distinct (table, row_id_or_rowid) records
  -> chroma_inspect.py   Chroma 1.5.9 SQLite scan on a working copy (collections hashed,
                         segments, embeddings, embedding_metadata, embeddings_queue
                         FLOAT32 validation, FTS5 content counted once vs virtual view
                         drift check) + independent physical segment dir enumeration
  -> evidence.py         internal ml1-scan-evidence v2 builder (NO raw-minus-logical
                         subtraction), owner-only (0700/0600) O_EXCL writer with email +
                         secret assert_clean leak guard & MANIFEST.sha256
```

## Usage (from repository root)

```sh
python3.11 ml/apps-audit/scanners/openwebui_scan.py \
  --snapshot shared/ml1/open-webui/<snapshot-copy> \
  --registry shared/ml1/canaries/<name>.json \
  --run-id <run-id> \
  --out shared/ml1/open-webui/<scan-out> \
  [--mappings shared/ml1/open-webui/<seed>/mappings.json] \
  [--profile open-webui-pilot] \
  [--exclude-area uploads|webui_db|vector_db|cache] \
  [--chunk-size 65536] \
  [--max-file-bytes 0] \
  [--snapshot-kind quiesced_copy|live_copy|unspecified] \
  [--json]
```

**Accepted exclusions:** only whole store units (`uploads`, `webui_db`, `vector_db`, `cache`), and **at least one required supported store must remain in scope**. Excluding all four supported stores — even when miscellaneous files exist under `other_artifacts` — is refused before scanning with exit `2` (`empty_inspection_scope`). Individual SQLite files or side files (`webui.db`, `webui.db-wal`, `webui.db-shm`, `chroma.sqlite3`, etc.) are refused with exit `2` (`unsupported_exclusion`) because main DBs and side files are indivisible bundles. Excluded whole stores are never opened by either raw or logical inspection. For the preserved P05A non-cache copy, pass `--exclude-area cache` explicitly; a missing `cache/`, `uploads/`, or `vector_db/` without `--exclude-area` is classified `required_missing` (`inconclusive`, exit `4`), never assumed excluded.

Exit codes:

| Exit | Meaning |
| --- | --- |
| `0` | Scan finished cleanly, complete in-scope coverage, negative control confirmed `clean` (`negative_control_clean: true`; positive target/retained hits are valid exit `0` outcomes) |
| `1` | Negative-control contamination detected (`contaminated_investigate`, `negative_control_clean: false` — takes precedence over incomplete coverage while retaining `coverage_complete_in_scope: false`) OR fatal unexpected error |
| `2` | Input refused (bad args, unsupported/partial exclusion, symlink root, overlapping/broad path, invalid/tampered registry, unsafe or duplicate-ID mappings, non-empty output dir) |
| `3` | Snapshot directory missing / unavailable |
| `4` | Scan finished with incomplete or inconclusive coverage (`negative_control_status: "inconclusive"`, `negative_control_clean: null`) |

## Evidence semantics (`ml1-scan-evidence`, schema version `2`)

Internal ML 1 format only — **not** Contract 5 or Contract 6 (both remain pending). Schema bumped from unpublished v1 to v2 to remove `unclassified_raw_minus_logical` (subtracting physical byte occurrences from logical record counts mixes incompatible units), separate complete totals from observed partials, and add explicit store-policy and measurement states.

**Observation status** (detection kept independent of completeness):

| Status | Meaning |
| --- | --- |
| `present` | Positive hit detected (complete or partial) — kept even if other files/tables in that store were incomplete |
| `not_observed` | Complete, error-free scan with zero hits within that store's scope (`zero_within_store_scope_established: true`; never universal absence or deletion proof) |
| `inconclusive` | Zero hits observed, but store scan was incomplete, missing, unexpected type, unreadable, corrupt, truncated, or changed mid-scan |
| `out_of_scope` | Whole store explicitly excluded via `--exclude-area` (or optional absent in a future profile); counts always `null` |

**Per-method `measurement_state`** (tracked separately for physical and logical methods): `complete_zero`, `complete_positive`, `incomplete_partial_positive` (complete total is `null`; `*_observed_partial_*` holds the observed minimum), `incomplete_unknown` (complete total is `null`), `out_of_scope` (or `not_applicable`).

**Store policy states (`store_policy_state`):** `required_inspected`, `required_missing`, `required_unreadable`, `explicitly_excluded`, `optional_absent`, `unexpected_filesystem_type`, `inspected_unexpected_or_extra` (`other_artifacts`, which still scans misplaced files named `uploads`, `vector_db`, or `cache`!).

**Separate units (never subtracted):**
- `physical_occurrence_count` / `physical_observed_partial_count`: exact byte matches across regular files.
- `matching_artifacts_count`: distinct regular files matching that canary.
- `logical_text_occurrences` / `logical_observed_partial_text_occurrences`: exact text matches across inspected SQLite columns (FTS5 virtual view excluded from totals).
- `logical_record_count` / `logical_observed_partial_record_count`: distinct matching logical records keyed by `(table, row_id_or_rowid)` in `webui_db`, or `(storage, row_id)` across `embedding_metadata` (`id`), `embedding_fulltext_search_content` (`id`), and `embeddings_queue` (`seq_id`). Repeated markers in one row or across columns of one row count as `1` record; matching rows across different tables/storages do **not** automatically represent distinct documents.

**Negative-control invariant:** contamination is aggregated across **every** detected raw and logical hit in any artifact (including `other_artifacts`, misplaced regular files named `uploads`, and truncated-file prefixes), independently of store policy or coverage. Contamination always produces `negative_control_status: "contaminated"`, `negative_control_clean: false`, and exit `1`. Incomplete scans with zero negative-control hits report `negative_control_status: "inconclusive"` and `negative_control_clean: null` — never `true`.

**Snapshot identity, inspection classification & baseline eligibility:**
- `snapshot_id` uses `content_sha256` (sorted path-hash, size, and full-file SHA-256) when every discovered file was read cleanly, falling back to `partial_content_metadata_only` otherwise.
- `inspection_classification` separates: `full_complete` (all required stores complete, `meaningful_files_scanned > 0`, negative control `clean`, exit `0`), `restricted_diagnostic_complete` (deliberately excluded store(s), remaining in-scope stores complete, `meaningful_files_scanned > 0`, negative control `clean` *within scope only*, exit `0`), `no_inspected_evidence` (`meaningful_files_scanned == 0` across in-scope supported stores; individual empty stores still keep `not_observed` / `complete_zero`, while the run reports `negative_control_status: "inconclusive"`, `negative_control_clean: null`, exit `4`), `inconclusive` (exit `4`), and `contaminated` (exit `1`, precedence over incomplete).
- `quiesced_snapshot_eligible` is `true` only when `snapshot_kind == "quiesced_copy"`, coverage is complete, `meaningful_files_scanned > 0`, and `negative_control_status == "clean"`.
- `populated_baseline_qualification` is always `"not_evaluated_by_generic_scanner"`. The generic scanner must stay usable *after deletion*, when a target marker is legitimately absent. **Step C populated-baseline qualification policy (not yet executed):** a separate check against the preserved baseline must verify (1) `quiesced_snapshot_eligible == true` (with explicit `--exclude-area cache` for the non-cache copy), (2) every required planted **target** canary is `present` in `uploads`, `webui_db` (logical), and `vector_db` (logical), (3) every required planted **retained** canary is `present` in those same stores, (4) every **negative_control** canary is `not_observed` with zero hits anywhere, (5) `coverage_complete_in_scope == true` across all in-scope stores, and (6) the separate in-place `cache/` scan and isolated `chromadb` API cross-check are documented alongside limitations. No P05A marker values, file IDs, or exact counts are hardcoded in the scanner.

**Privacy:** only explicitly recognized structural paths remain readable (`webui.db*`, `vector_db/chroma.sqlite3*`, UUID segment directories, known HNSW filenames). Every arbitrary filename, directory name, symlink entry, orphan artifact, collection name, and non-UUID segment directory is hashed (`sha256:<16>`). `auth` table contents and `user` non-`id` columns are excluded logically; `evidence.py` blocks secrets, markers, credential shapes, and email-shaped strings before writing `0600` files in a `0700` dir.

## Supported vs explicitly unsupported

**Supported (v0, schema v2):** offline snapshots; all canary kinds via `canaries/registry.py`; duplicate-checked optional `mappings.json`; `open-webui-pilot` required-store policy (`uploads`, `webui_db`, `vector_db`, `cache`); whole-store exclusions; bounded streaming exact-byte scan; WAL-aware `mode=ro` inspection with raw-vs-copy SHA-256 cross-check; symlink classification (`dangling_symlink`, `external_symlink`, `internal_symlink`, `unreadable_symlink`) and special-file coverage impact inside in-scope stores (excluded `cache/` links do not fail other stores); Chroma `1.5.9` SQLite inspection, `FLOAT32` queue vector checks, FTS5 non-duplication and drift check, and independent physical segment dir enumeration.

**Explicitly unsupported / pending:** detailed HNSW binary graph decoding (`hnsw_binary_decode: "pending"`; `all_zero` never treated as absent); isolated `chromadb` Python API comparison (`chromadb_api_comparison: "pending_isolated_validation"`); attributing raw bytes to deleted rows, freelist pages, or WAL frames; `auth` table content and `user` non-`id` columns (raw bytes covered without exposing text); Weaviate, pgvector, Elasticsearch, nearest-neighbour probes, rebuild worker, and bus integration; preventing concurrent external writes or detecting pre-existing torn writes in a `live_copy`.

## Future mapping to `audit-runs/survival.csv`

Header: `run_id,app,version,tool,synthetic_subject,store,scan_method,before_count,after_count,inconclusive,claim,evidence_ref`.

**No rows are written by `openwebui_scan.py`.** When matched pre/post runs are authorized and `B12` is agreed: `run_id`/`app`/`version` come from `summary.json`; `tool` from the experiment record; `synthetic_subject` = `canary_id`; `store` = `store_id`; `scan_method` = `inspection_method`; `before_count`/`after_count` = paired physical or logical count (blank when `null`, never `0`); `inconclusive` = `true` if either paired observation is `inconclusive`/`out_of_scope` or `negative_control_status != "clean"`; `claim` only under agreed protocol; `evidence_ref` = relative path + `MANIFEST.sha256` digest.

## Tests (offline, synthetic fixtures only)

```sh
python3.11 -W error -m unittest discover -s ml/apps-audit/scanners -v
```

`test_scanner.py` (`22` tests, expected stderr captured cleanly) covers all original raw/WAL/Chroma/privacy/immutability scenarios plus regressions for all seven external-review defects, schema v2 (`unclassified_raw_minus_logical` removed), duplicate mapping rejection, `content_sha256` identity change on 1-byte modification with preserved size/`mtime_ns`, empty-scope refusal (with and without misc files), zero-inspected-evidence refusal vs legitimately empty individual `uploads/`, `quiesced_snapshot_eligible`, and valid generic scans missing target or retained markers.
