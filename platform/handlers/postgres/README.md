# PostgreSQL handler

[Java 2 · Mahi](../../../docs/java2/README.md) · [Example result](../../../contracts/examples/04-store-handler-result.valid.json)

**Planned Java module.** Put its `pom.xml`, implementation under `src/main/java` and integration test under `src/test/java` here. Start with the locator shape `refapp.ref_chunk/<id>`. Confirm the [locator agreement](../../../docs/java1/LOCATORS.md) before writing the parser.

1. Seed a document with two chunks and a second, unrelated document. Handle child rows that a parent deletion may already have removed.
2. Consume a synthetic command, constrain deletion to the agreed scope and record which cleanup ran.
3. Confirm the target and its derived rows are absent. Check the other document and its chunks remain.

Return the evidence through the [handler interface](../README.md). Store the run record in [Java 2 experiments](../../../experiments/java2/).
