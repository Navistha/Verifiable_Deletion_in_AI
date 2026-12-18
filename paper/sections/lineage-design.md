# Method: lineage graph design (java1 draft)

Owner: java1. Status: DRAFT from the code at `platform/control-plane/lineage` and
`platform/control-plane/adapters`. No measured results in this section.

## Problem

In a retrieval-augmented app one upload becomes many derived pieces: the stored file, a metadata
row, text chunks, one vector per chunk, cache entries, and possibly training examples inside a
model. Most of these carry no user id. In the reference app, `ref_chunk` points only at its
document and `ref_embedding` only at its chunk, with no foreign key. External apps need separate mapping checks against pinned deployments. A deletion that starts from a user id
therefore cannot find derived data by querying stores. It needs a record of what was derived from
what.

## Model

A directed graph stored in PostgreSQL (`lineage_node`, `lineage_edge`):

- a node is a piece of data identified by `(kind, store, locator)`: kind in SUBJECT, DOCUMENT,
  CHUNK, EMBEDDING, CACHE_ENTRY, OBJECT, ROW, MODEL_SHARD; store is the handler's name; locator
  is the address the handler understands (`docs/java1/LOCATORS.md`), including delete-by-filter
  forms such as `collection?file_id=…` for vector stores that tag pieces with metadata only;
- an edge means "derived from" or "belongs to";
- a node may carry the SHA-256 of its content, so a scan can look for copies by content.

**Ownership.** The owners of a piece are the SUBJECT nodes from which it is reachable. Planning walks
down from the subject (recursive SQL), then walks each reached node up to count its owners. A piece
with one owner is deleted; a piece with more than one owner (the same document uploaded by two
users, a shared embedding cache row) is kept and reported as shared.

## How lineage gets recorded

1. **Write-ahead lineage (our reference app).** The app reports every piece it is about to write,
   in one HTTP call validated against contract 11, *before* writing any data. If a write then
   fails, the graph over-reports (NOT_FOUND still requires a clean scan); the reverse
   order could leave data the graph never knew about.
2. **Reconstructed lineage (apps we cannot change).** An adapter reads the app's own tables
   (read-only) and rebuilds the same graph after the fact. Whatever the app's records do not link to
   a user is invisible to the adapter, and that gap is itself a measurement.

## Concurrency: uploads during a deletion

The reference app holds a shared PostgreSQL advisory lock during the upload. The freeze tries the matching exclusive lock and can return a conflict while the upload is active. This requires a shared database. Planning locks reachable nodes. A new owner cannot attach to a node with a frozen ancestor. Before cleanup, the service compares current eligible locations against dispatched targets. See `UploadDeletionRaceTest`, `DeletionBoundaryTest` and `OverlapTest`.

## After deletion

On VERIFIED, the subject node and every piece it owned alone are removed, and a tombstone stores the
number of pieces removed and kept under an HMAC pseudonym of the subject id, never the id itself.
When retention keeps some pieces, only the deleted ones are removed. The kept ones are linked directly to
the subject so a later request can still find them, and the subject stops counting as an owner of
shared pieces (`LineageServiceTest.partialCleanup…`).

## Limits

- The graph is only as complete as what is reported. A component that writes data without reporting
  it, or an app table the adapter does not know, escapes deletion. The comparison study measures this
  gap against scanners that read the stores directly.
- Shared detection works on identical locators. Two stores holding the same content under different
  locators are two pieces. Content hashes allow a scan to find such copies, but planning does not
  merge them.
- Adapters are written against the source of specific app versions (Open WebUI v0.13.5, Dify 1.20.0,
  RAGFlow v1.0.0) and have only been run on fixture schemas so far.
