"""Ночное задание прогноза: выбор месяцев, пропуск без базы, финализация."""
from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timezone

import pytest

from api import rating_clean as rc, rating_forecast as rf
from api.tools import rating_forecast as job


class FakeDatabase:
    def __init__(self, periods, scores=None, months=None):
        self.periods, self.scores, self.months = periods, scores or {}, months or []
        self.recorded, self.finalized = [], []
        self.inflation: dict[bool, list[dict]] = {}
        self.batches: list[dict] = []

    async def admin_fetch_all(self, query, params=None):
        if "official_periods" in query:
            return [{"period": period} for period in self.periods]
        if "official_period_scores" in query:
            return self.scores.get(params["period"], [])
        raise AssertionError(query)

    async def admin_fetch_one(self, query, params=None):
        if "record_rating_forecast" in query:
            body = json.loads(params["payload"])
            self.recorded.append(body)
            return {"result": {"runId": "r", "replaced": 0}}
        if "finalize_rating_forecast" in query:
            self.finalized.append(params["window_start"])
            return {"result": {"runId": None, "removed": 0}}
        raise AssertionError(query)

    async def fetch_all(self, query, params=None):
        if "daily AS" in query:
            return self.batches
        if "post_anomaly_state" in query or "account_tail_profile" in query:
            return self.inflation.get("account_tail_profile" in query, [])
        if "WITH coded" in query:
            return self.months
        return []

    @property
    def forecasts(self):
        return [body for body in self.recorded if body["formulaKey"] == rf.FORMULA_KEY]

    @property
    def cleans(self):
        return [body for body in self.recorded if body["formulaKey"] == rc.CLEAN_KEY]


SCORES = [{"code": "37", "name": "Вуз 37", "social_score": 46.9, "max_score": 60.4, "vk_score": 56.7,
           "rutube_score": 19.2, "consolidated_score": None}]
MONTH_ROWS = [{"institution_id": "00000000-0000-0000-0000-000000000037", "code": "37", "name": "Вуз 37",
               "platform": "vk", "posts": 80, "mature_posts": 70, "mature_views": 70000, "mature_interactions": 1400,
               "viewed_posts": 80, "views": 80000, "interactions": 1600, "covered": True}]


def test_parse_retrospective():
    assert job.parse_retrospective("2026-08..2026-09") == [date(2026, 8, 1), date(2026, 9, 1)]
    with pytest.raises(ValueError):
        job.parse_retrospective("2026-09..2026-08")


def test_job_records_current_month_with_extrapolation_and_finalizes_published():
    database = FakeDatabase(["Август 2026", "Сентябрь 2026"], {"Сентябрь 2026": SCORES}, MONTH_ROWS)
    asyncio.run(job.run(database, datetime(2026, 10, 15, 22, 10, tzinfo=timezone.utc)))
    [body] = database.forecasts
    assert body["parameters"]["status"] == "running" and body["parameters"]["basePeriod"] == "Сентябрь 2026"
    # 16 октября 01:10 по Москве — прошло 15 суток и 70 минут.
    elapsed = 15 + 70 / 1440
    assert body["parameters"]["early"] is False
    assert body["parameters"]["postsScale"] == pytest.approx(31 / elapsed, abs=1e-4)
    assert body["windowEnd"] == "2026-10-15T22:10:00+00:00"
    vk = body["results"][0]["explanation"]["platforms"]["vk"]
    # Просмотры — по зрелым постам: 70 000 / 70.
    assert vk["metrics"]["avgViews"] == 1000.0
    assert vk["metrics"]["postsExtrapolated"] == pytest.approx(80 * 31 / elapsed, abs=0.1)
    assert len(database.finalized) == 2


def test_job_skips_a_month_without_a_published_base(caplog):
    database = FakeDatabase([], {}, MONTH_ROWS)
    assert asyncio.run(job.run(database, datetime(2026, 1, 10, tzinfo=timezone.utc))) == []
    assert database.recorded == []
    assert "нет опубликованного базового месяца" in caplog.text


def test_job_retrospective_uses_the_previous_published_month():
    database = FakeDatabase(["Июль 2026", "Август 2026", "Сентябрь 2026"],
                            {"Июль 2026": SCORES, "Август 2026": SCORES}, MONTH_ROWS)
    asyncio.run(job.run(database, datetime(2026, 10, 16, 22, tzinfo=timezone.utc),
                        retrospective=[date(2026, 8, 1), date(2026, 9, 1)]))
    assert [(body["parameters"]["status"], body["parameters"]["basePeriod"]) for body in database.forecasts] == \
        [("retrospective", "Июль 2026"), ("retrospective", "Август 2026")]
    assert all(body["parameters"]["postsScale"] == 1.0 for body in database.forecasts)


def test_definer_functions_read_the_revision_without_foreign_functions():
    """На проде функции 0084 принадлежат migration_owner, а у него нет EXECUTE на
    analytics.latest_dataset_revision() (владелец — mranked_bootstrap): запись
    снимка падала с InsufficientPrivilege. Ревизию читаем из таблицы напрямую."""
    from pathlib import Path
    migration = (Path(__file__).parents[1] / "db/migrations/0084_rating_forecast.sql").read_text(encoding="utf-8")
    body = migration.split("CREATE FUNCTION ops_and_admin.record_rating_forecast", 1)[1]
    assert "latest_dataset_revision" not in body
    assert body.count("SELECT max(id) INTO revision FROM analytics.dataset_revision") == 2


def test_job_reads_the_month_before_base_and_v3_needs_three_max_zeros():
    """Два нуля подряд в MAX в V3 оставляют формулу, а три нуля подряд дают source_zero."""
    zero_max = [{**SCORES[0], "max_score": 0}]
    rows = MONTH_ROWS + [{**MONTH_ROWS[0], "platform": "max"}]
    database = FakeDatabase(["Август 2026", "Сентябрь 2026"],
                            {"Август 2026": zero_max, "Сентябрь 2026": zero_max}, rows)
    asyncio.run(job.run(database, datetime(2026, 10, 15, 22, 10, tzinfo=timezone.utc)))
    [body] = database.forecasts
    assert body["results"][0]["explanation"]["categories"]["max"]["source"] == "formula"
    assert body["parameters"]["priorPeriod"] == "Август 2026"
    assert body["parameters"]["calibrationPeriods"] == ["Август 2026", "Сентябрь 2026"]

    db3 = FakeDatabase(["Июль 2026", "Август 2026", "Сентябрь 2026"],
                       {"Июль 2026": zero_max, "Август 2026": zero_max, "Сентябрь 2026": zero_max}, rows)
    asyncio.run(job.run(db3, datetime(2026, 10, 15, 22, 10, tzinfo=timezone.utc)))
    [body3] = db3.forecasts
    assert body3["results"][0]["explanation"]["categories"]["max"]["source"] == "source_zero"
    assert body3["results"][0]["explanation"]["categories"]["max"]["score"] == 0


def test_job_records_snapshots_with_the_current_formula():
    rows = MONTH_ROWS + [{**MONTH_ROWS[0], "platform": "rutube", "posts": 4, "uploaded_posts": 6}]
    database = FakeDatabase(["Август 2026", "Сентябрь 2026"], {"Сентябрь 2026": SCORES}, rows)
    asyncio.run(job.run(database, datetime(2026, 11, 1, 0, 30, tzinfo=timezone.utc)))
    body = database.recorded[0]
    assert body["version"] == 3 and body["parameters"]["formulaVersion"] == 3
    rutube = body["results"][0]["explanation"]["platforms"]["rutube"]
    # Видео по дате загрузки: 6, а не 4 опубликованных.
    assert rutube["metrics"]["posts"] == 6 and rutube["source"] == "formula"


def test_job_records_the_month_without_inflation_beside_the_forecast():
    database = FakeDatabase(["Август 2026", "Сентябрь 2026"], {"Сентябрь 2026": SCORES, "Август 2026": SCORES},
                            MONTH_ROWS)
    # Пакеты: 700 из 1400 реакций зрелых постов VK вуза 37.
    database.inflation[False] = [{"code": "37", "platform": "vk", "mature_posts": 70, "mature_views": 0,
                                  "mature_reactions": 700, "views": 0, "reactions": 800}]
    database.batches = [{"code": "37", "videos": 6, "day": "2026-10-14", "batch": 5, "median_views": 3.0}]
    asyncio.run(job.run(database, datetime(2026, 10, 15, 22, 10, tzinfo=timezone.utc)))
    [forecast] = database.forecasts
    cleans = {body["parameters"]["period"]: body for body in database.cleans}
    # Текущий месяц — от прогноза, опубликованные — от факта (ретроспектива).
    assert cleans["Октябрь 2026"]["parameters"]["basis"] == "forecast"
    assert cleans["Октябрь 2026"]["parameters"]["status"] == "running"
    assert {cleans[period]["parameters"]["basis"] for period in ("Август 2026", "Сентябрь 2026")} == {"fact"}
    assert cleans["Сентябрь 2026"]["parameters"]["status"] == "retrospective"
    vk = cleans["Октябрь 2026"]["results"][0]["explanation"]["platforms"]["vk"]
    assert vk["removedReactions"] == 700 and vk["cleanScore"] < vk["rawScore"]
    assert cleans["Октябрь 2026"]["results"][0]["score"] < forecast["results"][0]["score"]
    # Rutube взят пачкой одного дня — только отметка.
    assert cleans["Октябрь 2026"]["results"][0]["explanation"]["rutubeBatch"] == {
        "videos": 6, "batch": 5, "day": "2026-10-14", "medianViews": 3.0}


def test_a_failing_clean_snapshot_does_not_stop_the_forecast(caplog):
    class Broken(FakeDatabase):
        async def fetch_all(self, query, params=None):
            if "post_anomaly_state" in query:
                raise RuntimeError("boom")
            return await super().fetch_all(query, params)
    database = Broken(["Август 2026", "Сентябрь 2026"], {"Сентябрь 2026": SCORES}, MONTH_ROWS)
    asyncio.run(job.run(database, datetime(2026, 10, 15, 22, 10, tzinfo=timezone.utc)))
    assert len(database.forecasts) == 1 and database.cleans == []
    assert "снимок без накрутки" in caplog.text
