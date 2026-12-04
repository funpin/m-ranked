# Руководство для ИИ-агентов и архитектурные инварианты M-Ranked

Документ фиксирует практическую карту проекта, инварианты безопасности,
производительности и целостности данных, которые обязательны при любых
доработках. Основан на архитектуре [README.md](README.md), принятых ADR и
итогах аудита целостности кода (декабрь 2026).

> [!CAUTION]
> Репозиторий публичный. Никогда не записывайте в отслеживаемые файлы адреса
> серверов, SSH-порты, реальные эндпоинты, ключи, пароли, содержимое `.tmp_ops/`
> или данные из локальных заметок оператора. Используйте плейсхолдеры
> `<сервер>` и `<порт>`.

---

## 1. Карта подсистем и профили развёртывания

M-Ranked поддерживает два профиля развёртывания
([ADR-010](adr/ADR-010-deployment-profiles.md),
[deployment-topologies.md](deployment-topologies.md)):

- **Профиль A** (`m-ranked-target.target`) — один хост со всеми службами.
- **Профиль B** — разделение на два сервера:
  - **Сервер 1 (сбор, Python 3.11)** — `m-ranked-target-profile-b-server1.target`:
    сборщики `collector_target` / `collector_runtime` (`telegram`, `vk`, `max`,
    `rutube`), локальный PostgreSQL как буфер рабочего набора,
    `transfer-sender` (mTLS-отправка пакетов и синхронизация каталога),
    `collector-watchdog`, `node-agent` (ADR-016).
  - **Сервер 2 (основной, Python 3.13 + Node 24)** — `m-ranked-target-profile-b-server2.target`:
    PostgreSQL 18 (полная история, партиции, упакованная история),
    `transfer-ingest` (mTLS-приём замеров и узловой хаб `operations/storage/hub.py`),
    `api/` (FastAPI), `frontend/` (Next.js standalone), ограниченный Redis
    ([ADR-011](adr/ADR-011-shared-response-cache.md)), `cache-warmup`,
    `anomaly_analysis/` (воркер v2 + таймеры норм, профилей и контекстной
    перепроверки), `telegram_bot/`, фоновые задания (`rating-forecast`,
    `overview-metrics`, `maintenance`, `ops-sample`, `dump-backup`, `reindex`).

| Каталог | Назначение | Ключевой контракт |
| --- | --- | --- |
| `db/migrations/` | Декларативная схема PostgreSQL (`0001`–`0098+`) | Применяется лексически; приложения DDL не выполняют |
| `api/` | Публичный и админский FastAPI | Роли `api_read`, `api_write_admin`, `outbox_worker` |
| `frontend/` | Next.js App Router, SSR, прокси CSP | Получает данные только через API; кэш с байтовым бюджетом |
| `contracts/openapi/` | Замороженный контракт OpenAPI и сгенерированный клиент | Любая правка YAML → `cd frontend && pnpm generate:api` |
| `collector_runtime/` | Провайдеры Telegram, VK, MAX, Rutube | Не зависит от схемы БД |
| `collector_target/` | Конвейер сбора, нормализации, передачи, retention | Фазы collect/persist ([ADR-012](adr/ADR-012-collect-persist-phases.md)), роль `collector_ingest` |
| `transfer_ingest/` | Приёмник mTLS-пакетов и HTTP-обёртка узлового хаба | Проверка клиентского сертификата и `server_node` |
| `anomaly_analysis/` | Анализ аномальной динамики v2 | Независимые семейства, ADR-006, роль `analytics_worker` |
| `telegram_bot/` | Бот сводок и алертов | Роль `telegram_bot` (NOLOGIN по умолчанию) |
| `operations/` | Systemd-юниты, Nginx, скрипты бэкапа, выкатки, хранения, установщик | Конфиги проверяет `operations/scripts/check-runtime-config.py` |

**Строгое правило совместимости Python:** код, выполняющийся на Сервере 1
(`collector_runtime/`, `collector_target/`, `operations/storage/agent.py` и
общие скрипты), обязан оставаться совместимым с Python 3.11 (проверяется в
`release-gates.yml`, джоб `production-python-311`).

---

## 2. База данных, роли и миграции

1. **Принцип expand-only:** миграции никогда не откатываются; новый релиз
   должен оставаться совместимым с предыдущим кодом на время переключения
   `current` (или требовать `-- deploy: manual`).
2. **Пометка `-- deploy: manual`:** миграции с несовместимым порядком
   остановки служб, ручным обновлением прав/владельцев или тяжёлыми блокировками
   обязаны содержать в первой строке `-- deploy: manual`. `deploy-release.sh`
   останавливает автоматическую выкатку при обнаружении такой миграции.
3. **Инварианты `SECURITY DEFINER`:**
   - Обязателен `SET search_path = pg_catalog, <нужные_схемы>` (никаких пустых
     или зависимых от сессии `search_path`).
   - Обязательны `REVOKE ALL ON FUNCTION ... FROM PUBLIC` и узкий `GRANT EXECUTE`.
   - При проверке прав внутри функции используйте `pg_has_role(session_user, '<role>', 'member')`
     (а не `current_user`, который внутри `SECURITY DEFINER` равен владельцу
     функции, и не равенство `session_user = '...'`, которое ломает роли-члены
     вроде `collector_telegram`).
   - Никогда не подставляйте клиентские идентификаторы таблиц/схем в динамический
     SQL без жёсткого белого списка и `format('%I.%I', ...)`.
4. **Разделение ролей:**
   - `api_read` — только чтение публичных представлений/функций (`jit = off`).
   - `api_write_admin` — наследует `api_read`, пишет каталог, админ-сессии и
     снимки прогноза рейтинга через разрешённые функции.
   - `collector_ingest` — приём замеров и перенос.
   - `analytics_worker` — запись результатов анализа v2, норм и профилей.
   - `maintenance` — обслуживание, бэкап-регистрация, упаковка/архив.
   - `telegram_bot` — только таблицы `ops_and_admin.bot_*` и `SELECT` из
     `ops_and_admin.host_sample`; никаких прав на `catalog.*` или `ingest.*`.
5. **Контракт схемы:** `ops_and_admin.schema_contract` хранит
   `live-read-2026-09-13`. CSV-экспорт окончательно выведен (`0033`), возвращать
   его таблицы, маршруты и экспортёры запрещено.
6. **Производительность SQL:** любая правка читателей проверяется на
   производственных объёмах (`EXPLAIN (ANALYZE, BUFFERS)`), особенно запросы по
   месячным партициям `ingest.publication_metric_snapshot` и
   `ingest.reaction_breakdown` ([ADR-007](adr/ADR-007-live-bounded-reads.md)).

---

## 3. Периметр Nginx и FastAPI API

1. **Прокси и клиентские IP:** Nginx выставляет `X-Real-IP` и затирает внешние
   поддельные `X-Forwarded-For` / `X-Forwarded-Proto`; FastAPI доверяет
   прокси-заголовкам только от петли/настроенного `trusted_proxies`.
2. **Защита `/api/v1/admin/*`:**
   - Отдельный rate-limit в Nginx и защита от перебора в БД (`api/sessions.py`).
   - Кука сессии `__Host-mranked-admin` всегда `Secure; HttpOnly; SameSite=Strict; Path=/`
     без `Domain`.
   - `Cache-Control: no-store` на всех административных ответах.
   - CSRF-токен привязан к конкретной сессии; TOTP-код потребляется атомарно
     (одноразовость при гонке и после перезапуска).
   - После изменения ролей или удаления учётной записи в `ADMIN_AUTH_USERS`
     активные сессии немедленно отклоняются.
3. **Кэш публичных ответов (LRU + Redis):**
   - Ключ всегда включает `datasetRevision` и нормализованные параметры запроса.
   - Ошибки, пустые fallback-ответы деградации и админские ответы не кэшируются.
   - Бюджет памяти Redis и кэшей API всегда задаётся с запасом под аллокатор
     относительно `MemoryMax` юнита (инцидент 2026-10-10 в `AGENTS.md`).
4. **Флаг видимости аномалий (`ANOMALY_REPORT_VISIBLE`):** при значении `false`
   API и SSR не должны раскрывать уровни/признаки аномалий и аномальные
   фильтры ни в ответах, ни в HTML.
5. **OpenAPI:** изменения схем ответов в `api/` синхронизируются с
   `contracts/openapi/m-ranked-v1.yaml` и перегенерацией
   `contracts/openapi/m-ranked-v1-client.ts` (`cd frontend && pnpm generate:api`),
   проверяется `pnpm check:api`.

---

## 4. Сборщики, перенос и Telegram-бот

1. **Разделение collect и persist ([ADR-012](adr/ADR-012-collect-persist-phases.md)):**
   сетевые вызовы провайдеров не держат транзакции PostgreSQL; запись идёт
   пакетами через `PostgresCollectorRepository`.
2. **Политика из `runtime.json`:** сборщики обязаны учитывать актуальные
   настройки из `runtime.json`, получаемого от узлового хаба (интервалы,
   состав `membership`, `collection`), а не молча перекрывать их статическими
   значениями.
3. **Потокобезопасность и пагинация:**
   - Разделяемые состояния (например, кэш скобки `_unchanged_reads`) защищены
     блокировками и ограничены по размеру.
   - В VK закреплённый пост (`is_pinned`) не должен преждевременно обрывать
     пагинацию стены по дате публикации.
   - Недоступные счётчики площадки сохраняются как `NULL` (не `0`), временные
     нулевые сбросы VK не превращаются в реальное падение.
4. **Зависимость `pymax`:** закреплена коммитом в `requirements/pymax.txt` и
   устанавливается отдельно, не отключая `--require-hashes` для остальных
   lock-файлов (`tests/test_repository_hygiene.py`).
5. **Перенос (`transfer_ingest` и `operations/storage/hub.py`):**
   - mTLS проверяет CN/SAN сертификата против реестра `ops_and_admin.server_node`
     (отключённые `disabled` узлы отклоняются).
   - Все поля отчётов агентов (`metrics`, `units`, `inventory`, `processes`,
     `transfers`) жёстко санитизируются и ограничиваются по размеру до записи в
     JSONB.
   - Сверщик `operations/storage/reconcile.py` не выводит старые копии, если
     новая подтверждена только на `disabled`-узле, и соблюдает `reserve_bytes` +
     `committed` при перевалке через `main`.
6. **Telegram-бот (`telegram_bot/`):**
   - Список администраторов (`admin_ids`) защищён от самопроизвольного обнуления
     и несанкционированного изменения.
   - Тесты контракта хранилища (`tests/test_telegram_bot_store_postgres.py`)
     всегда выполняются под ролью `telegram_bot`, чтобы отлавливать нехватку
     SQL-грантов.

---

## 5. Движок анализа аномальной динамики v2 (`anomaly_analysis/v2/`)

Подробные формулы и пороги — в [../research/anomaly-methods-v2.md](../research/anomaly-methods-v2.md),
решения — в [ADR-014](adr/ADR-014-anomaly-analysis-v2.md)–[ADR-019](adr/ADR-019-artificial-activity-vs-promotion.md).
Инварианты кода:

1. **Терминология ([ADR-006](adr/ADR-006-anomaly-terminology.md)):** только
   наблюдаемые признаки и сигналы; никаких утверждений о намеренной накрутке
   или вине вуза. Все тексты локализованы в `levels.py`.
2. **Абсолютные детекторы и чистота норм:**
   - Список абсолютных паттернов (`ABSOLUTE_PATTERNS`) обязан выводиться из
     `ABSOLUTE_DETECTORS` автоматически, без ручного дублирования номеров.
   - Посты с абсолютными признаками, уровня 2–3, репосты и эталон исключаются
     из расчёта норм.
   - При отказе новой нормы (эталон/дрейф) воркер продолжает работу на прежней
     принятой норме, а метрика `mranked_anomaly_norm_carried` отражает перенос.
3. **Потолки и особые режимы:**
   - Паттерн 5 (`reactions_catch_up`) ограничен `EXPLORATORY_CAP = 0.45`
     (не выше слабого сигнала).
   - Молодая норма (`confidence < 0.5`) ограничивает относительные признаки до
     `YOUNG_NORM_CAP = 0.55`.
   - Уровень 3 без двух независимых семейств дают только подтверждённые
     паттерны `1` (`STEADY_STOP_MODE`), `9` (`CONFIRMED_PLATEAU_MODE` /
     `RAPID_VIEW_MODE`), `14` (`CONFIRMED_EPISODE_MODE`) и `20`
     (`CONFIRMED_PACKET_MODE`) при силе `≥ 0.9`.
   - Видео/клипы ВК (`views_ratio_unreliable`) исключают оценки соотношения
     просмотров и реакций, сохраняя проверки формы собственных реакций.
   - Суточный ритм аудитории ([ADR-018](adr/ADR-018-audience-clock.md)): при
     неизвестном поясе (`audience_offset=None`) ночные/дневные условия
     воздерживаются (fail closed).
4. **Контекстная перепроверка (`context_recheck`):** выполняется регулярно по
   systemd-таймеру, сверяя активный состав аккаунтов и публикуя алерты при
   деградации.
5. **Эталон зрелых постов (`mature_reference`):** артефакты `max_*.json` имеют
   срок действия; при обновлении добавляется новый файл рядом со старым
   (`anomaly_analysis/tools/renew_mature_reference.py`), старые файлы не
   перезаписываются, так как на них ссылаются сохранённые вердикты.
6. **Синхронность документации:** изменение порогов/паттернов в `v2/` требует
   обновления [../research/anomaly-methods-v2.md](../research/anomaly-methods-v2.md)
   и статей в `frontend/content/methodology/`.

---

## 6. Фронтенд (`frontend/`) и клиентское кэширование

1. **CSP и безопасность URL:**
   - `frontend/proxy.ts` формирует строгий CSP с одноразовым nonce и
     `'strict-dynamic'`; `'unsafe-eval'` допустим исключительно при
     `NODE_ENV === "development"`.
   - Все внешние ссылки из данных провайдеров/БД проходят через
     `safeExternalUrl` (разрешены только `http:`/`https:`).
   - Прокси-маршруты (например, `emoji-route.ts`) выставляют
     `X-Content-Type-Options: nosniff` и ограничивают размер потокового тела.
2. **Кэш ревизий и дедупликация SSR:**
   - `frontend/lib/revision-cache.ts`: при добавлении нового публичного
     маршрута обязательно обновляйте `PUBLIC_DOMAINS` (включая UUID-пути и
     новые разделы вроде `/findings/anomalous`, `/compare/dashboard`,
     `/site/summary`, `/rating/*`, `/sitemap*`).
   - Внутри одного SSR-запроса одинаковые чтения API дедуплицируются через
     `React.cache()` (`frontend/lib/request-cache.ts`).
   - Клиентский ETag-кэш в `frontend/lib/api.ts` обязан соблюдать строгий
     байтовый лимит (4 MiB LRU), чтобы процесс Next.js укладывался в
     `MemoryMax`.
3. **Согласованность UI и параметров URL:**
   - `ANOMALY_REPORT_VISIBLE=false` отключает аномальные блоки и фильтры на
     `/`, `/review`, `/findings`, `/compare`.
   - Фильтры, специфичные для площадки (например, `promotion` только для ВК),
     сбрасываются при переключении на другую площадку.
   - На `/manage` при редактировании (вкладка каналов) автообновление
     `LiveRefresh` отключено, чтобы не терять несохранённый ввод.
   - Поисковые и SEO-файлы (`sitemap.ts`, `robots.ts`) поддерживаются в
     актуальном состоянии при добавлении маршрутов и query-параметров.

---

## 7. CI/CD, бэкапы, выкатка и контракт тестов

1. **Одноразовые базы данных и Redis в CI (`ci.yml`, `tests/conftest.py`):**
   - `mranked_pytest_it` (клон мигрированной `mranked`) — общие интеграционные
     тесты сборщиков, переноса, упаковки, retention, хранилища, метрик и
     админ-сессий (`MRANKED_TEST_POSTGRES_ADMIN_DSN`,
     `MRANKED_TEST_POSTGRES_DSN` под `collector_ingest`,
     `MRANKED_TEST_STORAGE_MAINTENANCE_DSN` под `maintenance`,
     `MRANKED_TEST_METRICS_MONITOR_DSN` под `backup`, `API_WRITE_ADMIN_DB_*`).
   - `mranked_findings_it` (клон `mranked`) — тесты находок, сравнения и
     рейтингов (требуют `"findings_it"` в DSN).
   - `mranked_bot_it` (клон `mranked` с пустой `catalog.institution`) — тесты
     хранилища Telegram-бота (`MRANKED_TEST_TELEGRAM_BOT_DESTRUCTIVE=1`).
   - `mranked_anomaly_it` (клон `mranked`) — тесты воркера, хранилища и норм
     аномалий под реальными ролями `analytics_worker` и `api_read`.
   - `overview_it` (**пустая база без миграций**) — `test_overview_anomaly_counts_postgres.py`
     сам создаёт облегчённый read-model.
   - `MRANKED_TEST_REDIS_URL` — локальный `redis-server` для
     `test_shared_response_cache.py`.
   - `API_READ_DB_*` (`test_api_responses.py`, `test_live_query_budgets_postgres.py`)
     предназначены для наполненного production-снимка и **не должны**
     автоматически направляться на пустую базу CI.
2. **Гигиена репозитория (`tests/test_repository_hygiene.py`):**
   - В корне разрешены ровно 11 отслеживаемых файлов (`.dockerignore`,
     `.editorconfig`, `.env.example`, `.gitignore`, `.gitleaksignore`,
     `AGENTS.md`, `CONTRIBUTING.md`, `Makefile`, `README.md`,
     `pyproject.toml`, `requirements.txt`). Новые документы кладите в `docs/`.
   - Запрещены отслеживаемые `.env`, `.env.*`, `*.env` (кроме `*.example`),
     ключи, дампы, SQLite и сессии.
   - Все GitHub Actions закреплены 40-символьным commit SHA; все образы
     контейнеров в Dockerfile, Compose и workflow — `@sha256:` digest.
   - VEX-исключения (`docs/architecture/security/vex.json`,
     `operations/scripts/vex_ignores.py`) имеют срок действия, валидируются по
     формату ID, привязаны к конкретному lock-файлу и тесту недостижимости
     (`tests/test_collector_selectors.py`), и передаются в `pip-audit` через
     `--lines` + массив `"${ignore_args[@]}"`.
3. **Резервное копирование (`operations/scripts/dump-backup.sh`, `backup-stream.py`):**
   - `backup-stream.py` строго соблюдает переданный `reserve` (вычисленный из
     `BACKUP_RESERVE_PERCENT` / `BACKUP_RESERVE_BYTES`), без скрытых
     захардкоженных порогов.
   - Запрос списка offsite-подтверждённых бэкапов передаёт SQL через
     `docker exec -i`; ошибки запроса пишутся в stderr, сохраняя fail-closed
     удержание локальной проверенной копии.
4. **Выкатка и установка (`deploy-release.sh`, `operations/install/steps.py`):**
   - `deploy-release.sh` проверяет `config_delta`, `-- deploy: manual` /
     `migrations=yes` и свежесть бэкапа **до** `prepare_venv` и любого запуска
     кода релиза; пробный импорт выполняется через `runuser -u m-ranked-api`.
   - Установщик создаёт секреты, `.pgpass` и credentials атомарно через
     временный файл с режимом `0600 → 0400` (`_write_private_file`) и
     устанавливает `0400` на `transfer-ca.key`.
   - Все systemd-юниты, включая root oneshot (`collector-watchdog`,
     `dump-backup`, `reindex`), несут hardening-директивы и лимиты памяти/задач.

---

## 8. Частые антипаттерны ИИ-агентов (чего избегать)

При аудите и разборе прошлых сессий выявлены повторяющиеся классы дефектов.
Перед завершением задачи проверяйте себя по этому списку:

1. **Неполная связность при добавлении фичи:** добавили маршрут, фильтр или
   детектор — проверьте кэш (`PUBLIC_DOMAINS`), OpenAPI, `ANOMALY_REPORT_VISIBLE`,
   `ABSOLUTE_PATTERNS`, `check-runtime-config.py`, методологию и документацию.
2. **Скрытые захардкоженные лимиты поверх конфигурации:** не вводите молча
   пороги вроде `max(reserve, total // 5)` или жёсткие лимиты, противоречащие
   переменным окружения и документации.
3. **Молчаливые `pytest.skip()` и `2>/dev/null || true`:** сбой внешней команды
   или нехватка окружения не должны незаметно превращаться в «зелёный» статус.
4. **Заглушки, отладочные fallback-и и неучтённая память:** не оставляйте
   неограниченные словари/кэши в памяти долгоживущих процессов и не подменяйте
   неизвестные метрики нулями.
5. **Ослабление тестов под сломанную реализацию:** при падении теста сначала
   проверьте, не нарушен ли реальный инвариант; тест меняется только вместе с
   осознанным и документированным изменением контракта.
6. **Проверка ссылок и конфигов перед коммитом:**
   - `operations/scripts/check-runtime-config.py`
   - `operations/scripts/check-doc-links.py`
   - `pytest -q tests/test_repository_hygiene.py tests/test_operations_profiles.py`
