-- ГС Гонорар: режим «смотреть как мастер» для Бэллы и Саши. Бот ничего не пишет в Озму, только select.
-- Разрешение проверяет Озма: вью bot.month / bot.lesson / bot.terms принимают кроме $tg аргумент $as,
-- функции берут мастера по public.bot_effective_tg($tg, $as) - $as учитывается, только если $tg в bot_viewers().
-- Хранится в public.user_functions: bot_viewers (priority 0), bot_effective_tg (priority 5), bot_masters_list (priority 10).
-- Каждая функция ниже совпадает с полем ddl в базе байт в байт.
-- Вью bot.masters:
--   { $tg string }: SELECT bot_masters_list($tg) AS data FROM (VALUES (1)) AS t(x)

create or replace function public.bot_viewers()
returns text[]
language sql
stable
as $$
  -- Telegram ID тех, кто может смотреть бот как любой мастер: владелец и аккаунт продаж.
  -- Telegram ID просматривающих: в Озме настоящие, в публичной копии затёрты
  select array['<tg1>', '<tg2>']::text[]
$$;

create or replace function public.bot_effective_tg(_tg text, _as text)
returns text
language sql
stable
as $$
  -- Чьи данные показывать: _as, если _tg в bot_viewers() и _as не пуст; иначе _tg.
  -- Мастер, передавший _as, получает свои данные - без намёка, что режим существует.
  select case when trim(_tg) = any(public.bot_viewers()) and nullif(trim(_as), '') is not null
              then trim(_as)
              else _tg
         end
$$;

create or replace function public.bot_masters_list(_tg text)
returns jsonb
language sql
stable
as $$
  -- Кнопки выбора мастера для режима «смотреть как мастер»: только для bot_viewers(), остальным {"found": false}.
  -- Мастера = Telegram ID у не удалённых карточек с role = 'Мастер'; один Telegram ID - одна кнопка,
  -- карточка - как у бота (bot_master_id). Подпись «Фамилия Имя», порядок по фамилии.
  select case
    when trim(_tg) = any(public.bot_viewers()) then
      jsonb_build_object('found', true, 'buttons', coalesce((
        select jsonb_agg(jsonb_build_object('label', x.label, 'tg', x.tg) order by x.ln, x.fn, x.tg)
        from (
          select t.tg, c.people__last_name as ln, c.people__first_name as fn,
                 concat_ws(' ', nullif(trim(c.people__last_name), ''), nullif(trim(c.people__first_name), '')) as label
          from (
            select distinct trim(c0.telegram_id) as tg
            from base.contacts c0
            where not c0.is_deleted
              and c0.people__role = 'Мастер'
              and nullif(trim(c0.telegram_id), '') is not null
          ) t
            join base.contacts c on c.id = public.bot_master_id(t.tg)
        ) x), '[]'::jsonb))
    else jsonb_build_object('found', false)
  end
$$;
