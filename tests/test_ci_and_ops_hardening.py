"""Regression checks for CI integration wiring, installer secret permissions, and systemd hardening."""
from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import conftest as test_conftest
from operations.install import steps

ROOT = Path(__file__).resolve().parents[1]


def test_conftest_derives_unset_admin_dsns_without_touching_dedicated_or_snapshot_vars(monkeypatch) -> None:
    vars_to_clear = (
        "MRANKED_TEST_POSTGRES_ADMIN_DSN",
        "MRANKED_TEST_PACKED_ADMIN_DSN",
        "MRANKED_ANOMALY_TEST_ADMIN_DSN",
        "MRANKED_TEST_METRICS_MONITOR_DSN",
        "MRANKED_TEST_METRICS_APPLICATION_DSN",
        "MRANKED_FINDINGS_TEST_DSN",
        "MRANKED_OVERVIEW_TEST_DSN",
        "MRANKED_TEST_TELEGRAM_BOT_DSN",
        "API_READ_DB_HOST",
    )
    for name in vars_to_clear:
        monkeypatch.delenv(name, raising=False)

    monkeypatch.setenv("MRANKED_TEST_POSTGRES_ADMIN_DSN", "postgresql://u:p@127.0.0.1:5432/mranked_pytest_it")
    test_conftest.configure_test_postgres_env()

    assert os.environ["MRANKED_TEST_PACKED_ADMIN_DSN"].endswith("/mranked_pytest_it")
    assert os.environ["MRANKED_ANOMALY_TEST_ADMIN_DSN"].endswith("/mranked_pytest_it")
    assert os.environ["MRANKED_TEST_METRICS_MONITOR_DSN"].endswith("/mranked_pytest_it")
    assert os.environ["MRANKED_TEST_METRICS_APPLICATION_DSN"].endswith("/mranked_pytest_it")
    assert "MRANKED_FINDINGS_TEST_DSN" not in os.environ
    assert "MRANKED_OVERVIEW_TEST_DSN" not in os.environ
    assert "MRANKED_TEST_TELEGRAM_BOT_DSN" not in os.environ
    assert "API_READ_DB_HOST" not in os.environ

    # Dedicated findings_it DSN is derived only when the admin DSN targets findings_it.
    monkeypatch.setenv("MRANKED_TEST_POSTGRES_ADMIN_DSN", "postgresql://u:p@127.0.0.1:5432/mranked_findings_it")
    test_conftest.configure_test_postgres_env()
    assert os.environ["MRANKED_FINDINGS_TEST_DSN"].endswith("/mranked_findings_it")


def test_ci_workflow_wires_disposable_postgres_and_redis_suites() -> None:
    ci = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    for expected in (
        "redis-server",
        "mranked_pytest_it",
        "mranked_findings_it",
        "mranked_bot_it",
        "mranked_anomaly_it",
        "overview_it",
        "MRANKED_TEST_POSTGRES_ADMIN_DSN",
        "MRANKED_TEST_POSTGRES_DSN",
        "MRANKED_TEST_STORAGE_MAINTENANCE_DSN",
        "MRANKED_FINDINGS_TEST_DSN",
        "MRANKED_OVERVIEW_TEST_DSN",
        "MRANKED_TEST_TELEGRAM_BOT_DSN",
        "MRANKED_TEST_TELEGRAM_BOT_DESTRUCTIVE=1",
        "MRANKED_TEST_REDIS_URL",
        "API_WRITE_ADMIN_DB_NAME=mranked_pytest_it",
    ):
        assert expected in ci, expected


def test_release_and_release_gates_cover_web_image_env_patterns_and_quoted_vex_args() -> None:
    release = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert "NODE_IMAGE: node:24-bookworm-slim@sha256:" in release
    assert "-name '.env.*'" in release and "! -name '*.example'" in release

    gates = (ROOT / ".github/workflows/release-gates.yml").read_text(encoding="utf-8")
    assert "for image in api collector anomaly web; do" in gates
    assert "m-ranked-web:ci" in gates
    assert "vex_ignores.py --lines" in gates
    assert '"${ignore_args[@]}"' in gates
    assert " $ignores" not in gates


def test_installer_writes_secrets_atomically_with_0400_and_hardens_transfer_ca_key(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(steps, "CREDENTIALS", tmp_path / "credentials")
    monkeypatch.setattr(steps, "PKI", tmp_path / "pki")
    monkeypatch.setattr(steps.shutil, "chown", lambda *args, **kwargs: None)

    ctx = steps.Context(profile="profile-b-server2", release=ROOT, dry_run=False)
    secret_path = tmp_path / "secrets" / "api.password"
    steps.write_secret(ctx, secret_path, "s3cr3t", owner="root")
    assert secret_path.read_text(encoding="utf-8") == "s3cr3t\n"
    assert stat.S_IMODE(secret_path.stat().st_mode) == 0o400
    assert not list(secret_path.parent.glob(".*.tmp"))

    steps.write_pgpass(ctx, "backup.pgpass", "backup", "pw")
    pgpass = tmp_path / "credentials" / "backup.pgpass"
    assert pgpass.read_text(encoding="utf-8") == "127.0.0.1:5432:mranked:backup:pw\n"
    assert stat.S_IMODE(pgpass.stat().st_mode) == 0o400

    src_cred = tmp_path / "source.key"
    src_cred.write_text("key-material\n", encoding="utf-8")
    src_cred.chmod(0o644)
    steps.place_credential(ctx, src_cred, "copied.key")
    copied = tmp_path / "credentials" / "copied.key"
    assert copied.read_text(encoding="utf-8") == "key-material\n"
    assert stat.S_IMODE(copied.stat().st_mode) == 0o400

    # Fake openssl call for issue_transfer_ca to confirm mode tightening on CA key/cert.
    def fake_run(*args: str, check: bool = True) -> subprocess.CompletedProcess:
        if args[0] == "openssl":
            key_path = Path(args[args.index("-keyout") + 1])
            crt_path = Path(args[args.index("-out") + 1])
            key_path.write_text("PRIVATE", encoding="utf-8")
            key_path.chmod(0o644)
            crt_path.write_text("CERT", encoding="utf-8")
            crt_path.chmod(0o600)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(ctx, "run", fake_run)
    steps.issue_transfer_ca(ctx)
    assert stat.S_IMODE((tmp_path / "pki" / "transfer-ca.key").stat().st_mode) == 0o400
    assert stat.S_IMODE((tmp_path / "pki" / "transfer-ca.crt").stat().st_mode) == 0o444


def test_root_oneshot_systemd_units_carry_hardening_and_resource_bounds() -> None:
    common = (
        "NoNewPrivileges=true",
        "PrivateTmp=true",
        "PrivateDevices=true",
        "ProtectSystem=strict",
        "ProtectHome=true",
        "ProtectKernelTunables=true",
        "ProtectKernelModules=true",
        "ProtectKernelLogs=true",
        "ProtectControlGroups=true",
        "ProtectClock=true",
        "ProtectHostname=true",
        "RestrictAddressFamilies=AF_UNIX",
        "SystemCallArchitectures=native",
        "AmbientCapabilities=",
        "MemoryMax=",
        "TasksMax=",
    )
    for unit_name in (
        "m-ranked-target-collector-watchdog.service",
        "m-ranked-target-dump-backup.service",
        "m-ranked-target-reindex.service",
    ):
        text = (ROOT / "operations" / "systemd" / unit_name).read_text(encoding="utf-8")
        for directive in common:
            assert directive in text, (unit_name, directive)

    backup_unit = (ROOT / "operations/systemd/m-ranked-target-dump-backup.service").read_text(encoding="utf-8")
    assert "ReadWritePaths=/var/backups/m-ranked" in backup_unit
    assert "CapabilityBoundingSet=CAP_DAC_OVERRIDE CAP_FOWNER" in backup_unit


def test_reindex_sql_cleans_invalid_ccnew_and_timer_avoids_norms_window() -> None:
    for sql_name in ("reindex-churn.sql", "reindex-collector-churn.sql"):
        sql = (ROOT / "operations" / "sql" / sql_name).read_text(encoding="utf-8")
        assert sql.count("DROP INDEX CONCURRENTLY IF EXISTS") == 2, sql_name
        assert "NOT i.indisvalid" in sql, sql_name
        assert "_ccnew[0-9]*$" in sql, sql_name
        assert "invalid index left:" in sql, sql_name

    timer = (ROOT / "operations/systemd/m-ranked-target-reindex.timer").read_text(encoding="utf-8")
    assert "OnCalendar=Sun *-*-* 06:30:00 Europe/Moscow" in timer
