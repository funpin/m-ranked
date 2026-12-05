import { CompareDashboardSkeleton } from "@/components/compare/compare-skeleton";
import { Skeleton } from "@/components/ui/skeleton";
import { PageHeader } from "@/components/ui";
import { cn } from "@/lib/utils";
import {
  FILTER_DIRECTION_CLASS,
  FILTER_PERIOD_CLASS,
  FILTER_PLATFORM_CLASS,
  FILTER_SEARCH_CLASS,
  FILTER_SORT_CLASS,
  FILTER_TOOLBAR_CLASS,
} from "@/components/filter-toolbar";
import {
  FINDINGS_DIRECTION_CLASS, FINDINGS_FILTERS_CLASS, FINDINGS_MODE_CLASS, FINDINGS_PERIOD_CLASS, FINDINGS_PLATFORM_CLASS, FINDINGS_SEARCH_CLASS, FINDINGS_SORT_CLASS, FINDINGS_TOOLBAR_CLASS,
} from "@/components/findings/toolbar";

const CHANNEL_PLATFORMS = new Set(["telegram", "vk", "max", "rutube"]);

function queryValue(href: string, key: string): string | null {
  const index = href.indexOf("?");
  if (index < 0) return null;
  return new URLSearchParams(href.slice(index + 1)).get(key);
}

/**
 * Шапка страницы и полоса фильтров при переходе.
 *
 * Заголовок и описание не зависят от данных, которых мы ждём, поэтому их
 * незачем прятать: они известны по адресу, куда идём, и появляются сразу.
 * Все ячейки сетки — `w-full`, чтобы повторять реальную ширину на всех экранах.
 */
function Chrome({ title, description, controls = 3 }: {
  title: string; description: string; controls?: number;
}) {
  return (
    <>
      <PageHeader title={title} description={description} />
      <div className={FILTER_TOOLBAR_CLASS} aria-hidden="true">
        <div className={FILTER_PLATFORM_CLASS}><Skeleton className="h-8 w-full" /></div>
        {controls > 0 ? <div className={FILTER_PERIOD_CLASS}><Skeleton className="h-8 w-full" /></div> : null}
        {controls > 2 ? <div className={FILTER_DIRECTION_CLASS}><Skeleton className="h-8 w-full" /></div> : null}
        {controls > 1 ? <div className={FILTER_SORT_CLASS}><Skeleton className="h-8 w-full" /></div> : null}
        <div className={FILTER_SEARCH_CLASS}><Skeleton className="h-8 w-full" /></div>
      </div>
    </>
  );
}

/** Полоса «Находок»: шапка, вкладки раздела и сетка фильтров.
 *  Колонка «Фильтры» на xl имеет размер `auto`, поэтому скелетон держит
 *  собственную ширину (`xl:w-24`), иначе дорожка схлопывается в ноль. */
function FindingsChrome({ anomalous = false }: { anomalous?: boolean }) {
  return (
    <>
      <PageHeader
        title="Находки"
        description={anomalous
          ? "Посты с необычной динамикой счётчиков и участники устойчивых схем аккаунта."
          : "Посты, которые сработали лучше обычного для своего аккаунта."}
      />
      <div className="bg-muted mb-3 inline-grid w-full grid-cols-2 gap-1 rounded-lg p-[3px] sm:w-auto" aria-hidden="true">
        <Skeleton className={cn("h-7 w-full rounded-md sm:w-32", !anomalous ? "bg-background/80" : "bg-background/40")} />
        <Skeleton className={cn("h-7 w-full rounded-md sm:w-40", anomalous ? "bg-background/80" : "bg-background/40")} />
      </div>
      <div className={FINDINGS_TOOLBAR_CLASS} aria-hidden="true">
        <div className={FINDINGS_MODE_CLASS}><Skeleton className="h-8 w-full" /></div>
        <div className={FINDINGS_PLATFORM_CLASS}><Skeleton className="h-8 w-full" /></div>
        <div className={FINDINGS_PERIOD_CLASS}><Skeleton className="h-8 w-full" /></div>
        <div className={FINDINGS_DIRECTION_CLASS}><Skeleton className="h-8 w-full" /></div>
        <div className={FINDINGS_SORT_CLASS}><Skeleton className="h-8 w-full" /></div>
        <div className={FINDINGS_FILTERS_CLASS}><Skeleton className="h-8 w-full xl:w-24" /></div>
        <div className={FINDINGS_SEARCH_CLASS}><Skeleton className="h-8 w-full" /></div>
      </div>
    </>
  );
}

/** Компактная сводка выборки и покрытия над сеткой карточек «Все соцсети». */
function CoverageSummarySkeleton() {
  return (
    <div className="bg-card mb-5 grid grid-cols-2 gap-3 rounded-xl border p-3 shadow-sm sm:grid-cols-3 sm:gap-4" aria-hidden="true">
      <div className="flex min-w-0 items-center gap-2.5">
        <Skeleton className="size-4 shrink-0" />
        <div className="grid min-w-0 gap-1.5">
          <Skeleton className="h-5 w-10" />
          <Skeleton className="h-3 w-24 max-w-full" />
        </div>
      </div>
      <div className="flex min-w-0 items-center gap-2.5 border-l pl-3 sm:pl-4">
        <Skeleton className="size-4 shrink-0" />
        <div className="grid min-w-0 gap-1.5">
          <Skeleton className="h-5 w-12" />
          <Skeleton className="h-3 w-24 max-w-full" />
        </div>
      </div>
      <div className="col-span-2 grid min-w-0 content-center gap-2 border-t pt-3 sm:col-span-1 sm:border-t-0 sm:border-l sm:pt-0 sm:pl-4">
        <div className="flex items-center gap-2">
          <Skeleton className="size-4 shrink-0" />
          <Skeleton className="h-5 w-12" />
          <Skeleton className="h-3 w-24 max-w-full" />
        </div>
        <Skeleton className="h-1.5 w-full rounded-full" />
        <Skeleton className="h-2.5 w-20" />
      </div>
    </div>
  );
}

/** Одна карточка вуза или канала: повторяет внутреннюю разбивку `OverviewCard`. */
function CardShape({ mode = "all" }: { mode?: "all" | "channel" }) {
  const all = mode === "all";
  return (
    <div className={cn("bg-card flex min-w-0 flex-col rounded-xl border p-5 pt-6 shadow-sm", all && "min-h-[310px]")}>
      <div>
        <Skeleton className="h-5 w-3/4" />
        <Skeleton className="mt-1.5 h-3.5 w-1/2" />
      </div>
      {all ? (
        <div className="mt-2.5 flex flex-wrap gap-1.5">
          {Array.from({ length: 4 }, (_, index) => <Skeleton key={index} className="h-7 w-12 rounded-md" />)}
        </div>
      ) : null}
      <div className="mt-3">
        <div className="flex flex-wrap gap-1.5">
          <Skeleton className="h-6 w-12 rounded-md" />
          <Skeleton className="h-6 w-12 rounded-md" />
          <Skeleton className="h-6 w-12 rounded-md" />
        </div>
        <Skeleton className="mt-2 h-1.5 w-full rounded-full" />
        <Skeleton className="mt-1 h-3 w-28" />
      </div>
      {all ? (
        <div className="my-4 grid flex-1 grid-cols-2 content-start gap-x-5 gap-y-4">
          {Array.from({ length: 4 }, (_, cell) => (
            <div key={cell} className="grid min-w-0 gap-1.5">
              <Skeleton className="h-3.5 w-20 max-w-full" />
              <Skeleton className="h-7 w-16" />
              <Skeleton className="h-4 w-12" />
            </div>
          ))}
        </div>
      ) : (
        <div className="my-4 grid flex-1 content-start gap-4">
          <div className="grid grid-cols-2 gap-x-5">
            {Array.from({ length: 2 }, (_, cell) => (
              <div key={cell} className="grid min-w-0 gap-1.5">
                <Skeleton className="h-3.5 w-20 max-w-full" />
                <Skeleton className="h-7 w-16" />
                <Skeleton className="h-4 w-12" />
              </div>
            ))}
          </div>
          <div className="border-border/60 grid grid-cols-2 gap-x-5 border-t pt-3">
            {Array.from({ length: 2 }, (_, cell) => (
              <div key={cell} className="grid min-w-0 gap-1.5">
                <Skeleton className="h-3.5 w-20 max-w-full" />
                <Skeleton className="h-7 w-16" />
                <Skeleton className="h-4 w-12" />
              </div>
            ))}
          </div>
        </div>
      )}
      <div className="mt-auto flex items-center justify-between gap-2 border-t pt-3">
        <Skeleton className="h-5 w-16" />
        <Skeleton className="h-5 w-24" />
      </div>
    </div>
  );
}

/** Сетка карточек вуза вместе с шапкой и сводкой покрытия. */
export function CardGridSkeleton({ count = 8, chrome = true, mode = "all" }: {
  count?: number; chrome?: boolean; mode?: "all" | "channel";
}) {
  const all = mode === "all";
  return (
    <>
      {chrome ? (
        <Chrome
          title={all ? "Обзор вузов" : "Обзор каналов"}
          description={all
            ? "Суммарная активность официальных соцсетей каждого вуза за выбранный период."
            : "Прирост показателей всех постов в базе за выбранный период, а не только новых."}
        />
      ) : null}
      <div className="min-w-0" role="status" aria-live="polite">
        <span className="sr-only">Загрузка карточек</span>
        {all ? <CoverageSummarySkeleton /> : null}
        <div className="reveal grid grid-cols-[repeat(auto-fill,minmax(270px,1fr))] gap-4">
          {Array.from({ length: count }, (_, index) => <CardShape key={index} mode={mode} />)}
        </div>
      </div>
    </>
  );
}

/** Универсальная таблица для экранов со списком строк. */
export function TableSkeleton({ rows = 10, chrome = true }: { rows?: number; chrome?: boolean }) {
  return (
    <>
      {chrome ? (
        <Chrome
          title="Статистика публикаций"
          description="Накопленные результаты публикаций, вышедших в выбранный период."
          controls={3}
        />
      ) : null}
      <div className="bg-card min-w-0 rounded-xl border p-4 shadow-sm sm:p-5" role="status" aria-live="polite">
        <span className="sr-only">Загрузка таблицы</span>
        <Skeleton className="h-5 w-40 max-w-full" />
        <div className="reveal mt-5 grid gap-3">
          {Array.from({ length: rows }, (_, index) => <Skeleton key={index} className="h-8 w-full" />)}
        </div>
      </div>
    </>
  );
}

/** Находки меняют представление в том же breakpoint (`lg`), что и результат:
 *  таблица от 1024 px, 2 колонки карточек на планшете (`md`) и 1 на телефоне. */
export function FindingsSkeleton({ rows = 6, chrome = true, anomalous = false }: {
  rows?: number;
  chrome?: boolean;
  anomalous?: boolean;
}) {
  return (
    <>
      {chrome ? <FindingsChrome anomalous={anomalous} /> : null}
      <section className="min-w-0 space-y-3" role="status" aria-live="polite">
        <span className="sr-only">Загрузка находок</span>
        <div className="grid min-w-0 gap-3 md:grid-cols-2 lg:hidden">
          {Array.from({ length: Math.min(rows, 6) }, (_, index) => (
            <div key={index} className="bg-card min-w-0 rounded-xl border p-4 shadow-sm">
              <div className="flex min-w-0 items-start justify-between gap-3">
                <div className="min-w-0 flex-1 space-y-2">
                  <Skeleton className="h-4 w-3/4" />
                  <Skeleton className="h-3 w-1/2" />
                </div>
                <div className="grid shrink-0 justify-items-end gap-1">
                  <Skeleton className="h-6 w-14" />
                  <Skeleton className="h-3 w-10" />
                </div>
              </div>
              {anomalous ? (
                <div className="mt-2.5 flex flex-wrap gap-1.5">
                  <Skeleton className="h-5 w-32 rounded-full" />
                  <Skeleton className="h-5 w-24 rounded-md" />
                </div>
              ) : null}
              <div className={cn("mt-3 grid gap-2", anomalous ? "grid-cols-2" : "grid-cols-3")}>
                {Array.from({ length: anomalous ? 2 : 3 }, (_, metric) => (
                  <div key={metric} className="grid min-w-0 gap-1">
                    <Skeleton className="h-3 w-4/5" />
                    <Skeleton className="h-5 w-3/5" />
                  </div>
                ))}
              </div>
              <div className="mt-3 flex items-center gap-2">
                <Skeleton className="h-9 min-w-0 flex-1 rounded-md" />
                {!anomalous ? <Skeleton className="h-7 w-16 shrink-0 rounded-md" /> : null}
                <Skeleton className="size-9 shrink-0 rounded-md" />
              </div>
            </div>
          ))}
        </div>
        <div className="bg-card hidden min-w-0 rounded-xl border p-5 shadow-sm lg:block">
          <div className="grid gap-3">
            <Skeleton className="h-7 w-full opacity-60" />
            {Array.from({ length: rows }, (_, index) => (
              <div key={index} className="grid grid-cols-[minmax(14rem,2fr)_repeat(4,minmax(0,1fr))_2.25rem] items-center gap-3">
                <div className="grid min-w-0 gap-1">
                  <Skeleton className="h-4 w-4/5" />
                  <Skeleton className="h-3 w-2/5" />
                </div>
                <Skeleton className="h-5 w-16" />
                <Skeleton className="h-5 w-20" />
                <Skeleton className="h-5 w-14" />
                <Skeleton className="h-5 w-14" />
                <Skeleton className="size-8 rounded-md" />
              </div>
            ))}
          </div>
        </div>
      </section>
    </>
  );
}

const RATING_DESCRIPTIONS: Record<"forecast" | "own" | "clean", string> = {
  forecast: "Оценка места вуза в официальном М-Рейтинге Минобрнауки по соцсетям — по нашим данным, до публикации официального списка.",
  own: "Собственный открытый рейтинг вузов по соцсетям по нашим данным отслеживания.",
  clean: "Пересчёт соцсетей М-Рейтинга с вычетом статистически необычной активности VK и MAX.",
};

/** Страницы раздела «Рейтинг» (`/rating`, `/rating/own`, `/rating/clean`). */
export function RatingSkeleton({ chrome = true, variant = "forecast", rows = 10 }: {
  chrome?: boolean;
  variant?: "forecast" | "own" | "clean";
  rows?: number;
}) {
  return (
    <>
      {chrome ? (
        <>
          <PageHeader title="Рейтинг" description={RATING_DESCRIPTIONS[variant]} />
          <div
            className={cn(
              "bg-muted mb-5 inline-grid w-full max-w-full gap-1 rounded-lg p-[3px] sm:w-auto",
              variant === "clean" ? "grid-cols-1 sm:grid-cols-3" : "grid-cols-2",
            )}
            aria-hidden="true"
          >
            <Skeleton className={cn("h-7 w-full rounded-md sm:w-40", variant === "forecast" ? "bg-background/80" : "bg-background/40")} />
            <Skeleton className={cn("h-7 w-full rounded-md sm:w-32", variant === "own" ? "bg-background/80" : "bg-background/40")} />
            {variant === "clean" ? <Skeleton className="bg-background/80 h-7 w-full rounded-md sm:w-44" /> : null}
          </div>
        </>
      ) : null}
      <div className="min-w-0" role="status" aria-live="polite">
        <span className="sr-only">Загрузка рейтинга</span>
        {/* Карточка визуальной формулы */}
        <div className="bg-muted/40 mb-6 grid min-w-0 gap-4 rounded-lg p-4 sm:p-5">
          <div className="flex flex-wrap items-center gap-2">
            <Skeleton className="h-5 w-40 max-w-full" />
            {variant !== "forecast" ? <Skeleton className="h-5 w-36 max-w-full rounded-full" /> : null}
          </div>
          <Skeleton className="h-7 w-full rounded-md" />
          <div className="grid gap-2.5 sm:grid-cols-3">
            {Array.from({ length: 3 }, (_, index) => <Skeleton key={index} className="h-12 w-full rounded-lg" />)}
          </div>
        </div>

        {/* Переключатель месяцев и режимов */}
        <div className="mb-3 flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
          <Skeleton className="h-8 w-full max-w-xs rounded-lg" />
          {variant === "forecast" ? (
            <div className="flex flex-wrap gap-2">
              <Skeleton className="h-8 w-36 rounded-lg" />
              <Skeleton className="h-8 w-52 max-w-full rounded-lg" />
            </div>
          ) : null}
        </div>
        <Skeleton className="mb-4 h-4 w-72 max-w-full" />

        {/* Таблица рейтинга с адаптивными колонками */}
        <div className="bg-card min-w-0 rounded-xl border p-4 shadow-sm sm:p-5">
          <div className="reveal grid gap-3">
            <Skeleton className="h-7 w-full opacity-60" />
            {Array.from({ length: rows }, (_, index) => (
              <div
                key={index}
                className="grid min-w-0 grid-cols-[2.25rem_minmax(0,1fr)_5.5rem] items-center gap-3 sm:grid-cols-[2.75rem_minmax(0,1fr)_7rem_4.5rem] lg:grid-cols-[2.75rem_minmax(0,1fr)_7rem_repeat(3,minmax(0,5.5rem))_4.5rem]"
              >
                <Skeleton className="h-5 w-8" />
                <div className="grid min-w-0 gap-1">
                  <Skeleton className="h-4 w-4/5" />
                  <Skeleton className="h-3 w-3/5" />
                </div>
                <Skeleton className="h-4 w-full rounded-full" />
                <Skeleton className="hidden h-4 w-full rounded-full lg:block" />
                <Skeleton className="hidden h-4 w-full rounded-full lg:block" />
                <Skeleton className="hidden h-4 w-full rounded-full lg:block" />
                <Skeleton className="hidden h-5 w-12 justify-self-end sm:block" />
              </div>
            ))}
          </div>
        </div>
      </div>
    </>
  );
}

/** Публикация: шапка с навигацией по соседям (при `chrome=true`), полоса
 *  анализа, два графика, ползунок времени и таблица замеров. */
export function PublicationSkeleton({ chrome = true }: { chrome?: boolean }) {
  return (
    <div className="grid min-w-0 gap-4" role="status" aria-live="polite">
      <span className="sr-only">Загрузка публикации</span>
      {chrome ? (
        <div className="mb-3 flex min-w-0 flex-col gap-5 lg:flex-row lg:items-start lg:justify-between">
          <div className="grid min-w-0 flex-1 gap-2">
            <Skeleton className="h-8 w-80 max-w-full sm:h-9" />
            <Skeleton className="h-4 w-96 max-w-full" />
          </div>
          <div className="flex shrink-0 flex-wrap gap-2">
            <Skeleton className="h-11 w-32 rounded-md sm:w-36" />
            <Skeleton className="h-11 w-32 rounded-md sm:w-36" />
          </div>
        </div>
      ) : null}
      {/* Свёрнутая полоса анализа динамики */}
      <div className="bg-muted/40 flex min-w-0 items-center gap-2 rounded-xl border px-4 py-3">
        <Skeleton className="size-4 shrink-0" />
        <Skeleton className="h-4 w-32 max-w-[45%]" />
        <Skeleton className="h-4 w-44 max-w-[40%]" />
      </div>
      {/* Два графика: накопление и прирост */}
      <div className="grid min-w-0 gap-4">
        {Array.from({ length: 2 }, (_, index) => (
          <div key={index} className="bg-card grid min-w-0 gap-4 rounded-xl border p-4 shadow-sm sm:p-5">
            <Skeleton className="h-5 w-56 max-w-full" />
            <div className="flex flex-wrap gap-2">
              <Skeleton className="h-8 w-24 rounded-md" />
              <Skeleton className="h-8 w-28 rounded-md" />
              <Skeleton className="h-8 w-24 rounded-md" />
            </div>
            <Skeleton className="h-[280px] w-full rounded-lg sm:h-[360px]" />
          </div>
        ))}
      </div>
      {/* Масштаб по времени */}
      <div className="bg-card grid min-w-0 gap-3 rounded-xl border p-4 shadow-sm sm:p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <Skeleton className="h-4 w-36" />
          <Skeleton className="h-3.5 w-48 max-w-full" />
        </div>
        <Skeleton className="my-1 h-2 w-full rounded-full" />
        <div className="flex flex-wrap gap-2">
          <Skeleton className="h-6 w-28 rounded-md" />
          <Skeleton className="h-6 w-32 rounded-md" />
        </div>
      </div>
      {/* История сохранённых точек */}
      <div className="bg-card grid min-w-0 gap-3 rounded-xl border p-4 shadow-sm sm:p-5">
        <Skeleton className="h-5 w-48 max-w-full" />
        <div className="reveal grid gap-3">
          {Array.from({ length: 8 }, (_, index) => <Skeleton key={index} className="h-8 w-full" />)}
        </div>
      </div>
    </div>
  );
}

/**
 * Страница площадки: заголовок, переключатель площадок, горизонтальная лента
 * карточек «Обзор» / «Динамика» и таблица публикаций.
 *
 * `min-w-0` на всех сетках удерживает ленту в ширине экрана на телефонах,
 * а при `chrome=false` корень содержит только блоки ленты и таблицы (без
 * прямых Skeleton/flex-потомков — проверяется браузерным тестом).
 */
export function AccountSkeleton({ chrome = true }: { chrome?: boolean }) {
  return (
    <div className="grid min-w-0 gap-5" role="status" aria-live="polite">
      <span className="sr-only">Загрузка данных площадки</span>
      {chrome ? (
        <div className="grid min-w-0 gap-3">
          <div className="grid min-w-0 gap-1.5">
            <Skeleton className="h-8 w-80 max-w-full sm:h-9" />
            <Skeleton className="h-4 w-64 max-w-full" />
          </div>
          <div className="flex flex-wrap gap-2">
            {Array.from({ length: 4 }, (_, index) => (
              <Skeleton key={index} className="h-8 w-36 max-w-full rounded-lg sm:w-44" />
            ))}
          </div>
        </div>
      ) : null}
      {/* Лента карточек: сегменты сверху, «Обзор» и «Динамика» в ряд. */}
      <div className="grid min-w-0 gap-3">
        <div className="flex min-w-0 items-center justify-between gap-3">
          <Skeleton className="h-7 w-72 max-w-full rounded-lg" />
          <div className="hidden shrink-0 gap-1 sm:flex">
            <Skeleton className="size-7 rounded-md" />
            <Skeleton className="size-7 rounded-md" />
          </div>
        </div>
        <div className="flex min-w-0 gap-4 overflow-hidden">
          <div className="bg-card grid w-[min(86vw,29rem)] shrink-0 grid-cols-2 content-start gap-2.5 rounded-xl border p-3">
            {Array.from({ length: 6 }, (_, index) => (
              <div key={index} className="grid min-h-[84px] min-w-0 content-start gap-1.5 rounded-lg border p-2.5">
                <Skeleton className="h-3.5 w-24 max-w-full" />
                <Skeleton className="h-7 w-16" />
              </div>
            ))}
            <Skeleton className="col-span-2 h-14 w-full rounded-lg" />
          </div>
          <div className="bg-card grid h-[380px] w-[min(86vw,46rem)] shrink-0 content-between rounded-xl border p-4">
            <div className="flex items-center justify-between gap-2">
              <Skeleton className="h-5 w-40 max-w-full" />
              <Skeleton className="h-7 w-32 rounded-md" />
            </div>
            <Skeleton className="h-[290px] w-full rounded-lg" />
          </div>
        </div>
      </div>
      <div className="bg-card grid min-w-0 gap-3 rounded-xl border p-4 shadow-sm sm:p-5">
        <Skeleton className="h-7 w-full opacity-60" />
        <div className="reveal grid gap-3">
          {Array.from({ length: 10 }, (_, index) => <Skeleton key={index} className="h-8 w-full" />)}
        </div>
      </div>
    </div>
  );
}

/** Раздел методологии: боковое меню на десктопе, раскрывашка на узком экране и статья. */
export function MethodologySkeleton() {
  return (
    <div className="grid min-w-0 gap-8 lg:grid-cols-[232px_minmax(0,1fr)] xl:gap-14" role="status" aria-live="polite">
      <span className="sr-only">Загрузка методологии</span>
      <aside className="grid content-start gap-2 max-lg:hidden" aria-hidden="true">
        <Skeleton className="mb-1 h-4 w-28" />
        {Array.from({ length: 6 }, (_, index) => <Skeleton key={index} className="h-8 w-full rounded-md" />)}
      </aside>
      <div className="grid min-w-0 content-start gap-4">
        <Skeleton className="h-11 w-full rounded-xl lg:hidden" />
        <Skeleton className="h-9 w-72 max-w-full" />
        <div className="grid max-w-2xl gap-2">
          <Skeleton className="h-4 w-full" />
          <Skeleton className="h-4 w-4/5" />
        </div>
        <Skeleton className="h-32 w-full max-w-3xl rounded-xl" />
        <div className="grid max-w-3xl gap-2.5 pt-2">
          <Skeleton className="h-5 w-48 max-w-full" />
          <Skeleton className="h-4 w-full" />
          <Skeleton className="h-4 w-11/12" />
          <Skeleton className="h-4 w-3/4" />
        </div>
      </div>
    </div>
  );
}

/** Заготовка страницы, на которую уходит переход.
 *
 *  Раскладки маршрутов различаются, и показывать при уходе на рейтинг сетку
 *  карточек обзора значит обещать не то, что появится. Возвращает null для
 *  маршрутов без предсказуемой оболочки (например, `/manage`).
 */
export function skeletonFor(href: string) {
  if (!href) return null;
  const path = href.split("?")[0] ?? "";
  if (path === "/review") {
    const platform = queryValue(href, "platform");
    const mode = platform && CHANNEL_PLATFORMS.has(platform) ? "channel" : "all";
    return <CardGridSkeleton mode={mode} />;
  }
  if (path.startsWith("/findings")) {
    return <FindingsSkeleton anomalous={path.startsWith("/findings/anomalous")} />;
  }
  if (path.startsWith("/compare")) {
    return <CompareDashboardSkeleton chrome />;
  }
  if (path === "/rating") return <RatingSkeleton variant="forecast" />;
  if (path === "/rating/own") return <RatingSkeleton variant="own" />;
  if (path === "/rating/clean") return <RatingSkeleton variant="clean" />;
  if (path === "/methodology" || path.startsWith("/methodology/")) return <MethodologySkeleton />;
  if (/^\/(accounts|channels|platform-accounts|institutions)\//.test(path)) return <AccountSkeleton />;
  if (/^\/(publications|posts|platform-posts)\//.test(path)) return <PublicationSkeleton />;
  return null;
}
