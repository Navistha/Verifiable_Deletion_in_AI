# Object storage handler

[Java 2 · Mahi](../../../docs/java2/README.md) · [Example result](../../../contracts/examples/04-store-handler-result.valid.json)

**Planned Java module.** Put its `pom.xml`, implementation under `src/main/java` and integration test under `src/test/java` here. Start with the locator shape `<bucket>/<object key>`. Confirm the [locator agreement](../../../docs/java1/LOCATORS.md) before writing the parser.

1. Upload two objects whose keys share a prefix. Record the bucket versioning setting, object IDs and fingerprints.
2. Consume a synthetic command, constrain deletion to the agreed scope and record which cleanup ran.
3. Check the exact key and scan for a second copy. In a versioned bucket report any surviving versions separately. Preserve the neighbouring key.

Return the evidence through the [handler interface](../README.md). Store the run record in [Java 2 experiments](../../../experiments/java2/).
