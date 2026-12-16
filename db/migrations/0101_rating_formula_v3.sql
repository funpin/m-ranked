-- 0101 — прогноз М-Рейтинга: формула версии 3.
--
-- Подбор 16.12.2026 на опубликованных сентябре–ноябре (research/m-rating-forecast/README.md):
-- базовые степенные шкалы (0.7) и пороги V2 сохранены; добавлены каузальная
-- калибровка эффективного контингента S_eff = k_i · S_ours на вуз по прошлым
-- покрытым месяцам (совместно VK и MAX), перенос остатка глубины просмотров
-- Rutube (0.7 · (факт − own) прошлых покрытых месяцев вместо смеси 0.5/0.5) и
-- узкое правило нулей источника только для MAX при серии ≥ 3 нулей подряд.
-- Определение совпадает с api.rating_forecast.FORMULA_V3, source_hash — sha256
-- канонического JSON (тест tests/test_rating_forecast_postgres.py).
--
-- Строки версий 1 и 2 остаются опубликованными: их снимки (в том числе итоговые
-- прогнозы октября и ноября 2026) объясняются своей версией. Ночное задание после
-- выкатки пишет снимки версией 3.
--
-- Откат: вернуть код с FORMULA_CURRENT = FORMULA_V2 — задание снова пишет версию 2,
-- снимки версии 3 остаются объяснимыми своей строкой. Саму строку удаляет только
-- владелец: опубликованная формула неизменна (rating.reject_published_formula_mutation, 0014).
BEGIN;
SET LOCAL lock_timeout = '5s';

INSERT INTO rating.formula_definition(formula_key, version, status, effective_from, definition, source_hash, published_at)
VALUES ('m-rating-social-forecast', 3, 'published', '2026-12-01T00:00:00+03:00',
        '{"formulaKey": "m-rating-social-forecast", "version": 3, "timezone": "Europe/Moscow", "weights": {"max": 0.4, "vk": 0.3, "rutube": 0.3}, "scale": {"kind": "power", "exponent": 0.7}, "posts": {"low": 15, "high": 90}, "viewsPerStudent": {"vk": {"low": 0, "high": 1.7}, "max": {"low": 0, "high": 0.33}}, "erv": {"vk": {"low": 0, "high": 0.035}, "max": {"low": 0, "high": 0.08}}, "rutube": {"minVideos": 5, "countBy": "uploaded", "videos": {"low": 20, "high": 150}, "viewsPerStudent": {"low": 0.01, "high": 5}, "depthConstant": 25, "officialBlend": 0.5, "residualCarry": 0.7, "residualCap": 30}, "studentCalibration": {"platforms": ["vk", "max"], "minPosts": 5, "lookbackMonths": 2, "shrinkage": 0.85, "l2Prior": 0.15, "maxLogShift": 0.8}, "sourceZeroRule": {"platforms": ["max"], "minConsecutiveMonths": 3}, "matureAfterDays": 3, "earlyBeforeDay": 7, "defaultErrors": {"social": 2, "max": 2, "vk": 2, "rutube": 5}}'::jsonb,
        'b21471993be8ae98674d39e47f28d290047c4fe6fa10f3c2cb4f1637608b061a', transaction_timestamp())
ON CONFLICT (formula_key, version) DO NOTHING;

COMMIT;
