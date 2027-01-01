"""Агент основного сервера: резервные копии, размещение копий (ADR-016).

Нужна одноразовая база со схемой:

    MRANKED_TEST_STORAGE_MAINTENANCE_DSN=postgresql://maintenance:…@127.0.0.1:…/mranked
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402

from operations.storage import main_agent, store  # noqa: E402

MAINTENANCE = os.environ.get("MRANKED_TEST_STORAGE_MAINTENANCE_DSN", "")
pytestmark = pytest.mark.skipif(not MAINTENANCE, reason="disposable PostgreSQL DSN is required")


def connect(dsn: str):
    return psycopg.connect(dsn, autocommit=True, row_factory=dict_row)


def test_main_agent_registers_dumps_and_places_copies(tmp_path):
    root, dumps = tmp_path / "store", tmp_path / "dumps"
    store.ensure_layout(root)
    dumps.mkdir()
    name = f"mranked-{datetime.now(timezone.utc):%Y%m%dT%H%M%S}Z.dump"
    (dumps / name).write_bytes(b"pg_dump custom format" * 1000)
    with connect(MAINTENANCE) as connection:
        metrics = main_agent.record_heartbeat(connection, "server-2", root, [])
        assert main_agent.register_backups(connection, "server-2", root, dumps, tmp_path / "sha.json", None) == 1
        assert main_agent.register_backups(connection, "server-2", root, dumps, tmp_path / "sha.json", None) == 0
        # Без второй копии — жёсткая ссылка на тот же файл.
        assert (root / "backups" / name).stat().st_ino == (dumps / name).stat().st_ino
        plan = main_agent.apply_plan(connection, "server-2", root, metrics)
        object_id = connection.execute("SELECT id::text FROM ops_and_admin.storage_object WHERE name = %s",
                                       (name,)).fetchone()["id"]
        assert (object_id, "server-1") in plan.want
        replica = connection.execute("SELECT state FROM ops_and_admin.storage_replica WHERE object_id = %s::uuid "
                                     "AND node_id = 'server-1'", (object_id,)).fetchone()
        assert replica["state"] == "wanted"
        # Копия основного сервера пропала с диска — она снова нужна.
        (root / "backups" / name).unlink()
        assert main_agent.check_local_copies(connection, "server-2", root) >= 1
        lost = connection.execute("SELECT state, error FROM ops_and_admin.storage_replica WHERE object_id = %s::uuid "
                                  "AND node_id = 'server-2'", (object_id,)).fetchone()
        assert lost == {"state": "wanted", "error": "lost_local_copy"}
        connection.execute("UPDATE ops_and_admin.storage_replica SET state = 'failed', attempts = 1, "
                           "updated_at = now() - interval '1 hour' WHERE node_id = 'server-1'")
        main_agent.retry_failed(connection)
        assert connection.execute("SELECT state FROM ops_and_admin.storage_replica WHERE object_id = %s::uuid "
                                  "AND node_id = 'server-1'", (object_id,)).fetchone()["state"] == "wanted"


def test_restore_receipt_marks_the_backup_verified(tmp_path):
    import hashlib
    import json

    root, dumps = tmp_path / "store", tmp_path / "dumps"
    store.ensure_layout(root)
    dumps.mkdir()
    import random

    # Своё имя на каждый прогон: удалять объекты хранилища агенту не положено.
    stamp = datetime(2025, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=random.randrange(30_000_000))
    name = f"mranked-{stamp:%Y%m%dT%H%M%S}Z.dump"
    body = b"verified dump" * 100 + name.encode()
    (dumps / name).write_bytes(body)
    with connect(MAINTENANCE) as connection:
        main_agent.register_backups(connection, "server-2", root, dumps, tmp_path / "sha.json", None)
        mark = "SELECT restore_verified_at IS NOT NULL AS verified FROM ops_and_admin.storage_object WHERE name = %s"
        assert connection.execute(mark, (name,)).fetchone()["verified"] is False
        # Квитанция с чужим хэшем копию не отмечает.
        receipt = dumps / name.replace(".dump", ".restore-verified.json")
        receipt.write_text(json.dumps({"dump": name, "sha256": "0" * 64, "restore_exit_code": 0}))
        assert main_agent.mark_restore_verified(connection, dumps) == 0
        receipt.write_text(json.dumps({"dump": name, "sha256": hashlib.sha256(body).hexdigest(),
                                       "restore_exit_code": 0}))
        assert main_agent.mark_restore_verified(connection, dumps) == 1
        assert connection.execute(mark, (name,)).fetchone()["verified"] is True

        # Повторное восстановление из retired-состояния (как после 03.10/06.10):
        # квитанция снимает retired_at и заново регистрирует локальную копию на основном сервере.
        connection.execute("UPDATE ops_and_admin.storage_object SET retired_at = now() WHERE name = %s", (name,))
        connection.execute(
            "UPDATE ops_and_admin.storage_replica SET state = 'deleted' "
            "WHERE object_id = (SELECT id FROM ops_and_admin.storage_object WHERE name = %s) AND node_id = 'server-2'",
            (name,),
        )
        (root / "backups" / name).unlink(missing_ok=True)
        assert main_agent.mark_restore_verified(connection, dumps, node="server-2", root=root, group=None) == 1
        row = connection.execute(
            "SELECT restore_verified_at IS NOT NULL AS verified, retired_at IS NULL AS active "
            "FROM ops_and_admin.storage_object WHERE name = %s",
            (name,),
        ).fetchone()
        assert row == {"verified": True, "active": True}
        assert (root / "backups" / name).exists()
        replica = connection.execute(
            "SELECT state FROM ops_and_admin.storage_replica "
            "WHERE object_id = (SELECT id FROM ops_and_admin.storage_object WHERE name = %s) AND node_id = 'server-2'",
            (name,),
        ).fetchone()
        assert replica["state"] == "verified"
        assert main_agent.mark_restore_verified(connection, dumps, node="server-2", root=root, group=None) == 0
