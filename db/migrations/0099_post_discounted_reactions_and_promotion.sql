-- 0099 — раздельные оценки реакций/просмотров в эпизодах, аккаунтный вычет и пометка продвижения ВК
--
-- Разделение ответственности исключает гонки записи между воркером анализа поста
-- и ночным заданием account_tail_job:
--   * episode_reactions, episode_views, promotion_kind, promotion_meta пишет
--     только воркер анализа поста (post_anomaly_state);
--   * account_discounted_reactions пишет только ночное задание по устойчивой
--     механической схеме аккаунта;
--   * существующая колонка discounted_views (0092) остаётся в прежней узкой
--     семантике (волны по стене и расцепленный всплеск) для совместимости с V1;
--   * discounted_reactions и discounted_views_full вычисляются автоматически как
--     наибольшее из постовой и аккаунтной оценок (NULL, если обе нули/отсутствуют),
--     с частичными индексами только на непустые строки.
--
-- Откат: DROP INDEX IF EXISTS analytics.post_anomaly_state_promotion_idx;
--        DROP INDEX IF EXISTS analytics.post_anomaly_state_discounted_views_full_idx;
--        DROP INDEX IF EXISTS analytics.post_anomaly_state_discounted_reactions_idx;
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

ALTER TABLE analytics.post_anomaly_state
    ADD COLUMN IF NOT EXISTS episode_reactions integer,
    ADD COLUMN IF NOT EXISTS episode_views integer,
    ADD COLUMN IF NOT EXISTS account_discounted_reactions integer,
    ADD COLUMN IF NOT EXISTS promotion_kind text,
    ADD COLUMN IF NOT EXISTS promotion_meta jsonb;

ALTER TABLE analytics.post_anomaly_state
    ADD COLUMN IF NOT EXISTS discounted_reactions integer GENERATED ALWAYS AS (
        NULLIF(GREATEST(COALESCE(episode_reactions, 0), COALESCE(account_discounted_reactions, 0)), 0)
    ) STORED,
    ADD COLUMN IF NOT EXISTS discounted_views_full integer GENERATED ALWAYS AS (
        NULLIF(GREATEST(COALESCE(episode_views, 0), COALESCE(discounted_views, 0)), 0)
    ) STORED;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conrelid = 'analytics.post_anomaly_state'::regclass
           AND conname = 'post_anomaly_state_episode_reactions_check'
    ) THEN
        ALTER TABLE analytics.post_anomaly_state
            ADD CONSTRAINT post_anomaly_state_episode_reactions_check
            CHECK (episode_reactions IS NULL OR episode_reactions >= 0);
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conrelid = 'analytics.post_anomaly_state'::regclass
           AND conname = 'post_anomaly_state_episode_views_check'
    ) THEN
        ALTER TABLE analytics.post_anomaly_state
            ADD CONSTRAINT post_anomaly_state_episode_views_check
            CHECK (episode_views IS NULL OR episode_views >= 0);
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conrelid = 'analytics.post_anomaly_state'::regclass
           AND conname = 'post_anomaly_state_account_discounted_reactions_check'
    ) THEN
        ALTER TABLE analytics.post_anomaly_state
            ADD CONSTRAINT post_anomaly_state_account_discounted_reactions_check
            CHECK (account_discounted_reactions IS NULL OR account_discounted_reactions >= 0);
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conrelid = 'analytics.post_anomaly_state'::regclass
           AND conname = 'post_anomaly_state_promotion_kind_check'
    ) THEN
        ALTER TABLE analytics.post_anomaly_state
            ADD CONSTRAINT post_anomaly_state_promotion_kind_check
            CHECK (promotion_kind IS NULL OR btrim(promotion_kind) <> ''::text);
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conrelid = 'analytics.post_anomaly_state'::regclass
           AND conname = 'post_anomaly_state_promotion_meta_check'
    ) THEN
        ALTER TABLE analytics.post_anomaly_state
            ADD CONSTRAINT post_anomaly_state_promotion_meta_check
            CHECK (promotion_meta IS NULL OR jsonb_typeof(promotion_meta) = 'object'::text);
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS post_anomaly_state_discounted_reactions_idx
    ON analytics.post_anomaly_state (publication_id) INCLUDE (discounted_reactions)
    WHERE discounted_reactions IS NOT NULL;

CREATE INDEX IF NOT EXISTS post_anomaly_state_discounted_views_full_idx
    ON analytics.post_anomaly_state (publication_id) INCLUDE (discounted_views_full)
    WHERE discounted_views_full IS NOT NULL;

CREATE INDEX IF NOT EXISTS post_anomaly_state_promotion_idx
    ON analytics.post_anomaly_state (publication_id)
    WHERE promotion_kind IS NOT NULL;

COMMENT ON COLUMN analytics.post_anomaly_state.episode_reactions IS
  'Постовая оценка реакций в механических эпизодах анализа поста; пишет только воркер. Статистическая оценка, не доказательство искусственного происхождения (ADR-006).';
COMMENT ON COLUMN analytics.post_anomaly_state.episode_views IS
  'Постовая оценка просмотров в механических эпизодах анализа поста; пишет только воркер. Статистическая оценка, не доказательство искусственного происхождения (ADR-006).';
COMMENT ON COLUMN analytics.post_anomaly_state.account_discounted_reactions IS
  'Оценка избытка реакций по устойчивой механической схеме аккаунта; пишет только ночное задание account_tail_job. Статистическая оценка, не доказательство искусственного происхождения (ADR-006).';
COMMENT ON COLUMN analytics.post_anomaly_state.discounted_reactions IS
  'Итоговая оценка реакций в эпизодах и по схеме аккаунта (greatest(episode_reactions, account_discounted_reactions); NULL — нет оценки). Статистическая оценка, не доказательство искусственного происхождения (ADR-006).';
COMMENT ON COLUMN analytics.post_anomaly_state.discounted_views_full IS
  'Полная оценка просмотров в эпизодах и волнах по стене (greatest(episode_views, discounted_views); NULL — нет оценки). Статистическая оценка, не доказательство искусственного происхождения (ADR-006).';
COMMENT ON COLUMN analytics.post_anomaly_state.promotion_kind IS
  'Вид постового контекста продвижения или ленты ВК (staircase, late_start, live_burst); не повышает уровень аномалии. Счётчики не различают платное продвижение и рекомендации ленты (ADR-006, ADR-019).';
COMMENT ON COLUMN analytics.post_anomaly_state.promotion_meta IS
  'Параметры и пояснение постовой пометки продвижения или ленты ВК (summary, days, lateViews, stopped, reasons); контекст поста, а не признак искусственной активности (ADR-006, ADR-019).';

COMMIT;
