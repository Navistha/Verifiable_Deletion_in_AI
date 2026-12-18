-- The reference app's own tables, in schema "refapp" (see application.yml).
-- Note what is NOT here: no deletion code, no "deleted" flags. Deleting is the job of the
-- store handlers (java2), driven by the locators this app reported to the lineage graph.

create extension if not exists vector schema public;

-- One row per uploaded file. The file itself lives in MinIO (object_key).
create table ref_document (
    id          uuid        primary key,
    subject_id  text        not null,
    filename    text        not null,
    object_key  text        not null,
    sha256      text        not null,
    created_at  timestamptz not null
);
create index ref_document_subject on ref_document (subject_id);

-- The text cut into overlapping pieces. Note: no subject_id column. A chunk only points at its
-- document. That is typical of real RAG apps, and exactly why we need a lineage graph.
create table ref_chunk (
    id          uuid    primary key,
    document_id uuid    not null references ref_document (id) on delete cascade,
    seq         int     not null,
    text        text    not null,
    sha256      text    not null,
    unique (document_id, seq)
);

-- One vector per chunk. 768 = output size of nomic-embed-text (and of our hashing stand-in).
-- No foreign key on purpose: in many real apps the vector store is a separate system
-- (Chroma, Weaviate), so nothing in the database links a vector back to its chunk or user.
create table ref_embedding (
    id         uuid        primary key,
    chunk_id   uuid        not null,
    model      text        not null,
    embedding  public.vector(768) not null
);
create index ref_embedding_chunk on ref_embedding (chunk_id);
