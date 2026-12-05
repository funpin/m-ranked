"""М-Рейтинг без накрутки: чистый расчёт, тело ответа по контракту."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from api import rating_clean as rc, rating_forecast as rf
from api.routes import rating
from test_rating_routes import validate


def month(posts=120, views=120 * 2000, interactions=None, covered=True):
    return rf.PlatformMonth(posts=posts, viewed_posts=posts, views=views,
                            interactions=views * 3 // 100 if interactions is None else interactions, covered=covered)


def institution(code, platforms, students=10000):
    return rf.InstitutionMonth(institution_id=f"00000000-0000-0000-0000-{int(code):012d}", code=code, name=code,
                               students=students, platforms=platforms)


def basis(**scores):
    return {code: {"social": value, "max": value, "vk": value, "rutube": 30.0} for code, value in scores.items()}


NAMES = {"1": "А", "2": "Б", "3": "В", "4": "Г"}


def test_reaction_packs_lower_the_score_and_the_place():
    # «1» на месте 1, но 60 % его реакций — пакеты: ERV VK 3 % → 1.2 %.
    institutions = [institution("1", {"vk": month(), "max": month()})]
    rows = rc.clean_month(institutions, {("1", "vk"): rc.Inflation(reactions=int(0.6 * 120 * 2000 * 0.03))},
                          basis(**{"1": 70.0, "2": 69.0, "3": 60.0}), NAMES, basis_kind="fact", formula=rf.FORMULA_V2)
    social = rows[0]["explanation"]["categories"]["social"]
    vk = rows[0]["explanation"]["platforms"]["vk"]
    assert vk["cleanScore"] < vk["rawScore"] and vk["removedReactions"] == 4320
    assert social["baseRank"] == 1 and social["rank"] == 2
    assert social["score"] == pytest.approx(70.0 - 0.3 * (vk["rawScore"] - vk["cleanScore"]), abs=0.01)
    # MAX без накрутки не меняется; Rutube не трогается.
    cells = rows[0]["explanation"]["categories"]
    assert cells["max"]["score"] == 70.0 and cells["rutube"]["score"] == 30.0


def test_views_alone_can_raise_the_engagement_share():
    # Только накрученные просмотры: ERV растёт, балл может не упасть — так и задумано.
    institutions = [institution("1", {"vk": month(views=120 * 2000, interactions=120 * 2000 // 50)})]
    rows = rc.clean_month(institutions, {("1", "vk"): rc.Inflation(views=120 * 1000)},
                          basis(**{"1": 50.0}), NAMES, basis_kind="fact", formula=rf.FORMULA_V2)
    vk = rows[0]["explanation"]["platforms"]["vk"]
    assert vk["removedViews"] == 120000 and vk["cleanScore"] >= vk["rawScore"] - 5


def test_uncovered_or_absent_platforms_keep_their_base():
    institutions = [institution("1", {"vk": month(covered=False)}), institution("4", {"vk": month()})]
    rows = rc.clean_month(institutions, {("1", "vk"): rc.Inflation(reactions=10_000)},
                          basis(**{"1": 50.0, "2": 40.0}), NAMES, basis_kind="fact", formula=rf.FORMULA_V2)
    # «4» нет в официальном рейтинге — не показывается; «1» без полной истории — без сдвига.
    assert [row["explanation"]["code"] for row in rows] == ["1"]
    assert rows[0]["score"] == 50.0 and rows[0]["explanation"]["platforms"] == {}


def smart_row(**changes):
    row = {"residuals": 150, "evenness": 0.02, "median_reactions": 250.0, "tail_ratio": 1.4, "tail_p90": 0.75,
           "tail_median": 0.24, "late_reactions": 4000.0, "early_reactions": 21000.0, "late_views": 12000.0,
           "early_rate": 0.25}
    row.update(changes)
    return row


def test_smart_inflation_needs_an_even_response_and_a_long_tail():
    found = rc.smart_account(smart_row(), "max", interactions=50_000)
    # Ожидаемый хвост: 12000 × 0.25 × 0.24 = 720; лишние 3280 из 25000 реакций окна = 13.1 %.
    assert found is not None and found.reactions == round(3280 / 25000 * 50_000)
    assert rc.smart_account(smart_row(evenness=0.3), "max", 50_000) is None      # обычный разброс
    assert rc.smart_account(smart_row(evenness=0.2), "vk", 50_000) is not None    # у VK порог выше
    assert rc.smart_account(smart_row(tail_ratio=0.5), "max", 50_000) is None    # короткий хвост
    assert rc.smart_account(smart_row(median_reactions=12.0), "max", 50_000) is None  # мало реакций для оценки
    assert rc.smart_account(smart_row(residuals=4), "max", 50_000) is None
    assert rc.smart_account(smart_row(tail_ratio=None), "max", 50_000) is None


def test_removed_reactions_never_exceed_the_month():
    item = rc.Inflation(reactions=900, smart=rc.Smart(0.0, 300.0, 1.5, 0.75, reactions=500))
    assert rc.cleaned(month(interactions=1000), item, clean_formula=rc.FORMULA_CLEAN_V1).interactions == 0
    assert rc.cleaned(month(interactions=1000), rc.Inflation(reactions=1500)).interactions == 0


@pytest.mark.parametrize(("videos", "batch", "marked"), [(5, 4, True), (25, 25, True), (8, 3, False),
                                                        (4, 4, False), (12, 2, False)])
def test_rutube_threshold_taken_by_a_one_day_batch_is_marked(videos, batch, marked):
    found = rc.rutube_batch({"videos": videos, "batch": batch, "day": "2026-10-16", "median_views": 7.0})
    assert (found is not None) is marked
    if marked:
        assert found == {"videos": videos, "batch": batch, "day": "2026-10-16", "medianViews": 7.0}


def test_rutube_batch_does_not_change_the_score():
    institutions = [institution("1", {"vk": month()})]
    plain = rc.clean_month(institutions, {}, basis(**{"1": 50.0}), NAMES, basis_kind="fact", formula=rf.FORMULA_V2)
    marked = rc.clean_month(institutions, {}, basis(**{"1": 50.0}), NAMES, basis_kind="fact", formula=rf.FORMULA_V2,
                            rutube_batches={"1": {"videos": 5, "batch": 4, "day": "2026-10-16", "median_views": 7}})
    assert plain[0]["score"] == marked[0]["score"] and plain[0]["explanation"]["rutubeBatch"] is None
    assert marked[0]["explanation"]["rutubeBatch"]["batch"] == 4


def test_forecast_basis_takes_our_forecast_and_the_base_for_the_rest():
    base = rf.BaseMonth(period="Сентябрь 2026", names={"1": "А", "2": "Б"},
                        scores={"1": {"social": 40.0, "max": 1.0, "vk": 1.0, "rutube": 1.0},
                                "2": {"social": 55.0, "max": 1.0, "vk": 1.0, "rutube": 1.0}})
    forecast = [{"explanation": {"code": "1", "categories": {key: {"score": 60.0} for key in rf.CATEGORIES}}}]
    result = rc.forecast_basis(forecast, base)
    assert result["1"]["social"] == 60.0 and result["2"]["social"] == 55.0


RUN = {"id": "run", "as_of": datetime(2026, 11, 17, 20, tzinfo=timezone.utc),
       "window_start": datetime(2026, 9, 30, 21, tzinfo=timezone.utc), "version": 1,
       "parameters": {"status": "retrospective", "period": "Октябрь 2026", "basis": "fact",
                      "basisPeriod": "Октябрь 2026", "postsScale": 1.0, "formulaVersion": 1, "baseFormulaVersion": 2}}


def test_clean_body_matches_the_contract():
    rows = rc.clean_month([institution("1", {"vk": month(), "max": month()})],
                          {("1", "max"): rc.Inflation(reactions=3000, smart=rc.Smart(0.01, 250.0, 1.4, 0.75, 400))},
                          basis(**{"1": 70.0, "2": 69.0}), NAMES, basis_kind="fact", formula=rf.FORMULA_V2,
                          rutube_batches={"1": {"videos": 5, "batch": 4, "day": "2026-10-16", "median_views": None}})
    stored = [{"institution_id": rows[0]["institutionId"], "legacy_id": 7, "name": "Вуз", "short_name": None,
               "explanation": rows[0]["explanation"]}]
    body = rating.clean_body(RUN, stored)
    validate(body, "RatingClean")
    row = body["rows"][0]
    assert body["month"] == "2026-10" and body["basis"] == "fact"
    assert row["platforms"]["max"]["smart"]["tailRatio"] == 1.4 and row["platforms"]["vk"]["smart"] is None
    assert row["categories"]["social"]["baseRank"] == 1
    assert row["rutubeBatch"] == {"videos": 5, "batch": 4, "day": "2026-10-16", "medianViews": None}


def test_clean_social_score_is_clipped_to_zero_hundred_and_matches_clipped_platforms():
    """AUD-029: scores['social'] не выходит за [0, 100] и опирается на обрезанные сдвиги площадок."""
    # Большое падение при низкой базе VK не уводит social ниже 0 и не вычитает больше фактического сдвига VK.
    rows_low = rc.clean_month(
        [institution("1", {"vk": month(), "max": month()})],
        {("1", "vk"): rc.Inflation(reactions=int(0.95 * 120 * 2000 * 0.03)),
         ("1", "max"): rc.Inflation(reactions=int(0.95 * 120 * 2000 * 0.03))},
        {"1": {"social": 5.0, "max": 5.0, "vk": 5.0, "rutube": 0.0}},
        NAMES, basis_kind="fact", formula=rf.FORMULA_V2,
    )
    social_low = rows_low[0]["explanation"]["categories"]["social"]["score"]
    assert 0.0 <= social_low <= 100.0
    # Отрицательный сдвиг (снятие накрученных просмотров поднимает ERV) при базе 99 не уводит social выше 100.
    rows_high = rc.clean_month(
        [institution("1", {"vk": month(views=120 * 5000, interactions=120 * 100)})],
        {("1", "vk"): rc.Inflation(views=120 * 4800)},
        {"1": {"social": 99.5, "max": 99.0, "vk": 99.0, "rutube": 99.0}},
        NAMES, basis_kind="fact", formula=rf.FORMULA_V2,
    )
    social_high = rows_high[0]["explanation"]["categories"]["social"]["score"]
    assert 0.0 <= social_high <= 100.0


def test_smart_account_v2_triggers_on_far_tail_only_when_min_reactions_met():
    assert rc.FORMULA_CLEAN_CURRENT is rc.FORMULA_CLEAN_V2
    assert rc.FORMULA_CLEAN_V2["version"] == 2
    # Near tail below p90, far tail above p90 with >= 20 reactions -> triggers using far tail ratio/p90.
    far_row = smart_row(
        tail_ratio=0.3, tail_p90=0.75, late_reactions=100.0, late_views=5000.0,
        far_tail_ratio=2.4, far_tail_p90=0.9, far_tail_median=0.2,
        far_late_reactions=250.0, far_late_views=1000.0, early_reactions=1000.0, early_rate=0.2,
    )
    found = rc.smart_account(far_row, "max", interactions=2000)
    assert found is not None
    assert found.tail_ratio == pytest.approx(2.4) and found.tail_p90 == pytest.approx(0.9)
    # Expected far excess = 250 - 1000 * 0.2 * 0.2 = 210; denom = 1000 + 100 + 250 = 1350.
    assert found.reactions == round((210.0 / 1350.0) * 2000)
    # Same with far_late_reactions < 20 -> abstains.
    assert rc.smart_account({**far_row, "far_late_reactions": 15.0}, "max", interactions=2000) is None


def test_smart_account_v2_sums_near_and_far_tail_excess():
    both = smart_row(
        tail_ratio=1.4, tail_p90=0.75, tail_median=0.24,
        late_reactions=4000.0, early_reactions=21000.0, late_views=12000.0, early_rate=0.25,
        far_tail_ratio=2.0, far_tail_p90=0.8, far_tail_median=0.2,
        far_late_reactions=2000.0, far_late_views=4000.0,
    )
    found = rc.smart_account(both, "max", interactions=50_000)
    # near excess = 4000 - 12000*0.25*0.24 = 3280; far excess = 2000 - 4000*0.25*0.2 = 1800; denom = 27000
    assert found is not None
    assert found.tail_ratio == pytest.approx(1.4) and found.tail_p90 == pytest.approx(0.75)
    assert found.reactions == round(((3280.0 + 1800.0) / 27000.0) * 50_000)


def test_cleaned_v2_uses_max_of_discounts_and_smart_without_double_count():
    m = month(interactions=1000)
    more_smart = rc.Inflation(reactions=120, smart=rc.Smart(0.02, 100.0, 1.5, 0.75, reactions=150))
    more_pack = rc.Inflation(reactions=120, smart=rc.Smart(0.02, 100.0, 1.5, 0.75, reactions=80))
    assert rc.cleaned(m, more_smart, clean_formula=rc.FORMULA_CLEAN_V2).interactions == 850
    assert rc.cleaned(m, more_pack, clean_formula=rc.FORMULA_CLEAN_V2).interactions == 880
    rows = rc.clean_month(
        [institution("1", {"vk": m, "max": m})],
        {("1", "vk"): more_smart, ("1", "max"): more_pack},
        basis(**{"1": 70.0}), NAMES, basis_kind="fact", formula=rf.FORMULA_V2,
        clean_formula=rc.FORMULA_CLEAN_V2,
    )
    platforms = rows[0]["explanation"]["platforms"]
    assert platforms["vk"]["removedReactions"] == 120 and platforms["vk"]["smartReactions"] == 30
    assert platforms["max"]["removedReactions"] == 120 and platforms["max"]["smartReactions"] == 0


def test_clean_v1_remains_additive_when_explicitly_passed():
    m = month(interactions=1000)
    both = rc.Inflation(reactions=120, smart=rc.Smart(0.02, 100.0, 1.5, 0.75, reactions=150))
    assert rc.cleaned(m, both, clean_formula=rc.FORMULA_CLEAN_V1).interactions == 730
