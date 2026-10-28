-- ГС Гонорар: экран «Текущий месяц». Бот ничего не пишет в Озму, только select.
-- Хранится в public.user_functions: bot_lessons (id 28, priority 60), bot_month (id 29, priority 70, signature (text,text)).
-- bot_month(_tg, _as) - режим «смотреть как мастер»: мастер = bot_effective_tg(_tg, _as) (см. bot_viewer.sql);
-- при просмотре за другого в ответ добавляется ключ viewing_as = «Фамилия Имя» мастера, текст тот же, что видит он.
-- Каждая функция ниже совпадает с полем ddl в базе байт в байт.
-- Вью bot.month (public.user_views id 2099):
--   { $tg string, $as string null }: SELECT bot_month($tg, $as) AS data FROM (VALUES (1)) AS t(x)

create or replace function public.bot_lessons(_master integer, _month date)
returns jsonb
language sql
stable
as $$
  -- Занятия мастера за календарный месяц (МСК) для бота «ГС Гонорар». Только чтение.
  -- Одно занятие = все не пропущенные отметки мастера на этом action (куски авто-split склеены).
  -- Дата отметки = "datetime" по МСК; отметка без прихода, но с начислением (аккаунтинг B2B, ручные часы) -
  -- по дате занятия action_datetime; без прихода и без начисления - не занятие.
  -- Сумма = calc_visit_payout каждой отметки (через visit_rate_explain->sum), часы = coalesce(hours_manually, visit_billed_hours).
  -- check (готовый HTML) - «есть что проверить»: часы < 0,75 x максимума часов коллеги-мастера на том же занятии
  -- (коллеги: role = 'Мастер' или в masters_for_actions продукта, без режиссёров; студенты не считаются),
  -- или приход без ухода старше 24 ч. Сравнение часов - только если у мастера есть приход (не аккаунтинг без отметки)
  -- и в тот же день (МСК) у него нет закрытой отметки на другом занятии встык или внахлёст (± 15 мин) - переход между лабами.
  -- Короткое имя продукта: 'LAB04-2026H2' -> 'LAB04' (латинский код с цифрами до первого '-'), иначе имя целиком, до 40 знаков.
  -- Роль B2B (b2b_lesson_kind, иначе хвост имени занятия после имени продукта) сохраняется: 'КРОК Мастермайнд (4 из 4) · аккаунтинг';
  -- не влезает в 40 - укорачивается имя продукта, не роль.
  -- Решения Бэллы 29.10.2026: занятия направления «Иначе» (class_type 'Иначе' продукта, иначе самого занятия) в бот не попадают;
  -- unpriced - на занятии есть смена по категории 4 «не назначена» (visit_rate_explain->unassigned): мастер видит её без суммы,
  -- в итог месяца она не идёт (sum остаётся = calc_visit_payout). Флаг короткой смены не ставится, если у мастера на том же
  -- продукте за 4 недели до этого занятия уже была смена, короткая по тому же правилу 0,75 (повторяющийся рисунок = план).
  with b as (
    select date_trunc('month', _month)::date as d1,
           (date_trunc('month', _month) + interval '1 month')::date as d2
  ),
  cand as materialized (
    select v.id, v.action as lesson_id, v."datetime" as dt, v.datetime_end as dt_end,
           v.hours_manually, v.rate_manually,
           coalesce(v."datetime", les.action_datetime) as t0,
           les.parent_action as product_id,
           coalesce(prod.name, les.name) as pname,
           les.name as lname, prod.name as prod_name, les.b2b_lesson_kind as kind
    from crm.visits_for_lessons v
      join crm.actions les on les.id = v.action
      left join crm.actions prod on prod.id = les.parent_action
      left join crm.class_type ct on ct.id = coalesce(prod.class_type, les.class_type)
      cross join b
    where v.contact = _master
      and not coalesce(v.is_skipped, false)
      and ct.name is distinct from 'Иначе'
      and (coalesce(v."datetime", les.action_datetime) at time zone 'Europe/Moscow')::date >= b.d1
      and (coalesce(v."datetime", les.action_datetime) at time zone 'Europe/Moscow')::date < b.d2
  ),
  ex as materialized (
    select c.*, public.visit_rate_explain(c.id) as e
    from cand c
  ),
  vis as (
    select ex.*,
           round(coalesce((ex.e->>'sum')::numeric, 0), 2) as pay,
           coalesce((ex.e->>'hours')::numeric, 0) as hrs,
           ex.e->>'branch' as branch,
           case when (ex.e->>'masters')::int = 1 then 'один'
                when (ex.e->>'masters')::int = 2 then 'вдвоём'
                when (ex.e->>'masters')::int = 3 then 'втроём'
                when (ex.e->>'masters')::int >= 4 then 'вчетвером' end as word,
           (ex.dt is not null and ex.dt_end is null and ex.hours_manually is null) as is_open,
           coalesce(ex.e->'lines' @> '["повышенная определится ночью"]'::jsonb, false) as hp,
           coalesce((ex.e->>'unassigned')::boolean, false) as unassigned
    from ex
    where ex.dt is not null or ex.hours_manually is not null or coalesce((ex.e->>'sum')::numeric, 0) <> 0
  ),
  -- состав по времени, подряд одинаковые склеены: «вдвоём → втроём»
  comp as (
    select x.lesson_id, string_agg(x.word, ' → ' order by x.t0, x.id) as composition
    from (
      select vis.lesson_id, vis.id, vis.t0, vis.word,
             lag(vis.word) over (partition by vis.lesson_id order by vis.t0, vis.id) as prev
      from vis
      where vis.word is not null
    ) x
    where x.prev is distinct from x.word
    group by x.lesson_id
  ),
  les as (
    select vis.lesson_id,
           min(vis.t0) as t0,
           min(vis.dt) as first_dt,
           max(vis.dt_end) as last_end,
           min(vis.product_id) as product_id,
           min(vis.pname) as pname,
           min(vis.lname) as lname,
           min(vis.prod_name) as prod_name,
           min(vis.kind) as kind,
           sum(vis.pay) as pay,
           sum(vis.hrs) as hrs,
           bool_or(vis.branch in ('manual', 'special')) as manual,
           coalesce(jsonb_agg(distinct vis.rate_manually) filter (where vis.branch = 'manual' and vis.rate_manually is not null),
                    '[]'::jsonb) as manual_rates,
           bool_or(vis.is_open) as is_open,
           bool_or(vis.is_open and vis.dt < now() - interval '24 hours') as open_stale,
           min(vis.dt) filter (where vis.is_open) as open_dt,
           bool_or(vis.hp) as hp,
           bool_and(vis.branch = 'producer') as all_producer,
           bool_or(vis.unassigned) as unpriced
    from vis
    group by vis.lesson_id
  ),
  -- максимум часов коллеги-мастера на том же занятии (сумма его кусков)
  coll as (
    select l.lesson_id, max(x.h) as max_h
    from les l
      cross join lateral (
        select v2.contact, sum(coalesce(v2.hours_manually, public.visit_billed_hours(v2.id), 0)) as h
        from crm.visits_for_lessons v2
          join base.contacts p2 on p2.id = v2.contact
        where v2.action = l.lesson_id
          and v2.contact <> _master
          and not coalesce(v2.is_skipped, false)
          and (p2.people__role = 'Мастер'
               or exists (select 1 from crm.masters_for_actions m2
                          where m2.action = l.product_id and m2.contact = v2.contact))
          and not exists (select 1 from crm.masters_for_actions m3
                          where m3.action = l.product_id and m3.contact = v2.contact and m3.is_stage_producer)
        group by v2.contact
      ) x
    group by l.lesson_id
  ),
  f as (
    select l.*, comp.composition, coll.max_h,
           (l.t0 at time zone 'Europe/Moscow')::date as d,
           case when r.role is null
                then case when length(s.short) > 40 then left(s.short, 39) || '…' else s.short end
                else case when length(s.short) > 37 - length(r.role)
                          then left(s.short, greatest(37 - length(r.role), 12) - 1) || '…' else s.short end
                     || ' · ' || r.role
           end as product
    from les l
      left join comp on comp.lesson_id = l.lesson_id
      left join coll on coll.lesson_id = l.lesson_id
      cross join lateral (select regexp_replace(l.pname, '^([A-Za-z]+[0-9]+)-.*$', '\1') as short) s
      cross join lateral (
        select coalesce(
                 lower(nullif(trim(l.kind), '')),
                 case when l.prod_name is not null and length(l.lname) > length(l.prod_name)
                           and left(l.lname, length(l.prod_name)) = l.prod_name
                      then nullif(trim(both ' -·' from substr(l.lname, length(l.prod_name) + 1)), '') end
               ) as role
      ) r
  ),
  ch as (
    select f.*,
           case
             when f.open_stale then
               to_char(f.d, 'DD.MM') || ' ' || replace(replace(replace(f.product, '&', '&amp;'), '<', '&lt;'), '>', '&gt;')
               || ' — отмечен приход в ' || to_char(f.open_dt at time zone 'Europe/Moscow', 'HH24:MI') || ', ухода нет.'
             when not f.is_open and not f.all_producer and f.first_dt is not null and f.max_h > 0 and f.hrs < 0.75 * f.max_h
                  and not exists (
                    select 1 from crm.visits_for_lessons o
                    where o.contact = _master and o.action <> f.lesson_id
                      and not coalesce(o.is_skipped, false)
                      and o."datetime" is not null and o.datetime_end is not null
                      and (o."datetime" at time zone 'Europe/Moscow')::date = f.d
                      and o."datetime" <= f.last_end + interval '15 minutes'
                      and o.datetime_end >= f.first_dt - interval '15 minutes')
                  -- короткая смена на этом же продукте за 4 недели до занятия - рисунок, а не ошибка: не флаг
                  and not exists (
                    select 1
                    from crm.actions pl
                      cross join lateral (
                        select sum(coalesce(v3.hours_manually, public.visit_billed_hours(v3.id), 0)) as h,
                               bool_or(v3."datetime" is not null) as has_in,
                               bool_and(v3."datetime" is null or v3.datetime_end is not null or v3.hours_manually is not null) as closed
                        from crm.visits_for_lessons v3
                        where v3.action = pl.id and v3.contact = _master and not coalesce(v3.is_skipped, false)
                      ) mh
                      cross join lateral (
                        select max(y.h) as max_h
                        from (
                          select sum(coalesce(v4.hours_manually, public.visit_billed_hours(v4.id), 0)) as h
                          from crm.visits_for_lessons v4
                            join base.contacts p4 on p4.id = v4.contact
                          where v4.action = pl.id
                            and v4.contact <> _master
                            and not coalesce(v4.is_skipped, false)
                            and (p4.people__role = 'Мастер'
                                 or exists (select 1 from crm.masters_for_actions m4
                                            where m4.action = f.product_id and m4.contact = v4.contact))
                            and not exists (select 1 from crm.masters_for_actions m5
                                            where m5.action = f.product_id and m5.contact = v4.contact and m5.is_stage_producer)
                          group by v4.contact
                        ) y
                      ) ph
                    where pl.parent_action = f.product_id
                      and pl.id <> f.lesson_id
                      and (pl.action_datetime at time zone 'Europe/Moscow')::date >= f.d - 28
                      and (pl.action_datetime at time zone 'Europe/Moscow')::date < f.d
                      and mh.has_in and mh.closed and ph.max_h > 0 and mh.h < 0.75 * ph.max_h) then
               to_char(f.d, 'DD.MM') || ' ' || replace(replace(replace(f.product, '&', '&amp;'), '<', '&lt;'), '>', '&gt;')
               || ' — отмечено только '
               || replace(rtrim(rtrim(to_char(round(f.hrs, 2), 'FM999999990.00'), '0'), '.'), '.', ',') || ' ч'
               || coalesce(' (с ' || to_char(f.first_dt at time zone 'Europe/Moscow', 'HH24:MI') || ')', '')
               || ', у коллег '
               || replace(rtrim(rtrim(to_char(round(f.max_h, 2), 'FM999999990.00'), '0'), '.'), '.', ',') || ' ч.'
           end as chk
    from f
  )
  select coalesce(jsonb_agg(jsonb_build_object(
           'lesson_id', ch.lesson_id,
           'date', to_char(ch.d, 'YYYY-MM-DD'),
           'product', ch.product,
           'hours', round(ch.hrs, 2),
           'composition', ch.composition,
           'sum', ch.pay,
           'manual', ch.manual,
           'manual_rates', ch.manual_rates,
           'open', ch.is_open,
           'open_stale', coalesce(ch.open_stale, false),
           'high_pending', ch.hp,
           'unpriced', coalesce(ch.unpriced, false),
           'check', ch.chk
         ) order by ch.t0, ch.lesson_id), '[]'::jsonb)
  from ch
$$;

-- ddl bot_month начинается с drop старой версии (text): при смене signature Озма старую не удаляет, а с двумя
-- версиями вызов bot_month($tg) неоднозначен (42725 not unique). Повторный запуск ddl безвреден.
drop function if exists public.bot_month(text);
create or replace function public.bot_month(_tg text, _as text default null)
returns jsonb
language sql
stable
as $$
  -- Экран «Текущий месяц» бота «ГС Гонорар»: готовый Telegram-текст (HTML), бейдж и кнопки занятий. Только чтение.
  -- Месяц = календарный месяц now() по МСК; занятия - из bot_lessons. Итог N = сумма calc_visit_payout отметок,
  -- налог T = master_tax_on(мастер, сегодня), на руки M = round(N x (1 - T/100)).
  -- Не влезает в 4096 - строки без состава, затем первые занятия и «…и ещё N занятий — выбери в кнопках».
  -- Занятие unpriced (смена по не назначенной категории) - вместо суммы «Ой, кажется, твою оплату ещё не посчитали»,
  -- в N не входит (в число занятий и часы входит). Выплата - до 10-го числа следующего месяца (решения 29.10.2026).
  -- _as - «смотреть как мастер»: мастер по bot_effective_tg(_tg, _as); смотрят за другого - плюс viewing_as (ФИО).
  with m as (
    select public.bot_master_id(public.bot_effective_tg(_tg, _as)) as id, (now() at time zone 'Europe/Moscow')::date as today
  ),
  ls as materialized (
    select public.bot_lessons(m.id, m.today) as arr from m where m.id is not null
  ),
  l as (
    select x.n,
           (x.v->>'lesson_id')::int as lesson_id,
           (x.v->>'date')::date as d,
           x.v->>'product' as product,
           replace(replace(replace(x.v->>'product', '&', '&amp;'), '<', '&lt;'), '>', '&gt;') as product_html,
           (x.v->>'hours')::numeric as hrs,
           x.v->>'composition' as composition,
           (x.v->>'sum')::numeric as pay,
           (x.v->>'manual')::boolean as manual,
           x.v->'manual_rates' as manual_rates,
           (x.v->>'open')::boolean as is_open,
           (x.v->>'open_stale')::boolean as open_stale,
           (x.v->>'high_pending')::boolean as hp,
           coalesce((x.v->>'unpriced')::boolean, false) as unpriced,
           x.v->>'check' as chk
    from ls, jsonb_array_elements(ls.arr) with ordinality as x(v, n)
  ),
  lf as (
    select l.*, z.head || coalesce(' · ' || l.composition, '') || z.tail as line_full, z.head || z.tail as line_short
    from l,
      lateral (
        select
          to_char(l.d, 'DD.MM') || ' ' || l.product_html
            || case when not l.is_open and l.hrs > 0
                    then ' · ' || replace(rtrim(rtrim(to_char(l.hrs, 'FM999999990.00'), '0'), '.'), '.', ',') || ' ч'
                    else '' end as head,
          case when l.manual then ' ✎' else '' end
            || ' — '
            || case when l.open_stale then 'уход не отмечен, сумма после отметки ухода'
                    when l.is_open then 'идёт, сумма после отметки ухода'
                    when l.unpriced then 'Ой, кажется, твою оплату ещё не посчитали'
                    else (case when l.pay = trunc(l.pay) then translate(to_char(l.pay, 'FM999,999,999,990'), ',', E'\u00A0')
                               else translate(to_char(l.pay, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end) || E'\u00A0₽' end
            || case when l.hp and not l.unpriced then ' · повышенная определится ночью' else '' end as tail
      ) z
  ),
  tot as (
    select count(*)::int as k,
           coalesce(sum(lf.pay) filter (where not lf.unpriced), 0) as n_sum,
           coalesce(sum(lf.hrs), 0) as h_sum,
           count(*) filter (where lf.chk is not null)::int as badge,
           bool_or(lf.chk is not null and not lf.open_stale) as any_short,
           bool_or(lf.unpriced) as any_unpriced,
           string_agg(lf.chk, E'\n' order by lf.n) as checks,
           string_agg(lf.line_full, E'\n' order by lf.n) as lines_full,
           string_agg(lf.line_short, E'\n' order by lf.n) as lines_short,
           bool_or(lf.manual and jsonb_array_length(lf.manual_rates) = 0) as any_special,
           coalesce(jsonb_agg(jsonb_build_object('label', to_char(lf.d, 'DD.MM') || ' ' || lf.product,
                                                 'lesson_id', lf.lesson_id) order by lf.n), '[]'::jsonb) as buttons
    from lf
  ),
  rates as (
    select string_agg(case when r = trunc(r) then translate(to_char(r, 'FM999,999,999,990'), ',', E'\u00A0')
                           else translate(to_char(r, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end, ' / ' order by r) as t
    from (select distinct (e.value)::text::numeric as r
          from lf, jsonb_array_elements(lf.manual_rates) e
          where lf.manual) q
  ),
  p as (
    select m.id, m.today, tot.*, rates.t as rates_t,
           coalesce(public.master_tax_on(m.id, m.today), 0) as tax,
           (array['Январь','Февраль','Март','Апрель','Май','Июнь','Июль','Август','Сентябрь','Октябрь','Ноябрь','Декабрь'])
             [extract(month from m.today)::int] as month_name,
           to_char(date_trunc('month', m.today) + interval '1 month', 'MM') as next_mm
    from m, tot, rates
    where m.id is not null
  ),
  t as (
    select p.*,
           '<b>' || p.month_name || ' ' || to_char(p.today, 'YYYY') || ' · на ' || to_char(p.today, 'DD.MM') || '</b>' as title,
           x.n_t, x.m_t, x.h_t, x.tax_t,
           case when p.k % 10 = 1 and p.k % 100 <> 11 then 'занятие'
                when p.k % 10 between 2 and 4 and p.k % 100 not between 12 and 14 then 'занятия'
                else 'занятий' end as k_word
    from p,
      lateral (
        select
          (select case when n = trunc(n) then translate(to_char(n, 'FM999,999,999,990'), ',', E'\u00A0')
                       else translate(to_char(n, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end
             from (select round(p.n_sum, 2) as n) q) as n_t,
          translate(to_char(round(p.n_sum * (1 - p.tax / 100)), 'FM999,999,999,990'), ',', E'\u00A0') as m_t,
          replace(rtrim(rtrim(to_char(round(p.h_sum, 2), 'FM999999990.00'), '0'), '.'), '.', ',') as h_t,
          replace(rtrim(rtrim(to_char(p.tax, 'FM999999990.00'), '0'), '.'), '.', ',') as tax_t
      ) x
  ),
  parts as (
    select t.*,
           t.title || E'\n'
             || case when t.tax > 0
                     then 'Начислено ' || t.n_t || E'\u00A0₽ с налогом ' || t.tax_t || E' %\nна руки ≈ ' || t.m_t || E'\u00A0₽'
                     else 'Начислено ' || t.n_t || E'\u00A0₽, налога нет\nна руки ' || t.n_t || E'\u00A0₽' end
             || ' · ' || t.k || ' ' || t.k_word || ' · ' || t.h_t || ' ч'
             || case when t.any_unpriced then E'\nБез занятий, оплату за которые ещё не посчитали — они ниже.' else '' end as head,
           -- блоки после списка занятий, каждый начинается с пустой строки
           coalesce(E'\n\n' || nullif(concat_ws(E'\n',
               case when t.rates_t is not null then '✎ ставка поставлена вручную — ' || t.rates_t || E'\u00A0₽/ч' end,
               case when t.any_special then '✎ особая ставка на продукте — не по общим правилам' end), ''), '')
             || coalesce(E'\n\n⚠️ Есть что проверить\n' || t.checks
                         || case when t.any_short then E'\nЕсли что-то не так — нажми «Нужна помощь».' else '' end, '')
             || E'\n\nВыплата за ' || lower(t.month_name) || ' — до 10.' || t.next_mm as rest
    from t
  ),
  -- сколько первых коротких строк влезает вместе с хвостом «…и ещё N занятий»
  fit as (
    select max(c.n) as k_fit
    from (select lf.n, sum(length(lf.line_short) + 1) over (order by lf.n) as cum from lf) c, parts
    where length(parts.head) + 2 + c.cum + 60 + length(parts.rest) <= 4096
  ),
  txt as (
    select parts.*,
           case
             when parts.k = 0 then parts.title || E'\nВ этом месяце отметок пока нет.'
             when length(parts.head || E'\n\n' || parts.lines_full || parts.rest) <= 4096
               then parts.head || E'\n\n' || parts.lines_full || parts.rest
             when length(parts.head || E'\n\n' || parts.lines_short || parts.rest) <= 4096
               then parts.head || E'\n\n' || parts.lines_short || parts.rest
             else parts.head || E'\n\n'
                  || coalesce((select string_agg(lf.line_short, E'\n' order by lf.n) from lf where lf.n <= fit.k_fit) || E'\n', '')
                  || '…и ещё ' || (parts.k - coalesce(fit.k_fit, 0))
                  || case when (parts.k - coalesce(fit.k_fit, 0)) % 10 = 1 and (parts.k - coalesce(fit.k_fit, 0)) % 100 <> 11 then ' занятие'
                          when (parts.k - coalesce(fit.k_fit, 0)) % 10 between 2 and 4
                               and (parts.k - coalesce(fit.k_fit, 0)) % 100 not between 12 and 14 then ' занятия'
                          else ' занятий' end
                  || ' — выбери в кнопках' || parts.rest
           end as text
    from parts, fit
  )
  select coalesce(
    (select jsonb_build_object('found', true, 'text', txt.text, 'badge', txt.badge, 'buttons', txt.buttons) from txt),
    jsonb_build_object('found', false))
    || coalesce((select jsonb_build_object('viewing_as', concat_ws(' ', nullif(trim(c.people__last_name), ''),
                                                              nullif(trim(c.people__first_name), '')))
                 from m join base.contacts c on c.id = m.id
                 where public.bot_effective_tg(_tg, _as) is distinct from _tg), '{}'::jsonb)
$$;
