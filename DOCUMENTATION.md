# Team documentation rules

Use CODEOWNERS for reviewers. Put changes in the same pull request as the behavior they describe. Each owner records the command run and observed outcome in the PR. Leave unchanged files alone.

| File or location | Writer and reviewer | What to record | When |
| --- | --- | --- | --- |
| README.md | Java 1, affected service owner reviews | Prerequisites, shortest working demo, ports, shutdown and limits | Setup changes and before each demo |
| DOCUMENTATION.md and CODEOWNERS | Java 1 with affected owners | Ownership and workflow changes | On handover or team agreement |
| contracts/CHANGELOG.md | Java 1 and ML 3, plus producers and consumers | ID, old and new version, compatibility, migration, actual approvals. Update schema and valid/invalid examples together | Every contract change, before merge |
| docs/java1/LOCATORS.md | Java 1 with Java 2 and ML 1 | Store, owner, format, example, scope of deletion | Any locator or handler change |
| docs/java1/state-machine.md, retention.md, unlearning.md | Java 1 with affected Java 2 or ML owner | Transitions, guarantees, exceptions and policy defaults | When behavior changes |
| studies/fides-comparison/README.md and fides/erasure-policy.md | Java 1 with scanner owner | Reproduction commands, input format and policy | Method or environment changes |
| docs/checkpoints/month-NN/summary.md | Each owner supplies a row, Java 1 consolidates | Evidence link, blocker, decision, next owner | Monthly and at the final checkpoint |
| paper/sections and paper/provenance | Named section author, one teammate checks | Claim, source or run ID, limitations | Before citing or revising results |
| [Architecture](docs/architecture/README.md) and [decisions](decisions/README.md) | Java 1 and affected owners | Flow, scope, trade-offs, compatibility and pending agreements | Before an interface, ownership or deployment change merges |
| [App inputs](docs/java1/three-apps-and-fides.md) | Java 1 with ML 1 | App versions, store inventory, mappings and known gaps | Each deployment pin or mapping change |
| [ML](ml/README.md) and [handover](ml/early-ml/HANDOVER.md) | ML 1 with receiving ML owner | Inputs, destination, test command, result and discrepancies | At each delivery and again when the recipient reruns it |
| [Studies](studies/README.md) and [paper](paper/README.md) | Study or section owner with one independent teammate | Protocol, limitations, source and run references | Before data collection and again before publishing |
| `docs/<owner>/hours.csv` | Each owner | Date, task, actual hours and evidence link | Weekly from week 1. Revisit estimates after month 1. |
| Local component README | Folder owner with the consumer | First input, expected output, test command and next handoff | When implementation starts, then with behavior changes |
| Run and artifact templates | Each role owns its own records | Run configuration, results, checksum and evidence path | Copy per run or version. Change the template only when the format changes. |
| Deployment and handover templates | ML 1 prepares. Recipient verifies. | Pin and store inventory, or the exact rerun and discrepancy | At each pin or transfer |
| Figure and citation records | Author and a second checker | Run ID, source, revision and claim | With every figure or cited claim |

## Keep documentation useful

1. Start in the [workflow and ownership map](docs/architecture/README.md). Change the closest existing guide in the same pull request as the behavior. Give an input, expected outcome and a command or test that checks it. Mark unfinished work as planned. Use CODEOWNERS for routing and collect both contract signatures explicitly.
2. Create a README only when a work area has distinct setup, a protocol or a handover. Link it from the nearest guide. No placeholder READMEs, repeated ownership rules, personal tutorials, reviews, raw logs or weekly diary files. Keep commands in the root guide unless a component has its own procedure.
3. At `docs/checkpoints/month-01` through `month-09` and `month-final`, each owner supplies one row in `summary.md`. Java 1 consolidates the rows, status and decision on the checkpoint date. The prompts are blank until the team records an outcome. Use `docs/<owner>` for reusable runbooks.
4. Keep `infra/base.yml` shared changes coordinated. Keep per-owner jobs in `.github/workflows`. Only `ci-java1.yml` ships here. Add other jobs with their code. An always-running gate is planned. Rotate the clean-clone check before each milestone.
5. Use [study and data conventions](studies/README.md) for `experiments`, `registry`, `shared` and `scripts`. Give a new work area a useful first file and link it from the owner page. Use `python scripts/prepare-layout.py` to check the agreed folders. It never writes files. Add a Java module to Maven only once it has a working POM and tests. Java 2 can aggregate handler modules in its own POM.

## Starting a work area

Open [your role](README.md) first. A local guide gives the goal and first check. Replace planned instructions with a working command and observed result in the same pull request as the implementation. A `.example` file is a form to copy. Leave the original blank for the next person. Header-only CSVs accept real rows directly. Keep one copy of each result and link to it elsewhere.

For example, Java 2 can start in the [Redis handler](platform/handlers/redis/README.md), implement the test, copy the [run template](experiments/java2/run.yaml.example) to `experiments/java2/redis-001/run.yaml`, then link the observed result in the current checkpoint. Suggested names and prompts do not establish a new deadline or an approval.


## Checkpoint links

[01](docs/checkpoints/month-01/summary.md) · [02](docs/checkpoints/month-02/summary.md) · [03](docs/checkpoints/month-03/summary.md) · [04](docs/checkpoints/month-04/summary.md) · [05](docs/checkpoints/month-05/summary.md) · [06](docs/checkpoints/month-06/summary.md) · [07](docs/checkpoints/month-07/summary.md) · [08](docs/checkpoints/month-08/summary.md) · [09](docs/checkpoints/month-09/summary.md) · [final](docs/checkpoints/month-final/summary.md)
