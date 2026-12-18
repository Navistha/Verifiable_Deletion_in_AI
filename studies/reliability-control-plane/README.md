# Request recovery experiments

[Java 1 · Amaan](../../docs/java1/README.md) · [Related files](../../docs/java1/state-machine.md)

**What belongs here**

Build repeatable fixtures for Java 2’s failure study. Start with a command committed to the outbox while the broker is unavailable. Record the baseline request, messages and attempts.

**How to check the work**

Restore delivery, retry and inject a duplicate. Count published tasks, accepted results and terminal transitions. Save a small record in [Java 1 experiments](../../experiments/java1/).
