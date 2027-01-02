# ML 1 · Nehal

App deployments, independent scans and early ML. Pin one deployment. Seed two synthetic users and find a marker independently before any deletion.

## Work areas

- [Read the ML workflow guide](../../ml/README.md)
- [Deployment pins](../../ml/apps-audit/deployments)
- [Open WebUI candidate deployment](../../ml/apps-audit/deployments/open-webui/README.md)
- [Matched deletion protocol (P05 Step D, published)](open-webui-matched-deletion-protocol.md)
- [Native file-deletion source study (P05 Step E, published methodology)](open-webui-native-deletion-study.md)
- [Month-01 checkpoint draft & Pilot 1 write-up (P06b, draft)](month-01-checkpoint-draft.md)
- [Retrospective decision-rationale backlog (P00–P05D, draft)](decision-rationale-backlog.md)
- [Early ML readiness assessment (P04a/P06a/P07b/P08a, draft)](early-ml-readiness.md)
- [Audit project environment](../../ml/apps-audit/README.md#python-environment)
- [Canaries](../../ml/apps-audit/canaries/README.md)
- [Scanners](../../ml/apps-audit/scanners/README.md)
- [Offline preservation utilities (P05F1)](../../ml/apps-audit/preservation/README.md)
- [Offline matched-pair preparation helpers (P05F2, draft)](../../ml/apps-audit/preparation/README.md)
- [Offline pilot framework (P05F3–F7, draft)](../../ml/apps-audit/pilot/README.md)
- [Local OpenAI-compatible embedding endpoint (P08b, draft)](../../ml/apps-audit/embeddings/README.md)
- [Audit rows](../../ml/apps-audit/audit-runs)
- [Early transfers](../../ml/early-ml/HANDOVER.md)
- [Java inputs](../java1/three-apps-and-fides.md)
- [Fides compatibility check](../../scripts/ml1/README.md#fides-compatibility-check)
- [Automated checks (CI)](../../scripts/ml1/README.md#automated-checks-ci)
- [Paper assembly](../../paper/build/README.md)
- [Paper records and figures](../../paper/figures/ml1/README.md)
- [Reproduction](../../scripts/clean-clone/README.md)

## Where your outputs belong

| Output | Destination and timing |
| --- | --- |
| Reusable setup | [Your scripts](../../scripts/ml1/). Document the command and expected result here when it changes. |
| Small run results | [Your experiments](../../experiments/ml1/). Copy the template for each run and record app digest, baseline scan, surviving markers and unexpected losses. |
| Large artifact | Store the frozen embedding cache under `shared/ml1/` outside Git. Put its version and checksum in [your registry](../../registry/ml1/). |
| Figure | Save the plot and update [your figure index](../../paper/figures/ml1/index.csv). An example is canary survival by app. |
| Citation | Add the reference to [your BibTeX file](../../paper/refs/ml1.bib) and the check to [your provenance file](../../paper/provenance/ml1.csv). |
| Work record | Update [hours.csv](hours.csv) weekly. Append each attempt, including failures, to the [research log](research-log.md). At each [checkpoint](../checkpoints/), supply the `ml1` row with evidence and blockers. |

[All roles](../../README.md) · [Documentation rules](../../DOCUMENTATION.md) · [Workflow](../architecture/README.md)


## First steps

Check the machine first with `python3.11 scripts/ml1/doctor.py` from the root. Expect `Overall: ready` before deploying anything. Once a deployment's ports are agreed, add them with `--require-ports` so a busy port blocks the result. See [the scripts guide](../../scripts/ml1/README.md) for what each check means.

Before uploading anything to an app, save the synthetic canaries with `python3.11 ml/apps-audit/canaries/registry.py create --seed <number> --name <name>`. Reuse that one registry for every tool. See [the canaries guide](../../ml/apps-audit/canaries/README.md).

Open the deployment template in [Open WebUI](../../ml/apps-audit/deployments/open-webui/pin.yaml.example), [Dify](../../ml/apps-audit/deployments/dify/pin.yaml.example) or [RAGFlow](../../ml/apps-audit/deployments/ragflow/pin.yaml.example). Copy it to `pin.yaml`. Record the actual image digest and store inventory before sharing it with the adapter and handler owners.
