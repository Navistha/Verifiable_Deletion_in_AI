# Java 2 · Mahi

Store handlers, audit, verdict and dashboard. Start with the PostgreSQL handler. Coordinate its locator and evidence with Java 1 before extending the other stores.

## Work areas

- [Read the Java modules guide](../../platform/README.md)
- [All seven handlers](../../platform/handlers/README.md)
- [Audit](../../platform/audit/README.md)
- [Verdict](../../platform/verdict/README.md)
- [Dashboard](../../platform/dashboard/README.md)
- [Erasure study](../../studies/storage-erasure/README.md)
- [Failure study](../../studies/reliability-stores-log/README.md)
- [Locator agreement](../java1/LOCATORS.md)

## Where your outputs belong

| Output | Destination and timing |
| --- | --- |
| Reusable setup | [Your scripts](../../scripts/java2/). Document the command and expected result here when it changes. |
| Small run results | [Your experiments](../../experiments/java2/). Copy the template for each run and record cleanup mode, scan method, surviving markers and time to verification. |
| Large artifact | Store the synthetic store snapshot under `shared/java2/` outside Git. Put its version and checksum in [your registry](../../registry/java2/). |
| Figure | Save the plot and update [your figure index](../../paper/figures/java2/index.csv). An example is cleanup cost by store. |
| Citation | Add the reference to [your BibTeX file](../../paper/refs/java2.bib) and the check to [your provenance file](../../paper/provenance/java2.csv). |
| Work record | Update [hours.csv](hours.csv) weekly. At each [checkpoint](../checkpoints/), supply the `java2` row with evidence and blockers. |

[All roles](../../README.md) · [Documentation rules](../../DOCUMENTATION.md) · [Workflow](../architecture/README.md)
