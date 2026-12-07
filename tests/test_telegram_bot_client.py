"""Настройки и клиент Telegram Bot API: токен не утекает, 429 и 403 разобраны."""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import httpx
import pytest

from telegram_bot.config import BotConfig
from telegram_bot.telegram import BotBlocked, CannotInitiate, TelegramClient, TelegramError

# Заведомо поддельное значение: в реальных файлах токена нет.
TOKEN = "123:abc"


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    token_file = tmp_path / "token"
    token_file.write_text("\n" + TOKEN + "\n\n", encoding="utf-8")
    env = {
        "TELEGRAM_BOT_TOKEN_FILE": str(token_file),
        "TELEGRAM_BOT_ADMIN_IDS": "11, 22",
        "TELEGRAM_BOT_DSN": "postgresql://bot@db/app",
    }
    env.update(extra)
    return env


def test_token_file_first_non_empty_line(tmp_path):
    config = BotConfig.from_env(_env(tmp_path))
    assert config.token == TOKEN
    assert config.admin_ids == frozenset({11, 22})
    assert config.api_base_url == "http://127.0.0.1:8080"
    assert config.spool_dir == Path("/var/lib/m-ranked/telegram-bot/inbox")
    assert config.timezone == "Europe/Moscow"
    assert TOKEN not in repr(config)

    overridden = BotConfig.from_env(_env(
        tmp_path,
        TELEGRAM_BOT_API_BASE_URL="http://api.test:9000",
        TELEGRAM_BOT_SPOOL_DIR=str(tmp_path / "spool"),
    ))
    assert overridden.api_base_url == "http://api.test:9000"
    assert overridden.spool_dir == tmp_path / "spool"


def test_missing_token_file_names_path_not_token(tmp_path):
    missing = tmp_path / "нет-такого-файла"
    with pytest.raises(SystemExit) as raised:
        BotConfig.from_env(_env(tmp_path, TELEGRAM_BOT_TOKEN_FILE=str(missing)))
    assert str(missing) in str(raised.value)


def test_empty_token_file_exits(tmp_path):
    empty = tmp_path / "empty"
    empty.write_text("\n  \n", encoding="utf-8")
    with pytest.raises(SystemExit) as raised:
        BotConfig.from_env(_env(tmp_path, TELEGRAM_BOT_TOKEN_FILE=str(empty)))
    assert str(empty) in str(raised.value)


@pytest.mark.parametrize("name", [
    "TELEGRAM_BOT_TOKEN_FILE", "TELEGRAM_BOT_DSN",
])
def test_required_env_missing_exits(tmp_path, name):
    env = _env(tmp_path)
    del env[name]
    with pytest.raises(SystemExit) as raised:
        BotConfig.from_env(env)
    assert name in str(raised.value)


@pytest.mark.parametrize("raw", [None, "", "  ", " , "])
def test_empty_admin_ids_is_bootstrap_mode(tmp_path, raw):
    env = _env(tmp_path)
    if raw is None:
        del env["TELEGRAM_BOT_ADMIN_IDS"]
    else:
        env["TELEGRAM_BOT_ADMIN_IDS"] = raw
    assert BotConfig.from_env(env).admin_ids == frozenset()


def test_bad_admin_ids_exit(tmp_path):
    with pytest.raises(SystemExit):
        BotConfig.from_env(_env(tmp_path, TELEGRAM_BOT_ADMIN_IDS="11,abc"))


class Recorder:
    """MockTransport, который отдаёт заготовленные ответы по очереди."""

    def __init__(self, *responses: httpx.Response | Exception) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def body(self, index: int = 0) -> dict:
        return json.loads(self.requests[index].content)


def ok(result) -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "result": result})


def fail(code: int, description: str, **parameters) -> httpx.Response:
    body: dict = {"ok": False, "error_code": code, "description": description}
    if parameters:
        body["parameters"] = parameters
    return httpx.Response(code, json=body)


def _client(recorder: Recorder, sleeps: list[float] | None = None) -> TelegramClient:
    async def sleep(seconds: float) -> None:
        if sleeps is not None:
            sleeps.append(seconds)

    return TelegramClient(
        TOKEN, transport=httpx.MockTransport(recorder), sleep=sleep,
    )


def _run(coro_factory):
    async def scenario():
        return await coro_factory()

    return asyncio.run(scenario())


def test_send_uses_html_without_previews():
    recorder = Recorder(ok({"message_id": 7}))
    keyboard = [[{"text": "Да", "callback_data": "y"}]]

    async def go():
        client = _client(recorder)
        try:
            return await client.send_message(5, "<b>привет</b>", keyboard)
        finally:
            await client.aclose()

    assert _run(go) == {"message_id": 7}
    body = recorder.body()
    assert body["chat_id"] == 5
    assert body["text"] == "<b>привет</b>"
    assert body["parse_mode"] == "HTML"
    assert body["disable_web_page_preview"] is True
    assert body["reply_markup"] == {"inline_keyboard": keyboard}
    assert recorder.requests[0].url.path == f"/bot{TOKEN}/sendMessage"


def test_send_without_keyboard_has_no_reply_markup():
    recorder = Recorder(ok({"message_id": 1}))

    async def go():
        async with _client(recorder) as client:
            await client.send_message(5, "x")

    _run(go)
    assert "reply_markup" not in recorder.body()


def test_edit_message_html_and_keyboard():
    recorder = Recorder(ok(True))
    keyboard = [[{"text": "x", "callback_data": "x"}]]

    async def go():
        async with _client(recorder) as client:
            return await client.edit_message(5, 9, "t", keyboard)

    assert _run(go) is None
    body = recorder.body()
    assert recorder.requests[0].url.path.endswith("/editMessageText")
    assert body["message_id"] == 9
    assert body["parse_mode"] == "HTML"
    assert body["disable_web_page_preview"] is True
    assert body["reply_markup"] == {"inline_keyboard": keyboard}


def test_get_updates_params_and_long_read_timeout():
    recorder = Recorder(ok([{"update_id": 3}]), ok([]))

    async def go():
        async with _client(recorder) as client:
            first = await client.get_updates(None)
            second = await client.get_updates(4, timeout=10)
            return first, second

    first, second = _run(go)
    assert first == [{"update_id": 3}]
    assert second == []
    assert recorder.body(0) == {"timeout": 50}
    assert recorder.body(1) == {"offset": 4, "timeout": 10}
    # Чтение должно жить дольше, чем держит запрос long polling.
    assert recorder.requests[0].extensions["timeout"]["read"] > 50
    assert recorder.requests[1].extensions["timeout"]["read"] > 10


def test_answer_callback_set_commands_leave_chat():
    recorder = Recorder(ok(True), ok(True), ok(True), ok(True))
    scope = {"type": "chat", "chat_id": 5}

    async def go():
        async with _client(recorder) as client:
            await client.answer_callback("cb1", "готово")
            await client.answer_callback("cb2")
            await client.set_commands([("start", "Начать")], scope)
            await client.leave_chat(5)

    _run(go)
    assert recorder.body(0) == {"callback_query_id": "cb1", "text": "готово"}
    assert recorder.body(1) == {"callback_query_id": "cb2"}
    assert recorder.body(2) == {
        "commands": [{"command": "start", "description": "Начать"}],
        "scope": scope,
    }
    assert recorder.body(3) == {"chat_id": 5}


def test_retry_after_429_once():
    recorder = Recorder(fail(429, "Too Many Requests: retry after 1", retry_after=1), ok({"message_id": 1}))
    sleeps: list[float] = []

    async def go():
        async with _client(recorder, sleeps) as client:
            return await client.send_message(5, "x")

    assert _run(go) == {"message_id": 1}
    assert sleeps == [1]
    assert len(recorder.requests) == 2


def test_second_429_raises_telegram_error():
    recorder = Recorder(
        fail(429, "Too Many Requests", retry_after=1),
        fail(429, "Too Many Requests", retry_after=1),
    )
    sleeps: list[float] = []

    async def go():
        async with _client(recorder, sleeps) as client:
            await client.send_message(5, "x")

    with pytest.raises(TelegramError):
        _run(go)
    assert sleeps == [1]
    assert len(recorder.requests) == 2


def test_not_modified_is_ignored():
    recorder = Recorder(fail(400, "Bad Request: message is not modified: specified new message content"))

    async def go():
        async with _client(recorder) as client:
            return await client.edit_message(5, 9, "t")

    assert _run(go) is None


@pytest.mark.parametrize(("chat_id", "response"), [
    (42, fail(403, "Forbidden: bot was blocked by the user")),
    (-500, fail(400, "Bad Request: chat not found")),
])
def test_forbidden_raises_bot_blocked(chat_id, response):
    recorder = Recorder(response)

    async def go():
        async with _client(recorder) as client:
            await client.send_message(chat_id, "x")

    with pytest.raises(BotBlocked) as raised:
        _run(go)
    assert raised.value.chat_id == chat_id
    assert isinstance(raised.value, TelegramError)


@pytest.mark.parametrize("response", [
    fail(403, "Forbidden: bot can't initiate conversation with a user"),
    fail(400, "Bad Request: chat not found"),
])
def test_cannot_initiate_is_not_blocked(response):
    recorder = Recorder(response)

    async def go():
        async with _client(recorder) as client:
            await client.send_message(42, "x")

    with pytest.raises(CannotInitiate) as raised:
        _run(go)
    assert raised.value.chat_id == 42
    assert isinstance(raised.value, TelegramError) and not isinstance(raised.value, BotBlocked)


def test_get_me():
    recorder = Recorder(ok({"id": 1, "is_bot": True, "username": "m_ranked_bot"}))

    async def go():
        async with _client(recorder) as client:
            return await client.get_me()

    assert _run(go)["username"] == "m_ranked_bot"
    assert recorder.requests[0].url.path.endswith("/getMe")


def test_other_api_error_is_telegram_error_not_blocked():
    recorder = Recorder(fail(400, "Bad Request: can't parse entities"))

    async def go():
        async with _client(recorder) as client:
            await client.send_message(5, "<x")

    with pytest.raises(TelegramError) as raised:
        _run(go)
    assert not isinstance(raised.value, BotBlocked)
    assert "can't parse entities" in str(raised.value)


def test_non_json_response_is_telegram_error():
    recorder = Recorder(httpx.Response(502, text="<html>bad gateway</html>"))

    async def go():
        async with _client(recorder) as client:
            await client.send_message(5, "x")

    with pytest.raises(TelegramError):
        _run(go)


def test_token_never_in_errors_or_logs(caplog):
    caplog.set_level(logging.DEBUG)
    url_with_token = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    recorder = Recorder(
        httpx.ConnectError(f"boom {url_with_token}"),
        httpx.ReadTimeout(f"slow {url_with_token}"),
        fail(400, "Bad Request: nope"),
        fail(403, "Forbidden: bot was blocked by the user"),
        ok({"message_id": 1}),
    )
    errors: list[BaseException] = []

    async def go():
        client = _client(recorder)
        async with client:
            for _ in range(4):
                try:
                    await client.send_message(5, "x")
                except TelegramError as error:
                    errors.append(error)
            await client.send_message(5, "x")
            assert TOKEN not in repr(client)

    _run(go)
    assert len(errors) == 4
    for error in errors:
        assert TOKEN not in str(error)
        assert TOKEN not in repr(error)
        # Исходное исключение httpx несёт URL с токеном — цепочку обрываем.
        assert error.__cause__ is None
        assert error.__suppress_context__ or error.__context__ is None
    assert TOKEN not in caplog.text


# --- sendPhoto -------------------------------------------------------------

PNG = b"\x89PNG\r\n\x1a\nfake-cover"


def _multipart_fields(request: httpx.Request) -> dict[str, tuple[str | None, bytes]]:
    """Разбор multipart/form-data: имя поля → (имя файла, содержимое)."""
    content_type = request.headers["content-type"]
    assert content_type.startswith("multipart/form-data")
    boundary = content_type.split("boundary=", 1)[1].encode()
    fields: dict[str, tuple[str | None, bytes]] = {}
    for part in request.content.split(b"--" + boundary)[1:-1]:
        head, _, body = part.strip(b"\r\n").partition(b"\r\n\r\n")
        disposition = next(line for line in head.split(b"\r\n")
                           if line.lower().startswith(b"content-disposition"))
        name = disposition.split(b'name="', 1)[1].split(b'"', 1)[0].decode()
        filename = (disposition.split(b'filename="', 1)[1].split(b'"', 1)[0].decode()
                    if b'filename="' in disposition else None)
        fields[name] = (filename, body)
    return fields


def test_send_photo_uploads_bytes_as_multipart():
    recorder = Recorder(ok({"message_id": 8, "photo": [{"file_id": "a"}]}))

    async def go():
        async with _client(recorder) as client:
            return await client.send_photo(5, PNG, "<b>Дайджест · Дельта</b>")

    assert _run(go) == {"message_id": 8, "photo": [{"file_id": "a"}]}
    request = recorder.requests[0]
    assert request.url.path == f"/bot{TOKEN}/sendPhoto"
    fields = _multipart_fields(request)
    assert fields["photo"] == ("cover.png", PNG)
    assert fields["caption"] == (None, "<b>Дайджест · Дельта</b>".encode())
    assert fields["chat_id"] == (None, b"5")
    assert fields["parse_mode"] == (None, b"HTML")


def test_send_photo_by_file_id():
    recorder = Recorder(ok({"message_id": 9}))

    async def go():
        async with _client(recorder) as client:
            await client.send_photo(5, "file-id-1", "подпись")

    _run(go)
    body = recorder.body()
    assert body == {"chat_id": 5, "photo": "file-id-1", "caption": "подпись", "parse_mode": "HTML"}


@pytest.mark.parametrize(("chat_id", "response", "error"), [
    (42, fail(403, "Forbidden: bot was blocked by the user"), BotBlocked),
    (-500, fail(400, "Bad Request: chat not found"), BotBlocked),
    (42, fail(400, "Bad Request: chat not found"), CannotInitiate),
    (42, fail(403, "Forbidden: bot can't initiate conversation with a user"), CannotInitiate),
    (42, fail(400, "Bad Request: wrong file identifier"), TelegramError),
])
@pytest.mark.parametrize("photo", [PNG, "file-id-1"])
def test_send_photo_errors_like_send_message(chat_id, response, error, photo):
    recorder = Recorder(response)

    async def go():
        async with _client(recorder) as client:
            await client.send_photo(chat_id, photo, "x")

    with pytest.raises(error) as raised:
        _run(go)
    if error is TelegramError:
        assert not isinstance(raised.value, (BotBlocked, CannotInitiate))
    else:
        assert raised.value.chat_id == chat_id


def test_send_photo_upload_retries_after_429_with_same_file():
    sleeps: list[float] = []
    recorder = Recorder(fail(429, "Too Many Requests", retry_after=2), ok({"message_id": 1}))

    async def go():
        async with _client(recorder, sleeps) as client:
            await client.send_photo(5, PNG, "x")

    _run(go)
    assert sleeps == [2.0]
    assert [_multipart_fields(r)["photo"] for r in recorder.requests] == [("cover.png", PNG)] * 2


def test_send_photo_token_not_in_errors(caplog):
    caplog.set_level(logging.DEBUG)
    recorder = Recorder(httpx.ConnectError(f"boom https://api.telegram.org/bot{TOKEN}/sendPhoto"))

    async def go():
        async with _client(recorder) as client:
            await client.send_photo(5, PNG, "x")

    with pytest.raises(TelegramError) as raised:
        _run(go)
    assert TOKEN not in str(raised.value) and raised.value.__cause__ is None
    assert TOKEN not in caplog.text


def test_send_photo_supports_inline_keyboard_bytes_and_file_id():
    keyboard = [[{"text": "✅ Топ-5", "callback_data": "v|t|w"}]]
    recorder = Recorder(ok({"message_id": 10}), ok({"message_id": 11}))

    async def go():
        async with _client(recorder) as client:
            await client.send_photo(5, PNG, "<b>Топ-5</b>", keyboard)
            await client.send_photo(5, "file-id-2", "<b>Топ-5</b>", keyboard)

    _run(go)
    fields = _multipart_fields(recorder.requests[0])
    assert json.loads(fields["reply_markup"][1].decode()) == {"inline_keyboard": keyboard}
    body = recorder.body(1)
    assert body["reply_markup"] == {"inline_keyboard": keyboard}


def test_edit_message_media_uploads_multipart_photo_and_keyboard():
    keyboard = [[{"text": "✅ Соседи", "callback_data": "v|p|m"}]]
    recorder = Recorder(
        ok({"message_id": 12}),
        fail(400, "Bad Request: message is not modified"),
    )

    async def go():
        async with _client(recorder) as client:
            await client.edit_message_media(5, 12, PNG, "<b>Соседи</b>", keyboard)
            await client.edit_message_media(5, 12, PNG, "<b>Соседи</b>", keyboard)

    _run(go)
    request = recorder.requests[0]
    assert request.url.path == f"/bot{TOKEN}/editMessageMedia"
    fields = _multipart_fields(request)
    assert fields["chat_id"] == (None, b"5")
    assert fields["message_id"] == (None, b"12")
    assert fields["photo"] == ("cover.png", PNG)
    assert json.loads(fields["media"][1].decode()) == {
        "type": "photo",
        "media": "attach://photo",
        "caption": "<b>Соседи</b>",
        "parse_mode": "HTML",
    }
    assert json.loads(fields["reply_markup"][1].decode()) == {"inline_keyboard": keyboard}
