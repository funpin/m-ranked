-- 0098 — выравнивание JIT ролей и прав владельцев функций (AUD-034, AUD-050).
-- deploy: manual
--
-- Применять от суперпользователя / владельца bootstrap-функций (как 0055 и 0077),
-- поскольку migration_owner имеет NOSUPERUSER NOCREATEROLE и не может выполнять
-- ALTER ROLE или выдавать права на функции, созданные mranked_bootstrap.
--
-- 1. Выдаём EXECUTE на ingest.capture_collector_working_state() роли
--    migration_owner (аналогично 0055 для track_publication_latest), чтобы
--    создание новой месячной партиции никогда не падало с permission denied.
-- 2. Отзываем PUBLIC у analytics.latest_dataset_revision() и задаём явный
--    search_path для ingest.reject_observation_mutation().
-- 3. Выключаем JIT для api_write_admin и analytics_worker в соответствии с
--    infra/postgres/init/001-create-roles.sh.
--
-- Откат:
--   ALTER ROLE api_write_admin RESET jit;
--   ALTER ROLE analytics_worker RESET jit;
--   REVOKE EXECUTE ON FUNCTION ingest.capture_collector_working_state() FROM migration_owner;
BEGIN;

GRANT EXECUTE ON FUNCTION ingest.capture_collector_working_state() TO migration_owner;

REVOKE ALL ON FUNCTION analytics.latest_dataset_revision() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION analytics.latest_dataset_revision()
    TO api_read, api_write_admin, analytics_worker, collector_ingest, maintenance;

ALTER FUNCTION ingest.reject_observation_mutation()
    SET search_path TO 'pg_catalog', 'ingest';

ALTER ROLE api_write_admin SET jit = off;
ALTER ROLE analytics_worker SET jit = off;

COMMIT;
