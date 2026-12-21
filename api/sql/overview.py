"""Обзор: карточки учреждений с агрегатами за период.

Счётчики публикаций берутся из analytics.publication_latest — витрины, которую
коллектор обновляет при записи. Прежняя реализация вызывала
analytics.publication_snapshot_slice(publication_id, month) через LATERAL на
каждую публикацию периода; функция объявлена SECURITY DEFINER с заданным
search_path, планировщик не может её заинлайнить, и на 18 957 публикациях это
49 385 719 буферов. Чтение витрины — 28 782 строки.

Представление analytics.usable_publication_snapshot здесь неприменимо: его
коррелированный NOT EXISTS по successor не отсекает партиции.
"""
from __future__ import annotations

# Компактная сводка для бота. Правая граница — момент расчёта витрины,
# а не более свежая ревизия API. Витрина меняется одной транзакцией.
# Один вуз может иметь несколько каналов Telegram. Остальные площадки
# уже сведены по вузу и не должны умножаться на число его аккаунтов.
ACTIVITY = """
WITH metrics AS MATERIALIZED (
    SELECT * FROM analytics.overview_card_metrics
     WHERE period = %(period)s AND scope_platform <> 'all'
), bounds AS (
    SELECT max(computed_as_of) AS finish,
           max(computed_as_of) - make_interval(days => %(days)s) AS start_at
      FROM metrics
), growth AS (
    SELECT CASE WHEN m.scope_platform = 'telegram' THEN a.institution_id
                ELSE m.entity_id END AS institution_id,
           m.scope_platform AS platform,
           sum(m.total_views)::bigint AS views, sum(m.total_reactions)::bigint AS reactions,
           sum(m.previous_total_views)::bigint AS previous_views,
           sum(m.previous_total_reactions)::bigint AS previous_reactions
      FROM metrics m
      LEFT JOIN catalog.visible_platform_account a
        ON m.scope_platform = 'telegram' AND a.id = m.entity_id AND a.platform = 'telegram'
     GROUP BY 1, 2
), fresh AS (
    SELECT a.institution_id, a.platform::text AS platform, count(*)::integer AS posts
      FROM bounds b
      JOIN ingest.visible_publication p ON p.published_at > b.start_at AND p.published_at <= b.finish
       AND p.created_at <= b.finish
      JOIN catalog.visible_platform_account a ON a.id = p.primary_account_id AND a.enabled
     GROUP BY 1, 2
), platforms AS (
    SELECT * FROM growth FULL JOIN fresh USING (institution_id, platform)
)
SELECT i.id, alias.legacy_id, i.canonical_name, i.short_name, b.finish,
       p.platform, coalesce(p.posts, 0) AS posts, p.views, p.reactions,
       p.previous_views, p.previous_reactions
  FROM catalog.visible_institution i
  JOIN catalog.legacy_entity_alias alias ON alias.target_uuid = i.id AND alias.entity_type = 'institutions'
 CROSS JOIN bounds b
  LEFT JOIN platforms p ON p.institution_id = i.id
 ORDER BY i.id, p.platform
"""

# Оценка для штриховки не влияет на сумму и место. В анализе хранится
# вычет за всю жизнь поста. Для окна берём только ту часть, которая не
# могла прийтись на просмотры до начала или после конца окна. Две границы
# читаются только у постов с вычетом, по ключу поста и месяцу публикации.
ACTIVITY_WAVES = """
WITH bounds AS (
    SELECT %(finish)s::timestamptz AS finish,
           %(finish)s::timestamptz - make_interval(days => %(days)s) AS start_at
), discounted AS MATERIALIZED (
    SELECT s.publication_id, s.published_at, l.institution_id, l.platform::text AS platform,
           l.views_count, l.observed_at,
           CASE WHEN coalesce(r.effective_level, s.level, 0) >= 2
                THEN s.discounted_views_full ELSE s.discounted_views END AS amount
      FROM bounds b
      JOIN analytics.post_anomaly_state s ON s.discounted_views_full IS NOT NULL
       AND s.published_at <= b.finish
      JOIN analytics.publication_latest l ON l.publication_id = s.publication_id
       AND l.observed_at > b.start_at AND NOT l.synthetic AND l.quality <> 'invalid'
       AND l.views_count IS NOT NULL AND l.views_quality NOT IN ('invalid','suspected_reset')
      LEFT JOIN analytics.post_anomaly_context_recheck r ON r.publication_id = s.publication_id
       AND r.source_analyzed_at = s.analyzed_at AND r.source_level = s.level
       AND s.review_status = 'unreviewed'
), points AS (
    SELECT d.publication_id, at_open, snapshot.views_count
      FROM discounted d CROSS JOIN bounds b
     CROSS JOIN LATERAL (VALUES (true, b.start_at), (false, b.finish)) edge(at_open, moment)
     CROSS JOIN LATERAL (
         (SELECT s.observed_at, s.id, s.views_count,
                 s.views_quality NOT IN ('invalid','suspected_reset') AS usable
            FROM ingest.publication_metric_snapshot s
           WHERE s.publication_id = d.publication_id
             AND s.published_month = date_trunc('month', d.published_at AT TIME ZONE 'UTC')::date
             AND s.observed_at <= edge.moment AND NOT s.synthetic AND s.quality <> 'invalid'
           ORDER BY s.observed_at DESC, s.id DESC LIMIT 1)
         UNION ALL
         -- Как packed_last_valid_at (0070), но без распаковки остальных
         -- счётчиков, словарей и реакций. Коды 5 и 6 — сброс и ошибка (0059).
         SELECT h.observed_at[p.i], h.snapshot_id[p.i], h.views_count[p.i],
                ((h.codes[p.i] >> 3) & 7) NOT IN (5, 6)
           FROM ingest.publication_metric_history h
          CROSS JOIN LATERAL (
              SELECT max(u.ord)::integer AS i
                FROM unnest(h.observed_at, h.codes) WITH ORDINALITY AS u(t, code, ord)
               WHERE u.t <= edge.moment AND (u.code >> 16) & 1 = 0 AND u.code & 7 <> 6
          ) p
          WHERE h.publication_id = d.publication_id AND h.first_observed_at <= edge.moment
            AND p.i IS NOT NULL
         ORDER BY observed_at DESC, id DESC LIMIT 1
     ) snapshot
     WHERE d.amount > 0 AND snapshot.usable
       AND ((at_open AND d.published_at <= b.start_at) OR (NOT at_open AND d.observed_at > b.finish))
), counters AS (
    SELECT publication_id, max(views_count) FILTER (WHERE at_open) AS opening,
           max(views_count) FILTER (WHERE NOT at_open) AS closing
      FROM points GROUP BY 1
)
SELECT d.institution_id, d.platform,
       sum(greatest(0, least(d.amount, d.views_count)
           - CASE WHEN d.published_at > b.start_at THEN 0 ELSE c.opening END
           - CASE WHEN d.observed_at <= b.finish THEN 0
                  WHEN c.closing IS NOT NULL THEN greatest(0, d.views_count - c.closing) END
       ))::bigint AS waves
  FROM discounted d CROSS JOIN bounds b
  LEFT JOIN counters c USING (publication_id)
 WHERE d.amount > 0
 GROUP BY 1, 2
"""

OVERVIEW = """
WITH params AS (
    SELECT CAST(%(as_of)s AS timestamptz) AS as_of,
           CASE %(period)s WHEN '3h' THEN interval '3 hours'
                           WHEN '1d' THEN interval '1 day'
                           WHEN '7d' THEN interval '7 days'
                           ELSE interval '30 days' END AS duration
), account_fact AS (
    SELECT account.id, account.institution_id, account.platform,
           account.canonical_external_id, account.current_username, account.current_title,
           account.current_url, account.access_mode, account.enabled,
           channel_alias.legacy_id AS channel_legacy_id,
           channel_alias.legacy_route AS channel_legacy_route,
           platform_alias.legacy_id AS platform_legacy_id,
           platform_alias.legacy_route AS platform_legacy_route,
           metric.subscriber_count, metric.subscriber_display,
           metric.observed_at AS subscriber_observed_at,
           result.started_at AS latest_poll_started_at,
           result.completed_at AS latest_poll_completed_at,
           result.status AS latest_poll_status,
           CASE WHEN result.status IN ('failed','partial')
                THEN coalesce(result.sanitized_error_code,'collection_failed')
                ELSE result.sanitized_error_code END AS latest_error_code,
           greatest(result.completed_at, result.started_at, metric.observed_at) AS last_checked_at
      FROM catalog.visible_platform_account account
     CROSS JOIN params
      -- Пара «тип сущности и цель» уникальна по индексу, поэтому выбирать из
      -- одной строки «первую по legacy_id» было нечего: сортировка и предел
      -- заставляли планировщик обходить псевдонимы отдельным поиском на
      -- каждый аккаунт. Обычное соединение даёт тот же результат одним
      -- проходом по небольшой таблице.
      LEFT JOIN catalog.legacy_entity_alias channel_alias
        ON channel_alias.target_uuid=account.id AND channel_alias.entity_type='channels'
      LEFT JOIN catalog.legacy_entity_alias platform_alias
        ON platform_alias.target_uuid=account.id AND platform_alias.entity_type='platform_accounts'
      LEFT JOIN LATERAL (
          SELECT snapshot.subscriber_count, snapshot.subscriber_display, snapshot.observed_at
            FROM ingest.account_metric_snapshot_active snapshot
           WHERE snapshot.platform_account_id=account.id
             AND snapshot.observed_at<=params.as_of AND snapshot.collected_at<=params.as_of
             AND snapshot.quality<>'invalid'
           ORDER BY snapshot.observed_at DESC, snapshot.id DESC LIMIT 1) metric ON true
      LEFT JOIN LATERAL (
          SELECT observation.started_at,
                 CASE WHEN observation.completed_at<=params.as_of THEN observation.completed_at END AS completed_at,
                 CASE WHEN observation.completed_at IS NULL OR observation.completed_at>params.as_of
                      THEN 'running'::ingest.run_status ELSE observation.status END AS status,
                 observation.sanitized_error_code
            FROM ingest.collection_account_result observation
           WHERE observation.platform_account_id=account.id AND observation.started_at<=params.as_of
           ORDER BY observation.started_at DESC, observation.id DESC LIMIT 1) result ON true
), dimensions AS (
    SELECT 'telegram'::text AS scope_platform, account.id AS entity_id,
           'channels'::text AS entity_type, account.channel_legacy_id AS legacy_id,
           account.channel_legacy_route AS legacy_route, account.institution_id
      FROM account_fact account
     WHERE %(platform)s='telegram' AND account.platform='telegram'
       AND account.enabled AND account.channel_legacy_id IS NOT NULL
    UNION ALL
    SELECT %(platform)s, institution.id, 'institutions', alias.legacy_id, alias.legacy_route, institution.id
      FROM catalog.visible_institution institution
      JOIN catalog.legacy_entity_alias alias
        ON alias.target_uuid=institution.id AND alias.entity_type='institutions'
     WHERE %(platform)s IN ('all','vk','max','rutube')
), selected_accounts AS (
    SELECT dimension.scope_platform, dimension.entity_id, account.*,
           CASE WHEN dimension.scope_platform='telegram' THEN account.channel_legacy_id
                ELSE coalesce(account.platform_legacy_id, account.channel_legacy_id) END AS selected_legacy_id,
           CASE WHEN dimension.scope_platform='telegram' THEN account.channel_legacy_route
                ELSE coalesce(account.platform_legacy_route, account.channel_legacy_route) END AS selected_legacy_route
      FROM dimensions dimension
      JOIN account_fact account ON account.institution_id=dimension.institution_id
       AND ((dimension.scope_platform='telegram' AND account.id=dimension.entity_id)
         OR dimension.scope_platform='all' OR account.platform::text=dimension.scope_platform)
), publication_scope AS (
    SELECT selected.scope_platform, selected.entity_id, publication.id AS publication_id
      FROM selected_accounts selected
      JOIN ingest.visible_publication publication ON publication.primary_account_id=selected.id
     CROSS JOIN params
     WHERE publication.published_at>params.as_of-params.duration
       AND publication.published_at<=params.as_of AND publication.created_at<=params.as_of
), publication_totals AS (
    -- Всего публикаций сущности в базе, без ограничения периодом: счёт по
    -- индексу (primary_account_id, published_at, id), без обращения к витрине.
    SELECT selected.scope_platform, selected.entity_id, count(*)::bigint AS total_count
      FROM selected_accounts selected
      JOIN ingest.visible_publication publication ON publication.primary_account_id=selected.id
     GROUP BY 1,2
), publication_active AS (
    -- Публикации любого возраста, у которых внутри окна есть наблюдение.
    -- Витрина хранит аккаунт публикации своей колонкой и индексирует его вместе
    -- со временем наблюдения, поэтому счётчик берётся прямо из неё: заход в
    -- ingest.publication на каждую строку стоил бы 87 тысяч буферов.
    SELECT selected.scope_platform, selected.entity_id, count(*)::bigint AS active_count
      FROM selected_accounts selected
      JOIN analytics.publication_latest latest ON latest.platform_account_id=selected.id
     CROSS JOIN params
     WHERE latest.observed_at>params.as_of-params.duration
       AND latest.observed_at<=params.as_of
     GROUP BY 1,2
), publication_new AS (
    -- Публикации, вышедшие внутри окна.
    SELECT scope_platform, entity_id, count(*)::bigint AS new_count
      FROM publication_scope GROUP BY 1,2
), publication_anomalies AS (
    -- Один итоговый уровень на публикацию выбранной площадки и периода.
    -- Контекстная перепроверка применяется так же, как в таблице постов.
    SELECT scope.scope_platform, scope.entity_id,
           count(*) FILTER (WHERE coalesce(recheck.effective_level, state.level)=2)::integer AS level2_count,
           count(*) FILTER (WHERE coalesce(recheck.effective_level, state.level)=3)::integer AS level3_count
      FROM publication_scope scope
      JOIN analytics.post_anomaly_state state ON state.publication_id=scope.publication_id
       AND state.analyzed_at IS NOT NULL
      LEFT JOIN analytics.post_anomaly_context_recheck recheck
        ON recheck.publication_id=state.publication_id
       AND recheck.source_analyzed_at=state.analyzed_at
       AND recheck.source_level=state.level
       AND state.review_status='unreviewed'
     GROUP BY 1,2
), account_findings AS (
    -- Аккаунтные находки (0073) — отдельно от уровней постов; promotion — пометка поста, не находка аккаунта.
    SELECT selected.scope_platform, selected.entity_id, count(*)::integer AS finding_count
      FROM selected_accounts selected
      JOIN analytics.account_anomaly_finding finding ON finding.account_id=selected.id
       AND finding.kind<>'promotion'
     GROUP BY 1,2
), account_summary AS (
    SELECT scope_platform, entity_id, count(*)::integer AS account_count,
           count(*) FILTER(WHERE enabled)::integer AS enabled_account_count,
           count(DISTINCT platform) FILTER(WHERE enabled)::integer AS connected_platform_count,
           sum(subscriber_count)::bigint AS subscriber_count,
           max(last_checked_at) AS last_checked_at,
           min(latest_error_code) FILTER(WHERE latest_error_code IS NOT NULL) AS last_error_code
      FROM selected_accounts GROUP BY scope_platform, entity_id
), card_source AS (
    SELECT dimension.scope_platform AS platform, %(period)s AS period_key, dimension.entity_type,
           dimension.entity_id, dimension.legacy_id, dimension.legacy_route,
           institution.id AS institution_id, institution_alias.legacy_id AS institution_legacy_id,
           institution.canonical_name, institution.short_name,
           lower(coalesce(nullif(institution.short_name,''), institution.canonical_name,'')) AS sort_name,
           lower(concat_ws(' ', institution.short_name, institution.canonical_name, telegram.current_title)) AS search_text,
           coalesce(summary.account_count,0) AS account_count,
           coalesce(summary.enabled_account_count,0) AS enabled_account_count,
           coalesce(summary.connected_platform_count,0) AS connected_platform_count,
           summary.subscriber_count, summary.last_checked_at, summary.last_error_code,
           CASE WHEN coalesce(summary.account_count,0)=0 THEN 'no_account'
                WHEN coalesce(summary.enabled_account_count,0)=0 THEN 'all_accounts_disabled'
                WHEN summary.last_error_code IS NOT NULL THEN 'last_poll_failed'
                WHEN dimension.scope_platform='all' THEN 'connected'
                WHEN summary.last_checked_at IS NOT NULL THEN 'polling'
                ELSE 'awaiting_first_poll' END AS status_code,
           rating.rank AS rating_rank, rating.score AS rating_score,
           rating.period AS rating_period, rating.fetched_at AS rating_fetched_at,
           -- Три разных числа: всего в базе, с активностью за период,
           -- вышедшие за период. Прежде все три брались из одного счётчика.
           coalesce(totals.total_count,0) AS total_publication_count,
           coalesce(active.active_count,0) AS activity_publication_count,
           coalesce(fresh.new_count,0) AS new_publication_count,
           coalesce(anomalies.level2_count,0) AS anomaly_level2_count,
           coalesce(anomalies.level3_count,0) AS anomaly_level3_count,
           coalesce(findings.finding_count,0) AS account_finding_count,
           metrics.total_views, metrics.median_views,
           metrics.total_reactions, metrics.median_reactions,
           metrics.total_comments, metrics.median_comments,
           metrics.total_shares, metrics.median_shares,
           -- Предыдущее окно той же длины: из него берётся плашка прироста
           -- под каждым числом карточки. Пусто, когда наблюдений на дальней
           -- границе ещё нет — за месяц истории пока не хватает.
           metrics.previous_total_views, metrics.previous_median_views,
           metrics.previous_total_reactions, metrics.previous_median_reactions,
           metrics.previous_total_comments, metrics.previous_median_comments,
           metrics.previous_total_shares, metrics.previous_median_shares,
           coalesce(metrics.previous_publication_count, 0) AS previous_publication_count,
           nullif(to_jsonb(metrics)->>'previous_views_samples', '')::integer AS previous_views_samples,
           nullif(to_jsonb(metrics)->>'previous_reactions_samples', '')::integer AS previous_reactions_samples,
           nullif(to_jsonb(metrics)->>'previous_comments_samples', '')::integer AS previous_comments_samples,
           nullif(to_jsonb(metrics)->>'previous_shares_samples', '')::integer AS previous_shares_samples,
           coalesce(metrics.views_samples,0) AS views_samples,
           coalesce(metrics.reactions_samples,0) AS reactions_samples,
           coalesce(metrics.comments_samples,0) AS comments_samples,
           coalesce(metrics.shares_samples,0) AS shares_samples,
           metrics.publication_count AS sample_denominator,
           params.as_of
      FROM dimensions dimension CROSS JOIN params
      JOIN catalog.visible_institution institution ON institution.id=dimension.institution_id
      JOIN catalog.legacy_entity_alias institution_alias
        ON institution_alias.target_uuid=institution.id AND institution_alias.entity_type='institutions'
      LEFT JOIN selected_accounts telegram ON dimension.scope_platform='telegram'
        AND telegram.entity_id=dimension.entity_id AND telegram.platform='telegram'
      LEFT JOIN account_summary summary ON summary.scope_platform=dimension.scope_platform
        AND summary.entity_id=dimension.entity_id
      -- Агрегаты карточки лежат готовыми: живым запросом прирост по всем
      -- публикациям окна стоил 299 тысяч буферов и шести секунд, потому что
      -- на каждую публикацию приходился отдельный поиск значения на начало
      -- окна. Числа одинаковы для всех читателей, поэтому их пересчитывает
      -- расписание, а экран только выбирает свою строку.
      LEFT JOIN analytics.overview_card_metrics metrics
        ON metrics.scope_platform=dimension.scope_platform
       AND metrics.entity_id=dimension.entity_id
       AND metrics.period=%(period)s
      LEFT JOIN publication_totals totals ON totals.scope_platform=dimension.scope_platform
        AND totals.entity_id=dimension.entity_id
      LEFT JOIN publication_new fresh ON fresh.scope_platform=dimension.scope_platform
        AND fresh.entity_id=dimension.entity_id
      LEFT JOIN publication_anomalies anomalies ON anomalies.scope_platform=dimension.scope_platform
        AND anomalies.entity_id=dimension.entity_id
      LEFT JOIN account_findings findings ON findings.scope_platform=dimension.scope_platform
        AND findings.entity_id=dimension.entity_id
      LEFT JOIN publication_active active ON active.scope_platform=dimension.scope_platform
        AND active.entity_id=dimension.entity_id
      LEFT JOIN LATERAL (
          SELECT observation.rank, observation.score, observation.period, observation.fetched_at
            FROM rating.official_institution_rating_observation observation
           WHERE observation.institution_id=dimension.institution_id
             AND observation.category=CASE dimension.scope_platform WHEN 'all' THEN 'social' ELSE dimension.scope_platform END
             AND observation.fetched_at<=params.as_of
           -- Порядок по самому периоду, а не по времени загрузки: всю
           -- опубликованную историю мы забираем одним прогоном, и «загружен
           -- позже» перестало означать «свежее».
           ORDER BY nullif(regexp_replace(observation.period,'[^0-9]','','g'),'')::int DESC NULLS LAST,
                    array_position(ARRAY['Январь','Февраль','Март','Апрель','Май','Июнь',
                          'Июль','Август','Сентябрь','Октябрь','Ноябрь','Декабрь'],
                    split_part(observation.period,' ',1)) DESC NULLS LAST,
                    observation.fetched_at DESC, observation.id DESC LIMIT 1) rating ON true
), filtered AS (
    SELECT card.*, row_number() OVER(ORDER BY
        CASE WHEN %(sort)s='name' AND %(direction)s='asc' THEN card.sort_name END ASC NULLS LAST,
        CASE WHEN %(sort)s='name' AND %(direction)s='desc' THEN card.sort_name END DESC NULLS LAST,
        CASE WHEN %(sort)s<>'name' AND %(direction)s='asc' THEN CASE %(sort)s
            WHEN 'anomalies' THEN (card.anomaly_level2_count + card.anomaly_level3_count)::numeric
            WHEN 'm_rating' THEN card.rating_rank::numeric
            WHEN 'coverage' THEN card.connected_platform_count::numeric
            WHEN 'accounts' THEN card.account_count::numeric
            WHEN 'subscribers' THEN card.subscriber_count::numeric
            WHEN 'posts' THEN card.new_publication_count::numeric
            WHEN 'views' THEN card.total_views
            WHEN 'reactions' THEN card.total_reactions
            ELSE card.median_reactions END END ASC NULLS LAST,
        CASE WHEN %(sort)s<>'name' AND %(direction)s='desc' THEN CASE %(sort)s
            WHEN 'anomalies' THEN (card.anomaly_level2_count + card.anomaly_level3_count)::numeric
            WHEN 'm_rating' THEN card.rating_rank::numeric
            WHEN 'coverage' THEN card.connected_platform_count::numeric
            WHEN 'accounts' THEN card.account_count::numeric
            WHEN 'subscribers' THEN card.subscriber_count::numeric
            WHEN 'posts' THEN card.new_publication_count::numeric
            WHEN 'views' THEN card.total_views
            WHEN 'reactions' THEN card.total_reactions
            ELSE card.median_reactions END END DESC NULLS LAST,
        -- Равные значения раскладываются по размеру площадки, а не по
        -- алфавиту. Медиана прироста за короткое окно у всех вузов равна
        -- нулю: она считается по всем постам с наблюдением в окне, включая
        -- давно остывшие, и таких больше половины. Сортировка «по убыванию»
        -- при этом честно ставила первым вуз на букву А с пятнадцатью
        -- реакциями, а вуз с двумя тысячами — двадцатым. То же было у
        -- покрытия и числа аккаунтов, где различимых значений всего четыре.
        -- Направление у запасного ключа всегда одно: при равенстве метрики
        -- заметнее тот, кто крупнее.
        card.total_reactions DESC NULLS LAST,
        card.total_views DESC NULLS LAST,
        card.subscriber_count DESC NULLS LAST,
        card.sort_name, card.entity_id) AS page_position
      FROM card_source card
     WHERE %(search)s=''
        OR card.search_text LIKE '%%'||replace(replace(replace(lower(%(search)s),'\\','\\\\'),'%%','\\%%'),'_','\\_')||'%%' ESCAPE '\\'
), page AS (
    SELECT * FROM filtered
     WHERE CAST(%(after_id)s AS uuid) IS NULL
        OR page_position>(SELECT page_position FROM filtered WHERE entity_id=CAST(%(after_id)s AS uuid))
     ORDER BY page_position LIMIT %(fetch_limit)s
)
SELECT page.*,
       account.id AS account_id, account.selected_legacy_id AS account_legacy_id,
       account.selected_legacy_route AS account_legacy_route, account.platform::text AS account_platform,
       account.canonical_external_id AS account_external_id, account.current_username AS account_username,
       account.current_title AS account_title, account.current_url AS account_url,
       account.access_mode::text AS account_access_mode, account.enabled AS account_enabled,
       account.subscriber_count AS account_subscriber_count,
       account.subscriber_display AS account_subscriber_display,
       account.subscriber_observed_at AS account_subscriber_observed_at,
       account.latest_poll_started_at AS account_latest_poll_started_at,
       account.latest_poll_completed_at AS account_latest_poll_completed_at,
       account.latest_poll_status::text AS account_latest_poll_status,
       account.latest_error_code AS account_latest_error_code
  FROM page LEFT JOIN selected_accounts account
    ON account.scope_platform=page.platform AND account.entity_id=page.entity_id
 ORDER BY page.page_position, account.platform,
          lower(coalesce(account.current_title, account.current_username, account.canonical_external_id))
"""
