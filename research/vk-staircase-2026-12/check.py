"""Воспроизведение проверки по локальным сводкам ВК. Формат входа в README.md."""
from __future__ import annotations

import argparse
import csv
import gzip
import json
from collections import Counter, defaultdict
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import median
from uuid import UUID

from anomaly_analysis.v2 import reach_findings as rf
from anomaly_analysis.v2.account_findings import LedgerPost, METHOD_VERSION, WINDOW_DAYS
from anomaly_analysis.v2.tail_ledger import DAY, HOURLY_UNTIL, MOSCOW, ledger_from_payload

REFERENCE = Path(__file__).parents[1] / "vk-engagement-2026-11/reference/posts.csv"
END = date(2026, 12, 21)
CASE = date(2026, 12, 16)


def snapshot(path):
    posts, names = [], {}
    count = 0
    with gzip.open(path, "rt") as source:
        for line in source:
            pid, aid, name, stamp, kind, repost, _, deleted, _, signal, payload = json.loads(line)
            count += 1
            account = UUID(aid)
            names[account] = name
            if deleted or not payload or (ledger := ledger_from_payload(payload)) is None:
                continue
            posts.append(LedgerPost(UUID(pid), account, "vk", datetime.fromisoformat(stamp).astimezone(MOSCOW),
                                    repost, ledger, publication_type=kind, promotion_kind=signal))
    print("Выгрузка", count, "аккаунтов", len(names), "прочитано сводок", len(posts))
    return posts, names


def shape_study(posts, names, report, account):
    by_account = defaultdict(list)
    for post in posts:
        by_account[post.account_id].append(post)
    peers = rf._stair_peers(by_account, END)
    full, weak, confirmed = set(), set(), set()
    groups = defaultdict(list)
    for p in posts:
        day = p.published_at.date()
        ledger = p.ledger
        h24 = ledger.marks.get("h24")
        if (p.is_repost or p.publication_type in rf.EARLY_EXCLUDED_TYPES or not h24 or h24.views <= 0
                or len(ledger.days) < 4 or ledger.days[3][0] != str(day + timedelta(days=4))):
            continue
        full.add(p.publication_id)
        if rf._staircase(ledger.days):
            weak.add(p.publication_id)
            if (not ledger.burst or ledger.burst[0] != "decoupled") and rf._confirmed_stair(
                    p, peers, END, rf.PROMOTION_STAIR_NIGHT):
                confirmed.add(p.publication_id)
        if account and day == CASE:
            if names[p.account_id] == account:
                groups["Выбранный аккаунт"].append(p)
            elif h24.views >= 5000:
                groups["Остальные от 5000"].append(p)
    for label, ids in (("Достаточно данных", full), ("Форма", weak), ("Сравнение и остановка", confirmed)):
        report(label, ids)
        print("По месяцам", sorted(Counter(p.published_at.month for p in posts if p.publication_id in ids).items()))
    for label, group in groups.items():
        ratios = [sum(d[1] for d in p.ledger.days[1:4]) / p.ledger.marks["h24"].views for p in group]
        print(label, len(group), "форма", sum(p.publication_id in weak for p in group),
              "медиана прироста / V24", round(median(ratios), 4))
    multiples = []
    for p in groups["Выбранный аккаунт"]:
        key = rf._stair_key(p, END)
        if key is None:
            continue
        neighbors = [v for a, v in peers[key].items() if a != p.account_id]
        if len(neighbors) < rf.STAIR_MIN_PEERS:
            continue
        expected = [median(samples) * p.ledger.marks["h24"].views for samples in zip(*neighbors)]
        if min(expected) > 0:
            multiples.append([d[1] / base for d, base in zip(p.ledger.days[1:4], expected)])
    if multiples:
        print("Сравнимы", len(multiples), "медиана кратности", round(median(map(median, multiples)), 3),
              "превышение все три дня", sum(min(row) >= 1.5 for row in multiples))


def clipped(post, end):
    """Анализ чувствительности. Нельзя восстановить все состояния на дату из итоговых сводок."""
    age = (datetime.combine(end, datetime.min.time(), MOSCOW) - post.published_at).total_seconds()
    t = post.ledger
    # Для молодых постов нельзя отделить будущие часы и всплески от уже видимых.
    ledger = replace(t, days=tuple(d for d in t.days if d[0] < str(end)),
                     early=t.early if t.early and t.early.age <= age else None,
                     marks={k: v for k, v in t.marks.items() if v.age <= age},
                     hours=t.hours if age >= HOURLY_UNTIL else None,
                     burst=t.burst if age >= 14 * DAY else None)
    return replace(post, ledger=ledger, promotion_kind=post.promotion_kind if age >= 14 * DAY else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledgers", type=Path)
    parser.add_argument("subscribers", type=Path)
    parser.add_argument("--shapes", action="store_true", help="проверить форму по v9 до условий аккаунта")
    parser.add_argument("--account", help="краткое название вуза для разбора публикаций 16 декабря")
    args = parser.parse_args()
    print(METHOD_VERSION)
    posts, names = snapshot(args.ledgers)
    with REFERENCE.open(encoding="utf-8") as source:
        ref = {UUID(r["publication_id"]): (r["class"], r["source"]) for r in csv.DictReader(source)
               if r["status"] == "confirmed"}

    def report(label, ids):
        print(label, len(ids), sorted(Counter(ref[k] for k in ids if k in ref).items()))

    subscribers = defaultdict(dict)
    with gzip.open(args.subscribers, "rt") as source:
        for aid, day, value in map(json.loads, source):
            subscribers[date.fromisoformat(day)][UUID(aid)] = value
    if args.shapes:
        shape_study(posts, names, report, args.account)
    for end in (date(2026, 10, 13), date(2026, 11, 4), date(2026, 11, 12), date(2026, 12, 1), END):
        window = [p for p in posts if end - timedelta(days=WINDOW_DAYS) <= p.published_at.date() < end]
        if end != END:
            window = [clipped(p, end) for p in window]
        found = rf.promotion_findings(window, end, subscribers[end])
        ids = {k for f in found for k in f.members} | {p.publication_id for p in window if p.promotion_kind}
        report(f"{end} ({len(window)} сводок, {len(found)} аккаунтов с находкой)", ids)
        if args.account and end == END:
            own = [p for p in window if p.publication_id in ids and names[p.account_id] == args.account]
            print("За окно", len(own), "из них от 16.12", sum(p.published_at.date() == CASE for p in own))


if __name__ == "__main__":
    main()
