-- Placeholders {{EMBED_DIM}} and {{APP_ROLE}} are substituted by jarvis.db.migrate().

create extension if not exists vector;

do $$ begin
  if not exists (select 1 from pg_roles where rolname = '{{APP_ROLE}}') then
    create role {{APP_ROLE}} login;
  end if;
end $$;

create table tenants (
  id uuid primary key default gen_random_uuid(),
  name text not null unique,
  created_at timestamptz not null default now()
);

create table users (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants(id) on delete cascade,
  email text not null,
  role text not null default 'member' check (role in ('admin', 'member')),
  api_key_hash text not null unique,
  created_at timestamptz not null default now(),
  unique (tenant_id, email)
);

-- Anything ingested: files, notes, and one memory source per conversation.
create table sources (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants(id) on delete cascade,
  owner_id uuid references users(id) on delete set null,
  kind text not null check (kind in ('pdf', 'docx', 'text', 'markdown', 'conversation')),
  title text not null,
  filename text,
  sha256 text,
  blob_key text,
  status text not null default 'queued' check (status in ('queued', 'processing', 'ready', 'failed')),
  error text,
  meta jsonb not null default '{}',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create unique index sources_tenant_sha on sources (tenant_id, sha256) where sha256 is not null;
create index sources_tenant_kind on sources (tenant_id, kind, created_at desc);

create table pages (
  tenant_id uuid not null references tenants(id) on delete cascade,
  source_id uuid not null references sources(id) on delete cascade,
  page_index int not null,
  page_label text,
  char_count int not null,
  needs_ocr boolean not null default false,
  primary key (source_id, page_index)
);

create table conversations (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants(id) on delete cascade,
  user_id uuid not null references users(id) on delete cascade,
  title text not null default 'New conversation',
  memory_source_id uuid references sources(id) on delete set null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create index conversations_user on conversations (tenant_id, user_id, updated_at desc);

create table messages (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants(id) on delete cascade,
  conversation_id uuid not null references conversations(id) on delete cascade,
  role text not null check (role in ('user', 'assistant')),
  content text not null,
  citations jsonb not null default '[]',
  usage jsonb,
  created_at timestamptz not null default now()
);
create index messages_conversation on messages (conversation_id, created_at);

create table chunks (
  id uuid primary key default gen_random_uuid(),
  tenant_id uuid not null references tenants(id) on delete cascade,
  source_id uuid not null references sources(id) on delete cascade,
  source_kind text not null,
  ord int not null,
  context text not null default '',
  body text not null,
  blocks jsonb not null,               -- [{text, page_index, page_label}] = citable units
  embedding vector({{EMBED_DIM}}) not null,
  embed_model text not null,
  fts tsvector generated always as (to_tsvector('simple', context || ' ' || body)) stored,
  meta jsonb not null default '{}',
  created_at timestamptz not null default now(),
  unique (source_id, ord)
);
create index chunks_embedding on chunks using hnsw (embedding vector_cosine_ops);
create index chunks_fts on chunks using gin (fts);
create index chunks_tenant on chunks (tenant_id, source_kind);

-- Postgres-backed job queue (claimed with FOR UPDATE SKIP LOCKED). Not tenant-scoped:
-- the worker reads a job, then does the work inside that job's tenant context.
create table jobs (
  id bigserial primary key,
  tenant_id uuid not null references tenants(id) on delete cascade,
  kind text not null,
  payload jsonb not null,
  status text not null default 'queued' check (status in ('queued', 'running', 'done', 'failed')),
  attempts int not null default 0,
  last_error text,
  run_after timestamptz not null default now(),
  locked_at timestamptz,
  created_at timestamptz not null default now()
);
create index jobs_ready on jobs (run_after) where status = 'queued';

create table usage_events (
  id bigserial primary key,
  tenant_id uuid not null references tenants(id) on delete cascade,
  user_id uuid,
  kind text not null,
  model text,
  input_tokens int not null default 0,
  output_tokens int not null default 0,
  cache_read_tokens int not null default 0,
  created_at timestamptz not null default now()
);
create index usage_tenant_time on usage_events (tenant_id, created_at);

create table audit_log (
  id bigserial primary key,
  tenant_id uuid not null references tenants(id) on delete cascade,
  user_id uuid,
  action text not null,
  target text,
  created_at timestamptz not null default now()
);

-- Row-level security: every tenant-owned table is visible only when app.tenant_id
-- (set per transaction by Database.tenant()) matches. No setting -> no rows.
do $$
declare t text;
begin
  foreach t in array array['sources','pages','conversations','messages','chunks','usage_events','audit_log'] loop
    execute format('alter table %I enable row level security', t);
    execute format(
      'create policy tenant_isolation on %I using (tenant_id = nullif(current_setting(''app.tenant_id'', true), '''')::uuid) '
      'with check (tenant_id = nullif(current_setting(''app.tenant_id'', true), '''')::uuid)', t);
  end loop;
end $$;

grant usage on schema public to {{APP_ROLE}};
grant select on tenants, users to {{APP_ROLE}};
grant select, insert, update, delete on sources, pages, conversations, messages, chunks, jobs, usage_events, audit_log to {{APP_ROLE}};
grant usage, select on all sequences in schema public to {{APP_ROLE}};
