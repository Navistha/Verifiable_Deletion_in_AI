# How a deletion works

Start with the [demo](../../README.md). See the [team rules](../../DOCUMENTATION.md) for owners and updates. The Java Side Plan takes priority over the older 40-week plan for Java scope.

**Example.** Alice and Bob share a document. Alice also has a private file, two chunks and a cached preview. Deleting Alice's data must preserve Bob's document. Even a successful SQL delete leaves an open question about the preview. Each affected store must provide scan evidence. A surviving eligible piece blocks completion. A stub can simulate the entire reply, so record which worker actually ran.

## Follow one request

Paths beginning with `control-plane` are under `platform`. Steps 2 and 3 describe alternative ingestion paths. The store and model branches can run concurrently.

| Step | Expected behavior | Where to look |
| --- | --- | --- |
| 1 | Register a unique synthetic canary per user and document before each test upload. | `ml/apps-audit/canaries`, planned |
| 2 | The reference app reports intended locations before writing the object, document, chunks, embeddings and cache. | `platform/reference-app` and [locators](../java1/LOCATORS.md) |
| 3 | For external apps, reconstruct links from metadata. Compare predictions with an independent scan. | `control-plane/adapters` and [app inputs](../java1/three-apps-and-fides.md) |
| 4 | Submit a subject and key. The same key, subject and reason return the original request. Changed intent conflicts. | `control-plane/api`, schema 01 |
| 5 | Freeze the subject. A busy reference upload can cause HTTP 409. Retry after the upload finishes. | `control-plane/lineage` and `UploadDeletionRaceTest` |
| 6 | Walk the graph, protect shared pieces and identify holds. Group eligible targets by store and model. An empty eligible plan can finish immediately. | [Retention](../java1/retention.md) and `LineageServiceTest` |
| 7 | Commit request, tasks and outbox rows together. Relay commands through RabbitMQ. An outage should leave work for later delivery. | `control-plane/bus`, schemas 03 and 03a |
| 8 | Real handlers delete their targets, force cleanup and scan for survivors. | `platform/handlers` and `ml/apps-audit/scanners`, planned |
| 9 | Where training data is involved, run the model task and report checks. Under STRICT, missing evidence blocks verification. | [Unlearning](../java1/unlearning.md), schemas 07 and 07a |
| 10 | Match results to attempts. Deduplicate messages, retry with backoff and surface unresolved tasks. | `ResultHandlingTest` and [states](../java1/state-machine.md) |
| 11 | Evaluate required results and recheck ownership. A clean scan needs a real method and no survivors. DELETED also requires forced cleanup. | `control-plane/completion` and `DeletionBoundaryTest` |
| 12 | After proof, clean eligible lineage last and leave a pseudonymous tombstone. Preserve links for holds. Otherwise keep the graph for recovery. | `control-plane/lineage` and `OverlapTest` |
| 13 | Show evidence per store, unresolved holds, model coverage and audit integrity. Check the claims against independent before/after scans. | Java 2 verdict, audit and dashboard, planned |

## Who builds what

| Owner | Code or reserved location | Deliverable and acceptance check |
| --- | --- | --- |
| Java 1 · Amaan | `platform/common`, `platform/control-plane`, `platform/reference-app` | Shared messages, six control-plane modules and the reference app. Reproduce a request, retry and failed proof. Record whether the demo used offline hashing or Ollama. |
| Java 1 | `platform/graph-stores` | Reserved for graph work. Existing cleanup stays in `control-plane/lineage`. Optional knowledge graph deletion must preserve facts supported by remaining documents. |
| Java 2 · Mahi | `platform/handlers/{postgres,sqlite,mysql,redis,minio,search-index,pgvector}` | Seven planned handlers. Each returns contract 04 for the dispatched attempt. Test exclusive and shared data, duplicate delivery and failed scans. |
| Java 2 | `platform/audit`, `platform/verdict`, `platform/dashboard` | Build a hash chain, redaction test and verifier. Merge store and model evidence. Show request history, audit health and survival tables. Detect a changed log entry. |
| ML 1 · Nehal | `ml/apps-audit` and [early handover](../../ml/early-ml/HANDOVER.md) | Pin deployments and plant canaries. Scan Chroma and Weaviate, compare with Java 1's export and publish survival rows. Java 2 handles pgvector. |
| ML 2 · Mridul | `ml/models` | Own splits, twins and calibrated forgetting checks. Provide reproducible results to ML 3 and Java 2. |
| ML 3 · Navistha | `ml/unlearning` | Own methods, step selection, development mediator and RabbitMQ worker. Return evidence using ML 2 checks. Co-sign contracts with Java 1. |

Java 2 leads failure injection. Java 1 maintains control-plane fixtures. Coordinate the two rigs before measuring. The [ML guide](../../ml/README.md) details each work area.

## Integration milestones

`contracts/schemas` and `contracts/examples` cover eight draft schemas with valid and invalid examples. See the [change log](../../contracts/CHANGELOG.md). Contract 11 currently means lineage upload. Agree on a separate export identifier before signing. Scanner, canary, check, audit and verdict formats still need coordination. Reserve `contracts/openapi` for request API and mediator definitions.

| Milestone | Demonstrate | Save as evidence |
| --- | --- | --- |
| Week 8 | One request through the stubs and a contract review with ML 3 | Request ID, simulated event sequence, schema versions, signatures or open items |
| Week 24 | Connect the bus to three pinned apps | Versions, store inventory, repeated delivery and independent scans |
| Week 32 | Show the reference-app verdict live | Handler evidence, audit check and one deliberately incomplete request |

Protect lineage, verified completion, Fides comparison, seven handlers, storage erasure and failure injection. Defer the knowledge graph, generated answers, push updates, Merkle proofs and extra load runs first. Consider a Java Weaviate fallback only if ML 1 cannot cover it. See [studies](../../studies/README.md) and [decisions](../../decisions/README.md).
