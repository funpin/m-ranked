import type { ReactNode } from "react";
import { Skeleton } from "@/components/ui/skeleton";
import { PageHeader } from "@/components/ui";

const CARD = "bg-card grid min-w-0 rounded-xl border shadow-sm";
const times = (n: number, fn: (i: number) => ReactNode) => Array.from({ length: n }, (_, i) => fn(i));

function SectionHead({ w }: { w: string }) {
  return (
    <div className="flex items-center gap-2">
      <Skeleton className="size-7 shrink-0 rounded-md" />
      <Skeleton className={`h-5 ${w} max-w-full`} />
    </div>
  );
}

/** Каркас панели сравнения, пока данные в пути. */
export function CompareDashboardSkeleton({ chrome = false }: { chrome?: boolean }) {
  return (
    <>
      {chrome ? (
        <PageHeader
          title="Сравнение вузов"
          description="Все вузы на одних графиках — без ограничения по числу. Охват поста за первые сутки, вовлечённость, активность и аудитория по каждой соцсети и по всем сразу."
        />
      ) : null}
      <div className="grid min-w-0 grid-cols-1 gap-8" role="status" aria-busy="true" aria-label="Панель сравнения загружается" data-testid="compare-skeleton">
        <div className={`${CARD} p-2.5`}>
          <div className="grid grid-cols-2 items-start gap-2 sm:grid-cols-[minmax(240px,1fr)_minmax(140px,1fr)] md:grid-cols-[240px_140px_minmax(0,1fr)]">
            <Skeleton className="col-span-2 h-9 w-full rounded-lg sm:col-span-1" />
            <Skeleton className="col-span-2 h-9 w-full rounded-lg sm:col-span-1" />
            <Skeleton className="col-span-2 h-9 w-full rounded-lg md:col-span-1" />
          </div>
          <div className="mt-2 flex gap-1.5 overflow-hidden">
            {times(6, (i) => <Skeleton key={i} className="h-8 w-24 shrink-0 rounded-md" />)}
          </div>
        </div>
        <div className="grid min-w-0 gap-3">
          <SectionHead w="w-44" />
          <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
            {times(6, (i) => (
              <div key={i} className={`${CARD} gap-2 p-4`}>
                <Skeleton className="h-3.5 w-24 max-w-full" />
                <Skeleton className="h-7 w-16" />
                <Skeleton className="h-3 w-20 max-w-full" />
              </div>
            ))}
          </div>
        </div>
        <div className="grid min-w-0 gap-3">
          <SectionHead w="w-48" />
          <div className={`${CARD} gap-4 p-4 sm:p-5`}>
            <Skeleton className="h-5 w-48 max-w-full" />
            <Skeleton className="h-[340px] w-full rounded-lg sm:h-[440px]" />
          </div>
        </div>
        <div className="grid min-w-0 gap-3">
          <SectionHead w="w-36" />
          <div className="grid min-w-0 gap-4 xl:grid-cols-5">
            <div className={`${CARD} gap-4 p-4 sm:p-5 xl:col-span-3`}>
              <Skeleton className="h-5 w-44 max-w-full" />
              <Skeleton className="h-[320px] w-full rounded-lg sm:h-[360px]" />
            </div>
            <div className={`${CARD} gap-4 p-4 sm:p-5 xl:col-span-2`}>
              <Skeleton className="h-5 w-36 max-w-full" />
              <Skeleton className="h-[320px] w-full rounded-lg sm:h-[360px]" />
            </div>
          </div>
        </div>
      </div>
    </>
  );
}
