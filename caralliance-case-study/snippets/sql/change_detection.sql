-- Store changes, not snapshots.
--
-- prices_current holds only the latest price per (location, date, length, car group, filter, rank).
-- A trigger writes a row to price_history only when the price or the supplier really changed,
-- and records offers that disappeared. Dashboards use a 3 % noise threshold (is_significant)
-- so that rounding and currency jitter do not show up as "price moved".

create or replace function public.is_significant(a numeric, b numeric)
returns boolean
language sql
immutable
as $$ select a is not null and b is not null and a > 0 and abs(b / a - 1) >= 0.03 $$;

create or replace function public.prices_history_trg()
returns trigger
language plpgsql
set search_path to 'public'
as $$
begin
  if tg_op = 'INSERT' then
    return new;
  elsif tg_op = 'UPDATE' then
    if new.price_total is distinct from old.price_total
       or new.supplier is distinct from old.supplier then
      insert into price_history (location_id, pickup_date, days, car_group, filter, rank,
                                 change, supplier, price_total, price_per_day,
                                 old_supplier, old_price_total)
      values (new.location_id, new.pickup_date, new.days, new.car_group, new.filter, new.rank,
              case when new.supplier is distinct from old.supplier then 'supplier' else 'price' end,
              new.supplier, new.price_total, new.price_per_day, old.supplier, old.price_total);
    end if;
    return new;
  else
    -- an offer that disappeared is a change too, unless it is housekeeping
    -- (past pickup dates, or a cleanup job that sets app.skip_history = '1')
    if old.pickup_date >= current_date
       and coalesce(current_setting('app.skip_history', true), '') <> '1' then
      insert into price_history (location_id, pickup_date, days, car_group, filter, rank,
                                 change, old_supplier, old_price_total)
      values (old.location_id, old.pickup_date, old.days, old.car_group, old.filter, old.rank,
              'removed', old.supplier, old.price_total);
    end if;
    return old;
  end if;
end $$;

create trigger prices_history
after insert or update or delete on prices_current
for each row execute function prices_history_trg();
