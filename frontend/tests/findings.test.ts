import assert from "node:assert/strict";
import test from "node:test";
import {
  ACCOUNT_PATTERN_SHORT_LABELS, accountPatternShortLabel,
  ANOMALOUS_SORT_OPTIONS, DEFAULT_FINDINGS_QUERY, FINDINGS_SORT_OPTIONS, FINDINGS_SOURCE_OPTIONS,
  anomalousEstimateSummary, findingBadge, findingsHrefQuery, formatIndex, normalizeFindingsQuery,
  recallInstitution, rememberInstitution,
  findingIndex, isNewSince, periodRange, previousVisit, sortOptionsFor, viewHrefQuery, anomalyGrowthText, findingsPath, hasPersistentFindings,
} from "../lib/findings";
import type { Finding } from "../lib/types";

test("findings defaults to all institutions, 7 days, strong_lift, and promotion=all", () => {
  assert.deepEqual(normalizeFindingsQuery({}), {
    view: "above_norm", clean: false, promotion: "all", source: "all",
    mode: "all", institution: null, platform: "all", period: "7d", types: [],
    sort: "strong_lift", direction: "desc", group: "none", q: "",
  });
  assert.equal(FINDINGS_SORT_OPTIONS[0][0], "strong_lift");
});

test("institution list reuses the warmed default listing", () => {
  // Прогрев кэша держит /api/v1/findings?period=7d: список вузов берётся из той же записи.
  assert.deepEqual(DEFAULT_FINDINGS_QUERY, normalizeFindingsQuery({ period: "7d" }));
  assert.equal(DEFAULT_FINDINGS_QUERY.mode, "all");
  assert.equal(DEFAULT_FINDINGS_QUERY.group, "none");
  assert.equal(DEFAULT_FINDINGS_QUERY.promotion, "all");
  assert.equal(DEFAULT_FINDINGS_QUERY.source, "all");
});

test("findings normalizes unknown and legacy values instead of failing", () => {
  const query = normalizeFindingsQuery({
    mode: "institution", institution: "abc", period: "3h", types: ["gif", "video", "photo", "video"],
    sort: "erv", direction: "up", group: "platform", q: "  мгу ", source: "post",
  });
  assert.equal(query.mode, "all");
  assert.equal(query.institution, null);
  assert.equal(query.period, "7d");
  assert.deepEqual(query.types, ["photo", "video"]);
  assert.equal(query.sort, "strong_lift");
  assert.equal(query.direction, "desc");
  assert.equal(query.group, "none");
  assert.equal(query.source, "all");
  assert.equal(query.q, "мгу");
  assert.equal(normalizeFindingsQuery({ sort: "comment_index" }).sort, "strong_lift");
  assert.equal(normalizeFindingsQuery({ sort: "erv24" }).sort, "strong_lift");
});

test("institution mode keeps the id and drops grouping", () => {
  const query = normalizeFindingsQuery({ mode: "institution", institution: "12", group: "institution" });
  assert.equal(query.mode, "institution");
  assert.equal(query.institution, 12);
  assert.equal(query.group, "none");
});

test("href query omits defaults-free empties and repeats types", () => {
  const query = normalizeFindingsQuery({ types: ["photo", "video"], q: "" });
  assert.deepEqual(findingsHrefQuery(query), {
    clean: undefined, promotion: undefined, source: undefined, mode: undefined, institution: undefined, platform: "all", period: "7d",
    types: ["photo", "video"], sort: "strong_lift", direction: "desc", group: undefined, q: undefined,
  });
});

test("promotion filter keeps only known values, resets off non-VK platforms, and stays out of default href", () => {
  assert.equal(normalizeFindingsQuery({ promotion: "only" }).promotion, "only");
  assert.equal(normalizeFindingsQuery({ platform: "vk", promotion: "only" }).promotion, "only");
  assert.equal(normalizeFindingsQuery({ promotion: "hide" }).promotion, "hide");
  assert.equal(normalizeFindingsQuery({ promotion: "yes" }).promotion, "all");
  for (const platform of ["telegram", "max", "rutube"]) {
    assert.equal(normalizeFindingsQuery({ platform, promotion: "only" }).promotion, "all", platform);
    assert.equal(normalizeFindingsQuery({ platform, promotion: "hide" }).promotion, "all", platform);
  }
  assert.equal(findingsHrefQuery(normalizeFindingsQuery({ promotion: "hide" })).promotion, "hide");
});

test("formatIndex covers small, large and missing values", () => {
  assert.equal(formatIndex(4.2), "×4,2");
  assert.equal(formatIndex(0.4), "×0,4");
  assert.equal(formatIndex(70.5), "×70,5");
  assert.equal(formatIndex(2), "×2,0");
  assert.equal(formatIndex(null), "—");
});

const base = { ageHours: 24, preliminary: false, anomalyLevel: 0 } as Finding;

test("one badge by priority: preliminary, gap hour, weak signal, unchecked", () => {
  assert.equal(findingBadge({ ...base, ageHours: 6, preliminary: true, anomalyLevel: 1 }, true), "предварительно, 6 ч");
  assert.equal(findingBadge({ ...base, ageHours: 12 }, true), "по 12-му часу");
  assert.equal(findingBadge({ ...base, anomalyLevel: 1 }, true), "слабый сигнал");
  assert.equal(findingBadge({ ...base, anomalyLevel: null }, true), "не проверен");
  assert.equal(findingBadge({ ...base, anomalyLevel: null }, false), null);
  assert.equal(findingBadge(base, true), null);
});

test("rememberInstitution survives throwing storage", () => {
  const broken = { setItem() { throw new Error("denied"); }, getItem() { throw new Error("denied"); } };
  assert.doesNotThrow(() => rememberInstitution(broken, 5));
  assert.equal(recallInstitution(broken), null);
  assert.equal(recallInstitution(null), null);
  const values = new Map<string, string>();
  const storage = { setItem: (key: string, value: string) => void values.set(key, value), getItem: (key: string) => values.get(key) ?? null };
  rememberInstitution(storage, 7);
  assert.equal(recallInstitution(storage), 7);
  values.set("m-ranked-findings-institution", "-3");
  assert.equal(recallInstitution(storage), null);
});

test("above_norm removes comment_index and erv24 and restricts share_index to VK/all", () => {
  const values = (platform: Parameters<typeof sortOptionsFor>[0]) => sortOptionsFor(platform).map(([value]) => value);
  assert.deepEqual(values("all"), [
    "strong_lift", "interaction_index", "view_index", "interactions24", "views24", "share_index", "published_at",
  ]);
  assert.ok(values("vk").includes("share_index"));
  assert.ok(!values("telegram").includes("share_index"));
  assert.ok(!values("max").includes("share_index"));
  for (const platform of ["all", "telegram", "vk", "max", "rutube"] as const) {
    assert.ok(!values(platform).includes("comment_index" as never));
    assert.ok(!values(platform).includes("erv24" as never));
  }
  assert.equal(normalizeFindingsQuery({ platform: "max", sort: "comment_index" }).sort, "strong_lift");
  assert.equal(normalizeFindingsQuery({ platform: "telegram", sort: "share_index" }).sort, "strong_lift");
  assert.equal(normalizeFindingsQuery({ platform: "vk", sort: "share_index" }).sort, "share_index");
});

test("the index column follows the chosen sort", () => {
  const row = {
    interactionIndex: 2, viewIndex: 5.5, commentIndex: 3, shareIndex: 4,
    interactionNorm: 20, viewNorm: 1000, commentNorm: 2, shareNorm: 3,
  } as Finding;
  assert.deepEqual(findingIndex(row, "view_index"), { value: 5.5, norm: 1000, noun: "просмотров" });
  assert.deepEqual(findingIndex(row, "share_index"), { value: 4, norm: 3, noun: "репостов" });
  assert.deepEqual(findingIndex(row, "strong_lift"), { value: 2, norm: 20, noun: "взаимодействий" });
  assert.deepEqual(findingIndex(row, "views24"), { value: 2, norm: 20, noun: "взаимодействий" });
});

test("periodRange counts back from the data moment in Moscow time", () => {
  assert.equal(periodRange("2026-09-27T16:30:31Z", "7d"), "20.09 – 27.09");
  assert.equal(periodRange("2026-09-27T22:30:00Z", "1d"), "27.09 – 28.09");
  assert.equal(periodRange("2026-10-04T09:00:00Z", "30d"), "04.09 – 04.10");
});

test("previousVisit pins the last visit for the session and records this one", () => {
  const store = () => { const values = new Map<string, string>(); return {
    getItem: (key: string) => values.get(key) ?? null, setItem: (key: string, value: string) => void values.set(key, value) }; };
  const local = store(); let session = store();
  assert.equal(previousVisit(local, session, 1000), null);
  assert.equal(previousVisit(local, session, 2000), null);
  session = store();
  assert.equal(previousVisit(local, session, 5000), 1000);
  assert.equal(previousVisit(local, session, 6000), 1000);
  const broken = { getItem() { throw new Error("denied"); }, setItem() { throw new Error("denied"); } };
  assert.equal(previousVisit(broken, broken, 1), null);
  assert.equal(isNewSince({ publishedAt: "2026-09-27T10:00:00Z" } as Finding, Date.parse("2026-09-27T09:00:00Z")), true);
  assert.equal(isNewSince({ publishedAt: "2026-09-27T10:00:00Z" } as Finding, null), false);
});

test("anomalous view exposes source filter, discounted sorts, legacy normalization, and ADR-006 labels", () => {
  const query = normalizeFindingsQuery(
    { sort: "interaction_index", platform: "vk", clean: "1", period: "30d", source: "account_pattern" },
    "anomalous",
  );
  assert.equal(query.view, "anomalous");
  assert.equal(query.sort, "anomaly");
  assert.equal(query.clean, true);
  assert.equal(query.source, "account_pattern");
  assert.equal(normalizeFindingsQuery({ source: "post" }, "anomalous").source, "post");
  assert.equal(normalizeFindingsQuery({ source: "unknown" }, "anomalous").source, "all");
  assert.equal(findingsHrefQuery(query).source, "account_pattern");
  assert.equal(findingsHrefQuery(normalizeFindingsQuery({}, "anomalous")).source, undefined);
  assert.equal(normalizeFindingsQuery({ sort: "anomaly_volume" }, "anomalous").sort, "discounted_reactions");
  assert.equal(normalizeFindingsQuery({ sort: "anomaly_share" }, "anomalous").sort, "discounted_reactions_share");
  assert.equal(normalizeFindingsQuery({ sort: "discounted_views" }, "anomalous").sort, "discounted_views");
  assert.equal(findingsPath("anomalous"), "/findings/anomalous");
  assert.equal(findingsPath("above_norm"), "/findings");
  assert.equal(normalizeFindingsQuery({ sort: "anomaly_share" }).sort, "strong_lift");
  const back = viewHrefQuery(query);
  assert.equal(back.sort, undefined);
  assert.equal(back.direction, undefined);
  assert.equal(back.source, undefined);
  assert.equal(back.platform, "vk");
  assert.equal(back.period, "30d");
  assert.equal(back.clean, "1");
  assert.deepEqual(sortOptionsFor("vk", "anomalous").map(([value]) => value), [
    "anomaly", "discounted_reactions", "discounted_reactions_share", "discounted_views", "published_at",
  ]);
  assert.deepEqual(FINDINGS_SOURCE_OPTIONS.map((option) => option.value), ["all", "post", "account_pattern"]);
  for (const [, label] of [...FINDINGS_SORT_OPTIONS, ...ANOMALOUS_SORT_OPTIONS]) {
    assert.doesNotMatch(label, /накрут/i);
  }
  for (const option of FINDINGS_SOURCE_OPTIONS) {
    assert.doesNotMatch(option.label, /накрут/i);
  }
});

test("anomaly growth text shows the share and the gained metric", () => {
  const text = anomalyGrowthText(1000, 0.8333, "views", (value) => String(value));
  assert.equal(text.headline.replace(/\s/g, " "), "83 %");
  assert.equal(text.detail, "+1000 просмотров");
  assert.deepEqual(anomalyGrowthText(null, null, null, String), { headline: "—", detail: null });
  assert.equal(hasPersistentFindings({ accountFindings: [{ status: 1 }, { status: 2 }] }), true);
  assert.equal(hasPersistentFindings({ accountFindings: [{ status: 1 }] }), false);
});

test("anomalousEstimateSummary prioritizes discounted reactions or views by sort and falls back cleanly", () => {
  const row = {
    discountedReactions: 180,
    discountedReactionsShare: 0.6,
    discountedViews: 3600,
    discountedViewsShare: 0.3,
    anomalyGrowth: 3600,
    anomalyShare: 0.3,
    anomalyMetric: "views" as const,
  };
  const byReactions = anomalousEstimateSummary(row, "discounted_reactions", String);
  assert.equal(byReactions.headline.replace(/\s/g, " "), "60 %");
  assert.equal(byReactions.detail, "+180 реакций");
  assert.equal(byReactions.secondary?.replace(/\s/g, " "), "+3600 просмотров (30 %)");
  assert.doesNotMatch(byReactions.tooltip, /накрут/i);

  const byViews = anomalousEstimateSummary(row, "discounted_views", String);
  assert.equal(byViews.headline.replace(/\s/g, " "), "30 %");
  assert.equal(byViews.detail, "+3600 просмотров");
  assert.equal(byViews.secondary?.replace(/\s/g, " "), "+180 реакций (60 %)");

  const viewsOnly = anomalousEstimateSummary({
    discountedReactions: null,
    discountedReactionsShare: null,
    discountedViews: 4900,
    discountedViewsShare: 0.9249,
    anomalyGrowth: 4900,
    anomalyShare: 0.9249,
    anomalyMetric: "views",
  }, "anomaly", String);
  assert.equal(viewsOnly.headline.replace(/\s/g, " "), "92 %");
  assert.equal(viewsOnly.detail, "+4900 просмотров");
  assert.equal(viewsOnly.secondary, null);

  const reactionsNoShare = anomalousEstimateSummary({
    discountedReactions: 75,
    discountedReactionsShare: null,
    discountedViews: null,
    discountedViewsShare: null,
    anomalyGrowth: null,
    anomalyShare: null,
    anomalyMetric: null,
  }, "discounted_reactions", String);
  assert.equal(reactionsNoShare.headline, "+75");
  assert.equal(reactionsNoShare.detail, "реакций в эпизодах");
  assert.equal(reactionsNoShare.secondary, null);

  const legacyOnly = anomalousEstimateSummary({
    discountedReactions: null,
    discountedReactionsShare: null,
    discountedViews: null,
    discountedViewsShare: null,
    anomalyGrowth: 4900,
    anomalyShare: 0.9249,
    anomalyMetric: "views",
  }, "anomaly", String);
  assert.equal(legacyOnly.headline.replace(/\s/g, " "), "92 %");
  assert.equal(legacyOnly.detail, "+4900 просмотров");
  assert.equal(legacyOnly.secondary, null);

  const empty = anomalousEstimateSummary({
    discountedReactions: null,
    discountedReactionsShare: null,
    discountedViews: null,
    discountedViewsShare: null,
    anomalyGrowth: null,
    anomalyShare: null,
    anomalyMetric: null,
  }, "anomaly", String);
  assert.equal(empty.headline, "—");
  assert.equal(empty.detail, null);
});

test("accountPatternShortLabel returns concise single-line chip labels for account findings", () => {
  assert.equal(accountPatternShortLabel("late_growth"), "Поздний рост");
  assert.equal(accountPatternShortLabel("late_engagement"), "Поздний хвост");
  assert.equal(accountPatternShortLabel("regular_reactions"), "Ровный отклик");
  assert.equal(accountPatternShortLabel("early_pack"), "Стартовый пакет");
  assert.equal(accountPatternShortLabel("unknown_kind"), "unknown_kind");
  for (const label of Object.values(ACCOUNT_PATTERN_SHORT_LABELS)) {
    assert.ok(label.length <= 22, `short chip label too long: ${label}`);
  }
});
