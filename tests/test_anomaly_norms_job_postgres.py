"""Ночной пересчёт норм на одноразовой базе стенда; без стенда пропускается."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import os
from uuid import uuid4

import pytest

from anomaly_analysis.norms_job import NormJob
from anomaly_analysis.v2.norms import ERV, NormStatus
from anomaly_analysis.v2.series import CollectionCadence
from anomaly_analysis.v2.store import PostgresAnomalyStore

psycopg = pytest.importorskip("psycopg")


@pytest.fixture(scope="module")
def databases():
    values = {"admin": os.environ.get("MRANKED_ANOMALY_TEST_ADMIN_DSN", ""),
              "worker": os.environ.get("MRANKED_ANOMALY_TEST_WORKER_DSN", "")}
    if not all(values.values()):
        pytest.skip("disposable anomaly PostgreSQL role DSNs are required")
    if "anomaly_it" not in values["admin"] or not any(host in values["admin"] for host in ("127.0.0.1", "localhost")):
        raise AssertionError("anomaly integration test requires the dedicated disposable local anomaly_it database")
    # The live ingestion contract creates a revision before its first snapshot.
    # A fresh database has no prior batch whose revision a fixture can inherit.
    with psycopg.connect(values["admin"], autocommit=True) as connection:
        connection.execute("INSERT INTO analytics.dataset_revision(cause,correlation_id) "
                           "VALUES ('ingestion',gen_random_uuid())")
    yield values


def _organic_account(admin_dsn, posts: int):
    institution, account, run = uuid4(), uuid4(), uuid4()
    with psycopg.connect(admin_dsn, autocommit=True) as connection:
        connection.execute("INSERT INTO catalog.institution(id,canonical_name) VALUES (%s,'Norms fixture')",
                           (institution,))
        connection.execute("""
            INSERT INTO catalog.platform_account(id,institution_id,platform,canonical_external_id,access_mode)
            VALUES (%s,%s,'max',%s,'public_web')""", (account, institution, f"norms-{account}"))
        connection.execute("""
            INSERT INTO ingest.collection_run(id,platform,partition_key,collector_version,started_at,status,correlation_id)
            VALUES (%s,'max','norms','integration',now()-interval '20 days','succeeded',gen_random_uuid())""", (run,))
        for index in range(posts):
            publication = uuid4()
            published = datetime.now(timezone.utc) - timedelta(days=3 + index)
            month = published.date().replace(day=1)
            connection.execute("SELECT ops_and_admin.ensure_publication_metric_partition(%s)", (month,))
            connection.execute("""
                INSERT INTO ingest.publication(id,primary_account_id,published_at,discovered_at,publication_type,history_completeness)
                VALUES (%s,%s,%s,%s,'post','complete')""", (publication, account, published, published))
            for step in range(120):
                age = timedelta(minutes=15 * (step + 1))
                views = int(2000 * (1 - (1 + age.total_seconds() / 4000) ** -0.4))
                connection.execute("""
                    INSERT INTO ingest.publication_metric_snapshot(
                      published_month,publication_id,collection_run_id,observed_at,age_seconds,sampling_bucket,
                      views_count,reactions_count,comments_count,shares_count,quality,source_fingerprint,collected_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,0,NULL,'exact',%s,%s)""",
                    (month, publication, run, published + age, int(age.total_seconds()), step, views,
                     views // 60, uuid4().hex, published + age))
    return account


def test_job_writes_a_version_that_the_worker_can_read(databases):
    account = _organic_account(databases["admin"], 22)
    store = PostgresAnomalyStore(databases["worker"])
    version, status = NormJob(store, CollectionCadence(), []).run()
    assert status in {NormStatus.ACCEPTED, NormStatus.DRIFT_REVIEW}
    norms = store.read_norms(version, "max")
    assert norms is not None and norms.for_account(account).posts == 22
    account_norm = norms.for_account(account)
    assert account_norm.cells[(ERV, 0)].confidence == pytest.approx(22 / 50)
    assert account_norm.confidence_for(ERV, 0) == pytest.approx(22 / 50)
    if status is NormStatus.ACCEPTED:
        assert store.latest_accepted_norm_version() == version


def test_norm_job_isolates_persistent_mechanical_account_and_respects_organized_response(databases):
    acc_clean = _organic_account(databases["admin"], 22)
    acc_bot = _organic_account(databases["admin"], 22)
    acc_org_only = _organic_account(databases["admin"], 22)
    acc_org_bot = _organic_account(databases["admin"], 22)
    accounts = [acc_clean, acc_bot, acc_org_only, acc_org_bot]
    store = PostgresAnomalyStore(databases["worker"])

    baseline_version, baseline_status = NormJob(store, CollectionCadence(), []).run()
    assert baseline_status in {NormStatus.ACCEPTED, NormStatus.DRIFT_REVIEW}
    baseline_norms = store.read_norms(baseline_version, "max")
    assert baseline_norms is not None
    for account_id in accounts:
        assert account_id in baseline_norms.accounts
    baseline_posts = baseline_norms.platform.posts

    w_start, w_end = date(2026, 11, 1), date(2026, 12, 1)
    rows = [
        (acc_bot, "regular_reactions", 2),
        (acc_org_only, "organized_response", 1),
        (acc_org_only, "synchronous_waves", 2),
        (acc_org_only, "early_response", 2),
        (acc_org_only, "engagement_shift", 2),
        (acc_org_bot, "organized_response", 1),
        (acc_org_bot, "synchronous_waves", 2),
        (acc_org_bot, "night_reactions", 2),
    ]
    with psycopg.connect(databases["admin"], autocommit=True) as connection:
        for account_id, kind, status in rows:
            connection.execute(
                """INSERT INTO analytics.account_anomaly_finding(
                       account_id, kind, platform, status, window_start, window_end, metrics, members, method_version)
                   VALUES (%s, %s, 'max', %s, %s, %s, '{}'::jsonb, '{}'::uuid[], 'v8')""",
                (account_id, kind, status, w_start, w_end),
            )
    try:
        version, status = NormJob(store, CollectionCadence(), []).run()
        assert status in {NormStatus.ACCEPTED, NormStatus.DRIFT_REVIEW}
        norms = store.read_norms(version, "max")
        assert norms is not None
        assert acc_clean in norms.accounts
        assert acc_org_only in norms.accounts
        assert acc_bot not in norms.accounts
        assert acc_org_bot not in norms.accounts
        assert norms.for_account(acc_bot) == norms.platform
        assert norms.for_account(acc_org_bot) == norms.platform
        assert norms.platform.posts == baseline_posts - 44
    finally:
        with psycopg.connect(databases["admin"], autocommit=True) as connection:
            connection.execute("DELETE FROM analytics.account_anomaly_finding WHERE account_id = ANY(%s)", (accounts,))


def test_newer_incompatible_norm_cannot_replace_exact_quality_version(databases):
    from anomaly_analysis.v2.norms import NORM_MODEL_VERSION
    store=PostgresAnomalyStore(databases["worker"])
    current=store.write_norm_version(NORM_MODEL_VERSION,NormStatus.ACCEPTED,[])
    store.write_norm_version("2.0.0",NormStatus.ACCEPTED,[])
    store.write_norm_version("2.1.0",NormStatus.ACCEPTED,[])
    store.write_norm_version("2.2.0",NormStatus.ACCEPTED,[])
    assert store.latest_accepted_norm_version()==current
