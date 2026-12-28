-- 0102 — покрывающий индекс покрытия сбора, оставшиеся FK-индексы ревизий
-- и совместимость collector_working_set_month_releasable с компактной БД Сервера 1.
--
-- 1. ingest.collection_account_result_account_time_cover_idx:
--    * Обеспечивает Index-Only Scan для details.COLLECTOR_COVERAGE на карточках
--      публикаций вместо чтения десятков тысяч страниц кучи.
-- 2. Оставшиеся 5 FK-индексов на analytics.dataset_revision(id):
--    * Устраняют последовательное сканирование при удалении старых ревизий в
--      ops_and_admin.purge_old_dataset_revisions (0042).
-- 3. ops_and_admin.collector_working_set_month_releasable:
--    * Проверяет наличие ingest.publication_metric_history через to_regclass(),
--      чтобы функция из 0096 работала одинаково на полном Сервере 2 и на
--      компактном Сервере 1 (без 0059).
--
-- Откат: индексы совместимы со старым кодом; для функции вернуть определение из 0096.
BEGIN;
SET LOCAL lock_timeout = '10s';

CREATE INDEX IF NOT EXISTS collection_account_result_account_time_cover_idx
    ON ingest.collection_account_result (platform_account_id, started_at DESC)
    INCLUDE (completed_at, status);

CREATE INDEX IF NOT EXISTS rating_run_revision_idx
    ON rating.rating_run (dataset_revision_id);
CREATE INDEX IF NOT EXISTS publication_analysis_attempt_revision_idx
    ON analytics.publication_analysis_attempt (source_dataset_revision_id);
CREATE INDEX IF NOT EXISTS publication_analysis_state_revision_idx
    ON analytics.publication_analysis_state (source_dataset_revision_id);
CREATE INDEX IF NOT EXISTS institution_metric_aggregate_revision_idx
    ON analytics.institution_metric_aggregate (dataset_revision_id);
CREATE INDEX IF NOT EXISTS anomaly_event_revision_idx
    ON analytics.anomaly_event (dataset_revision_id);

CREATE OR REPLACE FUNCTION ops_and_admin.collector_working_set_month_releasable(
    p_month date,
    p_track_hours integer
) RETURNS boolean
    LANGUAGE plpgsql STABLE SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'ingest', 'ops_and_admin'
    SET "TimeZone" TO 'UTC'
    AS $$
DECLARE
    month_end timestamptz;
    newest timestamptz;
    acknowledged timestamptz;
    pending timestamptz;
    has_packed boolean := false;
BEGIN
    IF p_month IS NULL OR p_month <> date_trunc('month', p_month)::date THEN
        RAISE EXCEPTION 'canonical month required' USING ERRCODE = '22023';
    END IF;
    IF p_track_hours IS NULL OR p_track_hours < 720 THEN
        RAISE EXCEPTION 'tracking window must be at least 720 hours' USING ERRCODE = '22023';
    END IF;
    -- Только сборочный хост Сервера 1 (неподделываемый маркер, недоступный на запись collector_ingest).
    IF NOT EXISTS (SELECT 1 FROM ops_and_admin.collector_working_set_seed WHERE completed_at IS NOT NULL) THEN
        RETURN false;
    END IF;
    -- Упакованная история живёт на Сервере 2; месяц с историей никогда не сбрасывается как рабочий набор.
    -- Динамическая проверка через to_regclass сохраняет совместимость с компактной БД Сервера 1 без 0059.
    IF to_regclass('ingest.publication_metric_history') IS NOT NULL THEN
        EXECUTE 'SELECT EXISTS (SELECT 1 FROM ingest.publication_metric_history WHERE published_month = $1 LIMIT 1)'
           INTO has_packed
          USING p_month;
        IF has_packed THEN
            RETURN false;
        END IF;
    END IF;

    month_end := ((p_month + interval '1 month')::date)::timestamptz;
    IF transaction_timestamp() < month_end + make_interval(hours => p_track_hours) THEN
        RETURN false;
    END IF;

    SELECT max(created_at) INTO newest
      FROM ingest.publication_metric_snapshot
     WHERE published_month = p_month;

    -- Требуется положительное доказательство доставки даже для пустой партиции.
    SELECT max(created_at) INTO acknowledged
      FROM ops_and_admin.transfer_outbox
     WHERE state = 'acknowledged';
    IF acknowledged IS NULL THEN
        RETURN false;
    END IF;
    IF newest IS NOT NULL AND acknowledged < newest THEN
        RETURN false;
    END IF;

    SELECT min(created_at) INTO pending
      FROM ops_and_admin.transfer_outbox
     WHERE state <> 'acknowledged';
    IF newest IS NULL THEN
        RETURN pending IS NULL;
    END IF;
    RETURN pending IS NULL OR pending > newest;
END $$;

REVOKE ALL ON FUNCTION ops_and_admin.collector_working_set_month_releasable(date, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops_and_admin.collector_working_set_month_releasable(date, integer) TO collector_ingest;

COMMIT;
