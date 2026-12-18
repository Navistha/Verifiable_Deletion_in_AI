# ML 2 · Mridul

Models, retained-data twins and forgetting checks. Agree on owner tags and reproduce the split from ML 1. Run a retain-only baseline before calibrating a check.

## Work areas

- [Read the ML workflow guide](../../ml/README.md)
- [Dataset and tags](../../ml/models/data/README.md)
- [Baseline and twin](../../ml/models/tier1/README.md)
- [Forgetting tests](../../ml/models/checks/README.md)
- [Optional LoRA](../../ml/models/tier2-lora/README.md)
- [Incoming transfers](../../ml/early-ml/HANDOVER.md)

## Where your outputs belong

| Output | Destination and timing |
| --- | --- |
| Reusable setup | [Your scripts](../../scripts/ml2/). Document the command and expected result here when it changes. |
| Small run results | [Your experiments](../../experiments/ml2/). Copy the template for each run and record split version, seed, check statistic, threshold and uncertainty. |
| Large artifact | Store the retain-only twin under `shared/ml2/` outside Git. Put its version and checksum in [your registry](../../registry/ml2/). |
| Figure | Save the plot and update [your figure index](../../paper/figures/ml2/index.csv). An example is false-pass rate by threshold. |
| Citation | Add the reference to [your BibTeX file](../../paper/refs/ml2.bib) and the check to [your provenance file](../../paper/provenance/ml2.csv). |
| Work record | Update [hours.csv](hours.csv) weekly. At each [checkpoint](../checkpoints/), supply the `ml2` row with evidence and blockers. |

[All roles](../../README.md) · [Documentation rules](../../DOCUMENTATION.md) · [Workflow](../architecture/README.md)
