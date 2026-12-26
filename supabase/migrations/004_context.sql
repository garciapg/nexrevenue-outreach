-- Private business context (offers, terms, decisions) that every session can read. This repo is public, so the
-- internal numbers live here and not in a file. Service role only, like the rest of the schema.
create table if not exists outreach.context (
  key        text primary key,
  title      text not null,
  body       text not null,
  updated_at timestamptz not null default now()
);
alter table outreach.context enable row level security;
