import assert from "node:assert/strict";
import test from "node:test";
import { NextRequest } from "next/server";
import { checkManageSession } from "../app/manage/session/route";
import { proxy } from "../proxy";

test("checkManageSession returns signedIn=false with no-store and 0 upstream calls when cookie is absent", async () => {
  let called = 0;
  const req = new NextRequest("https://m-ranked.test/manage/session");
  const res = await checkManageSession(req, async () => {
    called++;
    return Response.json({});
  });
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("cache-control"), "no-store");
  assert.deepEqual(await res.json(), { signedIn: false });
  assert.equal(called, 0);
});

test("checkManageSession validates session cookie against admin catalog session", async () => {
  const req = new NextRequest("https://m-ranked.test/manage/session", {
    headers: { cookie: "__Host-mranked-admin=abc123_session" },
  });
  const ok = await checkManageSession(req, async (_input, init) => {
    const headers = new Headers(init?.headers);
    assert.equal(headers.get("cookie"), "__Host-mranked-admin=abc123_session");
    return Response.json({ headerName: "X-XSRF-TOKEN", token: "t" }, { status: 200 });
  });
  assert.equal(ok.headers.get("cache-control"), "no-store");
  assert.deepEqual(await ok.json(), { signedIn: true });

  const expired = await checkManageSession(req, async () => new Response(null, { status: 401 }));
  assert.deepEqual(await expired.json(), { signedIn: false });
});

test("proxy marks /rating/clean as administrative with X-Accel-Expires=0 and Cache-Control=no-store", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async () => new Response(null, { status: 401 })) as typeof fetch;
  try {
    const req = new NextRequest("https://m-ranked.test/rating/clean");
    const res = await proxy(req);
    assert.equal(res.headers.get("x-accel-expires"), "0");
    assert.equal(res.headers.get("cache-control"), "no-store");
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("proxy skips prepareManage on GET /manage/session (0 upstream calls) while keeping X-Accel-Expires=0", async () => {
  let fetched = 0;
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async () => {
    fetched++;
    return new Response(null, { status: 401 });
  }) as typeof fetch;
  try {
    const req = new NextRequest("https://m-ranked.test/manage/session");
    const res = await proxy(req);
    assert.equal(fetched, 0, "proxy must not call FastAPI session endpoint on /manage/session");
    assert.equal(res.headers.get("x-accel-expires"), "0");
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("proxy enforces prepareManage and no-store on HEAD /rating/clean and /rating/clean/", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = (async () => new Response(null, { status: 401 })) as typeof fetch;
  try {
    for (const url of ["https://m-ranked.test/rating/clean", "https://m-ranked.test/rating/clean/"]) {
      const req = new NextRequest(url, {
        method: "HEAD",
        headers: { "x-mranked-signed-in": "true" },
      });
      const res = await proxy(req);
      assert.equal(res.headers.get("x-accel-expires"), "0", url);
      assert.equal(res.headers.get("cache-control"), "no-store", url);
      assert.equal(res.headers.get("x-middleware-request-x-mranked-signed-in"), "false", url);
    }
  } finally {
    globalThis.fetch = originalFetch;
  }
});
