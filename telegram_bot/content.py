"""Контентные уведомления: дайджест, «выстрелил», «накрутка», снимки недели.

Расписание (`due`) — чистая функция от времени и отметок последних запусков;
сами задачи отмечают свой запуск в хранилище только после успешного прохода.
Если нашего вуза нет или API недоступен, задача возвращает 0, ничего не
отмечает и повторяется на следующем тике. В журнал попадают только классы
ошибок.
"""
from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Mapping
from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from .emoji import icon
from .render import (
    SITE_ORIGIN,
    Message,
    ViewsMode,
    engagement_line,
    format_count,
    format_index,
    our_week_stats,
    post_head,
    previous_week_stats,
    render_digest,
    site_line,
    text_only,
    week_label,
)
from .source import SourceUnavailable
from .store import OUR_INSTITUTION
from .words import TopQuery

if TYPE_CHECKING:
    from .cover import CoverData
    from .handlers import Bot
    from .views_chart import ViewsChartData

log = logging.getLogger(__name__)

SPIKE_MIN_AGE_HOURS = 6
SPIKE_MAX_AGE_HOURS = 48
SPIKE_INDEX = 3.5
SPIKE_MIN_EXCESS = 25
SPIKE_VIEW_INDEX = 3.0
SPIKE_MIN_VIEW_EXCESS = 500
SPIKE_MIN_NORM_SAMPLE = 10
CHECK_EVERY_SECONDS = 900
DIGEST_WEEKDAY = 0  # понедельник
DIGEST_HOUR = 10
SNAPSHOT_HOUR = 9
MORNING_HOUR = 8
# Тихие часы «выстрелил» и «накрутки» по Москве: ночью проверки не идут, всё
# накопившееся приходит первой проверкой в 08:00 (посту ещё нет 48 часов).
QUIET_FROM_HOUR = 22
QUIET_TO_HOUR = 8

PERIOD = "7d"
SPIKE = "spike"
ANOMALY = "anomaly"
LEVEL_CONFIDENT = 2
LEVEL_EXPLICIT = 3
# Для какого «нашего вуза» уже засеяны объявленные посты (настройка на вид).
SEEDED_FOR = {SPIKE: "spike_seeded_for", ANOMALY: "anomaly_seeded_for"}


class NoOurInstitution(Exception):
    """Админ ещё не выбрал наш вуз."""


# --- расписание ---------------------------------------------------------------

def _local_day(moment: float, now: datetime) -> date:
    return datetime.fromtimestamp(moment, now.tzinfo).date()


def _digest_due(now: datetime, last: float | None) -> bool:
    if last is not None and (datetime.fromtimestamp(last, now.tzinfo).isocalendar()[:2]
                             == now.isocalendar()[:2]):
        return False  # на этой ISO-неделе уже был
    if now.weekday() == DIGEST_WEEKDAY:
        return now.hour >= DIGEST_HOUR
    # Пропущенный в понедельник догоняем один раз, но только если дайджесты уже шли:
    # на свежей установке посреди недели ждём ближайшего понедельника.
    return last is not None and now.weekday() > DIGEST_WEEKDAY


def _daily_due(now: datetime, last: float | None, hour: int) -> bool:
    return now.hour >= hour and (last is None or _local_day(last, now) < now.date())


def is_quiet(now: datetime) -> bool:
    return now.hour >= QUIET_FROM_HOUR or now.hour < QUIET_TO_HOUR


def due(now: datetime, last: Mapping[str, float | None]) -> list[str]:
    """Какие задачи пора запускать. `now` — с часовым поясом Москвы,
    `last` — имя задачи → время последнего запуска (epoch) или None.
    `now` обязан быть с часовым поясом (Europe/Moscow): дни и недели считаются
    по его календарю; без пояса ValueError."""
    if now.tzinfo is None:
        raise ValueError("due(): now должен быть с часовым поясом (Europe/Moscow)")
    names = ["alerts"]
    if not is_quiet(now):
        for name in ("spikes", "anomalies"):
            previous = last.get(name)
            if previous is None or now.timestamp() - previous >= CHECK_EVERY_SECONDS:
                names.append(name)
    if _daily_due(now, last.get("week_snapshot"), SNAPSHOT_HOUR):
        names.append("week_snapshot")
    if _digest_due(now, last.get("digest")):
        names.append("digest")
    if _daily_due(now, last.get("morning"), MORNING_HOUR):
        names.append("morning")
    if _daily_due(now, last.get("prune"), 0):
        names.append("prune")
    return names


# --- общее --------------------------------------------------------------------

async def _our(bot: Bot) -> int | None:
    value = await bot.store.get_setting(OUR_INSTITUTION)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _today(bot: Bot) -> date:
    return datetime.fromtimestamp(bot.clock(), ZoneInfo(bot.config.timezone)).date()


def _publication_id(item: dict[str, Any]) -> str | None:
    value = item.get("publicationId")
    return None if value is None else str(value)


async def _seeding(bot: Bot, kind: str, job: str, our: int) -> bool:
    """Первый прогон для этого вуза только запоминает посты, ничего не объявляя.

    Вуз уже засеян — не засеваем. Засеян другой (админ сменил наш вуз) —
    засеваем: свежие посты нового вуза — история, а не новость. Отметки нет —
    свежая установка: засеваем, только если ещё ничего не объявлено и задача
    ни разу не прошла, чтобы пустой первый прогон не съел первый настоящий пост.
    """
    seeded_for = await bot.store.get_setting(SEEDED_FOR[kind])
    if seeded_for is not None:
        return seeded_for != our
    return not await bot.store.has_announced_any(kind) and await bot.store.job_last_run(job) is None


async def _mark_seeded(bot: Bot, kind: str, our: int) -> None:
    if await bot.store.get_setting(SEEDED_FOR[kind]) != our:
        await bot.store.set_setting(SEEDED_FOR[kind], our, None)


# --- «выстрелил» --------------------------------------------------------------

def _num(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def _is_interaction_spike(item: dict[str, Any]) -> bool:
    interactions = _num(item.get("interactions"))
    norm = _num(item.get("interactionNorm"))
    p95 = _num(item.get("interactionP95"))
    index = _num(item.get("interactionIndex"))
    return (
        interactions is not None
        and norm is not None
        and p95 is not None
        and index is not None
        and interactions >= p95
        and index >= SPIKE_INDEX
        and (interactions - norm) >= SPIKE_MIN_EXCESS
    )


def _is_view_spike(item: dict[str, Any]) -> bool:
    views = _num(item.get("views"))
    norm = _num(item.get("viewNorm"))
    p95 = _num(item.get("viewP95"))
    index = _num(item.get("viewIndex"))
    return (
        views is not None
        and norm is not None
        and p95 is not None
        and index is not None
        and views >= p95
        and index >= SPIKE_VIEW_INDEX
        and (views - norm) >= SPIKE_MIN_VIEW_EXCESS
    )


def _is_spike(item: dict[str, Any]) -> bool:
    level = item.get("anomalyLevel")
    if isinstance(level, int) and not isinstance(level, bool) and level >= LEVEL_CONFIDENT:
        return False  # накрученный пост — не успех, о нём скажет «накрутка»
    if item.get("promotion") or item.get("accountPatternKinds"):
        return False
    age = _num(item.get("ageHours"))
    sample = _num(item.get("normSampleSize"))
    if age is None or age < SPIKE_MIN_AGE_HOURS or age >= SPIKE_MAX_AGE_HOURS:
        return False
    if sample is None or sample < SPIKE_MIN_NORM_SAMPLE:
        return False
    return _is_interaction_spike(item) or _is_view_spike(item)


def spike_message(item: dict[str, Any], *, site_origin: str = SITE_ORIGIN) -> Message:
    """Заголовок; строка поста: площадка нашим значком, ссылка на типе поста, индекс,
    возраст; реакции, комментарии, репосты и просмотры; ссылка на разбор у нас."""
    interaction_index = _num(item.get("interactionIndex"))
    view_index = _num(item.get("viewIndex"))
    if _is_interaction_spike(item) or (not _is_view_spike(item) and interaction_index is not None):
        index_part = format_index(interaction_index)
    elif view_index is not None:
        index_part = f"{format_index(view_index)} по просмотрам"
    else:
        index_part = None
    age = _num(item.get("ageHours"))
    parts = [post_head(item)]
    if index_part is not None:
        parts.append(index_part)
    if age is not None:
        parts.append(f"{round(age)} ч назад")
    if item.get("promotion"):
        parts.append(f"{icon('promo')} продвижение")
    lines = [f"{icon('spike')} <b>Наш пост выстрелил</b>", " · ".join(parts),
             engagement_line(item), site_line(item, site_origin)]
    return Message("\n".join(line for line in lines if line))


async def _announce(bot: Bot, kind: str, publication: str, level: int, message: Message) -> bool:
    """Разослать объявление; если никому не дошло из-за временного сбоя Telegram,
    снять отметку, чтобы следующая проверка (через 15 минут) попробовала снова.
    Иначе пост, отмеченный до отправки, молча терялся (VK-пост 29.10)."""
    result = await bot.broadcast_report(message, kind)
    if result.delivered == 0 and result.transient > 0:
        await bot.store.forget_announced(kind, publication, level)
        return False
    return True


async def check_spikes(bot: Bot) -> int:
    """Объявить новые «выстрелившие» наши посты; вернуть, сколько объявлено."""
    our = await _our(bot)
    if our is None:
        return 0
    try:
        body = await bot.source.findings_all_pages(
            institution=our, platform="all", period=PERIOD, suspicious=True,
        )
    except SourceUnavailable as error:
        log.warning("spikes: %s", type(error).__name__)
        return 0
    store = bot.store
    seeding = await _seeding(bot, SPIKE, "spikes", our)
    announced = 0
    for item in body.get("items") or []:
        publication = _publication_id(item)
        if publication is None or not _is_spike(item):
            continue
        if not await store.mark_announced(SPIKE, publication, 1) or seeding:
            continue  # первый прогон только запоминает: старое не объявляем
        if await _announce(
            bot, SPIKE, publication, 1,
            spike_message(item, site_origin=bot.config.site_origin),
        ):
            announced += 1
    await _mark_seeded(bot, SPIKE, our)
    await store.set_job_run("spikes", bot.clock())
    return announced


# --- «накрутка» ---------------------------------------------------------------

def anomaly_message(
    item: dict[str, Any], level: int, *, site_origin: str = SITE_ORIGIN,
) -> Message:
    title = "Накрутка на нашем посте" if level >= LEVEL_EXPLICIT else "Вероятно, накрутка на нашем посте"
    parts = [post_head(item)]
    if item.get("views") is not None:
        parts.append(f"{format_count(int(item['views']))} просм.")
    lines = [f"{icon('anomaly')} <b>{title}</b>", " · ".join(parts), site_line(item, site_origin)]
    return Message("\n".join(line for line in lines if line))


async def check_anomalies(bot: Bot) -> int:
    """Объявить новые аномалии уровня 2 и 3 на наших постах; уровень 1 молча пропускаем.
    Пост с уровнем 2, дорастивший до 3, объявляется второй раз."""
    our = await _our(bot)
    if our is None:
        return 0
    try:
        body = await bot.source.anomalous(institution=our, period=PERIOD)
    except SourceUnavailable as error:
        log.warning("anomalies: %s", type(error).__name__)
        return 0
    store = bot.store
    seeding = await _seeding(bot, ANOMALY, "anomalies", our)
    announced = 0
    for item in body.get("items") or []:
        publication, level = _publication_id(item), item.get("anomalyLevel")
        if publication is None or not isinstance(level, int) or level < LEVEL_CONFIDENT:
            continue
        level = min(level, LEVEL_EXPLICIT)
        if not await store.mark_announced(ANOMALY, publication, level) or seeding:
            continue
        if await _announce(
            bot, ANOMALY, publication, level,
            anomaly_message(item, level, site_origin=bot.config.site_origin),
        ):
            announced += 1
    await _mark_seeded(bot, ANOMALY, our)
    await store.set_job_run("anomalies", bot.clock())
    return announced


# --- неделя к неделе ----------------------------------------------------------

async def record_week(bot: Bot) -> None:
    """Раз в день сохранить наши показатели за 7 дней; ключ — московская дата."""
    our = await _our(bot)
    if our is None:
        return
    try:
        dashboard = await bot.source.dashboard()
    except SourceUnavailable as error:
        log.warning("week_snapshot: %s", type(error).__name__)
        return
    stats = our_week_stats(dashboard, our)
    if stats:  # пустой снимок дал бы ложное «раньше 0» через неделю
        await bot.store.save_week_snapshot(_today(bot), stats)
    await bot.store.set_job_run("week_snapshot", bot.clock())


# --- обложка -------------------------------------------------------------------
# cover (и с ним Pillow) импортируется при первой обложке и только в потоке
# (asyncio.to_thread): первый импорт Pillow не держит цикл событий.

def institution_name(dashboard: dict[str, Any], our: int) -> str:
    """Короткое имя нашего вуза из каталога сводки (иначе полное)."""
    entry = next((e for e in dashboard.get("institutions") or [] if e.get("legacyId") == our), {})
    return entry.get("shortName") or entry.get("name") or f"вуз №{our}"


def cover_for(dashboard: dict[str, Any], our: int, current: dict[str, dict[str, int | None]],
              previous: dict[str, dict[str, int | None]] | None, label: str | None) -> CoverData:
    """Обложка дайджеста и /week: короткое имя нашего вуза из каталога сводки
    (иначе полное), неделя и просмотры по площадкам к прошлой неделе."""
    from . import cover

    title = institution_name(dashboard, our)
    subtitle = f"{label} · прирост просмотров" if label else "прирост просмотров за неделю"
    return cover.CoverData(title, subtitle, cover.cover_rows(current, previous))


def _draw(data: CoverData) -> bytes:
    """Выполняется в потоке: импорт cover и рисование."""
    from . import cover

    return cover.draw(data)


async def prepare_cover(dashboard: dict[str, Any], our: int,
                        current: dict[str, dict[str, int | None]],
                        previous: dict[str, dict[str, int | None]] | None,
                        label: str | None) -> CoverData | None:
    """Данные обложки (в потоке) или None — без обложки: ни одной площадки ни в
    этой, ни в прошлой неделе, или cover не загрузился (в журнале класс ошибки)."""
    try:
        data = await asyncio.to_thread(cover_for, dashboard, our, current, previous, label)
    except Exception as error:  # Pillow не импортировался: дайджест важнее картинки
        log.warning("cover: %s", type(error).__name__)
        return None
    return data if data.rows else None


async def draw_cover(data: CoverData | None) -> bytes | None:
    """Нарисовать обложку вне цикла событий или вернуть None при ошибке."""
    if data is None:
        return None
    try:
        return await asyncio.to_thread(_draw, data)
    except Exception as error:  # шрифт, Pillow, память: дайджест важнее картинки
        log.warning("cover: %s", type(error).__name__)
        return None


async def with_cover(messages: list[Message], data: CoverData | None) -> list[Message]:
    """Нарисовать обложку вне цикла событий и подставить в первое сообщение
    (подпись-шапку). Обложки нет (data=None) — сообщения как есть; не
    нарисовалась — только текст, в журнале класс ошибки."""
    if data is None:
        return messages
    photo = await draw_cover(data)
    if photo is None:
        return text_only(messages)
    return [replace(messages[0], photo=photo), *messages[1:]]


def views_chart_for(
    dashboard: dict[str, Any],
    our: int | None,
    mode: ViewsMode,
    label: str | None,
) -> ViewsChartData | None:
    """Данные графика просмотров (в потоке: ленивый импорт views_chart/Pillow)."""
    from . import views_chart

    return views_chart.views_chart_data(dashboard, our, mode, label)


def _draw_views(data: ViewsChartData) -> bytes:
    """Выполняется в потоке: импорт views_chart и рисование PNG."""
    from . import views_chart

    return views_chart.draw(data)


async def render_views_photo(
    dashboard: dict[str, Any],
    our: int | None,
    mode: ViewsMode,
    label: str | None,
) -> bytes | None:
    """Нарисовать график просмотров вне цикла событий или вернуть None при
    отсутствии данных / ошибке (в журнале только класс ошибки)."""
    try:
        data = await asyncio.to_thread(views_chart_for, dashboard, our, mode, label)
        if data is None:
            return None
        return await asyncio.to_thread(_draw_views, data)
    except Exception as error:
        log.warning("views_chart: %s", type(error).__name__)
        return None


# --- дайджест -----------------------------------------------------------------

async def build_digest(bot: Bot) -> list[Message]:
    """Один и тот же дайджест для понедельничной рассылки и для /digest.
    NoOurInstitution — нет нашего вуза; SourceUnavailable — API недоступен."""
    our = await _our(bot)
    if our is None:
        raise NoOurInstitution
    # Как /top по умолчанию (наши, все площадки, 7 дней, без аномалий): с догрузкой
    # площадки, которой не хватило постов на первой странице.
    ours = await bot.source.top_body(TopQuery(), our)
    others = await bot.source.findings(institution=None, platform="all", period=PERIOD,
                                       suspicious=False)
    dashboard = await bot.source.dashboard()
    try:
        forecast = await bot.source.forecast()
    except SourceUnavailable as error:
        # Прогноз — приправа: без него дайджест всё равно полезен.
        log.warning("digest forecast: %s", type(error).__name__)
        forecast = None
    snapshot = await bot.store.week_snapshot(_today(bot) - timedelta(days=7))
    previous = previous_week_stats(dashboard, our, snapshot)
    current = our_week_stats(dashboard, our)
    label = week_label(dashboard)
    data = await prepare_cover(dashboard, our, current, previous, label)
    chart_png = await render_views_photo(dashboard, our, "top5", label)
    cover_png = await draw_cover(data)
    messages = render_digest(ours, others, current, previous, forecast, our,
                             cover=data if cover_png is not None else None,
                             name=institution_name(dashboard, our), views_chart=chart_png, label=label)
    if cover_png is not None:
        return [replace(messages[0], photo=cover_png), *messages[1:]]
    return messages


async def send_digest(bot: Bot) -> None:
    """Понедельничная рассылка всем с флагом digest."""
    try:
        messages = await build_digest(bot)
    except NoOurInstitution:
        return
    except SourceUnavailable as error:
        log.warning("digest: %s", type(error).__name__)
        return
    result = await bot.broadcast_report(messages, "digest")
    if result.delivered == 0 and result.transient > 0:
        # Telegram моргнул для всех: не отмечаем, следующий тик повторит.
        log.warning("digest: не доставлен никому, повтор")
        return
    await bot.store.set_job_run("digest", bot.clock())
