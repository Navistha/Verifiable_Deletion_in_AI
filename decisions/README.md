# Decisions that affect integration

Java 1 consolidated the three 27 November design records here. These describe the implementation and issues for team agreement. No approvals are implied.

| Choice | Reason and consequence | Confirm with |
| --- | --- | --- |
| Repository build uses JDK 25, Boot 4.2.0, Maven Wrapper and JDBC | The Java Side Plan lists Java 21 and Boot 3. The supplied build and later project decision use 25 and 4.2.0. Follow the POM for commands. Direct SQL keeps recursive walks and locks visible. | Java 1 and Java 2 before changing the baseline |
| One Flyway history for control-plane modules | V201 and V202 follow V200 and occupy numbers once reserved for bus work. Check all migration files before allocating a number. Never renumber an applied migration or run old writers against the new indexes. | Java 1 and Java 2 |
| Role keys and a separate local profile | Restrict who can submit requests, register lineage and take admin actions. Development keys are public. Keep the demo isolated. | API consumers |
| One open request per subject | Bind a replay to its original subject and reason. The original deadline remains in effect. This keeps retries from silently changing scope. | Java 1 and ML 3 |
| Outbox and attempt-aware results | A commit must survive a broker interruption. Retransmission is possible. Deduplicate by envelope message ID, match the current attempt and reject stale proof. | Java 2, ML 1 and ML 3 |
| Shared targets excluded at planning | Check ownership again before cleanup. RETAINED_SHARED on a dispatched target blocks proof. A known fingerprint cannot be silently replaced. | Java 2 and ML 1 |
| Retention disabled by default | Record held pieces separately if enabled. A follow-up must preserve the original clock and release only due pieces. | Team before enabling |
| STRICT model evidence | A reported outcome needs passing checks. STORES_ONLY explicitly leaves failed model coverage unresolved. Contract 07/07a and the 12-hour silence window need confirmation. | ML 2 and ML 3 |
| External adapters read metadata | A store can contain unlinked copies. Compare predictions with independent scans on pinned apps. | ML 1 |

For new cross-team decisions use `YYYY-MM-DD-owner-topic.md`. Record the question, options, choice, evidence, affected interfaces, actual approvers and any superseded record. Link the decision in the pull request. Use the [change log](../contracts/CHANGELOG.md) for schema changes.
