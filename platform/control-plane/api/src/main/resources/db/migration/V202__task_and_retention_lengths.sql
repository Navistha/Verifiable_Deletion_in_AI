-- The model: prefix adds six characters to a model ID of up to 63 characters.
alter table store_task alter column store type varchar(69);
alter table retained_piece drop constraint retained_piece_pkey;
alter table retained_piece alter column locator type varchar(1024);
alter table retained_piece add column locator_digest bytea
    generated always as (vd_locator_digest(locator)) stored;
alter table retained_piece add primary key (request_id, kind, store, locator_digest);
