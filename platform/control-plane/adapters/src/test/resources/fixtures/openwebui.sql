-- Subset of Open WebUI v0.13.5 tables (backend/open_webui/models/files.py, knowledge.py):
-- only the columns the adapter reads, with the same names and types.
create table file (id text primary key, user_id text, hash text, filename text, path text, data json, meta json,
                   created_at bigint, updated_at bigint);
create table knowledge (id text primary key, user_id text, name text, description text, meta json,
                        created_at bigint, updated_at bigint);
create table knowledge_file (id text primary key, knowledge_id text not null references knowledge (id) on delete cascade,
                             file_id text not null references file (id) on delete cascade, directory_id text,
                             user_id text not null, created_at bigint not null, updated_at bigint not null);

insert into file values
  ('f1', 'u-alice', 'b6852634dc2f06a824a87f75bac1358e5c3c0fb4c70295d21a597227fa4826d4', 'cv.pdf', '/app/backend/data/uploads/f1_cv.pdf', '{"content":"full text"}', '{}', 1, 1),
  ('f2', 'u-alice', null, 'notes.txt', '/app/backend/data/uploads/f2_notes.txt', '{}', '{}', 2, 2),
  ('f3', 'u-bob', null, 'bob.txt', '/app/backend/data/uploads/f3_bob.txt', '{}', '{}', 3, 3);
insert into knowledge values ('kb-team', 'u-alice', 'Team', '', '{}', 1, 1);
insert into knowledge_file values ('kf1', 'kb-team', 'f1', null, 'u-alice', 1, 1);
