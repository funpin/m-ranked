import { first, many, normalizePlatform, parsePositiveLegacyId, type QueryValue, type SearchParams } from "./params";
import type { AnomalousPost, Finding, Platform, SortDirection } from "./types";

export type FindingsMode = "all" | "institution";
export type FindingsPeriod = "1d" | "7d" | "30d";
/** Раздел «Находок»: посты выше нормы или рейтинг аномальных постов. */
export type FindingsView = "above_norm" | "anomalous";
export type AboveNormSort = "strong_lift" | "interaction_index" | "view_index"
  | "interactions24" | "views24" | "share_index" | "published_at";
export type AnomalousSort = "anomaly" | "discounted_reactions" | "discounted_reactions_share"
  | "discounted_views" | "published_at";
export type FindingsSort = AboveNormSort | AnomalousSort;
export type FindingsSource = "all" | "post" | "account_pattern";
export type FindingsType = "text" | "photo" | "album" | "video" | "other";
export type FindingsGroup = "none" | "institution";

export const FINDINGS_PERIOD_OPTIONS = [
  { value: "1d", label: "24 ч", title: "Сутки" },
  { value: "7d", label: "7 д", title: "7 дней" },
  { value: "30d", label: "30 д", title: "30 дней" },
] as const satisfies readonly { value: FindingsPeriod; label: string; title: string }[];

export const FINDINGS_SORT_OPTIONS = [
  ["strong_lift", "Сильный взлёт"],
  ["interaction_index", "Выше своей нормы (×)"],
  ["view_index", "Охват выше нормы (×)"],
  ["interactions24", "Взаимодействия"],
  ["views24", "Просмотры"],
  ["share_index", "Репостят"],
  ["published_at", "Новые"],
] as const satisfies readonly (readonly [AboveNormSort, string])[];

/** Сортировки раздела «Аномальные посты» («Антинаходки»): по умолчанию — уровень
 *  и суммарная доля эпизодов, либо объём/доля оценок по эпизодам. */
export const ANOMALOUS_SORT_OPTIONS = [
  ["anomaly", "Сильнее аномалия"],
  ["discounted_reactions", "Реакции в эпизодах (шт.)"],
  ["discounted_reactions_share", "Доля реакций в эпизодах (%)"],
  ["discounted_views", "Просмотры в эпизодах (шт.)"],
  ["published_at", "Новые"],
] as const satisfies readonly (readonly [AnomalousSort, string])[];

export const FINDINGS_SOURCE_OPTIONS = [
  { value: "all", label: "Все", title: "Постовые аномалии (L2–L3) и посты по устойчивой схеме аккаунта" },
  { value: "post", label: "Постовые (L2–L3)", title: "Только посты с выраженной аномалией на уровне поста" },
  { value: "account_pattern", label: "По схеме аккаунта", title: "Посты из действующих устойчивых механических схем аккаунта" },
] as const satisfies readonly { value: FindingsSource; label: string; title: string }[];

export const FINDINGS_VIEW_OPTIONS = [
  { value: "above_norm", label: "Выше нормы", title: "Посты, сработавшие лучше обычного для своего аккаунта" },
  { value: "anomalous", label: "Аномальные посты", title: "Посты с самой необычной динамикой счётчиков" },
] as const satisfies readonly { value: FindingsView; label: string; title: string }[];

export const FINDINGS_TYPE_OPTIONS = [
  ["text", "Текст"], ["photo", "Фото"], ["album", "Альбом"], ["video", "Видео"], ["other", "Прочее"],
] as const satisfies readonly (readonly [FindingsType, string])[];

export type FindingsPromotion = "all" | "only" | "hide";

export const FINDINGS_PROMOTION_OPTIONS = [
  { value: "all", label: "Все посты" },
  { value: "only", label: "Только продвижение" },
  { value: "hide", label: "Без продвижения" },
] as const satisfies readonly { value: FindingsPromotion; label: string }[];

const PROMOTION_VALUES = new Set<string>(FINDINGS_PROMOTION_OPTIONS.map((option) => option.value));
const SOURCE_VALUES = new Set<string>(FINDINGS_SOURCE_OPTIONS.map((option) => option.value));
const ABOVE_NORM_SORT_ALIASES: Record<string, AboveNormSort> = {
  comment_index: "strong_lift",
  erv24: "strong_lift",
};
const ANOMALOUS_SORT_ALIASES: Record<string, AnomalousSort> = {
  anomaly_share: "discounted_reactions_share",
  anomaly_volume: "discounted_reactions",
};

export interface ParsedFindingsQuery {
  view: FindingsView;
  /** Скрыть посты аккаунтов с устойчивыми аккаунтными находками. */
  clean: boolean;
  /** Посты с пометкой «похоже на продвижение» (ВК): все, только они или без них. */
  promotion: FindingsPromotion;
  /** Источник антинаходок: все, только постовые L2–L3 или только по схеме аккаунта. */
  source: FindingsSource;
  mode: FindingsMode;
  institution: number | null;
  platform: Platform;
  period: FindingsPeriod;
  types: FindingsType[];
  sort: FindingsSort;
  direction: SortDirection;
  group: FindingsGroup;
  q: string;
}

const PERIODS = new Set<string>(FINDINGS_PERIOD_OPTIONS.map((option) => option.value));
const SORTS = new Set<string>(FINDINGS_SORT_OPTIONS.map(([value]) => value));
const ANOMALOUS_SORTS = new Set<string>(ANOMALOUS_SORT_OPTIONS.map(([value]) => value));
const TYPES: readonly FindingsType[] = FINDINGS_TYPE_OPTIONS.map(([value]) => value);

export function normalizeFindingsQuery(params: SearchParams, view: FindingsView = "above_norm"): ParsedFindingsQuery {
  const institution = parsePositiveLegacyId(first(params.institution) ?? "");
  const mode: FindingsMode = first(params.mode) === "institution" && institution !== null ? "institution" : "all";
  const period = first(params.period) ?? "";
  const sort = first(params.sort) ?? "";
  const requested = new Set(many(params.types));
  const platform = normalizePlatform(params.platform, "all");
  const resolvedSort: FindingsSort = view === "anomalous"
    ? (() => {
        const mapped = ANOMALOUS_SORT_ALIASES[sort] ?? sort;
        return ANOMALOUS_SORTS.has(mapped) ? mapped as AnomalousSort : "anomaly";
      })()
    : (() => {
        const mapped = ABOVE_NORM_SORT_ALIASES[sort] ?? sort;
        return SORTS.has(mapped) && sortAvailable(mapped as AboveNormSort, platform)
          ? mapped as AboveNormSort : "strong_lift";
      })();
  const rawPromotion = first(params.promotion) ?? "";
  const promotion: FindingsPromotion = (platform === "all" || platform === "vk") && PROMOTION_VALUES.has(rawPromotion)
    ? rawPromotion as FindingsPromotion
    : "all";
  const rawSource = first(params.source) ?? "";
  const source: FindingsSource = view === "anomalous" && SOURCE_VALUES.has(rawSource)
    ? rawSource as FindingsSource
    : "all";
  return {
    view,
    clean: first(params.clean) === "1",
    promotion,
    source,
    mode,
    institution: mode === "institution" ? institution : null,
    platform,
    period: PERIODS.has(period) ? period as FindingsPeriod : "7d",
    types: TYPES.filter((value) => requested.has(value)),
    sort: resolvedSort,
    direction: first(params.direction) === "asc" ? "asc" : "desc",
    group: mode === "all" && first(params.group) === "institution" ? "institution" : "none",
    q: (first(params.q) ?? "").trim(),
  };
}

/** Выдача, которую страница открывает без параметров и которую греет прогрев кэша. */
export const DEFAULT_FINDINGS_QUERY: ParsedFindingsQuery = Object.freeze(normalizeFindingsQuery({}));

export function findingsHrefQuery(query: ParsedFindingsQuery): Record<string, QueryValue> {
  return {
    clean: query.clean ? "1" : undefined,
    promotion: query.promotion === "all" ? undefined : query.promotion,
    source: query.view === "anomalous" && query.source !== "all" ? query.source : undefined,
    mode: query.mode === "institution" ? "institution" : undefined,
    institution: query.institution ?? undefined,
    platform: query.platform,
    period: query.period,
    types: query.types,
    sort: query.sort,
    direction: query.direction,
    group: query.group === "institution" ? "institution" : undefined,
    q: query.q || undefined,
  };
}

const indexFormat = new Intl.NumberFormat("ru-RU", { minimumFractionDigits: 1, maximumFractionDigits: 1 });

export function formatIndex(value: number | null): string {
  return value === null ? "—" : `×${indexFormat.format(value)}`;
}

/** Не больше одной пометки на строку: возраст важнее уровня анализа. */
export function findingBadge(row: Finding, anomaliesVisible: boolean): string | null {
  if (row.preliminary && row.ageHours !== null) return `предварительно, ${row.ageHours} ч`;
  if (row.ageHours !== null && row.ageHours < 24) return `по ${row.ageHours}-му часу`;
  if (!anomaliesVisible) return null;
  if (row.anomalyLevel === 1) return "слабый сигнал";
  if (row.anomalyLevel === null) return "не проверен";
  return null;
}

export const INSTITUTION_STORAGE_KEY = "m-ranked-findings-institution";

export function rememberInstitution(storage: Pick<Storage, "setItem"> | null, id: number): void {
  try { storage?.setItem(INSTITUTION_STORAGE_KEY, String(id)); } catch { /* приватный режим: только удобство */ }
}

export function recallInstitution(storage: Pick<Storage, "getItem"> | null): number | null {
  try { return parsePositiveLegacyId(storage?.getItem(INSTITUTION_STORAGE_KEY) ?? ""); } catch { return null; }
}

/** Адрес раздела: у каждого раздела своя страница и свой бандл. */
export function findingsPath(view: FindingsView): string {
  return view === "anomalous" ? "/findings/anomalous" : "/findings";
}

/** Тот же отбор в другом разделе: сортировка и источник у разделов свои и сбрасываются. */
export function viewHrefQuery(query: ParsedFindingsQuery): Record<string, QueryValue> {
  return { ...findingsHrefQuery(query), sort: undefined, direction: undefined, source: undefined };
}

/** Репосты отдаёт только ВКонтакте. */
function sortAvailable(sort: AboveNormSort, platform: Platform): boolean {
  if (sort === "share_index") return platform === "all" || platform === "vk";
  return true;
}

export function sortOptionsFor(platform: Platform, view: FindingsView = "above_norm"): readonly (readonly [FindingsSort, string])[] {
  if (view === "anomalous") return ANOMALOUS_SORT_OPTIONS;
  return FINDINGS_SORT_OPTIONS.filter(([value]) => sortAvailable(value, platform));
}

/** Индекс, который показывает колонка: по выбранной мере «выше нормы». */
export function findingIndex(row: Finding, sort: FindingsSort): { value: number | null; norm: number | null; noun: string } {
  if (sort === "view_index") return { value: row.viewIndex, norm: row.viewNorm, noun: "просмотров" };
  if (sort === "share_index") return { value: row.shareIndex, norm: row.shareNorm, noun: "репостов" };
  return { value: row.interactionIndex, norm: row.interactionNorm, noun: "взаимодействий" };
}

const PERIOD_DAYS: Record<FindingsPeriod, number> = { "1d": 1, "7d": 7, "30d": 30 };
const dayMonth = new Intl.DateTimeFormat("ru-RU", { timeZone: "Europe/Moscow", day: "2-digit", month: "2-digit" });

/** Окно выборки: период отсчитывается от момента данных, а не от «сейчас». */
export function periodRange(asOf: string, period: FindingsPeriod): string {
  const end = new Date(asOf);
  const start = new Date(end.getTime() - PERIOD_DAYS[period] * 86_400_000);
  return `${dayMonth.format(start)} – ${dayMonth.format(end)}`;
}

const VISIT_KEY = "m-ranked-findings-visit";

/** Момент прошлого визита. В пределах сессии он закреплён, чтобы
 *  перезагрузка не снимала пометки «новое»; в localStorage пишется текущий. */
export function previousVisit(local: Pick<Storage, "getItem" | "setItem"> | null,
  session: Pick<Storage, "getItem" | "setItem"> | null, now: number): number | null {
  try {
    const pinned = session?.getItem(VISIT_KEY);
    if (pinned !== null && pinned !== undefined) return pinned === "none" ? null : Number(pinned) || null;
    const stored = Number(local?.getItem(VISIT_KEY) ?? "");
    const previous = Number.isFinite(stored) && stored > 0 ? stored : null;
    session?.setItem(VISIT_KEY, previous === null ? "none" : String(previous));
    local?.setItem(VISIT_KEY, String(now));
    return previous;
  } catch {
    return null;
  }
}

export function isNewSince(row: Pick<Finding, "publishedAt">, visit: number | null): boolean {
  return visit !== null && row.publishedAt !== null && Date.parse(row.publishedAt) > visit;
}

const shareFormat = new Intl.NumberFormat("ru-RU", { style: "percent", maximumFractionDigits: 0 });
const METRIC_GENITIVE: Record<string, string> = {
  views: "просмотров", reactions: "реакций", comments: "комментариев", shares: "репостов",
};

/** «+1 000 просмотров · 83 % итога»: сколько и какая доля метрики пришла в участке признака. */
export function anomalyGrowthText(growth: number | null, share: number | null, metric: string | null,
  format: (value: number) => string): { headline: string; detail: string | null } {
  if (share === null || growth === null || metric === null) return { headline: "—", detail: null };
  return {
    headline: shareFormat.format(share),
    detail: `+${format(growth)} ${METRIC_GENITIVE[metric] ?? metric}`,
  };
}

export interface AnomalousEstimate {
  headline: string;
  detail: string | null;
  secondary: string | null;
  tooltip: string;
}

/** Показывает полные постовые оценки объёма в эпизодах/схемах (discountedReactions,
 *  discountedViews) и мягко подхватывает старые поля, пока пост не пересчитан. */
export function anomalousEstimateSummary(
  row: Pick<AnomalousPost, "discountedReactions" | "discountedReactionsShare" | "discountedViews" | "discountedViewsShare" | "anomalyGrowth" | "anomalyShare" | "anomalyMetric">,
  sort: FindingsSort,
  format: (value: number) => string,
): AnomalousEstimate {
  const reactions = typeof row.discountedReactions === "number" && row.discountedReactions > 0
    ? {
        headline: row.discountedReactionsShare != null ? shareFormat.format(row.discountedReactionsShare) : `+${format(row.discountedReactions)}`,
        detail: row.discountedReactionsShare != null ? `+${format(row.discountedReactions)} реакций` : "реакций в эпизодах",
        inline: `+${format(row.discountedReactions)} реакций${row.discountedReactionsShare != null ? ` (${shareFormat.format(row.discountedReactionsShare)})` : ""}`,
      }
    : null;
  const views = typeof row.discountedViews === "number" && row.discountedViews > 0
    ? {
        headline: row.discountedViewsShare != null ? shareFormat.format(row.discountedViewsShare) : `+${format(row.discountedViews)}`,
        detail: row.discountedViewsShare != null ? `+${format(row.discountedViews)} просмотров` : "просмотров в эпизодах",
        inline: `+${format(row.discountedViews)} просмотров${row.discountedViewsShare != null ? ` (${shareFormat.format(row.discountedViewsShare)})` : ""}`,
      }
    : null;
  const [primary, second] = (sort === "discounted_views" ? [views, reactions] : [reactions, views])
    .filter((entry): entry is NonNullable<typeof entry> => entry != null);
  if (primary) {
    const tipParts = [primary, second].filter((entry): entry is NonNullable<typeof entry> => entry != null)
      .map((entry) => entry.inline);
    return {
      headline: primary.headline,
      detail: primary.detail,
      secondary: second ? second.inline : null,
      tooltip: `Оценка прироста в эпизодах необычной динамики или по схеме аккаунта: ${tipParts.join("; ")}.`,
    };
  }
  const legacy = anomalyGrowthText(row.anomalyGrowth, row.anomalyShare, row.anomalyMetric, format);
  const tooltip = legacy.detail
    ? `${legacy.detail} пришло в участке признака — ${legacy.headline} итогового значения на момент анализа.`
    : "Доля ещё не посчитана: пост проанализирован до появления этой меры и получит её при следующем анализе.";
  return { headline: legacy.headline, detail: legacy.detail, secondary: null, tooltip };
}

/** Короткие однострочные подписи для компактных чипов схем аккаунта в таблице «Антинаходок». */
export const ACCOUNT_PATTERN_SHORT_LABELS: Record<string, string> = {
  early_pack: "Стартовый пакет",
  regular_reactions: "Ровный отклик",
  late_growth: "Поздний рост",
  late_engagement: "Поздний хвост",
  synchronous_waves: "Синхронные волны",
  engagement_shift: "Скачок ERV",
  night_reactions: "Ночные реакции",
  view_packs: "Пакеты просмотров",
  view_waves: "Волны просмотров",
  level3_share: "Высокая доля L3",
  promotion: "Продвижение ВК",
  early_response: "Ранний отклик",
  organized_response: "Организованный отклик",
  reaction_view_link: "Расцепленный рост",
};

export function accountPatternShortLabel(kind: string): string {
  return ACCOUNT_PATTERN_SHORT_LABELS[kind] ?? kind;
}

/** Устойчивые (статус 2) находки аккаунта поста — первыми. */
export function hasPersistentFindings(row: { accountFindings: readonly { status: number }[] }): boolean {
  return row.accountFindings.some((item) => item.status === 2);
}
