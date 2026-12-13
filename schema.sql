-- Sliver Supabase schema: auth + metadata ONLY. No media files ever
-- touch Supabase Storage (1GB free tier stays untouched). Media lives
-- temporarily on our VPS worker disk and auto-deletes.
-- Run this in the new project's SQL editor after creating the project
-- inside the Cutty/Snip organization.

create table if not exists public.jobs (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  url text not null,
  title text,
  kind text not null check (kind in ('transcript','segment','audio','frame','silence')),
  status text not null default 'queued'
    check (status in ('queued','working','done','failed','expired')),
  worker_job_id text,
  error text,
  created_at timestamptz not null default now(),
  expires_at timestamptz not null default now() + interval '6 hours'
);

create table if not exists public.segments (
  id uuid primary key default gen_random_uuid(),
  job_id uuid not null references public.jobs(id) on delete cascade,
  user_id uuid not null references auth.users(id) on delete cascade,
  name text not null,
  size_bytes bigint,
  start_seconds numeric,
  end_seconds numeric,
  downloaded_at timestamptz,
  expires_at timestamptz not null default now() + interval '6 hours'
);

create table if not exists public.transcripts (
  job_id uuid primary key references public.jobs(id) on delete cascade,
  user_id uuid not null references auth.users(id) on delete cascade,
  language text,
  segments jsonb not null default '[]',
  created_at timestamptz not null default now()
);

alter table public.jobs enable row level security;
alter table public.segments enable row level security;
alter table public.transcripts enable row level security;

-- Each account sees only its own queue. That is the whole security model.
create policy "own jobs" on public.jobs
  for all using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "own segments" on public.segments
  for all using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "own transcripts" on public.transcripts
  for all using (auth.uid() = user_id) with check (auth.uid() = user_id);
