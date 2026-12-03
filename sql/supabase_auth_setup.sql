-- Assistant.AI multi-user, STEP 1 of 2. Safe to run on the existing project, safe to run twice.
-- Adds per-user ownership to relay rows but KEEPS the old anonymous access working,
-- so the current PC keeps working until every device is signed in (step 2 removes anon).

alter table public.relay_messages
  add column if not exists owner uuid references auth.users (id) on delete cascade;

create index if not exists relay_messages_owner_id on public.relay_messages (owner, id);

-- A signed-in user can only insert rows as themselves and only read their own rows.
drop policy if exists "owner insert" on public.relay_messages;
create policy "owner insert" on public.relay_messages
  for insert to authenticated with check (owner = auth.uid());

drop policy if exists "owner read" on public.relay_messages;
create policy "owner read" on public.relay_messages
  for select to authenticated using (owner = auth.uid() or owner is null);  -- 'or owner is null' keeps old unsigned rows visible during the switch-over; step 2 tightens this

grant select, insert on public.relay_messages to authenticated;
grant execute on function public.relay_purge() to authenticated;
grant execute on function public.relay_purge_live() to authenticated;
