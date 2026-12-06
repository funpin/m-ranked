import assert from "node:assert/strict";
import test from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { CompareDashboardSkeleton } from "../components/compare/compare-skeleton";
import {
  AccountSkeleton,
  CardGridSkeleton,
  FindingsSkeleton,
  PublicationSkeleton,
  RatingSkeleton,
  skeletonFor,
} from "../components/skeletons";

function htmlOf(node: ReturnType<typeof skeletonFor>) {
  assert.ok(node, "expected skeleton element");
  return renderToStaticMarkup(node);
}

test("review skeleton uses full-width toolbar cells and adapts title to platform", () => {
  const allHtml = htmlOf(skeletonFor("/review"));
  assert.match(allHtml, /Обзор вузов/);
  assert.doesNotMatch(allHtml, /\bw-64\b/, "toolbar skeletons must not hardcode w-64 wider than xl/mobile grid tracks");
  assert.match(allHtml, /min-h-\[310px\]/, "all-platforms card skeleton keeps min-h-[310px]");
  // CoverageSummary skeleton sits above cards for platform=all
  assert.match(allHtml, /sm:grid-cols-3 sm:gap-4/);

  const tgHtml = htmlOf(skeletonFor("/review?platform=telegram&period=7d"));
  assert.match(tgHtml, /Обзор каналов/);
  assert.doesNotMatch(tgHtml, /sm:grid-cols-3 sm:gap-4/, "single-platform review omits coverage summary");

  const localHtml = renderToStaticMarkup(createElement(CardGridSkeleton, { chrome: false, mode: "all" }));
  assert.doesNotMatch(localHtml, /<h1\b/, "local review fallback must not duplicate page heading");
  assert.match(localHtml, /Загрузка карточек/);
});

test("findings skeleton matches current header, view tabs, xl auto track, and lg breakpoint", () => {
  const aboveHtml = htmlOf(skeletonFor("/findings"));
  assert.match(aboveHtml, />Находки</);
  assert.doesNotMatch(aboveHtml, /Находки: посты выше нормы/);
  assert.match(aboveHtml, /inline-grid w-full grid-cols-2/, "includes FindingsViewTabs placeholder");
  assert.match(aboveHtml, /xl:w-24/, "auto-sized filters column keeps explicit xl width");
  assert.match(aboveHtml, /md:grid-cols-2 lg:hidden/, "mobile/tablet cards match FindingsResults lg breakpoint");
  assert.match(aboveHtml, /hidden min-w-0 rounded-xl border bg-card p-5 shadow-sm lg:block|bg-card hidden min-w-0 rounded-xl border p-5 shadow-sm lg:block/);

  const anomalousHtml = htmlOf(skeletonFor("/findings/anomalous?platform=vk"));
  assert.match(anomalousHtml, /участники устойчивых схем аккаунта/);
  assert.match(anomalousHtml, /grid-cols-2/);

  const localHtml = renderToStaticMarkup(createElement(FindingsSkeleton, { chrome: false, anomalous: true }));
  assert.doesNotMatch(localHtml, /<h1\b/);
});

test("compare skeleton renders page header only on route transition", () => {
  const routeHtml = htmlOf(skeletonFor("/compare?period=30d"));
  assert.match(routeHtml, /<h1\b[^>]*>.*Сравнение вузов/);
  assert.match(routeHtml, /data-testid="compare-skeleton"/);
  assert.match(routeHtml, /md:grid-cols-\[240px_140px_minmax\(0,1fr\)\]/);

  const suspenseHtml = renderToStaticMarkup(createElement(CompareDashboardSkeleton));
  assert.doesNotMatch(suspenseHtml, /<h1\b/, "Suspense fallback inside ComparePage must not duplicate PageHeader");
  assert.match(suspenseHtml, /data-testid="compare-skeleton"/);
});

test("rating and methodology routes provide matching responsive skeletons", () => {
  for (const [href, expected] of [
    ["/rating", /официальном М-Рейтинге/],
    ["/rating/own", /Собственный открытый рейтинг/],
    ["/rating/clean", /Пересчёт соцсетей М-Рейтинга/],
  ] as const) {
    const html = htmlOf(skeletonFor(href));
    assert.match(html, />Рейтинг</);
    assert.match(html, expected);
    assert.match(html, /Загрузка рейтинга/);
  }
  const localRating = renderToStaticMarkup(createElement(RatingSkeleton, { chrome: false, variant: "own" }));
  assert.doesNotMatch(localRating, /<h1\b/);

  const methodHtml = htmlOf(skeletonFor("/methodology/rating-forecast"));
  assert.match(methodHtml, /Загрузка методологии/);
  assert.match(methodHtml, /lg:grid-cols-\[232px_minmax\(0,1fr\)\]/);
  assert.match(methodHtml, /lg:hidden/);

  assert.equal(skeletonFor("/manage"), null);
  assert.equal(skeletonFor(""), null);
});

test("publication and account skeletons avoid overflow and duplicate headers", () => {
  const pubRoute = htmlOf(skeletonFor("/publications/00000001-0000-4000-8000-000000000001"));
  assert.match(pubRoute, /Загрузка публикации/);
  assert.match(pubRoute, /lg:flex-row lg:items-start lg:justify-between/);
  assert.match(pubRoute, /flex flex-wrap gap-2/, "chart toggles wrap cleanly on narrow phones");
  assert.doesNotMatch(pubRoute, /<div class="flex gap-2">/, "no unwrapped flex button row that overflows 375px");

  const pubLocal = renderToStaticMarkup(createElement(PublicationSkeleton, { chrome: false }));
  assert.doesNotMatch(pubLocal, /lg:flex-row lg:items-start lg:justify-between/, "local publication fallback omits header");

  const accRoute = htmlOf(skeletonFor("/accounts/00000001-0000-4000-8000-000000000001"));
  assert.match(accRoute, /Загрузка данных площадки/);
  assert.match(accRoute, /class="grid min-w-0 gap-5"/, "outer grid uses min-w-0 to contain horizontal ribbon");

  const accLocal = renderToStaticMarkup(createElement(AccountSkeleton, { chrome: false }));
  assert.match(accLocal, /Загрузка данных площадки/);
  // Direct children of [role="status"] in local mode are only sr-only span + 2 grid wrappers (no skeleton/flex)
  assert.doesNotMatch(accLocal, /role="status"[^>]*><span[^>]*>[^<]*<\/span><div[^>]*data-slot="skeleton"/);
  assert.doesNotMatch(accLocal, /role="status"[^>]*><span[^>]*>[^<]*<\/span><div class="flex/);
});
