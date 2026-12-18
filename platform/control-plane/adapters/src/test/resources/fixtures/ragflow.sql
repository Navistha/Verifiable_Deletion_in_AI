-- Subset of RAGFlow v1.0.0 tables (internal/entity/document.go, file.go, dataset.go), MySQL.
create table knowledgebase (id varchar(32) primary key, user_id varchar(32) not null default '', tenant_id varchar(32) not null,
                            name varchar(128) not null, embd_id varchar(128) not null, created_by varchar(32) not null);
create table document (id varchar(32) primary key, kb_id varchar(256) not null, user_id varchar(32) not null default '',
                       parser_id varchar(32) not null, type varchar(32) not null, created_by varchar(32) not null,
                       name varchar(255), location varchar(255), content_hash varchar(32) default '',
                       suffix varchar(32) not null, create_time bigint);
create table file (id varchar(32) primary key, parent_id varchar(32) not null, user_id varchar(32) not null default '',
                   tenant_id varchar(32) not null, created_by varchar(32) not null, name varchar(255) not null,
                   location varchar(255), size bigint default 0, type varchar(32) not null, source_type varchar(128) not null default '');
create table file2document (id varchar(32) primary key, file_id varchar(32), document_id varchar(32));

insert into knowledgebase values ('kb1', 'tenantA', 'tenantA', 'Docs', 'bge', 'userA');
insert into document values
  ('doc1', 'kb1', 'userA', 'naive', 'pdf', 'userA', 'a.pdf', 'a.pdf', 'abc', 'pdf', 1),
  ('doc2', 'kb1', 'userB', 'naive', 'pdf', 'userB', 'b.pdf', 'b.pdf', 'def', 'pdf', 2);
insert into file values ('file1', 'folderA', 'userA', 'tenantA', 'userA', 'a.pdf', 'a.pdf', 10, 'pdf', '');
insert into file2document values ('fd1', 'file1', 'doc1');
