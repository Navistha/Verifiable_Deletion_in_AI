# Fides comparison

Run from this directory with JDK 25. Use `java score/Score.java --self-test` to check the synthetic fixtures. These numbers are invented. They are not experimental results.

For a real comparison use a fresh, identical seeded environment per tool. Use real handlers. Read fides/erasure-policy.md before running Fides. Never run erasure against a shared or personal database.

1. Use simple synthetic IDs without quotes, commas or newlines. Set COMPOSE_PROJECT to the running Compose project (default java1). Run `bash ground-truth/refapp-scan.sh before runs/trial`. Inspect orphans.csv and confirm actual starting objects and cache entries independently. The baseline derives these two locations from SQL.
2. Record each requested subject in claims.csv. Wait for the tool's final response. Record the result honestly, including failures.
3. Run `bash ground-truth/refapp-scan.sh after runs/trial lineage` or replace lineage with fides. Treat any inconclusive scan as a failed trial. Preserve the input and logs separately.
4. Run `java score/Score.java runs/trial`. Compare only matching baseline data and request sets. Report the counts and the configuration used.

| File | Exact header |
| --- | --- |
| ground-truth.csv | subject,store,kind,locator |
| after-<tool>.csv | store,locator |
| claims.csv | tool,subject,claimed_complete,evidence |

Use true or false for claimed_complete. One physical piece can have several owners. A piece must remain if an owner was outside the request set. The SQL scanner checks unchanged fingerprints, so masked content can count as gone. This metric alone cannot establish physical erasure or model forgetting.

## Recheck the historical input

See [two Fides-only runs](runs-dry/README.md). These synthetic PostgreSQL and pgvector fixtures exercise the scorer. The commands read saved CSVs and do not launch Fides.

```sh
java score/Score.java runs-dry/2026-11-27-refapp-fides-dry
java score/Score.java runs-dry/2026-11-27-refapp-fides-dry-variant
```

Expected coverage is 16/28 and 8/14 respectively. Compare the output with `scores.md` inside each run. This is a regression check, separate from the planned head-to-head study.
