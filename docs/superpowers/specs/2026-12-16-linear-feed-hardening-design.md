# Усиление детекции линейных подач и расчёта вычета (`linear_feed` v2.10)

- **Дата:** 2026-12-16
- **Статус:** на согласовании владельца
- **Область:** `anomaly_analysis/v2/` (`series.py`, `detectors/linear_feed.py`, `discount.py`, `store.py`), документация методологии (`docs/research/anomaly-methods-v2.md`, `frontend/content/methodology/signals.mdx`), тесты.
- **Связанные решения:** [ADR-006](../../architecture/adr/ADR-006-anomaly-terminology.md), [ADR-014](../../architecture/adr/ADR-014-anomaly-analysis-v2.md), [ADR-018](../../architecture/adr/ADR-018-audience-clock.md), [ADR-019](../../architecture/adr/ADR-019-artificial-activity-vs-promotion.md).

---

## 1. Замысел и проблема

Посты с равномерным приростом просмотров на протяжении 6–15 часов (часто через тихое ночное окно аудитории и с околонулевым откликом реакций) массово пропускаются текущим детектором `linear_feed.py` и получают `discounted_views_full = NULL`.

На срезе продакшн-данных за `01–15.12.2026` (23 194 поста в сводке `post_anomaly_state`, полный прогон временных рядов 2 450 постов по MAX, VK и Telegram — чистые, федеральные, сибирские/дальневосточные, продвигаемые в ВК и проблемные аккаунты) выявлены пять конкретных корневых причин:

1. **Мелкий джиттер реплик счётчика просмотров в MAX ломает `grid.negative`.**
   В MAX `4.33 %` всех пригодных часовых ячеек просмотров (`2 092 / 48 273`) помечены `grid.negative = True`, причём `99.0 %` из них (`2 072`) — кратковременные откаты на `1–5` просмотров между соседними 5-минутными замерами (`p50 = 2`, `p90 = 5`, `p99 = 11.4`) внутри часа с положительным итоговым приростом (`+50…+75/ч`). В VK (`0.00 %`) и Telegram (`0.00 %`) этого эффекта нет; по реакциям на всех площадках откаты редки (`0.02–0.09 %`) и отражают реальные снятия/списания. На эталонном дне Губкинского в MAX (`14.12.2026`) джиттер разорвал 14-часовые участки у 4 из 8 пропущенных постов так, что `_scan` вообще не собрал 4-часовое окно, а ещё у 3 разрушил проверку обрыва `_after`.
2. **`"rhythm": null` в `account_tail_profile` ослепляет 57 % каналов Telegram и 12 % MAX.**
   В `store.read_audience_offsets()` условие `metrics ? 'rhythm'` срабатывает на JSON-ключ со значением `null` (когда у канала недостаточно точных поздних просмотров для оценки ритма, например из-за округления Telegram `≥ 1 000`). Метод возвращает `None`, что в `linear_feed.py` полностью отключает `_daytime_cells`, `_after`, `_short_views` и `joint_cliff`. У 71 из 73 таких каналов Telegram и 15 из 16 MAX имеется валидный сдвиг часового пояса у другого аккаунта того же вуза.
3. **Порядок проверок в `_judge` и «отравление» `_view_feed_decoupled` синхронной стенкой реакций.**
   - Строка `if not stepped_up and not stepped_down: return None` в `_judge` отбрасывает ночной линейный участок до проверки `through_quiet`: при дневном фоне `28–42/ч` и ночной подаче `60–78/ч` ступенька `1.5×–2.5×` не дотягивает до `STEP_UP = 3.0`, а дневной хвост `15–25/ч` даёт `2.8×–4.9× < STEP_DOWN = 5.0`.
   - Когда в первые 1–4 часа линейной подачи просмотров одновременно приходит пакет реакций (`+32…+164`), а следующие 7–12 часов реакции почти отсутствуют (`0–4` на `700–12 000` просмотров), наивный расчёт `_view_feed_decoupled` по всему отрезку `[start_age, end_age]` относит пакетные реакции к органике и возвращает `False` (11/11 постов Губкинского MAX и 3/3 поста НИЯУ МИФИ ВК `10.12`).
   - В `_refine` PELT на границе сегмента может прихватить 1 час спада и вытолкнуть `CV` чуть выше `0.25` (например, `0.2501` на `AaJz7Qq0JXI`), из-за чего кандидат отбрасывается целиком.
4. **Дневные расцеплённые подачи в ВК на стыке `DAYTIME_STEP = 30.0` и `FEED_LIMIT = (22 ч, 26 ч)`.**
   На выборке обнаружен пропуск дневной линейной подачи у НИЯУ МИФИ ВК (`10.12`, 3 поста `36061`–`36063`, суммарно `+37 500` просмотров): `1 400–1 660/ч` на 8 ч подряд (`up = 20.2×`, `26.0×`, `29.98×`), с `+87` реакциями в первый час и `0–1/ч` дальше, затем обрыв в `30–50×` ровно на `24–26 ч` (срезанный `FEED_LIMIT`). При этом платное продвижение в ВК (БГТУ им. Шухова, СмолГУ) даёт сцеплённые реакции (`decoupled = False`).
5. **Завышенный вычет `discounted_views_full` в `discount.py`.**
   `_expand_view_interval` расширяет линейный участок влево в первые 6 часов жизни поста (`0–6 ч`), где естественный стартовый темп (`40–85/ч`) попадает в `STEADY_VIEW_RANGE = (0.5, 2.0)` от скорости подачи (`65/ч`). На вечерних постах Губкинского `14.12` (`16:00`, `16:40`, `17:20`) это съедает органический старт и оставляет посту `368–458` просмотров против `779` у чистого контрольного поста следующего дня (`AaJ5ydw4fZI`).

---

## 2. Цели, не-цели и антицели

### Цели
- Закрыть пропуски ночных и расцеплённых линейных подач просмотров на MAX, VK и Telegram, сохранив **0 ложных срабатываний** на чистых, федеральных (плоский ритм), сибирских/дальневосточных (ADR-018) и рекламируемых в ВК (ADR-019) аккаунтах.
- Восстановить работу `audience_offset` для каналов с `"rhythm": null` через согласованный пояс других площадок того же вуза без нарушения fail-closed контракта ADR-018.
- Обеспечить честный расчёт `discounted_views_full` в `discount.py`: вычитать избыток сверх фоновой органики на участке подачи, не захватывая естественный старт поста `< 6 ч` и не ломаясь на джиттере MAX.
- Сохранить бюджет производительности воркера (`test_five_absolute_detectors_on_1200_points_are_fast`) и SQL (`read_audience_offsets` через индексные планы без роста буферов).
- Синхронно обновить методологию и соблюсти ADR-006 (только наблюдаемые признаки счётчиков, без обвинительных формулировок).

### Не-цели
- Не добавляем в этом PR новый аккаунтный детектор синхронных линейных подач и не меняем OpenAPI/БД-схему (миграции не требуются).
- Не ослабляем дневной порог `STEP_DOWN = 5.0` на обычных дневных участках (на проверке `STEP_DOWN = 3.0` дал ложные на утреннем просыпании сибирского Telegram — НГУ `11926` и СКФУ `18123`).
- Не меняем `VIEW_SHORT_MIN_RATE = 150.0` (снижение до `60/ч` на 2 450 постах декабря дало `0` новых срабатываний).
- Не меняем контракт `Grid.negative` в `series.py` для остальных детекторов (`norms.py`, `late_spike.py`, `reactions_before_views.py`, `reactions_catch_up.py`) и не допускаем игнорирование падений счётчика **реакций**.
- Не трогаем Задачу 2 («умная» накрутка: хвосты и ровный отклик) и Задачу 3 (фазовое разнесение сборщиков).

### Антицели (что считается провалом)
- Появление ложных срабатываний на федеральных вузах (ВШЭ, РАНХиГС, МФТИ, МГУ, Бауманка, ГИТИС), сибирских/ДВ вузах (СФУ, БГУ, НГУ, ДВФУ, ВВГУ, СахГУ, АлтГУ, НГТУ) или платном продвижении ВК (БГТУ им. Шухова, СмолГУ, МГИМО).
- Ослабление существующих тестов эталона (`tests/test_anomaly_detectors_absolute.py`, `tests/test_anomaly_linear_daytime.py`, `tests/test_linear_feed_*.py`, `tests/test_obvious_anomaly_regressions.py`, `tests/test_anomaly_discounts.py`).
- Рост времени выполнения `read_audience_offsets` или детекторов воркера.

---

## 3. Рассмотренные подходы (Approaches)

| Подход | Суть | Компромиссы | Итог |
|---|---|---|---|
| **1. Консервативный** | Допуск мелкого джиттера просмотров MAX + межплатформенный fallback `audience_offset` при `"rhythm": null` + путь `through_quiet & burst_robust_decoupled` + фикс `_refine` и `discount.py` (`age ≥ 6 ч`). Дневные пороги ВК не трогаем | Минимум изменений, `10/10` Губкинский MAX `14.12`, `0` ложных — но пропускает дневные расцеплённые подачи ВК (`20–29×`, НИЯУ МИФИ `+37.5к` просмотров) | Не выбран |
| **2. Сбалансированный (выбран владельцем)** | Всё из Варианта 1 **+** для **расцеплённых** участков ВК: снизить дневной порог `DAYTIME_STEP` `30× → 15×` (сцеплённые/реклама по-прежнему требуют `30×`) и не подавлять 24-часовым `FEED_LIMIT` сильный расцеплённый обрыв (`up ≥ 10×` и `dn ≥ 10×`) | Закрывает оба реальных класса пропусков (`10/10` Губкинский MAX `14.12`, `31` подача за дек., `3/3` НИЯУ МИФИ ВК `10.12`, восстановлен пояс для 69+ каналов Telegram) при **0 ложных** по всем 2 450 постам и без новых аккаунтных сущностей/миграций | **Выбран** |
| **3. Расширенный (+ синхронный слой)** | Вариант 2 **+** синхронный слой по стене (`≥ 3` постов с синхронным стартом `±1 ч` или ночным проходом) | Подтягивает «мягкие» дневные кампании (`up ≈ 2×` в ВК), но требует нового вида находки или расширения `SiblingActivity`/OpenAPI/UI/методики и отдельной проверки на ретроспективе против новостных всплесков | Отложен на возможный последующий шаг |

---

## 4. Детальный дизайн (Вариант 2)

### 4.1. Устойчивость к мелкому джиттеру счётчика просмотров (`series.py`)

Контракт `Grid.negative` в `series.py` **не меняется** (все существующие тесты и детекторы видят `grid.negative` как раньше). В `anomaly_analysis/v2/series.py` добавляется чистая вспомогательная функция:

```python
MINOR_VIEW_JITTER_ABS = 10.0
MINOR_VIEW_JITTER_REL = 0.02

def minor_view_jitter(data: MetricSeries, grid: Grid) -> np.ndarray:
    """Ячейки сетки просмотров, где negative вызван только мелким шумом реплик, а не сбросом."""
```

Условия для ячейки `i` сетки `grid` (применяется **строго** при `data.metric is Metric.VIEWS` и `not data.source_counter`):
1. `grid.negative[i]` равно `True` и `grid.rates[i] >= 0` (итоговый прирост за ячейку неотрицателен).
2. Ни один шаг `(ages[j], ages[j+1])`, задевающий ячейку `i`, не имеет отрицательного перепада `-delta > max(MINOR_VIEW_JITTER_ABS, MINOR_VIEW_JITTER_REL * values[j])` (проверяется через префиксную сумму на тех же границах `start`/`stop`, что и `touched()` в `_grid`, сложность $O(N)$).
3. Если `data.metric is not Metric.VIEWS` или `not grid.negative.any()` или `data.ages.size < 2` — возвращается массив `False` той же длины, что `grid.negative`.

Где используется:
- В `linear_feed.py`:
  - `_scan` (только при `metric is Metric.VIEWS`): `effective_negative = grid.negative & ~minor_view_jitter(data, grid)`, далее `observed = grid.usable & ~effective_negative & (steps <= width)`.
  - `_short_views`: аналогично `effective_negative = grid.negative[:size] & ~minor_view_jitter(data, grid)[:size]`.
- В `discount.py`:
  - В `_expand_view_interval` / `_outside_rate` / `_outside_erv` (только для `Metric.VIEWS`): ячейки с `minor_view_jitter` не считаются отрицательными (`neg = bool(grid.negative[idx] and not jitter[idx])`).

*Защита от сбросов:* настоящий сброс счётчика (`COUNTER_RESET`) уже делает `grid.usable = False`; крупные откаты (`> max(10, 2%)`) или ячейки с отрицательным нетто-приростом (`rates < 0`) остаются `effective_negative = True`.

---

### 4.2. Межплатформенный fallback `audience_offset` при `"rhythm": null` (`store.py`)

В `PostgresAnomalyStore.read_audience_offsets(accounts, *, as_of=None)` сохраняется существующая сигнатура и семантика отсутствующих строк (аккаунт, для которого ещё не было ни одного расчёта профиля, не попадает в словарь → воркер использует дефолт `0` до первого ночного расчёта).

Для аккаунтов, вернувшихся из `analytics.account_tail_profile`:
1. **Запрос 1 (без изменений по структуре):** читаем последнюю строку `account_tail_profile` за окно `[as_of - 3d, as_of]` (или `current_date - 3`), где `metrics ? 'rhythm'`.
2. Классификация каждой строки:
   - `rhythm is not None` и `rhythm["clockKnown"] is True` → `result[account_id] = int(rhythm["offsetHours"])`.
   - `rhythm is not None` и `rhythm["clockKnown"] is False` → `result[account_id] = None` (**жёсткий fail-closed по ADR-018**, fallback НЕ применяется).
   - `rhythm is None` (JSON `null`, нехватка точных поздних просмотров) → аккаунт попадает в список `null_accounts`.
3. **Запрос 2 (выполняется только если `null_accounts` не пуст):**
   - Читаем `sibling_id, institution_id, requested_id` через `catalog.visible_platform_account` для `null_accounts` (замер на проде: `5.3 мс`, `143` буфера).
   - Читаем `DISTINCT ON (account_id) account_id, metrics -> 'rhythm'` из `analytics.account_tail_profile` для уникальных `sibling_id` за то же 3-дневное окно.
   - Для каждого `institution_id`:
     - Если хотя бы у одного соседа `rhythm is not None` и `clockKnown is False` → **fail-closed `None`** (защита дальневосточных вузов вроде ДВФУ/ВВГУ, чьё окно вне `−1…+6`).
     - Иначе берём все соседние `offsetHours` с `clockKnown is True`. Если список не пуст и `max(offsets) - min(offsets) <= 2` → `int(round(median(offsets)))`; иначе `None`.
4. **Инвариант производительности:** при отсутствии `null_accounts` (типичная пачка VK/MAX) не выполняется ни одного лишнего запроса. Оба дополнительных запроса используют только первичные/индексные ключи, роль `analytics_worker` уже имеет `SELECT` на `catalog.visible_platform_account` и `analytics.account_tail_profile`. Кэш `_audience_offsets` в воркере (TTL 1 час) дополнительно сглаживает чтение.

---

### 4.3. Усиление детектора `linear_feed.py` (`VERSION = "2.10.0"`)

Все изменения локализованы в `anomaly_analysis/v2/detectors/linear_feed.py`, порядок расчёта сохранён линейным по длине ряда (`< 30 мс` бюджет теста производительности).

#### A. Защита `_refine` и левая граница `_widen`
1. **Откат `_refine`:** в `_scan` сразу после `begin, end = _refine(rates, valid, first, index + window)` проверяется базовая геометрия ровности (`end - begin >= window`, `cv <= MAX_CV` и `drift ∈ [1/MAX_DRIFT, MAX_DRIFT]`). Если PELT захватил пограничный час спада и нарушил одно из условий (как `CV = 0.2501` на `AaJz7Qq0JXI`), используем исходный гладкий отрезок `(first, index + window)`.
2. **Нижняя граница `_widen`:** левое расширение в `_widen` ограничивается ячейками с `grid.edges[cell] >= MIN_ONSET_AGE` (`6 ч`), чтобы `_widen` (при `WIDEN_TOLERANCE = 1.5`, `WIDEN_PAUSE = 2`) не затягивал начало позднего эпизода в органический старт `< 6 ч` (где темп `40–85/ч` перекрывается с полосой `60–65/ч`).

#### B. Расцепление реакций, устойчивое к синхронному пакету (`_view_feed_decoupled`)
Функция `_view_feed_decoupled(prepared, start_age, end_age, bounded=None, *, grid=None, begin=None, end=None)` работает по строгому двухуровневому правилу:

1. **Проверка `burst_response` на ВК (`platform in AUDIENCE_CLOCK_PLATFORMS`):**
   - Если `burst_response(prepared)` пересекает `[start_age, end_age]` и имеет `outcome == "decoupled"` → сразу возвращаем `True`.
   - Если `burst_response` пересекает участок с `outcome in {"coupled", "intermediate"}` → фиксируем флаг `br_non_decoupled = True`: он **запрещает** и цельносегментный возврат `True`, и мягкую ветку `0.35 * out_rate` на шаге 6 (сохраняя защиту ADR-019 для рекламы/рекомендаций ВК), но позволяет пройти в строгую почасовую проверку исключения локального пакета реакций ниже (шаги 3–6 по строгому порогу `DECOUPLED = 0.20`).
2. **Общая валидность ряда реакций:** проверяем покрытие `[start_age, end_age]` без пробелов/сбросов/ненадёжных флагов (как в текущей функции), считаем `r_in`, `v_in`, `r_out`, `v_out_low`, `v_out_high`, `has_out = (v_out_low >= 100 and r_out >= 5)` и `out_rate = (r_out + 0.5) / (v_out_high + 1.0)` при `has_out`.
   - Если `not br_non_decoupled`: стандартная проверка по всему участку (`r_in <= 0`, либо `has_out` и `r_in / v_in <= DECOUPLED * out_rate`, либо `not has_out` и `r_in / v_in <= 0.002`). Если прошла — `True`.
3. **Почасовое исключение локального пакета реакций** (только при `grid is not None`, `grid.scale == timedelta(hours=1)` и длительности `n = end - begin >= 6` ячеек):
   - Вычисляем почасовые приросты `dr_k`, `dv_k` на сетке `grid` внутри `[begin, end]`. Опорная доля `ref_rate = out_rate` при `has_out`, иначе `0.01`.
   - Час `k` классифицируется как час локального пакета реакций, если `dr_k >= 5.0` и `dr_k / max(dv_k, 1.0) >= max(0.05, 3.0 * ref_rate)` (пол `0.05` вместо `0.10` проверен на высокоскоростных подачах ВК вроде МИФИ `36061`, где `+87` лайков на `1 540` просм. дают `0.0565 = 11.8 × out_rate`).
   - Исключение допускается **только если** всплесковых часов `1 <= count <= max(2, n // 3)`, остаётся `≥ 4` не-всплесковых часов и `≥ 50 %` просмотров участка (`v_rem >= 100`). Для `bounded_views` (Telegram) консервативно берётся наибольший непрерывный не-всплесковый подотрезок длиной `≥ 4` ч и нижняя граница прироста `growth_bounds(bounded, ...)[0] >= 100`.
4. **Решение по оставшимся часам (`rem_rate = r_rem / v_rem`):**
   - Строгое расцепление: `rem_rate <= DECOUPLED * out_rate` при `has_out`, либо `rem_rate <= 0.002` при `not has_out`.
   - Дополнительная ветка при выраженном пакете реакций (только при `not br_non_decoupled`): если сумма реакций в исключённых часах `>= 20` и `v_rem >= 300`, достаточно `rem_rate <= 0.005` и (`not has_out` или `rem_rate <= 0.35 * out_rate`).

#### C. Ночной расцеплённый путь и порядок вычислений до/после `_widen` в `_judge`
1. **До `_widen` (на ядре `core = (begin, end)`):**
   - Для `metric is Metric.VIEWS` на часовой сетке вычисляем `through_quiet` (при `offset is None` всегда `False` — fail-closed по ADR-018) и `decoupled` на `core`.
   - Обход `FEED_LIMIT` (см. п. D ниже) проверяется для `core` с этим `decoupled`.
   - Участок подтверждается **ночным расцеплённым путём** (`quiet_confirmed = True`), если выполнены **все** условия:
     1) `metric is Metric.VIEWS` и `grid.scale == timedelta(hours=1)`;
     2) `through_quiet is True` (пояс известен, `≥ 2` ч в тихом окне аудитории со средней скоростью `≥ 0.5 × mean`);
     3) `decoupled is True`;
     4) `mean >= QUIET_FEED_MIN_RATE` (`30.0` просм./ч);
     5) подтверждение уровня: `not background.size` **либо** `mean >= QUIET_FEED_MIN_UP * max(median(background), 1.0)` (`QUIET_FEED_MIN_UP = 1.2`) **либо** (`not at_feed_limit`, `after.size >= AFTER_CELLS` и `mean >= QUIET_FEED_MIN_DOWN * max(after.mean(), 1.0)`, `QUIET_FEED_MIN_DOWN = 2.5`).
   - Ранний отброс: `if not stepped_up and not stepped_down and not quiet_confirmed: return None`.
   - Для `bounded_views` (Telegram): если сработало только `quiet_confirmed`, берём нижнюю границу `growth_bounds(bounded, start_age, end_age)[0]` и проверяем `delta / duration * HOUR >= QUIET_FEED_MIN_RATE`.
2. **После `_widen` (с нижней границей `≥ MIN_ONSET_AGE`):**
   - Если `(begin, end) != core`, пересчитываем `decoupled` на расширенном отрезке. Если участок был подтверждён через `quiet_confirmed` и расширение привело к `decoupled == False` (захват часов с живыми реакциями), откатываем `(begin, end)` обратно к `core` (сохраняя `decoupled = True` и согласованность с уровнем 3).
   - На итоговом `(begin, end)` пересчитываем `through_quiet` и (если `not stepped_down`) повторно проверяем `_stop` с тем же правилом обхода `FEED_LIMIT`.
3. **Формула, `render` и сила:**
   - При `quiet_confirmed` и `not stepped_down` в `formula` добавляется `"; ровный темп через тихое ночное окно аудитории без сопоставимого отклика"` (ADR-006). В `render` добавляются `"throughQuiet": bool(through_quiet)` и `"decoupled": bool(decoupled)`.
   - Поскольку `through_quiet and decoupled` на часовой сетке удовлетворяет условию `confirmed`, участок получает `CONFIRMED_HOURLY_STRENGTH = 0.92` и `plateauEvidence = CONFIRMED_HOURLY_MODE`.

#### D. Дневные расцеплённые подачи в ВК (`DAYTIME_DECOUPLED_STEP` и обход `FEED_LIMIT`)
Для `platform in AUDIENCE_CLOCK_PLATFORMS` (`{"vk"}`) и `metric is Metric.VIEWS`:
1. **Сниженный порог ступеньки для расцеплённой подачи:**
   - `DAYTIME_DECOUPLED_STEP = 15.0` при сохранении `DAYTIME_STEP = 30.0` для сцеплённых/неподтверждённых участков (платное продвижение и рекомендации ВК не задеваются).
   - Условие дневного фильтра в `_judge`: `required_daytime_step = DAYTIME_DECOUPLED_STEP if decoupled else DAYTIME_STEP`. Участок проходит, если `stepped_down`, или `through_quiet`, или `(background.size and mean >= required_daytime_step * max(median(background), 1.0))`.
2. **Обход 24-часового `FEED_LIMIT` при явном расцеплённом обрыве:**
   - Если `at_feed_limit` истинно (`22–26 ч` в ВК), `not stepped_down`, `decoupled is True` и `background.size` с `mean >= FEED_LIMIT_BYPASS_STEP_UP * max(median(background), 1.0)` (`10.0`), вызываем `_stop(..., at_feed_limit=False)` и засчитываем `stepped_down`, только если `after.size >= AFTER_CELLS` и `mean >= FEED_LIMIT_BYPASS_STEP_DOWN * max(after.mean(), 1.0)` (`10.0`).
   - Применяется симметрично до и после `_widen`.
3. **Защита силы в `_with_burst`:** передаём `decoupled: bool` в `_with_burst`; если `decoupled is True`, сцеплённый `burst_response` (напр., из-за стартового пакета реакций) не понижает силу до `COUPLED_STRENGTH = 0.45`.

---

### 4.4. Честный вычет `discounted_views_full` (`discount.py`)

Две точечные правки в `anomaly_analysis/v2/discount.py`:

1. **Учёт мелкого джиттера просмотров MAX:**
   В `_expand_view_interval`, `_outside_rate` (когда `data.metric is Metric.VIEWS`) и `_outside_erv` используем `minor_view_jitter(views_data, grid)`: ячейки с мелким джиттером просмотров считаются пригодными (не отбрасываются флагом `grid.negative`).
2. **Запрет расширения поздней линейной подачи в стартовое окно поста (`< 6 ч`):**
   В `_expand_view_interval` для семян `sign.pattern == 1 and sign.metric is Metric.VIEWS`:
   - Вычисляем минимальную допустимую левую границу расширения:
     `min_start = 0.0 if sign.render.get("mode") == "short_views" else (linear_feed.MIN_ONSET_AGE if start_age >= linear_feed.MIN_ONSET_AGE else 0.0)`.
   - Таким образом, все ранние `short_views`-пакеты сохраняют `min_start = 0.0` (вкл. `allow_origin` и левое расширение), а все часовые/6-часовые поздние подачи (`start_age ≥ 6 ч`) ограничены снизу `6 ч`.
   - Передаём `min_start` в `_expand_two_scales` → `_expand_on_grid` (по умолчанию `0.0` для всех остальных паттернов): ячейка слева не присоединяется, если `c0 < min_start`, и `allow_origin` отключается при `min_start > 0.0`.
   - Результат на Губкинском MAX `14.12`: на вечерних постах `16:00`, `16:40`, `17:20` вычет составляет `719–916` просмотров (сверх фона `4–8/ч`), оставляя `600–884` органических просмотров вместо прежних `368–458` (при контрольном чистом посте `779`).

---

## 5. Влияние на подсистемы и ограничения

- **БД и миграции:** миграций нет. `read_audience_offsets` использует только существующие таблицы/представления и роли (`analytics_worker`).
- **OpenAPI / фронтенд / кэш:** публичные схемы API, маршруты и `PUBLIC_DOMAINS` не меняются; новые ключи в `sign.render` (`throughQuiet`, `decoupled`) полностью совместимы с существующим JSONB-контрактом `signals`.
- **Документация методологии (обязательно по `AGENT_GUIDE.md`):**
  - `docs/research/anomaly-methods-v2.md` — раздел паттерна 1 (`linear_feed` v2.10.0) и раздел 6b (межплатформенный fallback сдвига при `rhythm = null`).
  - `frontend/content/methodology/signals.mdx` — подраздел «Линейная подача» (формулы, ночной расцеплённый путь, порог 15× для расцеплённых участков ВК, нейтральные формулировки по ADR-006).
- **Обратная совместимость и пересчёт:** после выкатки воркер автоматически переанализирует активные незамороженные посты при обновлении; исторические посты (при желании владельца) могут быть точечно пересчитаны существующим `backfill`.

---

## 6. Что остаётся на усмотрение исполнителя

- Конкретная декомпозиция приватных вспомогательных функций внутри `linear_feed.py`, `series.py`, `discount.py` и `store.py`.
- Формат модульных и интеграционных тестов (в т.ч. регрессионные фикстуры по формам реальных кейсов Губкинского MAX `14.12`, МИФИ ВК `10.12`, джиттера счётчика MAX, `"rhythm": null` Telegram + fail-closed `clockKnown=False`, и ограничения левого расширения `< 6 ч` в `discount.py` — строго без адресов/секретов и с соблюдением ADR-006).

---

## 7. Верификация до мержа

1. Прогон полного набора юнит-тестов аномалий (`tests/test_anomaly_*.py`, `tests/test_linear_feed_*.py`, `tests/test_obvious_anomaly_regressions.py`), включая бенчмарк скорости `test_five_absolute_detectors_on_1200_points_are_fast`.
2. **Локальная ретроспективная проверка перед PR (вне репозитория, в локальном `scratch/`):** прогон итогового кода на локальном read-only срезе 2 450 реальных постов `01–15.12.2026` (`MAX` + `VK` + `Telegram`; сами данные не попадают в Git) с проверкой:
   - Губкинский MAX `14.12`: `10/10` постов, честный `discounted_views_full` (остаток `600–985`);
   - НИЯУ МИФИ ВК `10.12`: `3/3` постов с `discounted_views_full`;
   - `0` ложных срабатываний на чистых, федеральных, восточных и VK-промо аккаунтах (плюс подтверждённый `1` хит ИТМО MAX `AaI1H_O8LyA` с метрономными `25/ч` реакциями).
3. Проверка гигиены и конфигов (`check-runtime-config.py`, `check-doc-links.py`, `tests/test_repository_hygiene.py`). В репозиторий коммитятся только детерминированные синтетические регрессионные тесты и Postgres-интеграционный тест для `read_audience_offsets`.
