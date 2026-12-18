# Store handler interface

[Java 2 · Mahi](../../docs/java2/README.md) · [Bus and module setup](../README.md)

Add the first handler with a Maven aggregator here. Coordinate the top-level module registration with Java 1. Each guide below gives a distinct fixture and acceptance check.

| Module | Store key | Example locator shape |
| --- | --- | --- |
| [PostgreSQL](postgres/README.md) | `postgres` | `refapp.ref_chunk/<id>` |
| [pgvector](pgvector/README.md) | `pgvector` | `refapp.ref_embedding/<id>` |
| [Redis](redis/README.md) | `redis` | `ref:preview:<id>` |
| [Object storage](minio/README.md) | `minio` | `<bucket>/<object key>` |
| [MySQL](mysql/README.md) | `mysql` | `document/<id>` |
| [SQLite](sqlite/README.md) | `sqlite` | `file/<id>` |
| [Search index](search-index/README.md) | `search-index` | `ragflow_<tenant>?doc_id=<id>` |

Use the [command](../../contracts/examples/03a-store-delete-command.valid.json) and [result](../../contracts/examples/04-store-handler-result.valid.json) to check message shape. Confirm the actual locator against the [store mapping](../../docs/java1/LOCATORS.md). External adapters can publish app-specific store names. Agree on routing before registering a consumer.

Test duplicate delivery, a surviving marker and a failed scan. Preserve evidence per target even though the draft result summarizes a store. Shared targets should be excluded before dispatch. A shared response to an exclusive command blocks verification. Keep stub workers disabled for evidence runs.
