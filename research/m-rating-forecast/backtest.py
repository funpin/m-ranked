"""Бэктест прогноза М-Рейтинга: прогноз опубликованных месяцев против факта.

Читает наши агрегаты из базы (копия прода, только чтение) и официальный
JSON источника (скачанный файл ratings-2026.json), считает прогноз тем же
модулем, что и ночное задание, и печатает ошибки. Нужен, чтобы видеть, когда
пороги формулы уехали и пора выпускать новую версию.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from api import rating_forecast as rf  # noqa: E402
from api.institution_profile import _students_by_institution  # noqa: E402
from api.sql import rating as sql  # noqa: E402

KEYS = {"social": "social", "max": "ok", "vk": "vk", "rutube": "rt"}


FORMULAS = {1: rf.FORMULA_V1, 2: rf.FORMULA_V2, 3: rf.FORMULA_V3}


def official(source: dict, month: date, history: list[rf.BaseMonth] | None = None) -> rf.BaseMonth:
    item = source["months"][month.month - 1]
    earlier = history or []
    return rf.BaseMonth(period=rf.period_label(month), names={row["code"]: row["name"] for row in item["items"]},
                        scores={row["code"]: {category: row["scores"].get(key) for category, key in KEYS.items()}
                                for row in item["items"] if row.get("code")},
                        prior=earlier[0].scores if earlier else {},
                        history=[entry.scores for entry in earlier])


def institutions(connection, month: date, as_of: datetime) -> list[rf.InstitutionMonth]:
    start, end = rf.month_window(month)
    rows = connection.execute(sql.PLATFORM_MONTH, {"window_start": start, "window_end": end,
                                                   "mature_before": as_of - timedelta(days=3)}).fetchall()
    students, grouped = _students_by_institution(), {}
    for row in rows:
        entry = grouped.setdefault(row["institution_id"], {"code": row["code"], "name": row["name"], "platforms": {}})
        if row["platform"] is not None:
            entry["platforms"][row["platform"]] = rf.PlatformMonth(
                posts=row["posts"], viewed_posts=row["viewed_posts"], views=int(row["views"]),
                interactions=int(row["interactions"]), covered=bool(row["covered"]),
                uploaded_posts=row.get("uploaded_posts"))
    return [rf.InstitutionMonth(key, value["code"], value["name"], (students.get(key) or {}).get("value"),
                                value["platforms"]) for key, value in grouped.items()]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dsn", required=True)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--months", required=True)
    parser.add_argument("--formula", type=int, choices=sorted(FORMULAS), default=rf.FORMULA_CURRENT["version"])
    arguments = parser.parse_args()
    formula = FORMULAS[arguments.formula]
    source = json.loads(arguments.source.read_text(encoding="utf-8"))
    as_of = datetime.now(timezone.utc)
    with psycopg.connect(arguments.dsn, row_factory=dict_row) as connection:
        connection.execute("SET jit = off")
        inst_cache: dict[date, list[rf.InstitutionMonth]] = {}
        def load_inst(target_month: date) -> list[rf.InstitutionMonth]:
            if target_month not in inst_cache:
                inst_cache[target_month] = institutions(connection, target_month, as_of)
            return inst_cache[target_month]
        for text in arguments.months.split(","):
            month = date.fromisoformat(f"{text}-01")
            previous = (month - timedelta(days=1)).replace(day=1)
            # Месяцы перед базовым (от новых к старым) — для правил нулей V1/V3.
            earlier_dates = []
            cursor = (previous - timedelta(days=1)).replace(day=1)
            for _ in range(3):
                if cursor.year == month.year and source["months"][cursor.month - 1]["items"]:
                    earlier_dates.append(cursor)
                    cursor = (cursor - timedelta(days=1)).replace(day=1)
            earlier_bases = [official(source, item) for item in earlier_dates]
            base, fact = official(source, previous, earlier_bases), official(source, month)
            cal_history: list[rf.HistoricalMonth] = []
            if formula.get("studentCalibration") or "residualCarry" in (formula.get("rutube") or {}):
                lookback = int((formula.get("studentCalibration") or {}).get("lookbackMonths", 2))
                cal_dates = sorted([previous, *earlier_dates[:max(0, lookback - 1)]])
                for cal_date in cal_dates:
                    cal_off = official(source, cal_date)
                    cal_history.append(rf.HistoricalMonth(
                        period=cal_off.period,
                        institutions={item.code: item for item in load_inst(cal_date)},
                        official=cal_off.scores,
                    ))
            rows = rf.forecast(load_inst(month), base, formula["defaultErrors"], formula=formula,
                               history=cal_history)
            print(f"== {fact.period} (база {base.period}, формула v{formula['version']}), вузов {len(rows)}")
            for category in rf.CATEGORIES:
                predicted = {row["explanation"]["code"]: row["explanation"]["categories"][category]["score"] for row in rows}
                ranks = {row["explanation"]["code"]: row["explanation"]["categories"][category]["rank"] for row in rows}
                actual_pool = {code: score[category] for code, score in fact.scores.items() if score.get(category) is not None}
                actual_ranks = rf.rank_in_pool(actual_pool, fact.names)
                result = rf.evaluate(predicted, actual_pool, ranks, actual_ranks)
                print(f"  {category:7s} MAE {result['mae']:5.1f} | место: медиана {result['rankMedian']:5.1f}, "
                      f"p80 {result['rankP80']:3d} | ρ {result['spearman']:.2f} | топ-20 {result['top20Hits']}/{result['top20Total']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
