"""Jolpica source tests — offline, from saved api.jolpi.ca fixtures.

The fixtures are verbatim live payloads (captured 2026-12-22): the 2026
season calendar via ``/current.json`` (23 races, the last one Abu Dhabi on
Dec 6) and the full drivers' table via ``/2026/driverStandings.json``.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import httpx
import pytest

from app.core.sources.base import RateLimiter, SourceBlockedError
from app.core.sources.jolpica import (
    CURRENT_URL,
    LEAGUE_ID,
    STANDINGS_URL,
    JolpicaSource,
    parse_driver_standings,
    parse_race_table,
)

FIXTURES = Path(__file__).parent / "fixtures" / "jolpica"

DAY = "2026-12-06"  # the fixture calendar's last race day (Abu Dhabi, round 23)
ABU_DHABI_START_MS = int(dt.datetime(2026, 12, 6, 13, 0, tzinfo=dt.UTC).timestamp() * 1000)


def _fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _source(transport: httpx.MockTransport) -> JolpicaSource:
    import app.core.sources.jolpica as jolpica_mod
    jolpica_mod._limiter = RateLimiter(0)  # politeness gap must not slow tests
    return JolpicaSource(transport=transport)


def _handler(request: httpx.Request) -> httpx.Response:
    """Route fixture payloads by URL; unknown paths 404 like the real API."""
    path = request.url.path
    if path == "/ergast/f1/current.json":
        return httpx.Response(200, json=_fixture("current.json"))
    if path == "/ergast/f1/2026/driverStandings.json":
        return httpx.Response(200, json=_fixture("driver_standings_2026.json"))
    return httpx.Response(404, json={"error": "not found"})


# -------------------------------------------------------------------------- parsers


def test_parse_race_table_maps_whole_calendar():
    games = parse_race_table(_fixture("current.json"), now_ms=0)
    assert len(games) == 23  # the full 2026 calendar
    first = games[0]
    assert first.id == "jolpica:f1:2026:1"
    assert first.league_id == LEAGUE_ID
    assert first.source == "jolpica"
    assert first.title == "F1 2026 Round 1: Australian Grand Prix"
    # event-style: one race is one game, no home/away sides (ESPN racing pattern)
    assert first.home is None and first.away is None
    assert first.start_ms == int(
        dt.datetime(2026, 3, 8, 4, 0, tzinfo=dt.UTC).timestamp() * 1000)
    assert first.end_ms is None
    assert first.state == "pre"  # now_ms=0 -> no 2026 race has started yet

    last = games[-1]
    assert last.id == "jolpica:f1:2026:23"
    assert last.title == "F1 2026 Round 23: Abu Dhabi Grand Prix"


def test_parse_race_table_state_flips_around_start():
    games = parse_race_table(_fixture("current.json"), day=DAY, now_ms=ABU_DHABI_START_MS - 1)
    assert [g.id for g in games] == ["jolpica:f1:2026:23"]
    assert games[0].state == "pre"
    games = parse_race_table(_fixture("current.json"), day=DAY, now_ms=ABU_DHABI_START_MS)
    assert games[0].state == "post"


def test_parse_race_table_day_filter():
    # races are keyed by their exact date: the requested day emits at most one round
    assert [g.id for g in parse_race_table(_fixture("current.json"), day="2026-03-08")] == \
        ["jolpica:f1:2026:1"]
    assert parse_race_table(_fixture("current.json"), day="2026-01-01") == []
    # a not-yet-started season (Races: []) parses to no games, not an error
    assert parse_race_table(_fixture("season_2027.json")) == []
    # garbage calendar (missing MRData) is empty, never a crash
    assert parse_race_table({}) == []


def test_parse_race_table_malformed_round_kept_but_flagged():
    payload = {"MRData": {"RaceTable": {"season": "2026", "Races": [
        {"season": "2026", "round": "5", "raceName": "X Grand Prix"},  # no date/time
    ]}}}
    games = parse_race_table(payload)
    assert len(games) == 1
    assert games[0].time_valid is False
    assert games[0].all_day is True
    assert games[0].start_ms == 0


def test_parse_driver_standings_full_table():
    table = parse_driver_standings(_fixture("driver_standings_2026.json"))
    assert table is not None
    assert table.league_id == LEAGUE_ID
    assert table.season == "2026"  # F1 seasons are single-year keys
    assert len(table.rows) == 25
    top = table.rows[0]
    assert top.position == 1
    assert top.provider_id == "antonelli"
    assert top.name == "Andrea Kimi Antonelli"
    assert top.points == 442
    assert top.won == 10
    # rows come back ordered by championship position
    positions = [r.position for r in table.rows]
    assert positions == sorted(positions)


def test_parse_driver_standings_degenerate_payloads():
    assert parse_driver_standings({}) is None
    assert parse_driver_standings({"MRData": {"StandingsTable": {"StandingsLists": []}}}) is None
    # no season key -> nothing stable to key the table by
    payload = {"MRData": {"StandingsTable": {"StandingsLists": [{"DriverStandings": []}]}}}
    assert parse_driver_standings(payload) is None


# ------------------------------------------------------------------------- source


def test_supports_is_strict():
    src = _source(httpx.MockTransport(_handler))
    assert src.supports(LEAGUE_ID) is True
    for other in ("hockey/khl", "football/epl", "soccer/eng.1", "mma/ufc", ""):
        assert src.supports(other) is False


async def test_fetch_flow_day_and_standings():
    """The full pass: current.json for the day's race, then the standings."""
    src = _source(httpx.MockTransport(_handler))

    result = await src.fetch([LEAGUE_ID], DAY)
    assert result.provider == "jolpica"
    assert result.warnings == []
    assert [g.id for g in result.games] == ["jolpica:f1:2026:23"]
    assert result.games[0].title == "F1 2026 Round 23: Abu Dhabi Grand Prix"

    table = await src.fetch_standings(LEAGUE_ID)
    assert table is not None
    assert table.season == "2026"
    assert len(table.rows) == 25


async def test_fetch_ignores_unrequested_leagues_and_bad_days():
    src = _source(httpx.MockTransport(_handler))
    result = await src.fetch(["hockey/khl"], DAY)  # not ours: no request made
    assert result.games == [] and result.warnings == []

    result = await src.fetch([LEAGUE_ID], "not-a-day")
    assert result.games == []
    assert result.warnings and "bad day" in result.warnings[0]

    assert await src.fetch_standings("hockey/khl") is None  # foreign league


async def test_fetch_standings_resolves_season_from_cache_then_probe():
    """After a fetch the cached RaceTable supplies the season — one current.json
    call for the whole pass; without a fetch it probes once itself."""
    calls = {"current": 0}

    def counting_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/ergast/f1/current.json":
            calls["current"] += 1
        return _handler(request)

    src = _source(httpx.MockTransport(counting_handler))
    await src.fetch([LEAGUE_ID], DAY)
    table = await src.fetch_standings(LEAGUE_ID)
    assert table is not None and calls["current"] == 1  # fetch reused, no second probe

    cold = _source(httpx.MockTransport(counting_handler))
    table = await cold.fetch_standings(LEAGUE_ID)
    assert table is not None and calls["current"] == 2  # cold pass probes once


async def test_fetch_flow_survives_broken_feed():
    """Non-JSON answer or server error degrades to warnings, never a crash."""
    def html_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>maintenance</html>",
                              headers={"content-type": "text/html"})

    src = _source(httpx.MockTransport(html_handler))
    result = await src.fetch([LEAGUE_ID], DAY)
    assert result.games == []
    assert result.warnings and "current.json failed" in result.warnings[0]
    assert await src.fetch_standings(LEAGUE_ID) is None


@pytest.mark.parametrize("status", [403, 429])
async def test_throttle_raises_blocked(status: int):
    def blocked_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status)

    src = _source(httpx.MockTransport(blocked_handler))
    with pytest.raises(SourceBlockedError) as exc:
        await src.fetch([LEAGUE_ID], DAY)
    assert exc.value.status_code == status

    with pytest.raises(SourceBlockedError):
        await src.fetch_standings(LEAGUE_ID)


async def test_standings_url_uses_current_season():
    """The standings request targets /{season}/driverStandings.json — the bare
    path (the round-suffixed form returns a position window, not the table)."""
    seen: list[str] = []

    def recording_handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return _handler(request)

    src = _source(httpx.MockTransport(recording_handler))
    await src.fetch([LEAGUE_ID], DAY)
    await src.fetch_standings(LEAGUE_ID)
    assert CURRENT_URL in seen[0]
    assert seen[1] == STANDINGS_URL.format(season="2026")
