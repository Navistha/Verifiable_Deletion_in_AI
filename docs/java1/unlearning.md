# The unlearning branch (contract 7, PROPOSAL)

Status: **built and tested against a contract java1 proposed. ml3 (Navistha) owns contract 7 and
must accept or change it before anyone builds a real worker on it.** Everything below is what the
control plane does today; if ml3 changes the contract, this page and the code change with it.

## Why there is a branch at all

A store handler can delete a row, a file or a vector. It cannot delete what a model *learned* from
that row. When a subject's document was used for training, the lineage graph holds a `MODEL_SHARD`
piece whose `store` is the model's name (for example `model-tier1`) and whose `locator` says which
training data it was (for example `train-set-3:doc-17`). For those pieces the control plane does
not send a delete command. It asks the ML worker to unlearn them, and waits for a report with
forgetting checks (ml2's membership-inference and canary checks) that show it worked.

## Messages

| Direction | Exchange / routing key | Queue | Envelope type | Payload schema |
| --- | --- | --- | --- | --- |
| control plane -> ML worker | `vd.ml` / `unlearn` | `vd.ml.unlearn` | `UNLEARN_REQUEST` | `07-unlearn-request` |
| ML worker -> control plane | `vd.results` / `unlearn-result` | `vd.results.store` (same as store results) | `UNLEARN_RESULT` | `07a-unlearn-result` |

Same envelope rules as store commands (contract 3): the idempotency key `<requestId>:model:<model>`
is the same on every attempt, the message id is new each time, and a result's `attempt` echoes the
request's. One request per model, listing every training piece of the subject in that model.

## What counts as proof

`CompletionRule.problemWithUnlearning` decides. A result is proof only if:

1. the outcome is `UNLEARNED` or `NOT_TRAINED` (not `FAILED`), and
2. at least one forgetting check ran, and
3. every check passed.

`NOT_TRAINED` ("the data was never in this model") still needs a check. A claim with no evidence is
exactly what this project exists to stop; the lineage graph said the data was used, so the worker
must show otherwise.

`FAILED` is retried with backoff like a store, up to the task's `max_attempts`; a late `FAILED` from
an older attempt is ignored. **Silence is treated differently from a store:** a model that has not
answered gets the request again only after `vd.deletion.unlearning-silence` (12 hours by default),
because a retrain can take hours and the store backoff (30 s, doubling) would give up on a model
that is still working. The API lists model tasks under `stores` as `model:<name>`. Model tasks live in the same `store_task` table as store tasks, under
the name `model:<model>` (store names cannot contain `:`, so the two never collide), and admin
`retry` and `close` work on them the same way.

## The policy switch: what VERIFIED means when a model is involved

`vd.deletion.unlearning-policy` (default `STRICT`):

| Policy | All stores proven, model proven | All stores proven, model not proven | Model branch shown |
| --- | --- | --- | --- |
| `STRICT` | VERIFIED | PARTIALLY_DONE, reason names the model and the failed check | REPORTED / NOT_COVERED |
| `STORES_ONLY` | VERIFIED | VERIFIED, with the model problem in the reason | REPORTED / NOT_COVERED |

STRICT is the default because the paper's claim is "verified deletion", and a model that still
remembers the data contradicts that claim. STORES_ONLY exists for experiments that measure the
stores alone; a request verified under it says `modelBranch: NOT_COVERED` so nobody can mistake it
for full proof. **ml3 decides which one the project uses.**

While any model is still working, the request shows `modelBranch: PENDING` and stays FANNED_OUT.

## Tests

- `UnlearningRuleTest` (completion module): the rule and both policies, without Spring.
- `UnlearningFlowTest` (api): contract 7 is what goes out; passing checks verify; a failing check is
  not proof; FAILED is retried and a stale FAILED is ignored; an unknown model or request is
  rejected to the dead-letter queue; a result with no checks is not proof.
- `EndToEndTest.dataUsedForTrainingIsVerifiedOnlyAfterTheModelProvesItForgot`: through RabbitMQ
  with the stub ML worker (`vd.stub.failing-models`, `vd.stub.leaky-models`).

## Questions for ml3 (Navistha) before contract 7 is signed

1. Are `UNLEARNED`, `NOT_TRAINED`, `FAILED` the right outcomes? Is "partially unlearned" a thing?
2. Which checks are mandatory per method (the escalation gate decides; should the contract name them)?
3. Is one request per model right, or per model *version* (a retrained model is a new artifact)?
4. How long can unlearning take? The control plane waits 12 hours of silence before resending
   (`vd.deletion.unlearning-silence`) and the request deadline is 30 days. Are both right?
5. STRICT or STORES_ONLY as the project default.
