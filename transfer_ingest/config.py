"""Ingest settings; secrets stay in files referenced by path, never inline."""
from __future__ import annotations

from dataclasses import dataclass
import os
from uuid import UUID

from collector_target.poll_receipts import parse_account_ids


def _int(name: str, default: int) -> int:
    value = int(os.getenv(name, default))
    if value <= 0:
        raise ValueError(f"{name} must be positive")
    return value


def _nonneg_int(name: str, default: int) -> int:
    value = int(os.getenv(name, default))
    if value < 0:
        raise ValueError(f"{name} must be non-negative")
    return value


@dataclass(frozen=True, slots=True)
class IngestSettings:
    host: str
    port: int
    certificate: str
    private_key: str
    ca_bundle: str
    database_url: str
    path: str = "/transfer/v1/batches"
    allowed_producers: tuple[str, ...] = ()
    publication_poll_receipt_account_ids: tuple[UUID, ...] = ()
    # Тело применённого конверта держится столько, сколько может
    # понадобиться, чтобы разобрать применение вручную. Дальше оно только
    # занимает место: данные уже в рабочих таблицах. Ноль отключает
    # освобождение, и таблица растёт со скоростью поступления данных.
    payload_retention_hours: int = 24
    payload_release_interval_seconds: int = 300
    payload_release_limit: int = 2000
    # Квитанция применённого конверта нужна, пока может прийти повтор:
    # Сервер 1 подтверждённое удаляет через сутки и больше не шлёт.
    # Неделя — с большим запасом (0060).
    receipt_retention_days: int = 7
    receipt_prune_limit: int = 5000
    # Уборка файлового склада идёт своим, много более редким шагом:
    # каждый объект требует блокировки и запроса к базе, а удалять
    # обычно нечего — у доказательств недельный срок. В одном шаге с
    # освобождением тел она задерживала бы его на минуты.
    evidence_purge_interval_seconds: int = 3600
    evidence_purge_limit: int = 5000
    # Период перечитывания ops_and_admin.runtime_policy ('collection'), чтобы
    # настройки из панели /manage (trackPostDays, heartbeat) действовали и на
    # Сервере 2 без перезапуска приёмника.
    policy_refresh_seconds: int = 30

    @classmethod
    def load(cls) -> "IngestSettings":
        missing = [
            name for name in (
                "TRANSFER_INGEST_CERTIFICATE",
                "TRANSFER_INGEST_PRIVATE_KEY",
                "TRANSFER_INGEST_CA_BUNDLE",
            ) if not os.getenv(name, "").strip()
        ]
        if missing:
            raise ValueError(f"{', '.join(missing)} must be configured")
        dsn = (
            os.getenv("TRANSFER_INGEST_DATABASE_URL", "").strip()
            or os.getenv("COLLECTOR_DATABASE_URL", "").strip()
        )
        if not dsn:
            raise ValueError("TRANSFER_INGEST_DATABASE_URL must be configured")
        producers = tuple(
            item.strip()
            for item in os.getenv("TRANSFER_INGEST_ALLOWED_PRODUCERS", "").split(",")
            if item.strip()
        )
        return cls(
            host=os.getenv("TRANSFER_INGEST_HOST", "0.0.0.0").strip() or "0.0.0.0",
            port=_int("TRANSFER_INGEST_PORT", 8443),
            certificate=os.environ["TRANSFER_INGEST_CERTIFICATE"].strip(),
            private_key=os.environ["TRANSFER_INGEST_PRIVATE_KEY"].strip(),
            ca_bundle=os.environ["TRANSFER_INGEST_CA_BUNDLE"].strip(),
            database_url=dsn,
            path=os.getenv("TRANSFER_INGEST_PATH", "/transfer/v1/batches").strip(),
            allowed_producers=producers,
            publication_poll_receipt_account_ids=parse_account_ids(
                os.getenv("PUBLICATION_POLL_RECEIPT_ACCOUNT_IDS", ""),
                name="PUBLICATION_POLL_RECEIPT_ACCOUNT_IDS",
            ),
            payload_retention_hours=_nonneg_int(
                "TRANSFER_INGEST_PAYLOAD_RETENTION_HOURS", 24,
            ),
            payload_release_interval_seconds=_int(
                "TRANSFER_INGEST_PAYLOAD_RELEASE_INTERVAL_SECONDS", 300,
            ),
            payload_release_limit=_int(
                "TRANSFER_INGEST_PAYLOAD_RELEASE_LIMIT", 2000,
            ),
            receipt_retention_days=_int(
                "TRANSFER_INGEST_RECEIPT_RETENTION_DAYS", 7,
            ),
            receipt_prune_limit=_int(
                "TRANSFER_INGEST_RECEIPT_PRUNE_LIMIT", 5000,
            ),
            evidence_purge_interval_seconds=_int(
                "TRANSFER_INGEST_EVIDENCE_PURGE_INTERVAL_SECONDS", 3600,
            ),
            evidence_purge_limit=_int(
                "TRANSFER_INGEST_EVIDENCE_PURGE_LIMIT", 5000,
            ),
            policy_refresh_seconds=_int(
                "TRANSFER_INGEST_POLICY_REFRESH_SECONDS", 30,
            ),
        )
