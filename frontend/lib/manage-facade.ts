import { NextResponse, type NextRequest } from "next/server";
import { timingSafeEqual } from "node:crypto";

const SESSION_COOKIE = "__Host-mranked-admin";
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const ACTION = /^\/manage\/(?:channels|institutions|platform-accounts|m-rating\/update|backup\/refresh|servers(?:\/[a-z][a-z0-9-]{1,39})?|policies\/(?:collection|storage|analysis)|institutions\/[^/]+(?:\/accounts)?|channels\/[^/]+\/(?:enable|disable|delete)|platform-accounts\/[^/]+\/(?:enable|disable|delete|native-id))$/;
const STORAGE = /^\/manage\/(?:servers|policies)(?:\/|$)/;
// Поля форм вкладки «Серверы»: значения проверяет API, здесь — только имена.
const STORAGE_FIELD = /^(?:id|display_name|role|state|stores_objects|reserve_gb|month|platform|platform_(?:telegram|vk|max|rutube)|(?:backup|verified)_[a-z][a-z0-9-]{1,39}|[a-zA-Z0-9]{1,40})$/;
// Native same-origin form navigations must retain their Origin. no-referrer
// makes Chromium send Origin:null; same-origin still withholds cross-site URLs.
const NO_STORE = { "Cache-Control": "no-store", "Referrer-Policy": "same-origin" };
const JSON_HEADERS = { ...NO_STORE, "Content-Type": "application/json; charset=utf-8" };

function requestOrigin(request: NextRequest): string | null {
  // NextURL normalizes 127.0.0.1 and [::1] to localhost. The browser's Host
  // authority retains the real origin (and port). Forwarded host headers are
  // intentionally ignored; the deployment proxy preserves the request Host.
  const host = request.headers.get("host");
  if (host === null) return request.nextUrl.origin;
  if (!host || /[\s\\/@?#,%]/.test(host)) return null;
  try {
    const origin = new URL(`${request.nextUrl.protocol}//${host}`);
    return ["http:", "https:"].includes(origin.protocol) && !origin.username && !origin.password
      && origin.pathname === "/" && !origin.search && !origin.hash ? origin.origin : null;
  } catch { return null; }
}

function apiUrl(path: string): URL {
  const base = new URL(process.env.API_BASE_URL ?? "http://127.0.0.1:8080");
  if (base.username || base.password || !["http:", "https:"].includes(base.protocol)) throw new Error("Invalid private API URL");
  return new URL(path, base);
}

/** Наружу уходит ровно одна кука сессии: ни заголовка Basic, ни чужих кук. */
function forwardingHeaders(request: NextRequest): Headers {
  const result = new Headers({ Accept: "application/json" });
  const session = request.cookies.get(SESSION_COOKIE)?.value;
  if (session && /^[A-Za-z0-9_-]{1,512}$/.test(session))
    result.set("Cookie", `${SESSION_COOKIE}=${session}`);
  return result;
}

function failure(status: number, detail: string | object[]): NextResponse {
  // Никакого WWW-Authenticate: вход идёт формой на /manage, а не окном браузера.
  return NextResponse.json({ detail }, { status, headers: JSON_HEADERS });
}

type CommandError = "conflict" | "forbidden" | "invalid" | "not-found" | "unavailable" | "failed";

/** Итог команды: для HTML-формы — переход 303, для массовых действий таблицы
 *  (заголовок X-Mranked-Response: json) — тот же адрес в JSON. Иначе каждая
 *  из сотни команд тянула бы за собой отрисовку всей страницы /manage. */
function commandResult(location: string, json: boolean): NextResponse {
  return json
    ? NextResponse.json({ location }, { status: 200, headers: JSON_HEADERS })
    : new NextResponse(null, { status: 303, headers: { ...NO_STORE, Location: location } });
}

function commandFailure(code: CommandError, correlation: string, json = false): NextResponse {
  const query = new URLSearchParams({ command_error: code, correlation_id: correlation });
  return commandResult(`/manage?${query.toString()}`, json);
}

/** This only prepares SSR; FastAPI independently authenticates and authorizes every read/command. */
export async function prepareManage(request: NextRequest, requestHeaders: Headers): Promise<NextResponse> {
  for (const key of ["x-mranked-csrf", "x-mranked-can-edit", "x-mranked-can-delete", "x-mranked-signed-in"]) requestHeaders.delete(key);
  const anonymous = () => {
    // Сессии нет — страница рисует форму входа, а не окно Basic-аутентификации.
    requestHeaders.set("x-mranked-signed-in", "false");
    const result = NextResponse.next({ request: { headers: requestHeaders } });
    for (const [name, value] of Object.entries(NO_STORE)) result.headers.set(name, value);
    return result;
  };
  let upstream: Response;
  try {
    upstream = await fetch(apiUrl("/api/v1/admin/catalog/session"), {
      headers: forwardingHeaders(request), redirect: "error", cache: "no-store", signal: AbortSignal.timeout(5000),
    });
  } catch { return failure(503, "Сервис управления временно недоступен"); }
  if (upstream.status === 401) { await upstream.body?.cancel(); return anonymous(); }
  if (!upstream.ok) {
    await upstream.body?.cancel();
    return failure(upstream.status, "Доступ к управлению недоступен");
  }
  const session = await upstream.json().catch(() => null) as { headerName?: string; token?: string; canEdit?: boolean; canDelete?: boolean } | null;
  if (session?.headerName !== "X-XSRF-TOKEN" || !session.token || !/^[A-Za-z0-9_-]{1,4096}$/.test(session.token))
    return failure(502, "Некорректный ответ сервиса управления");
  requestHeaders.set("x-mranked-signed-in", "true");
  requestHeaders.set("x-mranked-csrf", session.token);
  requestHeaders.set("x-mranked-can-edit", String(session.canEdit === true));
  requestHeaders.set("x-mranked-can-delete", String(session.canDelete === true));
  const result = NextResponse.next({ request: { headers: requestHeaders } });
  for (const [name, value] of Object.entries(NO_STORE)) result.headers.set(name, value);
  return result;
}

/** Вход и выход браузера: форма ходит на свой origin, кука приходит от API. */
export async function manageSession(request: NextRequest, fetcher: typeof fetch = fetch): Promise<NextResponse> {
  const origin = request.headers.get("origin");
  const site = (request.headers.get("sec-fetch-site") ?? "").toLowerCase();
  if ((origin && origin !== requestOrigin(request)) || (site && site !== "same-origin" && site !== "none"))
    return failure(403, "Недопустимый источник запроса");
  const path = request.nextUrl.pathname;
  if ((request.headers.get("content-type") ?? "").split(";", 1)[0].trim().toLowerCase() !== "application/x-www-form-urlencoded")
    return failure(415, "Ожидается HTML-форма");
  const raw = await request.text().catch(() => null);
  if (raw === null || raw.length > 8192) return failure(400, "Не удалось прочитать форму");
  const form = new URLSearchParams(raw);
  let upstream: Response;
  try {
    upstream = path === "/manage/sign-in"
      ? await fetcher(apiUrl("/api/v1/admin/session"), {
        method: "POST", cache: "no-store", redirect: "error",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        signal: AbortSignal.timeout(10_000),
        body: JSON.stringify({
          username: (form.get("username") ?? "").slice(0, 200),
          password: (form.get("password") ?? "").slice(0, 1024),
          otp: (form.get("otp") ?? "").slice(0, 16),
        }),
      })
      : await fetcher(apiUrl("/api/v1/admin/session"), {
        method: "DELETE", cache: "no-store", redirect: "error",
        headers: (() => { const headers = forwardingHeaders(request); headers.set("X-XSRF-TOKEN", (form.get("csrf_token") ?? "").slice(0, 4096)); return headers; })(),
        signal: AbortSignal.timeout(10_000),
      });
  } catch { return failure(503, "Сервис управления временно недоступен"); }
  await upstream.body?.cancel();
  const result = new NextResponse(null, {
    status: 303,
    headers: { ...NO_STORE, Location: upstream.ok ? "/manage" : "/manage?sign_in=failed" },
  });
  // Куку ставит API; наружу она уходит ровно такой, какой пришла.
  for (const cookie of upstream.headers.getSetCookie()) result.headers.append("Set-Cookie", cookie);
  return result;
}

const SAFE_DETAILS = new Set([
  "Укажите название вуза", "Укажите сокращение", "Institution name and short name are required",
  "Укажите хотя бы один аккаунт", "Укажите аккаунт или ссылку", "Не удалось определить аккаунт",
  "Не удалось определить сообщество ВКонтакте", "Telegram-каналы добавляются через основную форму мониторинга",
  "MAX chat_id должен быть числом", "Некорректная ссылка max", "Некорректная ссылка rutube",
  "Не удалось определить max", "Не удалось определить rutube", "Invalid Telegram channel username",
  "Аккаунт должен использовать HTTPS-ссылку без учётных данных",
  "Некорректная ссылка аккаунта", "Некорректная ссылка RUTUBE",
  "Ссылка RUTUBE должна вести на https://rutube.ru без параметров",
  "Ссылка RUTUBE должна вести на канал",
]);

function integer(value: string): string | null {
  const stripped = value.trim();
  if (stripped.length > 4300 || !/^[+-]?\d(?:_?\d)*(?:\.0+)?$/.test(stripped)) return null;
  try { return BigInt(stripped.replaceAll("_", "").replace(/\.0+$/, "")).toString(); } catch { return null; }
}

async function boundedJson(response: Response): Promise<Record<string, unknown> | null> {
  const reader = response.body?.getReader();
  if (!reader) return null;
  const chunks: Uint8Array[] = []; let size = 0;
  try {
    while (true) {
      const { done, value } = await reader.read(); if (done) break;
      size += value.byteLength;
      if (size > 16_384) { await reader.cancel(); return null; }
      chunks.push(value);
    }
    const result: unknown = JSON.parse(Buffer.concat(chunks).toString("utf8"));
    return result !== null && typeof result === "object" && !Array.isArray(result) ? result as Record<string, unknown> : null;
  } catch { return null; } finally { reader.releaseLock(); }
}

/** Session preflight preserves FastAPI's auth-before-validation order. Spring repeats auth, CSRF and RBAC on the command. */
export async function submitManage(request: NextRequest, fetcher: typeof fetch = fetch): Promise<NextResponse> {
  let path: string;
  try { path = decodeURIComponent(request.nextUrl.pathname); } catch { return failure(404, "Not Found"); }
  if (!ACTION.test(path)) return failure(404, "Not Found");
  let authentication: Response;
  try {
    authentication = await fetcher(apiUrl("/api/v1/admin/catalog/session"), {
      headers: forwardingHeaders(request), redirect: "error", cache: "no-store",
      signal: AbortSignal.any([request.signal, AbortSignal.timeout(5000)]),
    });
  } catch { return failure(503, "Сервис управления временно недоступен"); }
  if (!authentication.ok) {
    await authentication.body?.cancel();
    return failure(authentication.status, authentication.status === 401 ? "Требуется вход администратора" : "Доступ к управлению недоступен");
  }
  const session = await boundedJson(authentication);
  if (session?.headerName !== "X-XSRF-TOKEN" || typeof session.token !== "string" || !/^[A-Za-z0-9_-]{1,4096}$/.test(session.token))
    return failure(502, "Некорректный ответ сервиса управления");
  // Удаление и обновление резервной копии — только роль ADMIN (canDelete).
  // Серверы, политики и архив меняет тоже только ADMIN.
  const adminOnly = path.endsWith("/delete") || path === "/manage/backup/refresh" || STORAGE.test(path);
  if (session.canEdit !== true || (adminOnly && session.canDelete !== true))
    return failure(403, "Доступ к управлению недоступен");
  const origin = request.headers.get("origin");
  if (origin && origin !== requestOrigin(request)) return failure(403, "Недопустимый источник запроса");
  if ((request.headers.get("content-type") ?? "").split(";", 1)[0].trim().toLowerCase() !== "application/x-www-form-urlencoded" && request.body)
    return failure(415, "Ожидается HTML-форма");
  const maximum = 192 * 1024;
  if (Number(request.headers.get("content-length")) > maximum) return failure(413, "Форма слишком велика");
  const reader = request.body?.getReader();
  let size = 0; const chunks: Uint8Array[] = [];
  try {
    while (reader) {
      const { done, value } = await reader.read(); if (done) break;
      size += value.byteLength;
      if (size > maximum) { await reader.cancel(); return failure(413, "Форма слишком велика"); }
      chunks.push(value);
    }
  } catch { return failure(400, "Не удалось прочитать форму"); } finally { reader?.releaseLock(); }
  const body = new Uint8Array(size); let offset = 0;
  for (const chunk of chunks) { body.set(chunk, offset); offset += chunk.byteLength; }
  const form = new URLSearchParams(new TextDecoder().decode(body));
  const fields: Record<string, string> = Object.create(null);
  for (const [key, value] of form) fields[key] = value;
  const required = path === "/manage/channels" ? ["channel", "csrf_token"]
    : path === "/manage/institutions" ? ["name", "csrf_token"]
    : path === "/manage/platform-accounts" ? ["institution_id", "platform", "reference", "csrf_token"]
    : /^\/manage\/institutions\/[^/]+$/.test(path) ? ["name", "short_name", "csrf_token"]
    : path.endsWith("/native-id") ? ["native_id", "csrf_token"] : ["csrf_token"];
  const errors: object[] = [];
  const invalidInteger = (location: string, name: string, value: string) => errors.push({
    type: "int_parsing", loc: [location, name], msg: "Input should be a valid integer, unable to parse string as an integer", input: value,
  });
  const segments = path.split("/");
  let identifier: string | null | undefined;
  if (segments.length >= 4 && ["institutions", "channels", "platform-accounts"].includes(segments[2])) {
    identifier = integer(segments[3]);
    if (identifier === null) invalidInteger("path", segments[2] === "institutions" ? "institution_id" : segments[2] === "channels" ? "channel_id" : "account_id", segments[3]);
    else { segments[3] = identifier; path = segments.join("/"); }
  }
  for (const key of required) {
    if (!(key in fields)) errors.push({ type: "missing", loc: ["body", key], msg: "Field required", input: null });
    else if (key === "institution_id") {
      const parsed = integer(fields[key]);
      if (parsed === null) invalidInteger("body", key, fields[key]); else fields[key] = parsed;
    }
  }
  if (errors.length) return failure(422, errors);
  // Токен формы сверяется с тем, который API выдал именно этой сессии.
  const csrf = fields.csrf_token, issued = session.token;
  if (!csrf || !/^[A-Za-z0-9_-]{1,4096}$/.test(csrf) || csrf.length !== issued.length
    || !timingSafeEqual(Buffer.from(csrf), Buffer.from(issued)))
    return failure(403, "Недействительный защитный токен");
  if (identifier && (BigInt(identifier) < 1n || BigInt(identifier) > 9223372036854775807n))
    return failure(404, segments[2] === "institutions" ? "Вуз не найден" : segments[2] === "channels" ? "Канал не найден" : "Аккаунт не найден");
  const headers = forwardingHeaders(request);
  headers.set("X-XSRF-TOKEN", csrf);
  headers.set("Content-Type", "application/json");
  const responseMode = request.headers.get("x-mranked-response");
  const json = responseMode === "json";
  const stream = responseMode === "stream" && path === "/manage/m-rating/update";
  const correlation = fields.correlation_id ?? crypto.randomUUID();
  if (!UUID.test(correlation)) return failure(400, "Некорректный идентификатор команды");
  headers.set("X-Correlation-Id", correlation);
  if (stream) headers.set("Accept", "application/x-ndjson");
  const allowed = new Set([...required, "short_name", "title", "url", "telegram", "vk", "max_account", "rutube", "expected_row_version", "expected_account_versions"]);
  const storageField = (key: string) => STORAGE.test(path) && STORAGE_FIELD.test(key);
  for (const key of Object.keys(fields)) if ((!allowed.has(key) && !storageField(key)) || key === "csrf_token") delete fields[key];
  let upstream: Response;
  try {
    upstream = await fetcher(apiUrl("/api/v1/admin/catalog/legacy-command"), {
      method: "POST", headers, body: JSON.stringify({ path, fields }), cache: "no-store", redirect: "error",
      signal: AbortSignal.any([request.signal, AbortSignal.timeout(900_000)]),
    });
  } catch {
    if (stream) {
      return new NextResponse(
        `${JSON.stringify({ type: "error", stage: "fetch", percent: 5, message: "Не удалось обновить М‑Рейтинг: сервис управления временно недоступен." })}\n`,
        { status: 200, headers: { ...NO_STORE, "Content-Type": "application/x-ndjson; charset=utf-8", "X-Accel-Buffering": "no" } },
      );
    }
    return commandFailure("unavailable", correlation, json);
  }
  if (stream && upstream.ok && upstream.body) {
    return new NextResponse(upstream.body, {
      status: 200,
      headers: { ...NO_STORE, "Content-Type": "application/x-ndjson; charset=utf-8", "X-Accel-Buffering": "no" },
    });
  }
  const payload = await boundedJson(upstream);
  if (stream && !upstream.ok) {
    if (upstream.status === 401) return failure(401, "Требуется вход администратора");
    if (upstream.status === 403) return failure(403, "Доступ к управлению недоступен");
    const message = upstream.status === 409
      ? "Не удалось обновить М‑Рейтинг: операция уже выполнена."
      : "Не удалось обновить М‑Рейтинг: сервер вернул ошибку.";
    return new NextResponse(
      `${JSON.stringify({ type: "error", stage: "fetch", percent: 5, message })}\n`,
      { status: 200, headers: { ...NO_STORE, "Content-Type": "application/x-ndjson; charset=utf-8", "X-Accel-Buffering": "no" } },
    );
  }
  if (!upstream.ok) {
    if (upstream.status === 401) return commandResult("/manage?sign_in=failed", json);
    if (upstream.status === 404) return commandFailure("not-found", correlation, json);
    if (upstream.status === 403) return commandFailure("forbidden", correlation, json);
    if (upstream.status === 409) return commandFailure("conflict", correlation, json);
    if (upstream.status === 400 && payload?.type === "urn:m-ranked:problem:legacy-form"
      && typeof payload.detail === "string" && SAFE_DETAILS.has(payload.detail))
      return commandFailure("invalid", correlation, json);
    return commandFailure(upstream.status === 502 || upstream.status === 503 || upstream.status === 504
      ? "unavailable" : "failed", correlation, json);
  }
  if (typeof payload?.location !== "string" || !/^\/manage(?:\?[A-Za-z0-9_=&-]*)?$/.test(payload.location))
    return failure(502, "Некорректный адрес результата команды");
  return commandResult(payload.location, json);
}
