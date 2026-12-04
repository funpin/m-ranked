"""Static SQL contract checks for DB security & integrity migrations (0096–0098)."""
from __future__ import annotations

from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_0096_hardens_security_definer_functions_and_collector_grants() -> None:
    sql = _read("db/migrations/0096_harden_ingest_and_catalog_security.sql")
    # AUD-001: session_user check replaces tautological current_user inside SECURITY DEFINER trigger.
    assert "session_user =" in sql
    assert "pg_has_role(session_user, 'maintenance', 'member')" in sql
    assert "AND current_user=" not in sql
    # AUD-028: late_rows set whenever NEW.observed_at <= history_packed_through.
    assert "NEW.observed_at <= history_packed_through" in sql
    assert "SET late_rows = true" in sql
    # AUD-002: Server 1 seed marker, >= 720h floor, UTC timezone, lock before releasable check.
    assert sql.count("ops_and_admin.collector_working_set_seed WHERE completed_at IS NOT NULL") >= 3
    assert "p_track_hours < 720" in sql
    assert 'SET "TimeZone" TO \'UTC\'' in sql
    lock_pos = sql.index("IN ACCESS EXCLUSIVE MODE;")
    releasable_pos = sql.index("IF NOT ops_and_admin.collector_working_set_month_releasable", lock_pos)
    assert releasable_pos > lock_pos
    # AUD-003: apply_catalog_sync gated on collector_working_set_seed.
    assert "apply_catalog_sync is allowed on a seeded collector host only" in sql
    # AUD-027: collector_ingest column-scoped UPDATE & no DELETE on server_node_sample.
    assert "REVOKE UPDATE ON TABLE ops_and_admin.server_node FROM collector_ingest;" in sql
    assert "GRANT UPDATE (last_seen_at, agent_version, report) ON TABLE ops_and_admin.server_node TO collector_ingest;" in sql
    assert "REVOKE DELETE ON TABLE ops_and_admin.server_node_sample FROM collector_ingest;" in sql
    assert "REVOKE UPDATE ON TABLE ops_and_admin.storage_replica FROM collector_ingest;" in sql


def test_0097_and_0098_harden_latest_retention_grants_and_jit() -> None:
    sql_97 = _read("db/migrations/0097_harden_latest_retention_and_grants.sql")
    # AUD-030: per-metric quality masking and guarded source_snapshot_refs update.
    assert "coalesce(NEW.views_quality, NEW.quality) NOT IN ('invalid', 'suspected_reset')" in sql_97
    assert "CASE WHEN EXCLUDED.observed_at >= current.observed_at" in sql_97
    # AUD-031: previous_*_samples columns added expand-only.
    for col in ("previous_views_samples", "previous_reactions_samples",
                "previous_comments_samples", "previous_shares_samples"):
        assert col in sql_97
    # AUD-034: collection_account_result no longer skipped from FK guard.
    assert "c.conrelid<>'ingest.collection_account_result'::regclass" not in sql_97
    assert "c.conrelid <> 'ingest.collection_account_result'::regclass" not in sql_97
    assert "publication_latest_revision_idx" in sql_97
    # AUD-050: discounted_views >= 0 check and PUBLIC revoke on packed functions.
    assert "CHECK (discounted_views IS NULL OR discounted_views >= 0)" in sql_97
    assert "ingest.unpack_history(ingest.publication_metric_history, integer, integer)" in sql_97
    assert "FROM PUBLIC;" in sql_97

    sql_98 = _read("db/migrations/0098_role_jit_and_owner_grants.sql")
    assert "-- deploy: manual" in sql_98
    assert "GRANT EXECUTE ON FUNCTION ingest.capture_collector_working_state() TO migration_owner;" in sql_98
    assert "REVOKE ALL ON FUNCTION analytics.latest_dataset_revision() FROM PUBLIC;" in sql_98
    assert "ALTER FUNCTION ingest.reject_observation_mutation()" in sql_98
    assert "ALTER ROLE api_write_admin SET jit = off;" in sql_98
    assert "ALTER ROLE analytics_worker SET jit = off;" in sql_98


def test_sql_tools_pending_0039_and_deltas_are_consistent() -> None:
    overview = _read("db/tools/refresh-overview-card-metrics.sql")
    assert "snapshot.views_quality IN ('invalid', 'suspected_reset')" in overview
    assert "(arrays.codes[chosen.i] >> 3) & 7 IN (5, 6)" in overview
    assert "date_trunc('month', publication.published_at AT TIME ZONE 'UTC')::date" in overview
    assert "previous_views_samples" in overview

    checkpoints = _read("db/tools/refresh-publication-checkpoints.sql")
    checkpoints_code = "\n".join(
        line for line in checkpoints.splitlines() if not line.lstrip().startswith("--")
    )
    assert "ingest.packed_points_between(" in checkpoints_code
    assert "ARRAY[pending.id]" not in checkpoints_code

    pending_39 = _read("db/migrations/pending/0039_remove_anomaly_analysis_v1.sql")
    assert "CREATE OR REPLACE FUNCTION ops_and_admin.purge_old_dataset_revisions" in pending_39
    purge_body = pending_39.split("CREATE OR REPLACE FUNCTION ops_and_admin.purge_old_dataset_revisions", 1)[1]
    for dropped in ("analytics.anomaly_event", "analytics.anomaly_source_revision",
                    "analytics.publication_analysis_attempt", "analytics.publication_analysis_state"):
        assert dropped not in purge_body

    for rel in ("operations/sql/delta-r4-to-live-read-A.sql", "operations/sql/delta-rollback-A.sql"):
        assert re.search(r"AS \$function\$;", _read(rel)) is None
