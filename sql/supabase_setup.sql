-- Assistant.AI relay setup. Paste ALL of this in Supabase > SQL Editor > Run. Safe to run twice.
-- The table only ever holds encrypted messages. Rows older than 6 hours are purged automatically.

create table if not exists public.relay_messages (
  id         bigint generated always as identity primary key,
  channel    text not null,
  sender     text not null check (sender in ('c','p')),
  payload    text not null check (length(payload) < 400000),
  created_at timestamptz not null default now()
);

create index if not exists relay_messages_channel_id on public.relay_messages (channel, id);
create index if not exists relay_messages_created_at on public.relay_messages (created_at);  -- speeds up the purge deletes

alter table public.relay_messages enable row level security;

drop policy if exists "assistant insert" on public.relay_messages;
drop policy if exists "assistant read"   on public.relay_messages;
create policy "assistant insert" on public.relay_messages for insert to anon with check (true);
create policy "assistant read"   on public.relay_messages for select to anon using (true);

grant usage on schema public to anon;
grant select, insert on public.relay_messages to anon;

create or replace function public.relay_purge() returns void
language sql security definer set search_path = public as $$
  delete from public.relay_messages where created_at < now() - interval '6 hours';
$$;
revoke all on function public.relay_purge() from public;
grant execute on function public.relay_purge() to anon;

-- Live screen (v3.4): frames are deleted after 40 seconds so the free database does not fill up. Safe to run twice.
create or replace function public.relay_purge_live() returns void
language sql security definer set search_path = public as $$
  delete from public.relay_messages where channel like 's-%v' and created_at < now() - interval '40 seconds';
$$;
revoke all on function public.relay_purge_live() from public;
grant execute on function public.relay_purge_live() to anon;

-- OPTIONAL (recommended if the project supports pg_cron): server-side cleanup so old rows are purged
-- even while every PC is offline. Uncomment and run once:
-- select cron.schedule('relay-purge', '*/10 * * * *', $$select public.relay_purge()$$);
-- select cron.schedule('relay-purge-live', '* * * * *', $$select public.relay_purge_live()$$);
