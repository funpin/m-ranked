from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import hashlib
from uuid import uuid4

import pytest

from collector_target.model import (
    AccountRef, CollectionContext, HistoryCompleteness, Platform,
    RawCollectionBatch, RawPublication,
)
from collector_target.normalize import CanonicalNormalizer
from collector_target.transfer import (
    HARD_MAX_ENVELOPE_BYTES,
    HttpsMtlsTransport,
    InProcessTransport,
    MAX_COMPRESSION_RATIO,
    TransferAck,
    TransferEnvelope,
    TransferRejected,
    _validate_value,
    canonical_event,
    decode_events,
    seal_batch,
    validate_envelope,
    with_cursor,
)


def _batch(*, source: dict | None = None):
    now = datetime(2026, 9, 21, tzinfo=timezone.utc)
    account = AccountRef(
        uuid4(), uuid4(), Platform.TELEGRAM, "channel", "public_web",
        current_username="channel",
    )
    context = CollectionContext.create(
        Platform.TELEGRAM, "default", "test-v1", now, now,
    )
    raw = RawCollectionBatch(
        account, None,
        (RawPublication(
            "42", now, now, now, now, "text",
            {"views": 1, "reactions": 2, "comments": 3, "shares": None},
            source or {"kind": "test"},
            history_completeness=HistoryCompleteness.COMPLETE,
        ),),
        "test", "1",
    )
    return CanonicalNormalizer().normalize(raw, context)


def test_envelope_round_trip_and_batch_id_are_deterministic() -> None:
    batch = _batch()
    first = seal_batch(batch, "server-1/default")
    second = seal_batch(batch, "server-1/default")
    assert first.batch_id == second.batch_id
    assert first.payload == second.payload
    decoded = decode_events(with_cursor(first, 11))
    assert decoded == (batch,)


def test_upload_time_round_trips_and_is_absent_when_unknown() -> None:
    batch = _batch()
    assert "uploadedAt" not in canonical_event(batch)["batch"]["publications"][0]
    dated = replace(batch, publications=(replace(
        batch.publications[0],
        uploaded_at=datetime(2026, 7, 31, 21, tzinfo=timezone.utc),
    ),))
    event = canonical_event(dated)
    assert event["batch"]["publications"][0]["uploadedAt"] == "2026-07-31T21:00:00Z"
    assert decode_events(with_cursor(seal_batch(dated, "server-1/default"), 1)) == (dated,)


def test_publication_without_upload_time_keeps_the_previous_event_shape() -> None:
    # Прочие площадки сохраняют прежний набор ключей, а с ним eventId и
    # semanticHash: дедупликация и повторы на Сервере 2 не меняются.
    assert set(canonical_event(_batch())["batch"]["publications"][0]) == {
        "id", "accountId", "contentGroupId", "externalId", "sourceExternalId",
        "identities", "publicUrl", "publishedAt", "discoveredAt",
        "publicationType", "isRepost", "historyCompleteness",
        "syntheticBaselineAllowed", "qualityFlags", "snapshot",
    }


def test_in_process_transport_returns_consumer_ack() -> None:
    envelope = with_cursor(seal_batch(_batch(), "server-1/default"), 1)

    class Consumer:
        def receive(self, value):
            return TransferAck(uuid4(), value.batch_id, value.payload_sha256)

    ack = InProcessTransport(Consumer()).send(envelope)
    assert ack.batch_id == envelope.batch_id


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda item: replace(item, payload=item.payload + b"broken"), "checksum_mismatch"),
        (lambda item: replace(item, schema_version=2), "incompatible_schema"),
        (lambda item: replace(item, record_count=501), "record_count_exceeded"),
        (lambda item: replace(item, uncompressed_bytes=len(item.payload) * (MAX_COMPRESSION_RATIO + 1)), "compression_ratio_exceeded"),
        (lambda item: replace(item, payload_sha256="x" * 64), "invalid_checksum"),
    ],
)
def test_envelope_boundaries_have_bounded_reason_codes(change, code: str) -> None:
    envelope = with_cursor(seal_batch(_batch(), "server-1/default"), 1)
    with pytest.raises(TransferRejected) as raised:
        validate_envelope(change(envelope))
    assert raised.value.code == code


def test_hard_wire_limit_is_checked_before_checksum() -> None:
    envelope = with_cursor(seal_batch(_batch(), "server-1/default"), 1)
    oversized = replace(envelope, payload=b"x" * HARD_MAX_ENVELOPE_BYTES)
    with pytest.raises(TransferRejected) as raised:
        validate_envelope(oversized)
    assert raised.value.code == "envelope_too_large"


def test_failure_batch_round_trips_and_normal_batch_omits_failure_key() -> None:
    from collector_target.model import CanonicalAccountBatch
    from collector_target.transfer import PostgresDataAdapter

    normal = _batch()
    normal_event = canonical_event(normal)
    assert "failure" not in normal_event["batch"]

    failed_at = datetime(2026, 9, 21, 1, 5, tzinfo=timezone.utc)
    failure = CanonicalAccountBatch(
        account=normal.account,
        context=normal.context,
        account_observation=None,
        publications=(),
        source_name="collector_target",
        source_version=normal.context.collector_version,
        cursor=None,
        failed_at=failed_at,
        failure_code="TimeoutError",
    )
    event = canonical_event(failure)
    assert event["batch"]["failure"] == {
        "completedAt": "2026-09-21T01:05:00Z",
        "errorCode": "TimeoutError",
    }
    envelope = with_cursor(seal_batch(failure, "server-1/default"), 7)
    assert envelope.created_at == failed_at
    assert decode_events(envelope) == (failure,)

    # PostgresDataAdapter.apply routes failure batches to apply_transferred_account_failure_in_transaction
    # without calling persist_account_batch_in_transaction (no dataset_revision created).
    class _Tx:
        def __enter__(self):
            return self
        def __exit__(self, *_):
            return False

    class _Conn:
        def __init__(self) -> None:
            self.executed: list[tuple[str, tuple]] = []
        def __enter__(self):
            return self
        def __exit__(self, *_):
            return False
        def transaction(self):
            return _Tx()
        def execute(self, sql, params=()):
            self.executed.append((sql, params))
            class _Res:
                def fetchone(self_inner):
                    return {"state": "verified"}
            return _Res()

    class _Repo:
        def __init__(self) -> None:
            self.conn = _Conn()
            self.applied_failures: list[CanonicalAccountBatch] = []
            self.persisted: list[CanonicalAccountBatch] = []
        def _connection(self):
            return self.conn
        def apply_transferred_account_failure_in_transaction(self, connection, batch):
            self.applied_failures.append(batch)
            return True
        def persist_account_batch_in_transaction(self, *args, **kwargs):
            self.persisted.append(args[1])
            raise AssertionError("failure batch must not call persist_account_batch_in_transaction")

    repo = _Repo()
    adapter = PostgresDataAdapter(repo)
    adapter.apply(uuid4(), batches=(failure,), record_count=1)
    assert repo.applied_failures == [failure]
    assert repo.persisted == []


@pytest.mark.parametrize(
    ("value", "code"),
    [
        ({"value": "x" * 262_145}, "string_length_exceeded"),
        ({"value": 9_223_372_036_854_775_808}, "numeric_range_exceeded"),
        ({"value": [0] * 10_001}, "collection_count_exceeded"),
        ({"value": [[[[[[[[[[[[[[[[[0]]]]]]]]]]]]]]]]]}, "nesting_exceeded"),
    ],
)
def test_decoded_value_bounds_have_bounded_reason_codes(value, code: str) -> None:
    with pytest.raises(TransferRejected) as raised:
        _validate_value(value)
    assert raised.value.code == code


def test_sensitive_source_values_are_redacted_before_envelope() -> None:
    secrets = {
        "access_token": "tok-secret", "cookie": "sid=secret",
        "phone": "+79990001122", "session": "secret-session",
        "dsn": "postgresql://user:password@db/mranked",
    }
    envelope = with_cursor(seal_batch(_batch(source=secrets), "server-1/default"), 1)
    decoded = decode_events(envelope)
    serialized = repr(decoded)
    for secret in secrets.values():
        assert secret not in serialized
    assert all(secret.encode() not in envelope.payload for secret in secrets.values())


def test_https_mtls_skeleton_rejects_unsafe_configuration() -> None:
    with pytest.raises(ValueError):
        HttpsMtlsTransport(
            "http://ready.invalid/transfer", certificate="cert",
            private_key="key", ca_bundle="ca",
        )
    with pytest.raises(ValueError):
        HttpsMtlsTransport(
            "https://user:password@ready.invalid/transfer", certificate="cert",
            private_key="key", ca_bundle="ca",
        )
    sender = HttpsMtlsTransport(
        "https://ready.invalid/transfer", certificate="missing-cert",
        private_key="missing-key", ca_bundle="missing-ca",
    )
    envelope = with_cursor(seal_batch(_batch(), "server-1/default"), 1)
    with pytest.raises(TransferRejected, match="envelope_too_large"):
        sender.send(replace(envelope, payload=b"x" * HARD_MAX_ENVELOPE_BYTES))
