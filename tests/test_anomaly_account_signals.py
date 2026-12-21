"""Находки этапа 4: организованный отклик, причины продвижения, связь реакций с просмотрами, волны."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from uuid import UUID

import pytest

from anomaly_analysis.v2.account_findings import LedgerPost, SynchronyEvent, findings, summary, with_texts
from anomaly_analysis.v2.reach_findings import (
    promotion_findings, promotion_reasons, response_link_findings, wave_findings,
)
from anomaly_analysis.v2.tail_ledger import DAY, HOUR, Point, TailLedger, ledger_from_payload

TODAY = date(2026, 11, 1)
BASE = datetime(2026, 10, 5, 9, tzinfo=timezone.utc)


def marks(views: int, reactions: int, early: int | None = None) -> dict:
    return {"h6": Point(6 * HOUR, early if early is not None else views // 3, reactions // 3),
            "h72": Point(3 * DAY, views, reactions)}


def post(account: int, index: int, views=2000, reactions=30, *, early=None, comments=0, burst=None, days=(),
         platform="vk", hours=None, kind="photo", institution=None):
    ledger = TailLedger(None, None, None, marks=marks(views, reactions, early), comments72=comments, burst=burst, days=days,
                        hours=hours)
    return LedgerPost(UUID(int=account * 10_000 + index), UUID(int=account), platform, BASE + timedelta(hours=6 * index),
                      False, ledger, institution, kind)


STAIR = (("2026-10-10", 1000, 5, 80), ("2026-10-11", 700, 4, 50), ("2026-10-12", 500, 3, 40), ("2026-10-13", 350, 2, 30))


def test_ledger_keeps_comments_and_burst():
    ledger = TailLedger(None, None, None, comments72=7, burst=("coupled", 1.6, 900, 0.3))
    restored = ledger_from_payload(ledger.payload())
    assert restored.comments72 == 7 and restored.burst == ("coupled", 1.6, 900, 0.3)


def test_reasons_keep_live_late_start_and_drop_decoupled_ones():
    assert promotion_reasons(post(1, 0, 5000, 30, early=100)) == {"late_start"}
    assert not promotion_reasons(post(1, 1, 5000, 30, early=100, burst=("decoupled", 0.05, 3000, 9.0)))
    assert not promotion_reasons(post(1, 2, 1500, 30, early=10))


def test_live_burst_and_staircase_are_reasons():
    assert promotion_reasons(post(1, 0, burst=("coupled", 0.9, 900, 0.1))) == {"live_burst"}
    assert promotion_reasons(post(1, 1, burst=("intermediate", 0.3, 900, 1.0))) == {"live_burst"}
    assert promotion_reasons(post(1, 2, days=STAIR)) == {"staircase"}
    assert not promotion_reasons(post(1, 2, days=STAIR, burst=("decoupled", 0.05, 3000, 9.0)))


def test_video_is_not_judged():
    assert not promotion_reasons(post(1, 0, 5000, 30, early=100, kind="video"))


def _promoted(count=30):
    return [post(1, index, 9000, 60, early=200) for index in range(count)]


def _cohort():
    return [post(account, index, 900, 20) for account in range(2, 14) for index in range(30)]


def test_high_reach_with_reasons_marks_the_account_and_its_posts():
    subscribers = {UUID(int=a): 10_000 for a in range(1, 14)}
    (finding,) = [item for item in promotion_findings(_promoted() + _cohort(), TODAY, subscribers)
                  if item.account_id == UUID(int=1)]
    assert finding.kind == "promotion" and finding.status == 1 and len(finding.members) == 30
    text = with_texts(finding).metrics["summary"]
    assert "рекомендации" in text and "накрут" not in text and "бот" not in text


def test_reasons_without_high_reach_are_not_a_finding():
    subscribers = {UUID(int=1): 1_000_000, **{UUID(int=a): 10_000 for a in range(2, 14)}}
    assert not promotion_findings(_promoted() + _cohort(), TODAY, subscribers)


def test_a_very_high_response_is_not_promotion():
    subscribers = {UUID(int=a): 10_000 for a in range(1, 14)}
    loud = [post(1, index, 9000, 900, early=200) for index in range(30)]
    assert not [item for item in promotion_findings(loud + _cohort(), TODAY, subscribers)
                if item.account_id == UUID(int=1)]


def _audience_hours():
    return tuple(100 if 6 <= hour <= 20 else 5 for hour in range(24)), tuple([0] * 24)


_STAIRS = (4000, 3200, 2400, 1600, 500, 180)
_ORDINARY = (2500, 1600, 1200, 800, 250, 90)


def _stairs(account, index, gains=_STAIRS, *, v24=8000, hour=9, offset=0):
    published = BASE.replace(hour=hour) + timedelta(days=offset)
    days = tuple(((published.date() + timedelta(days=i)).isoformat(), v, v // 200, v // 12)
                 for i, v in enumerate(gains, 1))
    item = post(account, index, v24 + sum(gains[:2]), 100, days=days, hours=_audience_hours())
    points = {**item.ledger.marks, "h24": Point(DAY, v24, 80)}
    return replace(item, published_at=published, ledger=replace(item.ledger, marks=points))


def _stair_findings(target, peers, as_of=TODAY):
    subs = {item.account_id: 10000 if item.account_id.int == 1 else 100000 for item in target + peers}
    return [f for f in promotion_findings(target + peers, as_of, subs) if f.account_id.int == 1]


def test_staircase_requires_excess_over_other_accounts_on_the_same_days():
    target = [_stairs(1, i) for i in range(15)]
    peers = [_stairs(a, 0, _ORDINARY) for a in range(2, 12)]
    # Та же форма и ночные паузы на всей площадке. Масштаб V24 учитывается.
    assert not _stair_findings(target, [_stairs(a, 0) for a in range(2, 12)])
    assert not _stair_findings(target, [_stairs(a, 0, tuple(v // 2 for v in _STAIRS), v24=4000)
                                        for a in range(2, 12)])
    # Один активный сосед не перевешивает остальных. Сам аккаунт не входит в десятку.
    assert not _stair_findings(target, peers[:-1])
    (finding,) = _stair_findings(target, peers + [_stairs(2, i) for i in range(1, 41)])
    assert finding.status == 1 and finding.metrics["reasons"]["staircase"] == 15
    assert set(finding.members) == {p.publication_id for p in target}
    for changed in (dict(offset=1), dict(hour=14), dict(v24=2000)):
        assert not _stair_findings(target, peers[:-1] + [_stairs(11, 0, _ORDINARY, **changed)])


def test_staircase_can_continue_until_a_late_stop():
    peers = [_stairs(a, 0, _ORDINARY) for a in range(2, 12)]
    for ending in ((240,), (1450, 700, 200), (1500, 1400, 1100, 120)):
        target = [_stairs(1, i, _STAIRS[:4] + ending) for i in range(15)]
        assert _stair_findings(target, peers)[0].metrics["reasons"]["staircase"] == 15


@pytest.mark.parametrize("gains", [
    _STAIRS[:4],                                   # остановку ещё не наблюдали
    (4000, 3200, 2400, 1600, 1300, 1100),        # обычное замедление
    (4000, 3200, 2400, 1100, 100),               # только два дня с превышением
    (4000, 2600, 2000, 1400, 100),               # нет двукратного пика
    (4000, 3200, 2400, 1600, 2500, 100),         # новая волна перед обрывом
    (4000, 3200, 2400, 1600, 1500, 1400, 1100, 900, 50),  # остановка только на D+9
])
def test_staircase_does_not_infer_a_stop_or_excess(gains):
    target = [_stairs(1, i, gains) for i in range(15)]
    assert not _stair_findings(target, [_stairs(a, 0, _ORDINARY) for a in range(2, 12)])


def test_staircase_abstains_on_missing_coverage_unknown_clock_and_no_live_response():
    target = [_stairs(1, i) for i in range(15)]
    peers = [_stairs(a, 0, _ORDINARY) for a in range(2, 12)]
    # На начало 11-го известен лишь переходный день. На начало 12-го виден обрыв.
    assert not _stair_findings(target, peers, date(2026, 10, 11))
    assert _stair_findings(target, peers, date(2026, 10, 12))
    days = target[0].ledger.days
    for change in (
        dict(marks=marks(15000, 100)), dict(hours=None),
        dict(days=days[:4] + days[5:]), dict(days=days[1:]),
        dict(days=tuple((d, v, 0, n) for d, v, _, n in days)),
        dict(days=tuple((d, v, 1, n) for d, v, _, n in days)),
        dict(days=tuple((d, v, r, v // 2 if i == 2 else n) for i, (d, v, r, n) in enumerate(days))),
        dict(burst=("decoupled", 0.05, 3000, 9.0)),
    ):
        assert not _stair_findings([replace(p, ledger=replace(p.ledger, **change)) for p in target], peers)


def test_weak_stairs_do_not_get_a_badge_alongside_independent_reasons():
    target = [_stairs(1, i, _ORDINARY) for i in range(15)]
    strong = [replace(p, promotion_kind="staircase") for p in target[:3]]
    late = replace(target[3], ledger=replace(target[3].ledger, marks=marks(9000, 60, early=100)))
    (finding,) = _stair_findings(strong + [late] + target[4:], [_stairs(a, 0, _ORDINARY) for a in range(2, 12)])
    assert set(finding.members) == {p.publication_id for p in target[:4]}
    assert finding.metrics["reasons"] == {"staircase": 3, "late_start": 1, "live_burst": 0}


def _organized_account(*, comments=20, reactions=200):
    return [post(1, index, 2000, reactions, comments=comments, hours=_audience_hours()) for index in range(40)]


def _organized_cohort():
    return [post(account, index, 2000, 30, hours=_audience_hours()) for account in range(2, 14) for index in range(40)]


def _waves(days: int, hour_utc=9):
    return [SynchronyEvent(UUID(int=1), "vk", UUID(int=10_000 + post_index), datetime(2026, 10, 10 + day, hour_utc, tzinfo=timezone.utc))
            for day in range(days) for post_index in range(12)]


def _kinds(found):
    return [item for item in found if item.kind == "organized_response" and item.account_id == UUID(int=1)]


def test_high_erv_with_comments_and_daytime_waves_is_organized_response():
    (finding,) = _kinds(findings(_organized_account() + _organized_cohort(), TODAY, synchrony=_waves(3)))
    assert finding.status == 1 and finding.metrics["ervRatio"] >= 2.5
    assert "накрут" not in summary(finding) and "бот" not in summary(finding)


def test_comments_alone_are_not_organized_response():
    assert not _kinds(findings(_organized_account() + _organized_cohort(), TODAY))


def test_night_waves_do_not_count_as_workday_waves():
    assert not _kinds(findings(_organized_account() + _organized_cohort(), TODAY, synchrony=_waves(3, hour_utc=23)))


def test_ordinary_erv_is_not_organized_response():
    assert not _kinds(findings(_organized_account(reactions=30) + _organized_cohort(), TODAY, synchrony=_waves(3)))


def test_same_shift_on_another_network_is_required_for_the_steady_status():
    (finding,) = _kinds(findings(_organized_account() + _organized_cohort(), TODAY, synchrony=_waves(3)))
    assert finding.status != 2


def _linked(account, index, spread):
    views = 500 * 2 ** (index % 6)
    return post(account, index, views, int(views * 0.02) if spread else 20 + (index * 7) % 13)


def test_views_growing_apart_from_reactions_are_a_weak_finding():
    posts = [_linked(1, index, False) for index in range(36)]
    posts += [_linked(account, index, True) for account in range(2, 20) for index in range(36)]
    (finding,) = [item for item in response_link_findings(posts, TODAY) if item.account_id == UUID(int=1)]
    assert finding.kind == "reaction_view_link" and finding.status == 1 and finding.metrics["correlation"] < 0.5


def test_too_few_posts_give_no_link_finding():
    posts = [_linked(1, index, False) for index in range(20)]
    posts += [_linked(account, index, True) for account in range(2, 20) for index in range(36)]
    assert not [item for item in response_link_findings(posts, TODAY) if item.account_id == UUID(int=1)]


def _wall(account, covered):
    result = []
    hour = int(datetime(2026, 10, 20, 12, tzinfo=timezone.utc).timestamp() // 3600)
    for index in range(40):
        surges = ((hour, 500, 0),) if index % 3 == 0 and index < covered else ()
        ledger = TailLedger(Point(DAY, 1000, 30), Point(4 * DAY, 2000, 60), Point(10 * DAY, 3000, 90), surges=surges)
        result.append(LedgerPost(UUID(int=account * 10_000 + index), UUID(int=account), "vk",
                                 datetime(2026, 10, 19, tzinfo=timezone.utc) - timedelta(hours=8 * index), False, ledger))
    return result


def test_a_wave_over_every_third_post_is_still_a_wave():
    (finding,) = [item for item in wave_findings(_wall(1, 33) + _wall(2, 0), TODAY) if item.account_id == UUID(int=1)]
    assert finding.metrics["viewsWithoutWaves"] < finding.metrics["viewsWithoutWaves"] + finding.metrics["views"]


def test_tail_ledger_v8_records_14_to_30d_far_tail_and_reads_v7():
    import json
    from anomaly_analysis.v2.domain import Metric, PostSeries
    from anomaly_analysis.v2.tail_ledger import VERSION, build_ledger

    published = datetime(2026, 9, 1, 9, tzinfo=timezone.utc)
    points = [(24 * HOUR, 1000, 30)]
    views, reactions = 1200, 40
    for day_age in range(4, 29):
        views += 10
        if 16 <= day_age <= 27:
            reactions += 3 if day_age < 24 else 4  # 8 * 3 + 4 * 4 = 40
        points.append((day_age * DAY, views, reactions))
    series = PostSeries(
        UUID(int=1), UUID(int=2), "max", published, False,
        tuple(published + timedelta(seconds=age) for age, _, _ in points),
        {Metric.VIEWS: tuple(v for _, v, _ in points), Metric.REACTIONS: tuple(r for _, _, r in points)},
    )
    ledger = build_ledger(series)
    assert VERSION == 8
    assert ledger.far_start is not None and ledger.far_end is not None
    assert ledger.far_start.age == 14 * DAY and ledger.far_end.age == 28 * DAY
    dv = ledger.far_end.views - ledger.far_start.views
    assert ledger.far_late == (dv, 40)
    far_growth_keys = [day for day in ledger.growth if day >= "2026-09-16"]
    assert far_growth_keys and sum(ledger.growth[day] for day in far_growth_keys) == 40
    assert any(day >= "2026-09-25" for day in ledger.covered)

    payload = ledger.payload()
    assert payload["v"] == 8 and "farStart" in payload and "farEnd" in payload
    assert ledger_from_payload(payload) == ledger

    # Compactness: omitting farStart/farEnd when None keeps average payload <= 500 bytes/post.
    young_points = points[:11]  # up to age 13d -> no far window
    young = PostSeries(
        UUID(int=3), UUID(int=2), "max", published, False,
        tuple(published + timedelta(seconds=age) for age, _, _ in young_points),
        {Metric.VIEWS: tuple(v for _, v, _ in young_points), Metric.REACTIONS: tuple(r for _, _, r in young_points)},
    )
    young_payload = build_ledger(young).payload()
    assert "farStart" not in young_payload and "farEnd" not in young_payload
    avg_bytes = (len(json.dumps(payload, separators=(",", ":")))
                 + len(json.dumps(young_payload, separators=(",", ":")))) / 2
    assert avg_bytes <= 500

    # Backward compatibility with v3..v7 payloads.
    for old_v in (3, 4, 5, 6, 7):
        legacy = {key: value for key, value in payload.items() if key not in ("farStart", "farEnd")}
        legacy["v"] = old_v
        if old_v < 7:
            legacy.pop("c72", None)
            legacy.pop("burst", None)
        if old_v < 4:
            legacy.pop("hours", None)
        restored = ledger_from_payload(legacy)
        assert restored is not None
        assert restored.far_start is None and restored.far_end is None and restored.far_late is None


def test_account_tail_detects_persistent_14_to_30d_far_tail():
    from anomaly_analysis.v2.account_tail import PostLedger, profiles, window_end

    computed_for = date(2026, 10, 5)
    end = window_end(computed_for)

    def make_posts(account: int, *, far_reactions: int, active_days_count: int = 8) -> list[PostLedger]:
        items = []
        # 26 daily posts across ages 4..29d; ages 17..29d have eligible 14-30d far windows.
        active_dates = {(end - timedelta(days=offset)).date().isoformat()
                        for offset in range(1, active_days_count * 2 + 1, 2)}
        for age in range(4, 30):
            published = end - timedelta(days=age)
            covered = tuple((published + timedelta(days=offset)).date().isoformat()
                            for offset in range(5, min(age, 30))
                            if published + timedelta(days=offset + 1) <= end)
            has_far = age >= 17
            far_start = Point(14 * DAY, 1200, 32) if has_far else None
            far_end = Point(min(age, 29) * DAY, 1300, 32 + far_reactions) if has_far else None
            growth = {day: 2 for day in covered if day in active_dates and (
                datetime.fromisoformat(day).date() >= (published + timedelta(days=14)).date()
            )}
            ledger = TailLedger(
                Point(DAY, 1000, 30), Point(4 * DAY, 1100, 31), Point(min(age, 14) * DAY, 1200, 32),
                covered=covered, growth=growth, far_start=far_start, far_end=far_end,
            )
            items.append(PostLedger(UUID(int=account * 1000 + age), UUID(int=account), "max", published, ledger))
        return items

    posts: list[PostLedger] = []
    accounts: dict[UUID, str] = {}
    for acc in range(1, 21):
        accounts[UUID(int=acc)] = "max"
        posts += make_posts(acc, far_reactions=1 + acc % 2, active_days_count=1)
    accounts[UUID(int=99)] = "max"
    posts += make_posts(99, far_reactions=30, active_days_count=8)

    result = {item.account_id: item for item in profiles(posts, accounts, computed_for)}
    assert all(result[UUID(int=acc)].status == 0 for acc in range(1, 21))

    target = result[UUID(int=99)]
    assert target.status == 2
    assert target.metrics["ratio"] < target.metrics["cohort"]["threshold"]
    far = target.metrics["farTail"]
    assert far["posts"] == 13 and far["lateReactions"] == 390 and far["lateViews"] == 1300
    assert far["ratio"] >= far["cohort"]["threshold"]
    assert far["farLateShare"] == round(390 / (13 * 62), 4)
    assert far["cohort"]["accounts"] == 21 and far["cohort"]["rank"] == 1.0
