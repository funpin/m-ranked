"""Команды, кнопки, доступ и подключение чата: Bot на подделках Telegram и API."""
from __future__ import annotations

import asyncio
import copy
import json
import logging
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from telegram_bot.access import Access, access_for, allowed
from telegram_bot.config import BotConfig
from telegram_bot.handlers import Bot
from telegram_bot.render import Message, decode_callback, encode_callback
from telegram_bot.source import SourceUnavailable
from telegram_bot.status import render_status
from telegram_bot.store import OUR_INSTITUTION, MemoryStore, Recipient
from telegram_bot.telegram import BotBlocked, CannotInitiate, TelegramError
from telegram_bot.words import Institution, TopQuery

FIXTURES = Path(__file__).parent / "fixtures" / "telegram_bot"
OUR_ID = 4
ADMIN = 7
PERSON = 21
STRANGER = 99
GROUP = -500
NOW = datetime(2026, 10, 16, 15, 0, tzinfo=timezone.utc).timestamp()


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeTelegram:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.blocked: set[int] = set()
        self.failing: set[int] = set()
        self.not_started: set[int] = set()
        self.photo_failing: set[int] = set()  # только sendPhoto отвечает TelegramError
        self.file_id_failing: set[int] = set()  # sendPhoto по file_id отвечает TelegramError
        self.edit_error: Exception | None = None
        self.username = "m_ranked_bot"
        self._next_id = 100

    def of(self, name: str) -> list[tuple]:
        return [call for call in self.calls if call[0] == name]

    async def send_message(self, chat_id, text, keyboard=None):
        if chat_id in self.blocked:
            raise BotBlocked(chat_id)
        if chat_id in self.failing:
            raise TelegramError("sendMessage: Telegram ответил 500")
        if chat_id in self.not_started:
            raise CannotInitiate(chat_id)
        self._next_id += 1
        self.calls.append(("send", chat_id, text, keyboard, self._next_id))
        return {"message_id": self._next_id, "chat": {"id": chat_id}}

    async def send_photo(self, chat_id, photo, caption, keyboard=None):
        if chat_id in self.blocked:
            raise BotBlocked(chat_id)
        if chat_id in self.failing or chat_id in self.photo_failing or (
                isinstance(photo, str) and chat_id in self.file_id_failing):
            raise TelegramError("sendPhoto: Telegram ответил 400")
        if chat_id in self.not_started:
            raise CannotInitiate(chat_id)
        self._next_id += 1
        self.calls.append(("photo", chat_id, photo, caption, self._next_id, keyboard))
        # Как в Bot API: несколько размеров; самый большой — не обязательно последний.
        return {"message_id": self._next_id, "chat": {"id": chat_id}, "photo": [
            {"file_id": f"small-{self._next_id}", "width": 90, "height": 45, "file_size": 900},
            {"file_id": f"big-{self._next_id}", "width": 1280, "height": 640, "file_size": 90000},
            {"file_id": f"mid-{self._next_id}", "width": 320, "height": 160, "file_size": 9000},
        ]}

    async def edit_message(self, chat_id, message_id, text, keyboard=None):
        if self.edit_error is not None:
            raise self.edit_error
        self.calls.append(("edit", chat_id, message_id, text, keyboard))

    async def edit_message_media(self, chat_id, message_id, photo, caption, keyboard=None):
        if self.edit_error is not None:
            raise self.edit_error
        self.calls.append(("edit_media", chat_id, message_id, photo, caption, keyboard))

    async def get_me(self):
        return {"id": 1, "is_bot": True, "username": self.username}

    async def answer_callback(self, callback_id, text=None):
        self.calls.append(("answer", callback_id, text))

    async def set_commands(self, commands, scope):
        self.calls.append(("commands", [name for name, _ in commands], scope))

    async def leave_chat(self, chat_id):
        self.calls.append(("leave", chat_id))


class FakeSource:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.dashboard_periods: list[str] = []
        self.down = False
        self.body: dict | None = None

    def _call(self, name: str) -> None:
        self.calls.append(name)
        if self.down:
            raise SourceUnavailable(f"{name}: ConnectError")

    async def institutions(self) -> list[Institution]:
        self._call("institutions")
        return [Institution(e["legacyId"], e.get("shortName"), e["canonicalName"])
                for e in fixture("findings_all.json")["institutions"]]

    async def top_body(self, query: TopQuery, our_id: int | None) -> dict:
        self._call("top_body")
        if self.body is not None:
            return copy.deepcopy(self.body)
        return fixture("findings_all.json" if query.who == "all" else "findings_institution.json")

    async def findings(self, *, institution, platform, period, suspicious) -> dict:
        self._call("findings")
        return fixture("findings_all.json" if institution is None else "findings_institution.json")

    async def findings_all_pages(self, *, institution, platform, period, suspicious,
                                 max_pages: int = 4) -> dict:
        return await self.findings(institution=institution, platform=platform,
                                   period=period, suspicious=suspicious)

    async def dashboard(self, period: str = "7d") -> dict:
        self._call("dashboard")
        self.dashboard_periods.append(period)
        return fixture("dashboard.json")

    async def forecast(self) -> dict | None:
        self._call("forecast")
        return fixture("forecast.json")


def make_bot(*, our: int | None = OUR_ID, recipients: list[Recipient] | None = None):
    telegram, source, store = FakeTelegram(), FakeSource(), MemoryStore()
    config = BotConfig(token="test-token", admin_ids=frozenset({ADMIN}), api_base_url="http://api.test",
                       dsn="postgresql://test", spool_dir=Path("/nonexistent"))
    bot = Bot(telegram, source, store, config, clock=lambda: NOW)

    async def seed() -> None:
        if our is not None:
            await store.set_setting(OUR_INSTITUTION, our, ADMIN)
        for recipient in recipients if recipients is not None else [
            Recipient(ADMIN, "person", "админ", is_admin=True, alerts=True),
            Recipient(PERSON, "person", "человек", digest=True),
            Recipient(GROUP, "chat", "рабочий чат", digest=True, spike=True, anomaly=True),
        ]:
            await store.upsert_recipient(recipient, None)

    asyncio.run(seed())
    return bot, telegram, source, store


def private_message(user: int, text: str, **extra) -> dict:
    return {"update_id": 1, "message": {"message_id": 5, "chat": {"id": user, "type": "private"},
                                         "from": {"id": user, "first_name": "Имя"}, "text": text, **extra}}


def group_message(user: int, text: str, chat: int = GROUP) -> dict:
    return {"update_id": 1, "message": {"message_id": 5, "chat": {"id": chat, "type": "supergroup",
                                                                  "title": "Группа"},
                                         "from": {"id": user, "first_name": "Имя"}, "text": text}}


def callback(user: int, chat: int, message_id: int, data: str, chat_type: str = "private") -> dict:
    return {"update_id": 2, "callback_query": {
        "id": "cb1", "from": {"id": user}, "data": data,
        "message": {"message_id": message_id, "chat": {"id": chat, "type": chat_type}}}}


def handle(bot: Bot, update: dict) -> None:
    asyncio.run(bot.handle(update))


def sent_texts(telegram: FakeTelegram, chat_id: int | None = None) -> list[str]:
    return [call[2] for call in telegram.of("send") if chat_id is None or call[1] == chat_id]


def buttons(keyboard: list[list[dict]] | None) -> list[dict]:
    return [button for row in keyboard or [] for button in row]


def button_by_text(keyboard, fragment: str) -> dict:
    found = [b for b in buttons(keyboard) if fragment in b["text"]]
    assert found, f"нет кнопки «{fragment}» среди {[b['text'] for b in buttons(keyboard)]}"
    return found[0]


# --- доступ ----------------------------------------------------------------

def _access(**kwargs) -> Access:
    base = dict(user_id=1, chat_id=1, private=True, admin=False, alerts=False,
                known_person=False, known_chat=False)
    return Access(**{**base, **kwargs})


def test_allowed_matrix():
    stranger = _access()
    person = _access(known_person=True)
    alerts_person = _access(known_person=True, alerts=True)
    admin = _access(known_person=True, admin=True, alerts=True)
    group = _access(private=False, chat_id=GROUP, known_chat=True)
    alerts_in_group = _access(private=False, chat_id=GROUP, known_chat=True, known_person=True, alerts=True,
                              admin=True)
    for command in ("top", "week", "digest", "views", "help"):
        assert not allowed(command, stranger)
        assert allowed(command, person) and allowed(command, group) and allowed(command, admin)
    for command in ("id", "start"):
        for access in (stranger, person, group, admin):
            assert allowed(command, access)
    assert allowed("status", alerts_person) and allowed("status", admin)
    assert not allowed("status", person) and not allowed("status", group)
    assert not allowed("status", alerts_in_group)
    assert allowed("settings", admin)
    assert not allowed("settings", alerts_person) and not allowed("settings", alerts_in_group)
    assert not allowed("abracadabra", admin)


def test_access_for_checks_chat_and_person():
    recipients = [Recipient(ADMIN, "person", "a", is_admin=True, alerts=True),
                  Recipient(GROUP, "chat", "g")]
    in_group = access_for(group_message(STRANGER, "/top")["message"], recipients)
    assert in_group == Access(STRANGER, GROUP, False, False, False, False, True)
    admin_in_private = access_for(private_message(ADMIN, "/top")["message"], recipients)
    assert admin_in_private == Access(ADMIN, ADMIN, True, True, True, True, False)
    # Чат с отрицательным id в личке не перепутать с человеком.
    other_group = access_for(group_message(ADMIN, "/top", chat=-600)["message"], recipients)
    assert other_group.known_chat is False and other_group.known_person is True
    # От имени чата: «from» — служебный бот, человека нет, а чат — свой.
    anonymous = {**group_message(ADMIN, "/top")["message"], "sender_chat": {"id": GROUP}}
    assert access_for(anonymous, recipients) == Access(None, GROUP, False, False, False, False, True)


# --- команды ---------------------------------------------------------------

def test_stranger_gets_only_id_hint():
    bot, telegram, source, _ = make_bot()
    handle(bot, private_message(STRANGER, "/top все тг"))
    texts = sent_texts(telegram)
    assert len(texts) == 1 and "\n" not in texts[0] and "/id" in texts[0]
    assert source.calls == []
    handle(bot, private_message(STRANGER, "/id"))
    assert str(STRANGER) in sent_texts(telegram)[-1]
    handle(bot, private_message(STRANGER, "/start"))
    assert str(STRANGER) in sent_texts(telegram)[-1]
    assert source.calls == []


def test_bootstrap_mode_without_admins(caplog):
    bot, telegram, source, store = make_bot(recipients=[])
    bot.config = replace(bot.config, admin_ids=frozenset())
    with caplog.at_level(logging.WARNING):
        asyncio.run(bot.setup())
    assert "администраторы не заданы" in caplog.text
    assert asyncio.run(store.recipients()) == []
    handle(bot, private_message(STRANGER, "/id"))
    assert str(STRANGER) in sent_texts(telegram)[-1]
    handle(bot, private_message(STRANGER, "/top все тг"))
    assert "/id" in sent_texts(telegram)[-1] and "Лучшие" not in sent_texts(telegram)[-1]
    assert source.calls == []


def test_group_member_can_top():
    bot, telegram, source, _ = make_bot()
    handle(bot, group_message(STRANGER, "/top@m_ranked_bot все тг"))
    sends = telegram.of("send")
    assert len(sends) == 1 and sends[0][1] == GROUP
    assert "Лучшие посты всех вузов" in sends[0][2]
    keyboard = sends[0][3]
    assert keyboard and all(b["callback_data"].startswith("t|") for b in buttons(keyboard))
    assert "top_body" in source.calls


def test_status_refused_in_group():
    bot, telegram, _, store = make_bot()
    # MemoryStore.status_rows режет окно по настоящим часам.
    store.host_samples.append({"observed_at": datetime.now(timezone.utc) - timedelta(seconds=60),
                               "sample": {"disk": {"total": 100 * 10**9, "free": 40 * 10**9}}})
    handle(bot, group_message(ADMIN, "/status"))
    refusal = sent_texts(telegram, GROUP)
    assert len(refusal) == 1 and "Диск" not in refusal[0] and "личк" in refusal[0]
    handle(bot, private_message(PERSON, "/status"))  # человек не в списке тревог
    assert "Диск" not in sent_texts(telegram, PERSON)[-1]
    handle(bot, private_message(ADMIN, "/status"))
    rows = asyncio.run(store.status_rows(3 * 3600 + 900))
    assert rows
    expected = render_status(rows, NOW)
    sent = telegram.of("send")[-1]
    assert sent[1] == ADMIN and sent[2] == expected.text and sent[3] == expected.keyboard
    assert button_by_text(sent[3], "Обновить")["callback_data"] == "st|r"


def status_store(store) -> None:
    store.host_samples.append({"observed_at": datetime.now(timezone.utc) - timedelta(seconds=60),
                               "sample": {"disk": {"total": 100 * 10**9, "free": 40 * 10**9}}})


def test_status_refresh_edits_same_message():
    bot, telegram, _, store = make_bot()
    status_store(store)
    handle(bot, private_message(ADMIN, "/status"))
    sent = telegram.of("send")[-1]
    handle(bot, callback(ADMIN, ADMIN, sent[4], "st|r"))
    edits = telegram.of("edit")
    assert len(edits) == 1 and edits[0][1] == ADMIN and edits[0][2] == sent[4]
    assert "Состояние m-ranked" in edits[0][3]
    assert button_by_text(edits[0][4], "Обновить")["callback_data"] == "st|r"
    assert telegram.of("answer") == [("answer", "cb1", "обновлено")]
    assert len(telegram.of("send")) == 1


def test_status_refresh_answers_even_if_edit_fails():
    bot, telegram, _, store = make_bot()
    status_store(store)
    telegram.edit_error = TelegramError("editMessageText: Telegram ответил 500")
    handle(bot, callback(ADMIN, ADMIN, 55, "st|r"))
    assert telegram.of("answer") == [("answer", "cb1", "обновлено")]


def test_status_refresh_refused_in_group_and_for_non_alerts():
    bot, telegram, _, store = make_bot()
    status_store(store)
    handle(bot, callback(ADMIN, GROUP, 55, "st|r", chat_type="supergroup"))  # в группе
    handle(bot, callback(PERSON, PERSON, 56, "st|r"))  # не в списке тревог
    handle(bot, callback(STRANGER, STRANGER, 57, "st|r"))  # чужой
    assert telegram.of("edit") == []
    assert telegram.of("answer") == [("answer", "cb1", "недоступно")] * 3


def test_callback_edits_same_message():
    bot, telegram, _, _ = make_bot()
    handle(bot, private_message(PERSON, "/top"))
    sent = telegram.of("send")[-1]
    message_id, keyboard = sent[4], sent[3]
    pressed = button_by_text(keyboard, "Все вузы")
    handle(bot, callback(PERSON, PERSON, message_id, pressed["callback_data"]))
    edits = telegram.of("edit")
    assert len(edits) == 1 and edits[0][1] == PERSON and edits[0][2] == message_id
    assert "Лучшие посты всех вузов" in edits[0][3]
    assert button_by_text(edits[0][4], "Все вузы")["text"] == "✅ Все вузы"
    assert button_by_text(edits[0][4], "Наши")["text"] == "⬜ Наши"
    assert telegram.of("answer") == [("answer", "cb1", None)]
    assert len(telegram.of("send")) == 1


def test_callback_with_long_answer_sends_new_messages():
    bot, telegram, source, _ = make_bot()
    item = fixture("findings_all.json")["items"][0]
    body = fixture("findings_all.json")
    body["items"] = [{**item, "institutionShortName": f"Очень длинное название университета {n} " * 5}
                     for n in range(20)]
    source.body = body
    data = encode_callback(TopQuery(who="all", count=20))
    handle(bot, callback(PERSON, PERSON, 55, data))
    sends = telegram.of("send")
    assert len(sends) > 1 and telegram.of("edit") == []
    assert sends[-1][3] is not None and all(call[3] is None for call in sends[:-1])
    assert telegram.of("answer") == [("answer", "cb1", "ответ ниже")]


def test_callback_refused_for_stranger_and_stale_data():
    bot, telegram, source, _ = make_bot()
    handle(bot, callback(STRANGER, STRANGER, 55, encode_callback(TopQuery())))
    assert telegram.of("edit") == [] and source.calls == []
    assert telegram.of("answer")[-1][2]
    handle(bot, callback(PERSON, PERSON, 55, "t|garbage"))
    assert telegram.of("edit") == [] and telegram.of("answer")[-1][2]


def test_unknown_word_line():
    bot, telegram, _, _ = make_bot()
    handle(bot, private_message(PERSON, "/top абырвалг тг"))
    text = sent_texts(telegram)[-1]
    assert "не понял: абырвалг" in text and "/help" in text
    assert text.count("не понял") == 1
    assert "Наши лучшие посты · Telegram" in text


def test_top_without_slash_in_private():
    bot, telegram, _, _ = make_bot()
    handle(bot, private_message(PERSON, "топ все"))
    assert "Лучшие посты всех вузов" in sent_texts(telegram)[-1]


def test_group_needs_slash_and_chatter_costs_no_db_read():
    bot, telegram, source, store = make_bot()
    reads = []
    original = store.recipients

    async def counted():
        reads.append(1)
        return await original()

    store.recipients = counted
    handle(bot, group_message(STRANGER, "топ все"))
    handle(bot, group_message(STRANGER, "просто болтовня"))
    assert telegram.of("send") == [] and reads == [] and source.calls == []
    handle(bot, group_message(STRANGER, "/top все"))
    assert "Лучшие посты всех вузов" in sent_texts(telegram, GROUP)[-1] and reads


def test_group_commands_for_other_bots_ignored():
    bot, telegram, _, _ = make_bot()
    asyncio.run(bot.setup())
    for text in ("/top@other_bot", "/status@other_bot", "/help@other_bot"):
        handle(bot, group_message(ADMIN, text))
    assert sent_texts(telegram, GROUP) == []
    handle(bot, group_message(STRANGER, "/top@M_Ranked_Bot все"))
    assert "Лучшие посты всех вузов" in sent_texts(telegram, GROUP)[-1]
    handle(bot, group_message(STRANGER, "/help"))
    assert len(sent_texts(telegram, GROUP)) == 2


def test_ambiguous_institution_asks_which():
    bot, telegram, source, _ = make_bot()
    handle(bot, private_message(PERSON, "/top университет"))
    sent = telegram.of("send")[-1]
    assert "Какой" in sent[2] and "top_body" not in source.calls
    choices = [decode_callback(b["callback_data"]) for b in buttons(sent[3])]
    assert {query.institution for query, _ in choices} == {4, 11, 12, 13}
    assert all(query.who == "institution" for query, _ in choices)
    assert all(author is None for _, author in choices)  # в личке замок не нужен


# --- замок на автора меню ---------------------------------------------------

FOREIGN_MENU = "Это меню вызвал другой участник — напишите свой /top"


def group_callback(user: int, data: str, message_id: int = 55) -> dict:
    return callback(user, GROUP, message_id, data, chat_type="supergroup")


def authors(keyboard) -> set:
    return {decode_callback(b["callback_data"])[1] for b in buttons(keyboard)}


def test_group_menu_obeys_only_its_author():
    bot, telegram, source, _ = make_bot()
    handle(bot, group_message(STRANGER, "/top"))
    sent = telegram.of("send")[-1]
    assert authors(sent[3]) == {STRANGER}
    pressed = button_by_text(sent[3], "Все вузы")["callback_data"]
    calls_before = list(source.calls)
    handle(bot, group_callback(PERSON, pressed, sent[4]))
    assert telegram.of("edit") == []
    assert telegram.of("answer") == [("answer", "cb1", FOREIGN_MENU)]
    assert source.calls == calls_before  # чужое нажатие не читает API
    handle(bot, group_callback(STRANGER, pressed, sent[4]))
    edits = telegram.of("edit")
    assert len(edits) == 1 and "Лучшие посты всех вузов" in edits[0][3]
    assert authors(edits[0][4]) == {STRANGER}  # новое меню тоже под замком
    assert telegram.of("answer")[-1] == ("answer", "cb1", None)


def test_old_button_without_author_works_for_anyone():
    bot, telegram, _, _ = make_bot()
    handle(bot, group_callback(PERSON, "t|a|a|w||0"))
    edits = telegram.of("edit")
    assert len(edits) == 1 and "Лучшие посты всех вузов" in edits[0][3]
    assert telegram.of("answer") == [("answer", "cb1", None)]
    assert authors(edits[0][4]) == {None}


def test_no_lock_in_private():
    bot, telegram, _, _ = make_bot()
    handle(bot, private_message(PERSON, "/top"))
    assert authors(telegram.of("send")[-1][3]) == {None}
    handle(bot, callback(PERSON, PERSON, 55, encode_callback(TopQuery(who="all"), STRANGER)))
    assert len(telegram.of("edit")) == 1
    assert telegram.of("answer") == [("answer", "cb1", None)]


def test_which_one_keyboard_is_locked_too():
    bot, telegram, source, _ = make_bot()
    handle(bot, group_message(STRANGER, "/top университет"))
    sent = telegram.of("send")[-1]
    assert "Какой" in sent[2] and authors(sent[3]) == {STRANGER}
    choice = buttons(sent[3])[0]["callback_data"]
    handle(bot, group_callback(PERSON, choice, sent[4]))
    assert telegram.of("edit") == [] and telegram.of("answer")[-1][2] == FOREIGN_MENU
    assert "top_body" not in source.calls
    handle(bot, group_callback(STRANGER, choice, sent[4]))
    assert len(telegram.of("edit")) == 1 and authors(telegram.of("edit")[0][4]) == {STRANGER}


def test_anonymous_admin_menu_author_is_sender_chat():
    bot, telegram, _, _ = make_bot()
    update = group_message(ADMIN, "/top")
    update["message"]["sender_chat"] = {"id": GROUP, "type": "supergroup"}
    handle(bot, update)
    sent = telegram.of("send")[-1]
    assert authors(sent[3]) == {GROUP}
    # Кто нажал от имени чата, Telegram не говорит: такое меню слушается всех.
    handle(bot, group_callback(PERSON, button_by_text(sent[3], "Все вузы")["callback_data"], sent[4]))
    assert len(telegram.of("edit")) == 1
    assert authors(telegram.of("edit")[0][4]) == {GROUP}


def test_no_institution_yet():
    bot, telegram, source, _ = make_bot(our=None)
    handle(bot, private_message(PERSON, "/top"))
    assert sent_texts(telegram)[-1] == "админ ещё не выбрал наш вуз: /settings"
    assert "top_body" not in source.calls
    handle(bot, private_message(PERSON, "/top все"))  # «все» нашего вуза не требует
    assert "Лучшие посты всех вузов" in sent_texts(telegram)[-1]
    handle(bot, private_message(PERSON, "/week"))
    assert sent_texts(telegram)[-1] == "админ ещё не выбрал наш вуз: /settings"


def test_source_down_message():
    bot, telegram, source, _ = make_bot()
    source.down = True
    handle(bot, private_message(PERSON, "/top"))
    assert "данные временно недоступны" in sent_texts(telegram)[-1]
    handle(bot, private_message(PERSON, "/week"))
    assert "данные временно недоступны" in sent_texts(telegram)[-1]
    handle(bot, callback(PERSON, PERSON, 55, encode_callback(TopQuery())))
    assert telegram.of("edit") == []
    assert "данные временно недоступны" in telegram.of("answer")[-1][2]


def test_week_uses_snapshot_and_forecast():
    bot, telegram, source, store = make_bot()
    asyncio.run(store.save_week_snapshot(datetime(2026, 10, 9).date(),
                                         {"telegram": {"posts": 1, "views": 10, "reactions": 1}}))
    handle(bot, private_message(PERSON, "/week"))
    text = sent_texts(telegram)[-1]
    assert "20 постов (>+999 %)" in text and "Первая неделя" not in text
    assert source.calls == ["dashboard", "forecast"]


def test_week_sends_cover_then_text():
    bot, telegram, _, _ = make_bot()
    handle(bot, private_message(PERSON, "/week"))
    kinds = [call[0] for call in telegram.calls if call[0] in ("photo", "send")]
    assert kinds == ["photo", "send"]
    _, chat_id, photo, caption, _, _ = telegram.of("photo")[0]
    assert chat_id == PERSON and photo.startswith(b"\x89PNG")
    assert caption == "<b>Неделя к неделе · Дельта · 9 окт 15:00 – 16 окт 15:00 мск</b>"
    text = sent_texts(telegram, PERSON)[0]
    assert text.startswith("📅 <b>НЕДЕЛЯ</b>\n✈️ 20 постов") and "М-Рейтинг (соцсети):" in text
    assert "112,0 тыс." not in text
    assert "<blockquote><b>Всего: 127,0 тыс.</b> просм." in text
    assert "Неделя к неделе" not in text                 # шапка — только в подписи


def test_week_cover_draw_failure_sends_text_only(monkeypatch, caplog):
    from telegram_bot import cover

    def broken(data):
        raise OSError("cannot open resource /secret/path")

    monkeypatch.setattr(cover, "draw", broken)
    caplog.set_level(logging.WARNING)
    bot, telegram, _, _ = make_bot()
    handle(bot, private_message(PERSON, "/week"))
    assert telegram.of("photo") == []
    texts = sent_texts(telegram, PERSON)
    assert len(texts) == 1
    assert texts[0].startswith("<b>Неделя к неделе · Дельта · 9 окт 15:00 – 16 окт 15:00 мск</b>\n\n📅 <b>НЕДЕЛЯ</b>\n✈️ <b>112,0 тыс.</b>")
    assert "OSError" in caplog.text and "/secret/path" not in caplog.text


def test_week_photo_rejected_sends_text_only():
    bot, telegram, _, _ = make_bot()
    telegram.photo_failing = {PERSON}
    handle(bot, private_message(PERSON, "/week"))
    assert telegram.of("photo") == []
    texts = sent_texts(telegram, PERSON)
    assert len(texts) == 1 and texts[0].startswith("<b>Неделя к неделе · Дельта")


def test_help_and_digest_command():
    bot, telegram, source, _ = make_bot()
    handle(bot, private_message(ADMIN, "/help"))
    assert "/settings" in sent_texts(telegram)[-1] and "/status" in sent_texts(telegram)[-1]
    handle(bot, group_message(ADMIN, "/help"))
    assert "/settings" not in sent_texts(telegram, GROUP)[-1]
    handle(bot, private_message(PERSON, "/help"))
    assert "/status" not in sent_texts(telegram, PERSON)[-1]
    handle(bot, group_message(STRANGER, "/digest"))
    assert [call[1] for call in telegram.of("photo")] == [GROUP, GROUP]
    assert telegram.of("photo")[0][3].startswith("<b>Дайджест · Дельта")
    assert telegram.of("photo")[1][3] == "<b>Топ-5 вузов по просмотрам за неделю</b>"
    assert len(sent_texts(telegram, PERSON)) == 1  # дайджест ушёл только в тот чат
    source.down = True
    handle(bot, group_message(STRANGER, "/digest"))
    assert sent_texts(telegram, GROUP)[-1] == "данные временно недоступны, попробуйте позже"
    source.down = False

    seen = []

    async def digest_here(chat_id: int) -> None:
        seen.append(chat_id)

    bot.send_digest_here = digest_here
    handle(bot, group_message(STRANGER, "/digest"))
    assert seen == [GROUP]


# --- чаты ------------------------------------------------------------------

def membership(by: int, chat: int, old: str, new: str) -> dict:
    return {"update_id": 3, "my_chat_member": {
        "chat": {"id": chat, "type": "supergroup", "title": "Команда"},
        "from": {"id": by}, "date": 1,
        "old_chat_member": {"user": {"id": 1, "is_bot": True}, "status": old},
        "new_chat_member": {"user": {"id": 1, "is_bot": True}, "status": new}}}


def test_added_by_admin_registers_chat():
    bot, telegram, _, store = make_bot(recipients=[Recipient(ADMIN, "person", "a", is_admin=True)])
    handle(bot, membership(ADMIN, -700, "left", "member"))
    chats = [r for r in asyncio.run(store.recipients()) if r.kind == "chat"]
    assert chats == [Recipient(-700, "chat", "Команда", digest=True, spike=True, anomaly=True)]
    assert telegram.of("leave") == []

    # Не админ: чат не подключается, но и сразу не уходим (возможен переход в супергруппу).
    handle(bot, membership(STRANGER, -800, "left", "member"))
    assert telegram.of("leave") == []
    assert all(r.chat_id != -800 for r in asyncio.run(store.recipients()))

    # Повышение в уже подключённом чате (даже не админом) не сбрасывает флаги и не уводит бота.
    asyncio.run(store.upsert_recipient(Recipient(-700, "chat", "Команда", digest=False), None))
    handle(bot, membership(STRANGER, -700, "member", "administrator"))
    assert telegram.of("leave") == []
    assert [r for r in asyncio.run(store.recipients()) if r.chat_id == -700][0].digest is False

    handle(bot, membership(STRANGER, -700, "member", "kicked"))
    assert all(r.chat_id != -700 for r in asyncio.run(store.recipients()))


def test_leave_chat_error_is_swallowed():
    bot, telegram, _, _ = make_bot()

    async def leave_fails(chat_id):
        raise TelegramError("leaveChat: Telegram ответил 403: Forbidden")

    telegram.leave_chat = leave_fails
    handle(bot, group_message(STRANGER, "/top", chat=-800))
    assert telegram.of("send") == []


def test_unknown_group_command_leaves():
    bot, telegram, source, _ = make_bot()
    handle(bot, membership(STRANGER, -800, "left", "member"))
    handle(bot, group_message(ADMIN, "/top", chat=-800))
    assert telegram.of("leave") == [("leave", -800)]
    assert telegram.of("send") == [] and source.calls == []


def test_migrate_from_chat_id():
    bot, _, _, store = make_bot()
    update = {"update_id": 4, "message": {"message_id": 1, "chat": {"id": -100500, "type": "supergroup"},
                                          "from": {"id": ADMIN}, "migrate_from_chat_id": GROUP}}
    handle(bot, update)
    chats = {r.chat_id: r for r in asyncio.run(store.recipients()) if r.kind == "chat"}
    assert set(chats) == {-100500} and chats[-100500].digest is True


def test_supergroup_join_before_migration_keeps_chat():
    bot, telegram, _, store = make_bot()
    # Группу повысил не админ: my_chat_member нового id приходит раньше сообщения о переезде.
    handle(bot, membership(STRANGER, -100500, "left", "member"))
    handle(bot, {"update_id": 5, "message": {"message_id": 1,
                                             "chat": {"id": -100500, "type": "supergroup"},
                                             "from": {"id": STRANGER}, "migrate_from_chat_id": GROUP}})
    handle(bot, group_message(STRANGER, "/top", chat=-100500))
    chats = {r.chat_id: r for r in asyncio.run(store.recipients()) if r.kind == "chat"}
    assert set(chats) == {-100500} and chats[-100500].spike is True
    assert telegram.of("leave") == []
    assert sent_texts(telegram, -100500)


def test_migrate_to_supergroup():
    bot, _, _, store = make_bot()
    update = {"update_id": 4, "message": {"message_id": 9, "chat": {"id": GROUP, "type": "group"},
                                          "from": {"id": ADMIN}, "migrate_to_chat_id": -100500}}
    handle(bot, update)
    chats = {r.chat_id: r for r in asyncio.run(store.recipients()) if r.kind == "chat"}
    assert set(chats) == {-100500} and chats[-100500].spike is True


# --- рассылка --------------------------------------------------------------

def test_blocked_recipient_removed():
    bot, telegram, _, store = make_bot(recipients=[
        Recipient(10, "person", "a", digest=True), Recipient(11, "person", "b", digest=True),
        Recipient(12, "person", "c", digest=True), Recipient(13, "person", "d"),
        Recipient(-14, "chat", "g", digest=True)])
    telegram.blocked = {11}
    telegram.failing = {12}
    count = asyncio.run(bot.broadcast([Message("часть 1"), Message("часть 2")], "digest"))
    assert count == 2
    assert {call[1] for call in telegram.of("send")} == {10, -14}
    assert len(telegram.of("send")) == 4
    remaining = {r.chat_id for r in asyncio.run(store.recipients())}
    assert remaining == {10, 12, 13, -14}


COVER = [Message("<b>шапка</b>", photo=b"\x89PNG-cover"), Message("тело 1"), Message("тело 2")]


def test_broadcast_uploads_cover_once_then_reuses_largest_file_id():
    bot, telegram, _, _ = make_bot(recipients=[Recipient(10, "person", "a", digest=True),
                                               Recipient(11, "person", "b", digest=True),
                                               Recipient(12, "person", "c", digest=True),
                                               Recipient(13, "person", "d", digest=True)])
    telegram.photo_failing = {12}
    result = asyncio.run(bot.broadcast_report(COVER, "digest"))
    assert (result.delivered, result.transient) == (4, 0)
    photos = telegram.of("photo")
    assert [(call[1], call[2], call[3]) for call in photos] == [
        (10, b"\x89PNG-cover", "<b>шапка</b>"),
        (11, f"big-{photos[0][4]}", "<b>шапка</b>"),   # по file_id самого большого размера
        (13, b"\x89PNG-cover", "<b>шапка</b>"),       # file_id отказал у 12 — забыт
    ]
    for chat_id in (10, 11, 13):
        assert sent_texts(telegram, chat_id) == ["тело 1", "тело 2"]
    assert sent_texts(telegram, 12) == ["<b>шапка</b>\n\nтело 1", "тело 2"]  # без картинки, без повторов
    assert len(telegram.of("send")) == 8


def test_broadcast_cover_first_upload_failed_next_uploads_bytes():
    bot, telegram, _, store = make_bot(recipients=[Recipient(10, "person", "a", digest=True),
                                                   Recipient(11, "person", "b", digest=True),
                                                   Recipient(12, "person", "c", digest=True),
                                                   Recipient(13, "person", "d", digest=True)])
    telegram.photo_failing = {10}
    telegram.blocked = {11}
    result = asyncio.run(bot.broadcast_report(COVER, "digest"))
    assert (result.delivered, result.transient) == (3, 0)
    photos = telegram.of("photo")
    assert [(call[1], call[2]) for call in photos] == [
        (12, b"\x89PNG-cover"), (13, f"big-{photos[0][4]}")]
    assert sent_texts(telegram, 11) == []
    assert 11 not in {r.chat_id for r in asyncio.run(store.recipients())}


def test_broadcast_failed_file_id_is_dropped_next_uploads_bytes():
    bot, telegram, _, _ = make_bot(recipients=[Recipient(10, "person", "a", digest=True),
                                               Recipient(11, "person", "b", digest=True),
                                               Recipient(12, "person", "c", digest=True)])
    telegram.file_id_failing = {11}
    result = asyncio.run(bot.broadcast_report(COVER, "digest"))
    assert (result.delivered, result.transient) == (3, 0)
    assert [(call[1], call[2]) for call in telegram.of("photo")] == [
        (10, b"\x89PNG-cover"), (12, b"\x89PNG-cover")]   # file_id отказал — грузим заново
    assert sent_texts(telegram, 11) == ["<b>шапка</b>\n\nтело 1", "тело 2"]


def test_week_without_any_platform_has_no_cover(monkeypatch):
    from telegram_bot import cover

    draws = []
    monkeypatch.setattr(cover, "draw", lambda data: draws.append(data) or b"png")
    bot, telegram, source, _ = make_bot()

    async def no_stats() -> dict:
        body = fixture("dashboard.json")
        body["stats"] = []
        return body

    source.dashboard = no_stats
    handle(bot, private_message(PERSON, "/week"))
    assert telegram.of("photo") == [] and draws == []
    texts = sent_texts(telegram, PERSON)
    assert len(texts) == 1 and texts[0].startswith("<b>Неделя к неделе</b>\n\n📅 <b>НЕДЕЛЯ</b>\nДанных за неделю пока нет.")


def test_send_all_with_cover_to_one_chat():
    bot, telegram, _, _ = make_bot()
    asyncio.run(bot.send_all(GROUP, COVER))
    assert [(call[1], call[2]) for call in telegram.of("photo")] == [(GROUP, b"\x89PNG-cover")]
    assert sent_texts(telegram, GROUP) == ["тело 1", "тело 2"]
    telegram.calls.clear()
    telegram.photo_failing = {GROUP}
    asyncio.run(bot.send_all(GROUP, COVER))
    assert sent_texts(telegram, GROUP) == ["<b>шапка</b>\n\nтело 1", "тело 2"]


def test_not_started_person_kept_and_not_counted():
    bot, telegram, _, store = make_bot(recipients=[Recipient(10, "person", "a", digest=True),
                                                   Recipient(11, "person", "b", digest=True)])
    telegram.not_started = {11}
    assert asyncio.run(bot.broadcast("дайджест", "digest")) == 1
    assert {r.chat_id for r in asyncio.run(store.recipients())} == {10, 11}


def test_alerts_broadcast_only_to_people():
    bot, telegram, _, store = make_bot(recipients=[Recipient(10, "person", "a", alerts=True),
                                                   Recipient(11, "person", "b")])
    # Чат с alerts=True в обход Recipient: рассылка тревог его всё равно не видит.
    chat = Recipient(-14, "chat", "g")
    chat.alerts = True
    people = asyncio.run(store.recipients())

    async def recipients():  # MemoryStore такую запись не отдаст: подменяем чтение
        return people + [chat]

    store.recipients = recipients
    assert asyncio.run(bot.broadcast("тревога", "alerts")) == 1
    assert [call[1] for call in telegram.of("send")] == [10]
    with pytest.raises(ValueError):
        asyncio.run(bot.broadcast("x", "everything"))


# --- настройки -------------------------------------------------------------

def press(bot: Bot, telegram: FakeTelegram, user: int, fragment: str, keyboard=None) -> None:
    if keyboard is None:
        keyboard = last_screen(telegram)[1]
    handle(bot, callback(user, user, 77, button_by_text(keyboard, fragment)["callback_data"]))


def last_screen(telegram: FakeTelegram) -> tuple[str, list[list[dict]] | None]:
    for call in reversed(telegram.calls):
        if call[0] == "send":
            return call[2], call[3]
        if call[0] == "edit":
            return call[3], call[4]
    raise AssertionError("ничего не отправлено")


def test_settings_flow():
    bot, telegram, _, store = make_bot(our=None)
    handle(bot, private_message(ADMIN, "/settings"))
    text, keyboard = last_screen(telegram)
    assert "Настройки" in text
    assert all(b["callback_data"].startswith("s|") for b in buttons(keyboard))

    # Наш вуз: название, неоднозначное → кнопка выбора.
    press(bot, telegram, ADMIN, "Наш вуз")
    assert bot.pending[ADMIN]
    handle(bot, private_message(ADMIN, "университет"))
    text, keyboard = last_screen(telegram)
    assert "Какой" in text and len(buttons(keyboard)) >= 4
    press(bot, telegram, ADMIN, "Дельта")
    assert asyncio.run(store.get_setting(OUR_INSTITUTION)) == OUR_ID
    assert ADMIN not in bot.pending
    assert "Дельта" in last_screen(telegram)[0]

    # Однозначное название сохраняется сразу.
    press(bot, telegram, ADMIN, "Наш вуз", keyboard=[[{"text": "Наш вуз", "callback_data": "s|our"}]])
    handle(bot, private_message(ADMIN, "Бета"))
    assert asyncio.run(store.get_setting(OUR_INSTITUTION)) == 12

    # Человек по ID, затем тревоги ему.
    press(bot, telegram, ADMIN, "Люди", keyboard=[[{"text": "Люди", "callback_data": "s|people"}]])
    press(bot, telegram, ADMIN, "Добавить")
    handle(bot, private_message(ADMIN, "31"))
    added = {r.chat_id: r for r in asyncio.run(store.recipients())}[31]
    assert added.kind == "person" and not added.alerts
    assert "/start" in last_screen(telegram)[0]  # первым бот писать не может
    press(bot, telegram, ADMIN, "Тревоги")
    added = {r.chat_id: r for r in asyncio.run(store.recipients())}[31]
    assert added.alerts is True
    # Человек из списка тревог получает /status в меню.
    assert ("commands", ["digest", "views", "top", "week", "status"],
            {"type": "chat", "chat_id": 31}) in telegram.of("commands")

    # Пересланное сообщение тоже добавляет человека.
    press(bot, telegram, ADMIN, "Добавить", keyboard=[[{"text": "Добавить", "callback_data": "s|add"}]])
    handle(bot, private_message(ADMIN, "привет", forward_origin={
        "type": "user", "date": 1, "sender_user": {"id": 32, "first_name": "Пётр"}}))
    assert {r.chat_id: r for r in asyncio.run(store.recipients())}[32].title == "Пётр"

    # Рабочий чат: переключатели без тревог.
    press(bot, telegram, ADMIN, "Рабочий чат", keyboard=[[{"text": "Рабочий чат", "callback_data": "s|chats"}]])
    text, keyboard = last_screen(telegram)
    assert "рабочий чат" in text
    labels = " ".join(b["text"] for b in buttons(keyboard))
    assert "Дайджест" in labels and "Тревог" not in labels
    press(bot, telegram, ADMIN, "Дайджест")
    assert {r.chat_id: r for r in asyncio.run(store.recipients())}[GROUP].digest is False
    # Подделанная кнопка тревог для чата ничего не включает.
    handle(bot, callback(ADMIN, ADMIN, 77, f"s|pt|{GROUP}|t"))
    assert {r.chat_id: r for r in asyncio.run(store.recipients())}[GROUP].alerts is False
    with pytest.raises(ValueError):
        Recipient(GROUP, "chat", "g", alerts=True)


def test_settings_refused_for_non_admin_and_in_group():
    bot, telegram, _, store = make_bot()
    handle(bot, private_message(PERSON, "/settings"))
    assert sent_texts(telegram, PERSON)[-1] == "Настройки — только админу бота и только в личке."
    handle(bot, group_message(ADMIN, "/settings"))
    assert sent_texts(telegram, GROUP)[-1] == "Настройки — только админу бота и только в личке."
    handle(bot, callback(PERSON, PERSON, 77, f"s|pt|{PERSON}|x"))
    assert {r.chat_id: r for r in asyncio.run(store.recipients())}[PERSON].is_admin is False


def test_my_notifications_and_person_removal():
    bot, telegram, _, store = make_bot()
    handle(bot, private_message(ADMIN, "/settings"))
    press(bot, telegram, ADMIN, "Мои уведомления")
    text, keyboard = last_screen(telegram)
    labels = " ".join(b["text"] for b in buttons(keyboard))
    assert "Убрать" not in labels and "Админ" not in labels  # себя не убрать и прав не лишить
    press(bot, telegram, ADMIN, "Дайджест")
    assert {r.chat_id: r for r in asyncio.run(store.recipients())}[ADMIN].digest is True

    handle(bot, callback(ADMIN, ADMIN, 77, f"s|p|{PERSON}"))
    press(bot, telegram, ADMIN, "Убрать")
    assert PERSON not in {r.chat_id for r in asyncio.run(store.recipients())}
    assert ("commands", ["digest", "views", "top", "week"],
            {"type": "chat", "chat_id": PERSON}) in telegram.of("commands")


def test_bad_person_id_keeps_waiting():
    bot, telegram, _, _ = make_bot()
    handle(bot, callback(ADMIN, ADMIN, 77, "s|add"))
    handle(bot, private_message(ADMIN, "не число"))
    assert bot.pending.get(ADMIN) and "ID" in sent_texts(telegram, ADMIN)[-1]
    handle(bot, private_message(ADMIN, "/help"))  # команда отменяет ожидание
    assert ADMIN not in bot.pending


def test_mute_callback_default_hook():
    bot, telegram, _, _ = make_bot()
    seen = []
    handle(bot, callback(ADMIN, ADMIN, 77, "m|disk"))
    assert telegram.of("answer") == [("answer", "cb1", "недоступно")]

    async def hook(cb, access):
        seen.append(access.user_id)

    bot.on_mute_callback = hook
    handle(bot, callback(PERSON, PERSON, 77, "m|disk"))  # не в списке тревог
    handle(bot, callback(ADMIN, GROUP, 77, "m|disk", chat_type="supergroup"))  # не в личке
    assert seen == []
    assert [call[2] for call in telegram.of("answer")[1:]] == [
        "заглушать тревоги можно только в личке, из списка тревог"] * 2
    handle(bot, callback(ADMIN, ADMIN, 77, "m|disk"))
    assert seen == [ADMIN]


def test_failed_edit_still_answers_callback():
    bot, telegram, _, _ = make_bot()
    telegram.edit_error = TelegramError("editMessageText: Telegram ответил 400: message to edit not found")
    handle(bot, callback(PERSON, PERSON, 55, encode_callback(TopQuery(who="all"))))
    assert telegram.of("answer") == [("answer", "cb1", None)]
    handle(bot, callback(ADMIN, ADMIN, 77, "s|menu"))
    assert len(telegram.of("answer")) == 2


# --- запуск ----------------------------------------------------------------

def test_setup_commands_scopes():
    bot, telegram, _, store = make_bot(recipients=[
        Recipient(ADMIN, "person", "старое имя", digest=True),
        Recipient(PERSON, "person", "человек", alerts=True),
        Recipient(22, "person", "без тревог"),
        Recipient(GROUP, "chat", "g", digest=True)])
    bot.config = replace(bot.config, admin_ids=frozenset({ADMIN, 8}))
    asyncio.run(bot.setup())
    people = {r.chat_id: r for r in asyncio.run(store.recipients())}
    assert people[8] == Recipient(8, "person", "8", is_admin=True, alerts=True)
    # Уже записанный админ: флаги сохраняются, права админа — принудительно.
    assert people[ADMIN].is_admin is True and people[ADMIN].digest is True
    assert people[ADMIN].title == "старое имя"
    base = ["digest", "views", "top", "week"]
    commands = telegram.of("commands")
    assert ("commands", base, {"type": "default"}) in commands
    assert ("commands", base, {"type": "all_group_chats"}) in commands
    assert ("commands", base + ["status"], {"type": "chat", "chat_id": PERSON}) in commands
    assert ("commands", base + ["status", "settings"], {"type": "chat", "chat_id": 8}) in commands
    # Меню совпадает с allowed(): админ, выключивший себе тревоги, /status не видит.
    assert ("commands", base + ["settings"], {"type": "chat", "chat_id": ADMIN}) in commands
    assert not any(scope == {"type": "chat", "chat_id": 22} for _, _, scope in commands)
    assert not any(scope.get("chat_id") == GROUP for _, _, scope in commands)


# --- /emoji: id кастомных эмодзи для таблицы слотов ------------------------------

def test_emoji_command_lists_custom_emoji_ids_for_admin():
    bot, telegram, _, _ = make_bot()
    # Смещения сущностей Telegram — в единицах UTF-16: «🔵» занимает две.
    text = "/emoji 🔵 x ✈️"
    entities = [{"type": "bot_command", "offset": 0, "length": 6},
                {"type": "custom_emoji", "offset": 7, "length": 2, "custom_emoji_id": "1111111111111111111"},
                {"type": "custom_emoji", "offset": 12, "length": 2, "custom_emoji_id": "2222222222222222222"}]
    handle(bot, private_message(ADMIN, text, entities=entities))
    reply = sent_texts(telegram, ADMIN)[-1]
    assert '<tg-emoji emoji-id="1111111111111111111">🔵</tg-emoji> — <code>1111111111111111111</code>' in reply
    assert "<code>2222222222222222222</code>" in reply


def test_emoji_command_without_custom_emoji_explains():
    bot, telegram, _, _ = make_bot()
    handle(bot, private_message(ADMIN, "/emoji 🔵"))
    assert "кастомных эмодзи нет" in sent_texts(telegram, ADMIN)[-1]


def test_emoji_sticker_shows_its_id_and_plain_sticker_is_explained():
    bot, telegram, _, _ = make_bot()
    sticker = {"type": "custom_emoji", "emoji": "🟣", "custom_emoji_id": "3333333333333333333"}
    handle(bot, private_message(ADMIN, "", sticker=sticker))
    assert "<code>3333333333333333333</code>" in sent_texts(telegram, ADMIN)[-1]
    handle(bot, private_message(ADMIN, "", sticker={"type": "regular", "emoji": "🙂"}))
    assert "обычный стикер" in sent_texts(telegram, ADMIN)[-1]


def test_emoji_command_is_admin_only_and_private_only():
    bot, telegram, _, _ = make_bot()
    entities = [{"type": "custom_emoji", "offset": 7, "length": 2, "custom_emoji_id": "1111111111111111111"}]
    handle(bot, private_message(PERSON, "/emoji 🔵", entities=entities))
    assert "1111111111111111111" not in sent_texts(telegram, PERSON)[-1]
    handle(bot, group_message(ADMIN, "/emoji 🔵"))
    assert not any("1111111111111111111" in text for text in sent_texts(telegram, GROUP))


def test_help_mentions_emoji_only_for_admin():
    from telegram_bot.render import render_help
    assert "/emoji" in render_help(alerts=True, admin=True)
    assert "/emoji" not in render_help(alerts=True, admin=False)


# --- «печатает…», пока данные холодные ----------------------------------------

def test_cold_data_shows_typing_until_the_reply(monkeypatch):
    from telegram_bot import source as source_module
    bot, telegram, source, _ = make_bot()
    typing: list[int] = []

    async def send_typing(chat_id):
        typing.append(chat_id)

    telegram.send_typing = send_typing
    plain_dashboard = source.dashboard

    async def cold_dashboard():
        request = source_module._PERSON.get()
        assert request is not None and request.on_cold is not None  # команда человека
        await request.on_cold()
        await asyncio.sleep(0)
        return await plain_dashboard()

    source.dashboard = cold_dashboard
    handle(bot, private_message(ADMIN, "/week"))
    assert typing == [ADMIN]
    assert sent_texts(telegram, ADMIN) or telegram.of("photo")


def test_warm_data_sends_no_typing():
    bot, telegram, _, _ = make_bot()
    typing: list[int] = []

    async def send_typing(chat_id):
        typing.append(chat_id)

    telegram.send_typing = send_typing
    handle(bot, private_message(ADMIN, "/week"))
    assert typing == []


# --- /views: просмотры вузов (Топ-5 / Соседи, Неделя / Месяц) -----------------

def test_views_command_sends_top5_week_photo_with_keyboard():
    bot, telegram, source, _ = make_bot()
    handle(bot, private_message(PERSON, "/views"))
    assert source.dashboard_periods == ["7d"]
    photos = telegram.of("photo")
    assert len(photos) == 1
    _, chat_id, photo, caption, _, keyboard = photos[0]
    assert chat_id == PERSON
    assert photo.startswith(b"\x89PNG")
    assert caption == "<b>Топ-5 вузов по просмотрам · 9 окт 15:00 – 16 окт 15:00 мск</b>"
    assert [b["text"] for b in keyboard[0]] == ["✅ Топ-5", "⬜ Соседи"]
    assert [b["text"] for b in keyboard[1]] == ["✅ Неделя", "⬜ Месяц"]


def test_views_callback_edits_media_in_place_for_peers_and_month():
    bot, telegram, source, _ = make_bot()
    handle(bot, callback(PERSON, PERSON, 77, "v|p|w"))
    handle(bot, callback(PERSON, PERSON, 77, "v|p|m"))
    assert source.dashboard_periods == ["7d", "30d"]
    edits = telegram.of("edit_media")
    assert len(edits) == 2
    assert edits[0][1:3] == (PERSON, 77)
    assert edits[0][3].startswith(b"\x89PNG")
    assert edits[0][4] == "<b>Соседи по просмотрам · 9 окт 15:00 – 16 окт 15:00 мск</b>"
    assert [b["text"] for b in edits[0][5][0]] == ["⬜ Топ-5", "✅ Соседи"]
    assert [b["text"] for b in edits[1][5][1]] == ["⬜ Неделя", "✅ Месяц"]
    assert edits[1][4] == "<b>Соседи по просмотрам · 16 сен 15:00 – 16 окт 15:00 мск</b>"
    assert len(telegram.of("answer")) == 2


def test_views_callback_respects_group_author_lock_and_access():
    bot, telegram, source, _ = make_bot()
    # В группе /views вешает замок на автора.
    handle(bot, group_message(ADMIN, "/views"))
    kb = telegram.of("photo")[0][5]
    peers_data = kb[0][1]["callback_data"]
    assert peers_data == f"v|p|w|{ADMIN}"
    telegram.calls.clear()
    source.calls.clear()
    # Другой участник группы не может переключать чужое меню.
    handle(bot, callback(PERSON, GROUP, 88, peers_data, chat_type="supergroup"))
    assert source.calls == []
    assert telegram.of("edit_media") == []
    assert "другой участник" in telegram.of("answer")[0][2]
    assert "/views" in telegram.of("answer")[0][2]
    # Чужой человек в личке получает отказ.
    telegram.calls.clear()
    handle(bot, callback(STRANGER, STRANGER, 88, "v|p|w"))
    assert "Доступа нет" in telegram.of("answer")[0][2]


def test_views_without_our_institution_and_draw_failure(monkeypatch):
    bot, telegram, _, _ = make_bot(our=None)
    handle(bot, private_message(PERSON, "/views"))
    assert sent_texts(telegram, PERSON) == ["админ ещё не выбрал наш вуз: /settings"]

    from telegram_bot import views_chart
    bot2, telegram2, _, _ = make_bot()
    monkeypatch.setattr(views_chart, "draw", lambda data: (_ for _ in ()).throw(RuntimeError("boom")))
    handle(bot2, private_message(PERSON, "/views"))
    assert telegram2.of("photo") == []
    assert sent_texts(telegram2, PERSON)
    handle(bot2, callback(PERSON, PERSON, 91, "v|p|w"))
    assert telegram2.of("edit_media") == []
    assert telegram2.of("answer")


def test_send_parts_drops_optional_photo_on_telegram_error():
    bot, telegram, _, _ = make_bot()
    telegram.photo_failing = {GROUP}
    parts = [
        Message("<b>НЕДЕЛЯ</b>"),
        Message("<b>Топ-5 вузов по просмотрам за неделю</b>", photo=b"\x89PNG", drop_on_photo_error=True),
        Message("<b>ДРУГИЕ ВУЗЫ</b>"),
    ]
    asyncio.run(bot.send_all(GROUP, parts))
    assert telegram.of("photo") == []
    assert sent_texts(telegram, GROUP) == ["<b>НЕДЕЛЯ</b>", "<b>ДРУГИЕ ВУЗЫ</b>"]


def test_views_send_photo_failure_replies_without_dead_buttons():
    bot, telegram, _, _ = make_bot()
    telegram.photo_failing = {PERSON}
    handle(bot, private_message(PERSON, "/views"))
    assert telegram.of("photo") == []
    sends = [call for call in telegram.of("send") if call[1] == PERSON]
    assert len(sends) == 1
    assert "Не удалось отправить график" in sends[0][2]
    assert sends[0][3] is None  # никаких мёртвых кнопок editMessageMedia на текстовом сообщении


def test_broadcast_optional_photo_file_id_failure_reuploads_for_next_recipient():
    bot, telegram, _, _ = make_bot(recipients=[
        Recipient(GROUP, "chat", "Первый", digest=True),
        Recipient(PERSON, "person", "Второй", digest=True),
        Recipient(33, "person", "Третий", digest=True),
    ])
    telegram.file_id_failing = {PERSON}
    parts = [
        Message("<b>НЕДЕЛЯ</b>"),
        Message("<b>Топ-5 вузов по просмотрам за неделю</b>", photo=b"\x89PNG-chart", drop_on_photo_error=True),
        Message("<b>ДРУГИЕ ВУЗЫ</b>"),
    ]
    result = asyncio.run(bot.broadcast_report(parts, "digest"))
    assert result.delivered == 3 and result.transient == 0
    # Первый (-500) загрузил байты, второй (21) получил отказ по file_id и пропустил фото,
    # третий (33) загрузил байты заново (stale file_id вытеснен).
    photos = telegram.of("photo")
    assert [p[1] for p in photos] == [GROUP, 33]
    assert all(isinstance(p[2], bytes) for p in photos)
    assert sent_texts(telegram, PERSON) == ["<b>НЕДЕЛЯ</b>", "<b>ДРУГИЕ ВУЗЫ</b>"]
