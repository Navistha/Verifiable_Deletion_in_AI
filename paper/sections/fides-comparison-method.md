# Method: comparison with Fides (java1 draft)

Owner: java1. Status: DRAFT. The harness is built (`studies/fides-comparison`). Two smoke runs
of Fides alone exist (`runs-dry/`). **There are no comparison results yet.**

## Why Fides

Fides (Ethyca, open source) is the closest existing tool. It walks a declared graph from a user's
identity to annotated fields and runs erasure queries. A reviewer will ask why our control plane
is needed. The comparison answers that with data on the same apps and users, not with argument.

## Fairness rules

1. Same synthetic users and uploads (deterministic seed), and a fresh stack for each tool.
2. Ground truth comes from scanners that read the stores and the app's tables before deletion,
   never from either tool's own records.
3. Each tool gets its best effort. Fides is given complete datasets: every column holding user
   content is annotated, including vectors, with the strongest masking strategy that fits each
   column. Variants that might do better are run and reported. The latest release (2.86.2 at the
   time of writing) is checked in its source, not its marketing.
4. Our side runs with java2's real handlers, never the stubs.
5. The same after-scan is applied to both tools.

## Measures

For the users asked to be deleted, each piece counts once, however many owners it has:

| Measure | Definition |
| --- | --- |
| Coverage | pieces all of whose owners were deleted that are gone (removed, or content changed) |
| Derived-data coverage | the same, excluding the uploaded document itself |
| Per-store coverage | coverage split by store |
| Over-deletion | pieces with an owner who was *not* deleted that are gone |
| False completion | users the tool reported complete while one of their pieces remained |
| Evidence | what the tool offers as proof: a scan, a query log, or nothing |
| Setup effort | hours and lines of configuration per app |
| Partial failure | what each tool reports when one store is down during the request |

## Preliminary observation (smoke runs, not results)

The [two historical dry runs](../../studies/fides-comparison/runs-dry/README.md) used three synthetic subjects. After masking, 12 of 12 and 6 of 6 vectors respectively were still detectable. Those runs covered one tool and a limited configuration. Reproduce them and add independent scans before drawing conclusions.

## Threats to validity

- Ground truth for the reference app reads the app's tables. A real scanner (ml1) should replace it.
- Masked rows still exist. Counting changed content as "gone" is right for text and debatable for
  metadata rows. We report both readings.
- Small numbers of users. All runs are on one machine.
- Both tools change between versions. Every result records exact versions and configuration.
