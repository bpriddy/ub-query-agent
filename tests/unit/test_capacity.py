"""
capacity.py — the matching and wording helpers behind resourcing_capacity,
and the UB office lookup it uses. The end-to-end checks are in
tests/unit/test_resourcing_tools.py and tests/evals/test_runn_resourcing_eval.py.
"""

from __future__ import annotations

from datetime import date

import pytest

from gub_agent.tools.capacity import Directory, day_names, spans, term_matches, working_days

MONDAY = date(2026, 11, 23)


def _week(*minutes: float):
    days = [*minutes, *([0] * (7 - len(minutes)))]
    return lambda day: days[day.weekday()]


@pytest.mark.parametrize(
    ("query", "text"),
    [
        ("strategy", "Strategist"),
        ("art direction", "Art Director"),
        ("design", "Senior Designer"),
        ("copy", "Copywriter"),
        ("motion", "Motion Design"),
    ],
)
def test_the_words_people_use_match_the_names_planners_hold(query, text):
    assert term_matches(query, text)


@pytest.mark.parametrize(
    ("query", "text"),
    [("art director", "Executive Creative Director"), ("strategy", "Producer"), ("", "Designer")],
)
def test_and_nothing_looser(query, text):
    assert not term_matches(query, text)


def test_an_office_by_its_name_city_alias_or_initials():
    d = Directory(
        offices=[
            {"id": "la", "name": "Los Angeles"},
            {"id": "ny", "name": "New York", "syncCity": "New York"},
            {"id": "ldn", "name": "London"},
        ],
        staff=[],
    )
    for words, office in [
        ("LA", "la"),
        ("los angeles", "la"),
        ("NYC", "ny"),
        ("NY", "ny"),
        ("the London office", "ldn"),
    ]:
        assert d.office_named(words)["id"] == office, words
    assert d.office_named("Paris") is None


def test_working_days_in_words():
    assert working_days(_week(*[480] * 5), MONDAY) == "Mon-Fri 8h"
    assert working_days(_week(480, 480, 480, 480), MONDAY) == "Mon-Thu 8h"
    assert working_days(_week(240, 0, 240), MONDAY) == "Mon,Wed 4h"
    assert working_days(_week(480, 240), MONDAY) == "Mon 8h, Tue 4h"


def test_weekdays_and_dates_in_words():
    assert day_names([0, 1, 2, 3, 4]) == "Mon-Fri"
    assert day_names([3, 0, 1, 2]) == "Mon-Thu"
    assert day_names([0, 2]) == "Mon,Wed"
    assert day_names([]) == "no working days"
    days = [date(2026, 11, 26), date(2026, 11, 27), date(2026, 12, 25), date(2026, 11, 26)]
    assert spans(days) == ["2026-11-26..2026-11-27", "2026-12-25"]
