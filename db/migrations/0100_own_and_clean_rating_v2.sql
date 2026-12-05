-- 0100 — «Наш рейтинг» v2 и «М-Рейтинг без накрутки» v2: формулы версии 2.
--
-- Расширяет rating.formula_definition (без правки опубликованных строк v1, 0014):
--   * m-ranked-own-social v2 (спек docs/superpowers/specs/2026-12-04-our-rating-v2-design.md):
--     10%-усечённое среднее просмотров, охват V80% / sqrt(N), поправка ERV на масштаб
--     просмотров (V80%/1000)^beta, очистка по колонкам 0099 (discounted_views_full,
--     discounted_reactions) с фоллбеком context_recheck, дальний хвост 14–30 сут. (farTail)
--     и ровный отклик без требования хвоста с исключением organized_response (Вариант А).
--   * m-rating-social-clean v2:
--     перевод на колонки 0099 с фоллбеком context_recheck, дальний хвост farTail в
--     smart_account и объединение вычетов через max(discounts, smart) без двойного счёта.
-- Определения и канонические source_hash проверяются тестами test_own_rating_postgres.py и
-- test_rating_clean_postgres.py.
--
-- Откат: DELETE FROM rating.rating_run WHERE formula_definition_id IN (
--            SELECT id FROM rating.formula_definition
--             WHERE (formula_key = 'm-ranked-own-social' AND version = 2)
--                OR (formula_key = 'm-rating-social-clean' AND version = 2));
--        опубликованные строки formula_definition удаляет только владелец (0014).
BEGIN;
SET LOCAL lock_timeout = '5s';

INSERT INTO rating.formula_definition(formula_key, version, status, effective_from, definition, source_hash, published_at)
VALUES (
    'm-ranked-own-social',
    2,
    'published',
    '2026-12-01T00:00:00+03:00',
    '{"formulaKey": "m-ranked-own-social", "version": 2, "beta": true, "timezone": "Europe/Moscow", "firstMonth": "2026-11", "weights": {"telegram": 0.25, "vk": 0.25, "max": 0.25, "rutube": 0.25}, "activeDays": {"perDays": 30, "full": {"telegram": 24, "vk": 24, "max": 24, "rutube": 8}}, "scale": {"kind": "log", "anchors": "p10-p90"}, "viewsAgg": {"kind": "trimmed_mean", "trimFraction": 0.1}, "reachExponent": 0.5, "reach": {"telegram": {"low": 6.5, "high": 35.5}, "vk": {"low": 9.3, "high": 62.5}, "max": {"low": 4.8, "high": 17.9}, "rutube": {"low": 0.11, "high": 5.2}}, "ervScaleRefViews": 1000, "ervScaleBeta": {"telegram": 0.2, "vk": 0.1, "max": 0.35, "rutube": 0.0}, "erv": {"telegram": {"low": 0.0093, "high": 0.0354}, "vk": {"low": 0.0099, "high": 0.0295}, "max": {"low": 0.0109, "high": 0.038}, "rutube": {"low": 0.0015, "high": 0.0391}}, "minPosts": {"telegram": 8, "vk": 8, "max": 8, "rutube": 4}, "minCoverageDays": 14, "partialBelow": 0.9, "minPlatforms": 3, "matureAfterDays": 3, "closeAfterDay": 7, "rutubeBy": "uploaded", "discounts": {"views": "discounted_views_full", "reactions": "discounted_reactions", "recheckBelowLevel": 2, "recheckFallbackViews": "discounted_views", "recheckFallbackReactions": "account_discounted_reactions"}, "lateExcess": {"tailStatus": 2, "minProfiles": 10, "majority": 0.5, "expectedTail": "cohort_median", "includeFarTail": true, "combine": "max(discounts, late)"}, "evenResponse": {"maxEvenness": {"telegram": 0.1, "vk": 0.25, "max": 0.1}, "minMedianReactions": 30, "minResiduals": 10, "needsLateExcess": false, "exemptFindings": ["organized_response"], "cap": "platform_median_erv_adjusted"}}'::jsonb,
    'a8590ea71f77ea9a183b685f201596f8c7ccd6672bc30b0212dd4726b772f4d1',
    transaction_timestamp()
),
(
    'm-rating-social-clean',
    2,
    'published',
    '2026-12-01T00:00:00+03:00',
    '{"formulaKey": "m-rating-social-clean", "version": 2, "timezone": "Europe/Moscow", "base": {"formulaKey": "m-rating-social-forecast", "version": 2}, "platforms": ["max", "vk"], "discounts": {"views": "discounted_views_full", "reactions": "discounted_reactions", "recheckBelowLevel": 2, "recheckFallbackViews": "discounted_views", "recheckFallbackReactions": "account_discounted_reactions"}, "smart": {"minMedianReactions": 30, "minResiduals": 10, "maxEvenness": {"max": 0.1, "vk": 0.25}, "tailAbove": "cohort_p90", "expectedTail": "cohort_median", "includeFarTail": true, "farTailMinReactions": 20, "combine": "max(discounts, smart)"}, "rutubeBatch": {"mark": true, "minVideos": 5, "minBatch": 3}}'::jsonb,
    '6d38dcf48da8091608d95f6cf1882c661fc54be77a7b5ae89a7a1e1b254ec5b9',
    transaction_timestamp()
)
ON CONFLICT (formula_key, version) DO NOTHING;

COMMIT;
