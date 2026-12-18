# Retention holds (vd.retention, OFF by default)

Status: **built and tested, switched off.** The rules themselves (which data types, how long, what
law) require team agreement. Every number in this repo is a placeholder.

## The problem

Some data may have to be kept even after a user asks for deletion: for example access logs a rule
says to keep for a year, or anything under a legal hold. If the control plane deletes them, it
ignores that rule. If it skips them silently and still says VERIFIED, the proof is a lie.
(This project claims verifiable deletion, not legal compliance: the rules are inputs we are given.)

## The default meaning of VERIFIED (when retention is on)

> **VERIFIED = every piece that no retention rule keeps is proven gone, and every piece a rule
> keeps is listed on the request with its data type, rule source and date (or "HOLD").**

So VERIFIED never hides what was kept: `GET /api/v1/deletion-requests/{id}` has a `retained` list,
and the VERIFIED event's reason says "N piece(s) retained by retention rules". With retention off,
`retained` is always empty and nothing changes.

Why not a new status like VERIFIED_WITH_HOLDS? It would change contract 2's status list, which
Mahi's dashboard reads. If the team prefers that, it is a small change; this page is the place to
record the decision.

## How it works

1. **Data type of a piece**, from `vd.retention.data-types`: key `store/KIND`, else `store`, else
   `KIND`; no match means `unclassified`, which has no rule and is deleted at once.
2. **Decision**, from the `retention` module's engine: no rule = delete now; `keep-for` = keep until
   *basis + keep-for*; `hold: true` = keep until a person removes the rule.
3. **Basis**: the moment the deletion request was made. Stored on the request
   (`retention_basis_at`) so a follow-up inherits it: "keep 365 days" never restarts.
4. Kept pieces are written to `retained_piece` and **no command is sent for them**. Everything else
   goes through the normal flow and the normal proof rule.
5. **On VERIFIED** the lineage graph removes only what was deleted. Kept pieces are linked straight
   to the subject so they stay findable even if their parent document was removed, and the
   subject is unfrozen (new uploads are allowed again).
6. **Release job** (`MaintenanceJobs.releaseEndedRetention`, every `vd.deletion.jobs-interval`):
   for a finished request whose kept pieces reached their date, it files a **follow-up request**
   (reason `RETENTION_EXPIRED`, idempotency key `retention-release:<request id>`). The follow-up:
   - takes over all of the earlier request's kept rows (`superseded_by`),
   - deletes **only those pieces**, never data the subject uploaded after the first deletion,
   - keeps again whatever is still not due (later dates, holds), and gets its own release later.
   It waits while the subject has another request open.

## Configuration

```yaml
vd:
  retention:
    enabled: true
    rules:
      - { data-type: access-log, keep-for: 365d, source: "placeholder: check DPDP Rules" }
      - { data-type: legal-hold, hold: true, source: "court order (synthetic)" }
    data-types:
      "[postgres/ROW]": access-log   # brackets keep the "/" in a Spring map key
      "[minio]": legal-hold
```

The app refuses to start if a rule has both or neither of `keep-for` and `hold`, or a data type
appears twice: a wrong retention table either deletes what must be kept or keeps what must go.

## Known limits (honest list)

- **Holds are per data type, not per subject.** A real legal hold names a person ("keep everything
  of user X"). That needs an admin API and an audit trail; not built.
- **Lifting a hold** means removing the rule and filing a new request for the subject by hand.
- **A user who asks again** while pieces are kept starts a new request with its own basis; the
  earlier request's release still fires on the earlier date, so the earliest date wins. Correct,
  but the second request lists the same pieces as kept until then.
- **A kept piece that became shared** (another user uploaded the same content later) is not deleted
  by the follow-up, because shared pieces are never deleted. It stays in the graph under both.
- **Model shards** follow the same rules as any piece. Whether a training set can be "held" while
  the model must unlearn is a question for ml3.

## Tests

- `RetentionEngineTest` (retention module): the engine with a fixed clock.
- `RetentionPolicyTest`: data-type matching, the off switch, bad configuration.
- `RetentionFlowTest`: kept pieces get no command and are listed; VERIFIED reason names them; the
  follow-up after 366 days deletes only the kept piece (not a newer upload) and carries the hold;
  a request where everything is kept is VERIFIED at once with nothing sent.
- `LineageServiceTest.partialCleanupKeepsRetainedPiecesReachableAndUnfreezesTheSubject`.
