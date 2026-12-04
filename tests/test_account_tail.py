"""Профиль позднего отклика аккаунта относительно аккаунтов площадки."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from uuid import UUID

from anomaly_analysis.v2.account_tail import PostLedger, profiles, window_end
from anomaly_analysis.v2.tail_ledger import DAY, Point, TailLedger

COMPUTED_FOR = date(2026, 9, 29)
END = window_end(COMPUTED_FOR)


def _post(account: int, index: int, age_days: float, *, early=(1000, 30), late=(200, 1), growth_days=()):
    published = END - timedelta(days=age_days)
    days = tuple((published + timedelta(days=offset)).date().isoformat() for offset in range(5, 14)
                 if published + timedelta(days=offset + 1) <= END)
    ledger = TailLedger(Point(DAY, *early), Point(4 * DAY, early[0] + 100, early[1] + 2),
                        Point(13 * DAY, early[0] + 100 + late[0], early[1] + 2 + late[1]), days,
                        {day: 1 for day in days if day in growth_days})
    return PostLedger(UUID(int=account * 1000 + index), UUID(int=account), "max", published, ledger)


def _account(account: int, *, late=(200, 1), posts=16, growth_days=()):
    # Посты раз в два с половиной дня: половина — «ранние», половина — «свежие».
    return [_post(account, index, 5 + 2.3 * index, late=late, growth_days=growth_days) for index in range(posts)]


def _cohort(size=20):
    posts, accounts = [], {}
    for account in range(1, size + 1):
        # Обычные аккаунты: поздняя доля — 10–25 % ранней (ранняя 3 %).
        posts += _account(account, late=(200, 1 + account % 4))
        accounts[UUID(int=account)] = "max"
    return posts, accounts


def _by_id(result):
    return {item.account_id: item for item in result}


def test_ordinary_accounts_are_not_marked_and_the_threshold_comes_from_other_accounts():
    posts, accounts = _cohort()
    result = _by_id(profiles(posts, accounts, COMPUTED_FOR))
    assert {item.status for item in result.values()} == {0}
    cohort = result[UUID(int=1)].metrics["cohort"]
    assert cohort["accounts"] == 20 and cohort["threshold"] >= 3 * cohort["median"] - 1e-3


def test_a_constant_late_addition_over_the_whole_history_is_not_absorbed():
    posts, accounts = _cohort()
    # Весь период — и ранние, и свежие посты — старые посты получают реакции
    # почти без новых просмотров. Собственная история здесь «такая всегда».
    all_days = {(END - timedelta(days=offset)).date().isoformat() for offset in range(1, 29)}
    posts += _account(99, late=(200, 30), growth_days=all_days)
    accounts[UUID(int=99)] = "max"
    profile = _by_id(profiles(posts, accounts, COMPUTED_FOR))[UUID(int=99)]
    assert profile.status == 2
    assert profile.metrics["ratio"] > 1 and profile.metrics["activeWeeks"] >= 2
    assert profile.metrics["cohort"]["rank"] == 1.0


def test_one_archive_session_is_unusual_but_not_persistent():
    posts, accounts = _cohort()
    one_day = {(END - timedelta(days=3)).date().isoformat()}
    posts += _account(98, late=(200, 30), growth_days=one_day)
    accounts[UUID(int=98)] = "max"
    profile = _by_id(profiles(posts, accounts, COMPUTED_FOR))[UUID(int=98)]
    assert profile.status == 1
    assert profile.metrics["activeDays"] <= 1


def test_a_handful_of_late_reactions_is_not_a_status():
    posts, accounts = _cohort()
    posts += _account(97, late=(5, 1), posts=10)
    accounts[UUID(int=97)] = "max"
    profile = _by_id(profiles(posts, accounts, COMPUTED_FOR))[UUID(int=97)]
    assert profile.metrics["lateReactions"] < 20 and profile.status == 0


def test_abstentions_have_reasons_instead_of_quiet_statuses():
    posts, accounts = _cohort(size=10)
    posts += _account(96, posts=3)
    accounts[UUID(int=96)] = "max"
    accounts[UUID(int=95)] = "vk"
    result = _by_id(profiles(posts, accounts, COMPUTED_FOR))
    assert result[UUID(int=96)].status is None and result[UUID(int=96)].abstain_reason == "few_posts"
    assert result[UUID(int=95)].abstain_reason == "few_posts"
    # Десять аккаунтов площадки — мало для сравнения.
    assert result[UUID(int=1)].abstain_reason == "small_cohort"
    assert result[UUID(int=1)].metrics["abstainText"]


def test_posts_outside_the_window_and_ledgers_without_endpoints_are_ignored():
    posts, accounts = _cohort()
    young = _post(1, 900, 2)
    old = _post(1, 901, 50)
    empty = PostLedger(UUID(int=902), UUID(int=1), "max", END - timedelta(days=10), TailLedger(None, None, None))
    before = _by_id(profiles(posts, accounts, COMPUTED_FOR))[UUID(int=1)].metrics
    after = _by_id(profiles(posts + [young, old, empty], accounts, COMPUTED_FOR))[UUID(int=1)].metrics
    assert after["posts"] == before["posts"]


def test_daily_breadth_is_described_with_its_denominator():
    posts, accounts = _cohort()
    day = (END - timedelta(days=6)).date().isoformat()
    posts += _account(94, late=(200, 30), growth_days={day})
    accounts[UUID(int=94)] = "max"
    metrics = _by_id(profiles(posts, accounts, COMPUTED_FOR))[UUID(int=94)].metrics
    [entry] = [item for item in metrics["days"] if item["day"] == day]
    assert entry["observed"] >= entry["active"] > 0 and entry["reactions"] == entry["active"]
    assert len(metrics["days"]) == 28 and metrics["windowEnd"] == (END - timedelta(days=1)).date().isoformat()
    assert isinstance(END, datetime)


def test_computed_for_is_the_moscow_date_of_as_of():
    from anomaly_analysis.account_tail_job import computed_for_from
    # 21:30 UTC 07.10 — уже 08.10 в Москве.
    assert computed_for_from("2026-10-07T21:30:00+00:00") == date(2026, 10, 8)


def test_nightly_job_writes_reach_findings_with_the_others():
    from datetime import timezone
    from types import SimpleNamespace
    from anomaly_analysis.account_tail_job import run_findings
    published = datetime(2026, 9, 10, 9, tzinfo=timezone.utc)
    levels = [{"publication_id": UUID(int=a * 1000 + i), "account_id": UUID(int=a), "platform": "vk",
               "published_at": published + timedelta(hours=7 * i), "level": 3 if (a == 1 and i % 2) else 0,
               "patterns": [9, 14] if (a == 1 and i % 2) else [], "view_pack": False}
              for a in range(1, 12) for i in range(60)]
    written = {}
    store = SimpleNamespace(
        read_finding_ledgers=lambda start, end: [], read_late_members=lambda accounts, start, end: {},
        read_latest_subscribers=lambda accounts, since: {}, read_synchrony_events=lambda start, end: [], read_post_levels=lambda start, end: levels,
        write_account_findings=lambda found, version: written.update(found=found, version=version),
        write_view_discounts=lambda discounts: written.update(discounts=discounts),
        write_account_reaction_discounts=lambda discounts: written.update(reaction_discounts=discounts))
    run_findings(store, date(2026, 10, 8))
    assert written["version"] == "account-findings-v8"
    (finding,) = [item for item in written["found"] if item.kind == "level3_share"]
    assert finding.account_id == UUID(int=1) and finding.metrics["summary"]


def test_nightly_job_does_not_publish_the_unconfirmed_rhythm_finding(monkeypatch):
    # «Без суточного ритма» на реальных данных не подтвердилась (VALIDATION.md):
    # ночное задание её не считает.
    from types import SimpleNamespace
    from anomaly_analysis import account_tail_job
    from anomaly_analysis.v2 import reach_findings
    called = []
    monkeypatch.setattr(reach_findings, "flat_day_findings", lambda *a, **k: called.append(1) or [])
    store = SimpleNamespace(
        read_finding_ledgers=lambda start, end: [], read_late_members=lambda accounts, start, end: {},
        read_latest_subscribers=lambda accounts, since: {}, read_synchrony_events=lambda start, end: [], read_post_levels=lambda start, end: [],
        write_account_findings=lambda found, version: None, write_view_discounts=lambda discounts: None,
        write_account_reaction_discounts=lambda discounts: None)
    account_tail_job.run_findings(store, date(2026, 10, 8))
    assert called == []


def test_far_tail_one_day_spike_is_unusual_not_persistent_and_small_far_cohort_does_not_abstain():
    def far_post(account: int, age: int, *, far_reactions: int, growth_days=()) -> PostLedger:
        published = END - timedelta(days=age)
        covered = tuple((published + timedelta(days=offset)).date().isoformat()
                        for offset in range(5, min(age, 30))
                        if published + timedelta(days=offset + 1) <= END)
        has_far = age >= 17
        ledger = TailLedger(
            Point(DAY, 1000, 30), Point(4 * DAY, 1100, 31), Point(min(age, 14) * DAY, 1200, 32),
            covered=covered, growth={day: 2 for day in covered if day in growth_days},
            far_start=Point(14 * DAY, 1200, 32) if has_far else None,
            far_end=Point(min(age, 29) * DAY, 1300, 32 + far_reactions) if has_far else None,
        )
        return PostLedger(UUID(int=account * 1000 + age), UUID(int=account), "max", published, ledger)

    # 20 cohort accounts have eligible 14-30d ledgers; account 98 has one far-tail archive day -> status 1.
    posts, accounts = [], {}
    for acc in range(1, 21):
        accounts[UUID(int=acc)] = "max"
        posts += [far_post(acc, age, far_reactions=1 + acc % 2) for age in range(4, 30)]
    one_day = {(END - timedelta(days=2)).date().isoformat()}
    accounts[UUID(int=98)] = "max"
    posts += [far_post(98, age, far_reactions=30, growth_days=one_day) for age in range(4, 30)]
    result = _by_id(profiles(posts, accounts, COMPUTED_FOR))
    assert result[UUID(int=98)].status == 1

    # When fewer than MIN_COHORT accounts have 14-30d ledgers, 4-14d still evaluates cleanly with farTail cohort=None.
    small_far_posts, small_far_accounts = _cohort(size=16)
    small_far_posts += [far_post(1, age, far_reactions=40, growth_days=one_day) for age in range(18, 28)]
    small_res = _by_id(profiles(small_far_posts, small_far_accounts, COMPUTED_FOR))
    assert small_res[UUID(int=1)].abstain_reason is None
    assert small_res[UUID(int=1)].metrics["farTail"]["cohort"] is None

    # A post rounded only in 14-30d (far_rounded=True, rounded=False) still counts in roundedPosts.
    rounded_far = PostLedger(
        UUID(int=777), UUID(int=2), "max", END - timedelta(days=20),
        TailLedger(Point(DAY, 400, 10), Point(4 * DAY, 500, 12), Point(14 * DAY, 650, 13),
                   rounded=False, far_start=Point(14 * DAY, 650, 13), far_end=Point(20 * DAY, 1200, 15),
                   far_rounded=True),
    )
    rounded_res = _by_id(profiles(small_far_posts + [rounded_far], small_far_accounts, COMPUTED_FOR))
    assert rounded_res[UUID(int=2)].metrics["roundedPosts"] == 1


def test_nightly_job_writes_account_reaction_discounts_for_status2_findings():
    from datetime import timezone
    from types import SimpleNamespace
    from anomaly_analysis.account_tail_job import run_findings
    from anomaly_analysis.v2.account_tail import AccountTailProfile

    computed_for = date(2026, 10, 8)
    published_base = datetime(2026, 9, 10, 9, tzinfo=timezone.utc)
    rows = []
    for index in range(20):
        ledger = TailLedger(
            Point(DAY, 600, 64), None, None,
            marks={"h2": Point(2 * 3600, 200, 60), "h24": Point(DAY, 600, 64)},
        )
        rows.append({
            "publication_id": UUID(int=1000 + index),
            "account_id": UUID(int=1),
            "platform": "max",
            "institution_id": None,
            "published_at": published_base + timedelta(days=1, hours=24 * index),
            "is_repost": False,
            "publication_type": "post",
            "tail_ledger": ledger.payload(),
        })
    written = {}
    store = SimpleNamespace(
        read_finding_ledgers=lambda start, end: rows,
        read_late_members=lambda accounts, start, end: {},
        read_latest_subscribers=lambda accounts, since: {},
        read_synchrony_events=lambda start, end: [],
        read_post_levels=lambda start, end: [],
        write_account_findings=lambda found, version: written.update(found=found),
        write_view_discounts=lambda discounts: written.update(view_discounts=discounts),
        write_account_reaction_discounts=lambda discounts: written.update(reaction_discounts=discounts),
    )
    profiles_list = [AccountTailProfile(UUID(int=1), "max", computed_for, 0, None, {"cohort": {"median": 0.2}})]
    run_findings(store, computed_for, profiles_list)
    assert all(val is None for val in written["view_discounts"].values())
    assert len(written["reaction_discounts"]) == 20
    assert all(val == 58 for val in written["reaction_discounts"].values())
