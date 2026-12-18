-- Transactional outbox. Owner: java1.
--
-- Problem it solves: "save the request in PostgreSQL, then publish to RabbitMQ" is two
-- separate systems. If the app crashes between the two, the request exists but no store
-- is ever told. Instead we write the message into this table in the SAME transaction as
-- the request. Either both are saved or neither is. A relay then copies unpublished rows
-- to RabbitMQ and marks them published. A crash at any point only delays a message; it
-- can never lose one. (It can send one twice, which is why every consumer is idempotent.)

create table outbox_message (
    id           bigserial    primary key,
    exchange     varchar(128) not null,
    routing_key  varchar(256) not null,
    message_id   uuid         not null unique,
    payload      text         not null,         -- the full JSON envelope (contract 3)
    created_at   timestamptz  not null default now(),
    published_at timestamptz
);
create index outbox_unpublished on outbox_message (id) where published_at is null;
