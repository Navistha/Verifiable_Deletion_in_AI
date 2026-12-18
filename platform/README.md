# Java module guide

Run the [root setup and verification](../README.md) first. From this directory, the Maven Wrapper builds `common`, `control-plane` and `reference-app`. Use the [workflow](../docs/architecture/README.md) to follow a single deletion across modules. Java 1 owns these three build entries.

| Module | Start with | Responsibility |
| --- | --- | --- |
| `common` | `ContractValidator`, `StoreDeleteCommand`, `StoreHandlerResult` | Shared wire types and validation against [schemas and examples](../contracts/CHANGELOG.md) |
| `reference-app` | `UploadFlowTest` | Chunk and store synthetic documents. Register lineage before writes. Coordinate with the control plane in one PostgreSQL database. |
| `control-plane/api` | `DeletionService`, `RequestStateMachine` | Accept requests, plan and persist tasks, apply results, expire overdue work and support admin recovery |
| `control-plane/lineage` | `LineageService`, `UploadDeletionRaceTest` | Track ownership, freeze uploads, plan exclusive pieces and remove eligible graph records after proof |
| `control-plane/adapters` | `AdapterMain`, `AdaptersTest` | Derive upload records from app tables. Fixture success still needs confirmation on pinned deployments. |
| `control-plane/bus` | `BusTopology`, `OutboxWriter`, `OutboxRelay` | Queue work within the database transaction, then publish and route through RabbitMQ |
| `control-plane/retention` | `RetentionEngine` | Decide whether to erase now or keep a piece. Scheduling and follow-up requests live in the API. |
| `control-plane/completion` | `CompletionRule` | Decide whether results contain enough evidence, independently of HTTP and broker code |

## Java 2 handler handoff

[Choose a handler](handlers/README.md) · [Audit](audit/README.md) · [Verdict](verdict/README.md) · [Dashboard](dashboard/README.md) · [Graph work](graph-stores/README.md)

Start with a single disposable PostgreSQL test database and a known synthetic marker. Read [locator formats](../docs/java1/LOCATORS.md) and inspect the valid and invalid examples for schemas 03, 03a and 04.

1. Build the first handler under `handlers/postgres`. Put its child module in a `handlers` aggregator and coordinate the single top-level POM change with Java 1. The reserved folders currently contain no executable workers.
2. Consume `vd.store.postgres`, bind the target to the supplied locator and handle duplicate delivery safely. Remove only the specified targets, run cleanup, and independently check for a survivor.
3. Send a result through `vd.results` with routing key `store-result`. Match the request, store and attempt. Replaying a message must not duplicate work. A new attempt needs its own result message ID.
4. Demonstrate a clean result, a surviving canary and an interrupted cleanup with stubs disabled. Preserve the request history and before/after scan evidence. Apply the same interface to the remaining six handlers.

`audit`, `dashboard` and `verdict` are planned Java 2 modules. `graph-stores` is reserved for Java 1. Keep shared interfaces in `common` and study scripts outside the Maven modules.
