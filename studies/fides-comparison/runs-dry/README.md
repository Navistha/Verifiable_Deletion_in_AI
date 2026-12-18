# Dry runs: Fides 2.86.2 on the reference app's PostgreSQL tables (2026-11-27)

**What this is:** the first real Fides erasure runs, on the Fides side only. **What it is not:** a
comparison. There is no "lineage" column, because our side needs java2's real store handlers (the
stubs claim deletions without doing them, so scoring them would be meaningless).

## Setup (reproducible)

| Part | Value |
| --- | --- |
| Fides | `ethyca-fides==2.86.2` from PyPI, `fides webserver`, Python 3.13, Celery eager mode, own PostgreSQL DB + Redis 7 |
| App data | `pgvector/pgvector:pg16`, schema `refapp` from the reference app's `V1__reference_app.sql`, filled by `ground-truth/refapp-seed.sql`: 3 users × 2 documents × 3 chunks, one 768-d vector per chunk, a canary in every chunk |
| Not present | MinIO and Redis (the ground truth is cut to `postgres` and `pgvector` pieces for that reason) |
| Fides config | `fides/refapp-dataset.yml`; policy from `fides/erasure-policy.md` (string_rewrite "MASKED" on `user.content` and `user.unique_id`); identity `external_id` = subject id |
| Driver | `fides/run_erasure.py` (REST API: connection, secrets, dataset, policy, one privacy request per user) |
| Scan + score | `ground-truth/refapp-before.sql` / `refapp-after.sql`, `score/Score.java` |

## Results

| Run | Users erased | Fides status | Pieces gone | PostgreSQL rows | Vectors (pgvector) | Claimed complete while data remained |
| --- | --- | --- | --- | --- | --- | --- |
| `2026-11-27-refapp-fides-dry` (dataset as written) | alice, bob | complete, complete | 16/28 (57%) | 16/16 masked | **0/12** | alice, bob |
| `…-variant` (embedding declared `data_type: string`) | carol | complete | 8/14 (57%) | 8/8 masked | **0/6** | carol |

The original experiment recorded these server warnings. Raw logs stay outside the team checkout.

1. **Dataset as written.** Fides masked the document rows (filename, subject id) and the chunk text.
   For the `embedding` field it logged a WARNING, "data_type is either not present on the field or
   not supported for the string_rewrite masking strategy", skipped the field, and marked the
   request **complete**. The 12 vectors computed from the erased text are unchanged.
2. **Variant: typed as string so Fides would try.** PostgreSQL rejected `'MASKED'` as a vector
   (checked by hand: `Vector contents must start with "["`). Fides 2.86.2 then checked whether
   the table exists *without the schema name* (`Table 'ref_embedding' does not exist`, ERROR),
   concluded it did not, skipped the collection (`TableNotFound - Skipping collection`), and marked
   the request **complete**. Source: `fides/api/service/connectors/sql_connector.py`, the masking
   `except` branch calls `table_exists`, which logs the unqualified name.

## How to read this (and what not to claim)

- **Supported by the runs:** with this configuration, Fides 2.86.2 reported both requests
  complete while every vector derived from the erased text stayed in the database. Its status
  alone did not reveal that. The warnings and errors appear only in the server log.
- **Not shown:** that no Fides configuration can erase the vectors. Other options remain: a custom
  masking strategy, making the column nullable, or a delete-capable override in a later
  version. A fair study tries them and reports how much effort each costs.
- The masked rows still exist: masking `user.unique_id` set every erased user's `subject_id` to the
  same value `MASKED`. The scorer counts a piece as gone when its content changed, which is the fair
  reading for text. For rows, it should be stated in the paper.
- 3 synthetic users, one machine, one run each. These numbers come from a smoke test. They are
  not a measurement.
