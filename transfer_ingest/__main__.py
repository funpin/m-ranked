"""Run the transfer ingest listener."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import signal
import time
from typing import Any

from collector_target.catalog_sync import CatalogSnapshotSource
from collector_target.normalize import sanitize_error_code
from collector_target.evidence import ImmutableEvidenceStore
from collector_target.repository import PostgresCollectorRepository
from collector_target.poll_receipts import PollReceiptPolicy
from collector_target.runtime_policy import validate_collection_policy
from collector_target.transfer import PostgresDataAdapter
from operations.storage.hub import hub_from_environment

from .config import IngestSettings
from .handler import IngestHandler
from .metrics import IngestMetrics
from .server import IngestServer, build_ssl_context


logger = logging.getLogger("transfer_ingest")


def _purge_evidence(repository: Any, settings: IngestSettings) -> int:
    """Убрать просроченные и осиротевшие объекты сырых доказательств."""
    store = ImmutableEvidenceStore(
        Path(os.environ.get(
            "COLLECTOR_RAW_EVIDENCE_DIR", "data/target-raw-evidence",
        )),
    )
    with repository._connection() as connection:
        return store.purge_expired(
            connection,
            now=datetime.now(timezone.utc),
            max_objects=settings.evidence_purge_limit,
        )


def _sync_runtime_policy(
    repository: Any,
    *,
    base_track_window: timedelta | None,
    base_snapshot_heartbeat: timedelta,
    last_version: int | None = None,
) -> int | None:
    """Прочитать политику сбора из ops_and_admin.runtime_policy и применить к репозиторию.

    Настройки из панели /manage (trackPostDays, snapshotHeartbeatHours,
    heartbeatMaxAgeDays) должны действовать одинаково и на сборщиках Сервера 1,
    и при применении пачек на Сервере 2; иначе снимки старше базового окна
    молча отбрасываются приёмником.
    """
    with repository._connection() as connection:
        row = connection.execute(
            "SELECT value, version FROM ops_and_admin.runtime_policy WHERE name = 'collection'"
        ).fetchone()
    if row is None:
        repository.track_window = base_track_window
        repository.snapshot_heartbeat = base_snapshot_heartbeat
        repository.heartbeat_max_age = None
        return None
    raw_value = row["value"] if isinstance(row, dict) else row[0]
    version = row["version"] if isinstance(row, dict) else row[1]
    if version is not None and version == last_version:
        return int(version)
    if isinstance(raw_value, str):
        raw_value = json.loads(raw_value)
    policy = validate_collection_policy(raw_value or {})
    track_days = policy.get("trackPostDays")
    heartbeat_hours = policy.get("snapshotHeartbeatHours")
    max_age_days = policy.get("heartbeatMaxAgeDays")
    repository.track_window = (
        timedelta(days=track_days) if track_days is not None else base_track_window
    )
    repository.snapshot_heartbeat = (
        timedelta(hours=heartbeat_hours) if heartbeat_hours is not None else base_snapshot_heartbeat
    )
    repository.heartbeat_max_age = (
        timedelta(days=max_age_days) if max_age_days is not None else None
    )
    logger.info(
        "transfer ingest runtime policy applied version=%s track_days=%s heartbeat_hours=%s heartbeat_max_age_days=%s",
        version,
        track_days if track_days is not None else "-",
        heartbeat_hours if heartbeat_hours is not None else "-",
        max_age_days if max_age_days is not None else "-",
    )
    return int(version) if version is not None else None


async def _refresh_runtime_policy(
    repository: Any,
    settings: IngestSettings,
    stop: asyncio.Event,
    *,
    base_track_window: timedelta | None,
    base_snapshot_heartbeat: timedelta,
    initial_version: int | None = None,
) -> None:
    version = initial_version
    while not stop.is_set():
        try:
            await asyncio.sleep(settings.policy_refresh_seconds)
        except asyncio.CancelledError:
            return
        if stop.is_set():
            return
        try:
            version = await asyncio.to_thread(
                _sync_runtime_policy,
                repository,
                base_track_window=base_track_window,
                base_snapshot_heartbeat=base_snapshot_heartbeat,
                last_version=version,
            )
        except Exception as error:  # noqa: BLE001 — сбой чтения политики не роняет приём
            logger.warning("runtime policy refresh failed class=%s", type(error).__name__)


async def _release_payloads(
    adapter: PostgresDataAdapter, settings: IngestSettings, stop: asyncio.Event,
) -> None:
    """Периодически освобождать тела применённых конвертов, квитанции и склад доказательств.

    Приёмник хранил тела бессрочно, и таблица росла со скоростью поступления
    данных. Строка остаётся — по ней узнаётся повторная доставка, — уходит
    только полезная нагрузка, которая после применения уже не нужна. Ноль в
    ``payload_retention_hours`` отключает только освобождение тел, но не
    останавливает свёртку старых квитанций и уборку файлового склада.

    Работа идёт в отдельном потоке: запросы к базе синхронные, и в цикле
    событий они задержали бы приём конвертов.
    """
    if settings.payload_retention_hours <= 0:
        logger.info("inbox payload release disabled")
    last_evidence_purge: float | None = None
    while not stop.is_set():
        try:
            await asyncio.sleep(settings.payload_release_interval_seconds)
        except asyncio.CancelledError:
            return
        if stop.is_set():
            return
        if settings.payload_retention_hours > 0:
            horizon = datetime.now(timezone.utc) - timedelta(
                hours=settings.payload_retention_hours,
            )
            try:
                released = await asyncio.to_thread(
                    adapter.release_applied_payloads,
                    before=horizon, limit=settings.payload_release_limit,
                )
            except Exception as error:  # noqa: BLE001 — уборка не роняет приём
                logger.warning(
                    "inbox payload release failed class=%s", type(error).__name__,
                )
                released = 0
            if released:
                logger.info("inbox payloads released count=%s", released)

        # Квитанции старше окна — со свёрткой счётчиков (0060).
        try:
            pruned = await asyncio.to_thread(
                adapter.prune_receipts,
                before=datetime.now(timezone.utc) - timedelta(days=settings.receipt_retention_days),
                limit=settings.receipt_prune_limit,
            )
        except Exception as error:  # noqa: BLE001 — уборка не роняет приём
            logger.warning("inbox receipt prune failed class=%s", type(error).__name__)
            pruned = 0
        if pruned:
            logger.info("inbox receipts pruned count=%s", pruned)

        # Файловый склад сырых доказательств своей уборки не имел: функция
        # удаления написана, но её никто не вызывал, и каталог рос до трёхсот
        # тысяч файлов. Убираем объекты с истёкшим сроком и сирот, у которых
        # строки в базе уже нет. Шаг здесь свой и редкий: проход стоит запроса
        # на каждый объект, а удалять обычно нечего.
        now = time.monotonic()
        if (
            last_evidence_purge is not None
            and now - last_evidence_purge < settings.evidence_purge_interval_seconds
        ):
            continue
        last_evidence_purge = now
        try:
            removed = await asyncio.to_thread(
                _purge_evidence, adapter.repository, settings,
            )
        except Exception as error:  # noqa: BLE001 — уборка не роняет приём
            logger.warning(
                "evidence purge failed class=%s", type(error).__name__,
            )
            continue
        if removed:
            logger.info("evidence objects purged count=%s", removed)


async def _run() -> int:
    repository: PostgresCollectorRepository | None = None
    try:
        settings = IngestSettings.load()
        repository = PostgresCollectorRepository(
            settings.database_url,
            poll_receipt_policy=PollReceiptPolicy(
                account_ids=frozenset(settings.publication_poll_receipt_account_ids),
            ),
        )
        repository.assert_schema_contract()
        base_track_window = repository.track_window
        base_snapshot_heartbeat = repository.snapshot_heartbeat
        initial_policy_version: int | None = None
        try:
            initial_policy_version = _sync_runtime_policy(
                repository,
                base_track_window=base_track_window,
                base_snapshot_heartbeat=base_snapshot_heartbeat,
            )
        except Exception as error:  # noqa: BLE001 — базовые значения остаются при сбое чтения политики
            logger.warning("runtime policy startup sync failed class=%s", type(error).__name__)
        adapter = PostgresDataAdapter(repository)
        server = IngestServer(
            IngestHandler(
                adapter,
                metrics=IngestMetrics(
                    Path(os.environ["TRANSFER_INGEST_METRICS_FILE"])
                    if os.getenv("TRANSFER_INGEST_METRICS_FILE") else None
                ),
            ),
            path=settings.path,
            allowed_producers=settings.allowed_producers,
            # Узловые точки агентов хранилища (ADR-016); выключаются явно.
            node_hub=(
                hub_from_environment(settings.database_url)
                if os.getenv("TRANSFER_INGEST_NODE_HUB", "on").strip().lower() != "off" else None
            ),
            # Снимок справочника для сборщиков Сервера 1 (0082); выключается явно.
            catalog=(
                CatalogSnapshotSource(repository._connection)
                if os.getenv("TRANSFER_INGEST_CATALOG_SYNC", "on").strip().lower() != "off" else None
            ),
        )
        context = build_ssl_context(
            settings.certificate, settings.private_key, settings.ca_bundle,
        )
        listener = await server.start(settings.host, settings.port, context)
        logger.info(
            "transfer ingest started host=%s port=%s path=%s producers=%s",
            settings.host, settings.port, settings.path,
            len(settings.allowed_producers),
        )
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for signum in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(signum, stop.set)
            except (NotImplementedError, RuntimeError):  # pragma: no cover
                pass
        release = asyncio.create_task(_release_payloads(adapter, settings, stop))
        policy_sync = asyncio.create_task(_refresh_runtime_policy(
            repository,
            settings,
            stop,
            base_track_window=base_track_window,
            base_snapshot_heartbeat=base_snapshot_heartbeat,
            initial_version=initial_policy_version,
        ))
        async with listener:
            await stop.wait()
        release.cancel()
        policy_sync.cancel()
        await asyncio.gather(release, policy_sync, return_exceptions=True)
        listener.close()
        await listener.wait_closed()
        return 0
    except Exception as error:
        logger.error("transfer ingest failed code=%s", sanitize_error_code(error))
        return 1
    finally:
        if repository is not None:
            repository.close()


def main() -> int:
    logging.basicConfig(
        level=getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    return asyncio.run(_run())


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
