-- Subset of Dify 1.20.0 tables (api/models/dataset.py, api/models/model.py), PostgreSQL.
create table upload_files (id uuid primary key, tenant_id uuid not null, storage_type varchar(255) not null,
                           key varchar(255) not null, name varchar(255) not null, size int not null,
                           extension varchar(255) not null, created_by uuid not null, created_at timestamp not null default now());
create table documents (id uuid primary key, tenant_id uuid not null, dataset_id uuid not null, position int not null,
                        data_source_type varchar(255) not null, data_source_info text, name varchar(255) not null,
                        created_by uuid not null, created_at timestamp not null default now());
create table document_segments (id uuid primary key, tenant_id uuid not null, dataset_id uuid not null,
                                document_id uuid not null, position int not null, content text not null,
                                created_by uuid not null, index_node_id varchar(255), index_node_hash varchar(255),
                                created_at timestamp not null default now());
create table child_chunks (id uuid primary key, tenant_id uuid not null, dataset_id uuid not null, document_id uuid not null,
                           segment_id uuid not null, position int not null, content text not null, created_by uuid not null,
                           index_node_id varchar(255), index_node_hash varchar(255), created_at timestamp not null default now());
create table embeddings (id uuid primary key, model_name varchar(255) not null, hash varchar(64) not null,
                         embedding bytea not null, provider_name varchar(255) not null default '',
                         created_at timestamp not null default now(),
                         constraint embedding_hash_idx unique (model_name, hash, provider_name));

-- Two accounts in one workspace; both uploaded a file containing the SAME sentence.
insert into upload_files values
  ('11111111-1111-1111-1111-111111111111', 'aaaaaaaa-0000-0000-0000-000000000000', 'opendal', 'upload_files/t/alice.pdf', 'alice.pdf', 10, 'pdf', 'a11ce000-0000-0000-0000-000000000000', now()),
  ('22222222-2222-2222-2222-222222222222', 'aaaaaaaa-0000-0000-0000-000000000000', 'opendal', 'upload_files/t/bob.pdf', 'bob.pdf', 10, 'pdf', 'b0b00000-0000-0000-0000-000000000000', now());
insert into documents values
  ('d1111111-0000-0000-0000-000000000000', 'aaaaaaaa-0000-0000-0000-000000000000', 'da7a5e70-1234-5678-9abc-def012345678', 1, 'upload_file', '{"upload_file_id": "11111111-1111-1111-1111-111111111111"}', 'alice.pdf', 'a11ce000-0000-0000-0000-000000000000', now()),
  ('d2222222-0000-0000-0000-000000000000', 'aaaaaaaa-0000-0000-0000-000000000000', 'da7a5e70-1234-5678-9abc-def012345678', 2, 'upload_file', '{"upload_file_id": "22222222-2222-2222-2222-222222222222"}', 'bob.pdf', 'b0b00000-0000-0000-0000-000000000000', now());
insert into document_segments values
  ('5e600001-0000-0000-0000-000000000000', 'aaaaaaaa-0000-0000-0000-000000000000', 'da7a5e70-1234-5678-9abc-def012345678', 'd1111111-0000-0000-0000-000000000000', 1, 'Alice private text', 'a11ce000-0000-0000-0000-000000000000', 'node-a1', '1111111111111111111111111111111111111111111111111111111111111111', now()),
  ('5e600002-0000-0000-0000-000000000000', 'aaaaaaaa-0000-0000-0000-000000000000', 'da7a5e70-1234-5678-9abc-def012345678', 'd1111111-0000-0000-0000-000000000000', 2, 'The company policy is public.', 'a11ce000-0000-0000-0000-000000000000', 'node-a2', '2222222222222222222222222222222222222222222222222222222222222222', now()),
  ('5e600003-0000-0000-0000-000000000000', 'aaaaaaaa-0000-0000-0000-000000000000', 'da7a5e70-1234-5678-9abc-def012345678', 'd2222222-0000-0000-0000-000000000000', 1, 'The company policy is public.', 'b0b00000-0000-0000-0000-000000000000', 'node-b1', '2222222222222222222222222222222222222222222222222222222222222222', now());
insert into child_chunks values
  ('c0000001-0000-0000-0000-000000000000', 'aaaaaaaa-0000-0000-0000-000000000000', 'da7a5e70-1234-5678-9abc-def012345678', 'd1111111-0000-0000-0000-000000000000', '5e600001-0000-0000-0000-000000000000', 1, 'Alice', 'a11ce000-0000-0000-0000-000000000000', 'node-a1-c1', null, now());
