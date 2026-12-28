from __future__ import annotations

from contextlib import closing
import fcntl
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "operations/scripts/reauth-max-session.sh"


def _stub(folder: Path, name: str, body: str) -> None:
    path = folder / name
    path.write_text("#!/bin/bash\nset -eu\n" + body)
    path.chmod(0o700)


def _prepare(folder: Path) -> Path:
    state = folder / "collectors/max"
    state.mkdir(mode=0o700, parents=True)
    for filename, token in [("max.session.db", "old"), ("max.session.new.db", "new")]:
        path = state / filename
        path.touch(mode=0o600)
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE sessions(phone TEXT, token TEXT)")
            db.execute("INSERT INTO sessions VALUES ('test-account', ?)", (token,))
            db.commit()
    (folder / "credentials").mkdir()
    (folder / "credentials/collector-max-auth.env").write_text("MAX_USER_PHONE=test-account\n")
    (folder / "collector-max.env").touch(mode=0o600)
    (folder / ".venv/bin").mkdir(parents=True)
    (folder / ".venv/bin/python").symlink_to(sys.executable)
    (folder / "operations").symlink_to(ROOT / "operations", target_is_directory=True)
    (folder / "collector_runtime").mkdir()
    (folder / "collector_runtime/__init__.py").touch()
    (folder / "collector_runtime/max_user_api.py").write_text("""
class MaxUserClient:
    def __init__(self, phone, path, request_timeout_seconds):
        assert phone == "test-account" and path.endswith("max.session.new.db")

    async def authorize_interactive(self):
        pass

    async def close(self):
        pass
""")
    script = SCRIPT.read_text().replace("[[ $EUID -eq 0 ]]", "true")
    script = script.replace("/etc/m-ranked", str(folder)).replace("/var/lib/m-ranked", str(folder))
    script = script.replace("/run/m-ranked-reauth-", f"{folder}/lock-")
    (folder / SCRIPT.name).write_text(script)
    _stub(folder, "flock", """
exec "$TEST_DIR/.venv/bin/python" - "$@" <<'PY'
import fcntl, sys
assert sys.argv[1:] in (["-n", "9"], ["-w", "90", "8"])
fcntl.flock(int(sys.argv[-1]), fcntl.LOCK_EX | fcntl.LOCK_NB)
PY
""")
    _stub(folder, "sleep", "exit 0")
    _stub(folder, "journalctl", 'echo "$LOGIN_RESULT"')
    _stub(folder, "runuser", """
[[ $8 == -m && $9 == operations.scripts.max_session ]]
cd "$6"
exec "$7" "${@:8}"
""")
    _stub(folder, "systemctl", """
case "$1" in
  show) echo "$TEST_DIR" ;;
  is-active) [[ $3 == m-ranked-target-collector@max.service && -f $TEST_DIR/started ]] ;;
  stop)
    [[ $2 == m-ranked-target-collector@max.service ]]
    touch "$TEST_DIR/stopping"
    until [[ -e "$TEST_DIR/resume" ]]; do /bin/sleep 0.02; done ;;
  start)
    [[ $2 == m-ranked-target-collector@max.service ]]
    touch "$TEST_DIR/started" ;;
  *) exit 2 ;;
esac
""")
    # Model systemd's service in a separate session without the caller's terminal.
    _stub(folder, "systemd-run", """
exec "$TEST_DIR/.venv/bin/python" - "$@" <<'PY'
import subprocess, sys
options = sys.argv[1:sys.argv.index("/bin/bash")]
assert "--unit=m-ranked-reauth-max.service" in options
assert "--service-type=exec" in options
assert not {"--pipe", "--pty", "-P", "-t"}.intersection(options)
command = sys.argv[sys.argv.index("/bin/bash"):]
sys.exit(subprocess.call(command, start_new_session=True, stdin=subprocess.DEVNULL))
PY
""")
    return state


def _token(path: Path) -> str:
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        return db.execute("SELECT token FROM sessions").fetchone()[0]


@pytest.mark.parametrize("scenario", ["normal", "ssh-hangup", "activation-failure", "login-rejected"])
def test_activate_existing_max_session(tmp_path: Path, scenario: str) -> None:
    state = _prepare(tmp_path)
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}", TEST_DIR=str(tmp_path))
    env["LOGIN_RESULT"] = "error=login.token" if scenario == "login-rejected" else "client started profile=synthetic"
    log = tmp_path / "output"
    master, slave = os.openpty()
    with os.fdopen(master, "rb"), os.fdopen(slave, "rb"), log.open("wb") as output:
        caller = subprocess.Popen(
            ["bash", tmp_path / SCRIPT.name], cwd=ROOT, env=env, start_new_session=True,
            stdin=slave, stdout=output, stderr=subprocess.STDOUT,
        )

        def wait_for(marker: str) -> None:
            deadline = time.monotonic() + 10
            while not (tmp_path / marker).exists():
                assert time.monotonic() < deadline, log.read_text()
                time.sleep(0.02)

        try:
            wait_for("stopping")
            with (tmp_path / "collector-max.env").open("rb") as guard:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if scenario == "ssh-hangup":
                os.killpg(caller.pid, signal.SIGHUP)
                assert caller.wait(timeout=5) != 0
            elif scenario == "activation-failure":
                # The candidate is no longer safe to use when the stop completes.
                (state / "max.session.new.db").chmod(0o400)
            (tmp_path / "resume").touch()
            wait_for("started")
            if scenario != "ssh-hangup":
                expected = 1 if scenario in ("activation-failure", "login-rejected") else 0
                assert caller.wait(timeout=10) == expected, log.read_text()
                assert "synthetic" not in log.read_text()
        finally:
            (tmp_path / "resume").touch()
            if caller.poll() is None:
                os.killpg(caller.pid, signal.SIGKILL)
                caller.wait(timeout=5)

    if scenario == "activation-failure":
        assert _token(state / "max.session.db") == "old"
        assert _token(state / "max.session.new.db") == "new"
        return
    old, = state.glob("max.session.db.revoked-*")
    assert _token(old) == "old"
    assert _token(state / "max.session.db") == "new"
    assert not (state / "max.session.new.db").exists()
