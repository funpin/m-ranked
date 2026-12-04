/** Справочник открытого API: русские описания к методам, которые генератор
 *  (scripts/generate-openapi.mjs) выбрал из контракта как публичные. Новый
 *  публичный метод без описания здесь не пройдёт модульный тест. */
import digest from "./api-reference.generated.json";

export type ApiParameter = {
  name: string; in: "query" | "path"; required: boolean; type: string;
  enum?: (string | number | boolean)[]; default?: string | number | boolean; minimum?: number; maximum?: number;
};
export type ApiOperation = {
  operationId: string; path: string; summary: string; parameters: ApiParameter[];
  response: string | null; fields: { name: string; type: string }[];
};

export const API_DIGEST = digest as { sourceSha256: string; version: string; operations: ApiOperation[] };

export const API_SECTIONS = [
  { id: "overview", title: "Обзор и статистика" },
  { id: "comparison", title: "Сравнение" },
  { id: "accounts", title: "Вузы и аккаунты" },
  { id: "publications", title: "Публикации" },
  { id: "rating", title: "Рейтинг" },
  { id: "service", title: "Сводка и ревизия" },
] as const;
type SectionId = (typeof API_SECTIONS)[number]["id"];

type OperationText = { section: SectionId; title: string; text: string; example?: string };

/** Пример в запросе: `{uuid}` и подобное подставляется вместо параметров пути. */
export const OPERATION_TEXT: Record<string, OperationText> = {
  getOverview: {
    section: "overview", title: "Обзор вузов",
    text: "Данные страницы /review: карточки вузов с приростом просмотров, реакций, комментариев и репостов за период и медианами по публикациям. Постранично, с курсором.",
    example: "/api/v1/overview?platform=vk&period=7d&limit=10",
  },
  getStatistics: {
    section: "overview", title: "Накопленные показатели (устарел)",
    text: "Устарел, используйте /api/v1/findings; к странице «Находки» не относится. Накопленные показатели публикаций (view=publications) или вузов (view=entities) за период с сортировками и поиском.",
    example: "/api/v1/statistics?platform=telegram&period=30d&limit=20",
  },
  getFindings: {
    section: "overview", title: "Находки: выше нормы",
    text: "Раздел «Выше нормы» страницы /findings: посты, сработавшие лучше обычного для своего аккаунта, с индексом к норме на возрасте до 24 часов и сортировкой по умолчанию «Сильный взлёт» (strong_lift). Все вузы или один вуз, группировка по вузам, скрытие аккаунтов с устойчивыми находками (clean=1), курсор.",
    example: "/api/v1/findings?platform=vk&period=7d&limit=20",
  },
  getAnomalousFindings: {
    section: "overview", title: "Находки: аномальные посты",
    text: "Раздел «Аномальные посты» (страница /findings/anomalous): посты периода с выраженной аномалией (уровни 2–3) и участники устойчивых механических схем аккаунта (фильтр source: all, post, account_pattern), с оценками реакций и просмотров в эпизодах и сортировками по объёму и доле прироста. Те же фильтры, что у «Выше нормы».",
    example: "/api/v1/findings/anomalous?platform=vk&period=7d&limit=20",
  },
  getComparisonDashboard: {
    section: "comparison", title: "Панель сравнения",
    text: "Все вузы сразу: медианы через 24 часа, кривые накопления по часам жизни поста, публикации и доля аномалий по дням, время выхода.",
    example: "/api/v1/compare/dashboard?period=30d",
  },
  getComparisonInstitutionTiming: {
    section: "comparison", title: "Время и форматы вуза",
    text: "Когда один вуз публикует и какие форматы использует: те же разрезы, что у панели сравнения, — день недели и час выхода по Москве, форматы и медианы просмотров через 24 часа.",
    example: "/api/v1/compare/institutions/{institutionId}/timing?period=30d",
  },
  getComparison: {
    section: "comparison", title: "Сравнение выбранных вузов",
    text: "Кривые одной метрики для выбранных вузов или каналов на постоянной когорте публикаций до заданного часа.",
    example: "/api/v1/compare?platform=telegram&horizonHours=24&metric=views&aggregation=median",
  },
  getComparisonCandidates: {
    section: "comparison", title: "Кого можно сравнить",
    text: "Список вузов или каналов площадки, доступных для сравнения, с курсором.",
    example: "/api/v1/compare/candidates?platform=vk&limit=20",
  },
  getInstitution: {
    section: "accounts", title: "Вуз",
    text: "Показатели вуза на площадке за период по его числовому идентификатору.",
    example: "/api/v1/institutions/1?platform=all&period=7d",
  },
  getInstitutionAccounts: {
    section: "accounts", title: "Аккаунты вуза",
    text: "Аккаунты вуза на площадках с их показателями, постранично.",
    example: "/api/v1/institutions/1/accounts?platform=all",
  },
  getAccount: {
    section: "accounts", title: "Аккаунт",
    text: "Аккаунт площадки: название, ссылка, подписчики, состояние сбора и сводка по публикациям.",
    example: "/api/v1/accounts/{uuid}",
  },
  getAccountPublications: {
    section: "accounts", title: "Публикации аккаунта",
    text: "Публикации аккаунта с последними значениями счётчиков, постранично; можно выбрать день.",
    example: "/api/v1/accounts/{uuid}/publications?limit=20",
  },
  getAccountAnomalyLevels: {
    section: "accounts", title: "Уровни анализа по аккаунту",
    text: "Уровни анализа динамики проанализированных публикаций аккаунта.",
    example: "/api/v1/accounts/{uuid}/anomaly-levels",
  },
  getAccountTailProfile: {
    section: "accounts", title: "Отклик на старые публикации",
    text: "Доля реакций на просмотры постов в возрасте 4–14 суток и дальнего окна 14–30 суток (farTail) относительно первых суток — в сравнении с другими аккаунтами площадки по постам за 4–30 суток. Уровень null — метод воздержался, причина в abstainReason.",
    example: "/api/v1/accounts/{uuid}/tail-profile",
  },
  getAccountAnomalyFindings: {
    section: "accounts", title: "Аккаунтные находки",
    text: "Закономерности, видимые только на многих постах аккаунта за 30 дней, в сравнении с другими аккаунтами площадки: повторяющийся стартовый пакет реакций, слишком ровный отклик, необычный поздний отклик. Считаются отдельно от уровней публикаций.",
    example: "/api/v1/accounts/{uuid}/anomaly-findings",
  },
  getAccountDailySeries: {
    section: "accounts", title: "Динамика аккаунта по дням",
    text: "Публикации, медианы и суточные суммы реакций и просмотров за последние 7 или 30 полных дней и сегодняшние сутки (последняя точка, ещё не закончена).",
    example: "/api/v1/accounts/{uuid}/daily-series?days=30",
  },
  getPublication: {
    section: "publications", title: "Публикация",
    text: "Публикация и последние значения её счётчиков с отметками качества.",
    example: "/api/v1/publications/{uuid}",
  },
  getPublicationHistory: {
    section: "publications", title: "История замеров",
    text: "Все замеры публикации по времени — те самые точки, из которых строится график. До 3000 за запрос, дальше — по курсору.",
    example: "/api/v1/publications/{uuid}/history?limit=3000",
  },
  getPublicationAnomalyAnalysis: {
    section: "publications", title: "Анализ динамики публикации",
    text: "Итоговый уровень, исходный уровень до контекстной проверки, признаки, качество данных и контекст продвижения или ленты ВК (promotion). Поля recheckReason и recheckMethodVersion заполняются только после пересмотра. Пост без анализа — уровень null и статус pending.",
    example: "/api/v1/publications/{uuid}/anomaly-analysis",
  },
  getRatingForecastMonths: {
    section: "rating", title: "Месяцы прогноза М-Рейтинга",
    text: "Месяцы, за которые есть ночной снимок прогноза, новые первыми, и статус снимка: месяц идёт, итоговый прогноз, опубликован, ретроспективный расчёт.",
    example: "/api/v1/rating/forecast/months",
  },
  getRatingForecast: {
    section: "rating", title: "Прогноз М-Рейтинга по соцсетям",
    text: "Прогнозные места вузов в официальном М-Рейтинге по соцсетям — общий, MAX, VK и Rutube — среди всех вузов рейтинга, с диапазоном при типичной ошибке. Для опубликованного месяца — ещё фактические места.",
    example: "/api/v1/rating/forecast?month=2026-09",
  },
  getRatingCleanMonths: {
    section: "rating", title: "Месяцы М-Рейтинга без накрутки",
    text: "Месяцы, за которые есть снимок М-Рейтинга без накрутки, новые первыми.",
    example: "/api/v1/rating/clean/months",
  },
  getRatingClean: {
    section: "rating", title: "М-Рейтинг без накрутки",
    text: "Балл соцсетей М-Рейтинга, пересчитанный без замеренной накрутки VK и MAX: пакетов реакций и просмотров на постах с явными признаками и лишних поздних реакций аккаунтов с ровным откликом и длинным хвостом. Места — среди всех вузов рейтинга; для опубликованного месяца сдвиг вычитается из официального балла, для текущего — из прогноза. Статистическая оценка, а не доказательство.",
    example: "/api/v1/rating/clean?month=2026-10",
  },
  getOwnRatingMonths: {
    section: "rating", title: "Месяцы нашего рейтинга",
    text: "Месяцы, за которые есть снимок нашего рейтинга, новые первыми, со статусом: идёт, уточняется до 7-го, закрыт.",
    example: "/api/v1/rating/own/months",
  },
  getOwnRating: {
    section: "rating", title: "Наш рейтинг",
    text: "Собственный открытый рейтинг вузов по соцсетям: Telegram, VK, MAX и Rutube по 25 %; балл площадки — дни с публикациями, просмотры поста на студента и реакции на просмотр. Замеренная накрутка вычитается до расчёта, rawRank — место без вычета. Статистическая оценка, а не доказательство.",
    example: "/api/v1/rating/own?month=2026-11",
  },
  getSiteSummary: {
    section: "service", title: "Сводка проекта",
    text: "Число вузов, аккаунтов по площадкам, публикаций и замеров. Пересчитывается раз в сутки.",
    example: "/api/v1/site/summary",
  },
  getDatasetRevision: {
    section: "service", title: "Ревизия данных",
    text: "Номер последней опубликованной ревизии данных и её время. Ответы остальных методов несут ту же ревизию.",
    example: "/api/v1/revision",
  },
};

/** Русские описания общих параметров; остальное — по контракту. */
export const PARAMETER_TEXT: Record<string, string> = {
  platform: "Площадка; all — все сразу.",
  period: "Окно расчёта; доступные значения зависят от метода и указаны рядом.",
  q: "Поиск по названию, до 200 символов.",
  sort: "Поле сортировки.",
  direction: "Направление сортировки.",
  limit: "Сколько записей вернуть.",
  cursor: "Курсор следующей страницы из прошлого ответа.",
  revision: "Закрепить ответ за ревизией данных.",
  legacyId: "UUID (или прежний числовой идентификатор).",
  accountId: "UUID аккаунта.",
  legacyType: "Тип прежнего числового идентификатора; для UUID не нужен.",
  view: "Публикации или вузы.",
  day: "Только публикации этого дня (ГГГГ-ММ-ДД).",
  horizonHours: "До какого часа жизни поста строить кривую.",
  includePartial: "Включать посты, ещё не дожившие до этого часа.",
  metric: "Метрика кривой.",
  aggregation: "Сумма или медиана.",
  institutionLimit: "Сколько вузов вернуть.",
  channels: "Каналы Telegram для сравнения.",
  institutions: "Вузы для сравнения.",
  selectionCursor: "Курсор выбора.",
  publication_sort: "Сортировка публикаций.",
  publication_direction: "Направление сортировки публикаций.",
  entity_sort: "Сортировка вузов.",
  entity_direction: "Направление сортировки вузов.",
};

export function operationsBySection() {
  return API_SECTIONS.map((section) => ({
    ...section,
    operations: API_DIGEST.operations
      .filter((operation) => OPERATION_TEXT[operation.operationId]?.section === section.id)
      .map((operation) => ({ ...operation, ...OPERATION_TEXT[operation.operationId]! })),
  })).filter((section) => section.operations.length > 0);
}

export function operationAnchor(operationId: string) {
  return operationId.replace(/^get/, "").replace(/[A-Z]/g, (letter, index) => `${index ? "-" : ""}${letter.toLowerCase()}`);
}
