const DAY = 86_400;

/** Сколько готовая страница поста живёт в кэше nginx (X-Accel-Expires), по
 *  возрасту поста: у старше сорока суток сбор закончен и страница не меняется,
 *  у свежего замеры приходят каждые несколько минут. Отставание не больше шага
 *  сбора этого возраста. */
export function publicationCacheSeconds(publishedAt: string, now = Date.now()): number {
  const age = (now - Date.parse(publishedAt)) / 1000;
  if (!Number.isFinite(age) || age < 0) return 0;
  if (age >= 40 * DAY) return DAY;
  if (age >= 7 * DAY) return 3600;
  if (age >= DAY) return 900;
  return 120;
}

const NOT_FOUND_HTML =
  '<!doctype html><html lang="ru"><head><title>Публикация не найдена</title></head><body><main>Публикация не найдена</main></body></html>';

export interface PublicationProbe {
  failure: Response | null;
  cacheSeconds: string | null;
}

/** Один лёгкий запрос к истории поста (`limit=1`) вместо пары последовательных
 *  проверок и разбора 3 000 строк в прокси: отвечает и за 404, и за срок кэша
 *  nginx (X-Accel-Expires). Если API вернул ошибку, страница сама покажет экран
 *  недоступности с кодом 200 без кэширования. */
export async function probePublication(url: URL, apiOrigin: string,
  fetcher: typeof fetch = fetch): Promise<PublicationProbe | null> {
  const match = /^\/publications\/([0-9a-f-]{36})$/i.exec(url.pathname);
  if (!match) return null;
  try {
    const target = new URL(`/api/v1/publications/${match[1]}/history`, apiOrigin);
    target.searchParams.set("limit", "1");
    const response = await fetcher(target, { cache: "no-store", signal: AbortSignal.timeout(10_000) });
    if (response.status === 404) {
      await response.body?.cancel();
      return {
        failure: new Response(NOT_FOUND_HTML, {
          status: 404,
          headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" },
        }),
        cacheSeconds: null,
      };
    }
    if (!response.ok) {
      await response.body?.cancel();
      return { failure: null, cacheSeconds: null };
    }
    const body = await response.json() as { publication?: { publishedAt?: string } };
    const seconds = body.publication?.publishedAt ? publicationCacheSeconds(body.publication.publishedAt) : 0;
    return { failure: null, cacheSeconds: seconds > 0 ? String(seconds) : null };
  } catch {
    return { failure: null, cacheSeconds: null };
  }
}

/** Срок кэша для /publications/{uuid} — только если история поста получена. */
export async function publicationCacheHeader(url: URL, apiOrigin: string,
  fetcher: typeof fetch = fetch): Promise<string | null> {
  const probe = await probePublication(url, apiOrigin, fetcher);
  return probe?.cacheSeconds ?? null;
}
