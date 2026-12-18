# Search index handler

[Java 2 · Mahi](../../../docs/java2/README.md) · [Example result](../../../contracts/examples/04-store-handler-result.valid.json)

**Planned Java module.** Put its `pom.xml`, implementation under `src/main/java` and integration test under `src/test/java` here. Start with the locator shape `ragflow_<tenant>?doc_id=<id>`. Confirm the [locator agreement](../../../docs/java1/LOCATORS.md) before writing the parser.

1. Index two chunks for one document and a second document in a control tenant. Confirm the pinned search engine and allowed collection.
2. Consume a synthetic command, constrain deletion to the agreed scope and record which cleanup ran.
3. After refresh, query the intended document and marker. The control must remain visible. An unavailable index makes the scan inconclusive.

Return the evidence through the [handler interface](../README.md). Store the run record in [Java 2 experiments](../../../experiments/java2/).
