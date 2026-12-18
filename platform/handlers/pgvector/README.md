# pgvector handler

[Java 2 · Mahi](../../../docs/java2/README.md) · [Example result](../../../contracts/examples/04-store-handler-result.valid.json)

**Planned Java module.** Put its `pom.xml`, implementation under `src/main/java` and integration test under `src/test/java` here. Start with the locator shape `refapp.ref_embedding/<id>`. Confirm the [locator agreement](../../../docs/java1/LOCATORS.md) before writing the parser.

1. Create two vectors with distinct owners. Identify the exact embedding row before deletion and record its ID and marker.
2. Consume a synthetic command, constrain deletion to the agreed scope and record which cleanup ran.
3. Look up the removed ID and search for its marker independently. Confirm that the control vector remains queryable.

Return the evidence through the [handler interface](../README.md). Store the run record in [Java 2 experiments](../../../experiments/java2/).
