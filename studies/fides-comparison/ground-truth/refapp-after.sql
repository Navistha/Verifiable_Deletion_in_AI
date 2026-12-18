-- Which ground-truth pieces in PostgreSQL are still there AND unchanged after a tool ran.
-- refapp-scan.sh loads the "before" scan into the temp table gt first.
\pset format csv
select gt.store, gt.locator
from gt
where gt.store in ('postgres', 'pgvector') and (
      (gt.kind = 'ROW' and exists (select 1 from refapp.ref_document d
            where 'refapp.ref_document/' || d.id = gt.locator and md5(d::text) = gt.fingerprint))
   or (gt.kind = 'CHUNK' and exists (select 1 from refapp.ref_chunk c
            where 'refapp.ref_chunk/' || c.id = gt.locator and md5(c.text) = gt.fingerprint))
   or (gt.kind = 'EMBEDDING' and exists (select 1 from refapp.ref_embedding e
            where 'refapp.ref_embedding/' || e.id = gt.locator and md5(e.embedding::text) = gt.fingerprint)))
order by 1, 2;
