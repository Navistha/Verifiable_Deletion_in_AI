# ML1 paper records

Start here when resuming the audit. Compare the latest [research log](../../../docs/ml1/research-log.md) with the [figure index](index.csv), [references](../../refs/ml1.bib) and [claim checks](../../provenance/ml1.csv). Blank checked_by fields await an independent teammate. The revision in the index identifies the evidence or design baseline. Use Git history for the renderer revision.

## What we can say

- [Pilot observations](p05a-markers.svg) remain the unchanged historical figure from [open-webui-p05a-001](../../../experiments/ml1/open-webui-p05a-001/run.yaml) (`measurements.independent_marker_observations`; commit `ff653b9`, noting that live seeding executed uncommitted on `3d60dc5` with script rev `5c34fc4b...ece5`). Both documents were present before deletion. Scanning only the main database file missed both markers. Raw occurrences cannot be converted into a document count. No deletion outcome was measured. See ML1-015 through ML1-017 for corrections.
- [Populated baseline store matrix](p05c-store-matrix.svg) is generated directly from [comparison.csv](../../../experiments/ml1/open-webui-p05c-001/comparison.csv) for [open-webui-p05c-001](../../../experiments/ml1/open-webui-p05c-001/run.yaml) (`ML1-021`–`ML1-023`; Step C published at commit `8b6a2ad`, `ci-ml1` run `52233092396`, published scanner commit `36c2fb6`). It shows `uploads/`, `webui.db`, `webui.db-wal`, `webui.db file.data`, `chroma.sqlite3`, Chroma's three distinct SQLite storages (derived `1+1+1` sum across `embedding_metadata`, `_content`, and `embeddings_queue`; FTS5 virtual view excluded; not 3 documents), all-zero `data_level0.bin` (one vector per collection only), and `cache/` marked `OOS` (prior P05A in-place scan kept separate; not reproduced in Step C).
- [Scanner](scanner.svg) depicts the implemented and P05C-validated offline Open WebUI scanner v0 (`ml/apps-audit/scanners/`, published commit `36c2fb6`, evidence schema `2`, `ML1-018`–`ML1-023`) plus the separate hardened Step C `qualify_baseline.py` checker (`schema_version: 2`, `ownership_verified_populated_baseline`, published at `8b6a2ad`). **This does NOT validate the complete deletion methodology:** HNSW binary graph decoding, a fresh isolated `chromadb 1.5.9` Python API cross-check, Weaviate/pgvector, and all deletion steps (D–F) remain pending.
- [Restart control](restart-control.svg) remains a **proposed method** reflecting the published P05 Step D design v2 ([open-webui-matched-deletion-protocol.md](../../../docs/ml1/open-webui-matched-deletion-protocol.md), commit `aa11bd2`, `ML1-024`, `ML1-025`, clarified 2026-12-29 for P05F1 `schema_version: 2` volume-root `mode`/`uid`/`gid` checks and `W_obs` calibration wording, not yet executed). Leave its run ID blank until Step F runs exist. It uses a predeclared common deadline `t_deadline = t_act0 + W_obs` (numeric `W_obs`, `t_settle_min`, and `delta_max` TBD pending calibration/Step F), explicit `:8311`/`:8312` ports with `external: true` volume overrides, symmetric target+retained preservation in `C1`, and never runs pre-deletion `qualify_baseline.py` on `D1`.
- [Native file-deletion call flow](open-webui-native-delete.svg) is **source-derived behaviour only** (not yet executed at runtime; disclosure-sanitized public methodology edition), traced from immutable Open WebUI `v0.13.5` commit `926f826e` ([open-webui-native-deletion-study.md](../../../docs/ml1/open-webui-native-deletion-study.md), `ML1-026`, `ML1-027`). It displays the documented sequential execution order top-to-bottom with distinct visual styling for sequential inline/awaited steps, the conditional KB loop, unawaited background tasks, and the HTTP response boundary (side note marks vector-store effect unverified pending Step F; detailed unconfirmed product-specific observations are withheld privately pending Step F and supervisor review). Keep its `source_run_id` blank; it motivates prospective hypotheses `H1`–`H5` and never counts as experimental evidence.
- [Integrated offline P05 engineering pipeline](p05-offline-pipeline.svg) depicts **implemented offline infrastructure v4 tested with synthetic fixtures only** (`F1` published at `6c9fef3`, F2 shared `validate_preparation_report` + `schema_version: 2`, and draft `F3`–`F7` `schema_version: 4` under `ml/apps-audit/pilot/`, showing fail-closed `completed=False` / `delete_outcome='unknown'` / simulator defaults, shared `validate_evaluation_record`, `F2+F3 handoff`, `T0/C1 gate`, 8 interruption stages, cross-bundle ID, non-promoting origin, `app_version` homogeneity, shared-seed dependence CI suppression, and asymptotic Wilson score 95% CI via `ml1Wilson1927Score`). Keep its `source_run_id` blank; zero live Docker, HTTP, calibration, or deletion runs exist.
- Cite `ml1SQLiteWAL` for checkpoint behaviour (`2.1`, `3.1`–`3.2`), `ml1SQLiteFTS5` for FTS5 backing content (`9.4`) and its separate `secure-delete` option (`6.13`), `ml1SQLiteHowToCorrupt` for keeping database and WAL/journal files together, `ml1SQLiteSecureDelete` for freelist retention and the virtual-table/shadow-table limitation, `ml1DockerVolumes` for `volume-nocopy` cloning and backup/restore, `ml1ComposeVolumes` for `external: true` / `name` volume adoption, `ml1GNUTarPOSIX` for PAX nanosecond `mtime` headers vs `ustar` (independent URL verification pending), `ml1OpenWebUIv0135Source` for the pinned `v0.13.5` backend source lines, and `ml1Wilson1927Score` for the asymptotic Wilson score 95% interval (bibliographic metadata verified only; full article text not read). The run record supports our counts. The Carlini paper is related work identified after the pilot. It does not validate this storage audit or establish what a model remembers.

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
