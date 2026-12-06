import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
import uuid

import pytest

from api import official_rating


@pytest.mark.parametrize("button", [False, True])
def test_only_admin_button_refreshes_coverage_even_when_the_month_is_known(monkeypatch, button):
    parsed = {"period": "Сентябрь 2026", "evidence": {"items": []}, "rankings": {"social": {str(i): (i, 1.0) for i in range(233)}}}
    database = SimpleNamespace(admin_fetch_one=AsyncMock(return_value=None),
                               admin_fetch_all=AsyncMock(return_value=[{"period": parsed["period"],
                                                                         "institution_id": "a"}]))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(db=database)))
    monkeypatch.setattr(official_rating, "_fetch", AsyncMock(side_effect=[
        (b'year: 2026, ratingsJson: "ratings.json"', "https://m-rating.ru/js/config.js"),
        (b'{}', "https://m-rating.ru/ratings.json")]))
    monkeypatch.setattr(official_rating, "_filled_months", lambda _: [{}])
    monkeypatch.setattr(official_rating, "_parse_month", lambda *_: parsed)
    update = AsyncMock(return_value=True)
    monkeypatch.setattr(official_rating, "_update_coverage", update)
    monkeypatch.setattr(official_rating, "_institution_codes", AsyncMock(return_value={"a": "1"}))
    importer = AsyncMock()
    monkeypatch.setattr(official_rating, "_import_month", importer)
    correlation = uuid.uuid4()
    recounted = asyncio.run(official_rating.refresh(request, "operator", correlation, update_coverage=button))
    importer.assert_not_awaited()
    if button:
        assert update.await_count == 1
        args, kwargs = update.await_args
        assert args == (database, parsed, "operator", correlation)
        assert isinstance(kwargs.get("stats"), dict)
        assert recounted is True
    else:
        update.assert_not_awaited()
        assert recounted is None


def test_no_scheduled_m_rating_job_remains():
    """М-Рейтинг обновляется только вручную: ночного задания в релизе нет."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    assert not list((root / "operations" / "systemd").glob("*official-rating*"))
    assert not (root / "api" / "tools" / "refresh_official_rating.py").exists()


class _Cursor:
    def __init__(self, row):
        self.row = row

    async def fetchone(self):
        return self.row


class _Connection:
    """Записывает запросы снимка покрытия; checkpoint «свежий» или нет."""

    def __init__(self, recent: bool, rated: int):
        self.recent, self.rated, self.statements = recent, rated, []

    def transaction(self):
        return _Context(self)

    async def execute(self, statement, params=None):
        self.statements.append((statement, params))
        if "operational_checkpoint" in statement and statement.lstrip().startswith("SELECT"):
            return _Cursor({"?column?": 1} if self.recent else None)
        if "rated_institutions" in statement:
            return _Cursor({"rated_institutions": self.rated})
        return _Cursor(None)


class _Context:
    def __init__(self, value):
        self.value = value

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, *_):
        return False


def test_coverage_snapshot_always_updates_on_manual_refresh():
    import json
    from datetime import datetime, timezone
    connection = _Connection(recent=True, rated=126)
    database = SimpleNamespace(admin=lambda: _Context(connection))
    parsed = {"period": "Сентябрь 2026", "sourceUrl": "https://www.m-rating.ru/data/r.json",
              "fetchedAt": datetime(2026, 10, 16, tzinfo=timezone.utc),
              "rankings": {"social": {str(i): (i, 1.0) for i in range(233)}}}
    stats: dict[str, int] = {}
    recounted = asyncio.run(official_rating._update_coverage(
        database, parsed, "operator", uuid.uuid4(), stats=stats))
    writes = [params for statement, params in connection.statements if "INSERT" in statement]
    assert recounted is True
    assert stats == {"institutions": 233, "ratedInstitutions": 126}
    assert json.loads(writes[0]["value"]) == {
        "institutions": 233, "ratedInstitutions": 126, "period": "Сентябрь 2026",
        "sourceUrl": "https://www.m-rating.ru/data/r.json", "updatedAt": "2026-10-16T00:00:00+00:00"}


def test_site_coverage_sql_counts_rated_institutions_live_from_catalog():
    from api.sql import site as site_sql
    assert "official_rated_institution_count" not in site_sql.COVERAGE
    assert "code.namespace='m-rating'" in site_sql.COVERAGE
    assert "official_social_rating_count()" in site_sql.COVERAGE


def test_refresh_emits_structured_progress_events(monkeypatch):
    parsed = {"period": "Ноябрь 2026", "evidence": {"items": []},
              "rankings": {"social": {str(i): (i, 1.0) for i in range(233)}}}
    database = SimpleNamespace(
        admin_fetch_one=AsyncMock(side_effect=[None, {"total": 115}]),
        admin_fetch_all=AsyncMock(return_value=[]),
    )
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(db=database)))
    monkeypatch.setattr(official_rating, "_fetch", AsyncMock(side_effect=[
        (b'year: 2026, ratingsJson: "ratings.json"', "https://m-rating.ru/js/config.js"),
        (b'{}', "https://m-rating.ru/ratings.json")]))
    monkeypatch.setattr(official_rating, "_filled_months", lambda _: [{}])
    monkeypatch.setattr(official_rating, "_parse_month", lambda *_: parsed)
    monkeypatch.setattr(official_rating, "_institution_codes", AsyncMock(return_value={"a": "1", "b": "2"}))
    monkeypatch.setattr(official_rating, "_import_month", AsyncMock())

    async def fake_update(_db, _parsed, _actor, _corr, *, stats=None):
        if stats is not None:
            stats.update(institutions=233, ratedInstitutions=126)
        return True

    monkeypatch.setattr(official_rating, "_update_coverage", fake_update)
    events: list[dict] = []
    summary: dict = {}

    async def collect(event: dict) -> None:
        events.append(event)

    asyncio.run(official_rating.refresh(
        request, "operator", uuid.uuid4(), update_coverage=True, progress=collect, summary=summary))
    done_stages = [e["stage"] for e in events if e.get("state") == "done"]
    assert done_stages == ["fetch", "match", "import"]
    assert summary["ratedInstitutions"] == 126
    assert summary["referenceInstitutions"] == 233
    assert summary["importedPeriods"] == 1


def test_failed_source_does_not_replace_the_reference_count(monkeypatch):
    database = SimpleNamespace(admin_fetch_one=AsyncMock(return_value=None))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(db=database)))
    monkeypatch.setattr(official_rating, "_fetch", AsyncMock(side_effect=ValueError("unavailable")))
    update = AsyncMock()
    monkeypatch.setattr(official_rating, "_update_coverage", update)
    failure = AsyncMock()
    monkeypatch.setattr(official_rating, "_report_failure", failure)
    with pytest.raises(ValueError):
        asyncio.run(official_rating.refresh(request, "operator", uuid.uuid4(), update_coverage=True))
    update.assert_not_awaited()
    failure.assert_awaited_once()


def test_evidence_keeps_the_consolidated_score():
    import json
    source = json.dumps({"months": [{"name": "Сентябрь", "items": [
        {"code": "37", "name": "Вуз", "scores": {"consolidated": 22.0, "social": 46.9, "vk": 56.7,
                                                "tg": None, "ok": 60.4, "rt": 19.2}}]}]}).encode()
    month = official_rating._filled_months(source)[0]
    parsed = official_rating._parse_month("year: 2026", month, source, "https://www.m-rating.ru/data/r.json")
    assert parsed["evidence"]["items"][0]["scores"] == {"consolidated": 22.0, "social": 46.9, "vk": 56.7,
                                                         "ok": 60.4, "rt": 19.2}
    # Сводный балл — справка, в места категорий он не входит.
    assert set(parsed["rankings"]) == {"social", "telegram", "vk", "max", "rutube"}
