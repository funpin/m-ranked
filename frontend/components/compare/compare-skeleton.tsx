import { Skeleton } from "@/components/ui/skeleton";

/** Каркас панели сравнения, пока данные в пути: повторяет раскладку
 *  панели фильтров, 6 KPI и первых графиков на всех ширинах экрана. */
export function CompareDashboardSkeleton({ chrome = false }: { chrome?: boolean }) {
  return (
    <>
      {chrome ? (
        <header className="mb-7">
          <h1 className="font-heading text-3xl leading-tight font-bold tracking-tight text-balance">Сравнение вузов</h1>
          <p className="text-muted-foreground mt-2 max-w-4xl text-base text-pretty">Все вузы на одних графиках — без ограничения по числу. Охват поста за первые сутки, вовлечённость, активность и аудитория по каждой соцсети и по всем сразу.</p>
        </header>
      ) : null}
      <div className="grid min-w-0 grid-cols-1 gap-8" role="status" aria-busy="true" aria-label="Панель сравнения загружается" data-testid="compare-skeleton">
        {/* Панель фильтров и навигации по разделам */}
        <div className="bg-card min-w-0 rounded-xl border p-2.5 shadow-sm">
          <div className="grid grid-cols-2 items-start gap-2 sm:grid-cols-[minmax(240px,1fr)_minmax(140px,1fr)] md:grid-cols-[240px_140px_minmax(0,1fr)]">
            <Skeleton className="col-span-2 h-9 w-full rounded-lg sm:col-span-1" />
            <Skeleton className="col-span-2 h-9 w-full rounded-lg sm:col-span-1" />
            <Skeleton className="col-span-2 h-9 w-full rounded-lg md:col-span-1" />
          </div>
          <div className="mt-2 flex gap-1.5 overflow-hidden">
            {Array.from({ length: 6 }, (_, index) => (
              <Skeleton key={index} className="h-8 w-24 shrink-0 rounded-md" />
            ))}
          </div>
        </div>

        {/* Сводка: 6 карточек KPI */}
        <div className="grid min-w-0 gap-3">
          <div className="flex items-center gap-2">
            <Skeleton className="size-7 shrink-0 rounded-md" />
            <Skeleton className="h-5 w-44 max-w-full" />
          </div>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
            {Array.from({ length: 6 }, (_, index) => (
              <div key={index} className="bg-card grid min-w-0 gap-2 rounded-xl border p-4 shadow-sm">
                <Skeleton className="h-3.5 w-24 max-w-full" />
                <Skeleton className="h-7 w-16" />
                <Skeleton className="h-3 w-20 max-w-full" />
              </div>
            ))}
          </div>
        </div>

        {/* Рейтинг по показателю */}
        <div className="grid min-w-0 gap-3">
          <div className="flex items-center gap-2">
            <Skeleton className="size-7 shrink-0 rounded-md" />
            <Skeleton className="h-5 w-48 max-w-full" />
          </div>
          <div className="bg-card grid min-w-0 gap-4 rounded-xl border p-4 shadow-sm sm:p-5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <Skeleton className="h-5 w-48 max-w-full" />
              <Skeleton className="h-8 w-40 max-w-full rounded-md" />
            </div>
            <Skeleton className="h-[340px] w-full rounded-lg sm:h-[440px]" />
          </div>
        </div>

        {/* Карта вузов и профиль */}
        <div className="grid min-w-0 gap-3">
          <div className="flex items-center gap-2">
            <Skeleton className="size-7 shrink-0 rounded-md" />
            <Skeleton className="h-5 w-36 max-w-full" />
          </div>
          <div className="grid min-w-0 gap-4 xl:grid-cols-5">
            <div className="bg-card grid min-w-0 gap-4 rounded-xl border p-4 shadow-sm sm:p-5 xl:col-span-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <Skeleton className="h-5 w-44 max-w-full" />
                <Skeleton className="h-8 w-56 max-w-full rounded-md" />
              </div>
              <Skeleton className="h-[320px] w-full rounded-lg sm:h-[360px]" />
            </div>
            <div className="bg-card grid min-w-0 gap-4 rounded-xl border p-4 shadow-sm sm:p-5 xl:col-span-2">
              <Skeleton className="h-5 w-36 max-w-full" />
              <Skeleton className="h-[320px] w-full rounded-lg sm:h-[360px]" />
            </div>
          </div>
        </div>
      </div>
    </>
  );
}
