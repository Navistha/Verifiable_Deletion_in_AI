-- Contract 11 measures characters. A 1024-character UTF-8 locator can exceed a B-tree
-- index entry. Index a fixed-size digest and always compare the original text on lookup.
create function vd_locator_digest(value text) returns bytea
    language sql immutable strict parallel safe
    as 'select sha256(convert_to($1, ''UTF8''))';

alter table lineage_node drop constraint lineage_node_identity;
alter table lineage_node alter column locator type varchar(1024);
create unique index lineage_node_identity on lineage_node(kind, store, vd_locator_digest(locator));
