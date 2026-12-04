"""Ответ анализа v2 без базы: схема OpenAPI, пост без анализа, тексты ADR-006."""
from __future__ import annotations

from datetime import timedelta
import pathlib

from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012
import yaml

from api.routes import analysis
from anomaly_analysis.v2 import levels
from anomaly_analysis.v2.store import quality_payload, sign_payload
from anomaly_reference.mature_norms import norms_for, synthetic_cases

CONTRACT = yaml.safe_load((pathlib.Path(__file__).resolve().parents[1]
                           / "contracts/openapi/m-ranked-v1.yaml").read_text(encoding="utf-8"))
FORBIDDEN = ("накрут", "мошен", "фальсиф", "нечестн", "доказанн")


def _validate(body: dict, name: str = "PublicationAnomalyAnalysis") -> None:
    registry = Registry().with_resource("urn:contract", Resource.from_contents(CONTRACT, default_specification=DRAFT202012))
    schema = {"$ref": f"urn:contract#/components/schemas/{name}"}
    errors = list(Draft202012Validator(schema, registry=registry).iter_errors(body))
    assert not errors, [f"{list(error.path)}: {error.message}" for error in errors]


def test_publication_without_analysis_is_a_pending_200_body():
    body = analysis.analysis_body("99269506-1466-5e18-a215-a3db2688d786", 12, None)
    _validate(body)
    assert body["status"] == "pending" and body["level"] is None
    assert body["levelLabel"] == "ещё не проанализирован" and body["signals"] == []


def test_stored_verdict_is_served_as_is_and_matches_the_contract():
    case = synthetic_cases()["owner_vk_497246_linear_with_leading_likes"]
    verdict = levels.assess(case.subject, case.siblings, norms=norms_for(case), subscribers=case.subscribers)
    moment = case.subject.observed_at[-1]
    row = {"level": int(verdict.level), "signals": [sign_payload(sign) for sign in verdict.signs],
           "quality": quality_payload(verdict.quality), "analyzed_at": moment, "lag_seconds": 40,
           "norm_version_id": 3, "detector_versions": dict(verdict.detector_versions),
           "review_status": "unreviewed"}
    body = analysis.analysis_body(str(case.subject.publication_id), 12, row)
    _validate(body)
    assert body["level"] == 3 and body["levelLabel"] == "признаки искусственной активности"
    assert {item["pattern"] for item in body["signals"]} >= {1, 6}
    assert body["analyzedAt"] == moment.isoformat() and body["normVersion"] == 3
    # Признак без анализа тоже укладывается в схему: пост анализировался, но ничего нет.
    empty = analysis.analysis_body("99269506-1466-5e18-a215-a3db2688d786", 12,
                                   {**row, "level": 0, "signals": [], "analyzed_at": moment - timedelta(hours=1)})
    _validate(empty)


def test_context_cap_changes_public_level_but_preserves_original_signals():
    moment = synthetic_cases()["owner_vk_497246_linear_with_leading_likes"].subject.observed_at[-1]
    signal = {"pattern": 2, "symbol": "⚡", "title": "Поздний скачок", "family": "shape",
              "metric": "views", "strength": .87, "startAt": moment.isoformat(),
              "endAt": (moment + timedelta(hours=1)).isoformat(), "scaleSeconds": 900,
              "formula": "факт выше ожидания", "render": {"kind": "expected", "startAge": 0, "endAge": 3600},
              "alternatives": [], "normConfidence": 1.0}
    row = {"level": 1, "original_level": 2, "recheck_reason": "new_post_and_shared_old_growth",
           "recheck_method_version": "late-view-context-cap-v1",
           "recheck_evidence": {"windows": [{"measuredOldPosts": 2}]},
           "signals": [signal], "quality": {"coverage": 1, "summary": "замеры полные", "codes": [],
                                      "unanalyzable": []}, "analyzed_at": moment, "lag_seconds": 0,
           "norm_version_id": 1, "detector_versions": {}, "review_status": "unreviewed"}
    body = analysis.analysis_body("99269506-1466-5e18-a215-a3db2688d786", 12, row)
    _validate(body)
    assert body["level"] == 1 and body["originalLevel"] == 2
    assert body["levelLabel"] == "слабый сигнал" and body["signals"] == [signal]


def test_api_level_words_match_the_analysis_module_and_the_glossary():
    assert analysis.LEVEL_LABELS == levels.LEVEL_LABELS
    assert analysis.LEVEL_SYMBOLS == levels.LEVEL_SYMBOLS
    for text in (*analysis.LEVEL_LABELS.values(), analysis.DISCLAIMER, analysis.NOT_ANALYZED):
        assert not any(word in text.lower() for word in FORBIDDEN), text


def test_analysis_cache_is_not_invalidated_by_ingestion():
    assert analysis.ANALYSIS_TAGS == frozenset({"analysis"})


def test_account_levels_carry_only_the_level_words():
    body = analysis.levels_body("99269506-1466-5e18-a215-a3db2688d786", 12, [
        {"publication_id": "0f0cb3a4-7b1e-5c43-9d44-1d5d0b1f5a01", "level": 3},
        {"publication_id": "0f0cb3a4-7b1e-5c43-9d44-1d5d0b1f5a02", "level": 0},
    ])
    _validate(body, "AccountAnomalyLevels")
    assert [item["levelLabel"] for item in body["items"]] == [
        "признаки искусственной активности", "нет признаков"]


def test_account_levels_mark_posts_of_the_promotion_finding():
    # Пометка продвижения — контекст рядом с уровнем, а не уровень: таблица
    # постов аккаунта показывает её так же, как «Находки» и страница поста.
    body = analysis.levels_body("99269506-1466-5e18-a215-a3db2688d786", 12, [
        {"publication_id": "0f0cb3a4-7b1e-5c43-9d44-1d5d0b1f5a01", "level": 0, "promotion": True},
        {"publication_id": "0f0cb3a4-7b1e-5c43-9d44-1d5d0b1f5a02", "level": 0},
    ])
    _validate(body, "AccountAnomalyLevels")
    assert [item["promotion"] for item in body["items"]] == [True, False]
    assert [item["level"] for item in body["items"]] == [0, 0]


def test_account_levels_query_reads_promotion_of_this_account_only():
    from api.sql import analysis as analysis_sql
    query = " ".join(analysis_sql.ACCOUNT_LEVELS.split())
    assert "kind='promotion'" in query
    assert "finding.account_id=%(account)s::uuid" in query
    assert "AS promotion" in query


def test_new_reference_signals_use_the_public_contract():
    from datetime import datetime, timezone
    from uuid import UUID
    from anomaly_analysis.v2.domain import PostSeries, Metric
    from anomaly_analysis.v2.mature_reference import bundled_reference
    reference=bundled_reference();published=datetime(2026,9,21,tzinfo=timezone.utc)
    subject=PostSeries(UUID(int=199),next(iter(reference.account_counts)),"max",published,False,
                      (published+timedelta(hours=24),published+timedelta(hours=72,microseconds=-1)),
                      {Metric.VIEWS:(100,10000000),Metric.REACTIONS:(10,100000)})
    result=levels.assess(subject,reference=reference,analyzed_at=published+timedelta(hours=72))
    assert {11,12} <= {s.pattern for s in result.signs}
    for sign in result.signs:
        _validate(sign_payload(sign),"AnomalySignal")
    _validate(quality_payload(result.quality),"AnomalyQuality")


def test_missing_precision_is_visible_on_both_public_surfaces():
    from datetime import datetime, timezone
    row={"level":0,"analyzed_at":datetime(2026,9,28,tzinfo=timezone.utc),"signals":[],
         "quality":{"coverage":0,"summary":"нет точных данных","codes":["no_precise_metrics"],"unanalyzable":[]},
         "lag_seconds":0,"norm_version_id":None,"detector_versions":{},"review_status":"unreviewed"}
    post=analysis.analysis_body("99269506-1466-5e18-a215-a3db2688d786",12,row)
    _validate(post)
    account=analysis.levels_body("99269506-1466-5e18-a215-a3db2688d786",12,[{
        "publication_id":"99269506-1466-5e18-a215-a3db2688d786","level":0,"insufficient_data":True}])
    _validate(account,"AccountAnomalyLevels")
    assert post["levelLabel"]==account["items"][0]["levelLabel"]=="недостаточно точных данных"
    assert post["levelSymbol"]==account["items"][0]["levelSymbol"]=="·"


def test_late_engagement_signal_uses_the_public_contract():
    case = synthetic_cases()["p13_late_engagement_max"]
    result = levels.assess(case.subject, case.siblings, norms=norms_for(case))
    [sign] = [item for item in result.signs if item.pattern == 13]
    payload = sign_payload(sign)
    _validate(payload, "AnomalySignal")
    assert payload["title"] == "Поздняя вовлечённость выше ранней"
    assert not any(word in payload["formula"].lower() for word in FORBIDDEN)


def _tail_rows():
    from datetime import date, datetime, timezone
    from uuid import UUID
    from anomaly_analysis.v2.account_tail import PostLedger, profiles
    from anomaly_analysis.v2.tail_ledger import DAY, Point, TailLedger
    rows = []
    for offset, computed_for in enumerate((date(2026, 9, 28), date(2026, 9, 29))):
        posts, accounts = [], {}
        for account in range(1, 17):
            accounts[UUID(int=account)] = "max"
            for index in range(10):
                published = datetime(2026, 9, 20, tzinfo=timezone.utc) - timedelta(days=2 * index)
                late = (200, 40 if account == 1 else 1 + account % 3)
                ledger = TailLedger(Point(DAY, 1000, 30), Point(4 * DAY, 1100, 32),
                                    Point(13 * DAY, 1100 + late[0], 32 + late[1]))
                posts.append(PostLedger(UUID(int=account * 100 + index), UUID(int=account), "max", published,
                                        ledger))
        [profile] = [item for item in profiles(posts, accounts, computed_for) if item.account_id == UUID(int=1)]
        rows.append({"computed_for": computed_for, "platform": profile.platform, "status": profile.status,
                     "abstain_reason": profile.abstain_reason, "metrics": profile.metrics,
                     "method_version": profile.metrics["methodVersion"],
                     "computed_at": datetime(2026, 9, 29, 2, offset, tzinfo=timezone.utc)})
    return list(reversed(rows))


def test_account_tail_profile_matches_the_contract_and_keeps_history_in_time_order():
    rows = _tail_rows()
    body = analysis.tail_profile_body("99269506-1466-5e18-a215-a3db2688d786", 12, rows)
    _validate(body, "AccountTailProfile")
    assert body["status"] == "computed" and body["level"] == 1 and body["levelLabel"] == "необычный"
    assert [item["computedFor"] for item in body["history"]] == ["2026-09-28", "2026-09-29"]
    pending = analysis.tail_profile_body("99269506-1466-5e18-a215-a3db2688d786", 12, [])
    _validate(pending, "AccountTailProfile")
    assert pending["status"] == "pending" and pending["metrics"] is None


def test_account_tail_words_match_the_module_and_the_glossary():
    from anomaly_analysis.v2 import account_tail
    assert analysis.TAIL_LABELS == account_tail.STATUS_LABELS
    assert analysis.TAIL_METHODOLOGY_VERSION == account_tail.METHOD_VERSION
    for text in (*analysis.TAIL_LABELS.values(), analysis.TAIL_DISCLAIMER, analysis.TAIL_ABSTAINED,
                 *account_tail.ABSTAIN_TEXTS.values()):
        assert not any(word in text.lower() for word in FORBIDDEN), text


def test_publication_analysis_returns_post_level_promotion_with_level_zero():
    from datetime import datetime, timezone

    moment = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
    summary = ("Многодневный дневной рост просмотров 5 дн. с ночными паузами "
               "(+19\xa0200 просм. после 1-х суток) при живых реакциях")
    row = {
        "level": 0, "original_level": 0, "recheck_reason": None,
        "recheck_method_version": None, "recheck_evidence": None,
        "signals": [],
        "quality": {"coverage": 1, "summary": "замеры полные", "codes": [], "unanalyzable": []},
        "analyzed_at": moment, "lag_seconds": 30, "norm_version_id": 3,
        "detector_versions": {}, "review_status": "unreviewed",
        "promotion_kind": "staircase",
        "promotion_meta": {
            "summary": summary, "days": 5, "lateViews": 19200,
            "stopped": True, "reasons": ["staircase"],
        },
    }
    body = analysis.analysis_body("99269506-1466-5e18-a215-a3db2688d786", 12, row)
    _validate(body)
    assert body["level"] == 0
    assert body["promotion"]["kind"] == "staircase"
    assert body["promotion"]["summary"] == summary
    assert body["promotion"]["meta"]["days"] == 5
    assert body["promotion"]["meta"]["lateViews"] == 19200
    assert not any(word in body["promotion"]["summary"].lower() for word in FORBIDDEN)


def test_publication_analysis_falls_back_to_account_promotion_finding():
    from datetime import date, datetime, timezone

    moment = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
    row = {
        "level": 0, "signals": [],
        "quality": {"coverage": 1, "summary": "замеры полные", "codes": [], "unanalyzable": []},
        "analyzed_at": moment, "lag_seconds": 30, "norm_version_id": 3,
        "detector_versions": {}, "review_status": "unreviewed",
        "promotion_kind": None, "promotion_meta": None,
    }
    finding_summary = ("У 3 пост. отмечена многодневная дневная лесенка просмотров с ночными паузами "
                       "при живых реакциях (постов с лесенкой: 2). Пометка — контекст поста, а не уровень аномалии")
    finding_row = {
        "account_id": "0f0cb3a4-7b1e-5c43-9d44-1d5d0b1f5a01",
        "account_username": "bstu_vk",
        "kind": "promotion",
        "platform": "vk",
        "status": 1,
        "window_start": date(2026, 10, 21),
        "window_end": date(2026, 11, 20),
        "computed_at": moment,
        "method_version": "account-findings-v1",
        "metrics": {
            "title": "Похоже на продвижение или ленту",
            "headline": "Похоже на продвижение или ленту: 3 пост.",
            "summary": finding_summary,
            "statusLabel": "необычный",
            "alternatives": "Платное продвижение или рекомендации ленты.",
            "members": 3,
            "figure": None,
            "posts": 3,
            "staircasePosts": 2,
        },
    }
    body = analysis.analysis_body("99269506-1466-5e18-a215-a3db2688d786", 12, row, [finding_row])
    _validate(body)
    assert body["promotion"] == {
        "kind": "account_promotion",
        "summary": finding_summary,
        "meta": {"posts": 3, "staircasePosts": 2},
    }
    assert not any(word in body["promotion"]["summary"].lower() for word in FORBIDDEN)

    plain = analysis.analysis_body("99269506-1466-5e18-a215-a3db2688d786", 12, row, [])
    _validate(plain)
    assert plain["promotion"] is None


def test_state_and_account_levels_sql_include_post_level_promotion():
    from api.sql import analysis as analysis_sql

    state_sql = " ".join(analysis_sql.STATE.split())
    levels_sql = " ".join(analysis_sql.ACCOUNT_LEVELS.split())
    assert "state.promotion_kind" in state_sql
    assert "state.promotion_meta" in state_sql
    assert "state.promotion_kind IS NOT NULL OR publication.id IN (SELECT publication_id FROM promoted)" in levels_sql
