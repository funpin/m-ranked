-- 0099 — раздельные оценки реакций/просмотров в эпизодах, аккаунтный вычет и пометка продвижения ВК
--
-- Разделение ответственности исключает гонки записи между воркером анализа поста
-- и ночным заданием account_tail_job без переписывания таблицы:
--   * episode_reactions, episode_views, promotion_kind, promotion_meta пишет
--     только воркер анализа поста (post_anomaly_state);
--   * account_discounted_reactions пишет только ночное задание по устойчивой
--     механической схеме аккаунта;
--   * существующая колонка discounted_views (0092) остаётся в прежней узкой
--     семантике (волны по стене и расцепленный всплеск) для совместимости с V1;
--   * discounted_reactions и discounted_views_full — обычные nullable-колонки
--     (без GENERATED ALWAYS ... STORED, чтобы не переписывать таблицу ~441 МБ
--     под AccessExclusiveLock); оба писателя поддерживают их атомарно при
--     INSERT/UPDATE как NULLIF(GREATEST(...), 0), с частичными индексами
--     (CONCURRENTLY вне транзакции).
--
-- Если построение индекса прервалось, остаётся нерабочий индекс, и IF NOT EXISTS
-- его не заменит: выполнить DROP INDEX CONCURRENTLY и создать индекс снова.
-- Откат: DROP INDEX CONCURRENTLY IF EXISTS analytics.post_anomaly_state_promotion_idx;
--        DROP INDEX CONCURRENTLY IF EXISTS analytics.post_anomaly_state_discounted_views_full_idx;
--        DROP INDEX CONCURRENTLY IF EXISTS analytics.post_anomaly_state_discounted_reactions_idx;
--        ALTER TABLE analytics.post_anomaly_state
--            DROP COLUMN IF EXISTS discounted_reactions,
--            DROP COLUMN IF EXISTS discounted_views_full,
--            DROP COLUMN IF EXISTS episode_reactions,
--            DROP COLUMN IF EXISTS episode_views,
--            DROP COLUMN IF EXISTS account_discounted_reactions,
--            DROP COLUMN IF EXISTS promotion_kind,
--            DROP COLUMN IF EXISTS promotion_meta;
BEGIN;
SET LOCAL lock_timeout = '5s';

-- Добавление nullable-колонок без значения по умолчанию меняет только каталог:
-- таблица не переписывается.
ALTER TABLE analytics.post_anomaly_state
    ADD COLUMN IF NOT EXISTS episode_reactions integer,
    ADD COLUMN IF NOT EXISTS episode_views integer,
    ADD COLUMN IF NOT EXISTS account_discounted_reactions integer,
    ADD COLUMN IF NOT EXISTS discounted_reactions integer,
    ADD COLUMN IF NOT EXISTS discounted_views_full integer,
    ADD COLUMN IF NOT EXISTS promotion_kind text,
    ADD COLUMN IF NOT EXISTS promotion_meta jsonb;

-- Новые колонки на существующих строках равны NULL; NOT VALID не сканирует таблицу
-- под AccessExclusiveLock. Валидация выполняется после COMMIT под ShareUpdateExclusiveLock.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conrelid = 'analytics.post_anomaly_state'::regclass
           AND conname = 'post_anomaly_state_episode_reactions_check'
    ) THEN
        ALTER TABLE analytics.post_anomaly_state
            ADD CONSTRAINT post_anomaly_state_episode_reactions_check
            CHECK (episode_reactions IS NULL OR episode_reactions >= 0) NOT VALID;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conrelid = 'analytics.post_anomaly_state'::regclass
           AND conname = 'post_anomaly_state_episode_views_check'
    ) THEN
        ALTER TABLE analytics.post_anomaly_state
            ADD CONSTRAINT post_anomaly_state_episode_views_check
            CHECK (episode_views IS NULL OR episode_views >= 0) NOT VALID;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conrelid = 'analytics.post_anomaly_state'::regclass
           AND conname = 'post_anomaly_state_account_discounted_reactions_check'
    ) THEN
        ALTER TABLE analytics.post_anomaly_state
            ADD CONSTRAINT post_anomaly_state_account_discounted_reactions_check
            CHECK (account_discounted_reactions IS NULL OR account_discounted_reactions >= 0) NOT VALID;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conrelid = 'analytics.post_anomaly_state'::regclass
           AND conname = 'post_anomaly_state_discounted_reactions_check'
    ) THEN
        ALTER TABLE analytics.post_anomaly_state
            ADD CONSTRAINT post_anomaly_state_discounted_reactions_check
            CHECK (discounted_reactions IS NULL OR discounted_reactions >= 0) NOT VALID;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conrelid = 'analytics.post_anomaly_state'::regclass
           AND conname = 'post_anomaly_state_discounted_views_full_check'
    ) THEN
        ALTER TABLE analytics.post_anomaly_state
            ADD CONSTRAINT post_anomaly_state_discounted_views_full_check
            CHECK (discounted_views_full IS NULL OR discounted_views_full >= 0) NOT VALID;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conrelid = 'analytics.post_anomaly_state'::regclass
           AND conname = 'post_anomaly_state_promotion_kind_check'
    ) THEN
        ALTER TABLE analytics.post_anomaly_state
            ADD CONSTRAINT post_anomaly_state_promotion_kind_check
            CHECK (promotion_kind IS NULL OR btrim(promotion_kind) <> ''::text) NOT VALID;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conrelid = 'analytics.post_anomaly_state'::regclass
           AND conname = 'post_anomaly_state_promotion_meta_check'
    ) THEN
        ALTER TABLE analytics.post_anomaly_state
            ADD CONSTRAINT post_anomaly_state_promotion_meta_check
            CHECK (promotion_meta IS NULL OR jsonb_typeof(promotion_meta) = 'object'::text) NOT VALID;
    END IF;
END $$;

COMMENT ON COLUMN analytics.post_anomaly_state.episode_reactions IS
  'Постовая оценка реакций в механических эпизодах анализа поста; пишет только воркер. Статистическая оценка, не доказательство искусственного происхождения (ADR-006).';
COMMENT ON COLUMN analytics.post_anomaly_state.episode_views IS
  'Постовая оценка просмотров в механических эпизодах анализа поста; пишет только воркер. Статистическая оценка, не доказательство искусственного происхождения (ADR-006).';
COMMENT ON COLUMN analytics.post_anomaly_state.account_discounted_reactions IS
  'Оценка избытка реакций по устойчивой механической схеме аккаунта; пишет только ночное задание account_tail_job. Статистическая оценка, не доказательство искусственного происхождения (ADR-006).';
COMMENT ON COLUMN analytics.post_anomaly_state.discounted_reactions IS
  'Итоговая оценка реакций в эпизодах и по схеме аккаунта (greatest(episode_reactions, account_discounted_reactions); NULL — нет оценки), поддерживается атомарно писателями. Статистическая оценка, не доказательство искусственного происхождения (ADR-006).';
COMMENT ON COLUMN analytics.post_anomaly_state.discounted_views_full IS
  'Полная оценка просмотров в эпизодах и волнах по стене (greatest(episode_views, discounted_views); NULL — нет оценки), поддерживается атомарно писателями. Статистическая оценка, не доказательство искусственного происхождения (ADR-006).';
COMMENT ON COLUMN analytics.post_anomaly_state.promotion_kind IS
  'Вид постового контекста продвижения или ленты ВК (staircase, late_start, live_burst); не повышает уровень аномалии. Счётчики не различают платное продвижение и рекомендации ленты (ADR-006, ADR-019).';
COMMENT ON COLUMN analytics.post_anomaly_state.promotion_meta IS
  'Параметры и пояснение постовой пометки продвижения или ленты ВК (summary, days, lateViews, stopped, reasons); контекст поста, а не признак искусственной активности (ADR-006, ADR-019).';

COMMIT;

-- Сбрасываем сессионный lock_timeout (например, 10s из deploy-release.sh):
-- VALIDATE CONSTRAINT (ShareUpdateExclusiveLock) и CREATE INDEX CONCURRENTLY
-- (VirtualXactLock) не блокируют трафик, но на долгом чтении с коротким
-- lock_timeout могли бы оборваться и оставить индекс в состоянии INVALID.
RESET lock_timeout;

-- Проверка новых ограничений без блокировки чтений/записей (ShareUpdateExclusiveLock).
ALTER TABLE analytics.post_anomaly_state
    VALIDATE CONSTRAINT post_anomaly_state_episode_reactions_check,
    VALIDATE CONSTRAINT post_anomaly_state_episode_views_check,
    VALIDATE CONSTRAINT post_anomaly_state_account_discounted_reactions_check,
    VALIDATE CONSTRAINT post_anomaly_state_discounted_reactions_check,
    VALIDATE CONSTRAINT post_anomaly_state_discounted_views_full_check,
    VALIDATE CONSTRAINT post_anomaly_state_promotion_kind_check,
    VALIDATE CONSTRAINT post_anomaly_state_promotion_meta_check;

-- Перенос прежних ненулевых значений discounted_views (0092) по узкому частичному
-- индексу post_anomaly_state_discounted_views_idx до построения индекса discounted_views_full.
UPDATE analytics.post_anomaly_state
   SET discounted_views_full = NULLIF(GREATEST(COALESCE(episode_views, 0), COALESCE(discounted_views, 0)), 0)
 WHERE discounted_views IS NOT NULL
   AND discounted_views_full IS DISTINCT FROM NULLIF(GREATEST(COALESCE(episode_views, 0), COALESCE(discounted_views, 0)), 0);

-- Построение частичных индексов вне транзакции (CONCURRENTLY), без блокировки воркера и API.
CREATE INDEX CONCURRENTLY IF NOT EXISTS post_anomaly_state_discounted_reactions_idx
    ON analytics.post_anomaly_state (publication_id) INCLUDE (discounted_reactions)
    WHERE discounted_reactions IS NOT NULL;

CREATE INDEX CONCURRENTLY IF NOT EXISTS post_anomaly_state_discounted_views_full_idx
    ON analytics.post_anomaly_state (publication_id) INCLUDE (discounted_views_full)
    WHERE discounted_views_full IS NOT NULL;

CREATE INDEX CONCURRENTLY IF NOT EXISTS post_anomaly_state_promotion_idx
    ON analytics.post_anomaly_state (publication_id)
    WHERE promotion_kind IS NOT NULL;
