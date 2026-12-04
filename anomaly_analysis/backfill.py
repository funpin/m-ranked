"""Разовая перепроверка постов окна с агрегатами аккаунта на всё окно.

Работник смотрит синхронность по агрегатам последних трёх суток: так память
не растёт с глубиной, а найденный признак потом переносится из прежнего
вывода. Но после смены методики событие недельной давности (вброс на посты
Московского Политеха 02.09) работник заново не найдёт — его окно уже ушло.
Перепроверка идёт аккаунт за аккаунтом: агрегаты одного аккаунта за всё окно
читаются одним запросом, все его посты анализируются с ними, и результат
пишется тем же путём, что у работника. Память — на один аккаунт.

Запускать при остановленном работнике: иначе он может перезаписать пост
выводом без найденного здесь признака.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import logging
import os
import shutil
import time

from .v2.levels import assess
from .v2.mature_reference import bundled_reference
from .v2.tail_ledger import build_ledger
from uuid import UUID
from .v2.schedule import ScheduleConfig, plan
from .v2.series import CollectionCadence
from .v2.store import SERIES_BATCH, PostgresAnomalyStore, SeriesTarget, StateWrite
from .v2.worker import _carried

log = logging.getLogger("anomaly_analysis.backfill")
PLATFORMS = ("telegram", "vk", "max", "rutube")


def parse_as_of(value: str | None) -> datetime:
    """Момент анализа: по умолчанию сейчас; для проверки на копии БД — фиксированный."""
    if value is None:
        return datetime.now(timezone.utc)
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        raise SystemExit("--as-of needs a time zone, e.g. 2026-10-08T00:00:00+00:00")
    return moment.astimezone(timezone.utc)


def main() -> None:
    parser = argparse.ArgumentParser(description="Re-analyse every post of the window with full account activity")
    parser.add_argument("--days", type=int, default=35)
    parser.add_argument("--max-accounts", type=int, default=0, help="Bound this run; 0 means all")
    parser.add_argument("--after-account", type=UUID, help="Resume strictly after this completed account")
    parser.add_argument("--disable-mature-reference", action="store_true",
                        help="Remove new reference signals while preserving quality fixes")
    parser.add_argument("--redetect-synchrony", action="store_true",
                        help="Find synchrony signals of the window anew instead of carrying previous ones")
    parser.add_argument("--as-of", help="Analyse as of this ISO moment with time zone (local copies only)")
    arguments = parser.parse_args()
    if arguments.max_accounts < 0:
        raise SystemExit("--max-accounts must be non-negative")
    if not 1 <= arguments.days <= 75:
        raise SystemExit("--days must be between 1 and 75")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    dsn = os.environ.get("ANOMALY_DATABASE_URL", "").strip()
    if not dsn:
        raise SystemExit("ANOMALY_DATABASE_URL is required")
    disk_path = os.environ.get("MRANKED_STORAGE_PATH", "/var/lib/m-ranked")
    peak_bytes = int(os.environ.get("MRANKED_BACKFILL_PEAK_BYTES", "1000000000"))
    def require_space():
        if peak_bytes < 1:
            raise SystemExit("positive backfill disk budget required")
        try:
            usage = shutil.disk_usage(disk_path)
            fs = os.statvfs(disk_path)
        except OSError:
            raise SystemExit("backfill stopped: disk probe unavailable") from None
        if usage.free < usage.total // 5 + peak_bytes or (fs.f_files and fs.f_favail <= fs.f_files // 10):
            raise SystemExit("backfill stopped: insufficient disk reserve")
    require_space()
    store = PostgresAnomalyStore(dsn)
    schedule = ScheduleConfig.from_environment(os.environ)
    cadence = CollectionCadence.from_environment(os.environ)
    now = parse_as_of(arguments.as_of)
    since = now - timedelta(days=arguments.days)
    version = store.latest_accepted_norm_version()
    norms = {platform: store.read_norms(version, platform) for platform in PLATFORMS} if version else {}
    reference = None if arguments.disable_mature_reference else bundled_reference()
    accounts = store.backfill_accounts(since)
    if arguments.after_account is not None:
        accounts = [a for a in accounts if a.int > arguments.after_account.int]
    if arguments.max_accounts:
        accounts = accounts[:arguments.max_accounts]
    log.info("backfill started accounts=%d days=%d norm_version=%s", len(accounts), arguments.days, version)
    analyzed = failed = 0
    for position, account in enumerate(accounts, 1):
        require_space()
        started = time.monotonic()
        account_failed = 0
        rows = store.backfill_targets(account, since)
        # Агрегаты — с суток до самого старого поста: базе подъёма нужен хвост.
        activity = store.read_activity([account], since - timedelta(days=1), now,
                                       since - timedelta(days=1)).get(account)
        subscribers = store.read_subscribers([account], since - timedelta(days=1), now).get(account) or ()
        audience_offset = store.read_audience_offsets([account], as_of=now).get(account, 0)
        for start in range(0, len(rows), SERIES_BATCH):
            require_space()
            chunk = rows[start:start + SERIES_BATCH]
            series = store.read_series([SeriesTarget(row.publication_id, row.published_at) for row in chunk])
            writes: list[StateWrite] = []
            moment = now if arguments.as_of else datetime.now(timezone.utc)
            for row in chunk:
                subject = series.get(row.publication_id)
                if subject is None or not subject.observed_at:
                    account_failed += 1
                    log.error("backfill series unavailable publication=%s", row.publication_id)
                    continue
                try:
                    # Синхронность по упакованной истории соседей находится не всегда:
                    # прореженные старые замеры не дают почасовых приростов. Прежние
                    # признаки 8 переносятся, как это делает работник; повтор того же
                    # события сливается при сборке уровня. С --redetect-synchrony
                    # признаки окна ищутся заново по агрегатам с полной суточной
                    # базой: так снимаются записанные работником артефакты края его
                    # окна (база подъёма там была обрезана).
                    verdict = assess(subject, norms=norms.get(subject.platform), subscribers=subscribers,
                                     analyzed_at=moment, cadence=cadence, norm_version=version,
                                     activity=activity, reference=reference,
                                     carried=_carried(row, since if arguments.redetect_synchrony else moment),
                                     audience_offset=audience_offset)
                except Exception:  # закончить аккаунт, но не продвигать курсор при ошибках
                    account_failed += 1
                    log.exception("backfill post failed publication=%s", row.publication_id)
                    continue
                decision = plan(schedule, platform=subject.platform, published_at=subject.published_at,
                                now=moment, new_points=len(subject.observed_at), analyzed_before=False)
                writes.append(StateWrite(
                    row.publication_id, row.published_at, moment, decision.next_due_at, verdict=verdict,
                    analyzed_points=len(subject.observed_at), last_point_observed_at=subject.observed_at[-1],
                    norm_version_id=version, frozen=decision.frozen, lag_seconds=0, reason="backfill",
                    tail_ledger=build_ledger(subject, moment, burst=verdict.burst).payload()))
                analyzed += 1
            store.write_states(writes)
        failed += account_failed
        if account_failed:
            log.error("backfill account incomplete account_id=%s failed=%d; retry from previous completed account",
                      account, account_failed)
            raise SystemExit(1)
        log.info("backfill account %d/%d account_id=%s posts=%d seconds=%.1f", position, len(accounts), account, len(rows),
                 time.monotonic() - started)
    log.info("backfill finished analyzed=%d failed=%d", analyzed, failed)


if __name__ == "__main__":
    main()
