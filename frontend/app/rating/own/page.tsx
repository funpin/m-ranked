import type { Metadata } from "next";
import { CalendarDays, Equal, Eye, FlaskConical, Heart, Hourglass, Zap } from "lucide-react";
import Link from "@/components/native-link";
import { NavigationBoundary } from "@/components/navigation-boundary";
import { RatingSkeleton } from "@/components/skeletons";
import { Glyphs, GroupLabel, PartsEquation, WeightStrip } from "@/components/rating/formula-visual";
import { OwnTable } from "@/components/rating/own-table";
import { RatingTabs } from "@/components/rating/rating-tabs";
import { ApiFailureState, EmptyState, PageHeader } from "@/components/ui";
import { Badge } from "@/components/ui/badge";
import { api, ApiError } from "@/lib/api";
import { OWN_PLATFORMS, ownStatusLine, percent, plain } from "@/lib/own-rating";
import { queryHref, type SearchParams } from "@/lib/params";
import { monthLabel, normalizeMonth } from "@/lib/rating";
import type { OwnRating, RatingForecastMonths } from "@/lib/types";
import { cn } from "@/lib/utils";

export const dynamic = "force-dynamic";
export const metadata: Metadata = {
  title: "Рейтинг: наш рейтинг",
  description: "Собственный открытый рейтинг вузов по соцсетям: Telegram, VK, MAX и Rutube поровну, с очисткой необычной активности.",
};

const SEGMENTS = "bg-muted text-muted-foreground inline-flex max-w-full flex-wrap gap-0.5 rounded-lg p-[3px]";
const SEGMENT = "rounded-md px-3 py-1 text-sm font-medium whitespace-nowrap transition-colors";
const SEGMENT_ACTIVE = "bg-background text-foreground shadow-sm";

/** Открытая формула картинкой — перед таблицей; пороги — из определения формулы снимка. */
function Method({ own }: { own: OwnRating }) {
  const { formula } = own;
  const v2 = formula.version >= 2;
  const reachMap = formula.reach ?? formula.reachPerStudent;
  return <section aria-labelledby="own-method" data-testid="own-method" className="bg-muted/40 mb-6 rounded-lg p-4 sm:p-5">
    <div className="mb-3 flex flex-wrap items-center gap-2">
      <h2 id="own-method" className="font-heading text-base font-semibold">Как считается</h2>
      {formula.beta ? (
        <Badge variant="secondary" data-testid="own-beta-badge" className="gap-1 text-xs font-normal"
          title="Формула ещё в тестировании — пробуем разные варианты расчёта, параметры могут уточняться">
          <FlaskConical className="size-3" aria-hidden="true" />Тестируем варианты · v{formula.version}
        </Badge>
      ) : null}
    </div>
    <div className="space-y-4">
      <WeightStrip weights={formula.weights} label="Балл вуза — среднее четырёх площадок поровну" />
      <PartsEquation subject="Площадка" items={v2 ? [
        { icon: CalendarDays, label: "Регулярность", detail: `дней / ${formula.activeDays.perDays} (от ${formula.activeDays.full.vk}, Rutube ${formula.activeDays.full.rutube})` },
        { icon: Eye, label: "Охват · V₈₀% / √N", detail: "без крайних 10 % постов" },
        { icon: Heart, label: "ERV · (V/1000)^β", detail: "с поправкой на масштаб" },
      ] : [
        { icon: CalendarDays, label: "Дни с постами", detail: `100 — от ${formula.activeDays.full.vk} из ${formula.activeDays.perDays}, Rutube от ${formula.activeDays.full.rutube}` },
        { icon: Eye, label: "Просмотры на студента", detail: "в сравнении с вузами площадки" },
        { icon: Heart, label: "Реакции на просмотр", detail: "с комментариями и репостами" },
      ]} />
      <div>
        <GroupLabel>Не засчитываем</GroupLabel>
        <Glyphs tone="minus" items={v2 ? [
          { icon: Zap, label: "Пакеты и схемы аккаунта", detail: "эпизоды L2–L3 и системный избыток" },
          { icon: Hourglass, label: "Поздние хвосты 4–30 сут.", detail: "сверх нормы площадки" },
          { icon: Equal, label: "Ровный отклик", detail: "вовлечённость не выше медианы" },
        ] : [
          { icon: Zap, label: "Пакеты реакций и просмотров" },
          { icon: Hourglass, label: "Поздние реакции сверх нормы площадки" },
          { icon: Equal, label: "Ровный отклик с долгим хвостом", detail: "вовлечённость — не выше медианы" },
        ]} />
      </div>
      <details className="text-sm">
        <summary className="cursor-pointer">Пороги и правила</summary>
        <table className="mt-2 text-xs tabular-nums" data-testid="own-thresholds">
          <thead><tr className="text-muted-foreground text-left">
            <th className="pr-4 font-normal">Площадка</th>
            <th className="pr-4 font-normal">{v2 ? "Охват (V₈₀%/√N)" : "Просмотров на студента"}</th>
            <th className="pr-4 font-normal">{v2 ? "ERV (с поправкой)" : "Реакций на просмотр"}</th>
            {v2 && formula.ervScaleBeta ? <th className="font-normal">β</th> : null}
          </tr></thead>
          <tbody>{OWN_PLATFORMS.map(({ key, label }) => <tr key={key}>
            <td className="pr-4">{label}</td>
            <td className="pr-4">{reachMap?.[key] ? `${plain(reachMap[key].low)} → ${plain(reachMap[key].high)}` : "—"}</td>
            <td className="pr-4">{percent(formula.erv[key].low)} → {percent(formula.erv[key].high)}</td>
            {v2 && formula.ervScaleBeta ? <td>{plain(formula.ervScaleBeta[key] ?? 0)}</td> : null}
          </tr>)}</tbody>
        </table>
        <p className="text-muted-foreground mt-2 text-xs">Шкала ln (p10 → p90). Нет аккаунта или постов — 0; меньше {formula.minPosts.vk} постов ({formula.minPosts.rutube} видео) — вес пропорционально меньше.
          «*» — неполный месяц. Признаки статистические, а не доказательство нарушений.
          Версия {formula.version}, <Link href="/methodology/rating-forecast" className="underline">методика</Link>.</p>
      </details>
    </div>
  </section>;
}

export default async function OwnRatingPage({ searchParams }: { searchParams: Promise<SearchParams> }) {
  const month = normalizeMonth((await searchParams).month);
  let months: RatingForecastMonths = { months: [] };
  let own: OwnRating | null = null;
  let missingMonth = false;
  try {
    months = await api.ownRatingMonths();
  } catch (error) {
    if (!(error instanceof ApiError && error.status === 404)) return <ApiFailureState retryHref="/rating/own" />;
  }
  if (months.months.length) {
    try {
      own = await api.ownRating(month ?? undefined);
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) missingMonth = true;
      else return <ApiFailureState retryHref="/rating/own" />;
    }
  }
  return <>
    <PageHeader title="Рейтинг" description="Собственный открытый рейтинг вузов по соцсетям по нашим данным отслеживания." />
    <RatingTabs active="/rating/own" />
    <NavigationBoundary fallback={<RatingSkeleton chrome={false} variant="own" />}>
    {!own ? <>
      {months.months.length ? (
        <nav aria-label="Месяц" className={cn(SEGMENTS, "mb-4")}>
          {months.months.map((item) => <Link key={item.month} href={queryHref("/rating/own", { month: item.month })} prefetch={false}
            className={cn(SEGMENT, "hover:text-foreground")}>
            {monthLabel(item.month)}</Link>)}
        </nav>
      ) : null}
      <EmptyState
        title={missingMonth && month ? `Снимка нашего рейтинга за ${monthLabel(month).toLowerCase()} нет` : "Снимков нашего рейтинга ещё нет"}
        description={missingMonth ? "Выберите один из доступных месяцев выше." : "Рейтинг считается раз в сутки ночью вместе с прогнозом М-Рейтинга, начиная с ноября 2026."}
      />
    </> : <>
      <Method own={own} />
      <div className="mb-3 flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
        <nav aria-label="Месяц" className={SEGMENTS}>
          {months.months.map((item) => <Link key={item.month} href={queryHref("/rating/own", { month: item.month })} prefetch={false}
            aria-current={item.month === own.month ? "page" : undefined}
            className={cn(SEGMENT, item.month === own.month ? SEGMENT_ACTIVE : "hover:text-foreground")}>
            {monthLabel(item.month)}</Link>)}
        </nav>
      </div>
      <p data-testid="own-status" className="mb-4 text-sm"><span className="font-medium">{ownStatusLine(own)}.</span>{" "}
        <span className="text-muted-foreground">В рейтинге {own.ranked} из {own.institutions} вузов — у кого есть данные хотя бы по трём площадкам.</span></p>
      <OwnTable own={own} />
    </>}
    </NavigationBoundary>
  </>;
}
