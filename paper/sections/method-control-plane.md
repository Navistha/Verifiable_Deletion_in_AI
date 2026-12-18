# Method: the deletion control plane (java1 draft)

Java 1 working draft. Test names identify checks to run. Cite an execution report before claiming that a test passed.

## 1. What the decision covers

VERIFIED concerns eligible reported pieces under the selected policy. PARTIALLY_DONE exposes missing evidence and permits intervention. EXPIRED and FAILED record deadline or closure problems, including an inconsistent empty plan. A stub run can exercise these states without proving real deletion.

## 2. Request lifecycle

The state machine has six states (RECEIVED, FANNED_OUT, PARTIALLY_DONE, VERIFIED, FAILED, EXPIRED)
and a fixed table of allowed moves (`RequestStateMachine`, `docs/java1/state-machine.md`). A
request moves through these steps:

1. **Validate.** The request is checked against contract 1 (JSON Schema) before anything else;
   an invalid request is rejected with the list of violations.
2. **Deduplicate.** A caller-chosen idempotency key makes resubmission safe: the same key for the
   same subject and reason returns the original request. A change to either is refused
   [`EndToEndTest.sameIdempotencyKeyReturnsTheSameRequest`].
3. **One open request per subject**, enforced by a check and by a partial unique index, so two
   concurrent requests cannot plan the same pieces.
4. **Freeze, then plan.** The subject is frozen in the lineage graph (new uploads refused) and the
   graph is read to find every piece the subject owns, grouped by store (section 3).
5. **Fan out.** One command per store (contract 3a, inside a contract 3 envelope) and one unlearn
   request per model (contract 7) are written to an outbox table *in the same database
   transaction* as the request, and a relay publishes them to RabbitMQ with publisher confirms.
6. **Collect results.** Each store's handler replies with contract 4. Results are deduplicated by
   message id, stale results cannot supply proof, and a malformed or
   unexpected result goes to a dead-letter queue with the reason attached.
7. **Retry.** A store that fails or stays silent is retried with exponential backoff up to a
   per-task budget; a model is given a much longer silence window (12 hours by default), because
   retraining takes hours, not seconds [`UnlearningFlowTest`].
8. **Decide.** After every result the completion rule (section 4) decides VERIFIED, waiting, or
   PARTIALLY_DONE. On VERIFIED the eligible lineage is cleaned and a
   tombstone keyed by an HMAC pseudonym records that a deletion happened.

Every state change is appended to a history table and published as contract 2 on a topic
exchange, through the same outbox.

## 3. Lineage graph

See `lineage-design.md`. In short: a directed graph from SUBJECT to DOCUMENT to derived pieces
(chunks, embeddings, cache entries, model shards), each piece identified by (kind, store, locator).
A piece reachable from two subjects is *shared* and is never deleted on behalf of one of them.

## 4. Verified completion rule

A store's report counts as proof only if (`CompletionRule.problemWith`):

- outcome DELETED with forced cleanup and a scan that found nothing, or
- outcome NOT_FOUND with a scan that found nothing.

RETAINED_SHARED for a dispatched target blocks verification. Shared pieces should already have been excluded.

A model's report counts as proof only if at least one forgetting check ran and all passed
(`CompletionRule.problemWithUnlearning`). Under the default STRICT policy an unproven model keeps
the request out of VERIFIED; STORES_ONLY records the model branch as NOT_COVERED instead.

When retention is switched on, pieces a retention rule keeps are not commanded; VERIFIED then means
*every piece no rule keeps is proven gone*, and the kept pieces are listed with their rule and date
(`docs/java1/retention.md`).

## 5. Reliability mechanisms and how each is tested

| Failure | Mechanism | Test |
| --- | --- | --- |
| crash between saving a request and sending its commands | transactional outbox | `brokerDownBetweenSavingAndPublishingLosesNothing` |
| the same result delivered twice | `processed_message` keyed by message id | `theSameMessageDeliveredTwiceIsHandledOnce` |
| a late FAILED from an older attempt | attempt number echoed and compared | `staleFailureIsIgnored…` |
| many results at the same instant | request row lock (`select … for update`) | `manyResultsAtTheSameMomentVerifyTheRequestExactlyOnce` (8 threads) |
| an upload committing while a deletion is planned | shared upload lock and exclusive freeze attempt | `UploadDeletionRaceTest` (two connections, latches; fails without the lock) |
| a result that can never be valid | dead-letter at once with `x-vd-reject-reason` | `rejectedResultCarriesTheReasonIntoTheDeadLetterQueue` |
| a store with no queue | task created GAVE_UP with an explanation | `storeWithoutAQueueIsNotRetried…` |

## 6. Implementation

Java 25, Spring Boot 4.2, PostgreSQL (request state, lineage, outbox) with Flyway migrations,
RabbitMQ through Spring AMQP, JSON Schema validation of every message (networknt
json-schema-validator), JUnit Jupiter and Testcontainers against real PostgreSQL and RabbitMQ. The rules
that decide outcomes (completion, retention) are plain Java without a framework and are tested in
isolation; time is injected as a `Clock` so tests move it instead of sleeping.

## Not claimed

- No numbers on latency or throughput yet (the reliability study is future work).
- The handlers that actually delete are java2's; until they exist, end-to-end runs use stub
  handlers that *claim* deletion and therefore prove nothing about stores.
- Contracts 1 to 4, 7 and 11 are drafts or proposals until co-signed.
