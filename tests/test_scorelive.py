"""scorelive.ru (volleyball day feed) source tests — offline, inline fixtures.

The fixture mirrors the live page: tournament ``<section class="tb">`` blocks
each headed by ``<header class="tb-h">`` with the league slug, matches as
``<li class="m ...">`` with ``data-id``/``data-c``/``data-ts`` attributes,
``is-live``/``is-done`` lifecycle classes, ``win``/``lose`` side classes and
``<b class="s1/s2[ w]">`` set scores. A second, non-target tournament sits
next door to prove foreign sections never leak in.
"""
from __future__ import annotations

import httpx
import pytest

from app.core.leagues import VOLLEY_RUS
from app.core.sources.base import RateLimiter, SourceBlockedError
from app.core.sources.scorelive import (
    LEAGUE_TARGETS,
    ScoreliveSource,
    parse_day_html,
)

DAY = "2026-12-21"

# Russian clubs carry U+2060 word joiners on the live site — one here on
# purpose, to prove the parser strips them.
_JOINER = "\u2060"

FIXTURE = f"""<html><body>
<div><section class="tb"><header class="tb-h"><a href="/volleyball/kitay-universitetskaya-liga/"><span class="tb-c">Китай</span><span class="tb-n">Университетская лига</span></a></header><ul>
<li class="m is-done m-setsport" data-id="70895116" data-c="410608,411849" data-t="504" data-ts="1797801900"><a class="m-link" href="/match/some-tie/"><span class="m-time"><span class="m-ft">Конец</span></span><span class="m-teams"><span class="m-team lose"><span class="av av-logo"><img src="/data/logos/w48/pari/410608.webp" alt="" width="24" height="24"></span><span class="m-name">Ребаза Акоста</span></span><span class="m-team win"><span class="av av-logo"><img src="/data/logos/w48/pari/411849.webp" alt="" width="24" height="24"></span><span class="m-name">Геминис</span></span></span><span class="m-score"><b class="s1">0</b><b class="s2 w">2</b></span></a></li>
</ul></section></div>
<div><section class="tb"><header class="tb-h"><a href="/volleyball/rossiya-superliga/"><span class="tb-c">Россия</span><span class="tb-n">Суперлига</span></a></header><ul>
<li class="m m-setsport" data-id="70889408" data-c="789230,788884" data-t="1884" data-ts="1797861300"><a class="m-link" href="/match/o-renburzhye/"><time datetime="2026-12-21T19:30:00+03:00">19:30</time><span class="m-teams"><span class="m-team"><span class="av av-logo"><img src="/data/logos/w48/pari/789230.webp" alt=""></span><span class="m-name">Оренбур{_JOINER}жье</span></span><span class="m-team"><span class="av av-logo"><img src="/data/logos/w48/pari/788884.webp" alt=""></span><span class="m-name">Кузбасс</span></span></span></a></li>
<li class="m is-live m-setsport" data-id="70992591" data-c="111111,222222" data-t="1884" data-ts="1797812700" data-dur="90" style="--p:96%"><a class="m-link" href="/match/live-tie/"><span class="m-time m-time-long"><span class="m-min">3-й{_JOINER} сет</span></span><span class="m-teams"><span class="m-team"><span class="av av-logo"><img src="/data/logos/w48/pari/111111.webp" alt=""></span><span class="m-name">Заречье{_JOINER}-Одинцово</span></span><span class="m-team"><span class="av av-logo"><img src="/data/logos/w48/pari/222222.webp" alt=""></span><span class="m-name">Урал</span></span></span><span class="m-score"><b class="s1">1</b><b class="s2">2</b></span></a></li>
<li class="m is-done m-setsport" data-id="70915216" data-c="333333,444444" data-t="504" data-ts="1797801900"><a class="m-link" href="/match/done-tie/"><span class="m-time"><span class="m-ft">Конец</span></span><span class="m-teams"><span class="m-team lose"><span class="av av-logo"><img src="/data/logos/w48/pari/333333.webp" alt=""></span><span class="m-name">Локо-ОмГУФК</span></span><span class="m-team win"><span class="av av-logo"><img src="/data/logos/w48/pari/444444.webp" alt=""></span><span class="m-name">Динамо{_JOINER}</span></span></span><span class="m-score"><b class="s1 w">2</b><b class="s2">1</b></span></a></li>
</ul></section></div>
<li class="m" data-id="99999999" data-c="1,2" data-ts="1797861300"><span class="m-name"> Sidebar leak must not parse</span></li>
</body></html>"""


def _source(transport: httpx.MockTransport) -> ScoreliveSource:
    import app.core.sources.scorelive as sl_mod

    sl_mod._limiter = RateLimiter(0)   # politeness gap must not slow tests
    return ScoreliveSource(transport=transport)


def _handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == f"/volleyball/{DAY}/":
        return httpx.Response(200, text=FIXTURE, headers={"content-type": "text/html"})
    return httpx.Response(404)


# ------------------------------------------------------------------ pure parser


def test_parse_day_maps_all_three_lifecycle_states():
    games = {g.id: g for g in parse_day_html(FIXTURE)}
    assert len(games) == 3   # target league only — kitay + sidebar stay out

    pre = games["scorelive:volleyball:70889408"]
    assert pre.state == "pre"
    assert pre.start_ms == 1797861300 * 1000
    assert pre.home.score is None and pre.away.score is None
    assert pre.home.winner is False and pre.away.winner is False
    # word joiners stripped from names and clock text
    assert pre.home.name == "Оренбуржье"
    assert pre.home.provider_id == "789230"   # data-c is home-first
    assert pre.away.provider_id == "788884"
    assert pre.home.logo_url == "https://scorelive.ru/data/logos/w48/pari/789230.webp"
    assert pre.title == "Оренбуржье — Кузбасс"

    live = games["scorelive:volleyball:70992591"]
    assert live.state == "live"
    assert live.status_text == "3-й сет"
    assert live.home.score == "1" and live.away.score == "2"   # sets won
    assert live.home.name == "Заречье-Одинцово"

    done = games["scorelive:volleyball:70915216"]
    assert done.state == "post"
    assert done.home.score == "2" and done.away.score == "1"
    assert done.away.winner and not done.home.winner   # win/lose side classes
    assert done.home.name == "Локо-ОмГУФК"
    assert done.away.name == "Динамо"


def test_foreign_sections_never_leak():
    # the kitay done-match (same shapes, different slug) and the stray
    # sidebar <li> after the last </section> must not be emitted
    games = parse_day_html(FIXTURE)
    ids = {g.id for g in games}
    assert "scorelive:volleyball:70895116" not in ids   # kitay section
    assert "scorelive:volleyball:99999999" not in ids   # sidebar leak


def test_duplicate_match_ids_collapse():
    html = FIXTURE.replace(
        '</ul></section></div>\n<li class="m"',
        '</ul><li class="m is-done m-setsport" data-id="70915216" data-c="333333,444444" data-ts="1797801900"><span class="m-teams"><span class="m-team win"><span class="m-name">Динамо</span></span><span class="m-team lose"><span class="m-name">Локо-ОмГУФК</span></span></span><span class="m-score"><b class="s1 w">2</b><b class="s2">1</b></span></li></section></div>\n<li class="m"', 1)
    games = parse_day_html(html)
    assert len(games) == 3   # the repeated id is emitted once


def test_malformed_rows_are_skipped():
    html = FIXTURE.replace(
        '<li class="m is-live m-setsport" data-id="70992591"',
        '<li class="m is-live m-setsport" data-id=""', 1)   # no match id
    games = parse_day_html(html)
    assert len(games) == 2


def test_only_the_russian_superliga_is_served():
    assert LEAGUE_TARGETS == {"volleyball/rus.1": "rossiya-superliga"}
    src = ScoreliveSource()
    assert src.supports(VOLLEY_RUS)
    assert not src.supports("hockey/khl")
    assert not src.supports("soccer/rus.1")


# ------------------------------------------------------------------ source plumbing


async def test_fetch_requests_the_day_page():
    asked: list[str] = []

    def handler(request):
        asked.append(request.url.path)
        return _handler(request)

    src = _source(httpx.MockTransport(handler))
    result = await src.fetch([VOLLEY_RUS, "hockey/khl"], DAY)
    assert asked == [f"/volleyball/{DAY}/"]      # one request for the whole feed
    assert {g.league_id for g in result.games} == {VOLLEY_RUS}
    assert result.warnings == []


async def test_unsupported_leagues_never_touch_network():
    def never(request):
        raise AssertionError("must not call the network")

    src = _source(httpx.MockTransport(never))
    result = await src.fetch(["hockey/khl", "soccer/eng.1"], DAY)
    assert result.games == [] and result.warnings == []


async def test_bad_day_is_a_warning_not_a_crash():
    def never(request):
        raise AssertionError("must not call the network")

    src = _source(httpx.MockTransport(never))
    result = await src.fetch([VOLLEY_RUS], "21.12.2026")
    assert result.games == []
    assert result.warnings, "a malformed day is reported, not fatal"


async def test_403_raises_source_blocked():
    def blocked(request):
        return httpx.Response(403)

    src = _source(httpx.MockTransport(blocked))
    with pytest.raises(SourceBlockedError) as exc_info:
        await src.fetch([VOLLEY_RUS], DAY)
    assert exc_info.value.status_code == 403


async def test_network_and_parse_errors_degrade_to_warnings():
    def broken(request):
        return httpx.Response(500)

    src = _source(httpx.MockTransport(broken))
    result = await src.fetch([VOLLEY_RUS], DAY)
    assert result.games == [] and result.warnings

    def wrong_type(request):
        return httpx.Response(200, text="{}", headers={"content-type": "application/json"})

    src = _source(httpx.MockTransport(wrong_type))
    result = await src.fetch([VOLLEY_RUS], DAY)
    assert result.games == [] and result.warnings


async def test_fetch_standings_is_always_none():
    def never(request):
        raise AssertionError("must not call the network")

    src = _source(httpx.MockTransport(never))
    assert await src.fetch_standings(VOLLEY_RUS) is None