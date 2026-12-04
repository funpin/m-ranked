"""Публичный анализ аномалий v2 и две append-only команды прежней модели."""
from __future__ import annotations


RESOLVE = """
SELECT publication.id
  FROM ingest.visible_publication publication
  JOIN catalog.visible_platform_account account ON account.id=publication.primary_account_id
 WHERE publication.id=%(entity_uuid)s::uuid
UNION ALL
SELECT publication.id
  FROM catalog.legacy_entity_alias alias
  JOIN ingest.visible_publication publication ON publication.id=alias.target_uuid
  JOIN catalog.visible_platform_account account ON account.id=publication.primary_account_id
 WHERE %(entity_uuid)s::uuid IS NULL AND alias.entity_type=%(legacy_type)s
   AND alias.legacy_id=%(legacy_id)s
LIMIT 1
"""

# Вывод анализа v2 — одна строка на пост по первичному ключу. Остальные
# маршруты таблиц анализа не читают.
STATE = """
SELECT coalesce(recheck.effective_level, state.level) AS level,
       state.level AS original_level, recheck.reason AS recheck_reason,
       recheck.method_version AS recheck_method_version,
       recheck.evidence AS recheck_evidence,
       state.signals, state.quality, state.analyzed_at, state.lag_seconds,
       state.norm_version_id, state.detector_versions, state.review_status,
       state.promotion_kind, state.promotion_meta
  FROM analytics.post_anomaly_state state
  LEFT JOIN analytics.post_anomaly_context_recheck recheck
    ON recheck.publication_id=state.publication_id
   AND recheck.source_analyzed_at=state.analyzed_at
   AND recheck.source_level=state.level
   AND state.review_status='unreviewed'
 WHERE state.publication_id=%(publication)s
"""

# Уровни постов аккаунта для колонки в таблице публикаций: по индексу
# (аккаунт, дата публикации) и первичному ключу состояния, без признаков.
# Пометка продвижения — постовой контекст или находка «продвижение» этого же
# аккаунта: одна строка по первичному ключу находки (аккаунт, вид).
ACCOUNT_LEVELS = """
WITH promoted AS MATERIALIZED (
    SELECT DISTINCT member AS publication_id
      FROM analytics.account_anomaly_finding finding
     CROSS JOIN LATERAL unnest(finding.members) member
     WHERE finding.account_id=%(account)s::uuid AND finding.kind='promotion'
)
SELECT publication.id AS publication_id,
       coalesce(recheck.effective_level, state.level) AS level,
       coalesce(state.quality->'codes' ? 'no_precise_metrics', false) AS insufficient_data,
       (state.promotion_kind IS NOT NULL OR publication.id IN (SELECT publication_id FROM promoted)) AS promotion
  FROM ingest.visible_publication publication
  JOIN catalog.visible_platform_account account ON account.id=publication.primary_account_id
  JOIN analytics.post_anomaly_state state ON state.publication_id=publication.id
  LEFT JOIN analytics.post_anomaly_context_recheck recheck
    ON recheck.publication_id=state.publication_id
   AND recheck.source_analyzed_at=state.analyzed_at
   AND recheck.source_level=state.level
   AND state.review_status='unreviewed'
 WHERE publication.primary_account_id=%(account)s::uuid AND state.analyzed_at IS NOT NULL
   AND (%(before)s::timestamptz IS NULL OR publication.published_at<=%(before)s::timestamptz)
 ORDER BY publication.published_at DESC, publication.id DESC
 LIMIT %(limit)s
"""

# Профиль позднего отклика аккаунта: последняя строка и короткая история
# по первичному ключу (аккаунт, сутки).
TAIL_PROFILE = """
SELECT profile.computed_for, profile.platform, profile.status, profile.abstain_reason,
       profile.metrics, profile.method_version, profile.computed_at
  FROM analytics.account_tail_profile profile
  JOIN catalog.visible_platform_account account ON account.id=profile.account_id
 WHERE profile.account_id=%(account)s::uuid
 ORDER BY profile.computed_for DESC
 LIMIT %(limit)s
"""

CREATE_MANUAL = """
SELECT analytics.create_manual_anomaly_signal(
  %(publication)s,%(metric)s,%(severity)s,%(explanation)s,%(start_at)s,%(end_at)s,
  %(evidence)s::jsonb,%(actor)s,%(correlation)s,%(idempotency)s,%(digest)s) AS result
"""

APPEND_REVIEW = """
SELECT analytics.append_anomaly_review(
  %(finding)s,%(decision)s,%(comment)s,%(actor)s,%(correlation)s,%(idempotency)s,%(digest)s) AS result
"""


# Аккаунтные находки, в которые входит пост: GIN-индекс по members (0073).
POST_FINDINGS = """
SELECT finding.account_id, finding.kind, finding.platform, finding.status, finding.window_start,
       finding.window_end, finding.metrics, finding.method_version, finding.computed_at,
       account.current_username AS account_username
  FROM analytics.account_anomaly_finding finding
  JOIN catalog.visible_platform_account account ON account.id=finding.account_id
  JOIN ingest.visible_publication publication ON publication.id=%(publication)s::uuid
 WHERE finding.members @> ARRAY[%(publication)s::uuid]
 ORDER BY finding.status DESC, finding.kind
"""

# Находки аккаунта по первичному ключу (аккаунт, вид).
ACCOUNT_FINDINGS = """
SELECT finding.account_id, finding.kind, finding.platform, finding.status, finding.window_start,
       finding.window_end, finding.metrics, finding.method_version, finding.computed_at,
       NULL::text AS account_username
  FROM analytics.account_anomaly_finding finding
  JOIN catalog.visible_platform_account account ON account.id=finding.account_id
 WHERE finding.account_id=%(account)s::uuid
 ORDER BY finding.status DESC, finding.kind
"""
