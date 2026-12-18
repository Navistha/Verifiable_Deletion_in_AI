-- Retention holds (vd.retention, off by default). Owner: java1. See docs/java1/retention.md.

-- The moment retention periods are counted from. For a normal request it is created_at. A
-- follow-up request that deletes pieces whose retention ended inherits it from the request
-- that held them, so "keep 365 days" never restarts.
alter table deletion_request add column retention_basis_at timestamptz;

-- Pieces a request did NOT delete because a retention rule kept them.
create table retained_piece (
    request_id    uuid         not null references deletion_request (id),
    kind          varchar(32)  not null,
    store         varchar(64)  not null,
    locator       varchar(512) not null,
    data_type     varchar(64)  not null,
    decision      varchar(16)  not null,   -- ERASE_ON (has a date) or HOLD (until a person lifts it)
    erase_on      timestamptz,             -- ERASE_ON only
    rule          text,                    -- where the rule comes from (law, policy), for the record
    superseded_by uuid references deletion_request (id),  -- the follow-up request that took these over
    primary key (request_id, kind, store, locator)
);
-- The release job looks for rows whose date has come and that no follow-up has taken yet.
create index retained_piece_due on retained_piece (erase_on)
    where decision = 'ERASE_ON' and superseded_by is null;
