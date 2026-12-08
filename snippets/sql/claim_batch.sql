-- Workers claim a batch of due searches with a lease.
--
-- * FOR UPDATE SKIP LOCKED: concurrent workers never get the same row.
-- * locked_until (65 min) outlives one worker cycle (60 min schedule, 55 min budget),
--   so a row is not handed out twice while its cycle is still running.
-- * next_due_at is pushed by 1 h at claim time: if the worker crashes before ingest,
--   the next cycle picks the row up again. A successful ingest sets the real next date.
-- * A global pause (settings key 'pause') stops all claiming, e.g. after a block signal.

create or replace function public.claim_searches(p_limit integer default 20)
returns table (queue_id bigint, location_id integer, pickup_date date, days integer)
language plpgsql
set search_path to 'public'
as $$
declare paused timestamptz;
begin
  select (value->>'pause_until')::timestamptz into paused from settings where key = 'pause';
  if paused is not null and paused > now() then
    return;
  end if;

  return query
  with c as (
    select q.id
    from search_queue q
    join locations l on l.location_id = q.location_id and l.active
    where q.next_due_at <= now()
      and (q.locked_until is null or q.locked_until < now())
      and q.pickup_date >= current_date + 1
    order by q.priority, q.next_due_at
    limit p_limit
    for update of q skip locked
  ), u as (
    update search_queue q
       set locked_until = now() + interval '65 minutes',
           next_due_at  = now() + interval '1 hour'
    from c
    where q.id = c.id
    returning q.id, q.location_id, q.pickup_date, q.days
  )
  select u.id, u.location_id, u.pickup_date, u.days from u;
end $$;
