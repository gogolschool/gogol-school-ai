-- Бэкап 2026-10-28 (снят 2026-10-29) перед режимом «смотреть как мастер» (Task 5 ГС Гонорар).
-- public.user_functions 29-31 (ddl байт в байт) и public.user_views 2099-2101 (query байт в байт).

-- ===== user_functions id 29: bot_month signature (text) priority 70 enabled True md5(ddl) 7f69d0a4ec097b704e899f1da0db44bd
create or replace function public.bot_month(_tg text)
returns jsonb
language sql
stable
as $$
  -- Экран «Текущий месяц» бота «ГС Гонорар»: готовый Telegram-текст (HTML), бейдж и кнопки занятий. Только чтение.
  -- Месяц = календарный месяц now() по МСК; занятия - из bot_lessons. Итог N = сумма calc_visit_payout отметок,
  -- налог T = master_tax_on(мастер, сегодня), на руки M = round(N x (1 - T/100)).
  -- Не влезает в 4096 - строки без состава, затем первые занятия и «…и ещё N занятий — выбери в кнопках».
  with m as (
    select public.bot_master_id(_tg) as id, (now() at time zone 'Europe/Moscow')::date as today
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
                    else (case when l.pay = trunc(l.pay) then translate(to_char(l.pay, 'FM999,999,999,990'), ',', ' ')
                               else translate(to_char(l.pay, 'FM999,999,999,990.00'), ',.', ' ,') end) || ' ₽' end
            || case when l.hp then ' · повышенная определится ночью' else '' end as tail
      ) z
  ),
  tot as (
    select count(*)::int as k,
           coalesce(sum(lf.pay), 0) as n_sum,
           coalesce(sum(lf.hrs), 0) as h_sum,
           count(*) filter (where lf.chk is not null)::int as badge,
           bool_or(lf.chk is not null and not lf.open_stale) as any_short,
           string_agg(lf.chk, E'\n' order by lf.n) as checks,
           string_agg(lf.line_full, E'\n' order by lf.n) as lines_full,
           string_agg(lf.line_short, E'\n' order by lf.n) as lines_short,
           bool_or(lf.manual and jsonb_array_length(lf.manual_rates) = 0) as any_special,
           coalesce(jsonb_agg(jsonb_build_object('label', to_char(lf.d, 'DD.MM') || ' ' || lf.product,
                                                 'lesson_id', lf.lesson_id) order by lf.n), '[]'::jsonb) as buttons
    from lf
  ),
  rates as (
    select string_agg(case when r = trunc(r) then translate(to_char(r, 'FM999,999,999,990'), ',', ' ')
                           else translate(to_char(r, 'FM999,999,999,990.00'), ',.', ' ,') end, ' / ' order by r) as t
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
          (select case when n = trunc(n) then translate(to_char(n, 'FM999,999,999,990'), ',', ' ')
                       else translate(to_char(n, 'FM999,999,999,990.00'), ',.', ' ,') end
             from (select round(p.n_sum, 2) as n) q) as n_t,
          translate(to_char(round(p.n_sum * (1 - p.tax / 100)), 'FM999,999,999,990'), ',', ' ') as m_t,
          replace(rtrim(rtrim(to_char(round(p.h_sum, 2), 'FM999999990.00'), '0'), '.'), '.', ',') as h_t,
          replace(rtrim(rtrim(to_char(p.tax, 'FM999999990.00'), '0'), '.'), '.', ',') as tax_t
      ) x
  ),
  parts as (
    select t.*,
           t.title || E'\n'
             || case when t.tax > 0
                     then 'Начислено ' || t.n_t || ' ₽ с налогом ' || t.tax_t || E' %\nна руки ≈ ' || t.m_t || ' ₽'
                     else 'Начислено ' || t.n_t || E' ₽, налога нет\nна руки ' || t.n_t || ' ₽' end
             || ' · ' || t.k || ' ' || t.k_word || ' · ' || t.h_t || ' ч' as head,
           -- блоки после списка занятий, каждый начинается с пустой строки
           coalesce(E'\n\n' || nullif(concat_ws(E'\n',
               case when t.rates_t is not null then '✎ ставка поставлена вручную — ' || t.rates_t || ' ₽/ч' end,
               case when t.any_special then '✎ особая ставка на продукте — не по общим правилам' end), ''), '')
             || coalesce(E'\n\n⚠️ Есть что проверить\n' || t.checks
                         || case when t.any_short then E'\nТак и было?' else '' end, '')
             || E'\n\nВыплата за ' || lower(t.month_name) || ' — до 15.' || t.next_mm as rest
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
$$;

-- ===== user_functions id 30: bot_lesson signature (text,integer) priority 80 enabled True md5(ddl) ad812b6b51c87722de5f35789c6c171d
create or replace function public.bot_lesson(_tg text, _lesson integer)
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
  with m as (
    select public.bot_master_id(_tg) as id, (now() at time zone 'Europe/Moscow')::date as today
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
           (ls.v->>'high_pending')::boolean as hp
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
    select pt.n, pt.branch,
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
           array_to_string(array(
             select case when pt.is_open
                         then regexp_replace(regexp_replace(t.l, ' × [0-9,]+ ч( = [0-9 ,]+ ₽)?$', ''), ': 0 ₽/ч$', '')
                         else t.l end
             from jsonb_array_elements_text(pt.e->'lines') with ordinality as t(l, k)
             where t.l <> 'повышенная определится ночью'
             order by t.k
           ), E'\n') as body_raw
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
           bool_or(pb.branch = 'b2c_rules') as any_rules,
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
             || ' — '
             || case when hdr.open_stale then 'уход не отмечен, сумма после отметки ухода'
                     when hdr.is_open then 'идёт, сумма после отметки ухода'
                     else (select case when n = trunc(n) then translate(to_char(n, 'FM999,999,999,990'), ',', ' ')
                                       else translate(to_char(n, 'FM999,999,999,990.00'), ',.', ' ,') end
                             from (select round(hdr.pay, 2) as n) q) || ' ₽' end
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
$$;

-- ===== user_functions id 31: bot_terms signature (text) priority 80 enabled True md5(ddl) 6ac5dfa330a8f1c939040089a76e2e36
create or replace function public.bot_terms(_tg text)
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
  with m as (
    select public.bot_master_id(_tg) as id, (now() at time zone 'Europe/Moscow')::date as today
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
           (select case when x = trunc(x) then translate(to_char(x, 'FM999,999,999,990'), ',', ' ')
                        else translate(to_char(x, 'FM999,999,999,990.00'), ',.', ' ,') end || ' ₽'
              from (select round(g.lab, 2) as x) q) as lab_t,
           (select case when x = trunc(x) then translate(to_char(x, 'FM999,999,999,990'), ',', ' ')
                        else translate(to_char(x, 'FM999,999,999,990.00'), ',.', ' ,') end || ' ₽'
              from (select round(g.lab_high, 2) as x) q) as lab_high_t,
           (select case when x = trunc(x) then translate(to_char(x, 'FM999,999,999,990'), ',', ' ')
                        else translate(to_char(x, 'FM999,999,999,990.00'), ',.', ' ,') end || ' ₽'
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
      and ct.name not in ('Лаборатория', 'Интенсив', 'Интенсив YNG', 'Интенсив СПБ', 'Курс', 'B2B')
    order by r.type, coalesce(r.start_date, date '2000-01-01') desc, r.id desc
  ),
  crl as (
    select string_agg(
             replace(replace(replace(cr.ct_name, '&', '&amp;'), '<', '&lt;'), '>', '&gt;') || ' — '
             -- одно число - только если все четыре состава равны; иначе по составам (нулевой состав calc оплатит 0, его не показываем)
             || case when cr.r1 = cr.r2 and cr.r2 = cr.r3 and cr.r3 = cr.r4
                     then (select f from (select case when x = trunc(x) then translate(to_char(x, 'FM999,999,999,990'), ',', ' ')
                                                      else translate(to_char(x, 'FM999,999,999,990.00'), ',.', ' ,') end as f
                                            from (select max(y) as x from unnest(array[cr.r1, cr.r2, cr.r3, cr.r4]) y where y > 0) q) q2)
                     else array_to_string(array(
                            select z.word || ' ' || case when z.x = trunc(z.x) then translate(to_char(z.x, 'FM999,999,999,990'), ',', ' ')
                                                         else translate(to_char(z.x, 'FM999,999,999,990.00'), ',.', ' ,') end
                            from (values (1, 'один', cr.r1), (2, 'вдвоём', cr.r2), (3, 'втроём', cr.r3), (4, 'вчетвером', cr.r4)) as z(n, word, x)
                            where z.x > 0 order by z.n), ' · ')
                end || ' ₽/ч',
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
                          || (select case when x = trunc(x) then translate(to_char(x, 'FM999,999,999,990'), ',', ' ')
                                          else translate(to_char(x, 'FM999,999,999,990.00'), ',.', ' ,') end
                                from (select round(cur.special_rate_net, 2) as x) q)
                          || ' ₽/ч на руки'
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
           greatest((select cat.start_date from cat), (select amt.start_date from amt), (select rules.start_date from rules)) as since,
           replace(rtrim(rtrim(to_char(who.tax, 'FM999999990.00'), '0'), '.'), '.', ',') as tax_t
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
             || 'Категория ' || p.category || case when p.no_cat then ' (пока не назначена)' else '' end
             || ' · '
             || case when p.we = 'ИП' then 'ИП, '
                     when p.we in ('Cамозанятый', 'Самозанятый') then 'самозанятый, '
                     else '' end
             || case when p.tax > 0 then 'налог ' || p.tax_t || ' % — школа начисляет его сверху'
                     else 'налога нет' end
             || E'\n' || 'Ниже суммы на руки за одно занятие' as head,
           concat_ws(E'\n\n',
             case when grid.lab_table is not null
                  then 'ЛАБА И ИНТЕНСИВ · 4 часа' || E'\n' || grid.lab_table end,
             case when grid.course_line is not null
                  then 'КУРС · 3 часа · повышенной нет' || E'\n' || grid.course_line end,
             case when grid.lab_table is not null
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
    select case when length(t.head || E'\n\n' || t.body) <= 4096 then t.head || E'\n\n' || t.body
                else substr(t.head || E'\n\n' || t.body, 1,
                            4090 - strpos(reverse(substr(t.head || E'\n\n' || t.body, 1, 4090)), E'\n')) || E'\n…'
           end as text
    from t
  )
  select coalesce(
    (select jsonb_build_object('found', true, 'text', txt.text) from txt),
    jsonb_build_object('found', false))
$$;

-- ===== user_views id 2099: bot.month md5(query) 272f4b86446c83ad4504229f37d7f7d9
-- { $tg string }: SELECT bot_month($tg) AS data FROM (VALUES (1)) AS t(x)

-- ===== user_views id 2100: bot.lesson md5(query) 8d1494011fd9799b0a24e1e00558210e
-- { $tg string, $lesson int }: SELECT bot_lesson($tg, $lesson) AS data FROM (VALUES (1)) AS t(x)

-- ===== user_views id 2101: bot.terms md5(query) 63404f7ef618cc3e8aec3a1573c6ee27
-- { $tg string }: SELECT bot_terms($tg) AS data FROM (VALUES (1)) AS t(x)
