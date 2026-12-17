"""Premier League (FA Cup) source tests — offline, from saved SDP fixtures."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import httpx
import pytest

from app.core.sources.base import RateLimiter, SourceBlockedError
from app.core.sources.premierleague import (
    LEAGUE_TARGETS,
    PremierleagueSource,
    _season_for_day,
    _start_ms,
    _state,
    parse_matches,
)

FIXTURES = Path(__file__).parent / "fixtures" / "premierleague"

LEAGUE = "soccer/eng.fa"


def _fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _source(transport: httpx.MockTransport) -> PremierleagueSource:
    import app.core.sources.premierleague as pl_mod

    pl_mod._limiter = RateLimiter(0)   # politeness gap must not slow tests
    pl_mod._season_cache.clear()       # every test starts with a cold cache
    return PremierleagueSource(transport=transport)


def _handler(request: httpx.Request) -> httpx.Response:
    """Serve the fixture for any season; unknown query -> 404 like the real site."""
    if request.url.params.get("competition") == "1" and request.url.params.get("season"):
        return httpx.Response(200, json=_fixture("matches_fa_cup.json"),
                              headers={"content-type": "application/json"})
    return httpx.Response(404)


# ------------------------------------------------------------------ pure parsers


def test_state_mapping():
    assert _state("PreMatch") == "pre"
    assert _state("FullTime") == "post"
    assert _state("1stHalf") == "live"     # anything in-between is rolling
    assert _state(None) == "live"          # unknown label, ball assumed rolling


def test_start_ms_converts_london_wall_time():
    # winter: GMT, wall time == UTC
    ms, valid = _start_ms("2026-12-05 15:00:00")
    assert valid
    assert ms == int(dt.datetime(2026, 12, 5, 15, 0, tzinfo=dt.UTC).timestamp() * 1000)
    # summer: BST (+1) — June kickoff at 19:30 local is 18:30 UTC
    ms, valid = _start_ms("2026-06-20 19:30:00")
    assert valid
    assert ms == int(dt.datetime(2026, 6, 20, 18, 30, tzinfo=dt.UTC).timestamp() * 1000)
    assert _start_ms(None) == (None, False)
    assert _start_ms("garbage") == (None, False)


def test_season_for_day():
    assert _season_for_day(dt.date(2026, 12, 17)) == 2026   # mid-season
    assert _season_for_day(dt.date(2027, 1, 8)) == 2026     # cup runs into spring
    assert _season_for_day(dt.date(2027, 7, 1)) == 2027     # next season opens in July
    assert _season_for_day(dt.date(2027, 6, 30)) == 2026


def test_parse_matches_maps_all_three_shapes():
    rows = _fixture("matches_fa_cup.json")["data"]
    games = {g.id: g for g in parse_matches(rows, LEAGUE)}
    assert len(games) == 3

    pre = games["premierleague:soccer:2702577"]     # scheduled round-3 tie
    assert pre.state == "pre"
    assert pre.home.score is None and pre.away.score is None
    assert pre.status_text is None
    assert pre.home.name == "Bradford City" and pre.away.name == "Arsenal"
    assert pre.title == "Bradford City — Arsenal"   # home-first
    # Premier League clubs ride the ESPN dictionary for free
    assert pre.away.name_ru == "Арсенал"
    assert pre.home.name_ru is None                 # non-league club: no guess
    assert pre.home.logo_url and "resources.premierleague.com" in pre.home.logo_url
    assert pre.home.provider_id == "55"

    win = games["premierleague:soccer:2700420"]     # full-time winner
    assert win.state == "post"
    assert win.home.score == "3" and win.away.score == "0"
    assert win.home.winner and not win.away.winner
    assert win.status_text is None                  # finished rows show no clock

    pens = games["premierleague:soccer:2700411"]    # drawn tie decided on penalties
    assert pens.state == "post"
    assert pens.home.score == "3" and pens.away.score == "3"
    assert pens.home.winner and not pens.away.winner  # 5-3 on penalties


def test_live_tie_carries_minute_and_scores():
    rows = _fixture("matches_fa_cup.json")["data"]
    for row in rows:
        row["period"] = "2ndHalf"
        row["clock"] = "63"
    games = parse_matches(rows, LEAGUE, day="2026-12-05")
    assert len(games) == 2  # the January tie is filtered out by day
    for g in games:
        assert g.state == "live"
        assert g.status_text == "63′"
        assert g.home.score is not None and g.away.score is not None


def test_day_filter_uses_local_date():
    rows = _fixture("matches_fa_cup.json")["data"]
    assert len(parse_matches(rows, LEAGUE, day="2026-12-05")) == 2
    assert len(parse_matches(rows, LEAGUE, day="2027-01-08")) == 1
    assert len(parse_matches(rows, LEAGUE)) == 3  # no day: whole season


# ------------------------------------------------------------------ source plumbing


async def test_fetch_day_flow_asks_the_right_season():
    asked: list[str] = []

    def handler(request):
        asked.append(request.url.params.get("season", ""))
        return _handler(request)

    src = _source(httpx.MockTransport(handler))
    result = await src.fetch([LEAGUE, "soccer/rus.1"], "2026-12-05")
    assert asked == ["2026"]               # December belongs to season 2026
    assert {g.league_id for g in result.games} == {LEAGUE}
    assert result.warnings == []

    # January of the next year is still the same cup season
    src2 = _source(httpx.MockTransport(handler))
    await src2.fetch([LEAGUE], "2027-01-08")
    assert asked == ["2026", "2026"]


async def test_fetch_caches_the_season_payload():
    calls = 0

    def counting(request):
        nonlocal calls
        calls += 1
        return _handler(request)

    import app.core.sources.premierleague as pl_mod

    src = _source(httpx.MockTransport(counting))
    await src.fetch([LEAGUE], "2026-12-05")
    await src.fetch([LEAGUE], "2026-12-05")   # same season — cache hit
    assert calls == 1

    pl_mod._season_cache.clear()
    await src.fetch([LEAGUE], "2027-01-08")   # cold cache — one more request
    assert calls == 2


async def test_fetch_follows_the_next_cursor():
    """Two pages, second flagged with a cursor — both halves must land."""
    calls = 0

    def paged(request):
        nonlocal calls
        calls += 1
        all_rows = _fixture("matches_fa_cup.json")["data"]
        if calls == 1:
            # first half of the season grid + a cursor to the second half
            return httpx.Response(200, json={
                "pagination": {"_limit": 100, "_prev": None, "_next": "ZG95"},
                "data": all_rows[:1],
            }, headers={"content-type": "application/json"})
        # second half, no cursor: the walk ends here
        return httpx.Response(200, json={
            "pagination": {"_limit": 100, "_prev": None, "_next": None},
            "data": all_rows[1:],
        }, headers={"content-type": "application/json"})

    src = _source(httpx.MockTransport(paged))
    result = await src.fetch([LEAGUE], "2026-12-05")
    assert calls == 2
    assert len(result.games) == 2   # both December ties arrive, across pages


async def test_fetch_403_raises_source_blocked():
    def blocked(request):
        return httpx.Response(403)

    src = _source(httpx.MockTransport(blocked))
    with pytest.raises(SourceBlockedError) as exc_info:
        await src.fetch([LEAGUE], "2026-12-05")
    assert exc_info.value.status_code == 403


async def test_fetch_bad_day_or_unsupported_never_touches_network():
    def never(request):
        raise AssertionError("must not call the network")

    src = _source(httpx.MockTransport(never))
    result = await src.fetch([LEAGUE], "16.12.2026")
    assert result.games == []
    assert result.warnings, "a malformed day is reported, not fatal"

    result = await src.fetch(["soccer/rus.1", "hockey/khl"], "2026-12-05")
    assert result.games == [] and result.warnings == []


async def test_fetch_standings_is_none():
    def never(request):
        raise AssertionError("must not call the network")

    src = _source(httpx.MockTransport(never))
    assert await src.fetch_standings(LEAGUE) is None


def test_supports_only_the_fa_cup():
    src = PremierleagueSource()
    assert src.supports("soccer/eng.fa")
    assert not src.supports("soccer/eng.1")   # Championship is ESPN's
    assert not src.supports("soccer/rus.1")
    assert set(LEAGUE_TARGETS) == {"soccer/eng.fa"}