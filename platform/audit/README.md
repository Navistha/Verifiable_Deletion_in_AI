# Audit log

[Java 2 · Mahi](../../docs/java2/README.md) · [Related files](../../paper/sections/threat-model.md)

**What belongs here**

Add an append-only event writer, redaction tests and a verifier command. Agree on a shared pseudonym function with Java 1 before moving it from lineage.

**How to check the work**

Verify an intact synthetic chain, then change one test event. The verifier must locate the break. Check that no raw subject ID appears in the log.
