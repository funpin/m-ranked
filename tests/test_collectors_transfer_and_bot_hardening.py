"""Regression tests for Branch 3 audit fixes (collectors, transfer_ingest, telegram_bot)."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import threading
from types import SimpleNamespace
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest

from collector_runtime.config import Settings
from collector_runtime.public_web import PublicChannel, parse_public_page
from collector_runtime.rutube import MAX_VIDEO_PAGES, RutubeChannel, RutubeClient, RutubeVideo, RutubeVideoMetrics
from collector_runtime.telegram_web import TelegramWebSession
from collector_runtime.vk import VkClient, VkCommunity, VkPost
from collector_target.__main__ import _ScheduleState, _apply_runtime_state
from collector_target.model import (
    AccountRef,
    CollectionContext,
    DeletionProbeOutcome,
    HistoryCompleteness,
    ObservationQuality,
    Platform,
    RawCollectionBatch,
    RawPublication,
    TrackedPublication,
)
from collector_target.normalize import CanonicalNormalizer
from collector_target.phase import PhasePolicy
from collector_target.platforms.rutube import RutubeGatewayCollector
from collector_target.platforms.telegram import TelegramPublicWebCollector, telegram_public_batch
from collector_target.platforms.vk import VkGatewayCollector
from collector_target.repository import PostgresCollectorRepository
from collector_target.retention import RetentionPolicy
from collector_target.runtime_policy import RuntimeSettings, parse_runtime
from collector_target.transfer import (
    HttpsMtlsTransport,
    PostgresDataAdapter,
    PostgresTransferProducer,
    TransferAck,
    TransferRejected,
    seal_batch,
    with_cursor,
)
from telegram_bot import __main__ as bot_main
from telegram_bot import alerts_inbox, content
from telegram_bot.access import access_for
from telegram_bot.config import BotConfig
from telegram_bot.handlers import Bot
from telegram_bot.render import render_top
from telegram_bot.source import ApiSource, make_client
from telegram_bot.store import MemoryStore, Recipient
from telegram_bot.telegram import BotBlocked, TelegramError
from telegram_bot.words import TopQuery
from transfer_ingest import __main__ as ingest_main
from transfer_ingest.config import IngestSettings
from transfer_ingest.handler import IngestHandler
from transfer_ingest.metrics import IngestMetrics
from transfer_ingest.server import IngestServer, build_ssl_context
from transfer_pki import build_pki


NOW = datetime(2026, 10, 17, 12, 0, tzinfo=timezone.utc)
MSK = ZoneInfo("Europe/Moscow")


def _account(platform: Platform = Platform.TELEGRAM) -> AccountRef:
    return AccountRef(
        UUID("20000000-0000-4000-8000-000000000001"),
        UUID("10000000-0000-4000-8000-000000000001"),
        platform,
        "example",
        "public_web",
        current_username="example",
    )


def _context(platform: Platform = Platform.TELEGRAM) -> CollectionContext:
    return CollectionContext.create(platform, "default", "test-v1", NOW, NOW)


def _envelope(producer: str = "server-1/default", cursor: int = 1):
    account = _account()
    ctx = _context()
    raw = RawCollectionBatch(
        account, None,
        (RawPublication(
            "m:7", NOW, NOW, NOW, NOW, "text",
            {"views": 5, "reactions": 1, "comments": 0, "shares": None},
            {"kind": "test"},
            history_completeness=HistoryCompleteness.COMPLETE,
        ),),
        "test", "1",
    )
    return seal_batch(CanonicalNormalizer().normalize(raw, ctx), producer, cursor=cursor)


# --- AUD-007: runtime_policy on Server 2 & Server 1 -------------------------

def test_aud007_transfer_ingest_syncs_collection_runtime_policy() -> None:
    class FakeCursor:
        def __init__(self, row):
            self._row = row

        def fetchone(self):
            return self._row

    class FakeConnection:
        def __init__(self, row):
            self.row = row

        def execute(self, sql: str, params=None):
            assert "ops_and_admin.runtime_policy" in sql
            return FakeCursor(self.row)

    class FakeRepo:
        def __init__(self, row):
            self.row = row
            self.track_window = timedelta(hours=720)
            self.snapshot_heartbeat = timedelta(hours=24)
            self.heartbeat_max_age = None

        @contextmanager
        def _connection(self):
            yield FakeConnection(self.row)

    repo = FakeRepo({"value": {"trackPostDays": 45, "snapshotHeartbeatHours": 12, "heartbeatMaxAgeDays": 7}, "version": 4})
    version = ingest_main._sync_runtime_policy(
        repo,
        base_track_window=timedelta(hours=720),
        base_snapshot_heartbeat=timedelta(hours=24),
    )
    assert version == 4
    assert repo.track_window == timedelta(days=45)
    assert repo.snapshot_heartbeat == timedelta(hours=12)
    assert repo.heartbeat_max_age == timedelta(days=7)

    # Removing policy restores defaults.
    repo.row = None
    assert ingest_main._sync_runtime_policy(
        repo,
        base_track_window=timedelta(hours=720),
        base_snapshot_heartbeat=timedelta(hours=24),
        last_version=4,
    ) is None
    assert repo.track_window == timedelta(hours=720)
    assert repo.snapshot_heartbeat == timedelta(hours=24)
    assert repo.heartbeat_max_age is None


def test_aud007_collector_runtime_refresh_updates_interval_and_retention(tmp_path: Path) -> None:
    base = Settings.load(tmp_path / "missing.env")
    settings = RuntimeSettings(base)
    repo = SimpleNamespace(
        snapshot_heartbeat=timedelta(hours=24),
        track_window=timedelta(hours=720),
        heartbeat_max_age=None,
    )
    retention = SimpleNamespace(policy=RetentionPolicy(mode="dry-run", track_post_for_hours=720))
    schedule = _ScheduleState(
        interval_seconds=300,
        offset=0,
        policy=PhasePolicy(Platform.TELEGRAM, 300, 0, 240),
    )
    coordinator = SimpleNamespace(placement=None, server_id=None)
    replication = {p: 1 for p in Platform}
    state = parse_runtime({"version": "7", "collection": {"trackPostDays": 45, "pollIntervalMinutes": 15}}, base)

    _apply_runtime_state(
        platform=Platform.TELEGRAM,
        state=state,
        base_settings=base,
        settings=settings,
        repository=repo,
        retention=retention,
        schedule=schedule,
        coordinator=coordinator,
        replication=replication,
    )
    assert schedule.interval_seconds == 900
    assert schedule.policy.interval_seconds == 900
    assert retention.policy.track_post_for_hours == 45 * 24
    assert repo.track_window == timedelta(days=45)


# --- AUD-008: thread-safe _unchanged_reads ----------------------------------

def test_aud008_unchanged_reads_lock_handles_concurrent_eviction(monkeypatch) -> None:
    import collector_target.repository as repo_mod

    monkeypatch.setattr(repo_mod, "UNCHANGED_READS_LIMIT", 32)
    repo = PostgresCollectorRepository(connection_factory=lambda: None)
    errors: list[BaseException] = []
    base_time = NOW - timedelta(minutes=10)

    def worker(tid: int) -> None:
        try:
            for index in range(150):
                key = (uuid4(), f"g-{tid}-{index % 40}")
                item = SimpleNamespace(
                    snapshot=SimpleNamespace(
                        age_seconds=120,
                        observed_at=NOW,
                        reaction_breakdown={"👍": index},
                    ),
                )
                repo._remember_unchanged(key, base_time, item, {"observed_at": NOW})
                with repo._unchanged_lock:
                    repo._unchanged_reads.pop(key, None)
        except BaseException as exc:  # pragma: no cover - failure path
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(repo._unchanged_reads) <= 32


# --- AUD-009: VK keeps fresh pinned posts -----------------------------------

def test_aud009_vk_wall_returns_pinned_posts() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"response": {"items": [{
            "owner_id": -42, "id": 99, "date": int(NOW.timestamp()) - 300,
            "is_pinned": 1,
            "views": {"count": 500}, "likes": {"count": 20},
            "comments": {"count": 3}, "reposts": {"count": 2},
        }]}})

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return await VkClient("token", client=http).wall(42)

    posts = asyncio.run(scenario())
    assert [post.post_id for post in posts] == [99]


# --- AUD-010 & AUD-016c: Telegram bot admin protection & morning retry ------

def test_aud010_broadcast_never_removes_config_admin_and_access_preserves_admin(tmp_path: Path) -> None:
    class BlockedTelegram:
        async def send_message(self, chat_id, text, keyboard=None):
            raise BotBlocked(chat_id)

    store = MemoryStore()
    config = BotConfig(
        token="test-token",
        admin_ids=frozenset({7}),
        api_base_url="http://api.test",
        dsn="postgresql://test",
        spool_dir=tmp_path,
    )
    bot = Bot(BlockedTelegram(), None, store, config)  # type: ignore[arg-type]

    async def scenario():
        await store.upsert_recipient(Recipient(7, "person", "admin", is_admin=True, alerts=True), None)
        await store.upsert_recipient(Recipient(21, "person", "user", alerts=True), None)
        await bot.broadcast("тревога", "alerts")
        remaining = {r.chat_id for r in await store.recipients()}
        assert 7 in remaining
        assert 21 not in remaining
        # Even if DB has no row at all, config admin retains admin access.
        acc = access_for(
            {"chat": {"id": 7, "type": "private"}, "from": {"id": 7}},
            [],
            admin_ids=config.admin_ids,
        )
        assert acc.admin is True and acc.known_person is True and acc.alerts is True

    asyncio.run(scenario())


def test_aud016c_morning_transient_failure_is_not_marked_as_run(tmp_path: Path) -> None:
    morning_time = datetime(2026, 10, 17, 8, 5, tzinfo=MSK)

    class FailingTelegram:
        def __init__(self) -> None:
            self.fail = True
            self.sent: list[str] = []

        async def send_message(self, chat_id, text, keyboard=None):
            if self.fail:
                raise TelegramError("500")
            self.sent.append(text)
            return {"message_id": 1}

    telegram = FailingTelegram()
    store = MemoryStore()
    config = BotConfig(
        token="test-token",
        admin_ids=frozenset({7}),
        api_base_url="http://api.test",
        dsn="postgresql://test",
        spool_dir=tmp_path,
    )
    bot = Bot(telegram, None, store, config, clock=lambda: morning_time.timestamp())  # type: ignore[arg-type]

    async def scenario():
        await store.upsert_recipient(Recipient(7, "person", "admin", is_admin=True, alerts=True), None)
        await store.hold_alert({
            "version": 1, "server": "Сервер 2", "key": "disk", "kind": "open",
            "urgent": False, "text": "диск заполнен", "since": morning_time.timestamp() - 3600,
            "at": morning_time.timestamp() - 3600,
        })
        await bot_main._run_job(bot, "morning", morning_time)
        assert await store.job_last_run("morning") is None
        assert telegram.sent == []
        # Next tick after Telegram recovers delivers and marks morning done.
        telegram.fail = False
        await bot_main._run_job(bot, "morning", morning_time)
        assert len(telegram.sent) == 1
        assert await store.job_last_run("morning") == morning_time.timestamp()

    asyncio.run(scenario())


# --- AUD-022 & AUD-041: fail-closed allowlist, node_hub lookup, keep-alive --

def test_aud022_empty_allowlist_fails_closed_and_consults_node_hub(tmp_path: Path) -> None:
    pki = build_pki(tmp_path / "pki")
    client_cert = pki.issue("client-1", "server-1")
    received: list = []

    class Consumer:
        def receive(self, envelope):
            received.append(envelope)
            return TransferAck(uuid4(), envelope.batch_id, envelope.payload_sha256)

    class Hub:
        def __init__(self, allowed: tuple[str, ...]) -> None:
            self._allowed = allowed

        def allowed_producers(self) -> tuple[str, ...]:
            return self._allowed

    async def run_case(hub):
        server = IngestServer(IngestHandler(Consumer()), allowed_producers=(), node_hub=hub)
        ctx = build_ssl_context(str(pki.server.certificate), str(pki.server.private_key), str(pki.ca_bundle))
        listener = await server.start("127.0.0.1", 0, ctx)
        port = listener.sockets[0].getsockname()[1]
        transport = HttpsMtlsTransport(
            f"https://127.0.0.1:{port}/transfer/v1/batches",
            certificate=str(client_cert.certificate),
            private_key=str(client_cert.private_key),
            ca_bundle=str(pki.ca_bundle),
        )
        try:
            return await asyncio.to_thread(transport.send, _envelope())
        finally:
            transport.close()
            listener.close()
            await listener.wait_closed()

    # Empty env allowlist + no node_hub => 403 fail-closed (raises TransferRejected!).
    with pytest.raises(TransferRejected) as rejected:
        asyncio.run(run_case(None))
    assert rejected.value.code == "producer_identity_mismatch"
    assert received == []

    # Empty env allowlist + node_hub returning ("server-1",) => 200 accepted!
    ack = asyncio.run(run_case(Hub(("server-1",))))
    assert ack.checksum == received[0].payload_sha256


def test_aud041_mtls_keepalive_reuses_single_connection(tmp_path: Path) -> None:
    pki = build_pki(tmp_path / "pki")
    client_cert = pki.issue("client-1", "server-1")
    connections = 0

    class Consumer:
        def receive(self, envelope):
            return TransferAck(uuid4(), envelope.batch_id, envelope.payload_sha256)

    class CountingServer(IngestServer):
        async def _serve(self, reader, writer):
            nonlocal connections
            connections += 1
            await super()._serve(reader, writer)

    async def scenario():
        server = CountingServer(IngestHandler(Consumer()), allowed_producers=("server-1",))
        ctx = build_ssl_context(str(pki.server.certificate), str(pki.server.private_key), str(pki.ca_bundle))
        listener = await server.start("127.0.0.1", 0, ctx)
        port = listener.sockets[0].getsockname()[1]
        transport = HttpsMtlsTransport(
            f"https://127.0.0.1:{port}/transfer/v1/batches",
            certificate=str(client_cert.certificate),
            private_key=str(client_cert.private_key),
            ca_bundle=str(pki.ca_bundle),
        )
        try:
            for cursor in range(1, 6):
                ack = await asyncio.to_thread(transport.send, _envelope(cursor=cursor))
                assert ack.receipt_id is not None
        finally:
            transport.close()
            listener.close()
            await listener.wait_closed()

    asyncio.run(scenario())
    assert connections == 1


# --- AUD-042: 4xx raises TransferRejected & duplicate metric ----------------

def test_aud042_4xx_maps_to_transfer_rejected_and_duplicate_is_counted() -> None:
    transport = HttpsMtlsTransport(
        "https://ingest.test/transfer/v1/batches",
        certificate="c", private_key="k", ca_bundle="ca",
    )
    transport._client = httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(400, json={"error": "checksum_mismatch"}),
    ))
    with pytest.raises(TransferRejected) as raised:
        transport.send(_envelope())
    assert raised.value.code == "checksum_mismatch"
    transport.close()

    metrics = IngestMetrics()

    class DupConsumer:
        def __init__(self):
            self.seen: set[UUID] = set()

        def receive(self, envelope):
            dup = envelope.batch_id in self.seen
            self.seen.add(envelope.batch_id)
            return TransferAck(uuid4(), envelope.batch_id, envelope.payload_sha256, duplicate=dup)

    env = _envelope()
    from collector_target.transfer import _iso
    headers = {
        "x-mranked-schema-version": str(env.schema_version),
        "x-mranked-batch-id": str(env.batch_id),
        "x-mranked-producer-id": env.producer_id,
        "x-mranked-first-cursor": str(env.first_cursor),
        "x-mranked-last-cursor": str(env.last_cursor),
        "x-mranked-created-at": _iso(env.created_at),
        "x-mranked-record-count": str(env.record_count),
        "x-mranked-uncompressed-bytes": str(env.uncompressed_bytes),
        "x-mranked-payload-sha256": env.payload_sha256,
    }
    handler = IngestHandler(DupConsumer(), metrics=metrics)
    assert handler.handle(headers, env.payload, peer_producer_ids=("server-1",)).status == 200
    assert handler.handle(headers, env.payload, peer_producer_ids=("server-1",)).status == 200
    rendered = metrics.render()
    assert 'mranked_transfer_ingest_duplicates_total{producer="server-1/default"} 1' in rendered


def test_aud041_and_049_data_adapter_decodes_once_and_deliver_uses_skip_locked(monkeypatch) -> None:
    import collector_target.transfer as transfer_mod

    decodes = 0
    real_decode = transfer_mod.decode_events_with_ids

    def spy_decode(env):
        nonlocal decodes
        decodes += 1
        return real_decode(env)

    monkeypatch.setattr(transfer_mod, "decode_events_with_ids", spy_decode)
    applied_calls: list[tuple] = []

    class FakeConn:
        def __init__(self):
            self.sqls: list[str] = []

        @contextmanager
        def transaction(self):
            yield

        def execute(self, sql: str, params=None):
            self.sqls.append(sql)
            if "INSERT INTO ops_and_admin.transfer_inbox(" in sql:
                return SimpleNamespace(fetchone=lambda: {"receipt_id": uuid4(), "checksum": env.payload_sha256, "state": "verified"})
            return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])

    conn = FakeConn()

    class FakeRepo:
        transfer_producer_id = None

        @contextmanager
        def _connection(self):
            yield conn

    env = with_cursor(_envelope(), 1)
    adapter = PostgresDataAdapter(FakeRepo())
    monkeypatch.setattr(adapter, "apply", lambda rid, **kw: applied_calls.append((rid, kw)))
    ack = adapter.receive(env)
    assert ack.duplicate is False
    assert decodes == 1
    assert len(applied_calls) == 1 and len(applied_calls[0][1]["batches"]) == 1

    # deliver_pending uses FOR UPDATE SKIP LOCKED.
    producer = PostgresTransferProducer(FakeRepo(), transport=None)
    assert producer.deliver_pending() == 0
    assert any("FOR UPDATE SKIP LOCKED" in sql for sql in conn.sqls)


# --- AUD-040 & AUD-043: Rutube limits, stale cutoff, disabled flag, retention=0, subscriber throttle

def test_aud040_and_aud043_rutube_honors_discovery_limit_cutoff_and_enabled_flag() -> None:
    requested_metrics: list[str] = []
    seen_limits: list[int] = []

    class Client:
        async def resolve_channel(self, ref, url):
            return 5

        async def videos(self, channel_id, limit):
            seen_limits.append(limit)
            return RutubeChannel(5, "R", "https://rutube.ru/channel/5/"), [
                RutubeVideo("fresh", "F", NOW - timedelta(days=2), 10, "https://rutube.ru/video/fresh/", {}),
                RutubeVideo("stale", "S", NOW - timedelta(days=90), 10, "https://rutube.ru/video/stale/", {}),
            ]

        async def subscriber_count(self, channel_id, url):
            return 100

        async def video_metrics(self, video_id):
            requested_metrics.append(video_id)
            return RutubeVideoMetrics(1, 2, {})

        async def close(self):
            return None

    disabled = SimpleNamespace(
        rutube_public_api_enabled=False,
        rutube_api_base="https://rutube.ru/api",
        rutube_request_concurrency=2,
    )
    with pytest.raises(ValueError, match="RUTUBE_PUBLIC_API_ENABLED"):
        RutubeGatewayCollector(disabled, SimpleNamespace(now=lambda: NOW), Client())  # type: ignore[arg-type]

    settings = SimpleNamespace(
        rutube_public_api_enabled=True,
        rutube_api_base="https://rutube.ru/api",
        rutube_request_concurrency=2,
        discovery_limit=150,
        track_post_for_hours=720,
        rutube_first_three_days_poll_interval_minutes=60,
        complete_history_max_first_age_minutes=6,
    )
    collector = RutubeGatewayCollector(settings, SimpleNamespace(now=lambda: NOW), Client())  # type: ignore[arg-type]
    batch = asyncio.run(collector.collect(_account(Platform.RUTUBE), _context(Platform.RUTUBE)))
    assert seen_limits == [150]
    assert requested_metrics == ["fresh"]
    assert [p.external_id for p in batch.publications] == ["fresh"]


def test_aud043_payload_retention_zero_loads_and_still_prunes_receipts(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TRANSFER_INGEST_CERTIFICATE", str(tmp_path / "cert"))
    monkeypatch.setenv("TRANSFER_INGEST_PRIVATE_KEY", str(tmp_path / "key"))
    monkeypatch.setenv("TRANSFER_INGEST_CA_BUNDLE", str(tmp_path / "ca"))
    monkeypatch.setenv("TRANSFER_INGEST_DATABASE_URL", "postgresql:///test")
    monkeypatch.setenv("TRANSFER_INGEST_PAYLOAD_RETENTION_HOURS", "0")
    monkeypatch.setenv("TRANSFER_INGEST_PAYLOAD_RELEASE_INTERVAL_SECONDS", "1")
    settings = IngestSettings.load()
    assert settings.payload_retention_hours == 0

    calls: list[str] = []
    stop = asyncio.Event()

    class FakeAdapter:
        repository = object()

        def release_applied_payloads(self, **kwargs):
            calls.append("release")
            return 0

        def prune_receipts(self, **kwargs):
            calls.append("prune")
            stop.set()
            return 1

    monkeypatch.setattr(ingest_main, "_purge_evidence", lambda repo, cfg: (calls.append("evidence"), 0)[1])
    # Simulate a freshly booted host whose monotonic uptime is below evidence_purge_interval_seconds.
    monkeypatch.setattr(ingest_main.time, "monotonic", lambda: 45.0)
    original_sleep = asyncio.sleep

    async def fast_sleep(_delay):
        await original_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", fast_sleep)
    asyncio.run(ingest_main._release_payloads(FakeAdapter(), settings, stop))  # type: ignore[arg-type]
    assert "release" not in calls
    assert "prune" in calls and "evidence" in calls


def test_aud043_and_aud049_telegram_subscriber_throttle_and_album_probe(tmp_path: Path) -> None:
    feed = (
        '<div class="tgme_channel_info_header_title">Uni</div>'
        f'<div class="tgme_widget_message" data-post="example/50">'
        f'<time datetime="{(NOW - timedelta(minutes=2)).isoformat()}"></time>'
        '<span class="tgme_widget_message_views">100</span></div>'
    )
    second_frame = (
        f'<div class="tgme_widget_message" data-post="example/11">'
        f'<time datetime="{(NOW - timedelta(hours=2)).isoformat()}"></time>'
        '<span class="tgme_widget_message_views">200</span></div>'
    )
    requested: list[str] = []

    class Client:
        async def get(self, url: str) -> httpx.Response:
            requested.append(url)
            req = httpx.Request("GET", url)
            if "/s/example" in url:
                return httpx.Response(200, text=feed, request=req)
            if "/example/10?embed" in url:
                return httpx.Response(200, text='<div class="tgme_widget_message_error">Post not found</div>', request=req)
            if "/example/11?embed" in url:
                return httpx.Response(200, text=second_frame, request=req)
            return httpx.Response(200, text='<div class="tgme_page_extra">1 234 subscribers</div>', request=req)

    class Clock:
        def __init__(self, t: datetime):
            self.t = t

        def now(self) -> datetime:
            return self.t

    album = TrackedPublication(
        UUID("30000000-0000-4000-8000-000000000010"),
        "g:77", None, None, NOW - timedelta(hours=2), ("m:10", "m:11"), None, None,
    )

    class Tracking:
        def tracked_publications(self, account, *, published_after, limit):
            return (album,)

    clock = Clock(NOW)
    settings = replace(Settings.load(tmp_path / "missing.env"), subscriber_refresh_hours=24)
    collector = TelegramPublicWebCollector(settings, clock, client=Client(), tracking=Tracking())  # type: ignore[arg-type]

    first = asyncio.run(collector.collect(_account(), _context()))
    assert "https://t.me/example" in requested
    assert first.account_observation is not None and first.account_observation.subscriber_count == 1234
    # Album frame 10 was missing, but frame 11 was found => NOT marked missing!
    assert first.deletion_probes == ()
    assert any(p.external_id == "g:77" for p in first.publications)

    # 5 minutes later: subscriber page is throttled and NOT fetched.
    requested.clear()
    clock.t = NOW + timedelta(minutes=5)
    second = asyncio.run(collector.collect(_account(), _context()))
    assert "https://t.me/example" not in requested
    assert second.account_observation is None


# --- AUD-044: TelegramWeb chunking, None comment quality, bot above-norm ----

def test_aud044_telegram_web_chunks_comments_and_null_quality_is_unknown(tmp_path: Path) -> None:
    calls: list[list[int]] = []

    class FakePage:
        async def evaluate(self, _script, arguments):
            calls.append(list(arguments["messageIds"]))
            return {"rows": {str(mid): None if mid == 1 else mid for mid in arguments["messageIds"]}}

    session = TelegramWebSession(tmp_path / "profile")
    session._page = FakePage()
    session._authorized = True
    result = asyncio.run(session.comments("example", range(1, 151)))
    assert len(calls) == 2
    assert len(calls[0]) == 100 and len(calls[1]) == 50
    assert len(result) == 150

    post = SimpleNamespace(
        message_id=1, published_at=NOW - timedelta(hours=1), post_type="text",
        views_count=50, views_display="50", views_display_unit=1,
        reactions=SimpleNamespace(total=0, raw=[], reactions={}), is_repost=False,
    )
    batch = telegram_public_batch(
        account=_account(), channel=PublicChannel("Uni", 10, "10", [post]),
        observed_at=NOW, collected_at=NOW, username="example", comments={1: None},
    )
    assert batch.publications[0].metric_quality["comments"] == ObservationQuality.UNKNOWN


def test_aud044_bot_own_list_filters_below_norm_posts() -> None:
    body = {
        "items": [
            {"platform": "telegram", "publicationType": "text", "publicUrl": "https://t.me/ex/1",
             "interactionIndex": 0.4, "views": 100},
            {"platform": "vk", "publicationType": "photo", "publicUrl": "https://vk.com/wall-1_2",
             "interactionIndex": 2.1, "views": 500},
        ],
    }
    text = "\n".join(m.text for m in render_top(TopQuery(), body, 4, "10–16 окт"))
    assert "https://t.me/ex/1" not in text
    assert "выше нормы постов нет" in text
    assert "https://vk.com/wall-1_2" in text
    assert "выше нормы только 1" in text


# --- AUD-049: VK single query, site_origin env, graceful shutdown, rutube/public_web

def test_aud049_vk_collector_queries_ever_positive_once(tmp_path: Path) -> None:
    ever_calls: list[list[str]] = []

    class History:
        def metric_ever_positive(self, account, external_ids):
            ever_calls.append(list(external_ids))
            return {}

        def tracked_publications(self, account, *, published_after, limit):
            return ()

    class Client:
        async def community(self, ref):
            return VkCommunity(42, "uni", "Uni", 100)

        async def wall(self, cid, count):
            return [VkPost(-42, 7, NOW - timedelta(minutes=5), "text", 10, 1, 0, 0, {})]

        async def posts(self, ids):
            return []

        async def close(self):
            return None

    collector = VkGatewayCollector(
        Settings.load(tmp_path / "missing.env"), SimpleNamespace(now=lambda: NOW), History(), Client(),  # type: ignore[arg-type]
    )
    batch = asyncio.run(collector.collect(_account(Platform.VK), _context(Platform.VK)))
    assert len(batch.publications) == 1
    assert len(ever_calls) == 1


def test_aud049_bot_site_origin_config_and_source_aclose(tmp_path: Path) -> None:
    token_file = tmp_path / "token"
    token_file.write_text("123:abc\n", encoding="utf-8")
    cfg = BotConfig.from_env({
        "TELEGRAM_BOT_TOKEN_FILE": str(token_file),
        "TELEGRAM_BOT_DSN": "postgresql://bot@db/app",
        "TELEGRAM_BOT_SITE_ORIGIN": "https://custom.example.org/",
    })
    assert cfg.site_origin == "https://custom.example.org"
    pid = "0f9c2a5e-3b1d-4c7a-9e8f-1a2b3c4d5e6f"
    msg = content.spike_message(
        {"publicationId": pid, "platform": "telegram", "publicationType": "text",
         "interactionIndex": 4.0, "ageHours": 2.0},
        site_origin=cfg.site_origin,
    )
    assert f"https://custom.example.org/publications/{pid}" in msg.text

    # ApiSource.aclose cancels pending refresh tasks cleanly.
    async def close_tasks():
        started = asyncio.Event()

        async def slow_handler(request: httpx.Request) -> httpx.Response:
            started.set()
            await asyncio.sleep(30)
            return httpx.Response(200, json={})

        async with make_client("http://api.test", transport=httpx.MockTransport(slow_handler)) as client:
            source = ApiSource(client)
            source.refresh_later([("/api/v1/findings", (), False)])
            await started.wait()
            assert len(source._tasks) == 1
            await source.aclose()
            assert len(source._tasks) == 0

    asyncio.run(close_tasks())


def test_aud049_rutube_video_id_validation_page_cap_and_self_forward() -> None:
    pages = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal pages
        pages += 1
        # Always has_next=True with broken items missing publication_ts.
        return httpx.Response(200, json={"has_next": True, "results": [{"id": "broken"}]})

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = RutubeClient("https://rutube.ru/api", http)
            with pytest.raises(ValueError, match="invalid RUTUBE video id"):
                await client.video("../admin")
            with pytest.raises(ValueError, match="invalid RUTUBE video id"):
                await client.video_metrics("bad/id?x=1")
            await client.videos(5, limit=10)

    asyncio.run(scenario())
    assert pages == MAX_VIDEO_PAGES

    # Self-forward with message ID in href is NOT a repost; foreign channel IS a repost.
    self_html = """
    <div class="tgme_widget_message" data-post="example/100">
      <div class="tgme_widget_message_forwarded_from">
        <a class="tgme_widget_message_forwarded_from_name"
           href="https://t.me/example/42">Example</a>
      </div>
      <time datetime="2026-08-28T08:00:00+00:00"></time>
    </div>
    <div class="tgme_widget_message" data-post="example/101">
      <div class="tgme_widget_message_forwarded_from">
        <a class="tgme_widget_message_forwarded_from_name"
           href="https://t.me/other_uni/42">Other</a>
      </div>
      <time datetime="2026-08-28T08:00:00+00:00"></time>
    </div>
    """
    posts = parse_public_page(self_html, "example")
    assert [p.is_repost for p in posts] == [False, True]
