-- Synthetic users for a dry run, written straight into the reference app's tables (no app, no
-- MinIO, no Redis). 3 users x 2 documents x 3 chunks, one 768-number vector per chunk.
-- Every chunk of a user contains that user's canary, so a scan can find leftovers by content.
-- Deterministic: the same ids and text every time.
create schema if not exists refapp;
set search_path to refapp, public;
create extension if not exists vector schema public;
\i /seed/V1__reference_app.sql

insert into ref_document (id, subject_id, filename, object_key, sha256, created_at)
select md5(u || d)::uuid, u, u || '-notes-' || d || '.txt', 'documents/' || md5(u || d), md5('file' || u || d) || md5('x' || u || d), '2026-11-01'
from unnest(array['alice', 'bob', 'carol']) u, generate_series(1, 2) d;

insert into ref_chunk (id, document_id, seq, text, sha256)
select md5(doc.id::text || s)::uuid, doc.id, s,
       'Notes of ' || doc.subject_id || ', part ' || s || '. Canary: VD-CANARY-' || upper(doc.subject_id) || '-' || s || '.',
       md5('c' || doc.id::text || s) || md5('h' || doc.id::text || s)
from ref_document doc, generate_series(0, 2) s;

insert into ref_embedding (id, chunk_id, model, embedding)
select md5('e' || c.id::text)::uuid, c.id, 'hashing-768',
       (select array_agg(((hashtext(c.id::text || i) % 1000) / 1000.0)::real) from generate_series(1, 768) i)::vector
from ref_chunk c;
