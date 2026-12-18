# MySQL handler

[Java 2 · Mahi](../../../docs/java2/README.md) · [Example result](../../../contracts/examples/04-store-handler-result.valid.json)

**Planned Java module.** Put its `pom.xml`, implementation under `src/main/java` and integration test under `src/test/java` here. Start with the locator shape `document/<id>`. Confirm the [locator agreement](../../../docs/java1/LOCATORS.md) before writing the parser.

1. Map the pinned RAGFlow document and file relationship in a disposable schema. Keep a document outside the requested scope as a control.
2. Consume a synthetic command, constrain deletion to the agreed scope and record which cleanup ran.
3. Check the target link and document, then verify unrelated links and any shared file are intact. Agree how the adapter store name reaches this queue.

Return the evidence through the [handler interface](../README.md). Store the run record in [Java 2 experiments](../../../experiments/java2/).
