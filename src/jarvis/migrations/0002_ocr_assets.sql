-- OCR + captured images. Placeholders as in 0001.

alter table sources drop constraint sources_kind_check;
alter table sources add constraint sources_kind_check
  check (kind in ('pdf', 'docx', 'text', 'markdown', 'image', 'conversation'));

alter table pages add column ocr boolean not null default false;

-- Images captured from documents: whole scanned pages and figures. Their OCR text is also
-- embedded as chunks (blocks carry asset_id + bbox), so it is searchable and citable.
create table assets (
  id uuid primary key,
  tenant_id uuid not null references tenants(id) on delete cascade,
  source_id uuid not null references sources(id) on delete cascade,
  page_index int,
  kind text not null check (kind in ('page_scan', 'figure')),
  blob_key text not null,
  width int not null,
  height int not null,
  bbox jsonb,                      -- [x0, y0, x1, y1] fractions of the page, top-left origin
  ocr_text text not null default '',
  ocr_confidence real,
  created_at timestamptz not null default now()
);
create index assets_source on assets (source_id, page_index);
create index assets_blob on assets (tenant_id, blob_key);

alter table assets enable row level security;
create policy tenant_isolation on assets
  using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
grant select, insert, update, delete on assets to {{APP_ROLE}};
