import { NextResponse, type NextRequest } from "next/server";

const SESSION_COOKIE = "__Host-mranked-admin";
const NO_STORE = { "Cache-Control": "no-store", "Referrer-Policy": "same-origin" };

function sessionUrl(): URL {
  const base = new URL(process.env.API_BASE_URL ?? "http://127.0.0.1:8080");
  if (base.username || base.password || !["http:", "https:"].includes(base.protocol)) {
    throw new Error("Invalid private API URL");
  }
  return new URL("/api/v1/admin/catalog/session", base);
}

/** Легковесная проверка наличия активной сессии без 401-шума для обычных посетителей. */
export async function checkManageSession(request: NextRequest, fetcher: typeof fetch = fetch): Promise<NextResponse> {
  const token = request.cookies.get(SESSION_COOKIE)?.value;
  if (!token || !/^[A-Za-z0-9_-]{1,512}$/.test(token)) {
    return NextResponse.json({ signedIn: false }, { headers: NO_STORE });
  }
  try {
    const upstream = await fetcher(sessionUrl(), {
      headers: { Accept: "application/json", Cookie: `${SESSION_COOKIE}=${token}` },
      redirect: "error",
      cache: "no-store",
      signal: AbortSignal.timeout(5000),
    });
    await upstream.body?.cancel();
    return NextResponse.json({ signedIn: upstream.ok }, { headers: NO_STORE });
  } catch {
    return NextResponse.json({ signedIn: false }, { headers: NO_STORE });
  }
}

export async function GET(request: NextRequest): Promise<NextResponse> {
  return checkManageSession(request);
}
