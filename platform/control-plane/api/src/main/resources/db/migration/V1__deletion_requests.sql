-- Request state for the control plane. Owner: java1.
-- Flyway version ranges per module: api 1-99, lineage 100-199, bus 200-299.

create table deletion_request (
    id              uuid         primary key,
    subject_id      varchar(128) not null,
    idempotency_key varchar(128) not null unique,  -- same key twice = same request (see DeletionService.submit)
    reason          varchar(32)  not null,
    status          varchar(32)  not null,         -- RECEIVED, FANNED_OUT, PARTIALLY_DONE, VERIFIED, FAILED, EXPIRED
    model_branch    varchar(32)  not null default 'NOT_APPLICABLE',
    deadline        timestamptz  not null,
    created_at      timestamptz  not null,
    updated_at      timestamptz  not null
);
create index deletion_request_open on deletion_request (deadline)
    where status in ('RECEIVED', 'FANNED_OUT', 'PARTIALLY_DONE');

-- At most ONE open request per subject. The service checks this first and answers 409; this
-- index is the backstop for two requests arriving at the same instant (the check and the insert
-- are separate statements, so without it both could pass the check).
create unique index deletion_request_one_open_per_subject on deletion_request (subject_id)
    where status in ('RECEIVED', 'FANNED_OUT', 'PARTIALLY_DONE');

-- Every state change, in order (contract 2). Never updated, only appended.
create table request_event (
    id          bigserial    primary key,
    request_id  uuid         not null references deletion_request (id),
    from_status varchar(32),
    to_status   varchar(32)  not null,
    reason      text,
    at          timestamptz  not null
);

-- One row per store that must act for a request.
create table store_task (
    request_id      uuid        not null references deletion_request (id),
    store           varchar(64) not null,
    state           varchar(16) not null,   -- PENDING, REPORTED, GAVE_UP
    attempts        int         not null,   -- how many commands we have sent so far (never goes down)
    max_attempts    int         not null,   -- give up when attempts reaches this; a manual retry raises it
    next_attempt_at timestamptz,            -- when to resend if still PENDING (timeout or FAILED)
    note            text,                   -- why the task is in its state, in plain words
    command         text        not null,   -- the contract 3a payload, resent unchanged on retry
    last_result     text,                   -- the latest contract 4 payload from the handler
    updated_at      timestamptz not null,
    primary key (request_id, store)
);
create index store_task_due on store_task (next_attempt_at) where state = 'PENDING';

-- Ids of result messages already handled, so a redelivered message is ignored (idempotent consumer).
create table processed_message (
    message_id   uuid        primary key,
    processed_at timestamptz not null default now()
);
