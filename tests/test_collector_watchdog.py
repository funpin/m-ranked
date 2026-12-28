from __future__ import annotations

from contextlib import nullcontext
import fcntl
import os
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "operations/scripts/collector-watchdog.sh"


def _executable(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def _run_watchdog(
    tmp_path: Path, *, max_stopped: bool = False, reauth_active: bool = False,
    missing_config: bool = False,
) -> tuple[list[str], str]:
    log = tmp_path / "systemctl.log"
    config = tmp_path / "collector-max.env"
    if not missing_config:
        config.touch(mode=0o600)
    script = tmp_path / SCRIPT.name
    _executable(script, SCRIPT.read_text().replace("/etc/m-ranked/collector-max.env", str(config)))
    # Keep real inter-process lock semantics even on hosts without util-linux.
    _executable(tmp_path / "flock", """#!/usr/bin/env python3
import fcntl, sys
assert sys.argv[1:] == ["-n", "8"]
try:
    fcntl.flock(8, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit(1)
""")
    _executable(tmp_path / "systemctl", """#!/usr/bin/env bash
set -eu
case "$1" in
  is-active)
    case "$3" in
      m-ranked-target-collector@max.service) [[ $MAX_STOPPED == 0 ]] ;;
      m-ranked-target-collector@*.service) exit 0 ;;
      *) exit 2 ;;
    esac ;;
  show) echo 1 ;;
  restart)
    if [[ $2 == m-ranked-target-collector@max.service ]] && flock -n 8 8<"$MAX_CONFIG"; then
      echo "MAX restart without the activation lock" >&2
      exit 1
    fi
    echo "$2" >> "$WATCHDOG_TEST_LOG" ;;
  *) exit 2 ;;
esac
""")
    _executable(tmp_path / "docker", """#!/usr/bin/env bash
set -eu
case "$*" in
  *platform=telegram*) echo 5 ;;
  *platform=vk*) echo never ;;
  *platform=max*) echo 46 ;;
  *platform=rutube*) echo 60 ;;
  *) exit 2 ;;
esac
""")
    environment = os.environ.copy()
    environment.update({
        "PATH": f"{tmp_path}:{environment['PATH']}",
        "WATCHDOG_TEST_LOG": str(log),
        "WATCHDOG_TEST_MONOTONIC_SECONDS": "3600",
        "MAX_STOPPED": str(int(max_stopped)),
        "MAX_CONFIG": str(config),
    })

    with (config.open("rb") if reauth_active else nullcontext()) as lock:
        if lock is not None:
            fcntl.flock(lock, fcntl.LOCK_EX)
        result = subprocess.run(
            [str(script)], env=environment, text=True, capture_output=True, timeout=10,
        )
    assert result.returncode == 0, result.stderr
    return log.read_text(encoding="utf-8").splitlines(), result.stdout


def test_watchdog_uses_platform_thresholds_and_accounts_for_missing_history(
    tmp_path: Path,
) -> None:
    restarted, output = _run_watchdog(tmp_path)
    assert restarted == [
        "m-ranked-target-collector@vk.service",
        "m-ranked-target-collector@max.service",
    ]
    assert "collector rutube progress age 60m is below 90m" in output


@pytest.mark.parametrize("max_stopped", [False, True], ids=["stale", "stopped"])
def test_watchdog_defers_only_max_during_session_switch(tmp_path: Path, max_stopped: bool) -> None:
    restarted, output = _run_watchdog(tmp_path, max_stopped=max_stopped, reauth_active=True)
    assert restarted == ["m-ranked-target-collector@vk.service"]
    assert "collector max session switch in progress" in output
    assert "completed: restarted=1" in output


def test_watchdog_restarts_inactive_max_outside_session_switch(tmp_path: Path) -> None:
    restarted, output = _run_watchdog(tmp_path, max_stopped=True)
    assert restarted == [
        "m-ranked-target-collector@vk.service",
        "m-ranked-target-collector@max.service",
    ]
    assert "collector max is not active" in output
    assert "completed: restarted=2" in output


def test_missing_max_config_does_not_interrupt_watchdog(tmp_path: Path) -> None:
    restarted, output = _run_watchdog(tmp_path, max_stopped=True, missing_config=True)
    assert restarted == ["m-ranked-target-collector@vk.service"]
    assert "collector max configuration unavailable" in output
    assert "collector rutube progress age 60m is below 90m" in output


def test_watchdog_does_not_use_snapshot_freshness_as_liveness() -> None:
    text = SCRIPT.read_text(encoding="utf-8")

    assert "collection_account_result" in text
    # Results are read only for open runs; the whole table is a seq scan.
    assert "AND run.completed_at IS NULL" in text
    assert "collector.phase.v1" in text
    assert "value->>'state' IN ('requested','active')" in text
    assert "publication_metric_snapshot" not in text
    assert "PLATFORMS=(telegram vk max rutube)" in text
    assert "--file=-" in text
    assert "--command" not in text
