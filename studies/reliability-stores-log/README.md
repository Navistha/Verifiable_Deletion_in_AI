# Store and audit failure experiments

[Java 2 · Mahi](../../docs/java2/README.md) · [Related files](../README.md)

**What belongs here**

Keep reusable fault scenarios here. In a disposable setup, interrupt one worker, break one scan and alter a copy of an audit entry in separate trials. Include ML 1’s vector worker.

**How to check the work**

Record the expected failure, observed status and recovery time. Check that no failed scan produces a verified verdict. Put run outputs in [Java 2 experiments](../../experiments/java2/).
