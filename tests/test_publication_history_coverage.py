"""Границы окна COLLECTOR_COVERAGE в GET /api/v1/publications/{id}/history."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from api.routes.query import _coverage_bounds


def test_old_publication_caps_collector_coverage_to_tracking_window() -> None:
    published = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)
    observed = published + timedelta(days=29)
    committed = datetime(2026, 12, 28, 10, 0, tzinfo=timezone.utc)
    row = {"published_at": published, "observed_at": observed}

    from_dt, through_dt = _coverage_bounds(observed.isoformat(), row, committed)

    assert from_dt == observed
    assert through_dt == published + timedelta(days=31)
    assert through_dt >= from_dt


def test_old_publication_with_late_observation_keeps_coverage_through_after_observation() -> None:
    published = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)
    observed = published + timedelta(days=40)
    committed = datetime(2026, 12, 28, 10, 0, tzinfo=timezone.utc)
    row = {"published_at": published, "observed_at": observed}

    from_dt, through_dt = _coverage_bounds(observed.isoformat().replace("+00:00", "Z"), row, committed)

    assert from_dt == observed
    assert through_dt == observed + timedelta(days=1)


def test_fresh_publication_uses_committed_at_as_coverage_upper_bound() -> None:
    published = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    observed = datetime(2026, 12, 28, 9, 0, tzinfo=timezone.utc)
    committed = datetime(2026, 12, 28, 10, 0, tzinfo=timezone.utc)
    row = {"published_at": published, "observed_at": observed}

    from_dt, through_dt = _coverage_bounds(observed, row, committed)

    assert from_dt == observed
    assert through_dt == committed
