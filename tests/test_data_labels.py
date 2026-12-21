"""Provider-independent sports labels follow the requested language."""
from __future__ import annotations

import pytest

from app.core.espn_localize import (
    conference_en,
    conference_ru,
    division_en,
    division_ru,
    status_text_en,
    status_text_ru,
)


@pytest.mark.parametrize(("stored", "sport", "expected"), [
    ("1-й тайм, 4'", "soccer", "P1, 4'"),
    ("2-й период, 12:34", "hockey", "P2, 12:34"),
    ("3-я четверть, 05:11", "basketball", "P3, 05:11"),
    ("П3", "hockey", "P3"),
    ("Т2, 90′", "soccer", "P2, 90′"),
    ("перерыв", "soccer", "Half-time"),
    ("Перерыв", "hockey", "Intermission"),
    ("ОТ", "hockey", "OT"),
    ("буллиты", "hockey", "Shootout"),
    ("P3, 12:34", "hockey", "P3, 12:34"),
    ("74'", "soccer", "74'"),
    ("unknown status", "soccer", "unknown status"),
    (None, "hockey", None),
])
def test_live_status_in_english(stored, sport, expected):
    assert status_text_en(stored, sport) == expected


@pytest.mark.parametrize(("stored", "sport", "expected"), [
    ("P1, 4'", "soccer", "1-й тайм, 4'"),
    ("P2", "basketball", "2-я четверть"),
    ("P2, 11:15", "football", "2-я четверть, 11:15"),
    ("P1, 15:30", "tennis", "1-й сет, 15:30"),
    ("Postponed", "soccer", "перенесён"),
    ("Shootout", "hockey", "буллиты"),
    ("1-й тайм, 4'", "soccer", "1-й тайм, 4'"),
])
def test_live_status_in_russian(stored, sport, expected):
    assert status_text_ru(stored, sport) == expected


@pytest.mark.parametrize(("ru", "en"), [
    ("Восточная Конференция", "Eastern Conference"),
    ("Западная конференция — Золотой", "Western Conference — Gold"),
    ("Восточная Конференция — Серебряный", "Eastern Conference — Silver"),
])
def test_conferences_in_both_languages(ru, en):
    assert conference_en(ru) == en
    assert conference_en(en) == en
    assert conference_en(conference_ru(en)) == en


@pytest.mark.parametrize(("ru", "en"), [
    ("Атлантический дивизион", "Atlantic Division"),
    ("Дивизион Чернышёва", "Chernyshev Division"),
    ("Дивизион Чернышева", "Chernyshev Division"),
    ("Столичный дивизион", "Metropolitan Division"),
])
def test_divisions_in_both_languages(ru, en):
    assert division_en(ru) == en
    assert division_en(division_ru(en)) == en


def test_unknown_and_missing_groups_pass_through():
    for value in (None, "", "Group D"):
        for localize in (conference_ru, conference_en, division_ru, division_en):
            assert localize(value) == value
