import assert from "node:assert/strict";
import test from "node:test";
import { ApiError, createApiClient } from "../lib/api";

const overviewPayload = {
  items: [],
  nextCursor: null,
  datasetRevision: 17,
  asOf: "2026-09-03T09:00:00Z",
};

test("API client revalidates a cached response with If-None-Match", async () => {
  const requests: RequestInit[] = [];
  let call = 0;
  const client = createApiClient({
    baseUrl: "https://api.example.test",
    fetcher: async (_input, init) => {
      requests.push(init ?? {});
      call += 1;
      if (call === 1) {
        return Response.json(overviewPayload, { headers: { ETag: '"revision-17"' } });
      }
      return new Response(null, { status: 304, headers: { ETag: '"revision-17"' } });
    },
  });

  const first = await client.overview({ platform: "telegram", period: "1d" });
  const second = await client.overview({ platform: "telegram", period: "1d" });

  assert.deepEqual(first, overviewPayload);
  assert.deepEqual(second, first);
  const headers = new Headers(requests[1]?.headers);
  assert.equal(headers.get("If-None-Match"), '"revision-17"');
  assert.equal(requests[1]?.cache, "no-store");
});

test("API client keeps cache keys distinct across query parameters", async () => {
  const seenUrls: string[] = [];
  const client = createApiClient({
    baseUrl: "https://api.example.test/root/",
    fetcher: async (input) => {
      seenUrls.push(String(input));
      return Response.json(overviewPayload, { headers: { ETag: '"same"' } });
    },
  });

  await client.overview({
    platform: "telegram", period: "1d", q: " МГУ ",
    sort: "subscribers", direction: "asc",
  });
  await client.overview({ platform: "vk", period: "7d", q: "МГУ" });

  assert.equal(seenUrls.length, 2);
  assert.match(seenUrls[0]!, /^https:\/\/api\.example\.test\/api\/v1\/overview\?/);
  assert.ok(seenUrls[0]!.includes("platform=telegram"));
  assert.ok(seenUrls[0]!.includes("q=%D0%9C%D0%93%D0%A3"));
  assert.ok(seenUrls[0]!.includes("sort=subscribers"));
  assert.ok(seenUrls[0]!.includes("direction=asc"));
  assert.ok(seenUrls[1]!.includes("platform=vk"));
});

test("API client exposes RFC 9457 failures without masking status", async () => {
  const client = createApiClient({
    baseUrl: "https://api.example.test",
    fetcher: async () => Response.json(
      { type: "about:blank", title: "Not Found", status: 404, detail: "Unknown institution" },
      { status: 404, headers: { "content-type": "application/problem+json" } },
    ),
  });

  await assert.rejects(
    () => client.institution(999, "telegram", "30d"),
    (error: unknown) => error instanceof ApiError
      && error.status === 404
      && error.message === "Unknown institution"
      && error.problem?.title === "Not Found",
  );
});

test("publication compatibility routes send the correct legacyType", async () => {
  const seenUrls: string[] = [];
  const client = createApiClient({
    baseUrl: "https://api.example.test",
    fetcher: async (input) => {
      seenUrls.push(String(input));
      return Response.json({ legacyId: 31 });
    },
  });

  await client.publication(31, "posts");
  await client.publication(44, "platform_posts");

  assert.equal(seenUrls[0], "https://api.example.test/api/v1/publications/31?legacyType=posts");
  assert.equal(seenUrls[1], "https://api.example.test/api/v1/publications/44?legacyType=platform_posts");
});

test("account compatibility routes send the correct legacyType", async () => {
  const seenUrls: string[] = [];
  const client = createApiClient({
    baseUrl: "https://api.example.test",
    fetcher: async (input) => {
      seenUrls.push(String(input));
      return Response.json({ legacyId: 12 });
    },
  });

  await client.account(12, "channels");
  await client.account(27, "platform_accounts");

  assert.equal(seenUrls[0], "https://api.example.test/api/v1/accounts/12?legacyType=channels");
  assert.equal(seenUrls[1], "https://api.example.test/api/v1/accounts/27?legacyType=platform_accounts");
});

test("account publication query forwards the selected Moscow day", async () => {
  let seenUrl = "";
  const client = createApiClient({
    baseUrl: "https://api.example.test",
    fetcher: async (input) => {
      seenUrl = String(input);
      return Response.json({ items: [], nextCursor: null, datasetRevision: 17, asOf: "2026-09-18T12:00:00Z" });
    },
  });

  await client.accountPublications(12, "channels", 100, undefined, 17, "2026-09-18");
  const query = new URL(seenUrl).searchParams;
  assert.equal(query.get("day"), "2026-09-18");
  assert.equal(query.get("revision"), "17");
});

test("analysis client uses its independent endpoint and keeps an unanalyzed post a 200 body", async () => {
  let seenUrl="";
  const client=createApiClient({baseUrl:"https://api.example.test",fetcher:async(input)=>{
    seenUrl=String(input);return Response.json({publicationId:"10000000-0000-4000-8000-000000000001",
      datasetRevision:17,status:"pending",level:null,levelLabel:"ещё не проанализирован",levelSymbol:"·",
      signals:[],quality:null,analyzedAt:null,lagSeconds:null,normVersion:null,detectorVersions:{},
      reviewStatus:"unreviewed",methodologyVersion:"anomaly-dynamics-v2",disclaimer:"informational"},{headers:{ETag:'"analysis-2"'}});
  }});
  const value=await client.publicationAnomalyAnalysis("10000000-0000-4000-8000-000000000001");
  assert.equal(value.level,null);
  assert.match(seenUrl,/\/api\/v1\/publications\/10000000-0000-4000-8000-000000000001\/anomaly-analysis$/);
});

test("findings client sends every dimension and bounds the limit", async () => {
  let seenUrl = "";
  const client = createApiClient({
    baseUrl: "https://api.example.test",
    fetcher: async (input) => {
      seenUrl = String(input);
      return Response.json({ items: [], groups: [], institutions: [], datasetRevision: 17, asOf: "2026-01-01T00:00:00Z" });
    },
  });

  await client.findings({
    view: "above_norm", clean: false, promotion: "all",
    mode: "institution", institution: 12, platform: "vk", period: "30d", types: ["photo", "video"],
    sort: "view_index", direction: "asc", group: "none", q: "  мгу ", anomalies: "include", limit: 500,
  });

  const url = new URL(seenUrl);
  assert.equal(url.pathname, "/api/v1/findings");
  assert.deepEqual(url.searchParams.getAll("types"), ["photo", "video"]);
  assert.equal(url.searchParams.get("institution"), "12");
  assert.equal(url.searchParams.get("q"), "мгу");
  assert.equal(url.searchParams.get("anomalies"), "include");
  assert.equal(url.searchParams.get("limit"), "50");
  assert.equal(url.searchParams.has("clean"), false);
  assert.equal(url.searchParams.has("promotion"), false);

  await client.anomalousFindings({
    view: "anomalous", clean: true, promotion: "only", source: "account_pattern", mode: "all", institution: null, platform: "vk", period: "7d", types: [],
    sort: "discounted_reactions_share", direction: "desc", group: "none", q: "", anomalies: "exclude",
  });
  const anomalous = new URL(seenUrl);
  assert.equal(anomalous.pathname, "/api/v1/findings/anomalous");
  assert.equal(anomalous.searchParams.get("clean"), "1");
  assert.equal(anomalous.searchParams.get("promotion"), "only");
  assert.equal(anomalous.searchParams.get("source"), "account_pattern");
  assert.equal(anomalous.searchParams.get("sort"), "discounted_reactions_share");
  assert.equal(anomalous.searchParams.has("anomalies"), false);

  await client.anomalousFindings({
    view: "anomalous", clean: false, promotion: "all", source: "all", mode: "all", institution: null, platform: "vk", period: "7d", types: [],
    sort: "anomaly", direction: "desc", group: "none", q: "", anomalies: "exclude",
  });
  assert.equal(new URL(seenUrl).searchParams.has("source"), false);
});

test("ETag cache enforces byte budget and LRU eviction", async () => {
  const seenEtags: Array<{ path: string; ifNoneMatch: string | null }> = [];
  const client = createApiClient({
    baseUrl: "https://api.example.test",
    cacheEntries: 10,
    cacheMaxBytes: 500,
    fetcher: async (input, init) => {
      const url = new URL(String(input));
      const ifNoneMatch = new Headers(init?.headers).get("If-None-Match");
      seenEtags.push({ path: url.pathname + url.search, ifNoneMatch });
      if (ifNoneMatch) return new Response(null, { status: 304, headers: { ETag: ifNoneMatch } });
      const tag = url.searchParams.get("q") ?? "big";
      const body = tag === "huge" ? { items: [{ pad: "x".repeat(600) }] } : { items: [{ pad: "x".repeat(120) }] };
      return Response.json(body, { headers: { ETag: `"${tag}"` } });
    },
  });

  await client.overview({ platform: "vk", period: "1d", q: "a" });
  await client.overview({ platform: "vk", period: "1d", q: "b" });
  // Touch "a" so "b" becomes least recently used.
  await client.overview({ platform: "vk", period: "1d", q: "a" });
  assert.equal(seenEtags.at(-1)?.ifNoneMatch, '"a"');
  // Adding "c" exceeds 500 bytes and must evict LRU ("b"), keeping "a".
  await client.overview({ platform: "vk", period: "1d", q: "c" });
  await client.overview({ platform: "vk", period: "1d", q: "a" });
  assert.equal(seenEtags.at(-1)?.ifNoneMatch, '"a"');
  await client.overview({ platform: "vk", period: "1d", q: "b" });
  assert.equal(seenEtags.at(-1)?.ifNoneMatch, null);
  // Single entry exceeding cacheMaxBytes is skipped rather than retained.
  await client.overview({ platform: "vk", period: "1d", q: "huge" });
  await client.overview({ platform: "vk", period: "1d", q: "huge" });
  assert.equal(seenEtags.at(-1)?.ifNoneMatch, null);
});
