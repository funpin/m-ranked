import type { ReactNode } from "react";
import { CompareDashboardSkeleton } from "@/components/compare/compare-skeleton";
import { Skeleton } from "@/components/ui/skeleton";
import { PageHeader } from "@/components/ui";
import { cn } from "@/lib/utils";
import {
  FILTER_DIRECTION_CLASS, FILTER_PERIOD_CLASS, FILTER_PLATFORM_CLASS, FILTER_SEARCH_CLASS, FILTER_SORT_CLASS, FILTER_TOOLBAR_CLASS,
} from "@/components/filter-toolbar";
import {
  FINDINGS_DIRECTION_CLASS, FINDINGS_FILTERS_CLASS, FINDINGS_MODE_CLASS, FINDINGS_PERIOD_CLASS, FINDINGS_PLATFORM_CLASS, FINDINGS_SEARCH_CLASS, FINDINGS_SORT_CLASS, FINDINGS_TOOLBAR_CLASS,
} from "@/components/findings/toolbar";

const CHANNEL_PLATFORMS = new Set(["telegram", "vk", "max", "rutube"]);
const CARD = "bg-card grid min-w-0 rounded-xl border shadow-sm";
const times = (n: number, fn: (i: number) => ReactNode) => Array.from({ length: n }, (_, i) => fn(i));

function queryValue(href: string, key: string): string | null {
  const index = href.indexOf("?");
  return index < 0 ? null : new URLSearchParams(href.slice(index + 1)).get(key);
}

function MetricPair({ count = 2 }: { count?: number }) {
  return <>{times(count, (i) => (
    <div key={i} className="grid min-w-0 gap-1.5">
      <Skeleton className="h-3.5 w-20 max-w-full" />
      <Skeleton className="h-7 w-16" />
      <Skeleton className="h-4 w-12" />
    </div>
  ))}</>;
}

function Chrome({ title, description }: { title: string; description: string }) {
  return <>
    <PageHeader title={title} description={description} />
    <div className={FILTER_TOOLBAR_CLASS} aria-hidden="true">
      {[FILTER_PLATFORM_CLASS, FILTER_PERIOD_CLASS, FILTER_DIRECTION_CLASS, FILTER_SORT_CLASS, FILTER_SEARCH_CLASS]
        .map((cls) => <div key={cls} className={cls}><Skeleton className="h-8 w-full" /></div>)}
    </div>
  </>;
}

function FindingsChrome({ anomalous = false }: { anomalous?: boolean }) {
  return <>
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
      {[FINDINGS_MODE_CLASS, FINDINGS_PLATFORM_CLASS, FINDINGS_PERIOD_CLASS, FINDINGS_DIRECTION_CLASS,
        FINDINGS_SORT_CLASS, FINDINGS_FILTERS_CLASS, FINDINGS_SEARCH_CLASS].map((cls) => (
        <div key={cls} className={cls}>
          <Skeleton className={cls === FINDINGS_FILTERS_CLASS ? "h-8 w-full xl:w-24" : "h-8 w-full"} />
        </div>
      ))}
    </div>
  </>;
}

function CoverageSummarySkeleton() {
  return (
    <div className="bg-card mb-5 grid grid-cols-2 gap-3 rounded-xl border p-3 shadow-sm sm:grid-cols-3 sm:gap-4" aria-hidden="true">
      {times(2, (i) => (
        <div key={i} className={cn("flex min-w-0 items-center gap-2.5", i > 0 && "border-l pl-3 sm:pl-4")}>
          <Skeleton className="size-4 shrink-0" />
          <div className="grid min-w-0 gap-1.5"><Skeleton className="h-5 w-11" /><Skeleton className="h-3 w-24 max-w-full" /></div>
        </div>
      ))}
      <div className="col-span-2 grid min-w-0 content-center gap-2 border-t pt-3 sm:col-span-1 sm:border-t-0 sm:border-l sm:pt-0 sm:pl-4">
        <div className="flex items-center gap-2"><Skeleton className="size-4 shrink-0" /><Skeleton className="h-5 w-12" /><Skeleton className="h-3 w-24 max-w-full" /></div>
        <Skeleton className="h-1.5 w-full rounded-full" />
      </div>
    </div>
  );
}

function CardShape({ mode = "all" }: { mode?: "all" | "channel" }) {
  const all = mode === "all";
  return (
    <div className={cn("bg-card flex min-w-0 flex-col rounded-xl border p-5 pt-6 shadow-sm", all && "min-h-[310px]")}>
      <Skeleton className="h-5 w-3/4" />
      <Skeleton className="mt-1.5 h-3.5 w-1/2" />
      {all ? <div className="mt-2.5 flex flex-wrap gap-1.5">{times(4, (i) => <Skeleton key={i} className="h-7 w-12 rounded-md" />)}</div> : null}
      <div className="mt-3">
        <div className="flex flex-wrap gap-1.5">{times(3, (i) => <Skeleton key={i} className="h-6 w-12 rounded-md" />)}</div>
        <Skeleton className="mt-2 h-1.5 w-full rounded-full" />
      </div>
      {all ? (
        <div className="my-4 grid flex-1 grid-cols-2 content-start gap-x-5 gap-y-4"><MetricPair count={4} /></div>
      ) : (
        <div className="my-4 grid flex-1 content-start gap-4">
          <div className="grid grid-cols-2 gap-x-5"><MetricPair /></div>
          <div className="border-border/60 grid grid-cols-2 gap-x-5 border-t pt-3"><MetricPair /></div>
        </div>
      )}
      <div className="mt-auto flex items-center justify-between gap-2 border-t pt-3">
        <Skeleton className="h-5 w-16" /><Skeleton className="h-5 w-24" />
      </div>
    </div>
  );
}

export function CardGridSkeleton({ count = 8, chrome = true, mode = "all" }: {
  count?: number; chrome?: boolean; mode?: "all" | "channel";
}) {
  const all = mode === "all";
  return <>
    {chrome ? <Chrome title={all ? "Обзор вузов" : "Обзор каналов"}
      description={all ? "Суммарная активность официальных соцсетей каждого вуза за выбранный период."
        : "Прирост показателей всех постов в базе за выбранный период, а не только новых."} /> : null}
    <div className="min-w-0" role="status" aria-live="polite">
      <span className="sr-only">Загрузка карточек</span>
      {all ? <CoverageSummarySkeleton /> : null}
      <div className="reveal grid grid-cols-[repeat(auto-fill,minmax(270px,1fr))] gap-4">
        {times(count, (i) => <CardShape key={i} mode={mode} />)}
      </div>
    </div>
  </>;
}

export function FindingsSkeleton({ rows = 6, chrome = true, anomalous = false }: {
  rows?: number; chrome?: boolean; anomalous?: boolean;
}) {
  return <>
    {chrome ? <FindingsChrome anomalous={anomalous} /> : null}
    <section className="min-w-0 space-y-3" role="status" aria-live="polite">
      <span className="sr-only">Загрузка находок</span>
      <div className="grid min-w-0 gap-3 md:grid-cols-2 lg:hidden">
        {times(Math.min(rows, 6), (i) => (
          <div key={i} className={`${CARD} p-4`}>
            <div className="flex min-w-0 items-start justify-between gap-3">
              <div className="min-w-0 flex-1 space-y-2"><Skeleton className="h-4 w-3/4" /><Skeleton className="h-3 w-1/2" /></div>
              <Skeleton className="h-6 w-14 shrink-0" />
            </div>
            {anomalous ? <div className="mt-2.5 flex flex-wrap gap-1.5"><Skeleton className="h-5 w-32 rounded-full" /><Skeleton className="h-5 w-24 rounded-md" /></div> : null}
            <div className={cn("mt-3 grid gap-2", anomalous ? "grid-cols-2" : "grid-cols-3")}>
              {times(anomalous ? 2 : 3, (m) => <div key={m} className="grid min-w-0 gap-1"><Skeleton className="h-3 w-4/5" /><Skeleton className="h-5 w-3/5" /></div>)}
            </div>
            <div className="mt-3 flex items-center gap-2">
              <Skeleton className="h-9 min-w-0 flex-1 rounded-md" />
              <Skeleton className="size-9 shrink-0 rounded-md" />
            </div>
          </div>
        ))}
      </div>
      <div className="bg-card hidden min-w-0 rounded-xl border p-5 shadow-sm lg:block">
        <div className="grid gap-3">
          <Skeleton className="h-7 w-full opacity-60" />
          {times(rows, (i) => <Skeleton key={i} className="h-9 w-full" />)}
        </div>
      </div>
    </section>
  </>;
}

const RATING_DESCRIPTIONS = {
  forecast: "Оценка места вуза в официальном М-Рейтинге Минобрнауки по соцсетям — по нашим данным, до публикации официального списка.",
  own: "Собственный открытый рейтинг вузов по соцсетям по нашим данным отслеживания.",
  clean: "Пересчёт соцсетей М-Рейтинга с вычетом статистически необычной активности VK и MAX.",
} as const;

export function RatingSkeleton({ chrome = true, variant = "forecast", rows = 10 }: {
  chrome?: boolean; variant?: "forecast" | "own" | "clean"; rows?: number;
}) {
  return <>
    {chrome ? <>
      <PageHeader title="Рейтинг" description={RATING_DESCRIPTIONS[variant]} />
      <div className={cn("bg-muted mb-5 inline-grid w-full max-w-full gap-1 rounded-lg p-[3px] sm:w-auto",
        variant === "clean" ? "grid-cols-1 sm:grid-cols-3" : "grid-cols-2")} aria-hidden="true">
        <Skeleton className={cn("h-7 w-full rounded-md sm:w-40", variant === "forecast" ? "bg-background/80" : "bg-background/40")} />
        <Skeleton className={cn("h-7 w-full rounded-md sm:w-32", variant === "own" ? "bg-background/80" : "bg-background/40")} />
        {variant === "clean" ? <Skeleton className="bg-background/80 h-7 w-full rounded-md sm:w-44" /> : null}
      </div>
    </> : null}
    <div className="min-w-0" role="status" aria-live="polite">
      <span className="sr-only">Загрузка рейтинга</span>
      <div className="bg-muted/40 mb-6 grid min-w-0 gap-4 rounded-lg p-4 sm:p-5">
        <Skeleton className="h-5 w-40 max-w-full" />
        <Skeleton className="h-7 w-full rounded-md" />
        <div className="grid gap-2.5 sm:grid-cols-3">{times(3, (i) => <Skeleton key={i} className="h-12 w-full rounded-lg" />)}</div>
      </div>
      <div className="mb-3 flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
        <Skeleton className="h-8 w-full max-w-xs rounded-lg" />
        {variant === "forecast" ? <div className="flex flex-wrap gap-2"><Skeleton className="h-8 w-36 rounded-lg" /><Skeleton className="h-8 w-52 max-w-full rounded-lg" /></div> : null}
      </div>
      <div className={`${CARD} gap-3 p-4 sm:p-5`}>
        <Skeleton className="h-7 w-full opacity-60" />
        {times(rows, (i) => <Skeleton key={i} className="h-9 w-full" />)}
      </div>
    </div>
  </>;
}

export function PublicationSkeleton({ chrome = true }: { chrome?: boolean }) {
  return (
    <div className="grid min-w-0 gap-4" role="status" aria-live="polite">
      <span className="sr-only">Загрузка публикации</span>
      {chrome ? (
        <div className="mb-3 flex min-w-0 flex-col gap-5 lg:flex-row lg:items-start lg:justify-between">
          <div className="grid min-w-0 flex-1 gap-2"><Skeleton className="h-8 w-80 max-w-full sm:h-9" /><Skeleton className="h-4 w-96 max-w-full" /></div>
          <div className="flex shrink-0 flex-wrap gap-2"><Skeleton className="h-11 w-32 rounded-md sm:w-36" /><Skeleton className="h-11 w-32 rounded-md sm:w-36" /></div>
        </div>
      ) : null}
      <div className="bg-muted/40 flex min-w-0 items-center gap-2 rounded-xl border px-4 py-3">
        <Skeleton className="size-4 shrink-0" /><Skeleton className="h-4 w-32 max-w-[45%]" /><Skeleton className="h-4 w-44 max-w-[40%]" />
      </div>
      {times(2, (i) => (
        <div key={i} className={`${CARD} gap-4 p-4 sm:p-5`}>
          <Skeleton className="h-5 w-56 max-w-full" />
          <div className="flex flex-wrap gap-2"><Skeleton className="h-8 w-24 rounded-md" /><Skeleton className="h-8 w-28 rounded-md" /><Skeleton className="h-8 w-24 rounded-md" /></div>
          <Skeleton className="h-[280px] w-full rounded-lg sm:h-[360px]" />
        </div>
      ))}
      <div className={`${CARD} gap-3 p-4 sm:p-5`}>
        <Skeleton className="h-4 w-40" /><Skeleton className="h-2 w-full rounded-full" />
      </div>
      <div className={`${CARD} gap-3 p-4 sm:p-5`}>
        <Skeleton className="h-5 w-48 max-w-full" />
        {times(8, (i) => <Skeleton key={i} className="h-8 w-full" />)}
      </div>
    </div>
  );
}

export function AccountSkeleton({ chrome = true }: { chrome?: boolean }) {
  return (
    <div className="grid min-w-0 gap-5" role="status" aria-live="polite">
      <span className="sr-only">Загрузка данных площадки</span>
      {chrome ? (
        <div className="grid min-w-0 gap-3">
          <Skeleton className="h-8 w-80 max-w-full sm:h-9" />
          <div className="flex flex-wrap gap-2">{times(4, (i) => <Skeleton key={i} className="h-8 w-36 max-w-full rounded-lg sm:w-44" />)}</div>
        </div>
      ) : null}
      <div className="grid min-w-0 gap-3">
        <Skeleton className="h-7 w-72 max-w-full rounded-lg" />
        <div className="flex min-w-0 gap-4 overflow-hidden">
          <div className="bg-card grid w-[min(86vw,29rem)] shrink-0 grid-cols-2 content-start gap-2.5 rounded-xl border p-3">
            {times(6, (i) => (
              <div key={i} className="grid min-h-[84px] min-w-0 content-start gap-1.5 rounded-lg border p-2.5">
                <Skeleton className="h-3.5 w-24 max-w-full" /><Skeleton className="h-7 w-16" />
              </div>
            ))}
            <Skeleton className="col-span-2 h-14 w-full rounded-lg" />
          </div>
          <Skeleton className="h-[380px] w-[min(86vw,46rem)] shrink-0 rounded-xl" />
        </div>
      </div>
      <div className={`${CARD} gap-3 p-4 sm:p-5`}>
        {times(10, (i) => <Skeleton key={i} className="h-8 w-full" />)}
      </div>
    </div>
  );
}

export function MethodologySkeleton() {
  return (
    <div className="grid min-w-0 gap-8 lg:grid-cols-[232px_minmax(0,1fr)] xl:gap-14" role="status" aria-live="polite">
      <span className="sr-only">Загрузка методологии</span>
      <aside className="grid content-start gap-2 max-lg:hidden" aria-hidden="true">
        {times(6, (i) => <Skeleton key={i} className="h-8 w-full rounded-md" />)}
      </aside>
      <div className="grid min-w-0 content-start gap-4">
        <Skeleton className="h-11 w-full rounded-xl lg:hidden" />
        <Skeleton className="h-9 w-72 max-w-full" />
        <Skeleton className="h-32 w-full max-w-3xl rounded-xl" />
        {times(4, (i) => <Skeleton key={i} className="h-4 w-full max-w-3xl" />)}
      </div>
    </div>
  );
}

export function skeletonFor(href: string) {
  if (!href) return null;
  const path = href.split("?")[0] ?? "";
  if (path === "/review") {
    const platform = queryValue(href, "platform");
    return <CardGridSkeleton mode={platform && CHANNEL_PLATFORMS.has(platform) ? "channel" : "all"} />;
  }
  if (path.startsWith("/findings")) return <FindingsSkeleton anomalous={path.startsWith("/findings/anomalous")} />;
  if (path.startsWith("/compare")) return <CompareDashboardSkeleton chrome />;
  if (path === "/rating") return <RatingSkeleton variant="forecast" />;
  if (path === "/rating/own") return <RatingSkeleton variant="own" />;
  if (path === "/rating/clean") return <RatingSkeleton variant="clean" />;
  if (path === "/methodology" || path.startsWith("/methodology/")) return <MethodologySkeleton />;
  if (/^\/(accounts|channels|platform-accounts|institutions)\//.test(path)) return <AccountSkeleton />;
  if (/^\/(publications|posts|platform-posts)\//.test(path)) return <PublicationSkeleton />;
  return null;
}
