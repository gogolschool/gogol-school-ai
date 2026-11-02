-- Бэкап 2026-11-02 перед экраном «Прошлый месяц» бота «ГС Гонорар» (Task 8).
-- public.user_functions 29 и 30 (ddl байт в байт; bot_lessons 28 и вью не менялись). Откат: update ddl текстом ниже (signature не менялась); новые функции и вью при откате не мешают.

-- ===== user_functions id 29: bot_month (text,text) priority 70 md5(ddl) c6e9d58c9f0f71443320e9093137fd5d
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

-- ===== user_functions id 30: bot_lesson (text,integer,text) priority 80 md5(ddl) 9d7e5c74d4631333675b980743ee74e0
drop function if exists public.bot_lesson(text, integer);
create or replace function public.bot_lesson(_tg text, _lesson integer, _as text default null)
returns jsonb
language sql
stable
as $$
  -- Экран «Как посчитано» бота «ГС Гонорар»: разбор одного занятия готовым Telegram-текстом (HTML). Только чтение.
  -- Занятие должно быть в bot_lessons мастера за текущий месяц (МСК), иначе {"found": false, "text": "Это занятие не из твоих"}.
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
  ls as materialized (
    select x.v
    from m, jsonb_array_elements(public.bot_lessons(m.id, m.today)) as x(v)
    where m.id is not null and _lesson is not null and (x.v->>'lesson_id')::int = _lesson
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

-- ===== Перед fix round 1 (Task 8): user_functions id 35: bot_month_core (integer,date,boolean) priority 65 md5(ddl) 0ba71a6179e0774e1bf22d881ae45e1c
-- Откат: update ddl и signature (signature была (integer,date,boolean)); версию с четвёртым аргументом убрать drop function public.bot_month_core(integer, date, boolean, date).
create or replace function public.bot_month_core(_master integer, _month date, _closed boolean)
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
  -- Прошлый месяц (решение 02.11.2026, ТЗ «Экран 5»): без налога и блока «Есть что проверить» (badge = 0). К занятиям добавляются
  -- доп. занятия staffs.masters_additional_lessons месяца (без «Иначе» и нулевых аннулированных) - строкой списка и в итоге, без кнопки.
  -- Строка выплаты по строкам masters_salary_records месяца без «Иначе» и нулевых, оплачена = payment_date задан и не в будущем:
  -- P = оплачено, U = не оплачено, D = даты оплат, diff = N - P.
  --   P = 0 - «Начислено N ₽, выплата до 10.ММ»;
  --   U <> 0, либо diff > 0 и есть занятие в день последней оплаты или позже - «Выплачено P ₽, остальное — до 10.ММ»;
  --   иначе - «Выплачено D: P ₽ ✅».
  -- Фраза о разнице - только после полной выплаты и только если разницу объясняет правка отметки: diff не меньше 1 ₽, не больше
  -- самого дорогого занятия месяца и не больше 10 % выплаченного, среди строк нет ручных (is_manual: они не из отметок), нет unpriced
  -- и незакрытых смен.
  -- Иначе показываем выплаченное без фразы: неверная разница хуже, чем никакой.
  with m as (
    select _master as id, _month as today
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
             (sr.payment_date is not null and sr.payment_date <= (now() at time zone 'Europe/Moscow')::date) as is_paid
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
    select m.id, m.today, tot.*, rates.t as rates_t, pay.*,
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
           x.n_t, x.m_t, x.h_t, x.tax_t, x.paid_t, x.diff_t, x.accr_t, x.dates_t, y.diff, y.later,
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
                    || case when t.n_sum = 0 and t.unpaid_sum = 0 then '' else ', выплата до 10.' || t.next_mm end
                  when t.unpaid_sum <> 0 or (t.diff >= 1 and t.later) then
                    'Выплачено ' || t.paid_t || E'\u00A0₽, остальное — до 10.' || t.next_mm
                  else 'Выплачено ' || t.dates_t || ': ' || t.paid_t || E'\u00A0₽ ✅'
                end
             || case when t.any_unpriced then E'\nБез занятий, оплату за которые ещё не посчитали — они ниже.' else '' end as head,
           -- блоки после списка занятий, каждый начинается с пустой строки
           coalesce(E'\n\n' || nullif(concat_ws(E'\n',
               case when t.rates_t is not null then '✎ ставка поставлена вручную — ' || t.rates_t || E'\u00A0₽/ч' end,
               case when t.any_special then '✎ особая ставка на продукте — не по общим правилам' end), ''), '')
             || case
                  when _closed then
                    case
                      when t.paid_sum > 0 and t.unpaid_sum = 0 and not t.pay_manual and not coalesce(t.any_unpriced, false)
                           and not t.any_open and abs(t.diff) >= 1 and abs(t.diff) <= t.max_pay and abs(t.diff) <= 0.1 * t.paid_sum then
                        case when t.diff < 0
                             then E'\n\nПо занятиям сейчас ' || t.n_t || E'\u00A0₽ — после выплаты отметку поправили. '
                                  || 'Разница остаётся за тобой, возвращать ничего не нужно.'
                             when not t.later
                             then E'\n\nПосле выплаты отметку поправили — доплатим ' || t.diff_t || E'\u00A0₽ в следующую выплату.'
                             else '' end
                      else '' end
                  else
                    coalesce(E'\n\n⚠️ Есть что проверить\n' || t.checks
                             || case when t.any_short then E'\nЕсли что-то не так — нажми «Нужна помощь».' else '' end, '')
                    || E'\n\nВыплата за ' || lower(t.month_name) || ' — до 10.' || t.next_mm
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
    (select jsonb_build_object('found', true, 'text', txt.text, 'badge', case when _closed then 0 else txt.badge end, 'buttons', txt.buttons) from txt),
    jsonb_build_object('found', false))
$$;
