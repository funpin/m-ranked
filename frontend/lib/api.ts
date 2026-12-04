import createClient from "openapi-fetch";
import type { paths } from "../../contracts/openapi/m-ranked-v1-client";
import type { ApiProblem, LegacyAccountType, LegacyPublicationType, Period, Platform, SortDirection, FindingsRequest } from "./types";
import type { AboveNormSort, AnomalousSort } from "./findings";
import type { OverviewSort } from "./params";
import { revisionCachedResponse, type PublicResponseCache } from "./revision-cache";
import { publicResponseCacheFromEnv } from "./bounded-response-cache";

type Fetcher = (input: string | URL | Request, init?: RequestInit) => Promise<Response>;
interface CacheEntry { etag: string; body: string; headers: [string, string][]; bytes: number }

const DEFAULT_ETAG_CACHE_MAX_BYTES = 4 * 1024 * 1024;
const MAX_SINGLE_ETAG_ENTRY_BYTES = 1024 * 1024;

function entryBytes(etag: string, body: string, headers: [string, string][]): number {
  let bytes = Buffer.byteLength(etag, "utf8") + Buffer.byteLength(body, "utf8");
  for (const [name, value] of headers) bytes += Buffer.byteLength(name, "utf8") + Buffer.byteLength(value, "utf8") + 16;
  return bytes;
}

export class ApiError extends Error {
  constructor(readonly status: number, message: string, readonly problem: ApiProblem | null = null) {
    super(message); this.name = "ApiError";
  }
}

export interface ApiClientOptions {
  baseUrl?: string;
  fetcher?: Fetcher;
  timeoutMs?: number;
  cacheEntries?: number;
  cacheMaxBytes?: number;
  publicCache?: PublicResponseCache;
}

export function createApiClient(options: ApiClientOptions = {}) {
  // A local review can read the public production API while administrative
  // requests remain attached to its disposable local API/DB.
  const base = new URL(options.baseUrl ?? (process.env.PUBLIC_API_BASE_URL?.trim() || process.env.API_BASE_URL || "http://127.0.0.1:8080"));
  if (!["https:", "http:"].includes(base.protocol) || base.username || base.password) throw new Error("API_BASE_URL must be an HTTP(S) origin without credentials");
  const fetcher: Fetcher = options.fetcher ?? ((input, init) => fetch(input, init));
  const timeoutMs = options.timeoutMs ?? 15_000;
  const limit = Math.max(0, options.cacheEntries ?? 128);
  const maxBytes = Math.max(0, options.cacheMaxBytes ?? DEFAULT_ETAG_CACHE_MAX_BYTES);
  const maxEntryBytes = Math.min(maxBytes, MAX_SINGLE_ETAG_ENTRY_BYTES);
  const cache = new Map<string, CacheEntry>();
  let totalBytes = 0;

  function touch(key: string): CacheEntry | undefined {
    const entry = cache.get(key);
    if (!entry) return undefined;
    cache.delete(key);
    cache.set(key, entry);
    return entry;
  }

  function remove(key: string): void {
    const existing = cache.get(key);
    if (!existing) return;
    cache.delete(key);
    totalBytes = Math.max(0, totalBytes - existing.bytes);
  }

  function store(key: string, etag: string, body: string, headers: [string, string][]): void {
    if (limit <= 0 || maxBytes <= 0) return;
    const bytes = entryBytes(etag, body, headers);
    remove(key);
    if (bytes > maxEntryBytes) return;
    while (cache.size >= limit || (cache.size > 0 && totalBytes + bytes > maxBytes)) {
      const oldest = cache.keys().next().value;
      if (oldest === undefined) break;
      remove(oldest);
    }
    cache.set(key, { etag, body, headers, bytes });
    totalBytes += bytes;
  }

  async function revalidate(url: URL): Promise<Response> {
    const key = url.toString();
    const cached = touch(key);
    const headers = new Headers({ Accept: "application/json" });
    if (cached) headers.set("If-None-Match", cached.etag);
    let response: Response;
    try {
      response = await fetcher(url, { method: "GET", headers, cache: "no-store", signal: AbortSignal.timeout(timeoutMs) });
    } catch { throw new ApiError(0, "Spring API is unavailable"); }
    if (response.status === 304) {
      if (!cached) throw new ApiError(502, "API returned 304 without a cached representation");
      return new Response(cached.body, { headers: cached.headers });
    }
    const etag = response.headers.get("etag");
    if (response.ok && etag && limit > 0 && maxBytes > 0) {
      store(key, etag, await response.clone().text(), [...response.headers]);
    }
    return response;
  }

  const client = createClient<paths>({
    baseUrl: base.origin,
    querySerializer: { array: { style: "form", explode: true } },
    fetch: async (request) => {
      const url = new URL(request.url);
      if (options.publicCache) {
        return revisionCachedResponse(url, options.publicCache, revalidate, async () => {
          const response = await fetcher(new URL("/api/v1/revision", base), {
            method: "GET", headers: { Accept: "application/json" }, cache: "no-store", signal: AbortSignal.timeout(timeoutMs),
          });
          if (!response.ok) throw new ApiError(response.status, "Authoritative revision is unavailable");
          const value = await response.json() as { datasetRevision: number; representationVersion:string };
          if (!Number.isSafeInteger(value.datasetRevision) || value.datasetRevision < 0) throw new ApiError(502, "Invalid authoritative revision");
          if(!/^[a-f0-9]{64}$/.test(value.representationVersion)) throw new ApiError(502,"Invalid authoritative representation version");
          return value;
        });
      }
      return revalidate(url);
    },
  });
  // Analysis has an independent revision axis and stays outside the existing
  // dataset-revision-only Next cache.
  const analysisClient = createClient<paths>({
    baseUrl: base.origin,
    fetch: async (request) => revalidate(new URL(request.url)),
  });

  function unwrap<T>(result: { data?: T; error?: unknown; response: Response }): T {
    if (result.error || !result.response.ok) {
      const problem = (result.error && typeof result.error === "object" ? result.error : null) as ApiProblem | null;
      throw new ApiError(result.response.status, problem?.detail || problem?.title || `API request failed with ${result.response.status}`, problem);
    }
    if (result.data === undefined) throw new ApiError(502, "API returned no representation");
    return result.data;
  }

  return {
    overview(input: { platform: Platform; period: Period; q?: string; sort?: OverviewSort; direction?: SortDirection; limit?: number; cursor?: string }) {
      const q = (input.q ?? "").trim();
      if ([...(input.q ?? "")].length > 200) throw new RangeError("q must contain at most 200 characters");
      return client.GET("/api/v1/overview", { params: { query: { ...input, q: q || undefined, limit: Math.min(200, Math.max(1, input.limit ?? 50)) } } }).then(unwrap);
    },
    institution(legacyId: number, platform: Platform, period: Period) {
      return client.GET("/api/v1/institutions/{legacyId}", { params: { path: { legacyId }, query: { platform, period } } }).then(unwrap);
    },
    publication(legacyId: number | string, legacyType?: LegacyPublicationType, revision?: number) {
      return client.GET("/api/v1/publications/{legacyId}", { params: { path: { legacyId }, query: { legacyType, revision } } }).then(unwrap);
    },
    account(legacyId: number | string, legacyType?: LegacyAccountType, revision?: number) {
      return client.GET("/api/v1/accounts/{legacyId}", { params: { path: { legacyId }, query: { legacyType, revision } } }).then(unwrap);
    },
    accountPublications(legacyId: number | string, legacyType?: LegacyAccountType, limit = 100, cursor?: string, revision?: number, day?: string) {
      return client.GET("/api/v1/accounts/{legacyId}/publications", { params: { path: { legacyId }, query: { legacyType, limit: Math.min(200, Math.max(1, limit)), cursor, revision, day } } }).then(unwrap);
    },
    institutionAccounts(legacyId: number, platform: Platform, limit = 100, cursor?: string, revision?: number) {
      return client.GET("/api/v1/institutions/{legacyId}/accounts", { params: { path: { legacyId }, query: { platform, limit: Math.min(200, Math.max(1, limit)), cursor, revision } } }).then(unwrap);
    },
    publicationHistory(legacyId: number | string, legacyType?: LegacyPublicationType, limit = 100, cursor?: string) {
      return client.GET("/api/v1/publications/{legacyId}/history", { params: { path: { legacyId }, query: { legacyType, limit: Math.min(3000, Math.max(1, limit)), cursor } } }).then(unwrap);
    },
    publicationAnomalyAnalysis(legacyId: number | string, legacyType?: LegacyPublicationType) {
      return analysisClient.GET("/api/v1/publications/{legacyId}/anomaly-analysis", {
        params: { path: { legacyId }, query: { legacyType } },
      }).then(unwrap);
    },
    accountAnomalyLevels(accountId: string) {
      return analysisClient.GET("/api/v1/accounts/{accountId}/anomaly-levels", {
        params: { path: { accountId } },
      }).then(unwrap);
    },
    accountTailProfile(accountId: string) {
      return analysisClient.GET("/api/v1/accounts/{accountId}/tail-profile", {
        params: { path: { accountId } },
      }).then(unwrap);
    },
    accountAnomalyFindings(accountId: string) {
      return analysisClient.GET("/api/v1/accounts/{accountId}/anomaly-findings", {
        params: { path: { accountId } },
      }).then(unwrap);
    },
    siteSummary() {
      return client.GET("/api/v1/site/summary", {}).then(unwrap);
    },
    ratingForecastMonths() {
      return client.GET("/api/v1/rating/forecast/months", {}).then(unwrap);
    },
    ratingForecast(month?: string) {
      return client.GET("/api/v1/rating/forecast", { params: { query: month ? { month } : {} } }).then(unwrap);
    },
    ratingCleanMonths() {
      return client.GET("/api/v1/rating/clean/months", {}).then(unwrap);
    },
    ratingClean(month?: string) {
      return client.GET("/api/v1/rating/clean", { params: { query: month ? { month } : {} } }).then(unwrap);
    },
    ownRatingMonths() {
      return client.GET("/api/v1/rating/own/months", {}).then(unwrap);
    },
    ownRating(month?: string) {
      return client.GET("/api/v1/rating/own", { params: { query: month ? { month } : {} } }).then(unwrap);
    },
    sitemapSummary() {
      return client.GET("/api/v1/sitemap", {}).then(unwrap);
    },
    sitemapPublications(page: number) {
      return client.GET("/api/v1/sitemap/publications/{page}", { params: { path: { page } } }).then(unwrap);
    },
    comparisonDashboard(period: "7d" | "30d") {
      return client.GET("/api/v1/compare/dashboard", { params: { query: { period } } }).then(unwrap);
    },
    findings(input: FindingsRequest) {
      const q = (input.q ?? "").trim();
      if ([...q].length > 200) throw new RangeError("q must contain at most 200 characters");
      return client.GET("/api/v1/findings", { params: { query: {
        mode: input.mode, platform: input.platform, period: input.period,
        ...(input.institution !== null ? { institution: input.institution } : {}),
        ...(input.types.length ? { types: input.types } : {}),
        sort: input.sort as AboveNormSort, direction: input.direction, group: input.group,
        q: q || undefined, anomalies: input.anomalies,
        ...(input.clean ? { clean: "1" as const } : {}),
        ...(input.promotion && input.promotion !== "all" ? { promotion: input.promotion } : {}),
        limit: Math.min(50, Math.max(1, input.limit ?? 50)),
        ...(input.cursor ? { cursor: input.cursor } : {}),
      } } }).then(unwrap);
    },
    anomalousFindings(input: FindingsRequest) {
      const q = (input.q ?? "").trim();
      if ([...q].length > 200) throw new RangeError("q must contain at most 200 characters");
      return client.GET("/api/v1/findings/anomalous", { params: { query: {
        mode: input.mode, platform: input.platform, period: input.period,
        ...(input.institution !== null ? { institution: input.institution } : {}),
        ...(input.types.length ? { types: input.types } : {}),
        sort: input.sort as AnomalousSort,
        direction: input.direction, group: input.group, q: q || undefined,
        ...(input.clean ? { clean: "1" as const } : {}),
        ...(input.promotion && input.promotion !== "all" ? { promotion: input.promotion } : {}),
        ...(input.source && input.source !== "all" ? { source: input.source } : {}),
        limit: Math.min(50, Math.max(1, input.limit ?? 50)),
        ...(input.cursor ? { cursor: input.cursor } : {}),
      } } }).then(unwrap);
    },
  };
}

const nextPublicCache = process.env.NEXT_PUBLIC_DATA_CACHE === "disabled" ? undefined : publicResponseCacheFromEnv();
export const api = createApiClient({ publicCache: nextPublicCache });
