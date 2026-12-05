# Проект 2: «Наша формула» v2, приватный «М-Рейтинг без накрутки» v2 и правка бейджа Находок

Дата: 2026-12-05. Статус: **проект дизайна (на утверждении владельца)**.
Данные калибровки: локальная read-only копия прода `mranked_prod_20261117` (сентябрь, октябрь и 1–17 ноября 2026, 125 вузов, ~100 тыс. постов).

---

## 1. Зачем

В «Нашей формуле» v1 (`m-ranked-own-social` v1) накопились два системных перекоса:

1. **Сильный перекос в пользу малых вузов.** Охват считается линейно (`mean(V) / N`) без минимума контингента, а ERV — по плоской шкале. Среди вузов, активных на всех четырёх площадках (`n = 85`), корреляция балла V1 с числом студентов равна `ρ = −0.33` в октябре и `−0.41` в ноябре (охват + ERV без регулярности: `ρ = −0.57`; MAX `−0.71`, VK `−0.50`, Telegram `−0.36`). В ноябре 1–17.11 в Топ-20 V1 попали **8 вузов `<3k`** и **0 вузов `15k+`**. Арифметическое среднее просмотров также уязвимо к 1–2 выбросам (до `3.2×` в VK и `68×` в Rutube).
2. **Недоочистка v1.** V1 разбирает `max(_SIGNAL_SIZE)` только на постах уровня 3 и требует длинный хвост для правила ровного отклика (`needsLateExcess: true`). В октябре это пропустило 6 аккаунтов с ровным откликом без хвоста (МГУ им. Куинджи TG/MAX, ЯГТУ MAX, РЭУ MAX/VK, ГУАП MAX/VK). При этом в Проекте 1 (PR #133, миграция `0099`) уже появились атомарные колонки `discounted_reactions` и `discounted_views_full`, охватывающие все непересекающиеся эпизоды L2–L3 и устойчивые схемы аккаунта, а также дальний хвост `14–30` сут. (`farTail`) и освобождение `organized_response` (Вариант А).

Заодно в рамках этой задачи решаются три связанные продуктовые правки от владельца:
- перевод «М-Рейтинга без накрутки» (`m-rating-social-clean`) на v2 с теми же колонками `0099` и **закрытие его показа только для авторизованных пользователей**;
- обновление визуального блока формулы на `/rating/own` (с пометкой, что варианты формулы ещё тестируются, минимум текста — максимум визуала) и сжатое, формульное обновление методики `/methodology/rating-forecast`;
- исправление криво переносящегося бейджа схемы аккаунта на странице «Антинаходки» (`/findings/anomalous`).

---

## 2. Цели, не-цели и анти-цели

**Цели:**
- Сделать «Нашу формулу» v2 честной по размеру вузов (`ρ ≈ 0` среди активных на всех 4 площадках, пропорциональное представительство размерных групп в Топ-20, высокая устойчивость месяц-к-месяцу) и устойчивой к единичным выбросам постов.
- Полностью подключить `discounted_reactions` и `discounted_views_full` (`0099`) и закрыть пробелы очистки (ровный отклик без хвоста, дальний хвост `14–30` сут.) без двойного вычета и с сохранением Варианта А для серых зон.
- Перевести «М-Рейтинг без накрутки» на `version = 2` (`0099`) и вернуть его вкладкой **только авторизованным пользователям** (`VIEWER`/`EDITOR`/`ADMIN`), полностью скрыв страницу и API от неавторизованных посетителей.
- Сделать описание формулы на `/rating/own` и в `/methodology/rating-forecast` коротким, визуальным и формульным, с явной пометкой тестирования (бета) на `/rating/own`.
- Починить отображение бейджа схемы аккаунта на `/findings/anomalous`.

**Не-цели (вне этой ветки):**
- Не менять замороженные `FORMULA_V1` (`m-ranked-own-social` v1) и `FORMULA_CLEAN_V1` (`m-rating-social-clean` v1) в коде и БД.
- Не менять формулу и поведение публичного «Прогноза М-Рейтинга» (`/rating`).
- Не править серверные конфиги Nginx (`operations/nginx/`) — приватность и запрет кэширования решаются штатными средствами приложения (`proxy.ts`, `/manage/*`, `/api/v1/admin/*`, `X-Accel-Expires: 0`).
- **Будущая задача (напоминание владельца, не в эту ветку):** интерфейс и API для авторизованных администраторов, позволяющие подтвердить/отклонить детекцию аномалии и вручную выставить детекцию на посте, если алгоритм её не нашёл.

**Анти-цели:**
- Обратный перекос, при котором крупные вузы выигрывают просто за счёт валового объёма просмотров.
- Утечка вкладки или данных «М-Рейтинга без накрутки» неавторизованным пользователям через кэш HTML Nginx, общий кэш API (Redis/LRU), `PUBLIC_DOMAINS` или клиентский код.
- Деградация времени ответа страниц, скорости ночного задания или планов SQL (правило «без регрессий» из `AGENTS.md`).
- Обвинительные формулировки в UI или методике (нарушение ADR-006).

---

## 3. Ограничения

- **БД и миграции (`AGENTS.md`, `AGENT_GUIDE.md`):** expand-only миграция `db/migrations/0100_own_and_clean_rating_v2.sql` добавляет строки `version = 2` для `m-ranked-own-social` и `m-rating-social-clean` в `rating.formula_definition`. Тесты сверяют `FORMULA_V2` / `FORMULA_CLEAN_V2` с миграцией и `source_hash` (sha256 канонического JSON).
- **Нейтральная терминология:** ADR-006 и ADR-019 на всех экранах, подсказках и в методике.
- **Контракт OpenAPI:** правки `api/routes/rating.py` синхронизируются с `contracts/openapi/m-ranked-v1.yaml` и `contracts/openapi/m-ranked-v1-client.ts` (`pnpm generate:api`, `pnpm check:api`).
- **Nginx page cache:** `operations/nginx/page-cache-location.conf` игнорирует `Cache-Control` (`proxy_ignore_headers Cache-Control Expires`), но уважает `X-Accel-Expires: 0`, а `location ^~ /manage` и `location ^~ /api/` вообще не кэшируются.
- **Гигиена и ветка:** разработка в ветке `feat/own-rating-v2` от свежей `develop`; проверка на `mranked_prod_20261117` (read-only), прод-сервер не трогаем.

---

## 4. Рассмотренные подходы (калибровка на `mranked_prod_20261117`)

Эмпирические зависимости на чистых зрелых постах (`сен + окт + нояб`, полное покрытие):
- Просмотры (`trim10`): `Telegram ~ N^0.49`, `MAX ~ N^0.47`, `VK ~ N^0.33`, `Rutube ~ N^0.06`.
- Вовлечённость vs просмотры: `MAX ~ V^−0.38`, `Telegram ~ V^−0.20`, `VK ~ V^−0.09`, `Rutube` от `N` не зависит.
- 10 %-усечённое среднее просмотров снимает 18–57 % раздутия от одиночных продвинутых/вирусных постов в ВК и до `68×` в Rutube.

| Подход | Охват | ERV | `ρ(act4)` окт / нояб | Стабильность сен→окт / окт→нояб | Топ-20 `[<3k, 3–7, 7–15, 15k+]` окт / нояб | Компромисс |
|---|---|---|---:|---:|---|---|
| **V1 (текущая)** | `mean(V) / N` | плоский | `−0.33 / −0.41` | `0.875 / 0.849` | `[6,7,5,2]` / `[8,7,5,0]` | Сильный перекос к малым |
| **П1: «Простой корень»** | `trim10(V) / √N` | плоский | `+0.01 / −0.05` | `0.832 / 0.857` | `[4,5,7,4]` / `[3,5,7,5]` | Проще всех, но ERV в MAX/TG перекошен к малым, ниже стабильность |
| **П2: «√N + поправка ERV» (выбран владельцем)** | `trim10(V) / √N` | `ERV · (V/1000)^β_p` | **`+0.07 / +0.04`** | **`0.862 / 0.877`** | **`[4,5,5,6]` / `[2,5,7,6]`** | Единый понятный `√N`, компенсация эффекта масштаба ERV, высокая стабильность |
| **П3: «Поплощадочные степени»** | `trim10(V) / N^α_p` | `ERV · (V/1000)^β_p` | `+0.16 / +0.10` | `0.866 / 0.880` | `[3,5,5,7]` / `[2,5,7,6]` | 7 коэффициентов сложнее объяснять, небольшой крен к крупным за счёт Rutube |

**Выбор владельца:** **Подход П2** (`trim10(V) / √N` + поправка ERV на масштаб просмотров `ERV · (V/1000)^β_p`).

---

## 5. Детальный дизайн

### 5.1. «Наша формула» v2 (`api/own_rating.py`, `api/sql/own_rating.py`, `api/tools/own_rating.py`)

#### Структура `FORMULA_V2` (`version = 2`, `formulaKey = "m-ranked-own-social"`)

`FORMULA_V1` остаётся в `api/own_rating.py` без изменений; `FORMULA_CURRENT = FORMULA_V2`.

- **Веса площадок, регулярность, покрытие, малые выборки, окна:** без изменений относительно V1 (`weights`: по `0.25`; `activeDays`: `24/30` для TG/VK/MAX, `8/30` для Rutube; `minPosts`: `8/8/8/4`; `minCoverageDays: 14`; `partialBelow: 0.9`; `minPlatforms: 3`; `matureAfterDays: 3`; `closeAfterDay: 7`; `rutubeBy: "uploaded"`; `firstMonth: "2026-11"`).
- **Агрегация просмотров (`viewsAgg`):**
  - `kind: "trimmed_mean"`, `trimFraction: 0.10`.
  - Для каждого поста в окне зрелых постов (или всех просмотренных, если зрелых ещё нет — первые дни месяца) вычисляется `clean_views = greatest(0, views - removed_views)`.
  - Сортируются `clean_views`, отбрасываются `k = floor(0.10 * n)` наименьших и `k` наибольших значений (если `n - 2k <= 0`, берётся медиана), затем среднее арифметическое оставшихся 80 % постов — $V_{80\%}$.
  - Для колонки «Без очистки» (`rawScore`) применяется то же самое 10 %-усечённое среднее, но по исходным `views` без вычета `removed_views`.
- **Охват (`reach`):**
  $$R = \frac{V_{80\%}}{\sqrt{N}}$$
  где $N$ — число студентов (`reachExponent: 0.5`).
  Логарифмическая шкала `p10 → p90` (`0 → 100`, обрезка в `[0, 100]`), замороженные пороги по сентябрю–октябрю 2026 (чистые полные аккаунты):
  - `telegram`: `low = 6.5`, `high = 35.5`
  - `vk`: `low = 9.3`, `high = 62.5`
  - `max`: `low = 4.8`, `high = 17.9`
  - `rutube`: `low = 0.11`, `high = 5.2`
- **Вовлечённость (`erv` + поправка на масштаб просмотров):**
  $$\text{ERV} = \frac{\sum I_{\text{clean}}}{\sum V_{\text{clean}}}, \qquad \text{ERV}_{\text{adj}} = \text{ERV} \cdot \left(\frac{V_{80\%}}{1000}\right)^{\beta_p}$$
  где `ervScaleRefViews: 1000`, `ervScaleBeta`: `telegram = 0.20`, `vk = 0.10`, `max = 0.35`, `rutube = 0.0`.
  *(Примечание: для `rawScore` поправка берёт `raw_trimmed_views` и сырые суммы $I/V$.)*
  Логарифмическая шкала `p10 → p90` (`0 → 100`), замороженные пороги по сентябрю–октябрю 2026:
  - `telegram`: `low = 0.0093`, `high = 0.0354`
  - `vk`: `low = 0.0099`, `high = 0.0295`
  - `max`: `low = 0.0109`, `high = 0.0380`
  - `rutube`: `low = 0.0015`, `high = 0.0391`
- **Подключение очистки из Проекта 1 (`0099`) с учётом `context_recheck`:**
  - В `api/sql/own_rating.py` (`OWN_ACCOUNTS`) убираем разбор `LATERAL jsonb_array_elements(post.signals)` и переходим напрямую на готовые колонки `analytics.post_anomaly_state` с сохранением `LEFT JOIN analytics.post_anomaly_context_recheck`:
    - если `coalesce(state.review_status, 'unreviewed') IN ('explained', 'dismissed', 'data_error')` → вычет `0`;
    - если `coalesce(recheck.effective_level, state.level, 0) < 2` (в том числе посты Telegram/MAX уровня 2, пониженные `context_recheck` до `0/1` из-за внешнего репоста) → постовые `episode_*` не списываются, остаются только аккаунтные вычеты `coalesce(state.discounted_views, 0)` и `coalesce(state.account_discounted_reactions, 0)`;
    - иначе (`effective_level >= 2`) → `pack_views = least(views, coalesce(state.discounted_views_full, 0))`, `pack_reactions = least(interactions, coalesce(state.discounted_reactions, 0))` (при `views IS NULL` оба равны `0`).
  - Это одновременно охватывает все непересекающиеся механические эпизоды L2–L3 и системные аккаунтные схемы (`account_discounted_reactions`: `early_pack`, `early_response`, `late_engagement`, `night_reactions`), не наказывает объяснённые `context_recheck` репосты и ускоряет SQL за счёт отказа от разбора JSONB.
- **Хвостовой профиль (`lateExcess`) + дальний хвост `farTail` (`14–30` сут.) без двойного вычета:**
  - В CTE `tail` по `analytics.account_tail_profile` (статус 2, минимум 10 профилей, `confident >= 0.5 * profiles`) доля избыточных поздних реакций включает и ближний хвост `4–14` сут., и дальний хвост `14–30` сут. (`metrics->'farTail'`, если присутствует в JSONB v8):
    - `near_excess = greatest(0, lateReactions - lateViews * earlyRate * cohort.median)`
    - `far_excess = greatest(0, farTail.lateReactions - farTail.lateViews * earlyRate * coalesce(farTail.cohort.median, cohort.median))`
    - `late_share = least(1.0, (near_excess + far_excess) / nullif(earlyReactions + lateReactions + coalesce(farTail.lateReactions, 0), 0))`
  - На уровне площадки по-прежнему вычитается **`max(pack_reactions, late_reactions)`**, а не сумма — двойного вычета с `account_discounted_reactions` не возникает.
- **Ровный отклик (`evenResponse`) без требования хвоста + исключение `organized_response` (Вариант А):**
  - `needsLateExcess: false`, `exemptFindings: ["organized_response"]`, пороги `maxEvenness` (`telegram: 0.1, vk: 0.25, max: 0.1`), `minMedianReactions: 30`, `minResiduals: 10`.
  - В `OWN_ACCOUNTS` для каждого аккаунта вычисляется флаг `has_organized_response`: `EXISTS (SELECT 1 FROM analytics.account_anomaly_finding f WHERE f.account_id = account.id AND f.kind = 'organized_response' AND f.status >= 1)`.
  - Если `has_organized_response = true`, правило `even_account()` не срабатывает (ЮЗГУ VK, РТУ МИРЭА остаются под Вариантом А / ADR-006).
  - Потолок `erv_cap` применяется к скорректированной вовлечённости $\text{ERV}_{\text{adj}}$ относительно месячной медианы чистой $\text{ERV}_{\text{adj}}$ по площадке.
- **Продвижение ВК (`promotion_kind IS NOT NULL`, ADR-019):**
  - Не вычитается и не маркируется как накрутка; точечные кампании естественно сглаживаются 10 %-усечённым средним просмотров и потолком `p90`.
- **Усечённое среднее в SQL и мультиаккаунты *(решение автора документа)*:**
  - В `OWN_ACCOUNTS` `trimmed_views` (отдельно для `mature` и всех постов, а также `raw_trimmed_views`) считается оконной функцией `row_number() OVER (PARTITION BY account_id ORDER BY clean_views, pub_id)` + `count(*) OVER (PARTITION BY account_id)` с фильтром `rn > floor(0.10 * cnt) AND rn <= cnt - floor(0.10 * cnt)` (или медианный элемент при `cnt < 3`). SQL по-прежнему возвращает 1 строку на аккаунт (~500 строк), без пересылки 35 тыс. постов в Python.
  - Если у вуза окажется >1 аккаунта на одной площадке, `combine()` берёт взвешенное по `viewed_posts` среднее их `trimmed_views`.
- **Совместимость с V1:** `api/own_rating.py` поддерживает расчёт по переданному `formula` для обеих версий (`version == 1` — старая логика `reachPerStudent` + `mean`, `version >= 2` — новая логика `reach` + `trimmed_mean` + `ervScaleBeta` + `exemptFindings`). В `explanation.platforms[p].metrics` для v2 сохраняются прежние поля (`avgViews` = $V_{80\%}$, `reach` = $V_{80\%}/\sqrt{N}$, `erv` = чистый $\text{ERV}$, плюс `ervAdjusted` = $\text{ERV}_{\text{adj}}$), чтобы старые снимки v1 продолжали корректно отдаваться и рисоваться на сайте.

---

### 5.2. «М-Рейтинг без накрутки» v2 + доступ только для авторизованных

#### Обновление формулы (`api/rating_clean.py`, `api/sql/rating.py`, `db/migrations/0100_*.sql`)
- `FORMULA_CLEAN_V1` остаётся нетронутой; добавляется `FORMULA_CLEAN_V2` (`version = 2`, `FORMULA_CLEAN_CURRENT = FORMULA_CLEAN_V2`), строка версии 2 добавляется в `db/migrations/0100_own_and_clean_rating_v2.sql`.
- `PLATFORM_INFLATION` в `api/sql/rating.py` переводится с разбора `LATERAL jsonb_array_elements` на готовые колонки `0099` с тем же правилом `context_recheck`, что и в `OWN_ACCOUNTS`:
  - при `review_status IN ('explained', 'dismissed', 'data_error')` → `0`;
  - при `coalesce(recheck.effective_level, state.level, 0) < 2` → только аккаунтные вычеты `least(views, coalesce(state.discounted_views, 0))` и `least(interactions, coalesce(state.account_discounted_reactions, 0))`;
  - иначе (`effective_level >= 2`) → `least(views, coalesce(state.discounted_views_full, 0))` и `least(interactions, coalesce(state.discounted_reactions, 0))`.
- `ACCOUNT_SMART` и `smart_account()` в v2 учитывают также дальний хвост `farTail` (`14–30` сут., если он присутствует в `account_tail_profile.metrics`):
  - срабатывает при ровном отклике (`evenness <= maxEvenness`) **и** превышении `p90` хотя бы в одном из хвостовых окон (`tail_ratio >= tail_p90` **ИЛИ** `far_tail_ratio >= far_tail_p90` при `far_late_reactions >= 20`);
  - в `explanation.platforms[p].smart` сохраняется прежний контракт `{evenness, medianReactions, tailRatio, tailP90}` (берутся значения ближнего хвоста, если сработал он, либо дальнего, если сработал только дальний);
  - доля вычета складывает избыток ближнего и дальнего хвостов сверх медианных когорт (`(near_excess + far_excess) / (early + near_late + far_late)`, не выше `1.0`);
  - освобождение `organized_response` здесь **не** требуется (в согласии с Проектом 1 §5.2: длинный хвост `late_engagement` + ровный отклик действует независимо от `organized_response`, а у ЮЗГУ VK хвоста нет);
  - `rating_clean.cleaned()` для v2 берёт **`max(inflation.reactions, inflation.smart_reactions)`** вместо суммы (`+`), чтобы исключить двойной вычет с `account_discounted_reactions`. В `explanation.platforms[p]` поле `smartReactions` показывает дополнительный вычет сверх `removedReactions`: `max(0, smart_reactions - removed_reactions)`, чтобы в таблице не было суммарного вычета >100 %.
- Ночное задание `api/tools/rating_forecast.py` продолжает считать снимки «М-Рейтинга без накрутки» по `FORMULA_CLEAN_CURRENT` (v2).

#### Ограничение видимости: только для авторизованных пользователей (`VIEWER` / `EDITOR` / `ADMIN`)
1. **API (`api/routes/rating.py`):**
   - Публичные маршруты `GET /api/v1/rating/clean/months` и `GET /api/v1/rating/clean` **удаляются** (больше не существуют в публичном API).
   - Вместо них вводятся закрытые маршруты под префиксом `/api/v1/admin/` (который уже защищён отдельным rate-limit и `no-store` в Nginx):
     - `GET /api/v1/admin/rating/clean/months`
     - `GET /api/v1/admin/rating/clean?month=YYYY-MM`
   - Оба защищены `Depends(require_roles("VIEWER", "EDITOR", "ADMIN"))` и возвращают `JSONResponse(..., headers={"Cache-Control": "no-store"})` (без публичного кэша `serve(...)`, без Redis/LRU).
   - Из `PUBLIC_DOMAINS` в `frontend/lib/revision-cache.ts` убирается `clean` (`rating/(?:forecast|own)` вместо `rating/(?:forecast|clean|own)`).
   - Из публичного справочника `frontend/lib/api-reference.ts` и `frontend/lib/api.ts` убираются `ratingClean` / `ratingCleanMonths`; вместо них методы `ratingCleanMonths()` и `ratingClean(month)` добавляются в приватный `catalogReader` (`frontend/lib/catalog-api.ts`, `cache: "no-store"`).
2. **Страница `/rating/clean` (`frontend/app/rating/clean/page.tsx`):**
   - `export const dynamic = "force-dynamic"`, `export const revalidate = 0`, `robots: { index: false, follow: false, nocache: true }`.
   - В `frontend/proxy.ts` `administrative` расширяется на `request.nextUrl.pathname === "/rating/clean"` (вместе с `/manage`): запускается `prepareManage(request, requestHeaders)`, выставляются строгий CSP с nonce, `Cache-Control: no-store`, `Referrer-Policy: same-origin` и **`X-Accel-Expires: 0`** (чтобы Nginx `m_ranked_pages` гарантированно не кэшировал страницу).
   - Если `incoming.get("x-mranked-signed-in") !== "true"` → страница вызывает `notFound()` (неавторизованный пользователь получает 404, данные не запрашиваются и не рендерятся).
   - Если авторизован → читает `catalogReader(incoming).ratingCleanMonths()` и `.ratingClean(month)`, рисует `RatingTabs` (с `showClean` и активной вкладкой `/rating/clean`), компактный визуальный блок метода и восстановленную `CleanTable` (`frontend/components/rating/clean-table.tsx`).
3. **Условная третья вкладка в `RatingTabs` без загрязнения кэша Nginx *(инженерное решение автора документа)*:**
   - Публичные страницы `/rating` и `/rating/own` кэшируются Nginx (`m_ranked_pages`, 5 с) без учёта cookie, поэтому на SSR они **всегда** рисуют ровно две публичные вкладки (`Прогноз М-Рейтинга` | `Наш рейтинг`).
   - Добавляется легковесный Route Handler `GET /manage/session` (`frontend/app/manage/session/route.ts` — находится под `location ^~ /manage`, поэтому Nginx не кэширует его и не пропускает через шлюз):
     - если куки `__Host-mranked-admin` нет → мгновенно возвращает `200 {"signedIn": false}` с `Cache-Control: no-store` (0 обращений к FastAPI, 0 ошибок `401` в консоли браузера обычных посетителей);
     - если кука есть → проверяет сессию через `GET /api/v1/admin/catalog/session` и возвращает `200 {"signedIn": true | false}` с `Cache-Control: no-store`.
   - `RatingTabs` становится лёгким клиентским компонентом: при `initialShowClean = false` один раз запрашивает `/manage/session` (`credentials: "same-origin"`, `cache: "no-store"`) и при `signedIn === true` показывает третью вкладку **«М-Рейтинг без накрутки»** (`/rating/clean`). На самой странице `/rating/clean` передаётся `initialShowClean = true`, так что лишнего запроса нет.

---

### 5.3. Визуальная подача `/rating/own` и сжатая методика `/methodology/rating-forecast`

#### Страница `/rating/own` (`frontend/app/rating/own/page.tsx`, `frontend/lib/own-rating.ts`)
- **Пометка тестирования (бета):** в заголовке блока «Как считается» рядом с заголовком — компактный нейтральный бейдж **`Тестируем формулу · v2`** (мягкий `Badge variant="secondary"` с короткой подсказкой в `title`: *«Пробуем разные варианты расчёта, формула может уточняться»*), без длинных баннеров и стен текста.
- **Максимум визуала, минимум текста:**
  - `WeightStrip` — 4 равные полосы по 25 % (Telegram, VK, MAX, Rutube).
  - `PartsEquation` — три иконки с короткими подписями-формулами:
    1. **Регулярность** — `дней / 30` (100 — от 24, Rutube от 8)
    2. **Охват** — `V₈₀% / √N` (без крайних 10 % постов)
    3. **Вовлечённость** — `ERV · (V/1000)^β` (с поправкой на масштаб)
  - `Glyphs` («Не засчитываем») — 3 коротких значка:
    1. `Пакеты и схемы аккаунта` (эпизоды L2–L3 и системный избыток)
    2. `Поздние хвосты 4–30 сут.` (сверх нормы площадки)
    3. `Ровный отклик` (вовлечённость не выше медианы)
  - Свёрнутый блок `<details>Пороги и правила</details>` — компактная таблица порогов `p10 → p90` и `β` прямо из JSON `own.formula` + короткая сноска в две строки (шкала `ln`, ADR-006, ссылка на `/methodology/rating-forecast`).
  - Контракт ответа `GET /api/v1/rating/own` (`own_body` в `api/routes/rating.py`): поле `formula` отдаёт `version`, `beta` (`true` для v2), `weights`, `activeDays`, `minPosts`, `reachExponent` (v2), `trimFraction` (v2), `ervScaleRefViews` (v2), `ervScaleBeta` (v2), `reach` (v2, или fallback на `reachPerStudent` для v1), `erv`. Старые снимки v1 продолжают рендериться без падений.

#### Страница методики `/methodology/rating-forecast` (`frontend/content/methodology/rating-forecast.mdx`)
- Обновляем раздел `## Наш рейтинг`: минимум прозы, структурированные блоки с формулами:
  - Общая формула балла вуза и балла площадки (3 части по `1/3`).
  - Явные короткие формулы для регулярности, охвата $V_{80\%} / \sqrt{N}$, вовлечённости $\text{ERV} \cdot (V_{80\%}/1000)^{\beta_p}$ и логарифмической шкалы $100 \cdot \ln(x / p_{10}) / \ln(p_{90} / p_{10})$.
  - Компактная таблица порогов `p10–p90` и `β` по 4 площадкам.
  - Короткий список из 4 пунктов «Что не засчитывается» (с оговорками ADR-006, Вариантом А для `organized_response` и естественным сглаживанием продвижения ВК через $V_{80\%}$).
  - Краткая пометка, что формула v2 тестируется и может обновляться новой версией.
- Упоминание приватного «М-Рейтинга без накрутки» в публичной методике **не** добавляется.

---

### 5.4. Исправление бейджа схемы аккаунта на `/findings/anomalous`

В `frontend/components/findings/anomalous-results.tsx` сейчас бейдж `anomalous-account-pattern-pill` рисует полную фразу из `FINDING_TITLES` (например, *«Посты добирают реакции через дни»*) внутри капсулы `Badge` (`rounded-full`) с `whitespace-normal`, из-за чего в таблице текст ломается на 2 строки внутри растянутого овала.

**Исправление:**
- Завести компактный словарь коротких 1–2-словных меток для чипов (`ACCOUNT_PATTERN_SHORT_LABELS` в `frontend/lib/findings.ts`):
  - `late_engagement` → `Поздний хвост`
  - `regular_reactions` → `Ровный отклик`
  - `early_pack` → `Стартовый пакет`
  - `early_response` → `Ранний отклик`
  - `night_reactions` → `Ночные реакции`
  - `view_waves` → `Волны просмотров`
  - `view_packs` → `Пакеты просмотров`
  - `late_growth` → `Поздний рост`
  - `synchronous_waves` → `Синхронные волны`
  - fallback: `FINDING_TITLES[kind] ?? kind`.
- Полное пояснение (`Схема аккаунта: <FINDING_TITLES[kind]>`) сохраняется в `title` / `Tooltip` чипа.
- Оформление чипа: `rounded-md whitespace-nowrap px-1.5 py-0.5 text-[11px] font-normal leading-none` (аккуратный однострочный прямоугольный тег с мягким скруглением вместо переносящегося овала).

---

## 6. Проверка и правило «без регрессий»

До открытия PR в `develop` выполняются и фиксируются:
1. **PostgreSQL + миграция `0100`:**
   - Проверка `source_hash` для `FORMULA_V2` и `FORMULA_CLEAN_V2` против `0100_own_and_clean_rating_v2.sql` (расширить `tests/test_own_rating_postgres.py` и `tests/test_rating_clean_postgres.py`).
   - Проверка `OWN_ACCOUNTS` и `PLATFORM_INFLATION` под ролью `api_read` на тестовой БД (trimmed mean, `discounted_reactions`, `discounted_views_full`, `farTail`, `organized_response` exemption, `review_status` exclusions).
2. **Замеры на прод-размерных данных (`mranked_prod_20261117`, read-only):**
   - `EXPLAIN (ANALYZE, BUFFERS)` для нового SQL `OWN_ACCOUNTS` и `PLATFORM_INFLATION` (на копии без 0099-колонок — по эквивалентному плану чтения `post_anomaly_state` по PK без seq scan, либо на локальной тестовой БД с `0099`+`0100`; время выполнения и буферы не хуже V1).
   - Время и память прогона `api/tools/own_rating.py` и `rating_clean`.
   - Сравнение таблиц V1 vs V2 на `mranked_prod_20261117`.
3. **Безопасность и приватность «М-Рейтинга без накрутки»:**
   - Тесты API: `/api/v1/rating/clean*` возвращает 404; `/api/v1/admin/rating/clean*` возвращает 401 без сессии и 200 с `Cache-Control: no-store` для `VIEWER`/`EDITOR`/`ADMIN`.
   - Тесты фронтенда: `PUBLIC_DOMAINS` не содержит `clean`; `/manage/session` возвращает `{ signedIn: false }` без куки без обращения к API; `/rating/clean` отдаёт `X-Accel-Expires: 0`, `Cache-Control: no-store` и 404 без сессии; `RatingTabs` не содержит 3-й вкладки на SSR и показывает её только при `signedIn: true`.
4. **Контракты и регрессионный прогон:**
   - `cd frontend && pnpm generate:api && pnpm check:api && pnpm lint && pnpm typecheck && pnpm test`
   - `pytest` (юнит- и Postgres-тесты рейтингов, API-контракта, гигиены репозитория, `check-runtime-config.py`, `check-doc-links.py`).

---

## 7. Что оставлено на усмотрение исполнителя

- Точная компоновка и иконки визуального блока на `/rating/own` и в `CleanTable` (при сохранении краткости, адаптивности на 375 px и соответствия дизайн-системе).
- Внутреннее разделение helper-функций v1/v2 в `api/own_rating.py` и `api/rating_clean.py`.
- Обновление фикстур и Playwright-тестов (`frontend/tests/api-fixture.mts`, `frontend/tests/browser/rating.spec.ts`, `frontend/tests/findings.test.ts`) под новый контракт.
