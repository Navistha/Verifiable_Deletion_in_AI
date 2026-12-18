# Fides erasure policy for the comparison

Create one policy (`vd_erasure`) with one erasure rule:

| Setting | Value | Why |
| --- | --- | --- |
| target data categories | `user.content`, `user.unique_id` | everything the dataset marks as the user's |
| masking strategy | `string_rewrite` with `"MASKED"` | `null_rewrite` would break the NOT NULL text columns; this is the best fit Fides 2.86.2 offers for PostgreSQL |
| storage destination | local (for the access part only) | not scored |

Facts checked in the ethyca-fides 2.86.2 source (fides/api/...), 2026-11-26:

- PostgreSQL erasure **masks fields** (UPDATE); rows stay. A collection-level `masking_strategy_override`
  with delete is only used by the BigQuery query config in this version.
- The S3 connector does no privacy-request work (`query_config` raises `NotImplementedError`,
  `retrieve_data` returns `[]`, `mask_data` returns `0`).
- There is no Redis connector.

Re-check all three on the version actually run and note any difference in the results file.
