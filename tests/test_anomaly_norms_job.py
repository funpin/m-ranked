"""Ночной пересчёт норм без базы: отбор чистых постов, эталон, дрейф, первый запуск."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import UUID

from anomaly_analysis.norms_job import NormJob, absolutely_clean, is_clean, load_reference
from anomaly_analysis.v2.domain import Level, Metric, PostSeries
from anomaly_analysis.v2.norms import NormStatus, raw_account_norm
from anomaly_analysis.v2.series import CollectionCadence, prepare
from anomaly_analysis.v2.reference import background
from anomaly_reference.mature_norms import synthetic_cases

CADENCE = CollectionCadence()
NOW = datetime(2026, 4, 1, tzinfo=timezone.utc)


class FakeStore:
    def __init__(self, series, levels=None, previous=None):
        self.series = {item.publication_id: item for item in series}
        self.levels = levels or {}
        self.previous = previous
        self.written = []

    def norm_candidates(self, since, until):
        rows = [{"publication_id": item.publication_id, "published_at": item.published_at,
                 "account_id": item.account_id, "platform": item.platform,
                 "level": self.levels.get(item.publication_id, (0, []))[0],
                 "signals": self.levels.get(item.publication_id, (0, []))[1]} for item in self.series.values()]
        return sorted(rows, key=lambda row: (row["platform"], str(row["account_id"]), row["published_at"]))

    def read_series(self, targets, kinds_for=None):
        return {target.publication_id: self.series[target.publication_id] for target in targets}

    def latest_accepted_norm_version(self):
        return None if self.previous is None else 1

    def read_norms(self, version, platform):
        return self.previous.get(platform) if self.previous else None

    def write_norm_version(self, model, status, norms, *, reference_failures=(), drift=None, previous_version_id=None):
        self.written.append({"status": status, "norms": {item.platform.platform: item for item in norms},
                             "failures": list(reference_failures), "drift": drift})
        return len(self.written)


def _background():
    return [item for platform in ("telegram", "vk", "max", "rutube")
            for items in background(platform).values() for item in items]


def test_clean_selection_rules():
    assert is_clean(0, []) and is_clean(1, [{"pattern": 10}])
    assert not is_clean(2, []) and not is_clean(1, [{"pattern": 9}])
    linear = synthetic_cases()["p01_linear_feed_vk"].subject
    organic = synthetic_cases()["honest_organic_vk"].subject
    assert not absolutely_clean(prepare(linear, linear.observed_at[-1], CADENCE))
    assert absolutely_clean(prepare(organic, organic.observed_at[-1], CADENCE))


def test_reference_is_loaded_with_its_expectations():
    # Без каталогов выгрузки задание берёт только синтетику, и вся она размечена.
    assert load_reference("") == []
    assert all(case.expected_min_level is not None for case in synthetic_cases().values())


def test_mature_norms_pass_the_reference_and_exclude_pumped_and_flagged_posts():
    reference = list(synthetic_cases().values())
    organic = _background()
    pumped = synthetic_cases()["p01_linear_feed_vk"].subject
    flagged = replace(organic[0], publication_id=UUID(int=77))
    store = FakeStore(organic + [pumped, flagged], levels={flagged.publication_id: (2, [])})
    version, status = NormJob(store, CADENCE, reference, clock=lambda: NOW).run()
    assert version == 1 and status is NormStatus.ACCEPTED, store.written[0]["failures"]
    norms = store.written[0]["norms"]
    # Подача ВК и пост уровня 2 в норму не попали: постов ровно столько, сколько органики.
    assert norms["vk"].platform.posts == sum(item.platform == "vk" for item in organic)
    assert norms["telegram"].platform.posts == sum(item.platform == "telegram" for item in organic)


def test_first_run_on_empty_history_gives_a_young_norm_that_is_still_accepted():
    store = FakeStore([])
    _, status = NormJob(store, CADENCE, list(synthetic_cases().values()), clock=lambda: NOW).run()
    assert status is NormStatus.ACCEPTED
    assert all(norm.platform.young for norm in store.written[0]["norms"].values())


def test_a_norm_that_hides_the_reference_is_rejected():
    reference = [replace(case, expected_min_level=Level.ARTIFICIAL_ACTIVITY_SIGNS)
                 for case in synthetic_cases().values() if case.case_id == "p09_burst_plateau_telegram"]
    store = FakeStore(_background())
    _, status = NormJob(store, CADENCE, reference, clock=lambda: NOW).run()
    assert status is NormStatus.REJECTED
    assert store.written[0]["failures"] == ["telegram:p09_burst_plateau_telegram"]


def test_sharp_shift_keeps_that_platform_on_its_accepted_norm_and_accepts_the_rest(monkeypatch):
    # Синтетический фон мал: его клетки ниже порога надёжности сдвига. Здесь
    # проверяется перенос площадки, не отсечка клеток.
    monkeypatch.setattr("anomaly_analysis.v2.norms.DRIFT_MIN_CONFIDENCE", 0.0)
    organic = _background()
    first = FakeStore(organic)
    NormJob(first, CADENCE, [], clock=lambda: NOW).run()
    # Предыдущая принятая норма ВК считалась по аккаунтам с вдесятеро большей вовлечённостью.
    shifted = [replace(item, values={metric: tuple(None if value is None else value * (10 if metric.value != "views" else 1)
                                                   for value in column)
                                     for metric, column in item.values.items()})
               if item.platform == "vk" else item for item in organic]
    previous = FakeStore(shifted)
    NormJob(previous, CADENCE, [], clock=lambda: NOW).run()
    store = FakeStore(organic, previous=previous.written[0]["norms"])
    _, status = NormJob(store, CADENCE, [], clock=lambda: NOW).run()
    written = store.written[0]
    assert status is NormStatus.ACCEPTED, written["failures"]
    assert written["drift"]["vk"]["shift_mads"] > 1 and written["drift"]["vk"]["carried"] is True
    # ВК остаётся на прежней принятой норме, Telegram берёт свежую.
    assert written["norms"]["vk"] is previous.written[0]["norms"]["vk"]
    assert written["norms"]["telegram"] is not previous.written[0]["norms"]["telegram"]
    assert "carried" not in written["drift"]["telegram"]
    assert first.written[0]["status"] is NormStatus.ACCEPTED


def test_series_reach_the_norm_batch_by_batch_and_are_not_kept_for_the_whole_account(monkeypatch):
    # 25.10 задание держало все подготовленные ряды крупного аккаунта разом,
    # упёрлось в MemoryMax и перестало укладываться в таймаут. Норма должна
    # получать ряды по мере чтения: к первому ряду прочитана одна пачка.
    monkeypatch.setattr("anomaly_analysis.norms_job.SERIES_BATCH", 4)
    posts = [item for items in background("vk", accounts=1, posts=12).values() for item in items]
    store = FakeStore(posts)
    reads = []
    original = store.read_series
    store.read_series = lambda targets, kinds_for=None: reads.append(len(targets)) or original(targets, kinds_for)
    seen = []
    real = raw_account_norm

    def recording(platform, account, items, **kwargs):
        def watched():
            for item in items:
                seen.append(len(reads))
                yield item
        return real(platform, account, watched(), **kwargs)

    monkeypatch.setattr("anomaly_analysis.norms_job.raw_account_norm", recording)
    NormJob(store, CADENCE, [], clock=lambda: NOW).run()
    assert reads == [4, 4, 4]
    assert seen and seen[0] == 1 and seen[-1] == 3
    # Тот же набор рядов списком даёт ту же норму: поток меняет только память.
    assert real("vk", posts[0].account_id, (prepare(item, item.observed_at[-1], CADENCE) for item in posts)) == \
        real("vk", posts[0].account_id, [prepare(item, item.observed_at[-1], CADENCE) for item in posts])


def test_absolute_patterns_matches_all_absolute_detectors():
    from anomaly_analysis import norms_job
    from anomaly_analysis.v2 import detectors

    expected = frozenset({1, 6, 7, 8, 9, 13, 14, 15, 16, 17, 18, 19, 20, 21})
    assert detectors.ABSOLUTE_PATTERNS == expected
    assert detectors.ABSOLUTE_PATTERNS == frozenset(detector.PATTERN for detector in detectors.ABSOLUTE_DETECTORS)
    assert norms_job.ABSOLUTE_PATTERNS is detectors.ABSOLUTE_PATTERNS


def test_is_clean_rejects_weak_signals_from_patterns_14_to_21():
    for pattern in (14, 15, 16, 17, 18, 19, 20, 21):
        assert not is_clean(1, [{"pattern": pattern}])
        assert not is_clean(0, [{"pattern": pattern}])
    for pattern in (2, 4, 5, 10):
        assert is_clean(1, [{"pattern": pattern}])


def _night_msk_flat_post(account_id: UUID, pub_id: UUID) -> PostSeries:
    # 01:00-11:00 MSK flat feed: night for MSK (offset=0 -> flagged), daytime for +6 (clean).
    published = datetime(2026, 3, 25, 9, 0, tzinfo=timezone.utc)
    observed, views, likes = [], [], []
    v = r = 0.0
    for minute in range(5, 60 * 60 + 1, 5):
        hour = (minute - 1) // 60
        rate = 200 if hour < 6 else (30 if hour < 13 else (150 if hour < 23 else 75))
        v += rate * 5 / 60
        r += rate * 0.03 * 5 / 60
        observed.append(published + timedelta(minutes=minute))
        views.append(int(v))
        likes.append(int(r))
    return PostSeries(
        pub_id,
        account_id,
        "vk",
        published,
        False,
        tuple(observed),
        {Metric.VIEWS: tuple(views), Metric.REACTIONS: tuple(likes)},
    )


def test_norms_job_passes_audience_offset_and_isolates_mechanical_accounts():
    class _Store(FakeStore):
        def __init__(self, series, offsets, status2_kinds, organized):
            super().__init__(series)
            self._offsets = dict(offsets)
            self._status2_kinds = dict(status2_kinds)
            self._organized = frozenset(organized)
            self.offset_calls = []

        def read_audience_offsets(self, accounts, *, as_of=None):
            self.offset_calls.append((list(accounts), as_of))
            return {acc: self._offsets[acc] for acc in accounts if acc in self._offsets}

        def read_mechanical_finding_accounts(self):
            return self._status2_kinds, self._organized

    by_account = background("vk", accounts=5, posts=22)
    acc_sib, acc_msk, acc_bot, acc_org_only, acc_org_bot = list(by_account.keys())
    series = [item for items in by_account.values() for item in items]
    # Add identical 01:00-11:00 MSK flat post to both Siberian (+6) and Moscow (0) accounts.
    series.append(_night_msk_flat_post(acc_sib, UUID(int=9001)))
    series.append(_night_msk_flat_post(acc_msk, UUID(int=9002)))

    store = _Store(
        series,
        offsets={acc_sib: 6, acc_msk: 0},
        status2_kinds={
            acc_bot: frozenset({"late_engagement", "regular_reactions"}),
            acc_org_only: frozenset({"synchronous_waves", "early_response", "engagement_shift"}),
            acc_org_bot: frozenset({"synchronous_waves", "night_reactions"}),
        },
        organized={acc_org_only, acc_org_bot},
    )
    version, status = NormJob(store, CADENCE, [], clock=lambda: NOW).run()
    assert version == 1 and status is NormStatus.ACCEPTED
    assert len(store.offset_calls) == 1
    assert set(store.offset_calls[0][0]) == {acc_sib, acc_msk, acc_bot, acc_org_only, acc_org_bot}
    assert store.offset_calls[0][1] == NOW

    vk_norm = store.written[0]["norms"]["vk"]
    # Siberian account keeps the daytime post (23), Moscow account drops it (22), org_only keeps all 22.
    assert vk_norm.accounts[acc_sib].posts == 23
    assert vk_norm.accounts[acc_msk].posts == 22
    assert vk_norm.accounts[acc_org_only].posts == 22
    # Mechanical accounts (without organized_response, or with non-exempt bot finding) are isolated.
    assert acc_bot not in vk_norm.accounts
    assert acc_org_bot not in vk_norm.accounts
    assert vk_norm.for_account(acc_bot) == vk_norm.platform
    assert vk_norm.for_account(acc_org_bot) == vk_norm.platform
    assert vk_norm.platform.posts == 23 + 22 + 22
