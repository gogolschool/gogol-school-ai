-- ГС Гонорар: экран «Прошлый месяц». Бот ничего не пишет в Озму, только select.
-- Хранится в public.user_functions: bot_prev_month (priority 75, signature (text,text)); текст - bot_month_core (bot_month.sql).
-- Функция ниже совпадает с полем ddl в базе байт в байт.
-- Вью bot.prev_month:
--   { $tg string, $as string null }: SELECT bot_prev_month($tg, $as) AS data FROM (VALUES (1)) AS t(x)

create or replace function public.bot_prev_month(_tg text, _as text default null)
returns jsonb
language sql
stable
as $$
  -- Экран «Прошлый месяц» бота «ГС Гонорар»: прошлый календарный месяц по МСК, те же ключи, что у bot_month. Только чтение.
  -- _as - «смотреть как мастер»: мастер по bot_effective_tg(_tg, _as); смотрят за другого - плюс viewing_as (ФИО).
  with m as (
    select public.bot_master_id(public.bot_effective_tg(_tg, _as)) as id, (now() at time zone 'Europe/Moscow')::date as today
  )
  select public.bot_month_core(m.id, m.today - extract(day from m.today)::int, true)
    || coalesce((select jsonb_build_object('viewing_as', concat_ws(' ', nullif(trim(c.people__last_name), ''),
                                                              nullif(trim(c.people__first_name), '')))
                 from m m2 join base.contacts c on c.id = m2.id
                 where public.bot_effective_tg(_tg, _as) is distinct from _tg), '{}'::jsonb)
  from m
$$;
