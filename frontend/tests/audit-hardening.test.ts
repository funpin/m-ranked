import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { SIGNAL_LEGEND } from "../lib/anomaly";
import { KNOWN_PLATFORMS } from "../lib/landing";
import { ARTICLES } from "../lib/methodology";
import { formatRemovedShare } from "../lib/rating";
import { safeExternalUrl } from "../lib/safe-url";

test("safeExternalUrl allows only explicit HTTP(S) URLs and rejects active schemes", () => {
  assert.equal(safeExternalUrl("https://vk.com/msu"), "https://vk.com/msu");
  assert.equal(safeExternalUrl("  http://example.test/path?a=1 "), "http://example.test/path?a=1");
  for (const bad of [
    null, undefined, "", "   ",
    "javascript:alert(1)", "JAVASCRIPT:alert(1)",
    "data:text/html,<script>alert(1)</script>",
    "vbscript:msgbox(1)", "file:///etc/passwd", "/relative/path", "//evil.test/x",
  ]) {
    assert.equal(safeExternalUrl(bad), null, String(bad));
  }
});

test("formatRemovedShare shows <1 % for small non-zero removals instead of hiding them", () => {
  assert.equal(formatRemovedShare(0, 1000), null);
  assert.equal(formatRemovedShare(10, 0), null);
  assert.equal(formatRemovedShare(2, 1000), "<1 %");
  assert.equal(formatRemovedShare(4, 1000), "<1 %");
  assert.equal(formatRemovedShare(5, 1000), "1 %");
  assert.equal(formatRemovedShare(250, 1000), "25 %");
});

test("landing platform metrics and methodology signal count stay aligned with backend capabilities", () => {
  const capabilities = readFileSync(new URL("../../api/statistics_capabilities.py", import.meta.url), "utf8");
  assert.match(capabilities, /"telegram":\s*frozenset\(\{"views", "reactions", "comments"\}\)/);
  assert.match(capabilities, /"max":\s*frozenset\(\{"views", "reactions"\}\)/);
  assert.equal((KNOWN_PLATFORMS.telegram.metrics as readonly string[]).includes("пересылки"), false);
  assert.equal((KNOWN_PLATFORMS.telegram.metrics as readonly string[]).includes("комментарии"), true);
  assert.equal((KNOWN_PLATFORMS.max.metrics as readonly string[]).includes("комментарии"), false);
  assert.equal(SIGNAL_LEGEND.length, 20);
  const signalsArticle = ARTICLES.find((item) => item.slug === "signals");
  assert.match(signalsArticle?.description ?? "", /Двадцать/);
});
