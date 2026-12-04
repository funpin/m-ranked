/** Validates an external URL from API data before rendering it in `<a href>`.
 *  Only explicit HTTP(S) URLs are allowed (TM-04); schemes such as `javascript:`
 *  or `data:` return `null`. */
export function safeExternalUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  const trimmed = url.trim();
  if (!trimmed) return null;
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === "https:" || parsed.protocol === "http:" ? trimmed : null;
  } catch {
    return null;
  }
}
