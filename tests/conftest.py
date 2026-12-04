"""Общая оснастка тестов.

Тесты API требуют живой базы. Если подключение не задано, они пропускаются:
обычный прогон pytest не должен требовать поднятого Postgres.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[1] / ".env.test", override=False)

DERIVED_ADMIN_DSN_VARS = (
    "MRANKED_TEST_PACKED_ADMIN_DSN",
    "MRANKED_ANOMALY_TEST_ADMIN_DSN",
    "MRANKED_TEST_METRICS_MONITOR_DSN",
    "MRANKED_TEST_METRICS_APPLICATION_DSN",
)


def configure_test_postgres_env() -> None:
    """Derive unset module-specific admin DSNs from MRANKED_TEST_POSTGRES_ADMIN_DSN.

    Suites requiring dedicated databases (``overview_it`` without migrations,
    ``findings_it`` by dbname, or an empty ``catalog.institution`` for bot store
    truncation) or populated production snapshots (``API_READ_DB_*``) are never
    auto-populated from a generic database DSN.
    """
    admin_dsn = os.environ.get("MRANKED_TEST_POSTGRES_ADMIN_DSN", "").strip()
    if not admin_dsn:
        return
    for name in DERIVED_ADMIN_DSN_VARS:
        if not os.environ.get(name):
            os.environ[name] = admin_dsn
    if "findings_it" in admin_dsn and not os.environ.get("MRANKED_FINDINGS_TEST_DSN"):
        os.environ["MRANKED_FINDINGS_TEST_DSN"] = admin_dsn


configure_test_postgres_env()

API_DATABASE_VARS = ("API_READ_DB_HOST", "API_READ_DB_USER", "API_READ_DB_PASSWORD", "API_READ_DB_NAME")


def api_database_configured() -> bool:
    return all(os.environ.get(name) for name in API_DATABASE_VARS)


requires_api_database = pytest.mark.skipif(
    not api_database_configured(),
    reason="не задано подключение к базе (API_READ_DB_*)",
)

ADMIN_DATABASE_VARS = ("API_WRITE_ADMIN_DB_HOST", "API_WRITE_ADMIN_DB_USER",
                       "API_WRITE_ADMIN_DB_PASSWORD", "API_WRITE_ADMIN_DB_NAME")


def admin_database_configured() -> bool:
    return all(os.environ.get(name) for name in ADMIN_DATABASE_VARS)


# Сессиям и учёту кодов нужна только применённая схема, без наполнения данными.
requires_admin_database = pytest.mark.skipif(
    not admin_database_configured(),
    reason="не задано подключение к административной базе (API_WRITE_ADMIN_DB_*)",
)
