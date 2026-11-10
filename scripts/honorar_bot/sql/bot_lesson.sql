-- ddl bot_lesson начинается с drop старой версии (text, integer): при смене signature Озма старую не удаляет, а с двумя
-- версиями старый вызов неоднозначен (42725 not unique). Повторный запуск ddl безвреден.
-- _as - режим «смотреть как мастер» (см. bot_viewer.sql): мастер = bot_effective_tg(_tg, _as); при просмотре
-- за другого в ответ добавляется viewing_as = «Фамилия Имя» мастера, текст тот же, что видит он.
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
  -- Повышенной нет, а раньше была (отзыв 10.11.2026). Берём снимки paid_requests_on_day занятий продукта, а не пересчёт:
  -- отмена без запроса на возврат вычёркивает заявку задним числом из всех дней. hi - последнее занятие до этого с платными
  -- >= порога; d - первое занятие после hi, где стало меньше; names - заявки с датой запроса на возврат / отмены
  -- (actions_for_contacts.cancel_request_date или refund_requests.cancel_request_date) в [hi, d]: снимок дня hi
  -- мог быть посчитан до отмены в тот же день.
  drp as (
    select lo.d,
           (select string_agg(distinct concat_ws(' ', nullif(trim(c.people__first_name), ''), nullif(trim(c.people__last_name), '')), ', ')
              from crm.actions_for_contacts r
                join base.contacts c on c.id = r.contact
              where r.action = les.product_id
                and exists (select 1 from (
                              select r.cancel_request_date as cd
                              union all
                              select (rr.cancel_request_date at time zone 'Europe/Moscow')::date
                              from crm.refund_requests rr where rr.request = r.id) z
                            where z.cd >= hi.d and z.cd <= lo.d)) as names
    from les,
      lateral (
        select max((l2.action_datetime at time zone 'Europe/Moscow')::date) as d
        from crm.actions l2
        where l2.parent_action = les.product_id and not l2.is_deleted
          and l2.action_datetime < les.action_datetime
          and l2.paid_requests_on_day >= les.thr
      ) hi,
      lateral (
        select min((l3.action_datetime at time zone 'Europe/Moscow')::date) as d
        from crm.actions l3
        where l3.parent_action = les.product_id and not l3.is_deleted
          and (l3.action_datetime at time zone 'Europe/Moscow')::date > hi.d
          and l3.action_datetime <= les.action_datetime
          and l3.paid_requests_on_day < les.thr
      ) lo
    where les.paid is not null and les.thr is not null and les.paid < les.thr and hi.d is not null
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
                      then 'Повышенной нет: на ' || hdr.product_html || ' меньше ' || les.thr || ' платных'
                           || coalesce(' с занятия ' || to_char(drp.d, 'DD.MM')
                                       || coalesce(' — возврат: ' || replace(replace(replace(drp.names, '&', '&amp;'), '<', '&lt;'), '>', '&gt;'), ''), '')
                           || '.' end end,
             case when parts.any_manual then 'Вопрос по ручной ставке — кнопка «Нужна помощь».' end) as tail
    from hdr, parts, les
      left join drp on true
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
