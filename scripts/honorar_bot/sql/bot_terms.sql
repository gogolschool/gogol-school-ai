-- ddl bot_terms начинается с drop старой версии (text): при смене signature Озма старую не удаляет, а с двумя
-- версиями старый вызов неоднозначен (42725 not unique). Повторный запуск ddl безвреден.
-- _as - режим «смотреть как мастер» (см. bot_viewer.sql): мастер = bot_effective_tg(_tg, _as); при просмотре
-- за другого в ответ добавляется viewing_as = «Фамилия Имя» мастера, текст тот же, что видит он.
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
  -- (так её берёт calc_visit_payout: ставка x часы, налог сверху не добавляется). B2B - отдельной строкой: обычно 7 500 на руки за час проведения.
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
           -- курс - такой же таблицей, одна колонка (повышенной нет; отзыв 10.11.2026)
           '<pre>' || rpad('', 7) || lpad('за занятие', 12) || E'\n'
             || string_agg(rpad(gf.word, 7) || lpad(gf.course_t, 12), E'\n' order by gf.n)
             || '</pre>' as course_line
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
             case when crl.t is not null
                  then 'ДРУГИЕ ЗАНЯТИЯ · за час, с налогом (к выплате)' || E'\n' || crl.t end,
             -- B2B (отзыв 10.11.2026): самая частая ставка проведения - 7 500 на руки (hrm.b2b_conduct_rates, Middle);
             -- точная по каждому занятию - в «как посчитано» (visit_rate_explain).
             case when b2b.has
                  then 'B2B · проведение обычно 7' || E'\u00A0' || '500' || E'\u00A0₽/ч на руки, если с аккаунтом проекта '
                       || 'не договорились иначе. Точная ставка — в разборе занятия.' end,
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
    -- cards - ключ набора карточек ставок (docs/master_rates_2026_cards/po_masteram, картинки в GetMyBot - scripts/honorar_bot/cards_media.json);
    -- GetMyBot по нему выбирает реакцию «Ставки: карточки …» и шлёт картинки перед текстом. Нет ключа - только текст (11.11.2026).
    || coalesce((select jsonb_build_object('cards', k.key)
                 from m join (values (12, 'belykh'), (11362, 'vavilina'), (17603, 'kazansky'), (20, 'karaban'),
                                     (11058, 'lashkevich'), (24, 'lyubimov'), (2403, 'mikhkhalev'), (25, 'narutto'),
                                     (27, 'petrov'), (10761, 'povtar'), (14927, 'pushkin'), (28, 'romashko'),
                                     (29, 'startsev'), (31, 'timoshenko'), (8302, 'shadrin'), (6860, 'shuiskaya'),
                                     (33, 'shuisky')) as k(id, key) on k.id = m.id), '{}'::jsonb)
$$;
