-- Ground truth for the reference app, taken BEFORE any deletion. Run by refapp-scan.sh.
-- Reads the app's own tables (schema refapp), NOT the control plane's lineage graph: scoring a
-- tool against its own records would prove nothing.
--
-- Output columns: subject, store, kind, locator, fingerprint
--   fingerprint = md5 of the content as stored now. After a tool ran, a piece counts as gone if
--   its row/object/key no longer exists OR its content changed (Fides masks instead of deleting).
--   Empty for MinIO and Redis: the scan checks those by existence.
-- psql variable: bucket (ref-uploads by default)

\pset format csv
\pset tuples_only off

select d.subject_id as subject, 'minio' as store, 'DOCUMENT' as kind,
       :'bucket' || '/' || d.object_key as locator, '' as fingerprint
from refapp.ref_document d
union all
select d.subject_id, 'postgres', 'ROW', 'refapp.ref_document/' || d.id, md5(d::text)
from refapp.ref_document d
union all
select d.subject_id, 'postgres', 'CHUNK', 'refapp.ref_chunk/' || c.id, md5(c.text)
from refapp.ref_chunk c join refapp.ref_document d on d.id = c.document_id
union all
-- Embeddings have no foreign key and no user column. The only way back to a user is chunk_id.
select d.subject_id, 'pgvector', 'EMBEDDING', 'refapp.ref_embedding/' || e.id, md5(e.embedding::text)
from refapp.ref_embedding e
join refapp.ref_chunk c on c.id = e.chunk_id
join refapp.ref_document d on d.id = c.document_id
union all
select d.subject_id, 'redis', 'CACHE_ENTRY', 'ref:preview:' || d.id, ''
from refapp.ref_document d
order by 1, 2, 3, 4;
