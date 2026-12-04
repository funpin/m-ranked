# api/sql/findings.py
"""«Находки»: посты выше нормы своего аккаунта.

Норма — медиана значения на одном и том же возрасте поста (1, 3, 6, 12 или
24 часа) по постам аккаунта за 30 дней до as_of, без постов с действующим
уровнем аномалии 2–3. Пост сравнивается на самой поздней своей точке не
старше суток: у молодого поста это 6 или 12 часов, и норма берётся на том же
часу. Значения на фиксированных часах лежат готовыми в
analytics.publication_checkpoint, поэтому снимки запрос не читает — кроме
разбивки реакций последнего снимка, и только для строк страницы.

Тот же расчёт идёт для комментариев и репостов (если площадка их отдаёт):
при сортировке «Обсуждаемые» или «Репостят» «выше нормы» означает выше нормы
по этому показателю.
"""
from __future__ import annotations

from ..findings import MECHANICAL_ACCOUNT_FINDINGS, ORGANIZED_EXEMPT_KINDS
from ..statistics_capabilities import INTERACTION_COMPONENTS, PLATFORM_METRIC_CAPABILITIES
from .statistics import MEASURED_COLUMNS, SEARCH_PREDICATE

_MECHANICAL_KINDS_SQL = ",".join(f"'{kind}'" for kind in MECHANICAL_ACCOUNT_FINDINGS)
_ORGANIZED_EXEMPT_SQL = ",".join(f"'{kind}'" for kind in ORGANIZED_EXEMPT_KINDS)

_PROMOTED_CTE = """promoted AS MATERIALIZED (
    -- Посты с пометкой «похоже на продвижение»: участники находок аккаунта и посты с promotion_kind.
    SELECT DISTINCT member AS publication_id
      FROM analytics.account_anomaly_finding finding
     CROSS JOIN LATERAL unnest(finding.members) member
     WHERE finding.kind='promotion'
    UNION
    SELECT promo_state.publication_id
      FROM analytics.post_anomaly_state promo_state
     WHERE promo_state.promotion_kind IS NOT NULL
)"""

_ACCOUNT_PATTERNS_CTE = f"""account_patterns AS MATERIALIZED (
    -- Действующие устойчивые механические схемы аккаунта (статус 2),
    -- кроме synchronous_waves и early_response при организованном отклике (статус >= 1).
    SELECT member AS publication_id,
           array_agg(DISTINCT finding.kind ORDER BY finding.kind) AS account_pattern_kinds
      FROM analytics.account_anomaly_finding finding
     CROSS JOIN LATERAL unnest(finding.members) member
     WHERE finding.account_id IN (SELECT account_id FROM accounts)
       AND finding.status=2
       AND finding.kind=ANY(ARRAY[{_MECHANICAL_KINDS_SQL}]::text[])
       AND NOT (
           finding.kind=ANY(ARRAY[{_ORGANIZED_EXEMPT_SQL}]::text[])
           AND EXISTS (
               SELECT 1
                 FROM analytics.account_anomaly_finding org
                WHERE org.account_id=finding.account_id
                  AND org.kind='organized_response'
                  AND org.status>=1
           )
       )
     GROUP BY member
)"""


def _capability(platform: str) -> str:
    """Флаги «площадка отдаёт показатель» выражениями по самой площадке.

    Раньше флаги приходили соединением с VALUES-таблицей возможностей; на нём
    планировщик оценивал 328 аккаунтов как 7 строк и читал контрольные точки
    поштучно по индексу: сотни тысяч блоков вместо десятка тысяч.
    """
    def supported(metric: str) -> str:
        platforms = ",".join(f"'{name}'" for name, metrics in PLATFORM_METRIC_CAPABILITIES.items()
                             if metric in metrics)
        return f"({platform}) IN ({platforms})" if platforms else "false"
    flags = ",".join(f"{supported(metric)} AS {metric}_supported" for metric in INTERACTION_COMPONENTS)
    return f"CROSS JOIN LATERAL (SELECT {flags}) capability"

_INTERACTIONS = """
CASE WHEN (NOT capability.reactions_supported OR checkpoint.reactions_count IS NULL)
       AND (NOT capability.comments_supported OR checkpoint.comments_count IS NULL)
       AND (NOT capability.shares_supported OR checkpoint.shares_count IS NULL)
  THEN NULL
  ELSE (CASE WHEN capability.reactions_supported THEN coalesce(checkpoint.reactions_count,0) ELSE 0 END)
     + (CASE WHEN capability.comments_supported THEN coalesce(checkpoint.comments_count,0) ELSE 0 END)
     + (CASE WHEN capability.shares_supported THEN coalesce(checkpoint.shares_count,0) ELSE 0 END)
END::bigint
"""

# Действующий уровень — как на панели сравнения: ручная перепроверка
# понижает сохранённый уровень, пока анализ поста не обновился.
def _level(window_start: str) -> str:
    """Соединение с анализом аномалий. Окно по published_at состояния (оно
    повторяет дату поста) даёт планировщику верную оценку числа строк, и он
    строит хэш вместо десятков тысяч поисков по индексу. Запас в двое суток
    прощает уточнённую позже дату поста."""
    return f"""
LEFT JOIN analytics.post_anomaly_state state ON state.publication_id=publication.id
 AND state.analyzed_at IS NOT NULL AND state.published_at>{window_start}-interval '2 days'
LEFT JOIN analytics.post_anomaly_context_recheck recheck ON recheck.publication_id=publication.id
 AND recheck.source_analyzed_at=state.analyzed_at AND recheck.source_level=state.level
 AND state.review_status='unreviewed'
"""

# Нормы аккаунтов за 30 дней не зависят от фильтров страницы и меняются
# медленно: их считает отдельный запрос сразу для всех аккаунтов, а маршрут
# держит результат в кэше процесса и передаёт в FINDINGS параметром.
NORMS = f"""
WITH params AS (
    SELECT %(as_of)s::timestamptz AS as_of,
           %(as_of)s::timestamptz-make_interval(days=>%(norm_days)s) AS norm_cutoff
), posts AS MATERIALIZED (
    -- Уровень анализа — на пост, до контрольных точек: иначе соединение с
    -- анализом шло бы по каждой точке (сотни тысяч поисков на проде).
    SELECT publication.id AS publication_id,publication.published_at,account.id AS account_id,
           account.platform::text AS platform
      FROM params
      JOIN ingest.visible_publication publication
        ON publication.published_at>params.norm_cutoff AND publication.published_at<=params.as_of
      JOIN catalog.visible_platform_account account ON account.id=publication.primary_account_id AND account.enabled
      {_level('params.norm_cutoff')}
     WHERE coalesce(recheck.effective_level,state.level,0)<2
), points AS (
    SELECT posts.account_id,checkpoint.hour_offset,checkpoint.views_count AS views,
           CASE WHEN capability.comments_supported THEN checkpoint.comments_count END AS comments,
           CASE WHEN capability.shares_supported THEN checkpoint.shares_count END AS shares,
           {_INTERACTIONS} AS interactions
      FROM params
      JOIN posts ON true
      {_capability("posts.platform")}
      JOIN analytics.publication_checkpoint checkpoint ON checkpoint.publication_id=posts.publication_id
       AND checkpoint.hour_offset<=24
       AND posts.published_at+checkpoint.hour_offset*interval '1 hour'<=params.as_of
)
SELECT account_id,hour_offset,
       count(interactions)::integer AS interaction_sample,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY interactions) AS interaction_norm,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY interactions) AS interaction_p95,
       count(views)::integer AS view_sample,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY views) AS view_norm,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY views) AS view_p95,
       count(comments)::integer AS comment_sample,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY comments) AS comment_norm,
       count(shares)::integer AS share_sample,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY shares) AS share_norm
  FROM points
 GROUP BY account_id,hour_offset
"""


# Видимые аккаунты под фильтры страницы вместе с их аккаунтными находками:
# значок у поста и переключатель «скрыть аккаунты с устойчивыми находками»
# (clean). Находок — единицы на аккаунт, таблицу переписывает ночное задание.
_ACCOUNTS = """    SELECT account.id AS account_id,account.platform::text AS platform,account.institution_id,
           account.current_username,account.current_title,
           institution.canonical_name AS institution_canonical_name,
           institution.short_name AS institution_short_name,
           institution_alias.legacy_id AS institution_legacy_id,
           finding.account_findings,finding.persistent_findings
      FROM catalog.visible_platform_account account
      JOIN catalog.visible_institution institution ON institution.id=account.institution_id
      LEFT JOIN LATERAL (
          SELECT alias.legacy_id FROM catalog.legacy_entity_alias alias
           WHERE alias.target_uuid=institution.id AND alias.entity_type='institutions'
           ORDER BY alias.legacy_id LIMIT 1) institution_alias ON true
      LEFT JOIN LATERAL (
          SELECT jsonb_agg(jsonb_build_object('kind',finding.kind,'status',finding.status)
                           ORDER BY finding.status DESC,finding.kind) AS account_findings,
                 coalesce(bool_or(finding.status=2),false) AS persistent_findings
            FROM analytics.account_anomaly_finding finding
           -- «Похоже на продвижение» — пометка постов, а не находка аккаунта.
           WHERE finding.account_id=account.id AND finding.kind<>'promotion') finding ON true
     WHERE account.enabled
       AND (%(platform)s='all' OR account.platform::text=%(platform)s)
       AND (%(institution_legacy_id)s::bigint IS NULL
            OR institution_alias.legacy_id=%(institution_legacy_id)s::bigint)
"""

FINDINGS = f"""
WITH params AS (
    SELECT %(as_of)s::timestamptz AS as_of,
           %(as_of)s::timestamptz-make_interval(days=>%(period_days)s) AS cutoff
), {_PROMOTED_CTE}, accounts AS MATERIALIZED (
    {_ACCOUNTS}
), {_ACCOUNT_PATTERNS_CTE}, published AS MATERIALIZED (
    -- Уровень считается на пост, а не на каждую его точку: так соединения с
    -- анализом идут по ~25 тыс. постам, а не по ~130 тыс. точкам.
    -- Только посты периода: нормы уже посчитаны отдельно (NORMS).
    SELECT publication.id AS publication_id,publication.published_at,accounts.account_id,
           accounts.platform,publication.publication_type::text AS publication_type,
           coalesce(recheck.effective_level,state.level) AS level
      FROM params
      JOIN ingest.visible_publication publication
        ON publication.published_at>params.cutoff AND publication.published_at<=params.as_of
      JOIN accounts ON accounts.account_id=publication.primary_account_id
      {_level('params.cutoff')}
), measured AS MATERIALIZED (
    SELECT published.publication_id,published.account_id,checkpoint.hour_offset,
           checkpoint.views_count AS views,checkpoint.reactions_count AS reactions,
           CASE WHEN capability.comments_supported THEN checkpoint.comments_count END AS comments,
           CASE WHEN capability.shares_supported THEN checkpoint.shares_count END AS shares,
           {_INTERACTIONS} AS interactions,published.level
      FROM params
      JOIN published ON true
      {_capability("published.platform")}
      JOIN analytics.publication_checkpoint checkpoint ON checkpoint.publication_id=published.publication_id
       AND checkpoint.hour_offset<=24
       -- Точка «из будущего» относительно as_of ещё не наступила для этой ревизии.
       AND published.published_at+checkpoint.hour_offset*interval '1 hour'<=params.as_of
), norms AS (
    SELECT * FROM jsonb_to_recordset(%(norms)s::jsonb) AS norms(
        account_id uuid,hour_offset integer,interaction_sample integer,interaction_norm double precision,
        interaction_p95 double precision,
        view_sample integer,view_norm double precision,view_p95 double precision,
        comment_sample integer,comment_norm double precision,
        share_sample integer,share_norm double precision)
), latest_point AS (
    -- Самая поздняя непустая точка не старше суток. Пустая строка на 24-м
    -- часу (сбор пропустил этот час) не скрывает значение на 12-м.
    SELECT DISTINCT ON (publication_id) publication_id,hour_offset,views,reactions,comments,shares,interactions
      FROM measured
     WHERE views IS NOT NULL OR interactions IS NOT NULL
     ORDER BY publication_id,hour_offset DESC
), candidates AS (
    -- Всё о посте уже есть в published: ни публикации, ни анализ повторно не
    -- читаются. Псевдоним publication и поле id нужны SEARCH_PREDICATE.
    SELECT publication.publication_id,publication.published_at,publication.publication_type,
           accounts.*,publication.level,
           publication.publication_id IN (SELECT publication_id FROM promoted) AS promotion,
           coalesce(account_patterns.account_pattern_kinds,'{{}}'::text[]) AS account_pattern_kinds
      FROM (SELECT published.*,published.publication_id AS id FROM published) publication
      JOIN accounts ON accounts.account_id=publication.account_id
      JOIN catalog.visible_platform_account account ON account.id=accounts.account_id
      JOIN catalog.visible_institution institution ON institution.id=accounts.institution_id
      LEFT JOIN account_patterns ON account_patterns.publication_id=publication.publication_id
     WHERE (cardinality(%(types)s::text[])=0
            OR CASE WHEN publication.publication_type IN ('text','photo','album','video')
                    THEN publication.publication_type ELSE 'other' END = ANY(%(types)s::text[]))
       AND {SEARCH_PREDICATE}
), scored AS (
    SELECT candidates.*,point.hour_offset AS age_hours,point.views,point.reactions,point.comments,
           point.shares,point.interactions,norms.interaction_norm,norms.view_norm,
           norms.interaction_p95,norms.view_p95,norms.comment_norm,norms.share_norm,
           coalesce(norms.interaction_sample,0) AS norm_sample,
           CASE WHEN norms.interaction_sample>=%(min_sample)s AND point.interactions IS NOT NULL
                THEN point.interactions::numeric
                     /greatest(norms.interaction_norm,%(interaction_floor)s)::numeric END AS interaction_index,
           CASE WHEN norms.view_sample>=%(min_sample)s AND point.views IS NOT NULL
                THEN point.views::numeric/greatest(norms.view_norm,%(view_floor)s)::numeric END AS view_index,
           CASE WHEN norms.comment_sample>=%(min_sample)s AND point.comments IS NOT NULL
                THEN point.comments::numeric/greatest(norms.comment_norm,%(comment_floor)s)::numeric END AS comment_index,
           CASE WHEN norms.share_sample>=%(min_sample)s AND point.shares IS NOT NULL
                THEN point.shares::numeric/greatest(norms.share_norm,%(share_floor)s)::numeric END AS share_index,
           CASE WHEN point.interactions IS NOT NULL AND point.views>0
                THEN point.interactions::numeric*100/point.views END AS erv,
           coalesce(point.hour_offset<24
                    AND candidates.published_at+interval '24 hours'>(SELECT as_of FROM params),
                    false) AS preliminary
      FROM candidates
      LEFT JOIN latest_point point ON point.publication_id=candidates.publication_id
      LEFT JOIN norms ON norms.account_id=candidates.account_id AND norms.hour_offset=point.hour_offset
), eligible AS (
    SELECT scored.*,
           CASE WHEN interaction_index IS NOT NULL AND interactions IS NOT NULL AND interaction_norm IS NOT NULL
                THEN (interaction_index::double precision
                      * ln(1.0 + greatest(0.0, interactions::double precision - interaction_norm)))::numeric
           END AS strong_lift,
           (%(mode)s='institution' OR CASE
              WHEN %(sort)s IN ('view_index','views24') THEN view_index>=%(min_index)s AND views>=%(min_views)s
              WHEN %(sort)s='share_index' THEN share_index>=%(min_index)s AND shares>=%(min_shares)s
              ELSE interaction_index>=%(min_index)s AND interactions>=%(min_interactions)s
            END) AS above_norm
      FROM scored
), visible AS (
    SELECT eligible.*,
           CASE %(sort)s
             WHEN 'interaction_index' THEN interaction_index
             WHEN 'view_index' THEN view_index
             WHEN 'share_index' THEN share_index
             WHEN 'interactions24' THEN interactions::numeric
             WHEN 'views24' THEN views::numeric
             WHEN 'published_at' THEN extract(epoch FROM published_at)::numeric
             ELSE strong_lift END AS sort_value
      FROM eligible
     WHERE above_norm AND (NOT %(exclude_anomalies)s OR coalesce(level,0)<2)
       AND NOT (%(clean)s AND persistent_findings)
       AND (%(promotion)s='all' OR (%(promotion)s='only')=promotion)
), ranked AS (
    SELECT visible.*,
           row_number() OVER(ORDER BY
             CASE WHEN %(direction)s='desc' THEN sort_value END DESC NULLS LAST,
             CASE WHEN %(direction)s='asc' THEN sort_value END ASC NULLS LAST,
             published_at DESC,publication_id DESC) AS rank,
           row_number() OVER(PARTITION BY institution_id ORDER BY
             CASE WHEN %(direction)s='desc' THEN sort_value END DESC NULLS LAST,
             CASE WHEN %(direction)s='asc' THEN sort_value END ASC NULLS LAST,
             published_at DESC,publication_id DESC) AS institution_rank,
           count(*) OVER(PARTITION BY institution_id)::integer AS institution_finding_count,
           count(*) OVER()::integer AS total
      FROM visible
), page AS (
    SELECT * FROM ranked
     WHERE (%(group)s='none' AND rank<=%(cap)s) OR (%(group)s='institution' AND institution_rank<=3)
), post_curve AS (
    -- Как пост набирал взаимодействия по часам — только для строк страницы.
    SELECT measured.publication_id,
           jsonb_object_agg(measured.hour_offset::text,measured.interactions) AS post_curve
      FROM measured JOIN page ON page.publication_id=measured.publication_id
     WHERE measured.interactions IS NOT NULL
     GROUP BY measured.publication_id
), norm_curve AS (
    SELECT norms.account_id,
           jsonb_object_agg(norms.hour_offset::text,norms.interaction_norm) AS norm_curve
      FROM norms
     WHERE norms.interaction_sample>=%(min_sample)s
       AND norms.account_id IN (SELECT account_id FROM page)
     GROUP BY norms.account_id
), summary AS (
    -- Посты, которые попали бы в выдачу, если бы не аномалия 2–3 (с учётом promotion).
    SELECT count(*) FILTER (WHERE %(exclude_anomalies)s AND above_norm AND level>=2
                              AND (%(promotion)s='all' OR (%(promotion)s='only')=promotion))::integer AS hidden_anomalous,
           -- Посты аккаунтов с устойчивыми находками: их убирает (или убрал бы) clean.
           count(*) FILTER (WHERE persistent_findings AND above_norm
                              AND (NOT %(exclude_anomalies)s OR coalesce(level,0)<2)
                              AND (%(promotion)s='all' OR (%(promotion)s='only')=promotion))::integer AS hidden_by_findings
      FROM eligible
)
SELECT page.*,summary.hidden_anomalous,summary.hidden_by_findings,identity.external_id,identity.public_url,
       post_curve.post_curve,norm_curve.norm_curve,reactions.top_reactions
  FROM summary
  LEFT JOIN page ON true
  LEFT JOIN post_curve ON post_curve.publication_id=page.publication_id
  LEFT JOIN norm_curve ON norm_curve.account_id=page.account_id
  LEFT JOIN analytics.publication_latest latest ON latest.publication_id=page.publication_id
  -- Топ реакций последнего снимка: разбивка приходит с точкой — горячей или
  -- упакованной (0059). Наружу идут только метки и счётчики.
  LEFT JOIN LATERAL (
      SELECT jsonb_agg(jsonb_build_object('reaction',top.reaction_key,'count',top.reaction_count)
                       ORDER BY top.reaction_count DESC,top.reaction_key) AS top_reactions
        FROM (SELECT breakdown.reaction_key,breakdown.reaction_count
                FROM ingest.publication_point_by_id(
                       page.publication_id, date_trunc('month',page.published_at AT TIME ZONE 'UTC')::date,
                       (latest.source_snapshot_refs->>'reactions')::bigint) point
               CROSS JOIN LATERAL (SELECT item.key AS reaction_key, item.value::bigint AS reaction_count
                                     FROM jsonb_each(point.reaction_breakdown) item) breakdown
               WHERE breakdown.reaction_count>0 AND length(breakdown.reaction_key)<=200
                 AND breakdown.reaction_key!~'[[:cntrl:]]' AND breakdown.reaction_key!~'://'
               ORDER BY breakdown.reaction_count DESC,breakdown.reaction_key
               LIMIT %(top_reactions)s) top
  ) reactions ON true
  LEFT JOIN LATERAL (
      SELECT value.external_id,value.public_url FROM ingest.publication_identity value
       WHERE value.publication_id=page.publication_id AND value.role='primary'
       ORDER BY value.id LIMIT 1) identity ON true
 ORDER BY page.rank
"""

# «Антинаходки» («Аномальные посты»): посты периода с выраженной аномалией
# (уровень 2–3) и/или участники устойчивой механической схемы аккаунта (статус 2).
# Оценка объёма — по discounted_reactions / discounted_views_full с фоллбеком
# display-поля anomaly_growth на episodeGrowth для постов до бэкфилла.
ANOMALOUS = f"""
WITH params AS (
    SELECT %(as_of)s::timestamptz AS as_of,
           %(as_of)s::timestamptz-make_interval(days=>%(period_days)s) AS cutoff
), {_PROMOTED_CTE}, accounts AS MATERIALIZED (
    {_ACCOUNTS}
), {_ACCOUNT_PATTERNS_CTE}, published AS MATERIALIZED (
    -- Уровни читаем только через покрывающий индекс 0085 (state.level и др.),
    -- чтобы не сканировать всю кучу post_anomaly_state.
    SELECT publication.id AS publication_id,publication.published_at,accounts.account_id,
           publication.publication_type::text AS publication_type,
           coalesce(recheck.effective_level,state.level,0) AS level
      FROM params
      JOIN ingest.visible_publication publication
        ON publication.published_at>params.cutoff AND publication.published_at<=params.as_of
      JOIN accounts ON accounts.account_id=publication.primary_account_id
      {_level('params.cutoff')}
     WHERE (%(source)s IN ('all','post')
            AND coalesce(recheck.effective_level,state.level,0)>=%(min_level)s)
        OR (%(source)s IN ('all','account_pattern')
            AND publication.id IN (SELECT publication_id FROM account_patterns))
), candidates AS MATERIALIZED (
    SELECT publication.publication_id,publication.published_at,publication.publication_type,
           publication.level,accounts.*,
           publication.publication_id IN (SELECT publication_id FROM promoted) AS promotion,
           coalesce(account_patterns.account_pattern_kinds,'{{}}'::text[]) AS account_pattern_kinds
      FROM (SELECT published.*,published.publication_id AS id FROM published) publication
      JOIN accounts ON accounts.account_id=publication.account_id
      JOIN catalog.visible_platform_account account ON account.id=accounts.account_id
      JOIN catalog.visible_institution institution ON institution.id=accounts.institution_id
      LEFT JOIN account_patterns ON account_patterns.publication_id=publication.publication_id
     WHERE (cardinality(%(types)s::text[])=0
            OR CASE WHEN publication.publication_type IN ('text','photo','album','video')
                    THEN publication.publication_type ELSE 'other' END = ANY(%(types)s::text[]))
       AND {SEARCH_PREDICATE}
), candidate_state AS MATERIALIZED (
    -- Тяжёлые поля и оценки читаются по первичному ключу только для отобранных кандидатов.
    SELECT detail.publication_id,detail.signals,
           detail.discounted_reactions,detail.discounted_views_full
      FROM analytics.post_anomaly_state detail
     WHERE detail.publication_id = ANY(ARRAY(SELECT publication_id FROM candidates))
), candidate_latest AS MATERIALIZED (
    SELECT latest.publication_id,{MEASURED_COLUMNS}
      FROM analytics.publication_latest latest
     WHERE latest.publication_id = ANY(ARRAY(SELECT publication_id FROM candidates))
       AND NOT latest.synthetic AND latest.quality<>'invalid'
), measured AS (
    SELECT candidates.*,
           detail.discounted_reactions,
           CASE WHEN detail.discounted_reactions IS NOT NULL AND nullif(latest_metrics.reactions,0) IS NOT NULL
                THEN least(1.0::double precision,
                           detail.discounted_reactions::double precision/nullif(latest_metrics.reactions,0))
           END AS discounted_reactions_share,
           detail.discounted_views_full AS discounted_views,
           CASE WHEN detail.discounted_views_full IS NOT NULL AND nullif(latest_metrics.views,0) IS NOT NULL
                THEN least(1.0::double precision,
                           detail.discounted_views_full::double precision/nullif(latest_metrics.views,0))
           END AS discounted_views_share,
           top.share AS anomaly_share,
           CASE
             WHEN top.metric='reactions' THEN coalesce(detail.discounted_reactions::double precision,top.growth)
             WHEN top.metric='views' THEN coalesce(detail.discounted_views_full::double precision,top.growth)
             ELSE coalesce(detail.discounted_reactions::double precision,
                           detail.discounted_views_full::double precision,top.growth)
           END AS anomaly_growth,
           top.metric AS anomaly_metric,top.pattern AS anomaly_pattern,signs.anomaly_signals,
           latest_metrics.views,latest_metrics.reactions,latest_metrics.comments,latest_metrics.shares
      FROM candidates
      LEFT JOIN candidate_state detail ON detail.publication_id=candidates.publication_id
      LEFT JOIN candidate_latest latest_metrics ON latest_metrics.publication_id=candidates.publication_id
      LEFT JOIN LATERAL (
          SELECT (sign->'render'->>'episodeShare')::double precision AS share,
                 (sign->'render'->>'episodeGrowth')::double precision AS growth,
                 sign->>'metric' AS metric,(sign->>'pattern')::integer AS pattern
            FROM jsonb_array_elements(coalesce(detail.signals,'[]'::jsonb)) sign
           WHERE jsonb_typeof(sign->'render'->'episodeShare')='number'
           ORDER BY share DESC,growth DESC NULLS LAST LIMIT 1) top ON true
      LEFT JOIN LATERAL (
          SELECT jsonb_agg(jsonb_build_object('pattern',(sign->>'pattern')::integer,'title',sign->>'title',
                                              'metric',sign->>'metric','strength',(sign->>'strength')::numeric)
                           ORDER BY (sign->>'strength')::numeric DESC) AS anomaly_signals
            FROM jsonb_array_elements(coalesce(detail.signals,'[]'::jsonb)) sign) signs ON true
), scored AS (
    SELECT measured.*,
           CASE %(sort)s
             WHEN 'discounted_reactions' THEN discounted_reactions::double precision
             WHEN 'discounted_reactions_share' THEN discounted_reactions_share
             WHEN 'discounted_views' THEN discounted_views::double precision
             WHEN 'published_at' THEN extract(epoch FROM published_at)::double precision
             -- Уровень важнее доли: суммарная доля в [0; 2] масштабируется в [0; 0.999].
             ELSE level::double precision+0.4995*coalesce(
                 CASE WHEN discounted_reactions_share IS NOT NULL OR discounted_views_share IS NOT NULL
                      THEN coalesce(discounted_reactions_share,0.0)+coalesce(discounted_views_share,0.0)
                      ELSE anomaly_share
                 END,
                 0.0
             ) END AS sort_value
      FROM measured
), visible AS (
    SELECT * FROM scored WHERE NOT (%(clean)s AND persistent_findings)
       AND (%(promotion)s='all' OR (%(promotion)s='only')=promotion)
), ranked AS (
    SELECT visible.*,
           row_number() OVER(ORDER BY
             CASE WHEN %(direction)s='desc' THEN sort_value END DESC NULLS LAST,
             CASE WHEN %(direction)s='asc' THEN sort_value END ASC NULLS LAST,
             anomaly_growth DESC NULLS LAST,published_at DESC,publication_id DESC) AS rank,
           row_number() OVER(PARTITION BY institution_id ORDER BY
             CASE WHEN %(direction)s='desc' THEN sort_value END DESC NULLS LAST,
             CASE WHEN %(direction)s='asc' THEN sort_value END ASC NULLS LAST,
             anomaly_growth DESC NULLS LAST,published_at DESC,publication_id DESC) AS institution_rank,
           count(*) OVER(PARTITION BY institution_id)::integer AS institution_finding_count,
           count(*) OVER()::integer AS total
      FROM visible
), page AS (
    SELECT * FROM ranked
     WHERE (%(group)s='none' AND rank<=%(cap)s) OR (%(group)s='institution' AND institution_rank<=3)
), summary AS (
    SELECT count(*) FILTER (WHERE persistent_findings
                              AND (%(promotion)s='all' OR (%(promotion)s='only')=promotion))::integer AS hidden_by_findings
      FROM scored
)
SELECT page.*,summary.hidden_by_findings,identity.external_id,identity.public_url
  FROM summary
  LEFT JOIN page ON true
  LEFT JOIN LATERAL (
      SELECT value.external_id,value.public_url FROM ingest.publication_identity value
       WHERE value.publication_id=page.publication_id AND value.role='primary'
       ORDER BY value.id LIMIT 1) identity ON true
 ORDER BY page.rank
"""

INSTITUTIONS = """
SELECT DISTINCT ON (institution.id) alias.legacy_id,institution.short_name,institution.canonical_name
  FROM catalog.visible_institution institution
  JOIN catalog.visible_platform_account account ON account.institution_id=institution.id AND account.enabled
  JOIN catalog.legacy_entity_alias alias ON alias.target_uuid=institution.id AND alias.entity_type='institutions'
 ORDER BY institution.id,alias.legacy_id
"""
