import { Ban, CalendarDays, Eye, Heart, History, SlidersHorizontal, Video } from "lucide-react";
import Link from "@/components/native-link";
import { PlatformLogo } from "@/components/platform-logo";
import { Glyphs, GroupLabel, WeightStrip } from "@/components/rating/formula-visual";
import type { RatingForecast } from "@/lib/types";

/** Мини-график степенной шкалы x^0.7 (0 → 100): наглядно показывает быстрый набор
 *  в первой половине шкалы (50 % метрики ≈ 62 балла) без абзаца пояснений. */
function ScaleCurve({ power }: { power: boolean }) {
  // Кривая x^0.7 или ln-приближение в координатах viewBox 0..88 x 0..64 (график 10..82 × 8..54).
  const path = power
    ? "M 10 54 C 22 33, 44 16, 82 8"
    : "M 10 54 C 18 28, 40 14, 82 8";
  // Точка (50 % входа, 62 % балла): x = 10 + 0.5*72 = 46, y = 54 - 0.6156*46 ≈ 25.7
  return <div aria-hidden="true" className="bg-muted/50 hidden shrink-0 flex-col items-center justify-center rounded-md px-2.5 py-2 sm:flex">
    <svg width="88" height="64" viewBox="0 0 88 64" fill="none" focusable="false" className="overflow-visible">
      <line x1="10" y1="54" x2="82" y2="54" stroke="currentColor" className="text-border" strokeWidth="1" />
      <line x1="10" y1="8" x2="10" y2="54" stroke="currentColor" className="text-border" strokeWidth="1" />
      <line x1="10" y1="54" x2="82" y2="8" stroke="currentColor" className="text-muted-foreground/35" strokeWidth="1" strokeDasharray="3 3" />
      <path d={path} stroke="currentColor" className="text-chart-1" strokeWidth="2.25" strokeLinecap="round" />
      {power ? <>
        <line x1="46" y1="54" x2="46" y2="25.7" stroke="currentColor" className="text-muted-foreground/45" strokeWidth="1" strokeDasharray="2 2" />
        <line x1="10" y1="25.7" x2="46" y2="25.7" stroke="currentColor" className="text-muted-foreground/45" strokeWidth="1" strokeDasharray="2 2" />
        <circle cx="46" cy="25.7" r="3" fill="currentColor" className="text-chart-1" />
      </> : null}
      <text x="10" y="63" fontSize="8" fill="currentColor" className="text-muted-foreground">0</text>
      <text x="72" y="63" fontSize="8" fill="currentColor" className="text-muted-foreground">max</text>
      <text x="0" y="11" fontSize="8" fill="currentColor" className="text-muted-foreground">100</text>
    </svg>
    <span className="text-muted-foreground text-[11px] tabular-nums">{power ? "x^0.7 · ½ → 62" : "ln-шкала"}</span>
  </div>;
}

/** Визуальная схема формулы прогноза М-Рейтинга — минимум слов, максимум наглядности. */
export function ForecastMethod({ forecast }: { forecast: RatingForecast }) {
  const version = forecast.formulaVersion;
  const v2Plus = version >= 2;
  const v3Plus = version >= 3;
  const errors = [["Соцсети", forecast.errors.social], ["MAX", forecast.errors.max], ["VK", forecast.errors.vk], ["Rutube", forecast.errors.rutube]] as const;

  return <section aria-labelledby="rating-method" data-testid="rating-method" className="bg-muted/40 mb-6 rounded-lg p-4 sm:p-5">
    <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
      <div className="flex items-center gap-2">
        <h2 id="rating-method" className="font-heading text-base font-semibold">Как мы предсказываем М-Рейтинг</h2>
        <span data-testid="forecast-formula-version" className="bg-background text-muted-foreground ring-border rounded-md px-1.5 py-0.5 text-xs font-medium tabular-nums ring-1">
          v{version}
        </span>
      </div>
      <Link href="/methodology/rating-forecast" className="text-muted-foreground hover:text-foreground text-xs underline">
        Подробная методика
      </Link>
    </div>

    <div className="space-y-4">
      <WeightStrip weights={{ max: 0.4, vk: 0.3, rutube: 0.3 }} label="Балл соцсетей М-Рейтинга" />

      <div className="grid gap-3 lg:grid-cols-12">
        <div data-testid="formula-vk-max" className="bg-background/75 ring-border rounded-lg p-3.5 ring-1 lg:col-span-7">
          <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-sm font-medium">
              <PlatformLogo platform="max" size={16} decorative />
              <span>MAX</span>
              <span className="text-muted-foreground">·</span>
              <PlatformLogo platform="vk" size={16} decorative />
              <span>VK</span>
              <span className="text-muted-foreground font-normal">= среднее 3 шкал (0–100)</span>
            </div>
          </div>

          <div className="flex items-center justify-between gap-4">
            <ul className="min-w-0 flex-1 space-y-2.5 text-xs">
              <li className="flex items-center gap-2.5">
                <span className="bg-muted text-foreground grid size-7 shrink-0 place-items-center rounded-full">
                  <CalendarDays className="size-3.5" aria-hidden="true" />
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block text-sm font-medium leading-tight">Посты за месяц</span>
                  <span className="text-muted-foreground tabular-nums">{v2Plus ? "15 → 90" : "20 → 100"}</span>
                </span>
              </li>
              <li className="flex items-center gap-2.5">
                <span className="bg-muted text-foreground grid size-7 shrink-0 place-items-center rounded-full">
                  <Eye className="size-3.5" aria-hidden="true" />
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block text-sm font-medium leading-tight">Просмотры / студент</span>
                  <span className="text-muted-foreground flex flex-wrap items-center gap-x-2.5 gap-y-0.5 tabular-nums">
                    <span className="inline-flex items-center gap-1">
                      <span aria-hidden="true" className="bg-platform-vk size-2 rounded-full" />
                      VK {v2Plus ? "0 → 1.7" : "0.1 → 3"}
                    </span>
                    <span className="inline-flex items-center gap-1">
                      <span aria-hidden="true" className="bg-platform-max size-2 rounded-full" />
                      MAX {v2Plus ? "0 → 0.33" : "0.03 → 0.5"}
                    </span>
                  </span>
                </span>
              </li>
              <li className="flex items-center gap-2.5">
                <span className="bg-muted text-foreground grid size-7 shrink-0 place-items-center rounded-full">
                  <Heart className="size-3.5" aria-hidden="true" />
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block text-sm font-medium leading-tight">ERV (реакции + комм. + репосты)</span>
                  <span className="text-muted-foreground flex flex-wrap items-center gap-x-2.5 gap-y-0.5 tabular-nums">
                    <span className="inline-flex items-center gap-1">
                      <span aria-hidden="true" className="bg-platform-vk size-2 rounded-full" />
                      VK {v2Plus ? "0 → 3.5 %" : "0.5 → 4 %"}
                    </span>
                    <span className="inline-flex items-center gap-1">
                      <span aria-hidden="true" className="bg-platform-max size-2 rounded-full" />
                      MAX {v2Plus ? "0 → 8 %" : "0.5 → 10 %"}
                    </span>
                  </span>
                </span>
              </li>
            </ul>
            <ScaleCurve power={v2Plus} />
          </div>
        </div>

        <div data-testid="formula-rutube" className="bg-background/75 ring-border flex flex-col justify-between rounded-lg p-3.5 ring-1 lg:col-span-5">
          <div>
            <div className="mb-2.5 flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5 text-sm font-medium">
                <PlatformLogo platform="rutube" size={16} decorative />
                <span>Rutube</span>
              </div>
              <span className="text-muted-foreground text-xs">{v2Plus ? "по дате загрузки" : "по дате публикации"}</span>
            </div>

            <div className="space-y-2.5 text-xs">
              <div className="flex items-center gap-2">
                <span className="bg-destructive/10 text-destructive rounded-md px-2 py-1 font-medium tabular-nums">
                  &lt; 5 видео
                </span>
                <span aria-hidden="true" className="text-muted-foreground">→</span>
                <span className="text-foreground font-semibold tabular-nums">0 баллов</span>
              </div>

              <div className="flex flex-wrap items-center gap-1.5">
                <span className="bg-muted text-foreground inline-flex items-center gap-1 rounded-md px-2 py-1 font-medium tabular-nums">
                  <Video className="size-3.5" aria-hidden="true" />
                  ≥ 5 видео
                </span>
                <span aria-hidden="true" className="text-muted-foreground">→</span>
                {v2Plus ? <>
                  <span className="bg-muted/60 rounded-md px-2 py-1 tabular-nums">Видео 20→150</span>
                  <span aria-hidden="true" className="text-muted-foreground">+</span>
                  <span className="bg-muted/60 rounded-md px-2 py-1 tabular-nums">Просм./ст</span>
                  <span className="text-muted-foreground tabular-nums">÷ 3 + 25</span>
                </> : <span className="bg-muted/60 rounded-md px-2 py-1 tabular-nums">12 · ln(видео)</span>}
              </div>
            </div>
          </div>

          <div className="border-border/70 mt-3 border-t pt-2.5 text-xs">
            {v3Plus ? (
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="bg-chart-1/15 text-foreground rounded-md px-2 py-0.5 font-medium tabular-nums">+ 0.7 · Δ глубины</span>
                <span className="text-muted-foreground">из прошлых покрытых месяцев</span>
              </div>
            ) : (
              <span className="text-muted-foreground">50 / 50 с прошлым официальным баллом</span>
            )}
          </div>
        </div>
      </div>

      {v3Plus ? (
        <div data-testid="formula-v3-calibration">
          <GroupLabel>Калибровка и защита v3</GroupLabel>
          <Glyphs items={[
            { icon: SlidersHorizontal, label: "Контингент ×k", detail: "автоподстройка по прошлым VK и MAX" },
            { icon: Ban, label: "MAX = 0 три месяца → 0", detail: "если канал вне учёта источника" },
            { icon: History, label: "Нет постов в базе → *", detail: "берём прошлый официальный балл" },
          ]} />
        </div>
      ) : null}

      <div className="flex flex-wrap items-center gap-2 text-xs sm:text-sm">
        <span className="text-muted-foreground">Типичная ошибка балла:</span>
        {errors.map(([label, value]) => <span key={label} className="bg-background ring-border rounded-md px-2 py-0.5 tabular-nums ring-1">
          {label} ±{value}</span>)}
      </div>
    </div>
  </section>;
}
