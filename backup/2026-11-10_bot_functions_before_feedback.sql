-- ГС Гонорар: ddl функций до правок по отзыву мастеров 10.11.2026 (байт в байт из public.user_functions)

-- ===== user_functions id 28 =====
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

-- ===== user_functions id 30 =====
drop function if exists public.bot_lesson(text, integer);
create or replace function public.bot_lesson(_tg text, _lesson integer, _as text default null)
returns jsonb
language sql
stable
as $$
  -- Экран «Как посчитано» бота «ГС Гонорар»: разбор одного занятия готовым Telegram-текстом (HTML). Только чтение.
  -- Занятие должно быть в bot_lessons мастера за текущий или прошлый месяц (МСК), иначе {"found": false, "text": "Это занятие не из твоих"}.
  -- Заголовок (продукт, дата, часы, сумма) - из bot_lessons, как строка на экране месяца.
  -- Части = отметки этого мастера на занятии по времени; строки части - visit_rate_explain (сумма = calc_visit_payout).
  -- Коллеги в части - только фамилии мастеров (role = 'Мастер' или в masters_for_actions продукта, без режиссёров),
  -- чья отметка пересекается с частью больше минуты; их деньги не показываются.
  -- Смена открыта - арифметика «× 0 ч = 0 ₽» убирается, остаётся «идёт — сумма появится после отметки ухода».
  -- Повышенная - одна строка в конце: по платным на день занятия и порогу из hrm.b2c_rate_rules (только лаба/интенсив по правилам).
  -- Смена по не назначенной категории (visit_rate_explain->unassigned) - вместо арифметики «Ой, кажется, твою оплату ещё
  -- не посчитали», в заголовке суммы нет, строки о повышенной нет (решение 29.10.2026). Занятия «Иначе» в bot_lessons не попадают -
  -- на них ответ «Это занятие не из твоих».
  -- _as - «смотреть как мастер»: мастер по bot_effective_tg(_tg, _as); смотрят за другого - плюс viewing_as (ФИО).
  with m as (
    select public.bot_master_id(public.bot_effective_tg(_tg, _as)) as id, (now() at time zone 'Europe/Moscow')::date as today
  ),
  ls_cur as materialized (
    select x.v
    from m, jsonb_array_elements(public.bot_lessons(m.id, m.today)) as x(v)
    where m.id is not null and _lesson is not null and (x.v->>'lesson_id')::int = _lesson
  ),
  ls as materialized (
    select ls_cur.v from ls_cur
    union all
    -- прошлый месяц смотрим, только если в текущем занятия нет
    select x.v
    from m, jsonb_array_elements(public.bot_lessons(m.id, m.today - extract(day from m.today)::int)) as x(v)
    where m.id is not null and _lesson is not null and (x.v->>'lesson_id')::int = _lesson
      and not exists (select 1 from ls_cur)
  ),
  hdr as (
    select ls.v->>'product' as product,
           replace(replace(replace(ls.v->>'product', '&', '&amp;'), '<', '&lt;'), '>', '&gt;') as product_html,
           (ls.v->>'date')::date as d,
           (ls.v->>'hours')::numeric as hrs,
           (ls.v->>'sum')::numeric as pay,
           (ls.v->>'manual')::boolean as manual,
           (ls.v->>'open')::boolean as is_open,
           (ls.v->>'open_stale')::boolean as open_stale,
           (ls.v->>'high_pending')::boolean as hp,
           coalesce((ls.v->>'unpriced')::boolean, false) as unpriced
    from ls
  ),
  les as (
    select l.id, l.parent_action as product_id, l.action_datetime, l.paid_requests_on_day as paid, ct.name as ct_name,
           (select r.high_rate_threshold from hrm.b2c_rate_rules r
             where r.start_date <= hdr.d order by r.start_date desc limit 1) as thr
    from hdr
      cross join crm.actions l
      left join crm.actions prod on prod.id = l.parent_action
      left join crm.class_type ct on ct.id = prod.class_type
    where l.id = _lesson
  ),
  pv as materialized (
    select v.id, v."datetime" as dt, v.datetime_end as dt_end, v.hours_manually,
           coalesce(v."datetime", les.action_datetime) as t0,
           public.visit_rate_explain(v.id) as e
    from crm.visits_for_lessons v, m, les
    where v.action = les.id and v.contact = m.id
      and not coalesce(v.is_skipped, false)
  ),
  p as (
    select pv.*,
           row_number() over (order by pv.t0, pv.id) as n,
           coalesce((pv.e->>'hours')::numeric, 0) as hrs,
           pv.e->>'branch' as branch,
           coalesce((pv.e->>'unassigned')::boolean, false) as unassigned,
           case when (pv.e->>'masters')::int = 1 then 'один'
                when (pv.e->>'masters')::int = 2 then 'вдвоём'
                when (pv.e->>'masters')::int = 3 then 'втроём'
                when (pv.e->>'masters')::int >= 4 then 'вчетвером' end as word,
           (pv.dt is not null and pv.dt_end is null and pv.hours_manually is null) as is_open
    from pv
    -- как в bot_lessons: без прихода и без начисления - не часть занятия
    where pv.dt is not null or pv.hours_manually is not null or coalesce((pv.e->>'sum')::numeric, 0) <> 0
  ),
  -- коллеги-мастера, пересекавшиеся с частью больше минуты (незакрытая отметка - до текущего момента)
  pc as (
    select p.n,
           coalesce(array(
             select x.ln
             from (
               select distinct v2.contact, coalesce(nullif(c2.people__last_name, ''), c2.people__first_name) as ln
               from crm.visits_for_lessons v2
                 join base.contacts c2 on c2.id = v2.contact
               where v2.action = (select les.id from les)
                 and v2.contact <> (select m.id from m)
                 and not coalesce(v2.is_skipped, false)
                 and v2."datetime" is not null
                 and p.dt is not null
                 and v2."datetime" < coalesce(p.dt_end, greatest(now(), p.dt)) - interval '1 minute'
                 and coalesce(v2.datetime_end, greatest(now(), v2."datetime")) > p.dt + interval '1 minute'
                 and (c2.people__role = 'Мастер'
                      or exists (select 1 from crm.masters_for_actions m2
                                 where m2.action = (select les.product_id from les) and m2.contact = v2.contact))
                 and not exists (select 1 from crm.masters_for_actions m3
                                 where m3.action = (select les.product_id from les) and m3.contact = v2.contact
                                   and m3.is_stage_producer)
             ) x
             where x.ln is not null
             order by x.ln
           ), '{}'::text[]) as names
    from p
  ),
  pt as (
    select p.*, pc.names,
           lag(pc.names) over (order by p.n) as prev_names,
           lag(p.word) over (order by p.n) as prev_word
    from p join pc on pc.n = p.n
  ),
  pb as (
    select pt.n, pt.branch, pt.unassigned,
           pt.n > 1 and (pt.names is distinct from pt.prev_names or pt.word is distinct from pt.prev_word) as changed,
           concat_ws(' · ',
             case when pt.dt is not null
                  then to_char(pt.dt at time zone 'Europe/Moscow', 'HH24:MI') || '–'
                       || coalesce(to_char(pt.dt_end at time zone 'Europe/Moscow', 'HH24:MI'), '…') end,
             -- состав: «вдвоём (ты, Старцев)», дальше изменения «втроём (+ Тимошенко)»; без числа мастеров (B2B) - без скобок
             nullif(concat_ws(' ', pt.word,
               case when pt.word is not null then '(' || w.who || ')' else w.who end), ''),
             case when not pt.is_open and pt.hrs > 0
                  then replace(rtrim(rtrim(to_char(round(pt.hrs, 2), 'FM999999990.00'), '0'), '.'), '.', ',') || ' ч' end
           ) as head_raw,
           case when pt.unassigned then 'Ой, кажется, твою оплату ещё не посчитали'
           else array_to_string(array(
             select case when pt.is_open
                         then regexp_replace(regexp_replace(t.l, E' × [0-9,]+ ч( = [0-9\u00A0,]+\u00A0₽)?$', ''), E': 0\u00A0₽/ч$', '')
                         else t.l end
             from jsonb_array_elements_text(pt.e->'lines') with ordinality as t(l, k)
             where t.l <> 'повышенная определится ночью'
             order by t.k
           ), E'\n') end as body_raw
    from pt,
      lateral (
        select case when pt.n = 1 or pt.prev_names is null
                    then case when cardinality(pt.names) > 0 then 'ты, ' || array_to_string(pt.names, ', ') end
                    else nullif(concat_ws('; ',
                           '+ ' || nullif(array_to_string(array(select a from unnest(pt.names) a
                                                                where not a = any(pt.prev_names) order by a), ', '), ''),
                           '− ' || nullif(array_to_string(array(select a from unnest(pt.prev_names) a
                                                                where not a = any(pt.names) order by a), ', '), '')), '')
               end as who
      ) w
  ),
  parts as (
    select count(*)::int as k,
           bool_or(pb.changed) as changed,
           bool_or(pb.branch = 'b2c_rules' and not pb.unassigned) as any_rules,
           bool_or(pb.branch = 'manual') as any_manual,
           string_agg(
             concat_ws(E'\n',
               nullif(replace(replace(replace(pb.head_raw, '&', '&amp;'), '<', '&lt;'), '>', '&gt;'), ''),
               nullif(replace(replace(replace(pb.body_raw, '&', '&amp;'), '<', '&lt;'), '>', '&gt;'), '')),
             E'\n\n' order by pb.n) as body,
           string_agg(
             nullif(replace(replace(replace(pb.head_raw, '&', '&amp;'), '<', '&lt;'), '>', '&gt;'), ''),
             E'\n' order by pb.n) as heads
    from pb
  ),
  t as (
    select hdr.*, parts.*, les.paid, les.thr, les.ct_name,
           '<b>' || hdr.product_html || ' · '
             || (array['вс','пн','вт','ср','чт','пт','сб'])[extract(dow from hdr.d)::int + 1] || ' ' || to_char(hdr.d, 'DD.MM')
             || case when not hdr.is_open and hdr.hrs > 0
                     then ' · ' || replace(rtrim(rtrim(to_char(hdr.hrs, 'FM999999990.00'), '0'), '.'), '.', ',') || ' ч'
                     else '' end
             || case when hdr.manual then ' ✎' else '' end
             || case when hdr.open_stale then ' — уход не отмечен, сумма после отметки ухода'
                     when hdr.is_open then ' — идёт, сумма после отметки ухода'
                     when hdr.unpriced then ''
                     else ' — ' || (select case when n = trunc(n) then translate(to_char(n, 'FM999,999,999,990'), ',', E'\u00A0')
                                       else translate(to_char(n, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end
                             from (select round(hdr.pay, 2) as n) q) || E'\u00A0₽' end
             || '</b>' as title,
           case when parts.k > 1
                then case when parts.changed then 'Состав менялся, поэтому ' else 'Смена записана отметками подряд — ' end
                     || case parts.k when 2 then 'две части' when 3 then 'три части' when 4 then 'четыре части'
                                     else parts.k || ' частей' end || ':' end as intro,
           concat_ws(E'\n',
             case when parts.any_rules and les.ct_name in ('Лаборатория', 'Интенсив', 'Интенсив YNG', 'Интенсив СПБ') then
               case when hdr.hp then 'Повышенная определится ночью — платные на день занятия ещё не посчитаны.'
                    when les.paid is not null and les.thr is not null and les.paid >= les.thr
                      then 'Повышенная: на ' || hdr.product_html || ' ' || les.thr || '+ платных.'
                    when les.paid is not null and les.thr is not null
                      then 'Повышенной нет: на ' || hdr.product_html || ' меньше ' || les.thr || ' платных.' end end,
             case when parts.any_manual then 'Вопрос по ручной ставке — кнопка «Нужна помощь».' end) as tail
    from hdr, parts, les
  ),
  txt as (
    select case
             when length(concat_ws(E'\n\n', t.title || coalesce(E'\n' || t.intro, ''), t.body, nullif(t.tail, ''))) <= 4096
               then concat_ws(E'\n\n', t.title || coalesce(E'\n' || t.intro, ''), t.body, nullif(t.tail, ''))
             -- не влезает: только заголовки частей (время, состав, часы)
             when length(concat_ws(E'\n\n', t.title || coalesce(E'\n' || t.intro, ''), t.heads, nullif(t.tail, ''))) <= 4096
               then concat_ws(E'\n\n', t.title || coalesce(E'\n' || t.intro, ''), t.heads, nullif(t.tail, ''))
             else substr(t.title || E'\n\n' || t.heads, 1,
                         4090 - strpos(reverse(substr(t.title || E'\n\n' || t.heads, 1, 4090)), E'\n')) || E'\n…'
           end as text
    from t
  )
  select coalesce(
    (select jsonb_build_object('found', true, 'text', txt.text) from txt),
    jsonb_build_object('found', false, 'text', 'Это занятие не из твоих'))
    || coalesce((select jsonb_build_object('viewing_as', concat_ws(' ', nullif(trim(c.people__last_name), ''),
                                                              nullif(trim(c.people__first_name), '')))
                 from m join base.contacts c on c.id = m.id
                 where public.bot_effective_tg(_tg, _as) is distinct from _tg), '{}'::jsonb)
$$;

-- ===== user_functions id 31 =====
drop function if exists public.bot_terms(text);
create or replace function public.bot_terms(_tg text, _as text default null)
returns jsonb
language sql
stable
as $$
  -- Экран «Мои ставки» бота «ГС Гонорар»: готовый Telegram-текст (HTML). Только чтение.
  -- Всё на сегодня (МСК): в каждом справочнике строка с максимальной start_date <= сегодня.
  -- Лаба/интенсив/курс - по правилам на руки (как b2c_visit_rate_info): сумма категории (hrm.b2c_category_amounts;
  -- категория из hrm.b2c_master_categories, не назначена - 4) минус шаг за мастера (hrm.b2c_rate_rules), состав
  -- считается до втроём; курс = (сумма - шаг) x множитель курса, без повышенной; повышенная = + надбавка за час.
  -- На экране - на руки за одно занятие: лаба/интенсив за 4 ч, курс за 3 ч.
  -- Остальные типы (HEAD, ОУ и т.п.) - hrm.rates_for_masters, действующая на сегодня строка, ставка за час С НАЛОГОМ
  -- (так её берёт calc_visit_payout: ставка x часы, налог сверху не добавляется). B2B - одной строкой «у аккаунта».
  -- «Сейчас у тебя» - лабы/интенсивы мастера (не режиссёр) с занятиями в этом месяце или позже:
  -- paid_requests_on(продукт, сегодня) >= порога -> по повышенной, иначе по обычной; число платных не показывается.
  -- Особая ставка мастера на таком продукте (special_rate_net) - сумма на руки и причина.
  -- Условие следующей категории - comment категории, если в нём есть слово «категори».
  -- Решения 29.10.2026: у мастера без строки в hrm.b2c_master_categories (на сегодня) таблиц лабы/интенсива/курса нет,
  -- нет и строки «Категория …» и «по обычной / по повышенной» в «Сейчас у тебя» - только справочник, B2B, особые ставки.
  -- Направление «Иначе» не показывается ни в справочнике, ни в «Сейчас у тебя».
  -- _as - «смотреть как мастер»: мастер по bot_effective_tg(_tg, _as); смотрят за другого - плюс viewing_as (ФИО).
  with m as (
    select public.bot_master_id(public.bot_effective_tg(_tg, _as)) as id, (now() at time zone 'Europe/Moscow')::date as today
  ),
  who as (
    select m.id, m.today,
           c.people__work_entity as we,
           coalesce(public.master_tax_on(m.id, m.today), 0) as tax
    from m join base.contacts c on c.id = m.id
  ),
  rules as (
    select r.* from hrm.b2c_rate_rules r, m
    where r.start_date <= m.today order by r.start_date desc limit 1
  ),
  cat as (
    select mc.category, mc.start_date, mc.comment from hrm.b2c_master_categories mc, m
    where mc.master = m.id and mc.start_date <= m.today
    order by mc.start_date desc limit 1
  ),
  amt as (
    select a.amount_net, a.start_date from hrm.b2c_category_amounts a, m
    where a.category = coalesce((select cat.category from cat), 4) and a.start_date <= m.today
    order by a.start_date desc limit 1
  ),
  -- на руки за занятие по составам: лаба/интенсив 4 ч (обычная и повышенная), курс 3 ч
  g as (
    select k.n, k.word,
           (amt.amount_net - (k.n - 1) * rules.step_per_master) * 4 as lab,
           (amt.amount_net - (k.n - 1) * rules.step_per_master + rules.high_rate_extra) * 4 as lab_high,
           (amt.amount_net - (k.n - 1) * rules.step_per_master) * rules.course_multiplier * 3 as course
    from (values (1, 'один'), (2, 'вдвоём'), (3, 'втроём')) as k(n, word), amt, rules
  ),
  gf as (
    select g.n, g.word,
           (select case when x = trunc(x) then translate(to_char(x, 'FM999,999,999,990'), ',', E'\u00A0')
                        else translate(to_char(x, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end || E'\u00A0₽'
              from (select round(g.lab, 2) as x) q) as lab_t,
           (select case when x = trunc(x) then translate(to_char(x, 'FM999,999,999,990'), ',', E'\u00A0')
                        else translate(to_char(x, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end || E'\u00A0₽'
              from (select round(g.lab_high, 2) as x) q) as lab_high_t,
           (select case when x = trunc(x) then translate(to_char(x, 'FM999,999,999,990'), ',', E'\u00A0')
                        else translate(to_char(x, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end || E'\u00A0₽'
              from (select round(g.course, 2) as x) q) as course_t
    from g
  ),
  grid as (
    select '<pre>' || rpad('', 7) || lpad('обычная', 10) || lpad((select rules.high_rate_threshold from rules) || '+ платных', 14) || E'\n'
             || string_agg(rpad(gf.word, 7) || lpad(gf.lab_t, 10) || lpad(gf.lab_high_t, 14), E'\n' order by gf.n)
             || '</pre>' as lab_table,
           string_agg(gf.word || ' ' || gf.course_t, ' · ' order by gf.n) as course_line
    from gf
    having count(*) > 0
  ),
  -- справочник: на каждый тип - действующая на сегодня строка (последняя по start_date), без B2C-правил и B2B
  cr as (
    select distinct on (r.type) r.type, ct.name as ct_name,
           r.rate_for_one as r1, r.rate_for_two as r2, r.rate_for_three as r3, r.rate_for_four as r4
    from who
      join hrm.rates_for_masters r on r.master = who.id
      join crm.class_type ct on ct.id = r.type
    where coalesce(r.start_date, date '2000-01-01') <= who.today
      and coalesce(r.end_date, date '2100-01-01') >= who.today
      and ct.name not in ('Лаборатория', 'Интенсив', 'Интенсив YNG', 'Интенсив СПБ', 'Курс', 'B2B', 'Иначе')
    order by r.type, coalesce(r.start_date, date '2000-01-01') desc, r.id desc
  ),
  crl as (
    select string_agg(
             replace(replace(replace(cr.ct_name, '&', '&amp;'), '<', '&lt;'), '>', '&gt;') || ' — '
             -- одно число - только если все четыре состава равны; иначе по составам (нулевой состав calc оплатит 0, его не показываем)
             || case when cr.r1 = cr.r2 and cr.r2 = cr.r3 and cr.r3 = cr.r4
                     then (select f from (select case when x = trunc(x) then translate(to_char(x, 'FM999,999,999,990'), ',', E'\u00A0')
                                                      else translate(to_char(x, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end as f
                                            from (select max(y) as x from unnest(array[cr.r1, cr.r2, cr.r3, cr.r4]) y where y > 0) q) q2)
                     else array_to_string(array(
                            select z.word || ' ' || case when z.x = trunc(z.x) then translate(to_char(z.x, 'FM999,999,999,990'), ',', E'\u00A0')
                                                         else translate(to_char(z.x, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end
                            from (values (1, 'один', cr.r1), (2, 'вдвоём', cr.r2), (3, 'втроём', cr.r3), (4, 'вчетвером', cr.r4)) as z(n, word, x)
                            where z.x > 0 order by z.n), ' · ')
                end || E'\u00A0₽/ч',
             E'\n' order by cr.ct_name) as t
    from cr
    where greatest(cr.r1, cr.r2, cr.r3, cr.r4) > 0
  ),
  b2b as (
    select exists (
      select 1 from who join hrm.rates_for_masters r on r.master = who.id
      where r.type = 23
        and coalesce(r.start_date, date '2000-01-01') <= who.today
        and coalesce(r.end_date, date '2100-01-01') >= who.today) as has
  ),
  -- текущие продукты: лабы/интенсивы и продукты с особой ставкой, где есть занятия в этом месяце или позже
  cur as (
    select prod.id, prod.name, ct.name as ct_name, mfa.special_rate_net, mfa.special_reason,
           case when ct.name in ('Лаборатория', 'Интенсив', 'Интенсив YNG', 'Интенсив СПБ')
                then public.paid_requests_on(prod.id, who.today) end as paid,
           (select min(l.action_datetime) from crm.actions l where l.parent_action = prod.id
              and (l.action_datetime at time zone 'Europe/Moscow')::date >= date_trunc('month', who.today)::date) as first_l
    from who
      join crm.masters_for_actions mfa on mfa.contact = who.id
      join crm.actions prod on prod.id = mfa.action
      left join crm.class_type ct on ct.id = prod.class_type
    where not coalesce(mfa.is_stage_producer, false)
      and ct.name is distinct from 'Иначе'
      -- без категории - только особые ставки (обычная / повышенная относятся к таблице, которой у него нет)
      and (mfa.special_rate_net is not null or exists (select 1 from cat))
      and (ct.name in ('Лаборатория', 'Интенсив', 'Интенсив YNG', 'Интенсив СПБ') or mfa.special_rate_net is not null)
      and exists (select 1 from crm.actions l where l.parent_action = prod.id
                    and (l.action_datetime at time zone 'Europe/Moscow')::date >= date_trunc('month', who.today)::date)
  ),
  curl as (
    select string_agg(
             '· ' || replace(replace(replace(
                       case when length(cur.name) > 40 then left(cur.name, 39) || '…' else cur.name end,
                       '&', '&amp;'), '<', '&lt;'), '>', '&gt;')
             || ' — '
             || case when cur.special_rate_net is not null
                     then 'особая ставка '
                          || (select case when x = trunc(x) then translate(to_char(x, 'FM999,999,999,990'), ',', E'\u00A0')
                                          else translate(to_char(x, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end
                                from (select round(cur.special_rate_net, 2) as x) q)
                          || E'\u00A0₽/ч на руки'
                          || coalesce(': ' || replace(replace(replace(nullif(trim(cur.special_reason), ''),
                                                '&', '&amp;'), '<', '&lt;'), '>', '&gt;'), '')
                     when cur.paid >= (select rules.high_rate_threshold from rules)
                     then (select rules.high_rate_threshold from rules) || '+ платных, считаем по повышенной'
                     else 'меньше ' || (select rules.high_rate_threshold from rules) || ' платных, пока по обычной'
                end,
             E'\n' order by cur.first_l, cur.name) as t
    from cur
  ),
  p as (
    select who.*,
           coalesce((select cat.category from cat), 4) as category,
           (select cat.category from cat) is null as no_cat,
           (select cat.comment from cat) as cat_comment,
           case when exists (select 1 from cat)
                then greatest((select cat.start_date from cat), (select amt.start_date from amt), (select rules.start_date from rules))
           end as since,
           case when who.we = 'ИП' then 'ИП, '
                when who.we in ('Cамозанятый', 'Самозанятый') then 'самозанятый, '
                else '' end
             || case when who.tax > 0
                     then 'налог ' || replace(rtrim(rtrim(to_char(who.tax, 'FM999999990.00'), '0'), '.'), '.', ',')
                          || ' % — школа начисляет его сверху'
                     else 'налога нет' end as status_t
    from who
  ),
  t as (
    select p.*,
           '<b>Мои ставки'
             || coalesce(' · с ' || extract(day from p.since)::int || ' '
                         || (array['января','февраля','марта','апреля','мая','июня','июля','августа','сентября','октября','ноября','декабря'])
                              [extract(month from p.since)::int]
                         || ' ' || extract(year from p.since)::int, '')
             || '</b>' || E'\n'
             || case when p.no_cat then upper(left(p.status_t, 1)) || substr(p.status_t, 2)
                     else 'Категория ' || p.category || ' · ' || p.status_t
                          || E'\n' || 'Ниже суммы на руки за одно занятие' end as head,
           concat_ws(E'\n\n',
             case when grid.lab_table is not null and not p.no_cat
                  then 'ЛАБА И ИНТЕНСИВ · 4 часа' || E'\n' || grid.lab_table end,
             case when grid.course_line is not null and not p.no_cat
                  then 'КУРС · 3 часа · повышенной нет' || E'\n' || grid.course_line end,
             case when grid.lab_table is not null and not p.no_cat
                  then 'Занятие длиннее или короче — ставка за час × часы. Вчетвером и больше — как втроём.' end,
             case when crl.t is not null or b2b.has
                  then concat_ws(E'\n', 'ДРУГИЕ ЗАНЯТИЯ · за час, с налогом (к выплате)', crl.t,
                                 case when b2b.has then 'B2B — ставка по роли в проекте, подробности у аккаунта' end) end,
             case when curl.t is not null then 'Сейчас у тебя:' || E'\n' || curl.t end,
             case when p.cat_comment ilike '%категори%'
                  then replace(replace(replace(trim(p.cat_comment), '&', '&amp;'), '<', '&lt;'), '>', '&gt;') end
           ) as body
    from p
      left join grid on true
      left join crl on true
      left join curl on true
      cross join b2b
  ),
  txt as (
    select case when length(t.head || E'\n\n' || t.body) <= 4096 then concat_ws(E'\n\n', t.head, nullif(t.body, ''))
                else substr(t.head || E'\n\n' || t.body, 1,
                            4090 - strpos(reverse(substr(t.head || E'\n\n' || t.body, 1, 4090)), E'\n')) || E'\n…'
           end as text
    from t
  )
  select coalesce(
    (select jsonb_build_object('found', true, 'text', txt.text) from txt),
    jsonb_build_object('found', false))
    || coalesce((select jsonb_build_object('viewing_as', concat_ws(' ', nullif(trim(c.people__last_name), ''),
                                                              nullif(trim(c.people__first_name), '')))
                 from m join base.contacts c on c.id = m.id
                 where public.bot_effective_tg(_tg, _as) is distinct from _tg), '{}'::jsonb)
$$;

-- ===== user_functions id 35 =====
drop function if exists public.bot_month_core(integer, date, boolean);
create or replace function public.bot_month_core(_master integer, _month date, _closed boolean, _today date default null)
returns jsonb
language sql
stable
as $$
  -- Ядро экранов «Текущий месяц» (_closed = false, _month = сегодня) и «Прошлый месяц» (_closed = true, _month = любой день месяца)
  -- бота «ГС Гонорар»: готовый Telegram-текст (HTML), бейдж и кнопки занятий. Только чтение. _master null - {"found": false}.
  -- Занятия - из bot_lessons. Итог N = сумма calc_visit_payout отметок,
  -- налог T = master_tax_on(мастер, сегодня), на руки M = round(N x (1 - T/100)).
  -- Не влезает в 4096 - строки без состава, затем первые занятия и «…и ещё N занятий — выбери в кнопках».
  -- Занятие unpriced (смена по не назначенной категории) - вместо суммы «Ой, кажется, твою оплату ещё не посчитали»,
  -- в N не входит (в число занятий и часы входит). Выплата - до 10-го числа следующего месяца (решения 29.10.2026).
  -- _today - «на какую дату смотрим», null = сегодня по МСК (нужен только прошлому месяцу и проверкам границы срока).
  -- Прошлый месяц (решение 02.11.2026, ТЗ «Экран 5»): без налога. К занятиям добавляются
  -- доп. занятия staffs.masters_additional_lessons месяца (без «Иначе» и нулевых аннулированных) - строкой списка и в итоге, без кнопки.
  -- Срок = 10-е число месяца, следующего за показанным. Блок «Есть что проверить» и badge - по тем же правилам и с тем же текстом,
  -- что в текущем месяце, но только по срок включительно; позже блока нет, badge = 0. Позже срока вместо «до 10.ММ» - «в работе».
  -- Строка выплаты по строкам masters_salary_records месяца без «Иначе» и нулевых, оплачена = payment_date задан и не позже _today:
  -- P = оплачено, U = не оплачено, D = даты оплат, diff = N - P.
  --   P = 0 - «Начислено N ₽, выплата до 10.ММ» (позже срока «выплата в работе»);
  --   U <> 0, либо diff > 0 и есть занятие в день последней оплаты или позже - «Выплачено P ₽, остальное — до 10.ММ» (позже срока «остальное — в работе»);
  --   иначе - «Выплачено D: P ₽ ✅»; если занятий больше, чем выплачено (diff >= 1), а фразы о разнице нет - без ✅.
  -- Фраза о разнице - только после полной выплаты и только если разницу объясняет правка отметки: diff не меньше 1 ₽, не больше
  -- самого дорогого занятия месяца и не больше 10 % выплаченного, среди строк нет ручных (is_manual: сумму ввели руками, причину разницы
  -- по ней не определить), нет unpriced и незакрытых смен.
  -- Иначе показываем выплаченное без фразы: неверная разница хуже, чем никакой.
  with m as (
    select _master as id, _month as today, coalesce(_today, (now() at time zone 'Europe/Moscow')::date) as asof
  ),
  ls as materialized (
    select public.bot_lessons(m.id, m.today) as arr from m where m.id is not null
  ),
  l0 as (
    select x.n as n0,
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
    union all
    -- доп. занятия: только прошлый месяц
    select 1000000 + row_number() over (order by a."date", a.id),
           null::int,
           (a."date" at time zone 'Europe/Moscow')::date,
           s.short,
           replace(replace(replace(s.short, '&', '&amp;'), '<', '&lt;'), '>', '&gt;'),
           coalesce(a.hours, 0),
           null::text,
           a.price,
           false, '[]'::jsonb, false, false, false, false,
           null::text
    from staffs.masters_additional_lessons a
      left join fin.segments sg on sg.id = a.fin_segment
      cross join lateral (
        select case when length(z.nm) > 40 then left(z.nm, 39) || '…' else z.nm end as short
        from (select coalesce(nullif(trim(a.name), ''), nullif(trim(a.name_for_act), ''), 'Доп. занятие') as nm) z
      ) s
    where _closed
      and a.master = _master
      and (a."date" at time zone 'Europe/Moscow')::date >= date_trunc('month', _month)::date
      and (a."date" at time zone 'Europe/Moscow')::date < (date_trunc('month', _month) + interval '1 month')::date
      and sg.name is distinct from 'Иначе'
      and coalesce(a.price, 0) <> 0
  ),
  l as (
    select l0.*, row_number() over (order by l0.d, l0.n0) as n
    from l0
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
           coalesce(bool_or(lf.is_open), false) as any_open,
           max(lf.pay) filter (where lf.lesson_id is not null and not lf.unpriced) as max_pay,
           string_agg(lf.chk, E'\n' order by lf.n) as checks,
           string_agg(lf.line_full, E'\n' order by lf.n) as lines_full,
           string_agg(lf.line_short, E'\n' order by lf.n) as lines_short,
           bool_or(lf.manual and jsonb_array_length(lf.manual_rates) = 0) as any_special,
           coalesce(jsonb_agg(jsonb_build_object('label', to_char(lf.d, 'DD.MM') || ' ' || lf.product,
                                                 'lesson_id', lf.lesson_id) order by lf.n)
                      filter (where lf.lesson_id is not null), '[]'::jsonb) as buttons
    from lf
  ),
  rates as (
    select string_agg(case when r = trunc(r) then translate(to_char(r, 'FM999,999,999,990'), ',', E'\u00A0')
                           else translate(to_char(r, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end, ' / ' order by r) as t
    from (select distinct (e.value)::text::numeric as r
          from lf, jsonb_array_elements(lf.manual_rates) e
          where lf.manual) q
  ),
  -- выплата за месяц (только прошлый месяц)
  pay as (
    select coalesce(sum(r.amount) filter (where r.is_paid), 0) as paid_sum,
           coalesce(sum(r.amount) filter (where not r.is_paid), 0) as unpaid_sum,
           array_agg(distinct r.payment_date order by r.payment_date) filter (where r.is_paid) as paid_dates,
           coalesce(bool_or(r.is_manual), false) as pay_manual
    from (
      select sr.amount, sr.payment_date, sr.is_manual,
             (sr.payment_date is not null and sr.payment_date <= (select m.asof from m)) as is_paid
      from staffs.masters_salary_records sr
        left join fin.segments sg on sg.id = sr.fin_segment
      where _closed
        and sr.master = _master
        and sr."year" = extract(year from _month)::int
        and sr."month" = extract(month from _month)::int
        and sg.name is distinct from 'Иначе'
        and coalesce(sr.amount, 0) <> 0
    ) r
  ),
  p as (
    select m.id, m.today, m.asof, tot.*, rates.t as rates_t, pay.*,
           (date_trunc('month', m.today) + interval '1 month')::date + 9 as pay_deadline,
           coalesce(public.master_tax_on(m.id, m.today), 0) as tax,
           (array['Январь','Февраль','Март','Апрель','Май','Июнь','Июль','Август','Сентябрь','Октябрь','Ноябрь','Декабрь'])
             [extract(month from m.today)::int] as month_name,
           to_char(date_trunc('month', m.today) + interval '1 month', 'MM') as next_mm
    from m, tot, rates, pay
    where m.id is not null
  ),
  t as (
    select p.*,
           '<b>' || p.month_name || ' ' || to_char(p.today, 'YYYY')
             || case when _closed then '' else ' · на ' || to_char(p.today, 'DD.MM') end || '</b>' as title,
           x.n_t, x.m_t, x.h_t, x.tax_t, x.paid_t, x.diff_t, x.accr_t, x.dates_t, y.diff, y.later, sn.show_note,
           case when p.k % 10 = 1 and p.k % 100 <> 11 then 'занятие'
                when p.k % 10 between 2 and 4 and p.k % 100 not between 12 and 14 then 'занятия'
                else 'занятий' end as k_word
    from p,
      lateral (
        select round(p.n_sum - p.paid_sum, 2) as diff,
               -- занятие в день последней оплаты или позже: выплата его ещё не покрывала
               exists (select 1 from lf
                       where lf.lesson_id is not null and not lf.unpriced and lf.pay > 0
                         and lf.d >= p.paid_dates[cardinality(p.paid_dates)]) as later
      ) y,
      lateral (
        -- фраза о разнице: разницу объясняет правка отметки (правила в шапке функции)
        select coalesce(_closed and p.paid_sum > 0 and p.unpaid_sum = 0 and not p.pay_manual and not coalesce(p.any_unpriced, false)
                        and not p.any_open and abs(y.diff) >= 1 and abs(y.diff) <= p.max_pay and abs(y.diff) <= 0.1 * p.paid_sum,
                        false) as show_note
      ) sn,
      lateral (
        select
          (select case when n = trunc(n) then translate(to_char(n, 'FM999,999,999,990'), ',', E'\u00A0')
                       else translate(to_char(n, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end
             from (select round(p.n_sum, 2) as n) q) as n_t,
          (select case when n = trunc(n) then translate(to_char(n, 'FM999,999,999,990'), ',', E'\u00A0')
                       else translate(to_char(n, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end
             from (select round(p.paid_sum, 2) as n) q) as paid_t,
          (select case when n = trunc(n) then translate(to_char(n, 'FM999,999,999,990'), ',', E'\u00A0')
                       else translate(to_char(n, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end
             from (select abs(y.diff) as n) q) as diff_t,
          (select case when n = trunc(n) then translate(to_char(n, 'FM999,999,999,990'), ',', E'\u00A0')
                       else translate(to_char(n, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end
             from (select round(case when p.n_sum = 0 then p.unpaid_sum else p.n_sum end, 2) as n) q) as accr_t,
          -- «30.09» или «30.09 и 15.10»
          (select regexp_replace(string_agg(to_char(e.d, 'DD.MM'), ', ' order by e.d), ', ([0-9.]+)$', ' и \1')
             from unnest(p.paid_dates) as e(d)) as dates_t,
          translate(to_char(round(p.n_sum * (1 - p.tax / 100)), 'FM999,999,999,990'), ',', E'\u00A0') as m_t,
          replace(rtrim(rtrim(to_char(round(p.h_sum, 2), 'FM999999990.00'), '0'), '.'), '.', ',') as h_t,
          replace(rtrim(rtrim(to_char(p.tax, 'FM999999990.00'), '0'), '.'), '.', ',') as tax_t
      ) x
  ),
  parts as (
    select t.*,
           t.title || E'\n'
             || case
                  when not _closed then
                    case when t.tax > 0
                         then 'Начислено ' || t.n_t || E'\u00A0₽ с налогом ' || t.tax_t || E' %\nна руки ≈ ' || t.m_t || E'\u00A0₽'
                         else 'Начислено ' || t.n_t || E'\u00A0₽, налога нет\nна руки ' || t.n_t || E'\u00A0₽' end
                    || ' · ' || t.k || ' ' || t.k_word || ' · ' || t.h_t || ' ч'
                  when t.paid_sum = 0 then
                    'Начислено ' || t.accr_t || E'\u00A0₽'
                    || case when t.n_sum = 0 and t.unpaid_sum = 0 then ''
                            when t.asof > t.pay_deadline then ', выплата в работе'
                            else ', выплата до 10.' || t.next_mm end
                  when t.unpaid_sum <> 0 or (t.diff >= 1 and t.later) then
                    'Выплачено ' || t.paid_t || E'\u00A0₽, остальное — '
                    || case when t.asof > t.pay_deadline then 'в работе' else 'до 10.' || t.next_mm end
                  else 'Выплачено ' || t.dates_t || ': ' || t.paid_t || E'\u00A0₽'
                       -- занятий больше, чем выплачено, а фразы о разнице нет: галочка была бы неправдой
                       || case when t.diff >= 1 and not t.show_note then '' else ' ✅' end
                end
             || case when t.any_unpriced then E'\nБез занятий, оплату за которые ещё не посчитали — они ниже.' else '' end as head,
           -- блоки после списка занятий, каждый начинается с пустой строки
           coalesce(E'\n\n' || nullif(concat_ws(E'\n',
               case when t.rates_t is not null then '✎ ставка поставлена вручную — ' || t.rates_t || E'\u00A0₽/ч' end,
               case when t.any_special then '✎ особая ставка на продукте — не по общим правилам' end), ''), '')
             || case when not _closed or t.asof <= t.pay_deadline then
                    coalesce(E'\n\n⚠️ Есть что проверить\n' || t.checks
                             || case when t.any_short then E'\nЕсли что-то не так — нажми «Нужна помощь».' else '' end, '')
                  else '' end
             || case
                  when _closed then
                    case
                      when t.show_note then
                        case when t.diff < 0
                             then E'\n\nПо занятиям сейчас ' || t.n_t || E'\u00A0₽ — после выплаты отметку поправили. '
                                  || 'Разница остаётся за тобой, возвращать ничего не нужно.'
                             when not t.later
                             then E'\n\nПосле выплаты отметку поправили — доплатим ' || t.diff_t || E'\u00A0₽ в следующую выплату.'
                             else '' end
                      else '' end
                  else E'\n\nВыплата за ' || lower(t.month_name) || ' — до 10.' || t.next_mm
                end as rest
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
             when parts.k = 0 and not _closed then parts.title || E'\nВ этом месяце отметок пока нет.'
             -- прошлый месяц без занятий: строка выплаты, только если по месяцу есть выплата
             when parts.k = 0 and parts.paid_sum = 0 and parts.unpaid_sum = 0 then parts.title || E'\nЗанятий в этом месяце не было.'
             when parts.k = 0 then parts.head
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
    (select jsonb_build_object('found', true, 'text', txt.text, 'badge', case when _closed and txt.asof > txt.pay_deadline then 0 else txt.badge end, 'buttons', txt.buttons) from txt),
    jsonb_build_object('found', false))
$$;

-- ===== user_functions id 27 =====
create or replace function public.visit_rate_explain(_visit integer)
returns jsonb
language sql
stable
as $$
  -- Как посчитана сумма одной смены мастера - строками для бота «ГС Гонорар» (спека 2026-10-26-master-pay-bot-design.md).
  -- Только чтение. Своей формулы денег нет: sum = calc_visit_payout, hours - как в calc_visit_payout,
  -- rate = sum / hours. Строки - пояснение к этой сумме; части B2C-ставки берутся из b2c_visit_rate_info.
  -- Ветки в порядке calc_visit_payout: producer -> b2b -> manual -> special -> b2c_rules -> catalog.
  -- Деньги: 1 750 / 7 475,50, разряды и перед ₽ - неразрывный пробел (U+00A0), чтобы число не переносилось; часы: 2 / 4,5 / 2,75; состав: один / вдвоём / втроём / вчетвером.
  with v as (
    select vfl.id, vfl.contact, vfl.rate_manually, vfl.masters,
           vfl."datetime" as dt, vfl.datetime_end as dt_end, vfl.hours_manually,
           (vfl."datetime" at time zone 'Europe/Moscow')::date as d,
           vfl.action as lesson_id, les.parent_action as product_id, les.name as lesson_name,
           les.b2b_lesson_kind as kind, les.paid_requests_on_day as paid,
           (select r.high_rate_threshold from hrm.b2c_rate_rules r
             where r.start_date <= (vfl."datetime" at time zone 'Europe/Moscow')::date order by r.start_date desc limit 1) as thr,
           prod.class_type, ct.name as ct_name,
           coalesce(mfa.is_stage_producer, false) as is_producer,
           mfa.special_rate_net, mfa.special_reason,
           public.calc_visit_payout(vfl.id) as pay,
           coalesce(vfl.hours_manually, public.visit_billed_hours(vfl.id), 0) as hrs,
           public.b2c_visit_rate_info(vfl.id) as info
    from crm.visits_for_lessons vfl
      left join crm.actions les on les.id = vfl.action
      left join crm.actions prod on prod.id = les.parent_action
      left join crm.class_type ct on ct.id = prod.class_type
      left join crm.masters_for_actions mfa on mfa.action = les.parent_action and mfa.contact = vfl.contact
    where vfl.id = _visit
  ),
  -- число мастеров для справочника - как в calc_visit_payout: поле masters, иначе отметки сотрудников без режиссёров
  cnt as (
    select count(*)::int as n
    from crm.visits_for_lessons v2
      join base.contacts p2 on p2.id = v2.contact
      left join crm.masters_for_actions m2 on m2.action = (select product_id from v) and m2.contact = v2.contact
    where v2.action = (select lesson_id from v)
      and p2.people__is_employee and v2."datetime" is not null
      and not coalesce(m2.is_stage_producer, false)
  ),
  -- коллеги с «Не учитывать в числе мастеров», пересекавшиеся по времени больше минуты (как excl в b2c_visit_rate_info)
  excl as (
    select count(*)::int as n,
           string_agg(x.name, ', ' order by x.name) as names
    from (
      select distinct coalesce(nullif(p3.people__first_name, ''), p3.people__last_name) as name, v3.contact
      from crm.visits_for_lessons v3
        join crm.masters_for_actions m3 on m3.action = (select product_id from v) and m3.contact = v3.contact
        join base.contacts p3 on p3.id = v3.contact
      where v3.action = (select lesson_id from v)
        and m3.not_counted_in_masters
        and v3.contact <> (select contact from v)
        and v3."datetime" is not null and v3.datetime_end is not null
        and v3."datetime" < (select dt_end from v) - interval '1 minute'
        and (select dt from v) < v3.datetime_end - interval '1 minute'
    ) x
  ),
  b as (
    select v.*,
           case
             when v.is_producer then 'producer'
             when v.kind is not null or v.class_type = 23 then 'b2b'
             when v.rate_manually is not null then 'manual'
             when (v.info->>'rate') is not null and v.special_rate_net is not null then 'special'
             when (v.info->>'rate') is not null then 'b2c_rules'
             else 'catalog'
           end as branch,
           case
             when (v.info->>'rate') is not null then (v.info->>'masters')::int
             when v.lesson_name in ('ACT03-2021H1', 'ACT10-2021H2', 'ACT03-2022H1') then 1
             when v.masters >= 1 then v.masters
             else nullif(cnt.n, 0)
           end as m_n,
           (v.info->>'base_net')::numeric as base_net,
           (v.info->>'step')::numeric as step,
           (v.info->>'course_mult')::numeric as course_mult,
           (v.info->>'high_extra')::numeric as high_extra,
           (v.info->>'net')::numeric as net,
           (v.info->>'rate')::numeric as b2c_rate,
           (v.info->>'tax')::numeric as tax,
           case when v.hrs > 0 then round(v.pay / v.hrs, 2) end as rate,
           excl.n as excl_n, excl.names as excl_names
    from v, cnt, excl
  ),
  -- форматирование: деньги с пробелами по разрядам и копейками через запятую; числа без хвостовых нулей
  f as (
    select b.*,
           case when b.m_n is null then null when b.m_n = 1 then 'один' when b.m_n = 2 then 'вдвоём'
                when b.m_n = 3 then 'втроём' else 'вчетвером' end as word,
           x.base_t, x.step_t, x.after_step_t, x.after_course_t, x.final_t, x.net_t, x.b2c_rate_t,
           x.rate_t, x.manual_t, x.pay_t, x.hrs_t, x.mult_t, x.tax_t, x.high_t
    from b,
      lateral (
        select
          (select case when n = trunc(n) then translate(to_char(n, 'FM999,999,999,990'), ',', E'\u00A0')
                       else translate(to_char(n, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end
             from (select b.base_net as n) q) as base_t,
          (select case when n = trunc(n) then translate(to_char(n, 'FM999,999,999,990'), ',', E'\u00A0')
                       else translate(to_char(n, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end
             from (select b.step as n) q) as step_t,
          (select case when n = trunc(n) then translate(to_char(n, 'FM999,999,999,990'), ',', E'\u00A0')
                       else translate(to_char(n, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end
             from (select b.base_net - b.step as n) q) as after_step_t,
          (select case when n = trunc(n) then translate(to_char(n, 'FM999,999,999,990'), ',', E'\u00A0')
                       else translate(to_char(n, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end
             from (select (b.base_net - b.step) * b.course_mult as n) q) as after_course_t,
          (select case when n = trunc(n) then translate(to_char(n, 'FM999,999,999,990'), ',', E'\u00A0')
                       else translate(to_char(n, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end
             from (select (b.base_net - b.step) * b.course_mult + b.high_extra as n) q) as final_t,
          (select case when n = trunc(n) then translate(to_char(n, 'FM999,999,999,990'), ',', E'\u00A0')
                       else translate(to_char(n, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end
             from (select b.net as n) q) as net_t,
          (select case when n = trunc(n) then translate(to_char(n, 'FM999,999,999,990'), ',', E'\u00A0')
                       else translate(to_char(n, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end
             from (select b.b2c_rate as n) q) as b2c_rate_t,
          (select case when n = trunc(n) then translate(to_char(n, 'FM999,999,999,990'), ',', E'\u00A0')
                       else translate(to_char(n, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end
             from (select b.rate as n) q) as rate_t,
          (select case when n = trunc(n) then translate(to_char(n, 'FM999,999,999,990'), ',', E'\u00A0')
                       else translate(to_char(n, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end
             from (select b.rate_manually as n) q) as manual_t,
          (select case when n = trunc(n) then translate(to_char(n, 'FM999,999,999,990'), ',', E'\u00A0')
                       else translate(to_char(n, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end
             from (select b.pay as n) q) as pay_t,
          (select case when n = trunc(n) then translate(to_char(n, 'FM999,999,999,990'), ',', E'\u00A0')
                       else translate(to_char(n, 'FM999,999,999,990.00'), ',.', E'\u00A0,') end
             from (select b.high_extra as n) q) as high_t,
          (select replace(rtrim(rtrim(to_char(n, 'FM999999990.00'), '0'), '.'), '.', ',')
             from (select b.hrs as n) q) as hrs_t,
          (select replace(rtrim(rtrim(to_char(n, 'FM999999990.00'), '0'), '.'), '.', ',')
             from (select b.course_mult as n) q) as mult_t,
          (select replace(rtrim(rtrim(to_char(n, 'FM999999990.00'), '0'), '.'), '.', ',')
             from (select b.tax as n) q) as tax_t
      ) x
  ),
  l as (
    select f.*,
           case f.branch
             when 'producer' then array['Режиссёр — оплачивается отдельно, не почасово']
             when 'b2b' then array['B2B — подробности у аккаунта']
             when 'manual' then array['Ставка на этом занятии поставлена вручную: ' || f.manual_t || E'\u00A0₽/ч × ' || f.hrs_t || ' ч']
             when 'special' then array[
               'Особая ставка на продукте'
                 || coalesce(': ' || nullif(f.special_reason, ''), '')
                 || ' — ' || f.net_t || E'\u00A0₽/ч на руки',
               case when f.tax > 0
                    then '+ налог ' || f.tax_t || ' % → ' || f.b2c_rate_t || E'\u00A0₽/ч × ' || f.hrs_t || ' ч = ' || f.pay_t || E'\u00A0₽'
                    else 'без налога: ' || f.b2c_rate_t || E'\u00A0₽/ч × ' || f.hrs_t || ' ч = ' || f.pay_t || E'\u00A0₽' end]
             when 'b2c_rules' then array[
               case when f.excl_n > 0
                    then f.excl_names || case when f.excl_n > 1 then ' в число мастеров не входят' else ' в число мастеров не входит' end
                         || ' — считаем как ' || f.word end,
               'категория '
                 || case when f.info->>'source' like 'категория 4 (не назначена)%' then '4 (не назначена)'
                         else (f.info->>'category') end
                 || case when f.step > 0 then ': ' || f.base_t || ' → ' || f.word || ' −' || f.step_t || ' = ' || f.after_step_t
                         else ', ' || f.word || ': ' || f.base_t end
                 || case when f.course_mult <> 1 then ' → курс × ' || f.mult_t || ' = ' || f.after_course_t else '' end
                 || case when f.high_extra > 0
                         then ' → повышенная +' || f.high_t || ' (' || coalesce(trunc(f.thr)::text, '25') || '+ платных) = ' || f.final_t
                         else '' end
                 || E'\u00A0₽/ч',
               case when f.tax > 0
                    then '+ налог ' || f.tax_t || ' % → ' || f.b2c_rate_t || E'\u00A0₽/ч × ' || f.hrs_t || ' ч = ' || f.pay_t || E'\u00A0₽'
                    else 'без налога: ' || f.b2c_rate_t || E'\u00A0₽/ч × ' || f.hrs_t || ' ч = ' || f.pay_t || E'\u00A0₽' end,
               -- занятие сегодня, платные ещё не зафиксированы (заполняются ночью); на курс повышенная не действует
               case when f.d = (now() at time zone 'Europe/Moscow')::date and f.paid is null and f.course_mult = 1
                    then 'повышенная определится ночью' end]
             else array[
               case when coalesce(f.pay, 0) = 0 and f.hrs > 0
                    then coalesce(f.ct_name, 'Занятие') || E' — ставки в справочнике на эту дату нет, поэтому 0\u00A0₽'
                    else coalesce(f.ct_name, 'Занятие') || ' — твоя ставка из справочника'
                         || coalesce(', ' || f.word, '') || ': '
                         || coalesce(f.rate_t, '0') || E'\u00A0₽/ч × ' || f.hrs_t || ' ч' end]
           end
           -- смена открыта: приход отмечен, ухода нет (сегодня - идёт; раньше - уход забыли отметить)
           || case when f.branch not in ('producer', 'b2b') and f.dt is not null and f.dt_end is null and f.hours_manually is null
                   then array[case when f.d = (now() at time zone 'Europe/Moscow')::date
                                   then 'идёт — сумма появится после отметки ухода'
                                   else 'уход не отмечен — сумма появится после отметки ухода' end]
                   else array[]::text[] end
           as arr
    from f
  )
  select jsonb_build_object(
    'sum', l.pay,
    'hours', l.hrs,
    'rate', l.rate,
    'branch', l.branch,
    'lines', to_jsonb(array_remove(l.arr, null)),
    'masters', case when l.branch in ('producer', 'b2b') then null else l.m_n end,
    -- категория мастера не назначена (ставка по категории 4): бот такую смену суммой не показывает (решение 29.10.2026)
    'unassigned', l.branch = 'b2c_rules' and coalesce(l.info->>'source', '') like 'категория 4 (не назначена)%'
  )
  from l
$$;
