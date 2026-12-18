# Contract changes

| Version | Scope | Status |
| --- | --- | --- |
| 0.1 | 1 request, 2 status, 3 envelope, 3a command, 4 store result, 11 lineage upload | Draft. Resolve ID 11 and agree locator semantics before signing. |
| 0.1 | 7 unlearn request, 7a result | Proposed. ML policy and checks pending. |

For the next change record date, compatibility, migration, producer, consumer and actual approvers. See [team rules](../DOCUMENTATION.md).

## Working with draft formats

- `schemas` holds JSON Schema definitions. `examples` holds one valid and one invalid input for each. Change them together and test producer and consumer behavior.
- [openapi](openapi/README.md) is reserved for the request API and development mediator. Keep implementation code in the owning module.
- Java 1 drafts shared changes. ML 3 co-signs. Involve the affected reader and writer. At the week 8 gate record whether the contract actually froze. After a freeze, version each change and include the migration steps. Never mark a pending agreement as signed.
