"""Ночной профиль позднего отклика и аккаунтные находки: python -m anomaly_analysis.account_tail_job.

Читает только сводки постов (analytics.post_anomaly_state.tail_ledger,
~200 байт на пост) и часы признаков синхронного подъёма из их выводов — то,
что работник анализа уже построил из прочитанных им рядов; замеры не читаются. Пишет строку на аккаунт в
analytics.account_tail_profile и удаляет строки старше срока хранения, затем
переписывает analytics.account_anomaly_finding. Метод и пороги —
anomaly_analysis/v2/account_tail.py и v2/account_findings.py.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, timedelta
import logging
import os
from pathlib import Path
import time

from .metrics import write_textfile
from .v2.account_findings import (
    METHOD_VERSION as FINDINGS_VERSION, WINDOW_DAYS, LedgerPost, SynchronyEvent, findings, with_texts,
)
from .v2.account_tail import POSTS_FROM_DAYS, POSTS_UNTIL_DAYS, PostLedger, profiles, window_end
from .v2.discount import account_reaction_discounts
from .v2 import reach_findings
from .v2.store import PostgresAnomalyStore
from .v2.tail_ledger import MOSCOW, ledger_from_payload

RETENTION_DAYS = 90

log = logging.getLogger("anomaly_analysis.account_tail_job")


def run(store: PostgresAnomalyStore, computed_for: date, retention_days: int = RETENTION_DAYS):
    accounts = store.read_tail_accounts()
    end = window_end(computed_for)
    rows = store.read_tail_ledgers(end - timedelta(days=POSTS_FROM_DAYS), end - timedelta(days=POSTS_UNTIL_DAYS))
    posts = []
    for row in rows:
        ledger = ledger_from_payload(row["tail_ledger"])
        platform = accounts.get(row["account_id"])
        if ledger is not None and platform is not None:
            posts.append(PostLedger(row["publication_id"], row["account_id"], platform, row["published_at"], ledger))
    result = profiles(posts, accounts, computed_for)
    store.write_tail_profiles(result, computed_for - timedelta(days=retention_days))
    return result, len(posts)


def run_findings(store: PostgresAnomalyStore, computed_for: date, tail_profiles=()):
    end = window_end(computed_for)
    start = end - timedelta(days=WINDOW_DAYS)
    posts = []
    for row in store.read_finding_ledgers(start, end):
        ledger = ledger_from_payload(row["tail_ledger"])
        if ledger is not None:
            posts.append(LedgerPost(row["publication_id"], row["account_id"], row["platform"],
                                    row["published_at"], bool(row["is_repost"]), ledger,
                                    row.get("institution_id"), row.get("publication_type"),
                                    row.get("promotion_kind")))
    tail_status = {item.account_id: (item.platform, item.status, {**item.metrics})
                   for item in tail_profiles if item.status is not None}
    persistent = [account for account, (_, status, _) in tail_status.items() if status == 2]
    late = store.read_late_members(persistent, start, end)
    synchrony = [SynchronyEvent(row["account_id"], row["platform"], row["publication_id"], row["hour"])
                 for row in store.read_synchrony_events(start, end)]
    result = [with_texts(item) for item in findings(posts, computed_for, late, tail_status, synchrony)]
    vk_accounts = sorted({post.account_id for post in posts if post.platform in reach_findings.PROMOTION_PLATFORMS}, key=str)
    subscribers = store.read_latest_subscribers(vk_accounts, start)
    # Находки по охватам: уровни и признаки постов окна плюс те же сводки.
    levels = [reach_findings.PostLevel(row["publication_id"], row["account_id"], row["platform"],
                                       row["published_at"], int(row["level"]), frozenset(row["patterns"] or ()),
                                       bool(row["view_pack"]))
              for row in store.read_post_levels(start, end)]
    waves = reach_findings.account_waves(posts, computed_for)
    reach = (reach_findings.view_pack_findings(levels, computed_for)
             + reach_findings.level3_findings(levels, computed_for)
             + [finding for finding, _ in waves]
             + reach_findings.promotion_findings(posts, computed_for, subscribers)
             + reach_findings.early_response_findings(posts, computed_for)
             + reach_findings.response_link_findings(posts, computed_for))
    # «Без суточного ритма» (flat_day_findings) не публикуется: на копии прода
    # 01.09–07.10 не подтвердилась (research/reach-audit-2026-10/VALIDATION.md).
    result += [with_texts(item) for item in reach]
    store.write_account_findings(result, FINDINGS_VERSION)
    store.write_view_discounts(reach_findings.view_discounts(posts, waves))
    profile_metrics = {item.account_id: item.metrics for item in tail_profiles}
    store.write_account_reaction_discounts(account_reaction_discounts(posts, result, profile_metrics))
    return result


def computed_for_from(as_of: str | None) -> date:
    """Сутки расчёта — московская дата момента: по умолчанию сейчас."""
    from .backfill import parse_as_of
    return parse_as_of(as_of).astimezone(MOSCOW).date()


def main() -> None:
    parser = argparse.ArgumentParser(description="Nightly account tail profiles and account findings")
    parser.add_argument("--as-of", help="Compute as of this ISO moment with time zone (local copies only)")
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    dsn = os.environ.get("ANOMALY_DATABASE_URL", "").strip()
    if not dsn:
        raise SystemExit("ANOMALY_DATABASE_URL is required")
    metrics_value = os.environ.get("ANOMALY_TAIL_METRICS_FILE", "").strip()
    started = time.monotonic()
    # Окно заканчивается московской полночью: последние полные сутки — вчера.
    computed_for = computed_for_from(arguments.as_of)
    store = PostgresAnomalyStore(dsn)
    result, posts = run(store, computed_for)
    found = run_findings(store, computed_for, result)
    statuses = Counter((item.platform, "abstain" if item.status is None else str(item.status)) for item in result)
    log.info("account tail profiles for %s: %d accounts, %d post ledgers, %s", computed_for, len(result), posts,
             dict(sorted(statuses.items())))
    samples = [("tail_last_run_unixtime", "gauge", {}, time.time()),
               ("tail_run_seconds", "gauge", {}, time.monotonic() - started),
               ("tail_post_ledgers", "gauge", {}, posts)]
    samples += [("tail_profiles", "gauge", {"platform": platform, "status": status}, count)
                for (platform, status), count in sorted(statuses.items())]
    kinds = Counter((item.platform, item.kind) for item in found)
    log.info("account findings for %s: %s", computed_for, dict(sorted(kinds.items())))
    samples += [("account_findings", "gauge", {"platform": platform, "kind": kind}, count)
                for (platform, kind), count in sorted(kinds.items())]
    write_textfile(Path(metrics_value) if metrics_value else None, samples)


if __name__ == "__main__":
    main()
