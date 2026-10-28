-- ГС Гонорар: кто это по Telegram ID. Бот ничего не пишет в Озму, только select.
-- Пропуск = base.people.telegram_id у не удалённой карточки с role = 'Мастер'. Ник и телефон доступа не дают.
-- В сырых SQL-функциях Озмы наследуемые поля base.people лежат в base.contacts с префиксом people__.
-- Хранится в public.user_functions (имена: bot_master_id, bot_whoami).

create or replace function public.bot_master_id(_tg text)
returns integer
language sql
stable
as $$
  -- id карточки мастера по Telegram ID или null. Несколько карточек: с последней отметкой в
  -- crm.visits_for_lessons, затем меньший id.
  select c.id
  from base.contacts c
  where nullif(trim(_tg), '') is not null
    and c.telegram_id = trim(_tg)
    and not c.is_deleted
    and c.people__role = 'Мастер'
  order by
    (select max(vfl."datetime") from crm.visits_for_lessons vfl where vfl.contact = c.id) desc nulls last,
    c.id
  limit 1
$$;

create or replace function public.bot_whoami(_tg text)
returns jsonb
language sql
stable
as $$
  select jsonb_build_object(
    'found', m.id is not null,
    'master_id', m.id,
    'first_name', c.people__first_name
  )
  from (select public.bot_master_id(_tg) as id) m
    left join base.contacts c on c.id = m.id
$$;
