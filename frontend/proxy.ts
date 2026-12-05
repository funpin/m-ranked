import { NextResponse, type NextRequest } from "next/server";
import { legacyQueryErrors } from "./lib/legacy-validation";
import { legacyDetailError } from "./lib/legacy-detail-error";
import { prepareManage } from "./lib/manage-facade";
import { probePublication } from "./lib/cache-policy";
import { overviewRedirect } from "./lib/overview-redirect";

// Строгая политика с одноразовым nonce. Инлайн-скрипты разрешены только со
// своим nonce, поэтому внедрённый в разметку скрипт не выполнится. Стили
// остаются с 'unsafe-inline': Recharts печатает <style> в разметку страницы,
// и перевод их на nonce — отдельная работа (владелец: фронтенд, до 2026-12-31).
function policy(nonce: string | null, servedOverHttps: boolean): string {
  const script = nonce === null
    ? "'self' 'unsafe-inline'"
    : `'self' 'nonce-${nonce}' 'strict-dynamic'${process.env.NODE_ENV === "development" ? " 'unsafe-eval'" : ""}`;
  return [
    "default-src 'self'",
    `script-src ${script}`,
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:",
    "font-src 'self' data:",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'self'",
    "frame-src 'none'",
    "manifest-src 'self'",
    "worker-src 'self' blob:",
    // Safari upgrades even localhost assets to HTTPS. Keep this directive only
    // when the browser itself reaches the site over HTTPS.
    ...(servedOverHttps ? ["upgrade-insecure-requests"] : []),
  ].join("; ");
}

function nonceValue(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return btoa(String.fromCharCode(...bytes));
}

export async function proxy(request: NextRequest) {
  const detail = legacyQueryErrors(request.nextUrl);
  if (detail.length) return NextResponse.json({ detail }, { status: 422, headers: { "Cache-Control": "no-store" } });
  const moved = overviewRedirect(new URL(request.nextUrl.href));
  if (moved) return NextResponse.redirect(moved, 308);
  let cacheSeconds: string | null = null;
  if(request.method === "GET") {
    const apiOrigin = process.env.PUBLIC_API_BASE_URL?.trim() || process.env.API_BASE_URL || "http://127.0.0.1:8080";
    const incomingUrl = new URL(request.nextUrl.href);
    const probe = await probePublication(incomingUrl, apiOrigin);
    if (probe) {
      if (probe.failure) return probe.failure;
      cacheSeconds = probe.cacheSeconds;
    } else {
      const failure = await legacyDetailError(incomingUrl, apiOrigin);
      if (failure) return failure;
    }
  }
  const requestHeaders = new Headers(request.headers);
  // Заголовки политики, пути, сессии и nonce приходят только отсюда: присланные
  // клиентом удаляются, иначе чужой заголовок задал бы предсказуемый nonce или подделал вход.
  for (const key of [
    "x-nonce", "x-mranked-path", "x-mranked-platform",
    "x-mranked-csrf", "x-mranked-can-edit", "x-mranked-can-delete", "x-mranked-signed-in",
    "content-security-policy", "content-security-policy-report-only",
  ]) requestHeaders.delete(key);
  requestHeaders.set("x-mranked-path", request.nextUrl.pathname);
  const queryPlatform = request.nextUrl.searchParams.get("platform");
  if (queryPlatform) requestHeaders.set("x-mranked-platform", queryPlatform);
  const sessionProbe = request.nextUrl.pathname === "/manage/session";
  const administrative = request.nextUrl.pathname === "/manage"
    || request.nextUrl.pathname.startsWith("/manage/")
    || request.nextUrl.pathname === "/rating/clean"
    || request.nextUrl.pathname.startsWith("/rating/clean/");
  // Nonce выдаётся только там, где страница рисуется на каждый запрос. Публичные
  // страницы отдаются из кэша: nonce в них устарел бы раньше, чем дошёл до
  // читателя, поэтому у них пока прежняя политика без строгого script-src.
  const nonce = administrative && !sessionProbe ? nonceValue() : null;
  // Nginx terminates TLS in production and sets X-Forwarded-Proto itself.
  // Direct local HTTP has no TLS endpoint for upgraded CSS/JS requests.
  const servedOverHttps = request.nextUrl.protocol === "https:"
    || request.headers.get("x-forwarded-proto") === "https";
  const strict = policy(nonce, servedOverHttps);
  if (nonce !== null) {
    requestHeaders.set("x-nonce", nonce);
    // Next читает политику из заголовка запроса и сам проставляет nonce своим скриптам.
    requestHeaders.set("content-security-policy", strict);
  }
  const response = (request.method === "GET" || request.method === "HEAD") && administrative && !sessionProbe
    ? await prepareManage(request, requestHeaders)
    : NextResponse.next({ request: { headers: requestHeaders } });
  response.headers.set("Content-Security-Policy", strict);
  // Срок готовой страницы в кэше nginx; до клиента заголовок не доходит.
  // Для приватных страниц явно запрещаем кэш nginx (proxy_ignore_headers игнорирует Cache-Control).
  if (administrative) response.headers.set("X-Accel-Expires", "0");
  else if (cacheSeconds) response.headers.set("X-Accel-Expires", cacheSeconds);
  return response;
}

export const config = { matcher: ["/((?!api|_next/static|_next/image|favicon.ico|emoji).*)"] };
