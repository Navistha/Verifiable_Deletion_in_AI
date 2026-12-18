# Lineage for the three real apps, and the Fides comparison: method and inputs

Status (2026-11-27): **Part A adapters built** (`platform/control-plane/adapters`) from the source
of Open WebUI v0.13.5, Dify 1.20.0 and RAGFlow v1.0.0 and tested on fixture schemas, never yet on a
real deployment. **Part B harness built** (`studies/fides-comparison`), no real run yet. Both still
need the inputs below; versions are assumptions until Nehal pins them.

## Part A. Lineage for Open WebUI, Dify and RAGFlow

### The idea

Our reference app reports lineage itself, at upload time ("write-ahead lineage"). The three real
apps do not and we will not modify them. So for them we **rebuild** the lineage graph from their
own tables, after the fact: an *adapter* per app reads the app's database (read-only), follows its
foreign keys from a user to every derived piece, and posts the result to the same
`POST /api/v1/lineage/uploads` endpoint, one call per uploaded document.

What this measures (the research point): how much of a user's data can be found from the app's
own records, and what is invisible to it, for example vectors in a separate vector database
that carry only a chunk id, or cache entries keyed by a hash.

### What each app is expected to have (from public sources; CONFIRM against the pinned version)

| App | Where files go | Where chunks go | Where vectors go | User link |
| --- | --- | --- | --- | --- |
| Open WebUI | local disk or S3, plus a `file` table | inside the vector DB documents | vector DB (Chroma by default) | `file.user_id`; knowledge bases reference files |
| Dify | object storage, plus an upload-files table | a document-segments table in PostgreSQL | vector DB (Weaviate by default), plus an embeddings cache table | tenant and account on documents |
| RAGFlow | MinIO, plus `document` / `file` tables in MySQL | the search engine (Elasticsearch or Infinity) | same search engine | tenant on knowledge base and document |

These rows come from public documentation and code, not from a deployment. Table and column names
change between versions, so **nothing here is final until checked against the exact version ml1
deploys**.

### Inputs needed (from ml1 / Nehal)

1. The pinned version (git tag or image digest) of each app, and its compose file.
2. A running deployment with 2 to 3 synthetic users and a few uploads each.
3. Read-only database credentials for each app's metadata database.
4. Which vector store each deployment really uses (defaults are often changed).

### Java 1 checks on each pinned deployment

1. Record the database schema without data in `experiments/java1/apps-schema/<app>-<version>.sql`. Remove environment identifiers and credentials before sharing.
2. Trace a synthetic subject through documents and derived objects by hand. Compare the paths with `OpenWebUiAdapter`, `DifyAdapter` or `RagflowAdapter`. Confirm tenant and user scope.
3. Run `AdapterMain` without the optional post mode first. Review the contract 11 JSON lines against [locator formats](LOCATORS.md). Use disposable read-only test access. Do not put shared passwords on the command line.
4. In an isolated test, submit reviewed uploads to `POST /api/v1/lineage/uploads`. Compare predicted pieces with ML 1's independent scans. Record missing and extra locations and the version used.

## Part B. Compare with Fides

Fides follows annotated relationships from an identity to fields it should mask or erase. Use the same seeded data and independent scans for native app deletion, Fides and the control plane. Start fresh for each tool. Agree who configures datasets and records failures before collecting results.

Follow the [run procedure](../../studies/fides-comparison/README.md) and [comparison design](../../paper/sections/fides-comparison-method.md). Measure coverage, derived data, over-deletion, false completion, setup effort and behavior under partial failure. The archived trials cover Fides alone.
