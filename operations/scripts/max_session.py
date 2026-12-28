"""Действия с сессией MAX от пользователя сборщика для reauth-max-session.sh."""
from __future__ import annotations

import asyncio
from contextlib import closing
from datetime import datetime
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import sys


def _check_journals(path: Path) -> None:
    if any(os.path.lexists(f"{path}{suffix}") for suffix in ("-wal", "-shm", "-journal")):
        raise SystemExit(f"У сессии есть незакрытый журнал SQLite: {path}")


def _private_file(path: Path) -> None:
    meta = path.lstat()
    if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid()
            or stat.S_IMODE(meta.st_mode) != 0o600 or meta.st_nlink != 1):
        raise SystemExit(f"Ожидался отдельный файл сессии сборщика с правами 0600: {path}")


def _has_token(path: Path, phone: str) -> bool:
    _private_file(path)
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        db.execute("PRAGMA trusted_schema = OFF")
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise SystemExit("Повреждён файл новой сессии MAX")
        if not db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='sessions'").fetchone():
            return False
        if db.execute("SELECT 1 FROM sessions WHERE phone IS NOT ? LIMIT 1", (phone,)).fetchone():
            raise SystemExit("Новая сессия MAX принадлежит другому аккаунту")
        return db.execute(
            "SELECT 1 FROM sessions WHERE phone = ? AND length(token) > 0", (phone,),
        ).fetchone() is not None


async def _login(path: Path, phone: str) -> None:
    from collector_runtime.max_user_api import MaxUserClient

    client = MaxUserClient(phone, str(path), request_timeout_seconds=600)
    try:
        await client.authorize_interactive()
    finally:
        await client.close()


def session_step(phase: str, state: Path, phone: str) -> None:
    if phase not in {"prepare", "verify", "activate"} or not phone:
        raise SystemExit("Неверные параметры входа MAX")
    current = state / "max.session.db"
    fresh = state / "max.session.new.db"
    _check_journals(fresh)
    if phase == "prepare":
        resume = os.path.lexists(fresh) and _has_token(fresh, phone)
        if resume:
            print("Проверяю сохранённую сессию у MAX.", flush=True)
        else:
            print("Дождитесь SMS и введите код.", flush=True)
        try:
            # PyMax использует сохранённый токен, если он есть. Вход проверяем
            # до остановки сборщика, включая возобновление после разрыва SSH.
            asyncio.run(_login(fresh, phone))
        except Exception as error:
            if not resume or getattr(error, "error", None) != "login.token":
                raise
            _check_journals(fresh)
            _private_file(fresh)
            fresh.rename(state / f"max.session.new.db.revoked-{datetime.now():%Y%m%dT%H%M%S%f}")
            print("MAX отклонил сохранённую сессию. Дождитесь SMS и введите код.", flush=True)
            asyncio.run(_login(fresh, phone))
        _check_journals(fresh)
    if not _has_token(fresh, phone):
        raise SystemExit("В новой сессии MAX нет токена")
    if phase != "activate":
        return

    # После остановки службы сохраняем прежний файл. До атомарного replace
    # старое имя остаётся рабочим даже при ошибке копирования или переименования.
    _check_journals(current)
    if os.path.lexists(current):
        _private_file(current)
        backup = state / f"max.session.db.revoked-{datetime.now():%Y%m%dT%H%M%S%f}"
        with current.open("rb") as source, open(backup, "xb", opener=_open_private) as target:
            shutil.copyfileobj(source, target)
            target.flush()
            os.fsync(target.fileno())
        print(f"Старая сессия: {backup}")
    os.replace(fresh, current)


def _open_private(path: str, flags: int) -> int:
    return os.open(path, flags, 0o600)


if __name__ == "__main__":
    os.umask(0o077)
    session_step(sys.argv[1], Path(sys.argv[2]), os.environ["MAX_USER_PHONE"])
