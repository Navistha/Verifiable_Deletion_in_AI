# Paper workflow

Use the files in `sections` as working drafts. Distinguish proposed work, observed results and limitations. Before submission, reproduce each table on a fresh checkout and complete the citation checks.

| Draft | Evidence needed before publication |
| --- | --- |
| [Control plane](sections/method-control-plane.md) | State history and retry, outage and duplicate-result tests |
| [Lineage](sections/lineage-design.md) | Predicted targets against independent app scans, including shared ownership |
| [Comparison](sections/fides-comparison-method.md) | Matched deployments, real handlers, identical baselines and independent scans |
| [Threat model](sections/threat-model.md) | Explicit limits on store trust, held data, model evidence and physical erasure |

Java 1 owns these four drafts. Assign one owner per new section in CODEOWNERS. Avoid concurrent edits to the same section. Keep figures under `figures/<owner>` with a producing script or run ID. Add BibTeX to `refs/<owner>.bib` and verification details to `provenance/<owner>.csv`. ML 1 maintains `build` for assembly. Keep generated PDFs and large inputs outside the source tree.


## From evidence to a figure

For each figure, add one row to `figures/<owner>/index.csv`. Give the image filename, caption, run ID, plotting script, revision, target section and reviewer. Use the same citation key in `refs/<owner>.bib` and `provenance/<owner>.csv`. The verification row identifies the claim and its page or section. Follow the [assembly instructions](build/README.md).
