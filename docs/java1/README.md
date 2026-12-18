# Java 1 · Amaan

Control plane, lineage, reference app and comparison. Trace a synthetic request from the API through the outbox. Confirm which locations survive a shared upload.

## Work areas

- [Read the Java modules guide](../../platform/README.md)
- [Shared Java types](../../platform/common)
- [Control plane](../../platform/control-plane)
- [Reference app](../../platform/reference-app)
- [Optional graph work](../../platform/graph-stores/README.md)
- [Contracts](../../contracts/CHANGELOG.md)
- [Fides comparison](../../studies/fides-comparison/README.md)
- [Failure fixtures](../../studies/reliability-control-plane/README.md)
- [Reproduction](../../scripts/clean-clone/README.md)
- [Locators](LOCATORS.md) · [Request states](state-machine.md) · [Retention](retention.md) · [Unlearning](unlearning.md) · [External apps](three-apps-and-fides.md)

## Where your outputs belong

| Output | Destination and timing |
| --- | --- |
| Reusable setup | [Your scripts](../../scripts/java1/). Document the command and expected result here when it changes. |
| Small run results | [Your experiments](../../experiments/java1/). Copy the template for each run and record request ID, attempt, terminal state and eligible target count. |
| Large artifact | Store the reference-app seed under `shared/java1/` outside Git. Put its version and checksum in [your registry](../../registry/java1/). |
| Figure | Save the plot and update [your figure index](../../paper/figures/java1/index.csv). An example is request completion by store. |
| Citation | Add the reference to [your BibTeX file](../../paper/refs/java1.bib) and the check to [your provenance file](../../paper/provenance/java1.csv). |
| Work record | Update [hours.csv](hours.csv) weekly. At each [checkpoint](../checkpoints/), supply the `java1` row with evidence and blockers. |

[All roles](../../README.md) · [Documentation rules](../../DOCUMENTATION.md) · [Workflow](../architecture/README.md)
