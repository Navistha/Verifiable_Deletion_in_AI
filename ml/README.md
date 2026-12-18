# ML work areas

These are planned components. The directories reserve agreed locations. Each runnable Python project should pin its Python version and dependencies, keep a local `.venv` and provide a test command with its first implementation. Never commit real user data, weights, secrets or generated contract classes.

## ML 1 · apps-audit

[Open WebUI](apps-audit/deployments/open-webui/pin.yaml.example) · [Dify](apps-audit/deployments/dify/pin.yaml.example) · [RAGFlow](apps-audit/deployments/ragflow/pin.yaml.example) · [Canaries](apps-audit/canaries/README.md) · [Scanners](apps-audit/scanners/README.md) · [Survival rows](apps-audit/audit-runs/survival.csv)

Copy each deployment template after inspecting the running app. Append one observed store result at a time to `survival.csv`. Use synthetic identifiers. Keep unknown counts blank and record why a scan was inconclusive.

1. In `deployments/{open-webui,dify,ragflow}` save Compose, a seed script, image digest, date and verified store inventory for each app. Tell Java 1 before changing a pin.
2. In `canaries` assign a unique marker per synthetic user and document. Use the same registry for native deletion, Fides and the bus. Recreate the same baseline separately for each.
3. In `scanners` implement Chroma and Weaviate inspection, nearest-neighbour probes and a compaction/rebuild worker. Accept the shared envelope and emit scan evidence. Exercise retries and dead letters with Java 2.
4. In `audit-runs` save small CSV or JSON survival rows by run, tool, app and store. Identify the scan method and record inconclusive scans separately. Send rows to the dashboard and compare with Java 1's predicted locations.

See [deployment inputs](../docs/java1/three-apps-and-fides.md) and the [early handover](early-ml/HANDOVER.md). ML 1 owns the temporary work until the receiving owner reruns it.

## ML 2 · models

| Folder | Output | Acceptance check |
| --- | --- | --- |
| [data](models/data/README.md) | Dataset card, owner tags and seeded train/test/forget/retain split | Rebuild the same split and check owner leakage |
| [tier1](models/tier1/README.md) | Head on frozen embeddings, retain-only twin and per-run configuration | Compare at least five seeds and agree SISA shards with ML 3 |
| [checks](models/checks/README.md) | Output, membership, representation and relative statistical tests | Return statistic, threshold and decision. Calibrate on controls and report false passes with 95% intervals. |
| [tier2-lora](models/tier2-lora/README.md) | Optional PEFT configuration | Start only after the second go/no-go decision and a compute budget |

## ML 3 · unlearning

| Folder | Output | Acceptance check |
| --- | --- | --- |
| [methods](unlearning/methods/README.md) | Retain-set fine-tuning, NegGrad+ or SCRUB, SISA shard retraining, full retraining | Same interface. Compare GPU time with a full retrain. |
| [ladder-study](unlearning/ladder-study/README.md) | Random and single-user forget sets at 0.1%, 1%, 5% and 10% | At least five seeds, streams of 50 and relearning checks. Record where each step suffices. |
| [gate](unlearning/gate/README.md) | Step selection rule exported as JSON | Compare with four baseline policies. Save versions alongside results. |
| [mediator](unlearning/mediator/README.md) | Development-only FastAPI stubs and validation | Check proposed messages against schemas. Exclude stubs from release runs. |
| [worker](unlearning/worker/README.md) | RabbitMQ consumer for model tasks | Return attempt and check evidence. Test redelivery, a failed check and a silent worker. |

See [model evidence](../docs/java1/unlearning.md) and [contract changes](../contracts/CHANGELOG.md). Keep reusable large artifacts in `shared/<owner>` and commit their metadata under `registry/<owner>`.
