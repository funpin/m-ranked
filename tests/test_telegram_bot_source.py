"""Чтение локального API ботом: точные параметры, ошибки, кэш каталога."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from telegram_bot.source import ApiSource, SourceUnavailable, make_client
from telegram_bot.words import TopQuery

FIXTURES = Path(__file__).parent / "fixtures" / "telegram_bot"
OUR_ID = 4


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def source_with(handler, **kwargs) -> tuple[ApiSource, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    client = make_client("http://api.test", transport=httpx.MockTransport(wrapped))
    return ApiSource(client, **kwargs), seen


def ok(payload: dict):
    return lambda request: httpx.Response(200, json=payload)


def test_source_requests_match_site_defaults():
    source, seen = source_with(ok(fixture("findings_all.json")))
    asyncio.run(source.findings(institution=None, platform="telegram", period="7d", suspicious=False))
    asyncio.run(source.findings(institution=OUR_ID, platform="all", period="30d", suspicious=True))
    assert seen[0].url.path == "/api/v1/findings"
    # Ровно те параметры, что у страницы по умолчанию: иначе ключ кэша API другой.
    assert dict(seen[0].url.params) == {
        "mode": "all", "platform": "telegram", "period": "7d", "anomalies": "exclude", "limit": "50",
    }
    assert dict(seen[1].url.params) == {
        "mode": "institution", "institution": "4", "platform": "all", "period": "30d",
        "anomalies": "include", "limit": "50",
    }
    assert seen[0].headers["user-agent"] == "m-ranked-telegram-bot/1"


def test_other_endpoints_requests():
    def handler(request):
        name = {
            "/api/v1/findings/anomalous": "anomalous.json",
            "/api/v1/compare/dashboard": "dashboard.json",
            "/api/v1/rating/forecast": "forecast.json",
        }[request.url.path]
        return httpx.Response(200, json=fixture(name))

    source, seen = source_with(handler)
    asyncio.run(source.anomalous(institution=OUR_ID, period="7d"))
    asyncio.run(source.dashboard())
    assert asyncio.run(source.forecast())["month"] == "2026-10"
    assert dict(seen[0].url.params) == {
        "mode": "institution", "institution": "4", "period": "7d", "limit": "50",
    }
    assert dict(seen[1].url.params) == {"period": "7d"}
    assert dict(seen[2].url.params) == {}


def test_forecast_404_is_none():
    source, _ = source_with(lambda request: httpx.Response(404, json={"error": "нет"}))
    assert asyncio.run(source.forecast()) is None


def test_client_settings():
    client = make_client("http://api.test")
    assert client.timeout == httpx.Timeout(30.0)
    assert client.headers["user-agent"] == "m-ranked-telegram-bot/1"
    assert client._trust_env is False
    assert client._transport._pool._max_connections == 1
    asyncio.run(client.aclose())


@pytest.mark.parametrize("handler", [
    lambda request: httpx.Response(500, text="boom"),
    lambda request: httpx.Response(503, text="busy"),
    lambda request: httpx.Response(404, json={}),
    lambda request: httpx.Response(200, text="не json"),
    lambda request: (_ for _ in ()).throw(httpx.ConnectError("нет связи")),
    lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("долго")),
])
def test_source_unavailable_on_5xx_and_connect_error(handler):
    source, _ = source_with(handler)
    with pytest.raises(SourceUnavailable):
        asyncio.run(source.findings(institution=None, platform="all", period="7d", suspicious=False))
    with pytest.raises(SourceUnavailable):
        asyncio.run(source.dashboard())


def test_institutions_from_findings_and_cached_for_an_hour():
    now = [1000.0]
    source, seen = source_with(ok(fixture("findings_all.json")), clock=lambda: now[0])
    first = asyncio.run(source.institutions())
    assert [(i.legacy_id, i.short_name, i.name) for i in first][:2] == [
        (4, "Дельта", "Университет Дельта"), (11, "Альфа", "Университет Альфа")]
    assert first[3].short_name is None
    asyncio.run(source.institutions())
    assert len(seen) == 1
    now[0] += 3599
    asyncio.run(source.institutions())
    assert len(seen) == 1
    now[0] += 2
    asyncio.run(source.institutions())
    assert len(seen) == 2


def test_top_body_loads_short_platform_when_has_more():
    base = fixture("findings_institution.json")
    base["hasMore"] = True
    base["items"] = [i for i in base["items"] if i["platform"] != "vk"]  # ВК не набрал норму
    vk_body = fixture("findings_institution.json")
    vk_body["items"] = [i for i in vk_body["items"] if i["platform"] == "vk"]

    def handler(request):
        if request.url.params["platform"] == "vk":
            return httpx.Response(200, json=vk_body)
        return httpx.Response(200, json=base)

    source, seen = source_with(handler)
    body = asyncio.run(source.top_body(TopQuery(), OUR_ID))
    platforms = [dict(r.url.params)["platform"] for r in seen]
    # Telegram (4) и Rutube (1) тоже короче трёх? Telegram набрал, Rutube и MAX нет.
    assert platforms[0] == "all"
    assert "vk" in platforms and "telegram" not in platforms
    assert {i["platform"] for i in body["items"]} >= {"vk", "telegram", "rutube"}
    assert sum(1 for i in body["items"] if i["platform"] == "vk") == 2


def test_top_body_single_request_without_has_more():
    source, seen = source_with(ok(fixture("findings_institution.json")))
    asyncio.run(source.top_body(TopQuery(), OUR_ID))
    assert len(seen) == 1
    assert seen[0].url.params["institution"] == "4"
    assert seen[0].url.params["mode"] == "institution"


def test_top_body_all_mode_is_one_request():
    source, seen = source_with(ok(fixture("findings_all.json")))
    asyncio.run(source.top_body(TopQuery(who="all", platform="telegram", suspicious=True), OUR_ID))
    assert len(seen) == 1
    assert dict(seen[0].url.params) == {
        "mode": "all", "platform": "telegram", "period": "7d", "anomalies": "include", "limit": "50"}


# --- свой кэш ответов (решение владельца: человеку — копия до часа) ----------

class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def counting_source():
    clock, answers = Clock(), iter(range(1, 1000))
    source, seen = source_with(lambda request: httpx.Response(200, json={"n": next(answers)}), clock=clock)
    return source, seen, clock


def test_fresh_copy_is_reused_without_a_request():
    source, seen, clock = counting_source()
    first = asyncio.run(source.dashboard())
    clock.now += 599
    assert asyncio.run(source.dashboard()) == first == {"n": 1}
    assert len(seen) == 1


def test_background_jobs_do_not_take_stale_copies():
    source, seen, clock = counting_source()
    asyncio.run(source.dashboard())
    clock.now += 1800
    assert asyncio.run(source.dashboard()) == {"n": 2}
    assert len(seen) == 2


def test_person_gets_stale_copy_at_once_and_it_refreshes_after_the_reply():
    from telegram_bot.source import person_request
    source, seen, clock = counting_source()

    async def scenario():
        await source.dashboard()
        clock.now += 1800
        with person_request():
            answer = await source.dashboard()
            # Внутри команды фонового запроса ещё нет: он идёт после ответа.
            assert len(seen) == 1
        await asyncio.gather(*source._tasks)
        return answer

    assert asyncio.run(scenario()) == {"n": 1}
    assert len(seen) == 2
    assert asyncio.run(source.dashboard()) == {"n": 2}  # обновлённая копия свежая


def test_copy_older_than_an_hour_is_fetched_and_cold_hook_runs_once():
    from telegram_bot.source import person_request
    source, seen, clock = counting_source()
    cold: list[int] = []

    async def on_cold():
        cold.append(1)

    async def scenario():
        await source.dashboard()
        clock.now += 3601
        with person_request(on_cold):
            first = await source.dashboard()
            await source.forecast()
        return first

    assert asyncio.run(scenario()) == {"n": 2}
    assert cold == [1]
    assert len(seen) == 3


def test_failed_refresh_keeps_the_copy():
    from telegram_bot.source import person_request
    clock, state = Clock(), {"down": False}

    def handler(request):
        return httpx.Response(503) if state["down"] else httpx.Response(200, json={"ok": 1})

    source, seen = source_with(handler, clock=clock)

    async def scenario():
        await source.dashboard()
        clock.now += 1800
        state["down"] = True
        with person_request():
            await source.dashboard()
        await asyncio.gather(*source._tasks)
        with person_request():
            return await source.dashboard()

    assert asyncio.run(scenario()) == {"ok": 1}


def test_cache_is_bounded():
    from telegram_bot import source as module
    source, seen, clock = counting_source()
    for institution in range(module.CACHE_ENTRIES + 5):
        asyncio.run(source.anomalous(institution=institution, period="7d"))
    assert len(source._cache) == module.CACHE_ENTRIES
    asyncio.run(source.anomalous(institution=0, period="7d"))  # самый старый вытеснен
    assert len(seen) == module.CACHE_ENTRIES + 6


def test_findings_all_pages_paginates_deduplicates_caps_and_reuses_cache():
    clock = Clock()
    pages = {
        None: {
            "items": [{"publicationId": "p1"}, {"publicationId": "p2"}],
            "hasMore": True,
            "nextCursor": "c2",
            "asOf": "2026-10-16T12:00:00Z",
            "datasetRevision": 5,
        },
        "c2": {
            "items": [{"publicationId": "p2"}, {"publicationId": "p3"}],
            "hasMore": True,
            "nextCursor": "c3",
        },
        "c3": {
            "items": [{"publicationId": "p4"}],
            "hasMore": True,
            "nextCursor": "c4",
        },
        "c4": {
            "items": [{"publicationId": "p5"}],
            "hasMore": True,
            "nextCursor": "c5",
        },
        "c5": {
            "items": [{"publicationId": "p6"}],
            "hasMore": False,
            "nextCursor": None,
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        cursor = request.url.params.get("cursor")
        return httpx.Response(200, json=pages[cursor])

    source, seen = source_with(handler, clock=clock)
    body = asyncio.run(source.findings_all_pages(
        institution=OUR_ID, platform="all", period="7d", suspicious=True,
    ))
    assert [item["publicationId"] for item in body["items"]] == ["p1", "p2", "p3", "p4", "p5"]
    assert [r.url.params.get("cursor") for r in seen] == [None, "c2", "c3", "c4"]
    assert all(r.url.params.get("mode") == "institution" and r.url.params.get("institution") == "4"
               and r.url.params.get("anomalies") == "include" for r in seen)

    # Cache hit for all pages within FRESH_SECONDS, and shared page-1 cache with findings().
    clock.now += 100
    body_cached = asyncio.run(source.findings_all_pages(
        institution=OUR_ID, platform="all", period="7d", suspicious=True,
    ))
    page1 = asyncio.run(source.findings(
        institution=OUR_ID, platform="all", period="7d", suspicious=True,
    ))
    assert len(seen) == 4
    assert [item["publicationId"] for item in body_cached["items"]] == ["p1", "p2", "p3", "p4", "p5"]
    assert [item["publicationId"] for item in page1["items"]] == ["p1", "p2"]


def test_dashboard_accepts_period_and_caches_separately():
    clock = Clock()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"period": request.url.params.get("period")})

    source, seen = source_with(handler, clock=clock)
    assert asyncio.run(source.dashboard()) == {"period": "7d"}
    assert asyncio.run(source.dashboard("30d")) == {"period": "30d"}
    assert asyncio.run(source.dashboard("7d")) == {"period": "7d"}
    assert [r.url.params.get("period") for r in seen] == ["7d", "30d"]
    with pytest.raises(ValueError):
        asyncio.run(source.dashboard("1d"))
