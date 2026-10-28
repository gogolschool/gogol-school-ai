-- Бэкап 2026-10-29 перед финальными правками формулировок бота «ГС Гонорар» (high-rate без числа платных, строка про неоценённые занятия, фраза вместо «Так и было?»).
-- public.user_functions 27 и 29 (ddl байт в байт). Откат: update ddl текстом ниже (signature не менялась).

-- ===== user_functions id 27: visit_rate_explain (integer) md5(ddl) b1ae2f75d08c12efedd50910bfaeeb5f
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
                         then ' → повышенная +' || f.high_t || ' (' || coalesce(f.paid::text, '?') || ' платных) = ' || f.final_t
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

-- ===== user_functions id 29: bot_month (text,text) md5(ddl) 6d4b4e4ee076fa4023a2bad31b83dba5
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
             || ' · ' || t.k || ' ' || t.k_word || ' · ' || t.h_t || ' ч' as head,
           -- блоки после списка занятий, каждый начинается с пустой строки
           coalesce(E'\n\n' || nullif(concat_ws(E'\n',
               case when t.rates_t is not null then '✎ ставка поставлена вручную — ' || t.rates_t || E'\u00A0₽/ч' end,
               case when t.any_special then '✎ особая ставка на продукте — не по общим правилам' end), ''), '')
             || coalesce(E'\n\n⚠️ Есть что проверить\n' || t.checks
                         || case when t.any_short then E'\nТак и было?' else '' end, '')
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
