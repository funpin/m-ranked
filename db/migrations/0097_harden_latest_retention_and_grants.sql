-- 0097 — целостность publication_latest, выборки прошлого окна обзора, безопасное удаление run и индексы/права (AUD-030, AUD-031, AUD-034, AUD-050).
--
-- 1. analytics.track_publication_latest (AUD-030):
--    * Маскируем по-метричное качество invalid/suspected_reset (ADR-005), чтобы
--      испорченный счётчик не затирал валидное значение в publication_latest.
--    * Обновляем ключи source_snapshot_refs только когда соответствующая
--      метрика действительно принята (не перезаписываем старым снимком).
-- 2. analytics.overview_card_metrics (AUD-031):
--    * Добавляем колонки previous_*_samples (expand-only, default 0), чтобы
--      API отдавал реальный размер выборки прошлого окна вместо текущего.
-- 3. ops_and_admin.prune_compact_collector_runtime (AUD-034):
--    * Не удаляем collection_run каскадом, пока на него ссылаются строки
--      collection_account_result — те удаляются ограниченными пачками выше.
-- 4. Индексы из operations/sql/storage-indexes.sql (AUD-034):
--    * Фиксируем IF NOT EXISTS в миграциях, чтобы чистые стенды и CI имели те
--      же FK-индексы для purge_old_dataset_revisions (0042) и GC.
-- 5. Ограничение discounted_views >= 0 и отзыв PUBLIC с функций 0059/0066/0068/0070 (AUD-050).
--
-- Откат: вернуть определения функций из 0031 и 0049; новые колонки и CHECK совместимы со старым кодом.
BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE OR REPLACE FUNCTION analytics.track_publication_latest() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'analytics', 'ingest', 'catalog'
    AS $$
DECLARE
    account catalog.platform_account%ROWTYPE;
    owner_id uuid;
    completeness ingest.history_completeness;
    revision_id bigint;
    v_views bigint;
    v_views_at timestamptz;
    v_views_q ingest.observation_quality;
    v_reactions bigint;
    v_reactions_at timestamptz;
    v_reactions_q ingest.observation_quality;
    v_comments bigint;
    v_comments_at timestamptz;
    v_comments_q ingest.observation_quality;
    v_shares bigint;
    v_shares_at timestamptz;
    v_shares_q ingest.observation_quality;
BEGIN
    IF coalesce(nullif(current_setting('mranked.deployment_profile', true), ''), 'a') = 'b' THEN
        RETURN NULL;
    END IF;

    IF NEW.synthetic OR NEW.quality = 'invalid' THEN
        RETURN NULL;
    END IF;

    SELECT publication.primary_account_id, publication.history_completeness
      INTO owner_id, completeness
      FROM ingest.publication publication
     WHERE publication.id = NEW.publication_id;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;

    SELECT * INTO account FROM catalog.platform_account WHERE id = owner_id;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;

    revision_id := coalesce(
        nullif(current_setting('mranked.dataset_revision_id', true), '')::bigint,
        (SELECT max(id) FROM analytics.dataset_revision)
    );

    -- ADR-005: по-метричные invalid и suspected_reset не затирают валидные счётчики.
    IF NEW.views_count IS NOT NULL AND coalesce(NEW.views_quality, NEW.quality) NOT IN ('invalid', 'suspected_reset') THEN
        v_views := NEW.views_count;
        v_views_at := NEW.observed_at;
        v_views_q := coalesce(NEW.views_quality, NEW.quality);
    END IF;
    IF NEW.reactions_count IS NOT NULL AND coalesce(NEW.reactions_quality, NEW.quality) NOT IN ('invalid', 'suspected_reset') THEN
        v_reactions := NEW.reactions_count;
        v_reactions_at := NEW.observed_at;
        v_reactions_q := coalesce(NEW.reactions_quality, NEW.quality);
    END IF;
    IF NEW.comments_count IS NOT NULL AND coalesce(NEW.comments_quality, NEW.quality) NOT IN ('invalid', 'suspected_reset') THEN
        v_comments := NEW.comments_count;
        v_comments_at := NEW.observed_at;
        v_comments_q := coalesce(NEW.comments_quality, NEW.quality);
    END IF;
    IF NEW.shares_count IS NOT NULL AND coalesce(NEW.shares_quality, NEW.quality) NOT IN ('invalid', 'suspected_reset') THEN
        v_shares := NEW.shares_count;
        v_shares_at := NEW.observed_at;
        v_shares_q := coalesce(NEW.shares_quality, NEW.quality);
    END IF;

    INSERT INTO analytics.publication_latest AS current (
        publication_id, institution_id, platform_account_id, platform, observed_at,
        views_count, views_observed_at, views_quality,
        reactions_count, reactions_observed_at, reactions_quality,
        comments_count, comments_observed_at, comments_quality,
        shares_count, shares_observed_at, shares_quality,
        quality, interval_uncertain, synthetic, history_completeness,
        source_snapshot_refs, dataset_revision_id, refreshed_at
    ) VALUES (
        NEW.publication_id, account.institution_id, account.id, account.platform, NEW.observed_at,
        v_views, v_views_at, v_views_q,
        v_reactions, v_reactions_at, v_reactions_q,
        v_comments, v_comments_at, v_comments_q,
        v_shares, v_shares_at, v_shares_q,
        NEW.quality, NEW.interval_uncertain, NEW.synthetic, completeness,
        jsonb_strip_nulls(jsonb_build_object(
            'latest', NEW.id,
            'views', CASE WHEN v_views_at IS NOT NULL THEN NEW.id END,
            'reactions', CASE WHEN v_reactions_at IS NOT NULL THEN NEW.id END,
            'comments', CASE WHEN v_comments_at IS NOT NULL THEN NEW.id END,
            'shares', CASE WHEN v_shares_at IS NOT NULL THEN NEW.id END)),
        revision_id, transaction_timestamp()
    )
    ON CONFLICT (publication_id) DO UPDATE SET
        observed_at = greatest(current.observed_at, EXCLUDED.observed_at),
        quality = CASE WHEN EXCLUDED.observed_at >= current.observed_at THEN EXCLUDED.quality ELSE current.quality END,
        interval_uncertain = CASE WHEN EXCLUDED.observed_at >= current.observed_at THEN EXCLUDED.interval_uncertain ELSE current.interval_uncertain END,
        synthetic = CASE WHEN EXCLUDED.observed_at >= current.observed_at THEN EXCLUDED.synthetic ELSE current.synthetic END,
        history_completeness = EXCLUDED.history_completeness,

        views_count = CASE WHEN EXCLUDED.views_observed_at IS NOT NULL
                            AND EXCLUDED.views_observed_at >= coalesce(current.views_observed_at, '-infinity')
                           THEN EXCLUDED.views_count ELSE current.views_count END,
        views_observed_at = greatest(current.views_observed_at, EXCLUDED.views_observed_at),
        views_quality = CASE WHEN EXCLUDED.views_observed_at IS NOT NULL
                              AND EXCLUDED.views_observed_at >= coalesce(current.views_observed_at, '-infinity')
                             THEN EXCLUDED.views_quality ELSE current.views_quality END,

        reactions_count = CASE WHEN EXCLUDED.reactions_observed_at IS NOT NULL
                                AND EXCLUDED.reactions_observed_at >= coalesce(current.reactions_observed_at, '-infinity')
                               THEN EXCLUDED.reactions_count ELSE current.reactions_count END,
        reactions_observed_at = greatest(current.reactions_observed_at, EXCLUDED.reactions_observed_at),
        reactions_quality = CASE WHEN EXCLUDED.reactions_observed_at IS NOT NULL
                                  AND EXCLUDED.reactions_observed_at >= coalesce(current.reactions_observed_at, '-infinity')
                                 THEN EXCLUDED.reactions_quality ELSE current.reactions_quality END,

        comments_count = CASE WHEN EXCLUDED.comments_observed_at IS NOT NULL
                               AND EXCLUDED.comments_observed_at >= coalesce(current.comments_observed_at, '-infinity')
                              THEN EXCLUDED.comments_count ELSE current.comments_count END,
        comments_observed_at = greatest(current.comments_observed_at, EXCLUDED.comments_observed_at),
        comments_quality = CASE WHEN EXCLUDED.comments_observed_at IS NOT NULL
                                 AND EXCLUDED.comments_observed_at >= coalesce(current.comments_observed_at, '-infinity')
                                THEN EXCLUDED.comments_quality ELSE current.comments_quality END,

        shares_count = CASE WHEN EXCLUDED.shares_observed_at IS NOT NULL
                             AND EXCLUDED.shares_observed_at >= coalesce(current.shares_observed_at, '-infinity')
                            THEN EXCLUDED.shares_count ELSE current.shares_count END,
        shares_observed_at = greatest(current.shares_observed_at, EXCLUDED.shares_observed_at),
        shares_quality = CASE WHEN EXCLUDED.shares_observed_at IS NOT NULL
                               AND EXCLUDED.shares_observed_at >= coalesce(current.shares_observed_at, '-infinity')
                              THEN EXCLUDED.shares_quality ELSE current.shares_quality END,

        source_snapshot_refs = jsonb_strip_nulls(
            current.source_snapshot_refs || jsonb_build_object(
                'latest', CASE WHEN EXCLUDED.observed_at >= current.observed_at
                               THEN EXCLUDED.source_snapshot_refs->'latest' END,
                'views', CASE WHEN EXCLUDED.views_observed_at IS NOT NULL
                               AND EXCLUDED.views_observed_at >= coalesce(current.views_observed_at, '-infinity')
                              THEN EXCLUDED.source_snapshot_refs->'views' END,
                'reactions', CASE WHEN EXCLUDED.reactions_observed_at IS NOT NULL
                                   AND EXCLUDED.reactions_observed_at >= coalesce(current.reactions_observed_at, '-infinity')
                                  THEN EXCLUDED.source_snapshot_refs->'reactions' END,
                'comments', CASE WHEN EXCLUDED.comments_observed_at IS NOT NULL
                                  AND EXCLUDED.comments_observed_at >= coalesce(current.comments_observed_at, '-infinity')
                                 THEN EXCLUDED.source_snapshot_refs->'comments' END,
                'shares', CASE WHEN EXCLUDED.shares_observed_at IS NOT NULL
                                AND EXCLUDED.shares_observed_at >= coalesce(current.shares_observed_at, '-infinity')
                               THEN EXCLUDED.source_snapshot_refs->'shares' END
            )
        ),
        dataset_revision_id = EXCLUDED.dataset_revision_id,
        refreshed_at = EXCLUDED.refreshed_at;

    RETURN NULL;
END
$$;

ALTER TABLE analytics.overview_card_metrics
    ADD COLUMN IF NOT EXISTS previous_views_samples integer NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS previous_reactions_samples integer NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS previous_comments_samples integer NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS previous_shares_samples integer NOT NULL DEFAULT 0;

CREATE OR REPLACE FUNCTION ops_and_admin.prune_compact_collector_runtime(p_limit integer DEFAULT 1000)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
SET search_path TO 'pg_catalog', 'ingest', 'ops_and_admin'
SET lock_timeout TO '1s'
AS $$
DECLARE results bigint; states bigint; runs bigint; revisions bigint := 0; ref record; guards text := '';
BEGIN
 IF p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 1000 THEN
  RAISE EXCEPTION 'runtime expiry batch must be between 1 and 1000' USING ERRCODE = '22023';
 END IF;
 IF current_setting('mranked.deployment_profile', true) IS DISTINCT FROM 'b'
    OR NOT EXISTS (SELECT 1 FROM ops_and_admin.collector_working_set_seed WHERE completed_at IS NOT NULL) THEN
  RAISE EXCEPTION 'seeded compact collector profile required' USING ERRCODE = '55000';
 END IF;
 WITH expired AS (
  SELECT id FROM ingest.collection_account_result
   WHERE started_at < transaction_timestamp() - interval '31 days' AND completed_at IS NOT NULL
   ORDER BY started_at, id LIMIT p_limit FOR UPDATE SKIP LOCKED
 ) DELETE FROM ingest.collection_account_result r USING expired e WHERE r.id = e.id;
 GET DIAGNOSTICS results = ROW_COUNT;
 WITH expired AS (
  SELECT publication_id FROM ingest.publication_availability_state
   WHERE last_checked_at < transaction_timestamp() - interval '31 days'
   ORDER BY last_checked_at, publication_id LIMIT p_limit FOR UPDATE SKIP LOCKED
 ) DELETE FROM ingest.publication_availability_state s USING expired e WHERE s.publication_id = e.publication_id;
 GET DIAGNOSTICS states = ROW_COUNT;
 IF EXISTS (SELECT 1 FROM analytics.dataset_revision
             WHERE committed_at < transaction_timestamp() - interval '31 days' LIMIT 1) THEN
  revisions := ops_and_admin.purge_old_dataset_revisions(interval '31 days', p_limit);
 END IF;
 -- Включаем collection_account_result в FK-страж: её строки уже удаляются
 -- пачками по p_limit выше, поэтому collection_run не запускает неограниченный
 -- каскад на сотни тысяч дочерних строк под lock_timeout = 1s.
 FOR ref IN
  SELECT conrelid::regclass AS relation, a.attname AS column_name
  FROM pg_constraint c JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
  WHERE c.contype = 'f' AND c.conparentid = 0 AND c.confrelid = 'ingest.collection_run'::regclass
 LOOP
  guards := guards || format(' AND NOT EXISTS (SELECT 1 FROM %s ref WHERE ref.%I = r.id)', ref.relation, ref.column_name);
 END LOOP;
 EXECUTE 'WITH expired AS (SELECT r.id FROM ingest.collection_run r
  WHERE r.started_at < transaction_timestamp() - interval ''31 days'' AND r.completed_at IS NOT NULL'
  || guards || ' ORDER BY r.started_at, r.id LIMIT $1 FOR UPDATE OF r SKIP LOCKED)
  DELETE FROM ingest.collection_run r USING expired e WHERE r.id = e.id' USING p_limit;
 GET DIAGNOSTICS runs = ROW_COUNT;
 RETURN jsonb_build_object('account_results', results, 'stale_availability', states,
                           'unreferenced_runs', runs, 'unreferenced_revisions', revisions);
END $$;

-- Индексы из operations/sql/storage-indexes.sql — теперь в миграциях (IF NOT EXISTS).
CREATE INDEX IF NOT EXISTS outbox_event_delivered_gc_idx
    ON ops_and_admin.outbox_event (published_at, id) WHERE published_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS outbox_event_terminal_gc_idx
    ON ops_and_admin.outbox_event (terminal_at, id) WHERE terminal_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS raw_payload_external_ref_gc_idx
    ON ingest.raw_payload (external_ref, purge_after) WHERE external_ref IS NOT NULL;
CREATE INDEX IF NOT EXISTS institution_daily_metrics_revision_idx
    ON analytics.institution_daily_metrics (dataset_revision_id);
CREATE INDEX IF NOT EXISTS institution_monthly_metrics_revision_idx
    ON analytics.institution_monthly_metrics (dataset_revision_id);
CREATE INDEX IF NOT EXISTS institution_period_metrics_revision_idx
    ON analytics.institution_period_metrics (dataset_revision_id);
CREATE INDEX IF NOT EXISTS publication_latest_revision_idx
    ON analytics.publication_latest (dataset_revision_id);
CREATE INDEX IF NOT EXISTS comparison_cohort_revision_idx
    ON analytics.comparison_cohort (dataset_revision_id);

-- Ограничение неотрицательности discounted_views (0092 / AUD-050).
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conrelid = 'analytics.post_anomaly_state'::regclass
           AND conname = 'post_anomaly_state_discounted_views_check'
    ) THEN
        ALTER TABLE analytics.post_anomaly_state
            ADD CONSTRAINT post_anomaly_state_discounted_views_check
            CHECK (discounted_views IS NULL OR discounted_views >= 0);
    END IF;
END $$;

-- AUD-050: отзываем EXECUTE у PUBLIC для функций упакованной истории (0059/0066/0068/0070).
REVOKE ALL ON FUNCTION
    ingest.quality_code(ingest.observation_quality),
    ingest.quality_of(integer, integer),
    ingest.unpack_history(ingest.publication_metric_history, integer, integer),
    ingest.publication_points_between(uuid[], timestamptz, timestamptz),
    ingest.publication_point_at(uuid[], timestamptz),
    ingest.publication_point_by_id(uuid, date, bigint),
    ingest.publication_latest_point(uuid, date, boolean),
    ingest.publication_last_valid_at(uuid[], timestamptz),
    ingest.packed_last_valid_at(uuid[], timestamptz),
    ingest.packed_point_at(uuid[], timestamptz),
    ingest.packed_points_between(uuid[], timestamptz, timestamptz),
    ingest.packed_last_valid_at(uuid, timestamptz),
    ingest.packed_point_at(uuid, timestamptz),
    ingest.packed_points_between(uuid, timestamptz, timestamptz)
    FROM PUBLIC;

GRANT EXECUTE ON FUNCTION
    ingest.quality_code(ingest.observation_quality),
    ingest.quality_of(integer, integer),
    ingest.unpack_history(ingest.publication_metric_history, integer, integer),
    ingest.publication_points_between(uuid[], timestamptz, timestamptz),
    ingest.publication_point_at(uuid[], timestamptz),
    ingest.publication_point_by_id(uuid, date, bigint),
    ingest.publication_latest_point(uuid, date, boolean),
    ingest.publication_last_valid_at(uuid[], timestamptz),
    ingest.packed_last_valid_at(uuid[], timestamptz),
    ingest.packed_point_at(uuid[], timestamptz),
    ingest.packed_points_between(uuid[], timestamptz, timestamptz),
    ingest.packed_last_valid_at(uuid, timestamptz),
    ingest.packed_point_at(uuid, timestamptz),
    ingest.packed_points_between(uuid, timestamptz, timestamptz)
    TO maintenance, api_read, analytics_worker, collector_ingest;

COMMIT;
