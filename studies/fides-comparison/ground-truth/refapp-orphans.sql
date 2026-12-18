-- Pieces no user can be traced to from the app's tables (should be none in the reference app;
-- in real apps this is where data hides). Report these next to the scores, never drop them.
\pset format csv
select 'pgvector' as store, 'refapp.ref_embedding/' || e.id as locator, 'chunk_id points nowhere' as why
from refapp.ref_embedding e
where not exists (select 1 from refapp.ref_chunk c where c.id = e.chunk_id);
