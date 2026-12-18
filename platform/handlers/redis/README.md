# Redis handler

[Java 2 · Mahi](../../../docs/java2/README.md) · [Example result](../../../contracts/examples/04-store-handler-result.valid.json)

**Planned Java module.** Put its `pom.xml`, implementation under `src/main/java` and integration test under `src/test/java` here. Start with the locator shape `ref:preview:<id>`. Confirm the [locator agreement](../../../docs/java1/LOCATORS.md) before writing the parser.

1. Seed a preview, a similarly named key and a control owned by a second user. Use the exact key, with a long enough expiry to avoid a misleading pass.
2. Consume a synthetic command, constrain deletion to the agreed scope and record which cleanup ran.
3. Read the target and both controls immediately after cleanup. Scan for the marker across the test keyspace and report a surviving copy.

Return the evidence through the [handler interface](../README.md). Store the run record in [Java 2 experiments](../../../experiments/java2/).
