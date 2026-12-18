-- Lineage provenance graph. Owner: java1.
-- Flyway version ranges per module, so two modules never pick the same number:
--   api 1-99, lineage 100-199, bus 200-299.
--
-- The graph is a set of nodes (things) and edges (A was derived from / belongs to B).
--   SUBJECT --owns--> DOCUMENT --split into--> CHUNK --embedded as--> EMBEDDING
-- A node reachable from two SUBJECTs is shared: deleting one subject must keep it.

create table lineage_node (
    id           bigserial    primary key,
    kind         varchar(32)  not null,          -- SUBJECT, DOCUMENT, CHUNK, EMBEDDING, CACHE_ENTRY, OBJECT, MODEL_SHARD, ROW
    store        varchar(64)  not null default '',  -- '' for SUBJECT nodes; otherwise 'postgres', 'pgvector', 'redis', 'minio', ...
    locator      varchar(512) not null,          -- where it lives in that store; for SUBJECT, the subject id
    content_hash char(64),                       -- SHA-256 hex of the content, used to scan for leftovers
    frozen_at    timestamptz,                    -- SUBJECT only: set when a deletion starts; blocks new uploads
    created_at   timestamptz  not null default now(),
    constraint lineage_node_identity unique (kind, store, locator)
);

create table lineage_edge (
    parent_id bigint not null references lineage_node (id) on delete cascade,
    child_id  bigint not null references lineage_node (id) on delete cascade,
    primary key (parent_id, child_id)
);
-- Walking UP the graph (child -> parent) needs this index; the primary key covers walking down.
create index lineage_edge_child on lineage_edge (child_id);

-- After a verified deletion the subject's nodes are gone. A tombstone keeps the proof that
-- something was removed, under a pseudonym (HMAC of the subject id), never the id itself.
create table lineage_tombstone (
    id                bigserial   primary key,
    subject_pseudonym char(64)    not null,
    request_id        uuid        not null unique,
    nodes_removed     int         not null,
    nodes_kept_shared int         not null,
    created_at        timestamptz not null default now()
);
