-- Assistant.AI multi-user, STEP 2 of 2. Run ONLY AFTER the PC program and the phone page
-- are both signed in and working. Turns off the old anonymous access for good.

drop policy if exists "assistant insert" on public.relay_messages;
drop policy if exists "assistant read"   on public.relay_messages;

revoke select, insert on public.relay_messages from anon;
revoke execute on function public.relay_purge() from anon;
revoke execute on function public.relay_purge_live() from anon;

-- Tighten the read policy: from now on each account sees only its own rows.
drop policy if exists "owner read" on public.relay_messages;
create policy "owner read" on public.relay_messages
  for select to authenticated using (owner = auth.uid());

-- Rows written before accounts existed belong to nobody; remove them.
delete from public.relay_messages where owner is null;
