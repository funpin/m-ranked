import type { Metadata } from "next";
import { headers } from "next/headers";
import { notFound } from "next/navigation";
import { Equal, Hourglass, Lock, Zap } from "lucide-react";
import Link from "@/components/native-link";
import { NavigationBoundary } from "@/components/navigation-boundary";
import { RatingSkeleton } from "@/components/skeletons";
import { CleanTable } from "@/components/rating/clean-table";
import { Glyphs, GroupLabel, WeightStrip } from "@/components/rating/formula-visual";
import { RatingTabs } from "@/components/rating/rating-tabs";
import { ApiFailureState, EmptyState, PageHeader } from "@/components/ui";
import { Badge } from "@/components/ui/badge";
import { CatalogApiError, catalogReader } from "@/lib/catalog-api";
import { queryHref, type SearchParams } from "@/lib/params";
import { monthLabel, normalizeMonth } from "@/lib/rating";
import type { RatingClean, RatingForecastMonths } from "@/lib/types";
import { cn } from "@/lib/utils";

export const dynamic = "force-dynamic";
export const revalidate = 0;
export const metadata: Metadata = {
  title: "Рейтинг: М-Рейтинг без накрутки",
  description: "Служебный пересчёт соцсетей М-Рейтинга без статистически необычной активности.",
  referrer: "same-origin",
  robots: { index: false, follow: false, nocache: true },
};

const SEGMENTS = "bg-muted text-muted-foreground inline-flex max-w-full flex-wrap gap-0.5 rounded-lg p-[3px]";
const SEGMENT = "rounded-md px-3 py-1 text-sm font-medium whitespace-nowrap transition-colors";
const SEGMENT_ACTIVE = "bg-background text-foreground shadow-sm";

function CleanMethod({ clean }: { clean: RatingClean }) {
  return <section aria-labelledby="clean-method" data-testid="clean-method" className="bg-muted/40 mb-6 rounded-lg p-4 sm:p-5">
    <div className="mb-3 flex flex-wrap items-center gap-2">
      <h2 id="clean-method" className="font-heading text-base font-semibold">Как пересчитывается</h2>
      <Badge variant="secondary" className="gap-1 text-xs font-normal">
        <Lock className="size-3" aria-hidden="true" />Только для авторизованных · v{clean.formulaVersion}
      </Badge>
    </div>
    <div className="space-y-4">
      <WeightStrip weights={{ max: 0.4, vk: 0.3, rutube: 0.3 }} label="Веса М-Рейтинга по соцсетям" />
      <div>
        <GroupLabel>Вычитаем из VK и MAX перед пересчётом</GroupLabel>
        <Glyphs tone="minus" items={[
          { icon: Zap, label: "Эпизоды L2–L3 и схемы аккаунта", detail: "полные оценки просмотров и реакций" },
          { icon: Hourglass, label: "Поздние хвосты 4–30 сут.", detail: "ровный отклик + хвост выше p90" },
          { icon: Equal, label: "Без двойного вычета", detail: "max(посты, хвост); Rutube только отметкой" },
        ]} />
      </div>
      <p className="text-muted-foreground text-xs">
        Сдвиг балла по формуле v{clean.baseFormulaVersion} вычитается из {clean.basis === "fact" ? "официального балла" : "прогноза"}.
        Признаки статистические и не являются доказательством нарушений.
      </p>
    </div>
  </section>;
}

export default async function RatingCleanPage({ searchParams }: { searchParams: Promise<SearchParams> }) {
  const incoming = new Headers(await headers());
  if (incoming.get("x-mranked-signed-in") !== "true") notFound();

  const month = normalizeMonth((await searchParams).month);
  const reader = catalogReader(incoming);
  let months: RatingForecastMonths = { months: [] };
  let clean: RatingClean | null = null;
  let missingMonth = false;
  try {
    months = await reader.ratingCleanMonths();
  } catch (error) {
    if (error instanceof CatalogApiError && (error.status === 401 || error.status === 403)) notFound();
    if (!(error instanceof CatalogApiError && error.status === 404)) return <ApiFailureState retryHref="/rating/clean" />;
  }
  if (months.months.length) {
    try {
      clean = await reader.ratingClean(month ?? undefined);
    } catch (error) {
      if (error instanceof CatalogApiError && (error.status === 401 || error.status === 403)) notFound();
      if (error instanceof CatalogApiError && error.status === 404) missingMonth = true;
      else return <ApiFailureState retryHref="/rating/clean" />;
    }
  }

  return <>
    <PageHeader title="Рейтинг" description="Пересчёт соцсетей М-Рейтинга с вычетом статистически необычной активности VK и MAX." />
    <RatingTabs active="/rating/clean" initialShowClean />
    <NavigationBoundary fallback={<RatingSkeleton chrome={false} variant="clean" />}>
    {!clean ? <>
      {months.months.length ? (
        <nav aria-label="Месяц" className={cn(SEGMENTS, "mb-4")}>
          {months.months.map((item) => <Link key={item.month} href={queryHref("/rating/clean", { month: item.month })} prefetch={false}
            className={cn(SEGMENT, "hover:text-foreground")}>
            {monthLabel(item.month)}</Link>)}
        </nav>
      ) : null}
      <EmptyState
        title={missingMonth && month ? `Снимка за ${monthLabel(month).toLowerCase()} нет` : "Снимков без накрутки ещё нет"}
        description={missingMonth ? "Выберите один из доступных месяцев выше." : "Снимок считается раз в сутки ночью вместе с прогнозом М-Рейтинга."}
      />
    </> : <>
      <CleanMethod clean={clean} />
      <div className="mb-3 flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
        <nav aria-label="Месяц" className={SEGMENTS}>
          {months.months.map((item) => <Link key={item.month} href={queryHref("/rating/clean", { month: item.month })} prefetch={false}
            aria-current={item.month === clean.month ? "page" : undefined}
            className={cn(SEGMENT, item.month === clean.month ? SEGMENT_ACTIVE : "hover:text-foreground")}>
            {monthLabel(item.month)}</Link>)}
        </nav>
      </div>
      <p data-testid="clean-status" className="mb-4 text-sm">
        <span className="font-medium">{clean.period}: основа — {clean.basis === "fact" ? "официальный балл" : "прогноз"}.</span>{" "}
        <span className="text-muted-foreground">Показано {clean.rows.length} отслеживаемых вузов; места рассчитаны среди всех вузов М-Рейтинга.</span>
      </p>
      <CleanTable clean={clean} rows={clean.rows} />
    </>}
    </NavigationBoundary>
  </>;
}
