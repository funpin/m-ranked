import { test, expect, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

/**
 * Ждёт, пока доиграют анимации появления.
 *
 * Список проявляется волной сверху вниз, и пока строка не дошла до своей
 * очереди, она прозрачна. Проверять контраст в этот момент значит мерить
 * промежуточное состояние перехода, а не то, что читатель видит.
 */
async function settled(page: Page) {
  await page.evaluate(() => Promise.all(
    document.getAnimations().map((animation) => animation.finished.catch(() => undefined))));
}

async function viewportLayout(page: Page) {
  return page.evaluate(() => {
    const viewportWidth = window.innerWidth;
    const offenders = Array.from(document.querySelectorAll<HTMLElement>("body *"))
      .map((element) => {
        const bounds = element.getBoundingClientRect();
        let ancestor = element.parentElement;
        let clipped = false;
        while (ancestor && ancestor !== document.body) {
          if (/^(auto|scroll|hidden|clip)$/.test(getComputedStyle(ancestor).overflowX)) {
            clipped = true;
            break;
          }
          ancestor = ancestor.parentElement;
        }
        return {
          element: element.tagName.toLowerCase(),
          marker: element.id || element.dataset.slot || element.getAttribute("role") || element.className.toString().slice(0, 80),
          left: Math.round(bounds.left),
          right: Math.round(bounds.right),
          clipped,
        };
      })
      .filter(({ left, right, clipped }) => !clipped && (left < -1 || right > viewportWidth + 1))
      .sort((a, b) => (b.right - viewportWidth) - (a.right - viewportWidth))
      .slice(0, 5);
    return {
      overflow: document.documentElement.scrollWidth - viewportWidth,
      offenders,
    };
  });
}

test("PWA pages cannot pan into an empty strip at iPhone widths", async ({ page }) => {
  for (const width of [375, 390, 430]) {
    await page.setViewportSize({ width, height: 844 });
    for (const path of ["/review?platform=telegram", "/findings?platform=telegram", "/findings?group=institution", "/accounts/00000001-0000-4000-8000-000000000001"]) {
      await page.goto(path);
      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      await settled(page);
      await expect.poll(() => viewportLayout(page), {
        message: `${path} must stay flush at ${width}px`,
      }).toEqual({ overflow: 0, offenders: [] });
    }
  }
});

for (const theme of ["light", "dark"]) {
  test(`remaining screens fit the viewport and meet axe AA in ${theme} theme`, async ({ page }) => {
    await page.addInitScript((value) => localStorage.setItem("m-ranked-theme", value), theme);
    await page.setExtraHTTPHeaders({ authorization: `Basic ${Buffer.from("admin:fixture-password").toString("base64")}` });
    for (const path of ["/findings?platform=telegram", "/findings/anomalous?platform=vk", "/findings/anomalous?source=account_pattern", "/findings?mode=institution", "/findings?group=institution", "/accounts/00000001-0000-4000-8000-000000000001", "/compare?platform=max", "/missing-page", "/manage"]) {
      await test.step(path, async () => {
        await page.goto(path);
        await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
        await settled(page);
        await expect.poll(() => viewportLayout(page), {
          message: `${path} must not overflow the viewport after layout settles`,
        }).toEqual({ overflow: 0, offenders: [] });
        expect((await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21aa"]).analyze()).violations).toEqual([]);
      });
    }
  });
}

for (const path of ["/compare?platform=vk", "/posts/1"]) {
  test(`${path} controls work while the SVG runtime is still downloading`, async ({ page }) => {
    let release: (() => void) | undefined;
    const pending = new Promise<void>(resolve => { release = resolve; });
    let delayed = false;
    await page.route("**/_next/static/chunks/*.js", async route => {
      const response = await route.fetch();
      const body = await response.text();
      if (body.includes("recharts-wrapper")) {
        delayed = true;
        await pending;
      }
      await route.fulfill({ response, body });
    });
    try {
      await page.goto(path, { waitUntil: "domcontentloaded" });
      const compare = path.startsWith("/compare");
      const control = compare
        ? page.getByTestId("platform-tabs").getByRole("tab", { name: "TG" })
        : page.getByRole("button", { name: "Авто", exact: true }).first();
      const state = compare ? "aria-selected" : "aria-pressed";
      await control.click();
      await expect(control).toHaveAttribute(state, "true");
      await expect.poll(() => delayed).toBe(true);
      await expect(page.locator("svg.recharts-surface")).toHaveCount(0);
      release!();
      if (compare) await expect(page.locator('[data-slot="chart"] svg.recharts-surface').first()).toBeVisible();
      else await expect(page.locator('[data-chart-ready="true"] svg.recharts-surface')).toHaveCount(2);
      await expect(control).toHaveAttribute(state, "true");
    } finally { release?.(); }
  });
}

test("keyboard skip link becomes visible and focuses the main content", async ({ page }) => {
  await page.goto("/findings?platform=telegram");
  await page.getByRole("heading", { level: 1 }).waitFor();
  await page.keyboard.press("Tab");
  const skip = page.getByRole("link", { name: "Перейти к содержимому" });
  await expect(skip).toBeFocused();
  await expect(skip).toBeInViewport();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("main")).toBeFocused();
});

test("страница аккаунта поясняет сокращение и выделяет сводные числа", async ({ page }) => {
  await page.goto("/accounts/00000001-0000-4000-8000-000000000001");

  const heading = page.getByRole("heading", { level: 1 });
  await expect(heading).toContainText("Канал 1");
  await expect(page.getByTestId("institution-full-name")).toHaveText("Альфа Университет");

  const values = page.locator('[data-slot="account-summary-value"]');
  await expect(values).toHaveCount(6);
  for (const value of await values.all()) {
    await expect.poll(async () => Number.parseFloat(await value.evaluate(
      element => getComputedStyle(element).fontSize,
    ))).toBeGreaterThanOrEqual(24);
  }
});

test("недельный график площадки рисуется двумя линиями со своими шкалами", async ({ page }) => {
  await page.goto("/accounts/00000001-0000-4000-8000-000000000001");
  const trend = page.getByRole("region", { name: "Динамика за неделю" });
  await expect(trend).toContainText("вышло 17 публикаций за 7 дней, сегодня — 1");
  // Две линии на двух шкалах: медианы реакций и просмотров живут в разных
  // порядках величин и общей шкалы не терпят. У каждой — пунктирный отрезок
  // к сегодняшним суткам, которые ещё идут.
  await expect(trend.locator("path.recharts-line-curve")).toHaveCount(4);
  await expect(trend.locator(".trend-today path.recharts-line-curve, path.recharts-line-curve.trend-today")).toHaveCount(2);
  await expect(trend.getByText("сегодня", { exact: true })).toBeVisible();
  await expect(trend.locator(".recharts-yAxis")).toHaveCount(2);
  // Обе шкалы подписаны: без подписей две линии в разных порядках величин
  // читаются как одна кривая неизвестного масштаба. Подписи в этой версии
  // Recharts лежат не внутри группы оси, а в отдельных слоях, поэтому
  // считаются по самой картинке.
  const labelled = await trend.locator("svg.recharts-surface text").count();
  expect(labelled).toBeGreaterThan(10);
  // Публикации дня — фоновыми столбцами, по одному на каждый день ряда с публикациями.
  await expect(trend.locator(".recharts-bar-rectangle")).toHaveCount(7);
  await expect(trend.getByRole("listitem", { name: "Публикаций в день — столбцы" })).toBeVisible();
});

test("в режиме медианы нажатие выделяет публикации этого дня", async ({ page }) => {
  await page.goto("/accounts/00000001-0000-4000-8000-000000000001");
  const trend = page.getByRole("region", { name: "Динамика за неделю" });
  await expect(trend.locator(".recharts-bar-rectangle").first()).toBeVisible();

  const rows = page.locator("tbody tr[data-published-day]");
  await expect(rows.first()).toBeVisible();
  await expect(page.getByRole("status")).toHaveCount(0);

  // Столбец первого дня ряда — 1 июля.
  await trend.locator(".recharts-bar-rectangle").first().click();

  const banner = page.getByRole("status");
  await expect(banner).toContainText("публикации этого дня");
  await expect(banner).toContainText("1.07");
  await expect(page).toHaveURL(/day=2026-07-01&trend=median/);
  await expect(rows.first().locator("td").first()).toHaveCSS("opacity", "1");
  await expect(rows.nth(1).locator("td").first()).toHaveCSS("opacity", "0.45");
  await expect(rows.first()).not.toContainText("+50");
  // Проведение мышью по списку не «проявляет» другие дни.
  await rows.nth(1).hover();
  await rows.first().hover();
  await expect(rows.nth(1).locator("td").last()).toHaveCSS("opacity", "0.45");

  await banner.getByRole("link", { name: "показать все" }).click();
  await expect(page.getByRole("status")).toHaveCount(0);
});

test("в режиме всего нажатие показывает суточный прирост каждой публикации", async ({ page }) => {
  await page.goto("/accounts/00000001-0000-4000-8000-000000000001");
  const trend = page.getByRole("region", { name: "Динамика за неделю" });
  await trend.getByRole("button", { name: "Всего за день" }).click();
  await expect(page).toHaveURL(/trend=total/);
  // Режим хранится в URL независимо от выбранного дня: серверный refresh не
  // должен возвращать график к медианам перед следующим кликом по точке.
  await page.reload();
  const reloadedTrend = page.getByRole("region", { name: "Динамика за неделю" });
  await expect(reloadedTrend.getByRole("button", { name: "Всего за день" })).toHaveAttribute("aria-pressed", "true");
  await reloadedTrend.locator(".recharts-bar-rectangle").first().click();

  const banner = page.getByRole("status");
  await expect(banner).toContainText("прирост за сутки");
  await expect(page).toHaveURL((url) =>
    url.searchParams.get("day") === "2026-07-01" && url.searchParams.get("trend") === "total");
  const rows = page.locator("tbody tr[data-published-day]");
  await expect(rows.first()).toContainText("+50");
  await expect(rows.nth(1)).toContainText("+40");
  await expect(rows.nth(1).locator("td").first()).toHaveCSS("opacity", "1");
});

test("догрузка после выбора дня продолжает список этого дня", async ({ page }) => {
  // Браузер догружает страницы сам, а стенд не проксирует /api: запрос
  // уходит прямо в двойник API.
  await page.route("**/api/v1/**", async (route) =>
    // Запрос выполняет сам Playwright: подмена адреса в route.continue на
    // другой порт часть сборок Chromium отклоняет (ERR_BLOCKED_BY_CLIENT).
    route.fulfill({ response: await route.fetch({ url: route.request().url().replace(/^http:\/\/[^/]+/, "http://127.0.0.1:18091") }) }));
  await page.goto("/accounts/00000002-0000-4000-8000-000000000005?trend=total");
  const more = page.getByTestId("account-publications-more");
  await expect(more).toHaveText("Показать ещё 100");
  const trend = page.getByRole("region", { name: "Динамика за неделю" });
  await trend.locator(".recharts-bar-rectangle").first().click();
  await expect(page).toHaveURL((url) => url.searchParams.get("day") === "2026-07-01");
  await expect(page.getByRole("status")).toContainText("прирост за сутки");
  // Курсор первой страницы выдан для другого дня: без сброса блок догрузки
  // продолжал бы старый список, и API отвечал бы 400.
  await more.click();
  await expect(page.getByText("Это все публикации аккаунта в базе.")).toBeVisible();
  await expect(more).toHaveCount(0);
});

test("карточка аккаунта — лента разделов, у площадок вуза видны подписчики", async ({ page }) => {
  // Сравнение карточка догружает из браузера; стенд не проксирует /api.
  await page.route("**/api/v1/compare/**", async (route) =>
    route.fulfill({ response: await route.fetch({ url: route.request().url().replace(/^http:\/\/[^/]+/, "http://127.0.0.1:18091") }) }));
  await page.goto("/accounts/00000002-0000-4000-8000-000000000002");
  const switcher = page.getByRole("navigation", { name: "Площадки вуза" });
  await expect(switcher.getByTestId("channel-subscribers")).toHaveText(["5,2 тыс. подписчика", "12,5 тыс. подписчиков"]);
  const ribbon = page.getByTestId("account-ribbon");
  const sections = ribbon.getByRole("navigation", { name: "Разделы карточки" });
  await expect(sections.getByRole("button")).toHaveText(["Обзор", "Динамика", "Анализ", "Сравнение", "Время и форматы"]);
  await expect(sections.getByRole("button", { name: "Обзор" })).toHaveAttribute("aria-current", "true");
  // Выбранная карточка встаёт по колонке страницы, а не под гаснущий край:
  // лента уходит в поля, и гаснут только они.
  await sections.getByRole("button", { name: "Динамика" }).click();
  await expect(sections.getByRole("button", { name: "Динамика" })).toHaveAttribute("aria-current", "true");
  const column = (await sections.boundingBox())!.x;
  await expect.poll(async () => Math.abs((await ribbon.locator('[data-ribbon-slide="dynamics"]').boundingBox())!.x - column)).toBeLessThan(2);
  await sections.getByRole("button", { name: "Сравнение" }).click();
  await expect(sections.getByRole("button", { name: "Сравнение" })).toHaveAttribute("aria-current", "true");
  const standing = page.getByTestId("account-standing");
  await expect(standing).toBeInViewport();
  await expect(standing.getByRole("listitem")).toHaveCount(5);
  await expect(standing).toContainText(/выше, чем у \d+ % из 12 вузов/);
  await expect(page.getByTestId("account-timing").getByTestId("timing-heatmap")).toBeVisible();
  await expect(page.getByTestId("account-formats").getByRole("listitem")).not.toHaveCount(0);
  // Таблица постов осталась под лентой.
  await expect(page.locator("tbody tr[data-published-day]").first()).toBeVisible();
});

test("значки ссылаются на общий набор, а не возят свои контуры", async ({ page }) => {
  const response = await page.goto("/review");
  const html = (await response!.text());
  // Контуры объявлены один раз, значки ссылаются на объявление.
  expect(html.match(/<use href="#i-/g)?.length ?? 0).toBeGreaterThan(3);
  expect(html.match(/id="i-info"/g)?.length ?? 0).toBe(1);
  // Ни один значок из набора больше не приезжает своими контурами.
  expect(html).not.toContain("lucide-info");
  expect(html).not.toContain("lucide-file-text");
  expect(html).not.toContain("lucide-trending-up");
  // И значок всё ещё виден на экране.
  await expect(page.locator('svg use[href="#i-info"]').first()).toBeAttached();
});

test("плашка изменения показывается рядом с числом и молчит, когда сравнивать не с чем", async ({ page }) => {
  await page.goto("/accounts/00000001-0000-4000-8000-000000000001");
  const tiles = page.getByText("медиана реакций").locator("xpath=ancestor::div[1]");
  // В заглушке вчерашняя медиана реакций 4, сегодняшняя 5 — плашка «+1».
  await expect(tiles.getByTitle(/медиана реакций/)).toContainText("+1");
  // Место в рейтинге сравнивается с прошлым периодом: было пятое, стало
  // второе — это подъём на три позиции, значит зелёная стрелка и «+3».
  const rating = page.getByText(/М‑Рейтинг/).locator("xpath=ancestor::div[1]");
  await expect(rating.getByTitle(/место против периода/)).toContainText("+3");
});

test("период у медиан аккаунта: по умолчанию БД, 7 д и 30 д сужают выборку", async ({ page }) => {
  await page.goto("/accounts/00000001-0000-4000-8000-000000000001");
  const summary = page.getByRole("region", { name: "Сводка вуза" });
  const periods = summary.getByRole("group", { name: "Период публикаций для медиан" });
  const value = (label: string | RegExp) => summary.getByText(label).locator("xpath=ancestor::dl[1]")
    .locator('[data-slot="account-summary-value"]');
  // «БД» — как было до переключателя: все публикации окна хранения.
  await expect(periods.getByRole("button", { name: "БД" })).toHaveAttribute("aria-pressed", "true");
  await expect(value("публикаций в базе")).toHaveText("2");
  await expect(value("медиана реакций")).toHaveText("5");
  await expect(value("медиана просмотров")).toHaveText("50");
  await periods.getByRole("button", { name: "7 д" }).click();
  await expect(value("публикаций за 7 дней")).toHaveText("1");
  await expect(value("медиана реакций")).toHaveText("3");
  await expect(value("медиана просмотров")).toHaveText("31");
  // Вчера за 7 дней публикаций не было — сравнивать медиану не с чем, плашка молчит.
  await expect(summary.getByTitle(/^медиана реакций/)).toHaveCount(0);
  await periods.getByRole("button", { name: "30 д" }).click();
  await expect(value("публикаций за 30 дней")).toHaveText("2");
  await expect(value("медиана просмотров")).toHaveText("42");
  // Плитки без периода не меняются.
  await expect(value("с полной историей")).toHaveText("1");
  await expect(value(/М‑Рейтинг/)).toHaveText("№2");
});

test("переключатель у графика меняет ряд, а столбцы публикаций остаются", async ({ page }) => {
  await page.goto("/accounts/00000001-0000-4000-8000-000000000001");
  const trend = page.getByRole("region", { name: "Динамика за неделю" });
  const toggle = trend.getByRole("group", { name: "Что показывают линии" });
  await expect(toggle.getByRole("button", { name: "Медианы" })).toHaveAttribute("aria-pressed", "true");
  await expect(trend.getByRole("listitem", { name: "Медиана просмотров — правая шкала" })).toBeVisible();

  await toggle.getByRole("button", { name: "Всего за день" }).click();
  await expect(toggle.getByRole("button", { name: "Всего за день" })).toHaveAttribute("aria-pressed", "true");
  await expect(trend.getByRole("listitem", { name: "Всего просмотров — правая шкала" })).toBeVisible();
  // Линий по-прежнему две (с отрезками к сегодня), и столбцы публикаций на месте в обоих режимах.
  await expect(trend.locator("path.recharts-line-curve")).toHaveCount(4);
  await expect(trend.locator(".recharts-bar-rectangle")).toHaveCount(7);
  await expect(trend.getByRole("listitem", { name: "Публикаций в день — столбцы" })).toBeVisible();
});

test("переключение режима не меняет высоту блока", async ({ page }) => {
  await page.goto("/accounts/00000001-0000-4000-8000-000000000001");
  const trend = page.getByRole("region", { name: "Динамика за неделю" });
  const toggle = trend.getByRole("group", { name: "Что показывают линии" });
  const legend = trend.locator("ul");
  const hint = trend.locator("p");
  const plotBox = trend.locator('[data-slot="chart"]');
  const height = async (target: typeof trend) => (await target.boundingBox())!.height;
  // Ждём саму картинку: пока на её месте заготовка, страница короче, полоса
  // прокрутки то появляется, то нет, и от этого переносится текст вокруг.
  await expect(trend.locator("svg.recharts-surface")).toBeVisible();
  await settled(page);

  const medians = {
    block: await height(trend), legend: await height(legend),
    hint: await height(hint), plot: await height(plotBox),
  };
  await toggle.getByRole("button", { name: "Всего за день" }).click();
  await expect(trend.getByRole("listitem", { name: "Всего просмотров — правая шкала" })).toBeVisible();
  await expect(page).toHaveURL(/trend=total/);
  await settled(page);
  const totals = {
    block: await height(trend), legend: await height(legend),
    hint: await height(hint), plot: await height(plotBox),
  };

  // Названия показателей остаются теми же; режим меняет доступное описание
  // и подсказку, сохраняя размер легенды и графика.
  expect(totals).toEqual(medians);

  // И легенда стоит под графиком, а не над ним.
  const plot = trend.locator("svg.recharts-surface");
  expect((await legend.boundingBox())!.y).toBeGreaterThan((await plot.boundingBox())!.y);
});

test("строка таблицы открывает публикацию, а ссылка рядом уводит на площадку", async ({ page }) => {
  await page.goto("/accounts/00000001-0000-4000-8000-000000000001");
  const row = page.locator("tbody tr").first();
  await expect(row).toHaveClass(/cursor-pointer/);
  // Ссылка на сам пост остаётся отдельной и уводит наружу.
  const outward = row.locator('a[target="_blank"]');
  await expect(outward).toHaveCount(1);
  await expect(outward).toHaveAttribute("rel", /noopener/);
  // А ссылка на нашу страницу публикации — первая в строке, как и была.
  await expect(row.locator('a[href^="/publications/"]')).toHaveCount(1);
  // Нажатие мимо ссылок открывает нашу страницу публикации.
  await row.getByRole("cell").nth(1).click();
  await expect(page).toHaveURL(/\/(publications|posts)\//);
});

test("список проявляется волной, а не разом", async ({ page }) => {
  await page.goto("/review");
  const cards = page.locator("section.reveal > *");
  await expect(cards.first()).toBeVisible();
  // Волна идёт сверху вниз: у каждой следующей задержка больше предыдущей.
  const delays = await cards.evaluateAll((nodes) =>
    nodes.slice(0, 5).map((node) => getComputedStyle(node).animationDelay));
  expect(delays.length).toBeGreaterThan(1);
  expect(new Set(delays).size).toBe(delays.length);
  // И вся волна коротка: даже пятая карточка ждёт меньше десятой доли секунды.
  const last = Number.parseFloat(delays.at(-1) ?? "0");
  expect(last).toBeGreaterThan(0);
  expect(last).toBeLessThan(0.15);
});

test("шапка таблицы не участвует в волне", async ({ page }) => {
  await page.goto("/accounts/00000001-0000-4000-8000-000000000001");
  const head = page.locator("table.reveal > thead");
  await expect(head).toBeVisible();
  expect(await head.evaluate((node) => getComputedStyle(node).animationName)).toBe("none");
  // А строки — участвуют.
  const row = page.locator("table.reveal > tbody > tr").first();
  expect(await row.evaluate((node) => getComputedStyle(node).animationName)).toBe("reveal");
});

test("управление — значок справа на широком экране и текст в мобильном меню", async ({ page }) => {
  await page.goto("/review?platform=vk");
  const width = page.viewportSize()!.width;
  // Streaming may retain the fallback alongside the resolved header briefly.
  const header = page.getByTestId("header-inner");
  await expect(header).toBeVisible();
  const icon = header.getByTestId("manage-link");
  const textLink = header.getByTestId("main-nav").getByRole("link", { name: "Управление" });
  if (width > 780) {
    await expect(icon).toBeVisible();
    await expect(icon).toHaveAttribute("href", "/manage?platform=vk");
    await expect(icon.locator("svg.lucide-settings")).toHaveCount(1);
    await expect(textLink).toBeHidden();
  } else {
    await expect(icon).toBeHidden();
    await header.getByTestId("menu-toggle").click();
    await expect(textLink).toBeVisible();
  }
});
