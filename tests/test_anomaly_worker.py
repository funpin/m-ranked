"""Работник v2 на поддельном хранилище: пачка, отсрочка, ошибки, нормы, догонка, метрики."""
from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Mapping
from uuid import UUID

from anomaly_analysis.metrics import write_textfile
from anomaly_analysis.v2.domain import Level
from anomaly_analysis.v2.schedule import ScheduleConfig
from anomaly_analysis.v2.series import CollectionCadence
from anomaly_analysis.v2.tail_ledger import VERSION as TAIL_LEDGER_VERSION
from anomaly_analysis.v2.store import DueRow, Progress, QueueState
from anomaly_analysis.v2.worker import final_analysis_days, Worker
from anomaly_reference.mature_norms import synthetic_cases


class FakeStore:
    def __init__(self, series, due, *, norm_version=None, norm_floor=None, lag=0.0):
        self.series = series
        self.due = list(due)
        self.norm_version = norm_version
        # Самая старая норма, вывод по которой ещё не перепроверяется.
        self.norm_floor = norm_version if norm_floor is None else norm_floor
        self.lag = lag
        self.floor_requests: list = []
        self.written, self.postponed, self.rechecks = [], [], []
        self.series_reads: list = []
        self.kinds_requests: list = []
        self.progress_enabled = True
        self.analysis_policy = None

    def read_runtime_policy(self, name):
        return self.analysis_policy if name == "analysis" else None

    def seed_new(self, now, window, limit):
        return 0

    def latest_accepted_norm_version(self):
        return self.norm_version

    def read_norms(self, version, platform):
        return None

    def norm_recheck_floor(self, accepted_after):
        self.floor_requests.append(accepted_after)
        return self.norm_floor

    def schedule_norm_recheck(self, version, floor, now, window):
        self.rechecks.append((version, floor))
        return 0

    def queue_state(self, now, fresh_since):
        due = [row for row in self.due if row.next_due_at <= now]
        fresh = [row for row in due if row.published_at >= fresh_since]
        return QueueState(self.lag, len(due), min(self.lag, 60.0) if fresh else 0.0, len(fresh))

    def claim_due(self, now, limit):
        taken = [row for row in self.due if row.next_due_at <= now][:limit]
        return sorted(taken, key=lambda row: row.published_at, reverse=True)

    def read_progress(self, rows):
        # Считается из тех же рядов, что читает read_series, — как в базе.
        if not self.progress_enabled:
            return {}
        found = {}
        for row in rows:
            subject = self.series.get(row.publication_id)
            if subject is None:
                continue
            new = [at for at in subject.observed_at if at > row.last_point_observed_at]
            found[row.publication_id] = Progress(subject.platform, len(new), new[0] if new else None,
                                                 subject.observed_at[-1] if subject.observed_at else None)
        return found

    def read_series(self, targets, kinds_for=None):
        self.series_reads.extend(target.publication_id for target in targets)
        self.kinds_requests.append(None if kinds_for is None else set(kinds_for))
        return {target.publication_id: self.series[target.publication_id]
                for target in targets if target.publication_id in self.series}

    def read_activity(self, accounts, since, until, published_since):
        return {}


    def read_audience_offsets(self, accounts):
        return {}

    def read_subscribers(self, accounts, since, until):
        return {}

    def write_states(self, writes):
        self.written.extend(writes)
        # Выполненный анализ снимает пост с очереди до нового срока, как в базе.
        for write in writes:
            self.due = [replace(row, next_due_at=write.next_due_at, analyzed_at=write.analyzed_at,
                                last_point_observed_at=write.last_point_observed_at or row.last_point_observed_at)
                        if row.publication_id == write.publication_id else row for row in self.due]
        # Замороженный пост в очередь больше не попадает — так работает индекс NOT frozen.
        frozen = {write.publication_id for write in writes if write.frozen}
        self.due = [row for row in self.due if row.publication_id not in frozen]
        return sum(write.verdict is not None and write.verdict.level > 0 for write in writes)

    def postpone(self, items):
        self.postponed.extend(items)
        for publication_id, due in items:
            self.due = [replace(row, next_due_at=due) if row.publication_id == publication_id else row
                        for row in self.due]


def _row(series, due_at):
    return DueRow(series.publication_id, series.published_at, due_at, None, None, None, 0, ())


def _cut(series, until):
    """Ряд, оборванный на моменте `until`: выровненные с замерами поля режутся вместе."""
    size = sum(at <= until for at in series.observed_at)
    total = len(series.observed_at)

    def cut(value):
        if isinstance(value, tuple) and len(value) == total:
            return value[:size]
        if isinstance(value, Mapping):
            return {key: cut(item) for key, item in value.items()}
        return value
    return replace(series, **{name: cut(getattr(series, name)) for name in
                              ("observed_at", "values", "qualities", "interval_uncertain",
                               "reaction_breakdowns", "reaction_kinds")})


def _worker(store, now):
    return Worker(store, ScheduleConfig(), CollectionCadence(), clock=lambda: now)


def test_a_batch_is_analyzed_and_errors_stay_with_their_post():
    cases = synthetic_cases()
    linear = cases["p01_linear_feed_vk"].subject
    organic = cases["honest_organic_max"].subject
    now = linear.observed_at[-1]
    missing = UUID(int=404)
    store = FakeStore({linear.publication_id: linear, organic.publication_id: organic}, [
        _row(linear, now), _row(organic, now),
        DueRow(missing, now - timedelta(days=1), now, None, None, None, 2, ()),
    ])
    assert _worker(store, now).run_once() == 3
    by_id = {write.publication_id: write for write in store.written}
    assert by_id[linear.publication_id].verdict.level >= Level.PRONOUNCED_ANOMALY
    assert by_id[organic.publication_id].verdict.level == Level.NONE
    failed = by_id[missing]
    assert failed.error_code == "series_unavailable" and failed.next_due_at == now + timedelta(minutes=4)


def test_without_three_new_points_the_post_is_only_postponed():
    subject = synthetic_cases()["honest_organic_vk"].subject
    now = subject.observed_at[-1]
    row = DueRow(subject.publication_id, subject.published_at, now, now - timedelta(hours=1),
                 subject.observed_at[-2], None, 0, ())
    store = FakeStore({subject.publication_id: subject}, [row])
    _worker(store, now).run_once()
    assert not store.written and store.postponed and store.postponed[0][1] > now
    # Отложен без чтения ряда: новых точек мало видно и без него.
    assert store.series_reads == []


def test_postponing_without_the_series_decides_exactly_like_the_series():
    cases = synthetic_cases()
    rows, series = [], {}
    for name in ("honest_organic_vk", "honest_organic_telegram", "p01_linear_feed_vk", "honest_organic_max"):
        subject = cases[name].subject
        series[subject.publication_id] = subject
        points = subject.observed_at
        now = points[-1] + timedelta(minutes=20)
        # Прошлая точка: последняя, предпоследняя, три назад и далеко в прошлом —
        # от «новых точек нет» до «пора анализировать» и «сбор возобновился».
        for index, back in enumerate((1, 2, 4, len(points) // 2)):
            rows.append(DueRow(UUID(int=len(rows) + 1), subject.published_at, now, now - timedelta(hours=2),
                               points[-back], None, 0, ()))
            series[rows[-1].publication_id] = replace(subject, publication_id=rows[-1].publication_id)
    outcomes = []
    for enabled in (True, False):
        for row in rows:
            store = FakeStore(series, [row])
            store.progress_enabled = enabled
            _worker(store, row.next_due_at).run_once()
            outcomes.append((row.publication_id, tuple(store.postponed),
                             tuple((write.next_due_at, write.reason) for write in store.written)))
    half = len(outcomes) // 2
    assert outcomes[:half] == outcomes[half:]
    assert any(item[1] for item in outcomes[:half]) and any(item[2] for item in outcomes[:half])


def test_a_long_silent_series_is_probed_at_the_analysis_interval_not_every_collection_step():
    # Сбор поста давно молчит: каждая проба — перезапись широкой строки
    # состояния, поэтому проба отступает до интервала анализа его возраста.
    from anomaly_analysis.v2.schedule import interval
    full = synthetic_cases()["honest_organic_telegram"].subject
    # Сбор оборвался на восьмые сутки поста, анализ идёт двое суток спустя.
    subject = _cut(full, full.published_at + timedelta(days=8))
    now = subject.observed_at[-1] + timedelta(days=2)
    expected = now + timedelta(seconds=interval(ScheduleConfig(), subject.platform,
                                                (now - subject.published_at).total_seconds()))
    assert expected - now > timedelta(seconds=ScheduleConfig().stale_probe_seconds)
    for enabled in (True, False):
        row = DueRow(subject.publication_id, subject.published_at, now, now - timedelta(hours=3),
                     subject.observed_at[-1], None, 0, ())
        store = FakeStore({subject.publication_id: subject}, [row])
        store.progress_enabled = enabled
        _worker(store, now).run_once()
        assert not store.written and store.postponed == [(subject.publication_id, expected)]


def test_catch_up_analyzes_each_overdue_post_once():
    subject = synthetic_cases()["honest_organic_telegram"].subject
    now = subject.published_at + timedelta(days=12)
    # Пост просрочен на трое суток простоя: один анализ сейчас, повторов нет.
    store = FakeStore({subject.publication_id: subject}, [_row(subject, now - timedelta(days=3))])
    worker = _worker(store, now)
    worker.run_once()
    worker.run_once()
    assert len(store.written) == 1 and store.written[0].next_due_at == now + timedelta(hours=3)


def test_end_of_window_freezes_and_a_new_norm_triggers_a_recheck(tmp_path):
    subject = synthetic_cases()["honest_organic_rutube"].subject
    now = subject.published_at + timedelta(days=31)
    store = FakeStore({subject.publication_id: subject}, [_row(subject, now)], norm_version=7)
    worker = _worker(store, now)
    path = tmp_path / "anomaly.prom"
    worker.publish = lambda metrics: write_textfile(path, metrics.samples())
    worker.run_once()
    assert store.written[0].frozen and store.written[0].reason == "final"
    assert store.rechecks == [(7, 7)] and store.written[0].norm_version_id == 7
    worker.run_once()
    assert store.rechecks == [(7, 7)]
    text = path.read_text()
    assert 'mranked_anomaly_analyses_total{outcome="frozen"} 1' in text
    assert "mranked_anomaly_norm_version 7" in text and "mranked_anomaly_last_completion_unixtime" in text


def test_72h_reference_checkpoint_runs_once_without_new_measurements():
    from datetime import datetime, timezone
    from anomaly_analysis.v2.domain import Metric, PostSeries
    from anomaly_analysis.v2.mature_reference import bundled_reference
    reference=bundled_reference();published=datetime(2026,9,21,tzinfo=timezone.utc)
    subject=PostSeries(UUID(int=888),next(iter(reference.account_counts)),"max",published,False,
        (published+timedelta(hours=24),published+timedelta(hours=70)),
        {Metric.VIEWS:(100,10000000),Metric.REACTIONS:(10,100000)})
    now=published+timedelta(hours=73)
    row=DueRow(subject.publication_id,published,now,published+timedelta(hours=71),
               subject.observed_at[-1],None,0,())
    store=FakeStore({subject.publication_id:subject},[row])
    worker=_worker(store,now);worker.run_once()
    assert len(store.written)==1 and store.written[0].reason=="reference_checkpoint"
    assert {11,12}<={s.pattern for s in store.written[0].verdict.signs}
    worker.clock=lambda:now+timedelta(hours=2);worker.run_once()
    assert len(store.written)==1 and len(store.series_reads)==1


def test_reference_scope_and_expiry_are_exported_for_operator_review():
    from anomaly_analysis.v2.mature_reference import bundled_reference
    reference=bundled_reference()
    worker=_worker(FakeStore({},[]),reference.available_at)
    metrics={name:value for name,_,_,value in worker.metrics.samples()}
    assert metrics["reference_accounts"]==len(reference.account_counts)
    assert metrics["reference_expires_at_unixtime"]==reference.expires_at.timestamp()


def test_reference_rollback_disables_the_model_without_changing_quality_processing():
    from anomaly_analysis.v2.worker import WorkerConfig
    from anomaly_analysis.v2.mature_reference import bundled_reference
    reference=bundled_reference()
    worker=Worker(FakeStore({},[]),ScheduleConfig(),CollectionCadence(),
                  WorkerConfig(mature_reference_enabled=False),clock=lambda:reference.available_at)
    assert worker.reference is None and worker.metrics.reference_accounts==0
    worker.run_once()


def test_a_post_without_a_current_tail_ledger_is_analyzed_once_even_without_new_points():
    subject = synthetic_cases()["p13_late_engagement_max"].subject
    now = subject.observed_at[-1]
    row = DueRow(subject.publication_id, subject.published_at, now, now - timedelta(hours=1),
                 subject.observed_at[-2], None, 0, (), None)
    store = FakeStore({subject.publication_id: subject}, [row])
    _worker(store, now).run_once()
    [write] = store.written
    assert write.reason == "tail_ledger"
    assert write.tail_ledger["v"] == TAIL_LEDGER_VERSION and write.tail_ledger["marks"]["h24"] and write.tail_ledger["start"] and write.tail_ledger["growth"]
    assert 13 in {sign.pattern for sign in write.verdict.signs}



def test_panel_final_analysis_age_replaces_the_environment_window():
    subject = synthetic_cases()["honest_organic_rutube"].subject
    now = subject.published_at + timedelta(days=21)
    store = FakeStore({subject.publication_id: subject}, [_row(subject, now)])
    store.analysis_policy = {"finalAnalysisDays": 20}
    worker = _worker(store, now)
    worker.run_once()
    # Окружение — 30 суток, панель — 20: пост 21 суток получает финальный анализ.
    assert worker.schedule.track_post_for_hours == 480
    assert store.written[0].frozen and store.written[0].reason == "final"


def test_an_invalid_or_empty_analysis_policy_keeps_the_environment_value():
    assert final_analysis_days({"finalAnalysisDays": 20}) == 20
    for policy in (None, {}, {"finalAnalysisDays": None}, {"finalAnalysisDays": True},
                   {"finalAnalysisDays": "20"}, {"finalAnalysisDays": 1}):
        assert final_analysis_days(policy) is None


def test_reaction_kinds_are_read_at_age_milestones_only():
    from datetime import datetime, timezone
    from anomaly_analysis.v2.worker import kinds_due
    published = datetime(2026, 10, 7, 8, 15, tzinfo=timezone.utc)
    row = DueRow(UUID(int=1), published, published, None, None, None, 0, ())
    assert kinds_due(row, published + timedelta(minutes=20))
    # 2ч45м → 3ч15м пересекает отметку трёх часов; 3ч15м → 3ч30м — нет.
    assert kinds_due(replace(row, analyzed_at=published + timedelta(hours=2.75)), published + timedelta(hours=3.25))
    assert not kinds_due(replace(row, analyzed_at=published + timedelta(hours=3.25)), published + timedelta(hours=3.5))
    assert not kinds_due(replace(row, analyzed_at=published + timedelta(hours=30)), published + timedelta(hours=33))


def test_a_stream_sign_is_carried_while_kinds_are_not_read():
    from datetime import datetime, timezone
    from anomaly_analysis.v2.domain import Family, Interval, Metric, Sign
    from anomaly_analysis.v2.levels import sign_payload
    from anomaly_analysis.v2.worker import _carried
    at = datetime(2026, 10, 7, 9, tzinfo=timezone.utc)
    payload = sign_payload(Sign(17, Family.COMPOSITION, Metric.REACTIONS, .75, Interval(at, at + timedelta(hours=2)),
                                timedelta(hours=2), "поток"))
    row = DueRow(UUID(int=1), at, at, at, at, None, 0, (payload,))
    assert _carried(row, at - timedelta(days=1)) == ()
    (sign,) = _carried(row, at - timedelta(days=1), stream=True)
    assert sign.pattern == 17 and sign.family is Family.COMPOSITION


def _waiting_row(subject, now, norm_version_id):
    """Пост, у которого с прошлого анализа одна новая точка: по расписанию он ждёт."""
    return DueRow(subject.publication_id, subject.published_at, now, now - timedelta(hours=1),
                  subject.observed_at[-2], norm_version_id, 0, ())


def test_a_new_norm_does_not_force_reanalysis_of_a_recent_verdict():
    # 20.11.2026: каждая ночная норма ставила на полный анализ все ~48 тыс.
    # незамороженных постов. Вывод по норме моложе недели остаётся до
    # очередного анализа, пост ждёт новых замеров как обычно — без чтения ряда.
    subject = synthetic_cases()["honest_organic_vk"].subject
    now = subject.observed_at[-1]
    store = FakeStore({subject.publication_id: subject}, [_waiting_row(subject, now, 6)],
                      norm_version=7, norm_floor=5)
    _worker(store, now).run_once()
    assert not store.written and store.postponed and store.series_reads == []
    assert store.rechecks == [(7, 5)]
    assert store.floor_requests == [now - timedelta(seconds=ScheduleConfig().norm_recheck_after_seconds)]


def test_a_verdict_by_a_norm_older_than_the_floor_is_rechecked():
    subject = synthetic_cases()["honest_organic_vk"].subject
    now = subject.observed_at[-1]
    for version in (4, None, 8):  # старше границы, без нормы, неизвестная (новее принятой)
        store = FakeStore({subject.publication_id: subject}, [_waiting_row(subject, now, version)],
                          norm_version=7, norm_floor=5)
        _worker(store, now).run_once()
        [write] = store.written
        assert write.reason == "norm_recheck" and write.norm_version_id == 7


def test_the_floor_moving_forward_reschedules_without_reloading_norms():
    subject = synthetic_cases()["honest_organic_vk"].subject
    now = subject.observed_at[-1]
    store = FakeStore({subject.publication_id: subject}, [], norm_version=7, norm_floor=5)
    worker = _worker(store, now)
    worker.run_once()
    worker.run_once()
    store.norm_floor = 6
    worker.run_once()
    # Граница перечитывается не чаще раза в минуту: таблица норм меняется раз в сутки.
    assert store.rechecks == [(7, 5)] and len(store.floor_requests) == 1
    worker.clock = lambda: now + timedelta(minutes=1)
    worker.run_once()
    assert store.rechecks == [(7, 5), (7, 6)] and len(store.floor_requests) == 2


def test_stretched_posts_get_their_own_share_of_the_longer_interval():
    from anomaly_analysis.v2.schedule import interval, stretch_share
    subject = synthetic_cases()["honest_organic_telegram"].subject
    now = subject.published_at + timedelta(days=12)
    config = ScheduleConfig()
    expected = []
    rows, series = [], {}
    for index in range(1, 6):
        item = replace(subject, publication_id=UUID(int=index))
        series[item.publication_id] = item
        rows.append(DueRow(item.publication_id, item.published_at, now, None, None, None, 0, ()))
        expected.append(now + timedelta(seconds=interval(
            config, item.platform, (now - item.published_at).total_seconds(), config.max_stretch,
            stretch_share(item.publication_id))))
    store = FakeStore(series, rows, lag=2 * 3600.0)
    _worker(store, now).run_once()
    by_id = {write.publication_id: write.next_due_at for write in store.written}
    assert [by_id[row.publication_id] for row in rows] == expected
    assert len(set(expected)) == len(expected)


def test_fresh_queue_lag_is_published_beside_the_oldest_overdue(tmp_path):
    subject = synthetic_cases()["honest_organic_telegram"].subject
    now = subject.published_at + timedelta(days=12)
    store = FakeStore({}, [], lag=3 * 3600.0)
    worker = _worker(store, now)
    path = tmp_path / "anomaly.prom"
    worker.publish = lambda metrics: write_textfile(path, metrics.samples())
    worker.run_once()
    text = path.read_text()
    assert "mranked_anomaly_queue_lag_seconds 10800" in text
    assert "mranked_anomaly_fresh_queue_lag_seconds 0" in text and "mranked_anomaly_fresh_due_backlog 0" in text


def test_worker_attaches_episode_discounts_to_anomalous_verdicts():
    cases = synthetic_cases()
    linear = cases["p01_linear_feed_vk"].subject
    view_burst = cases["p09_burst_plateau_telegram"].subject
    react_burst = cases["p06_reactions_before_views_telegram"].subject
    organic = cases["honest_organic_vk"].subject
    now = max(linear.observed_at[-1], view_burst.observed_at[-1], react_burst.observed_at[-1], organic.observed_at[-1])
    store = FakeStore(
        {
            linear.publication_id: linear,
            view_burst.publication_id: view_burst,
            react_burst.publication_id: react_burst,
            organic.publication_id: organic,
        },
        [_row(linear, now), _row(view_burst, now), _row(react_burst, now), _row(organic, now)],
    )
    assert _worker(store, now).run_once() == 4
    by_id = {write.publication_id: write.verdict for write in store.written}
    assert by_id[linear.publication_id].episode_views is not None and by_id[linear.publication_id].episode_views > 0
    assert by_id[view_burst.publication_id].episode_views is not None and by_id[view_burst.publication_id].episode_views > 5000
    assert by_id[react_burst.publication_id].episode_reactions is not None and by_id[react_burst.publication_id].episode_reactions > 0
    assert by_id[organic.publication_id].episode_reactions is None and by_id[organic.publication_id].episode_views is None
