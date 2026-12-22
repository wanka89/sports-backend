"""scorehockey.ru (ЖХЛ standings) source tests — offline, inline fixtures.

The fixture rows mirror the live page's markup: position cell, club cell
with a ``/team/<slug>/`` link wrapped in an svg-initials span, then
И В ВО ПО П Ш ± О.
"""
from __future__ import annotations

import httpx
import pytest

from app.core.sources.base import RateLimiter, SourceBlockedError
from app.core.sources.scorehockey import (
    LEAGUE_TARGETS,
    ScorehockeySource,
    _season,
    parse_standings_html,
)

WHL = "hockey/matchtv.whl"

# Real shape, trimmed to three clubs: leader, mid-table, and a row with an
# OT loss (ВО/ПО collapse into won/lost).
FIXTURE = """<html><head><title>Таблица ЖХЛ 2026: турнирное положение команд</title>
</head><body>
<h1>Женская хоккейная лига (ЖХЛ): турнирная таблица 2026</h1>
<table class="tbl stand"><thead><tr><th>#</th><th>Команда</th><th>И</th>
<th>В</th><th>ВО</th><th>ПО</th><th>П</th><th>Ш</th><th>±</th><th>О</th></tr></thead>
<tbody>
<tr><td class="pos">1</td><td><span class="tcell"><svg class="tl tl-i" width="20" height="20" viewBox="0 0 24 24" role="img" aria-label="Химик (ж)"><text>ХИ</text></svg><a href="/team/khimik-zh/">Химик (ж)</a></span></td><td>17</td><td>14</td><td>2</td><td>0</td><td>1</td><td>78:17</td><td>+61</td><td><b>32</b></td></tr>
<tr><td class="pos">2</td><td><span class="tcell"><svg class="tl tl-i" width="20" height="20" viewBox="0 0 24 24" role="img" aria-label="Сахалин (ж)"><text>СА</text></svg><a href="/team/sakhalin-zh/">Сахалин (ж)</a></span></td><td>17</td><td>12</td><td>2</td><td>0</td><td>3</td><td>79:29</td><td>+50</td><td><b>28</b></td></tr>
<tr><td class="pos">6</td><td><span class="tcell"><svg class="tl tl-i" width="20" height="20" viewBox="0 0 24 24" role="img" aria-label="Белые Медведицы (ж)"><text>БМ</text></svg><a href="/team/belye-medveditsy-zh/">Белые Медведицы (ж)</a></span></td><td>17</td><td>1</td><td>1</td><td>1</td><td>14</td><td>30:70</td><td>-40</td><td><b>5</b></td></tr>
</tbody></table>
</body></html>"""


def _source(transport: httpx.MockTransport) -> ScorehockeySource:
    import app.core.sources.scorehockey as sh_mod

    sh_mod._limiter = RateLimiter(0)   # politeness gap must not slow tests
    return ScorehockeySource(transport=transport)


def _handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/league/zhhl/table/":
        return httpx.Response(200, text=FIXTURE, headers={"content-type": "text/html"})
    return httpx.Response(404)


# ------------------------------------------------------------------ pure parser


def test_parse_standings_maps_rows():
    table = parse_standings_html(FIXTURE, WHL)
    assert table is not None
    assert table.league_id == WHL
    assert table.season == "2026"          # from the h1 «...таблица 2026»
    assert len(table.rows) == 3

    top = table.rows[0]
    assert top.position == 1
    assert top.provider_id == "khimik-zh"  # the /team/<slug>/ link is the stable id
    assert top.name == "Химик (ж)"
    assert top.played == 17
    assert top.won == 16                   # В 14 + ВО 2 collapse
    assert top.lost == 1                   # П 1 + ПО 0
    assert top.drawn == 0                  # hockey tables have no draws
    assert top.points == 32
    assert top.goals_for == 78 and top.goals_against == 17

    ot = table.rows[2]                     # the row with an OT loss
    assert ot.won == 2                     # В 1 + ВО 1
    assert ot.lost == 15                   # П 14 + ПО 1
    assert ot.points == 5
    assert ot.goals_for == 30 and ot.goals_against == 70


def test_season_from_league_header_text():
    html = FIXTURE.replace("турнирная таблица 2026", "таблица", 1).replace(
        "<h1>", "<h1>Россия · сезон 2027 — ")
    assert _season(html) == "2027"


def test_unparsable_page_is_none():
    assert parse_standings_html("<html><body><p>нет таблицы</p></body></html>", WHL) is None
    # table without a season anywhere
    assert parse_standings_html(FIXTURE.split("<h1>")[0] + FIXTURE.split("</h1>")[1], WHL) is None


def test_rows_without_club_link_are_skipped():
    html = FIXTURE.replace(
        '<tr><td class="pos">2</td><td><span class="tcell"><svg class="tl tl-i" width="20" height="20" viewBox="0 0 24 24" role="img" aria-label="Сахалин (ж)"><text>СА</text></svg><a href="/team/sakhalin-zh/">Сахалин (ж)</a></span></td>',
        '<tr><td class="pos">-</td><td><span class="tcell">легенда</span></td>', 1)
    table = parse_standings_html(html, WHL)
    assert table is not None
    assert len(table.rows) == 2


def test_only_whl_is_served():
    assert LEAGUE_TARGETS == {"hockey/matchtv.whl": "zhhl"}
    src = ScorehockeySource()
    assert src.supports(WHL)
    assert not src.supports("hockey/khl")
    assert not src.supports("volleyball/rus.1")


# ------------------------------------------------------------------ source plumbing


async def test_fetch_standings_hits_the_table_url():
    asked: list[str] = []

    def handler(request):
        asked.append(request.url.path)
        return _handler(request)

    src = _source(httpx.MockTransport(handler))
    table = await src.fetch_standings(WHL)
    assert asked == ["/league/zhhl/table/"]
    assert table is not None and len(table.rows) == 3

    # an unsupported league never touches the network
    asked.clear()
    assert await src.fetch_standings("hockey/khl") is None
    assert asked == []


async def test_fetch_is_always_empty():
    """Games belong to MatchTV — this provider is standings-only."""
    def never(request):
        raise AssertionError("must not call the network")

    src = _source(httpx.MockTransport(never))
    result = await src.fetch([WHL], "2026-12-21")
    assert result.games == [] and result.clubs == []
    assert result.warnings == []


async def test_403_raises_source_blocked():
    def blocked(request):
        return httpx.Response(403)

    src = _source(httpx.MockTransport(blocked))
    with pytest.raises(SourceBlockedError) as exc_info:
        await src.fetch_standings(WHL)
    assert exc_info.value.status_code == 403


async def test_other_errors_degrade_to_none():
    def broken(request):
        return httpx.Response(500)

    src = _source(httpx.MockTransport(broken))
    assert await src.fetch_standings(WHL) is None

    def wrong_type(request):
        return httpx.Response(200, text='{"error": 1}',
                               headers={"content-type": "application/json"})

    src = _source(httpx.MockTransport(wrong_type))
    assert await src.fetch_standings(WHL) is None