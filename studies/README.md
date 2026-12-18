# Studies and reproducibility

Use one synthetic dataset and record the exact commit, seed, software versions and commands. Compare identical starting conditions and keep failures in the denominator where the protocol requires them. Report inconclusive scans separately. Stub reports cannot support an erasure claim.

| Folder | Lead | Question and minimum evidence |
| --- | --- | --- |
| [fides-comparison](fides-comparison/README.md) | Java 1 with ML 1 and Java 2 | Which exclusive pieces survived each tool? Show coverage by store and app, shared pieces lost, false completion, evidence strength, setup effort and partial failure. Use the same canaries and independent scans. |
| [reliability-control-plane](reliability-control-plane/README.md) | Java 1 provides fixtures for Java 2's failure study | Interrupt publishing, stop a consumer mid-task, resend messages, delay replies and retry after a timeout. Keep request history, attempts and outstanding outbox rows. |
| [reliability-stores-log](reliability-stores-log/README.md) | Java 2 with ML 1 | Take a disposable store offline, break a scanner, change a test audit entry and interrupt a vector worker. Check visible failure and recovery. Run one small load trial and report requests per second and time to verification. |
| [storage-erasure](storage-erasure/README.md) | Java 2 | Compare time and cost with and without forced cleanup on isolated synthetic stores. Distinguish API-level absence from recoverability in storage snapshots, pages, persistence files and indexes. |

## Where each output goes

- Keep the reusable study program here. Store small results under `experiments/<owner>/<run-id>`. Each run needs configuration, revision, seed, command, counts and limitations.
- Keep large inputs outside Git under `shared/<owner>`. Commit one YAML record per version in `registry/<owner>` with name, version, date, SHA-256, relative path and configuration.
- Put reusable local commands in `scripts/<owner>`. Java 1 and ML 1 own `scripts/clean-clone` for reproducing the main table from a fresh checkout.
- Write a single paper section per author and link each claim to a run or checked citation. See [paper workflow](../paper/README.md).
