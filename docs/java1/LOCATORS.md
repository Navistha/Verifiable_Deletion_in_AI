# Locator formats (proposal, needs java2's agreement)

A *locator* is how the lineage graph says where one piece of data lives. The control plane copies
it unchanged into the store delete command (contract 3a, `targets[].locator`), and the store's
handler (java2) must find exactly that piece from it. So the format is an agreement between the
app that writes the lineage and the handler that deletes. These are the formats the reference app
uses today. **Status: proposal. Mahi has not agreed yet.**

| Store (vd.bus.stores) | Kind(s) | Format | Example | Handler deletes |
| --- | --- | --- | --- | --- |
| `minio` | DOCUMENT | `<bucket>/<object key>` | `ref-uploads/documents/6f1c…` | that object |
| `postgres` | ROW, CHUNK | `<schema>.<table>/<id>` | `refapp.ref_chunk/0b6f…` | `delete from <schema>.<table> where id = '<id>'` |
| `pgvector` | EMBEDDING | `<schema>.<table>/<id>` | `refapp.ref_embedding/9a3e…` | same as postgres |
| `redis` | CACHE_ENTRY | the key | `ref:preview:6f1c…` | `DEL <key>` |

Rules that keep this safe:

1. **The id column is always `id`.** A handler never builds SQL from anything but the schema, table
   and id in the locator, and checks schema and table against an allow-list (a locator is data
   from an app; it must never become SQL injection).
2. **No user ids inside locators** where we can avoid it: locators end up in logs, commands and
   tombstone counts.
3. **Order inside one store is the handler's job.** `refapp.ref_chunk` rows reference
   `refapp.ref_document` with `on delete cascade`, so deleting the document row first also removes
   its chunks; the chunk targets then report NOT_FOUND, which is fine with a clean scan.
4. **Content hashes** (`contentHash`, SHA-256 hex of the bytes) let the handler's scan search for
   copies of the content elsewhere in the same store.

Open question for java2: should the postgres and pgvector handlers report per-target outcomes?
Contract 4 today has one outcome per store and command, so one NOT_FOUND target among DELETED ones
is invisible. Fine for v0.1; worth discussing before the contracts freeze.

## Stores of the three audited apps (from the lineage adapters)

Written by `platform/control-plane/adapters` from each app's own tables. Versions are
ASSUMPTIONS (the latest releases on 2026-11-26) until ml1 pins the deployed ones.

| App (assumed version) | Store | Kind | Locator | Meaning |
| --- | --- | --- | --- | --- |
| Open WebUI v0.13.5 | `owui-files` | DOCUMENT | `file.path` as stored (local path or `s3://…`) | the uploaded bytes |
| | `owui-db` | ROW | `file/<id>`, `knowledge_file/<id>` | rows; `file.data` holds the full extracted text |
| | `chroma` | EMBEDDING | `<collection>?file_id=<file id>` | delete by metadata filter, in `file-<id>` AND each knowledge collection |
| Dify 1.20.0 | `dify-storage` | DOCUMENT | `upload_files.key` | the uploaded bytes |
| | `dify-db` | ROW / CHUNK | `upload_files/<id>`, `documents/<id>`, `document_segments/<id>`, `child_chunks/<id>` | rows |
| | `weaviate` | EMBEDDING | `Vector_index_<dataset id, - as _>_Node?doc_id=<index_node_id>` | delete by filter |
| | `dify-db` | CACHE_ENTRY | `embeddings?hash=<index_node_hash>` | shared embedding cache: kept when another user has the same text |
| RAGFlow v1.0.0 | `ragflow-minio` | DOCUMENT / OBJECT | `<bucket>/<object>`: `<kb_id>/<location>`, file manager `<parent_id>/<location>` | the bytes |
| | `ragflow-db` | ROW | `document/<id>`, `file/<id>`, `file2document/<id>` | rows (MySQL) |
| | `search-index` | CHUNK | `ragflow_<tenant_id>?doc_id=<document id>` | chunks and their vectors, delete by query |

A locator with `?key=value` means "delete every item in this collection/index whose metadata
`key` equals `value`". Handlers must treat the part before `?` as a collection or index name
checked against an allow-list, and the value as data, never as query syntax.

These store names are not in the control plane's default `vd.bus.stores` except `chroma`,
`weaviate` and `search-index`. Until a handler exists for the others, a request touching them
ends PARTIALLY_DONE with a "no queue configured" note, which is the honest answer.


Within one upload use unique locators and list each parent before its children. A parent reference identifies a locator without a store name.
