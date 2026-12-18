# Early ML handover

ML 1 prepares these items. Keep the status blank until the receiving owner records a commit and a passing local rerun. Reconcile open items at week 12 and transfer in week 13. Preserve history and update CODEOWNERS after acceptance.

| Week | Item | Folder | Hands over to | Reviewed by | Status |
| --- | --- | --- | --- | --- | --- |
| 2 | Yelp split file | [split](split/handover.yaml.example) | ml2 | ml2 | |
| 3 | Cached frozen embeddings (shared/ml1/) | [embeddings](embeddings/handover.yaml.example) | ml2 | ml2 | |
| 5 | Retrained twin pipeline (5 seeds) | [twin](twin/handover.yaml.example) | ml2 | ml2 | |
| 6 | NegGrad+ (hard deadline: end of week 6) | [neggrad](neggrad/handover.yaml.example) | ml3 | ml3 | |
| 9 | Output-level check | [output-check](output-check/handover.yaml.example) | ml2 | ml2 | |
| 10 | SCRUB | [scrub](scrub/handover.yaml.example) | ml3 | ml3 | |
| 11 | Representation probe | [rep-probe](rep-probe/handover.yaml.example) | ml2 | ml2 | |

Handover rule: counts only after the new owner has copied the item and its tests pass on their own machine. Note any numerical difference from the M4 in the checkpoint note.

Open the item folder and copy `handover.yaml.example` when preparing a transfer. The recipient fills in the rerun result. Link the completed record from the status column.

## Destination after acceptance

- `split` goes to `ml/models/data`. Store the frozen embedding pipeline with the model code and the cached output in `shared/ml1`. Record the checksum.
- `twin` goes to `ml/models/tier1`. Use at least five seeds. Move `output-check` and `rep-probe` to `ml/models/checks` with their tests.
- `neggrad` and `scrub` go to `ml/unlearning/methods` with configurations and tests. Transfer the test data references alongside the code.
