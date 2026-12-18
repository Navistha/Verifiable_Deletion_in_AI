# Deletion request state machine

The code version of this page is `platform/control-plane/api/.../request/RequestStateMachine.java`.
If the two ever disagree, the code wins and this page is the bug.

```mermaid
stateDiagram-v2
    [*] --> RECEIVED : POST /api/v1/deletion-requests
    RECEIVED --> FANNED_OUT : lineage plan found data, one command per store queued
    RECEIVED --> VERIFIED : lineage graph has nothing for this subject
    RECEIVED --> FAILED : empty plan no longer matches ownership
    FANNED_OUT --> VERIFIED : every store proved its deletion (completion rule)
    FANNED_OUT --> PARTIALLY_DONE : a store gave up or sent a result that is not proof
    FANNED_OUT --> EXPIRED : deadline passed first
    PARTIALLY_DONE --> VERIFIED : store fixed and retried
    PARTIALLY_DONE --> FAILED : closed by a person
    PARTIALLY_DONE --> EXPIRED : deadline passed
    VERIFIED --> [*]
    FAILED --> [*]
    EXPIRED --> [*]
```

| From | To | Triggered by | Where in code |
| --- | --- | --- | --- |
| (new) | RECEIVED | API call | `DeletionService.submit` |
| RECEIVED | FANNED_OUT | same call, after planning | `DeletionService.submit` |
| RECEIVED | FAILED | eligible pieces changed before empty-plan cleanup | `DeletionService.evaluate` |
| RECEIVED | VERIFIED | same call, empty plan | `DeletionService.submit` |
| FANNED_OUT | VERIFIED / PARTIALLY_DONE | a store result arrives, or the retry job gives up on a store | `DeletionService.evaluate` |
| FANNED_OUT, PARTIALLY_DONE | EXPIRED | expiry job | `DeletionService.expireOverdue` |
| PARTIALLY_DONE | VERIFIED | `POST /{id}/retry` (admin) reopens failed stores; their new results arrive | `DeletionService.retry`, then `evaluate` |
| PARTIALLY_DONE | FAILED | `POST /{id}/close` with a reason (admin) | `DeletionService.close` |

An empty plan can move from RECEIVED to FAILED if its ownership check fails. A planning exception instead rolls back the transaction. Retry the same intent with the same key after resolving the cause.

Per store, a task moves `PENDING -> REPORTED` (a result arrived) or `PENDING -> GAVE_UP`
(`vd.bus.max-attempts` commands sent with no acceptable answer). A `FAILED` result keeps the task
`PENDING` until the attempts run out, so the retry job resends it after the backoff.

Every change is written to `request_event`, so `GET /api/v1/deletion-requests/{id}` shows the full
history, AND published as a contract 2 event on the topic exchange `vd.events` (routing key
`request.<STATUS>`, through the outbox), so the dashboard can follow along without polling.

Per store, what can happen to a result:

| Result | Task state | Effect |
| --- | --- | --- |
| proof (DELETED + cleanupForced + clean scan, NOT_FOUND + clean scan) | REPORTED | counts towards VERIFIED |
| DELETED / NOT_FOUND without proof | REPORTED, note "not proof" | request ends PARTIALLY_DONE |
| FAILED, attempts left | PENDING, retry after backoff | resent by the retry job |
| FAILED, no attempts left | GAVE_UP | request ends PARTIALLY_DONE |
| FAILED for an older attempt than the latest one sent | unchanged | ignored ("stale") |
| any result for a store that has no queue | (task created GAVE_UP at submit) | request ends PARTIALLY_DONE |
| RETAINED_SHARED on a dispatched target | REPORTED | blocks verification until ownership is reconciled |
| duplicate message id | unchanged | ignored |
| broken message, unknown request, store never asked | unchanged | sent to `vd.dead` with header `x-vd-reject-reason` |

## Models (unlearning)

A subject whose data trained a model also gets one task per model, named `model:<model>`. It
follows the same task states and the same retry rules, but its proof is an unlearning report with
passing forgetting checks (contract 7a), not a deletion scan. Under the default STRICT policy an
unproven model keeps the request out of VERIFIED. The request's `modelBranch` field shows
NOT_APPLICABLE (no model), PENDING (waiting), REPORTED (inspect evidence and request status) or NOT_COVERED (not proven).
Details: `unlearning.md`.

## Concurrent activity

The reference app holds a shared transaction lock for the subject while it records lineage and writes stores. Freeze takes the matching exclusive PostgreSQL lock without waiting. Busy uploads return a conflict to the deletion caller, who can retry with the same key. Both apps must share a database. Other apps need their own coordination before this guarantee applies.

A result at or beyond the deadline expires an eligible request even between scheduler ticks. Future attempt numbers are rejected. A clean scan with surviving locations fails verification. VERIFIED covers eligible targets only. Check retained data and shared ownership separately. Stub results never establish real erasure.

## Evidence across retries and changes in ownership

Only a result for the currently dispatched attempt can count. A retry clears the prior result when its command is queued. At completion the control plane locks reachable nodes in ID order, refreshes ownership and compares the eligible pieces with the stored commands. A mismatch keeps the graph intact and blocks VERIFIED. Close a PARTIALLY_DONE request with the reason, then resubmit with a new key to plan against current ownership. If an empty plan changed before completion, the request fails and can be resubmitted directly.

## Ownership and retry checks

Shared pieces are excluded before sending commands. A handler returning RETAINED_SHARED for an exclusive target now blocks verification. Reconcile ownership before retrying. New owners cannot attach to a piece with a frozen ancestor. A known content hash cannot be silently replaced. For changed content use a fresh locator.

Reuse a request key only for the same subject and reason. The first deadline remains authoritative. An expired partial request cannot be retried. A release requires a due, unsuperseded retention record. Status event summaries fit the 4,000-character contract limit.
