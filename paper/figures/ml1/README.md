# ML1 paper records

Start here when resuming the audit. Compare the latest [research log](../../../docs/ml1/research-log.md) with the [figure index](index.csv), [references](../../refs/ml1.bib) and [claim checks](../../provenance/ml1.csv). Blank checked_by fields await an independent teammate. The revision in the index identifies the evidence or design baseline. Use Git history for the renderer revision.

## What we can say

- [Pilot observations](p05a-markers.svg) use the counts in [open-webui-p05a-001](../../../experiments/ml1/open-webui-p05a-001/run.yaml), under measurements.independent_marker_observations. Both documents were present before deletion. Scanning only the main database file missed both markers. Raw occurrences cannot be converted into a document count. No deletion outcome was measured. See ML1-015 through ML1-017 for corrections.
- [Scanner](scanner.svg) and [restart control](restart-control.svg) describe proposed methods. Leave run IDs blank until corresponding runs exist. Check scanner coverage against the preserved copy. Its missing cache cannot support a zero count. Verify the two control branches start from equivalent states and record any timing differences.
  - Reconciliation with Step B scanner v0 (`ml/apps-audit/scanners/`, `ML1-018`–`ML1-020`, evidence schema `2`, synthetic fixtures only — not yet run on real P05A evidence): `scanner.svg` remains labelled `PROPOSED METHOD`. Implementation details and differences: (1) "Link records to documents" maps optional duplicate-checked sanitized UUIDs via `--mappings` and inspects Chroma text/FTS5/queue rows rather than performing full cross-store lineage linking; (2) unknown and `out_of_scope` totals are JSON `null` in `ml1-scan-evidence` v2 (with partial observed hits kept separately; blank only when mapped later to `survival.csv`); (3) physical byte occurrences, logical text occurrences, and distinct matching logical records are kept strictly separate (`unclassified_raw_minus_logical` removed in v2); (4) additional safeguards not pictured include whole-store `InspectionScope` exclusions (refusing empty supported-store scope), `open-webui-pilot` required-store policy (`required_missing` vs `explicitly_excluded`), `inspection_classification` separating `full_complete`, `restricted_diagnostic_complete`, `no_inspected_evidence`, `inconclusive`, and `contaminated`, `quiesced_snapshot_eligible` kept separate from Step C populated-baseline qualification, contamination propagation across every artifact including `other_artifacts`, `O_NOFOLLOW` + symlink classification, mid-scan `lstat` and raw-vs-copy SHA-256 checks, content-SHA-256 `snapshot_id`, structural-path allowlist hashing + email guard, `auth`/sensitive-column exclusion, and explicit pending flags for HNSW binary decoding and `chromadb` API cross-checks.
- Cite ml1SQLiteWAL for checkpoint behaviour and ml1SQLiteFTS5 for the relationship between a full-text table and its backing content. The run record supports our counts. The Carlini paper is related work identified after the pilot. It does not validate this storage audit or establish what a model remembers.

## Rebuild

From the repository root with Python 3 and PyYAML available in a separate paper environment, run:

    python3 paper/figures/ml1/render.py
    git diff -- paper/figures/ml1

Keep SVG as the editable vector output. For a 7-inch-wide raster copy at 300 pixels per inch, export outside Git, for example:

    inkscape paper/figures/ml1/scanner.svg --export-width=2100 --export-filename=/tmp/ml1-scanner.png

## At each ML1 milestone

1. Check new runs, decisions, failed attempts and limitations. Update the research log and run records first. Preserve original observations when adding corrections.
2. For each paper-worthy figure, keep its source and SVG together. Record the caption, method or run ID, revision and intended section in the index. Separate proposals, synthetic checks and measured findings. Keep old evidence accessible.
3. Verify a cited claim against the primary source. Search all owners' BibTeX keys first. Record the exact location and date. Leave unverified leads in the private backlog. Never invent reviewer names.
4. Check that every plotted number traces to a run, every citation key resolves and every listed figure regenerates. Keep raw evidence and credentials outside Git. Leave section drafts to the assigned author.
5. Before handoff, record the last reviewed run and open checks in the private plan. Report any missing paper records alongside code and test results.

## Open checks at the pilot baseline

- Independent review of all three figures and claim rows is pending.
- Before citing Fides compatibility, revisit fides-mysql-001 and fides-mysql-002 and verify the pinned connector source. These runs tested connectivity only.
- Verify pinned Open WebUI and Chroma source locations before citing implementation details. Review the paired design with the team before using it for results.
- The project-wide literature survey, survival plots and confidence intervals remain open.
