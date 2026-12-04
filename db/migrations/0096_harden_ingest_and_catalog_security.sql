-- 0096 — закрытие обходов в SECURITY DEFINER-функциях приёма и каталога (AUD-001, AUD-002, AUD-003, AUD-027, AUD-028).
--
-- 1. ingest.prepare_immutable_publication_snapshot (AUD-001, AUD-028):
--    * В SECURITY DEFINER-функции current_user всегда равен владельцу таблицы,
--      поэтому проверка current_user = relowner из 0063 срабатывала для любой
--      сессии с SET LOCAL ingest.restore = 'on'. Проверяем session_user
--      (владелец таблицы или роль maintenance).
--    * Вставка позднего замера с новым sampling_bucket (observed_at <=
--      packed_through) раньше не выставляла late_rows = true, из-за чего
--      быстрые читатели (0066, refresh-overview-card-metrics.sql) пропускали
--      упакованную историю. Также сверяем metric_evidence при проверке повтора.
-- 2. ops_and_admin.collector_working_set_month_releasable / drop_collector_working_set_month (AUD-002):
--    * Требуем неизменяемый маркер сборочного хоста Сервера 1
--      (ops_and_admin.collector_working_set_seed с completed_at IS NOT NULL),
--      порог p_track_hours >= 720, явный TimeZone = 'UTC', запрет удаления
--      месяцев с упакованной историей и проверку releasable строго после
--      захвата advisory- и ACCESS EXCLUSIVE-блокировок (устранение TOCTOU).
-- 3. catalog.apply_catalog_sync (AUD-003):
--    * Разрешаем выполнение только на сборочном хосте Сервера 1 (при наличии
--      заполненного collector_working_set_seed); на Сервере 2 вызов под
--      outbox_worker отвергается с 42501.
-- 4. Принцип минимальных привилегий для collector_ingest на таблицах хранилища (AUD-027):
--    * Ограничиваем UPDATE на server_node колонками heartbeat/отчёта,
--      UPDATE на storage_replica — колонками состояния передачи, и отзываем
--      DELETE на server_node_sample (удаление старых точек ведёт maintenance).
--
-- Откат: вернуть определения функций из 0063, 0032, 0082 и права из 0057.
BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE OR REPLACE FUNCTION ingest.prepare_immutable_publication_snapshot() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'ingest', 'ops_and_admin'
    AS $$
DECLARE
 previous ingest.publication_metric_snapshot%ROWTYPE;
 packed record;
 packed_sequence bigint;
 packed_id bigint;
 hot_sequence bigint;
 history_packed_through timestamptz;
 raw_evidence jsonb;
 new_evidence jsonb;
BEGIN
 NEW.ingested_xid := pg_current_xact_id();
 PERFORM ops_and_admin.assert_publication_partition_writable(NEW.published_month);
 -- Восстановление из холодного архива (0063): внутри SECURITY DEFINER
 -- current_user всегда владелец функции, поэтому проверяем вызывающую
 -- сессию session_user (владелец таблицы или член maintenance).
 IF current_setting('ingest.restore', true) = 'on'
    AND (
        session_user = (SELECT pg_get_userbyid(relowner) FROM pg_class
                         WHERE oid = 'ingest.publication_metric_snapshot'::regclass)
        OR pg_has_role(session_user, 'maintenance', 'member')
    ) THEN
   RETURN NEW;
 END IF;
 PERFORM pg_advisory_xact_lock(hashtextextended('observation:'||NEW.published_month::text||':'||NEW.publication_id::text||':'||NEW.sampling_bucket::text, 0));
 NEW.views_quality := coalesce(NEW.views_quality, NEW.quality);
 NEW.reactions_quality := coalesce(NEW.reactions_quality, NEW.quality);
 NEW.comments_quality := coalesce(NEW.comments_quality, NEW.quality);
 NEW.shares_quality := coalesce(NEW.shares_quality, NEW.quality);
 SELECT * INTO previous FROM ingest.publication_metric_snapshot
  WHERE published_month = NEW.published_month AND publication_id = NEW.publication_id
   AND sampling_bucket = NEW.sampling_bucket AND source_fingerprint = NEW.source_fingerprint;
 IF FOUND THEN
   previous.metric_evidence := coalesce(previous.metric_evidence, (SELECT payload FROM ingest.metric_evidence_dictionary WHERE id = previous.metric_evidence_id));
   IF (to_jsonb(previous) - ARRAY['id','created_at','collection_run_id','correction_sequence','supersedes_snapshot_id','correction_reason','ingested_xid','metric_evidence_id'])
    IS DISTINCT FROM (to_jsonb(NEW) - ARRAY['id','created_at','collection_run_id','correction_sequence','supersedes_snapshot_id','correction_reason','ingested_xid','metric_evidence_id']) THEN
     RAISE EXCEPTION 'fingerprint reused for different observation' USING ERRCODE = '23505';
   END IF;
   RETURN NULL;
 END IF;

 SELECT h.packed_through INTO history_packed_through
   FROM ingest.publication_metric_history h
  WHERE h.publication_id = NEW.publication_id;
 IF FOUND AND (NEW.observed_at <= history_packed_through OR NEW.observed_at < transaction_timestamp() - interval '1 day') THEN
   PERFORM pg_advisory_xact_lock(hashtextextended('metric-history:'||NEW.publication_id::text, 0));
   raw_evidence := coalesce(NEW.metric_evidence,
                            (SELECT payload FROM ingest.metric_evidence_dictionary WHERE id = NEW.metric_evidence_id));
   new_evidence := raw_evidence - 'reaction_breakdown';
   SELECT bool_or(p.observed_at = NEW.observed_at AND p.views_count IS NOT DISTINCT FROM NEW.views_count
                  AND p.reactions_count IS NOT DISTINCT FROM NEW.reactions_count
                  AND p.comments_count IS NOT DISTINCT FROM NEW.comments_count
                  AND p.shares_count IS NOT DISTINCT FROM NEW.shares_count
                  AND p.quality = NEW.quality AND p.views_quality = NEW.views_quality
                  AND p.reactions_quality = NEW.reactions_quality AND p.comments_quality = NEW.comments_quality
                  AND p.shares_quality = NEW.shares_quality AND p.synthetic = NEW.synthetic
                  AND p.interval_uncertain = NEW.interval_uncertain
                  AND (p.metric_evidence - 'reaction_breakdown') IS NOT DISTINCT FROM new_evidence
                  AND (NOT coalesce(raw_evidence ? 'reaction_breakdown', false)
                       OR p.reaction_breakdown IS NOT DISTINCT FROM (raw_evidence -> 'reaction_breakdown'))) AS replay,
          max(p.correction_sequence) AS top
     INTO packed
     FROM ingest.publication_metric_point p
    WHERE p.packed AND p.publication_id = NEW.publication_id AND p.published_month = NEW.published_month
      AND p.sampling_bucket = NEW.sampling_bucket;
   IF packed.replay THEN
     RETURN NULL;
   END IF;
   IF packed.top IS NOT NULL THEN
     SELECT p.id INTO packed_id FROM ingest.publication_metric_point p
      WHERE p.packed AND p.publication_id = NEW.publication_id AND p.published_month = NEW.published_month
        AND p.sampling_bucket = NEW.sampling_bucket AND p.correction_sequence = packed.top;
     packed_sequence := packed.top;
   END IF;
   IF packed.top IS NOT NULL OR NEW.observed_at <= history_packed_through THEN
     UPDATE ingest.publication_metric_history
        SET late_rows = true
      WHERE publication_id = NEW.publication_id AND NOT late_rows;
   END IF;
 END IF;

 SELECT * INTO previous FROM ingest.publication_metric_snapshot
  WHERE published_month = NEW.published_month AND publication_id = NEW.publication_id
   AND sampling_bucket = NEW.sampling_bucket ORDER BY correction_sequence DESC LIMIT 1;
 hot_sequence := CASE WHEN FOUND THEN previous.correction_sequence END;
 IF packed_sequence IS NOT NULL AND (hot_sequence IS NULL OR packed_sequence > hot_sequence) THEN
   NEW.correction_sequence := packed_sequence + 1;
   NEW.supersedes_snapshot_id := packed_id;
 ELSE
   NEW.correction_sequence := CASE WHEN hot_sequence IS NOT NULL THEN hot_sequence + 1 ELSE 0 END;
   NEW.supersedes_snapshot_id := previous.id;
 END IF;
 NEW.correction_reason := CASE WHEN NEW.supersedes_snapshot_id IS NOT NULL
                               THEN coalesce(nullif(btrim(NEW.correction_reason), ''), 'provider_payload_changed') END;
 RETURN NEW;
END $$;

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
    IF EXISTS (SELECT 1 FROM ingest.publication_metric_history WHERE published_month = p_month LIMIT 1) THEN
        RETURN false;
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

CREATE OR REPLACE FUNCTION ops_and_admin.drop_collector_working_set_month(
    p_month date,
    p_track_hours integer
) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'ingest', 'ops_and_admin'
    SET lock_timeout TO '10s'
    SET "TimeZone" TO 'UTC'
    AS $$
DECLARE
    fence text;
    suffix text := to_char(p_month, 'YYYY_MM');
BEGIN
    IF coalesce(nullif(current_setting('mranked.deployment_profile', true), ''), 'a') <> 'b'
       OR NOT EXISTS (SELECT 1 FROM ops_and_admin.collector_working_set_seed WHERE completed_at IS NOT NULL) THEN
        RAISE EXCEPTION 'seeded collector working set retention requires deployment profile b'
            USING ERRCODE = '55000';
    END IF;
    IF p_month IS NULL OR p_month <> date_trunc('month', p_month)::date THEN
        RAISE EXCEPTION 'canonical month required' USING ERRCODE = '22023';
    END IF;
    IF p_track_hours IS NULL OR p_track_hours < 720 THEN
        RAISE EXCEPTION 'tracking window must be at least 720 hours' USING ERRCODE = '22023';
    END IF;

    -- Все проверки выполняются под advisory- и ACCESS EXCLUSIVE-блокировками (без TOCTOU).
    PERFORM pg_advisory_xact_lock(
        hashtextextended('observation-partition:' || p_month::text, 0)
    );
    SELECT state INTO fence
      FROM ops_and_admin.publication_partition_fence
     WHERE published_month = p_month
       FOR UPDATE;
    IF fence IS NOT NULL AND fence <> 'active' THEN
        RAISE EXCEPTION 'partition is owned by the cold archive' USING ERRCODE = '55000';
    END IF;

    IF to_regclass('ingest.publication_metric_snapshot_' || suffix) IS NULL THEN
        RETURN false;
    END IF;

    LOCK TABLE ingest.publication_metric_snapshot, ingest.reaction_breakdown
        IN ACCESS EXCLUSIVE MODE;
    IF NOT ops_and_admin.collector_working_set_month_releasable(p_month, p_track_hours) THEN
        RAISE EXCEPTION 'month is still tracked or not fully acknowledged'
            USING ERRCODE = '55000';
    END IF;

    IF to_regclass('ingest.reaction_breakdown_' || suffix) IS NOT NULL THEN
        EXECUTE format('DROP TABLE ingest.%I', 'reaction_breakdown_' || suffix);
    END IF;
    EXECUTE format(
        'ALTER TABLE ingest.publication_metric_snapshot DETACH PARTITION ingest.%I',
        'publication_metric_snapshot_' || suffix
    );
    EXECUTE format('DROP TABLE ingest.%I', 'publication_metric_snapshot_' || suffix);
    RETURN true;
END $$;

CREATE OR REPLACE FUNCTION catalog.apply_catalog_sync(p_snapshot jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog', 'catalog', 'ops_and_admin'
    SET lock_timeout TO '5s'
    SET statement_timeout TO '60s'
    AS $$
DECLARE
    result jsonb := '{}'::jsonb;
    changed integer;
    key text;
    account_id uuid;
    version record;
BEGIN
    IF NOT pg_has_role(session_user, 'outbox_worker', 'member') THEN
        RAISE EXCEPTION 'apply_catalog_sync is for the transfer sender only' USING ERRCODE = '42501';
    END IF;
    -- Применять снимок справочника допустимо только на сборочном хосте Сервера 1.
    -- На Сервере 2 outbox_worker обслуживает очередь сброса кэша и не имеет права
    -- переписывать каталог в обход ops_and_admin.catalog_command и audit_log.
    IF NOT EXISTS (SELECT 1 FROM ops_and_admin.collector_working_set_seed WHERE completed_at IS NOT NULL) THEN
        RAISE EXCEPTION 'apply_catalog_sync is allowed on a seeded collector host only' USING ERRCODE = '42501';
    END IF;
    IF jsonb_typeof(p_snapshot) IS DISTINCT FROM 'object' OR p_snapshot->'version' IS DISTINCT FROM '1'::jsonb THEN
        RAISE EXCEPTION 'unsupported catalog snapshot' USING ERRCODE = '22023';
    END IF;
    FOREACH key IN ARRAY ARRAY['institutions', 'institutionExternalIds', 'accounts', 'aliases',
                               'identityHistory', 'externalIdentities'] LOOP
        IF jsonb_typeof(p_snapshot->key) IS DISTINCT FROM 'array' THEN
            RAISE EXCEPTION 'catalog snapshot lacks %', key USING ERRCODE = '22023';
        END IF;
    END LOOP;
    IF jsonb_array_length(p_snapshot->'institutions') = 0 OR jsonb_array_length(p_snapshot->'accounts') = 0 THEN
        RAISE EXCEPTION 'catalog snapshot is empty' USING ERRCODE = '22023';
    END IF;

    PERFORM pg_advisory_xact_lock(hashtextextended('catalog-sync', 0));

    FOR account_id IN
        SELECT target.id FROM (
            SELECT incoming.id FROM jsonb_populate_recordset(NULL::catalog.platform_account, p_snapshot->'accounts') incoming
              JOIN catalog.platform_account current ON current.id = incoming.id
             WHERE (current.institution_id, current.access_mode, current.enabled, current.deleted_at)
                   IS DISTINCT FROM (incoming.institution_id, incoming.access_mode, incoming.enabled, incoming.deleted_at)
            UNION
            SELECT incoming.platform_account_id FROM jsonb_populate_recordset(NULL::catalog.account_identity_history, p_snapshot->'identityHistory') incoming
             WHERE NOT EXISTS (
                   SELECT 1 FROM catalog.account_identity_history known_row
                    WHERE known_row.platform_account_id = incoming.platform_account_id
                      AND (known_row.valid_from >= incoming.valid_from OR known_row.valid_to > incoming.valid_from))
            UNION
            SELECT incoming.platform_account_id FROM jsonb_populate_recordset(NULL::catalog.account_external_identity, p_snapshot->'externalIdentities') incoming
             WHERE NOT EXISTS (
                   SELECT 1 FROM catalog.account_external_identity known_row
                    WHERE known_row.platform_account_id = incoming.platform_account_id
                      AND known_row.identity_namespace = incoming.identity_namespace
                      AND (known_row.valid_from >= incoming.valid_from OR known_row.valid_to > incoming.valid_from))
        ) target ORDER BY target.id
    LOOP
        PERFORM pg_advisory_xact_lock(hashtextextended('account-identity:' || account_id::text, 0));
    END LOOP;

    UPDATE catalog.institution current
       SET canonical_name = incoming.canonical_name, short_name = incoming.short_name,
           status = incoming.status, created_at = incoming.created_at, updated_at = incoming.updated_at,
           row_version = incoming.row_version, deleted_at = incoming.deleted_at
      FROM jsonb_populate_recordset(NULL::catalog.institution, p_snapshot->'institutions') incoming
     WHERE current.id = incoming.id
       AND (current.canonical_name, current.short_name, current.status, current.created_at,
            current.updated_at, current.row_version, current.deleted_at)
           IS DISTINCT FROM (incoming.canonical_name, incoming.short_name, incoming.status, incoming.created_at,
                             incoming.updated_at, incoming.row_version, incoming.deleted_at);
    GET DIAGNOSTICS changed = ROW_COUNT;
    result := result || jsonb_build_object('institutionsUpdated', changed);
    INSERT INTO catalog.institution(id, canonical_name, short_name, status, created_at, updated_at, row_version, deleted_at)
    SELECT id, canonical_name, short_name, status, created_at, updated_at, row_version, deleted_at
      FROM jsonb_populate_recordset(NULL::catalog.institution, p_snapshot->'institutions')
    ON CONFLICT (id) DO NOTHING;
    GET DIAGNOSTICS changed = ROW_COUNT;
    result := result || jsonb_build_object('institutionsInserted', changed);

    DELETE FROM catalog.institution_external_id current
     WHERE NOT EXISTS (
           SELECT 1 FROM jsonb_populate_recordset(NULL::catalog.institution_external_id,
                                                  p_snapshot->'institutionExternalIds') incoming
            WHERE incoming.id = current.id);
    GET DIAGNOSTICS changed = ROW_COUNT;
    result := result || jsonb_build_object('institutionExternalIdsDeleted', changed);
    UPDATE catalog.institution_external_id current
       SET institution_id = incoming.institution_id, namespace = incoming.namespace,
           external_id = incoming.external_id, valid_from = incoming.valid_from,
           valid_to = incoming.valid_to, verified_at = incoming.verified_at
      FROM jsonb_populate_recordset(NULL::catalog.institution_external_id, p_snapshot->'institutionExternalIds') incoming
     WHERE current.id = incoming.id
       AND (current.institution_id, current.namespace, current.external_id, current.valid_from,
            current.valid_to, current.verified_at)
           IS DISTINCT FROM (incoming.institution_id, incoming.namespace, incoming.external_id, incoming.valid_from,
                             incoming.valid_to, incoming.verified_at);
    GET DIAGNOSTICS changed = ROW_COUNT;
    result := result || jsonb_build_object('institutionExternalIdsUpdated', changed);
    INSERT INTO catalog.institution_external_id(id, institution_id, namespace, external_id, valid_from, valid_to, verified_at)
    SELECT id, institution_id, namespace, external_id, valid_from, valid_to, verified_at
      FROM jsonb_populate_recordset(NULL::catalog.institution_external_id, p_snapshot->'institutionExternalIds')
    ON CONFLICT (id) DO NOTHING;
    GET DIAGNOSTICS changed = ROW_COUNT;
    result := result || jsonb_build_object('institutionExternalIdsInserted', changed);

    UPDATE catalog.platform_account current
       SET institution_id = incoming.institution_id, access_mode = incoming.access_mode,
           enabled = incoming.enabled, deleted_at = incoming.deleted_at,
           updated_at = greatest(current.updated_at, incoming.updated_at),
           row_version = current.row_version + 1
      FROM jsonb_populate_recordset(NULL::catalog.platform_account, p_snapshot->'accounts') incoming
     WHERE current.id = incoming.id
       AND (current.institution_id, current.access_mode, current.enabled, current.deleted_at)
           IS DISTINCT FROM (incoming.institution_id, incoming.access_mode, incoming.enabled, incoming.deleted_at);
    GET DIAGNOSTICS changed = ROW_COUNT;
    result := result || jsonb_build_object('accountsUpdated', changed);
    INSERT INTO catalog.platform_account(id, institution_id, platform, canonical_external_id, current_username,
           current_title, current_url, access_mode, enabled, created_at, updated_at, row_version, deleted_at)
    SELECT id, institution_id, platform, canonical_external_id, current_username,
           current_title, current_url, access_mode, enabled, created_at, updated_at, row_version, deleted_at
      FROM jsonb_populate_recordset(NULL::catalog.platform_account, p_snapshot->'accounts')
    ON CONFLICT DO NOTHING;
    GET DIAGNOSTICS changed = ROW_COUNT;
    result := result || jsonb_build_object('accountsInserted', changed);
    SELECT count(*) INTO changed FROM jsonb_populate_recordset(NULL::catalog.platform_account, p_snapshot->'accounts') incoming
     WHERE NOT EXISTS (SELECT 1 FROM catalog.platform_account current WHERE current.id = incoming.id);
    result := result || jsonb_build_object('accountConflicts', changed);

    INSERT INTO catalog.legacy_entity_alias(entity_type, legacy_id, target_uuid, legacy_route, source_hash, created_at)
    SELECT entity_type, legacy_id, target_uuid, legacy_route, source_hash, created_at
      FROM jsonb_populate_recordset(NULL::catalog.legacy_entity_alias, p_snapshot->'aliases')
     WHERE entity_type IN ('institutions', 'channels', 'platform_accounts')
    ON CONFLICT DO NOTHING;
    GET DIAGNOSTICS changed = ROW_COUNT;
    result := result || jsonb_build_object('aliasesInserted', changed);

    changed := 0;
    FOR version IN
        SELECT incoming.* FROM jsonb_populate_recordset(NULL::catalog.account_identity_history, p_snapshot->'identityHistory') incoming
          JOIN catalog.platform_account account ON account.id = incoming.platform_account_id
         ORDER BY incoming.platform_account_id, incoming.valid_from
    LOOP
        CONTINUE WHEN EXISTS (
            SELECT 1 FROM catalog.account_identity_history known_row
             WHERE known_row.platform_account_id = version.platform_account_id
               AND (known_row.valid_from >= version.valid_from OR known_row.valid_to > version.valid_from));
        UPDATE catalog.account_identity_history SET valid_to = version.valid_from
         WHERE platform_account_id = version.platform_account_id AND valid_to IS NULL;
        INSERT INTO catalog.account_identity_history(platform_account_id, username, title, url, valid_from, valid_to)
        VALUES (version.platform_account_id, version.username, version.title, version.url,
                version.valid_from, version.valid_to);
        IF version.valid_to IS NULL THEN
            UPDATE catalog.platform_account
               SET current_username = version.username, current_title = version.title,
                   current_url = version.url, updated_at = greatest(updated_at, version.valid_from),
                   row_version = row_version + 1
             WHERE id = version.platform_account_id
               AND (current_username, current_title, current_url)
                   IS DISTINCT FROM (version.username, version.title, version.url);
        END IF;
        changed := changed + 1;
    END LOOP;
    result := result || jsonb_build_object('identityVersionsInserted', changed);

    changed := 0;
    FOR version IN
        SELECT incoming.* FROM jsonb_populate_recordset(NULL::catalog.account_external_identity, p_snapshot->'externalIdentities') incoming
          JOIN catalog.platform_account account ON account.id = incoming.platform_account_id
         ORDER BY incoming.platform_account_id, incoming.identity_namespace, incoming.valid_from
    LOOP
        CONTINUE WHEN EXISTS (
            SELECT 1 FROM catalog.account_external_identity known_row
             WHERE known_row.platform_account_id = version.platform_account_id
               AND known_row.identity_namespace = version.identity_namespace
               AND (known_row.valid_from >= version.valid_from OR known_row.valid_to > version.valid_from));
        UPDATE catalog.account_external_identity SET valid_to = version.valid_from
         WHERE platform_account_id = version.platform_account_id
           AND identity_namespace = version.identity_namespace AND valid_to IS NULL;
        INSERT INTO catalog.account_external_identity(platform_account_id, identity_namespace, external_id,
               valid_from, valid_to, verified_at)
        VALUES (version.platform_account_id, version.identity_namespace, version.external_id,
                version.valid_from, version.valid_to, version.verified_at);
        changed := changed + 1;
    END LOOP;
    result := result || jsonb_build_object('externalIdentitiesInserted', changed);

    RETURN result;
END
$$;

-- AUD-027: сужаем права collector_ingest на таблицах узлов и реплик.
REVOKE UPDATE ON TABLE ops_and_admin.server_node FROM collector_ingest;
GRANT UPDATE (last_seen_at, agent_version, report) ON TABLE ops_and_admin.server_node TO collector_ingest;
REVOKE DELETE ON TABLE ops_and_admin.server_node_sample FROM collector_ingest;
REVOKE UPDATE ON TABLE ops_and_admin.storage_replica FROM collector_ingest;
GRANT UPDATE (state, error, bytes_done, verified_at, attempts, updated_at) ON TABLE ops_and_admin.storage_replica TO collector_ingest;

COMMIT;
