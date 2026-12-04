"""Unit & contract tests for Nginx perimeter and Backend API hardening (Branch 2)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
import subprocess
from types import SimpleNamespace
from uuid import uuid4

import pytest

from api import cache as cache_mod, dto
from api.db import Database
from api.errors import NotFound
from api.routes import system as system_route
from api.sql import analysis, details, findings, overview, own_rating, rating, statistics


ROOT = Path(__file__).resolve().parents[1]
NGINX = ROOT / "operations" / "nginx"


def test_nginx_prefetch_and_warmup_hardening_in_configs() -> None:
    traffic = (NGINX / "traffic.conf").read_text(encoding="utf-8")
    # AUD-004: Next-Router-Prefetch / RSC exemptions gated by mr_pass and normalized maps.
    assert "$m_ranked_verified_prefetch" in traffic
    assert "$m_ranked_verified_rsc" in traffic
    assert 'map "$m_ranked_agent_class:$http_next_router_prefetch"' not in traffic
    assert 'map "$m_ranked_agent_class|$request_method|$http_next_router_prefetch|' not in traffic

    page_cache = (NGINX / "page-cache-location.conf").read_text(encoding="utf-8")
    assert "$http_next_router_prefetch" not in page_cache
    assert "$m_ranked_prefetch" in page_cache
    assert "proxy_set_header Next-Router-Prefetch $m_ranked_prefetch;" in page_cache

    # AUD-005: external X-M-Ranked-Cache-Warmup stripped on every forward conf.
    for conf_name in ("proxy-common.conf", "site-forward.conf", "gateway-forward.conf"):
        text = (NGINX / conf_name).read_text(encoding="utf-8")
        assert 'proxy_set_header X-M-Ranked-Cache-Warmup "";' in text, conf_name

    # AUD-052 #4: fixed canonical host in port-80 redirect.
    main_conf = (NGINX / "m-ranked.conf").read_text(encoding="utf-8")
    assert "return 301 https://m.funpin.org$request_uri;" in main_conf
    assert "return 301 https://$host$request_uri;" not in main_conf


def test_pass_js_safe_target_blocks_control_chars_and_open_redirects() -> None:
    """AUD-021: safeTarget() in operations/nginx/pass.js rejects %09 (tab) and control chars."""
    pass_js = (NGINX / "pass.js").read_text(encoding="utf-8")
    # Extract safeTarget function and run it directly in Node.
    start = pass_js.index("function safeTarget(")
    end = pass_js.index("\n}\n", start) + 3
    fn_src = f"const MAX_TARGET = 2048;\n{pass_js[start:end]}\n"
    script = fn_src + r"""
const bad = ["//evil.com", "/\\evil.com", "/\t/evil.com", "/\r\n/evil.com", "/\x00/evil.com", "https://evil.com", ""];
for (const v of bad) {
  if (safeTarget(v) !== "/") {
    console.error("FAILED BAD:", JSON.stringify(v), "->", JSON.stringify(safeTarget(v)));
    process.exit(1);
  }
}
const good = ["/", "/publications/abc-123?tab=history", "/rating/own?month=2026-11"];
for (const v of good) {
  if (safeTarget(v) !== v) {
    console.error("FAILED GOOD:", JSON.stringify(v), "->", JSON.stringify(safeTarget(v)));
    process.exit(1);
  }
}
console.log("OK");
"""
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    assert proc.stdout.strip() == "OK"


def test_redis_secret_filter_allows_innocent_public_words_and_blocks_real_secrets() -> None:
    """AUD-032: обычные слова cookie/password/authorization в названии канала не ломают кэш."""
    assert cache_mod._SECRET.search('{"title":"Кафедра password-менеджмента и cookie"}') is None
    assert cache_mod._SECRET.search('{"title":"Официальный канал authorization lab"}') is None
    assert cache_mod._SECRET.search('{"authorization":"Bearer secret-token-123456"}') is not None
    assert cache_mod._SECRET.search('{"passwordHash":"$2b$12$abcdef"}') is not None
    assert cache_mod._SECRET.search('{"cookie":"__Host-mranked-admin=abc"}') is not None
    assert cache_mod._SECRET.search('{"dsn":"postgresql://user:pass@127.0.0.1/db"}') is not None
    assert cache_mod._SECRET.search('{"header":"Bearer abcdefghijklmnop"}') is not None


def test_overview_row_uses_previous_window_samples_not_current() -> None:
    """AUD-031: previousTotalMetadata.sampleSize отражает прошлое окно, а не текущее."""
    now = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
    card = {
        "entity_id": uuid4(), "entity_type": "institutions", "legacy_id": 1,
        "legacy_route": "/institutions/1", "institution_id": uuid4(), "institution_legacy_id": 1,
        "canonical_name": "Тест", "short_name": "Тест", "platform": "all", "period_key": "7d",
        "account_count": 2, "enabled_account_count": 2, "connected_platform_count": 2,
        "subscriber_count": 1000, "last_checked_at": now, "last_error_code": None,
        "status_code": "connected", "rating_rank": 1, "rating_score": 80.0,
        "rating_period": "Октябрь 2026", "rating_fetched_at": now,
        "total_publication_count": 20, "activity_publication_count": 15, "new_publication_count": 10,
        "anomaly_level2_count": 0, "anomaly_level3_count": 0, "account_finding_count": 0,
        "total_views": 5000, "median_views": 500, "views_samples": 15,
        "total_reactions": 200, "median_reactions": 20, "reactions_samples": 15,
        "total_comments": 50, "median_comments": 5, "comments_samples": 15,
        "total_shares": 30, "median_shares": 3, "shares_samples": 15,
        "sample_denominator": 15, "as_of": now,
        "previous_publication_count": 0,
        "previous_total_views": None, "previous_median_views": None,
        "previous_total_reactions": None, "previous_median_reactions": None,
        "previous_total_comments": None, "previous_median_comments": None,
        "previous_total_shares": None, "previous_median_shares": None,
    }
    row = dto.overview_row(card, [], 1)
    assert row["views"]["previousTotalMetadata"]["sampleSize"] == 0
    card["previous_publication_count"] = 8
    card["previous_total_views"] = 2000
    card["previous_views_samples"] = 6
    row2 = dto.overview_row(card, [], 1)
    assert row2["views"]["previousTotalMetadata"]["sampleSize"] == 6


def test_public_sql_visibility_cutoff_and_rating_invariants() -> None:
    # AUD-023: analysis SQL uses visible_* views.
    assert "ingest.visible_publication" in analysis.RESOLVE
    assert "catalog.visible_platform_account" in analysis.ACCOUNT_LEVELS
    assert "catalog.visible_platform_account" in analysis.TAIL_PROFILE
    assert "catalog.visible_platform_account" in analysis.POST_FINDINGS
    assert "catalog.visible_platform_account" in analysis.ACCOUNT_FINDINGS
    # AUD-031: no stale latest.observed_at <= as_of in ACCOUNT_STATS (publication_latest), ANOMALOUS, statistics.
    latest_block = details.ACCOUNT_STATS.split("latest AS MATERIALIZED", 1)[1].split("), measured AS", 1)[0]
    assert "snapshot.observed_at<=%(as_of)s" not in latest_block
    assert "latest.observed_at<=%(as_of)s" not in findings.ANOMALOUS
    assert "NOT latest.synthetic AND latest.quality<>'invalid'" in findings.ANOMALOUS
    assert "latest.observed_at<=" not in statistics.PUBLICATIONS
    assert "latest.observed_at<=" not in statistics.ENTITIES
    # AUD-029: rating SQL filters synthetic/invalid and joins context_recheck.
    assert "post_anomaly_context_recheck" in rating.PLATFORM_INFLATION
    assert "post_anomaly_context_recheck" in own_rating.OWN_ACCOUNTS
    assert "NOT latest.synthetic AND latest.quality <> 'invalid'" in rating.PLATFORM_MONTH
    assert "NOT latest.synthetic AND latest.quality <> 'invalid'" in own_rating.OWN_ACCOUNTS
    # AUD-047: overview excludes promotion from account_findings and escapes LIKE; db.stream removed.
    assert "finding.kind<>'promotion'" in overview.OVERVIEW
    assert "ESCAPE '\\'" in overview.OVERVIEW
    assert not hasattr(Database, "stream")


def test_server_live_unknown_server_raises_rfc7807_not_found() -> None:
    """AUD-047 #1: /api/v1/admin/servers/{server}/live returns RFC 7807 NotFound."""
    class _FakeDb:
        async def admin_fetch_all(self, _sql, _params=None):
            return []

    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(db=_FakeDb(), clock=lambda: 1000.0)))
    with pytest.raises(NotFound):
        asyncio.run(system_route.server_live(req, None, "nonexistent", None))
