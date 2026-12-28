from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3
import stat

import pytest

from operations.scripts import max_session


def _write_session(path: Path, phone: str, token: str) -> None:
    path.touch(mode=0o600)
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE sessions (phone TEXT, token TEXT)")
        db.execute("INSERT INTO sessions VALUES (?, ?)", (phone, token))
        db.commit()


def test_interrupted_after_sms_resumes_without_second_login(tmp_path, monkeypatch, capsys):
    current = tmp_path / "max.session.db"
    fresh = tmp_path / "max.session.new.db"
    _write_session(current, "account", "old")
    original = current.read_bytes()
    logins = []

    async def login(path, phone):
        if path.exists():
            assert max_session._has_token(path, phone)
            return
        logins.append(phone)
        _write_session(path, phone, "replacement")

    monkeypatch.setattr(max_session, "_login", login)
    max_session.session_step("prepare", tmp_path, "account")
    pending = fresh.read_bytes()
    max_session.session_step("prepare", tmp_path, "account")
    max_session.session_step("verify", tmp_path, "account")
    assert logins == ["account"]
    assert current.read_bytes() == original
    assert fresh.read_bytes() == pending
    max_session.session_step("activate", tmp_path, "account")
    assert current.read_bytes() == pending
    backup, = tmp_path.glob("max.session.db.revoked-*")
    assert backup.read_bytes() == original
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert stat.S_IMODE(current.stat().st_mode) == 0o600
    output = capsys.readouterr()
    assert "account" not in output.out + output.err
    assert "replacement" not in output.out + output.err


@pytest.mark.parametrize("invalid", ["other-account", "missing-token", "link", "journal"])
def test_reject_unsafe_candidate_before_switch(tmp_path, invalid):
    current = tmp_path / "max.session.db"
    fresh = tmp_path / "max.session.new.db"
    _write_session(current, "account", "old")
    if invalid == "link":
        fresh.symlink_to(current)
    else:
        _write_session(fresh, "other" if invalid == "other-account" else "account",
                       "" if invalid == "missing-token" else "candidate")
    if invalid == "journal":
        (tmp_path / "max.session.new.db-wal").touch()
    before = current.read_bytes(), fresh.read_bytes()
    for phase in ("verify", "activate"):
        with pytest.raises(SystemExit):
            max_session.session_step(phase, tmp_path, "account")
    assert (current.read_bytes(), fresh.read_bytes()) == before
    assert not list(tmp_path.glob("*.revoked-*"))


def test_rejected_pending_token_is_preserved_and_replaced(tmp_path, monkeypatch):
    fresh = tmp_path / "max.session.new.db"
    _write_session(fresh, "account", "expired")
    original = fresh.read_bytes()

    class Rejected(Exception):
        error = "login.token"

    async def login(path, phone):
        if path.exists():
            raise Rejected()
        _write_session(path, phone, "replacement")

    monkeypatch.setattr(max_session, "_login", login)
    max_session.session_step("prepare", tmp_path, "account")
    rejected, = tmp_path.glob("max.session.new.db.revoked-*")
    assert rejected.read_bytes() == original
    assert fresh.read_bytes() != original
    assert max_session._has_token(fresh, "account")


def test_orphan_journal_cannot_be_applied_to_new_session(tmp_path):
    fresh = tmp_path / "max.session.new.db"
    _write_session(fresh, "account", "candidate")
    (tmp_path / "max.session.db-journal").touch()
    with pytest.raises(SystemExit):
        max_session.session_step("activate", tmp_path, "account")
    assert fresh.is_file()
    assert not (tmp_path / "max.session.db").exists()
