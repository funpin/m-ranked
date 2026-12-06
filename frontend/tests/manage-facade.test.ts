import assert from "node:assert/strict";
import test from "node:test";
import { NextRequest } from "next/server";
import { submitManage } from "../lib/manage-facade";

const csrf = "unit-csrf";
const correlation = "11111111-2222-4333-8444-555555555555";
const session = "session-token-value";
function request(path = "/manage/institutions", body?: string, extra: HeadersInit = {}): NextRequest {
  const headers = new Headers({ cookie: `theme=dark; __Host-mranked-admin=${session}`, "content-type": "application/x-www-form-urlencoded" });
  new Headers(extra).forEach((value, key) => headers.set(key, value));
  return new NextRequest(`https://m-ranked.test${path}`, { method: "POST", headers, body });
}
function server(command: (init: RequestInit) => Response | Promise<Response> = () => Response.json({ location: "/manage" }), roles = { canEdit: true, canDelete: true }) {
  const calls: { path: string; init: RequestInit }[] = [];
  const fetcher: typeof fetch = async (input, init = {}) => {
    const path = new URL(String(input)).pathname;
    calls.push({ path, init });
    assert.equal(init.redirect, "error"); assert.equal(init.cache, "no-store");
    return path.endsWith("/session") ? Response.json({ headerName: "X-XSRF-TOKEN", token: csrf, ...roles }) : command(init);
  };
  return { fetcher, calls };
}
const missing = (key: string) => ({ type: "missing", loc: ["body", key], msg: "Field required", input: null });
const invalidInteger = (scope: string, key: string, input: string) => ({ type: "int_parsing", loc: [scope, key], msg: "Input should be a valid integer, unable to parse string as an integer", input });

// Oracle: real FastAPI TestClient against a disposable SQLite database, 2026-09-05.
test("a missing session precedes missing forms and CSRF without reading the body", async () => {
  for (const cookie of ["", `__Host-mranked-admin=${session}`, "__Host-mranked-admin=<broken>"]) {
    const incoming = request("/manage/institutions/not-an-id", "", cookie ? { cookie } : {});
    let calls = 0;
    const response = await submitManage(incoming, async () => { calls++; return Response.json({ detail: "upstream-secret" }, { status: 401 }); });
    assert.equal(response.status, 401);
    // Окно Basic-аутентификации больше не предлагается: вход идёт формой.
    assert.equal(response.headers.get("www-authenticate"), null);
    assert.deepEqual(await response.json(), { detail: "Требуется вход администратора" });
    assert.equal(incoming.bodyUsed, false); assert.equal(calls, 1);
  }
});

test("all legacy actions preserve missing-field order, locations and null input", async () => {
  const cases: [string, string[]][] = [
    ["/manage/institutions", ["name", "csrf_token"]], ["/manage/channels", ["channel", "csrf_token"]],
    ["/manage/platform-accounts", ["institution_id", "platform", "reference", "csrf_token"]],
    ["/manage/institutions/1", ["name", "short_name", "csrf_token"]], ["/manage/institutions/1/accounts", ["csrf_token"]],
    ["/manage/m-rating/update", ["csrf_token"]], ["/manage/platform-accounts/1/native-id", ["native_id", "csrf_token"]],
    ...["channels", "platform-accounts"].flatMap(kind => ["enable", "disable", "delete"].map(operation => [`/manage/${kind}/1/${operation}`, ["csrf_token"]] as [string, string[]])),
  ];
  for (const [path, keys] of cases) {
    const upstream = server(); const response = await submitManage(request(path), upstream.fetcher);
    assert.equal(response.status, 422, path); assert.deepEqual(await response.json(), { detail: keys.map(missing) });
    assert.equal(upstream.calls.length, 1); assert.equal(response.headers.get("cache-control"), "no-store");
  }
});

test("path validation precedes body validation and accepts Python integral spellings", async () => {
  const upstream = server();
  const failed = await submitManage(request("/manage/institutions/abc"), upstream.fetcher);
  assert.equal(failed.status, 422);
  assert.deepEqual(await failed.json(), { detail: [invalidInteger("path", "institution_id", "abc"), missing("name"), missing("short_name"), missing("csrf_token")] });
  for (const raw of ["+01", "1.00", "1_0", "%201%20"]) {
    const positive = server(init => { assert.match(JSON.parse(String(init.body)).path, /^\/manage\/institutions\/(?:1|10)$/); return Response.json({ location: "/manage" }); });
    assert.equal((await submitManage(request(`/manage/institutions/${raw}`, `name=a&short_name=b&csrf_token=${csrf}`), positive.fetcher)).status, 303);
  }
});

test("integer form validation runs before CSRF and retains legacy input", async () => {
  for (const value of ["abc", "", "1e0", "1.1"]) {
    const response = await submitManage(request("/manage/platform-accounts", `institution_id=${value}&platform=max&reference=a&csrf_token=wrong`), server().fetcher);
    assert.equal(response.status, 422); assert.deepEqual(await response.json(), { detail: [invalidInteger("body", "institution_id", value)] });
  }
});

test("empty strings are present fields, then CSRF is checked without echoing tokens", async () => {
  for (const body of ["name=&short_name=&csrf_token=wrong", "name=a&short_name=b&csrf_token=", "name=a&short_name=b&csrf_token=%F0%9F%98%80"]) {
    const response = await submitManage(request("/manage/institutions/1", body), server().fetcher);
    assert.equal(response.status, 403); assert.deepEqual(await response.json(), { detail: "Недействительный защитный токен" });
  }
  // Токен формы сверяется с тем, что API выдал этой сессии, а не с отдельной кукой.
  const other = await submitManage(request("/manage/institutions", `name=a&csrf_token=${csrf}`),
    server(() => Response.json({ location: "/manage" }), { canEdit: true, canDelete: true }).fetcher);
  assert.equal(other.status, 303);
  const foreign = await submitManage(request("/manage/institutions", "name=a&csrf_token=another-token"), server().fetcher);
  assert.equal(foreign.status, 403);
});

test("last duplicated scalar including CSRF and correlation wins; only form fields and trusted headers cross the boundary", async () => {
  const upstream = server(init => {
    const headers = new Headers(init.headers);
    assert.equal(headers.get("X-XSRF-TOKEN"), csrf); assert.equal(headers.get("X-Correlation-Id"), correlation);
    // Наружу уходит только кука сессии: ни Basic, ни темы оформления.
    assert.equal(headers.get("cookie"), `__Host-mranked-admin=${session}`); assert.equal(headers.get("authorization"), null);
    for (const key of ["x-mranked-can-edit", "x-mranked-can-delete", "host", "x-secret"]) assert.equal(headers.get(key), null);
    assert.deepEqual(JSON.parse(String(init.body)), { path: "/manage/institutions", fields: { name: "last", short_name: "", expected_row_version: "7", expected_account_versions: "{}" } });
    return Response.json({ location: "/manage?platform_status=institution-added&institution_id=123" });
  });
  const incoming = request("/manage/institutions", `name=first&name=last&short_name=&csrf_token=wrong&csrf_token=${csrf}&correlation_id=bad&correlation_id=${correlation}&expected_row_version=7&expected_account_versions=%7B%7D&__proto__=bad&unknown_secret=hidden`, { cookie: `theme=never-forward; __Host-mranked-admin=${session}`, "x-mranked-can-edit": "true", "x-secret": "never-forward" });
  const response = await submitManage(incoming, upstream.fetcher);
  assert.equal(response.status, 303); assert.equal(response.headers.get("location"), "/manage?platform_status=institution-added&institution_id=123");
  assert.equal(response.headers.get("referrer-policy"), "same-origin");
  assert.equal(response.headers.get("set-cookie"), null); assert.equal(upstream.calls.length, 2);
});

test("last empty duplicate CSRF and invalid correlation cannot execute a command", async () => {
  for (const [suffix, status] of [[`csrf_token=${csrf}&csrf_token=`, 403], [`csrf_token=${csrf}&correlation_id=${correlation}&correlation_id=bad`, 400]] as const) {
    const upstream = server(); assert.equal((await submitManage(request("/manage/institutions", `name=a&${suffix}`), upstream.fetcher)).status, status);
    assert.equal(upstream.calls.length, 1);
  }
});

test("zero/negative IDs are missing resources after CSRF; unsupported routes remain framework 404", async () => {
  for (const [path, detail] of [["/manage/institutions/0", "Вуз не найден"], ["/manage/channels/-1/enable", "Канал не найден"], ["/manage/platform-accounts/0/delete", "Аккаунт не найден"]]) {
    const upstream = server(); const response = await submitManage(request(path, `name=a&short_name=b&csrf_token=${csrf}`), upstream.fetcher);
    assert.equal(response.status, 404); assert.deepEqual(await response.json(), { detail }); assert.equal(upstream.calls.length, 1);
  }
  for (const path of ["/manage/channels/1/native-id", "/manage/institutions/1/delete", "/manage/nope", "/manage/institutions/a%2Fb"]) {
    const upstream = server(); const response = await submitManage(request(path), upstream.fetcher);
    assert.equal(response.status, 404); assert.deepEqual(await response.json(), { detail: "Not Found" }); assert.equal(upstream.calls.length, 0);
  }
});

test("viewer and non-admin delete cannot bypass RBAC using trusted-looking request headers", async () => {
  for (const [path, roles] of [["/manage/institutions", { canEdit: false, canDelete: false }], ["/manage/channels/1/delete", { canEdit: true, canDelete: false }]] as const) {
    const upstream = server(undefined, roles);
    const response = await submitManage(request(path, `name=a&csrf_token=${csrf}`, { "x-mranked-can-edit": "true", "x-mranked-can-delete": "true" }), upstream.fetcher);
    assert.equal(response.status, 403); assert.equal(upstream.calls.length, 1);
  }
});

test("same-origin, exact content type and announced size safeguards execute no command", async () => {
  for (const [headers, expected] of [[{ origin: "https://attacker.test" }, 403], [{ "content-type": "application/x-www-form-urlencoded-evil" }, 415], [{ "content-length": "196609" }, 413]] as [HeadersInit, number][]) {
    const upstream = server(); assert.equal((await submitManage(request(undefined, "name=a", headers), upstream.fetcher)).status, expected); assert.equal(upstream.calls.length, 1);
  }
});

test("same-origin forms retain the browser Host across NextURL loopback normalization", async () => {
  for (const host of ["127.0.0.1:18099", "[::1]:18099", "localhost:18099"]) {
    const upstream = server();
    const incoming = new NextRequest(`http://${host}/manage/institutions`, { method: "POST",
      headers: { ...Object.fromEntries(request().headers), host, origin: `http://${host}` },
      body: `name=a&csrf_token=${csrf}` });
    assert.equal(incoming.nextUrl.hostname, "localhost");
    const response = await submitManage(incoming, upstream.fetcher);
    assert.equal(response.status, 303, host); assert.equal(upstream.calls.length, 2);
  }
});

test("Host validation rejects cross-origin forms and ignores forged forwarded authorities", async () => {
  for (const [host, origin] of [["127.0.0.1:18099", "http://localhost:18099"],
    ["127.0.0.1:18099", "http://127.0.0.1:18100"], ["127.0.0.1:18099", "https://127.0.0.1:18099"],
    ["127.0.0.1:18099", "null"], ["m-ranked.test,attacker.test", "http://attacker.test"],
    ["m-ranked.test@attacker.test", "http://attacker.test"], ["attacker.test/", "http://attacker.test"]]) {
    const upstream = server();
    const incoming = new NextRequest("http://127.0.0.1:18099/manage/institutions", { method: "POST",
      headers: { ...Object.fromEntries(request().headers), host, origin, "x-forwarded-host": origin.replace(/^https?:\/\//, "") },
      body: `name=a&csrf_token=${csrf}` });
    assert.equal((await submitManage(incoming, upstream.fetcher)).status, 403, `${host} / ${origin}`);
    assert.equal(upstream.calls.length, 1); assert.equal(incoming.bodyUsed, false);
  }
});

test("unannounced oversized stream is cancelled and read errors are sanitized", async () => {
  for (const throws of [false, true]) {
    let cancelled = false;
    const stream = new ReadableStream<Uint8Array>({ pull(controller) { if (throws) controller.error(new Error("secret stream failure")); else controller.enqueue(new Uint8Array(100_000)); }, cancel() { cancelled = true; } });
    const incoming = new NextRequest("https://m-ranked.test/manage/institutions", { method: "POST", headers: request().headers, body: stream, duplex: "half" } as ConstructorParameters<typeof NextRequest>[1]);
    const upstream = server(); const response = await submitManage(incoming, upstream.fetcher);
    assert.equal(response.status, throws ? 400 : 413); assert.equal(cancelled, !throws); assert.equal(upstream.calls.length, 1); assert.doesNotMatch(await response.text(), /secret/);
  }
});

test("upstream errors are fixed allowlisted values and never reveal exception details", async () => {
  for (const [status, type, detail, code] of [
    [400, "urn:m-ranked:problem:legacy-form", "MAX chat_id должен быть числом", "invalid"],
    [400, "urn:m-ranked:problem:legacy-form", "password=secret", "failed"],
    [400, "urn:m-ranked:problem:invalid-request", "Укажите название вуза", "failed"],
    [500, "urn:m-ranked:problem:internal-error", "database-password=secret", "failed"],
    [503, "urn:m-ranked:problem:internal-error", "database-password=secret", "unavailable"],
    [404, "anything", "database-secret", "not-found"],
    [409, "anything", "database-secret", "conflict"],
  ] as const) {
    const response = await submitManage(request(undefined, `name=a&csrf_token=${csrf}&correlation_id=${correlation}`), server(() => Response.json({ type, detail }, { status })).fetcher);
    assert.equal(response.status, 303);
    assert.equal(response.headers.get("location"), `/manage?command_error=${code}&correlation_id=${correlation}`);
    assert.doesNotMatch(response.headers.get("location")!, /secret/);
  }
});

test("JSON failures declare UTF-8 explicitly", async () => {
  const response = await submitManage(request("/manage/institutions", "name=a&csrf_token=wrong"), server().fetcher);
  assert.equal(response.status, 403);
  assert.equal(response.headers.get("content-type"), "application/json; charset=utf-8");
  assert.match(await response.text(), /Недействительный защитный токен/);
});

test("an uncertain command result returns to the console with its correlation ID", async () => {
  const response = await submitManage(
    request(undefined, `name=a&csrf_token=${csrf}&correlation_id=${correlation}`),
    server(async () => { throw new Error("database-password=secret"); }).fetcher,
  );
  assert.equal(response.status, 303);
  assert.equal(response.headers.get("location"), `/manage?command_error=unavailable&correlation_id=${correlation}`);
});

test("malformed/oversized session, fetch failure and open redirects fail closed", async () => {
  for (const fetcher of [async () => Response.json({ token: "secret" }), async () => new Response("x".repeat(20_000))])
    assert.equal((await submitManage(request(), fetcher)).status, 502);
  assert.equal((await submitManage(request(), async () => { throw new Error("credential=secret"); })).status, 503);
  for (const location of ["https://evil.test/manage", "//evil.test/manage", "/manage?token=secret%0aLocation:evil", "/manage/other"])
    assert.equal((await submitManage(request(undefined, `name=a&csrf_token=${csrf}`), server(() => Response.json({ location })).fetcher)).status, 502);
});

test("servers and policies commands are ADMIN-only and forward their form fields", async () => {
  const body = new URLSearchParams({ csrf_token: csrf, coldAfterDays: "45", backupCopies: "2", "backup_server-2": "on",
    "archive_server-1": "on", "archive_server-2": "on", "x-evil header": "1" }).toString();
  const editor = server(undefined, { canEdit: true, canDelete: false });
  const denied = await submitManage(request("/manage/policies/storage", body), editor.fetcher);
  assert.equal(denied.status, 403);
  assert.equal(editor.calls.length, 1);

  const admin = server(() => Response.json({ location: "/manage?tab=servers&storage_status=policy-storage" }));
  const response = await submitManage(request("/manage/policies/storage", body), admin.fetcher);
  assert.equal(response.status, 303);
  assert.equal(response.headers.get("location"), "/manage?tab=servers&storage_status=policy-storage");
  const forwarded = JSON.parse(String(admin.calls[1].init.body));
  assert.equal(forwarded.path, "/manage/policies/storage");
  // Поля выведенного холодного архива (0063) больше не пересылаются.
  assert.deepEqual(forwarded.fields, { coldAfterDays: "45", backupCopies: "2", "backup_server-2": "on" });

  for (const path of ["/manage/servers", "/manage/servers/server-3"]) {
    const accepted = server();
    assert.equal((await submitManage(request(path, `csrf_token=${csrf}`), accepted.fetcher)).status, 303, path);
  }
  for (const path of ["/manage/servers/Server_3", "/manage/policies/other", "/manage/archive/run", "/manage/archive/analysis"]) {
    assert.equal((await submitManage(request(path, `csrf_token=${csrf}`), server().fetcher)).status, 404, path);
  }
});

test("bulk table actions get the command result as JSON instead of a redirect", async () => {
  const body = `csrf_token=${csrf}&expected_row_version=3&correlation_id=${correlation}`;
  const json = { "x-mranked-response": "json" };
  const ok = await submitManage(request("/manage/platform-accounts/7/disable", body, json),
    server(() => Response.json({ location: "/manage?platform_status=account-disabled" })).fetcher);
  assert.equal(ok.status, 200);
  assert.deepEqual(await ok.json(), { location: "/manage?platform_status=account-disabled" });
  const conflict = await submitManage(request("/manage/platform-accounts/7/disable", body, json),
    server(() => Response.json({ detail: "stale" }, { status: 409 })).fetcher);
  assert.equal(conflict.status, 200);
  assert.deepEqual(await conflict.json(), { location: `/manage?command_error=conflict&correlation_id=${correlation}` });
  // Без заголовка — прежний переход для HTML-формы.
  const form = await submitManage(request("/manage/platform-accounts/7/disable", body), server().fetcher);
  assert.equal(form.status, 303);
});

test("m-rating update streams NDJSON progress when requested and falls back to 303 for plain forms", async () => {
  const body = `csrf_token=${csrf}&expected_row_version=0&correlation_id=${correlation}`;
  const ndjson = '{"type":"step","stage":"fetch","state":"done","percent":16,"detail":"ok"}\n{"type":"done","percent":100}\n';
  const upstream = server((init) => {
    const headers = new Headers(init.headers);
    assert.equal(headers.get("accept"), "application/x-ndjson");
    assert.equal(headers.get("X-XSRF-TOKEN"), csrf);
    return new Response(ndjson, { status: 200, headers: { "Content-Type": "application/x-ndjson; charset=utf-8" } });
  });
  const streamed = await submitManage(request("/manage/m-rating/update", body, { "x-mranked-response": "stream" }), upstream.fetcher);
  assert.equal(streamed.status, 200);
  assert.equal(streamed.headers.get("content-type"), "application/x-ndjson; charset=utf-8");
  assert.equal(streamed.headers.get("cache-control"), "no-store");
  assert.equal(streamed.headers.get("x-accel-buffering"), "no");
  assert.equal(await streamed.text(), ndjson);

  // Для обычной HTML-формы без заголовка — прежний 303-редирект.
  const plain = await submitManage(request("/manage/m-rating/update", body), server(() => Response.json({ location: "/manage?m_rating_status=updated" })).fetcher);
  assert.equal(plain.status, 303);
  assert.equal(plain.headers.get("location"), "/manage?m_rating_status=updated");
});
