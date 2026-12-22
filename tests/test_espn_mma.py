"""ESPN-MMA source tests — offline, from saved site-API scoreboard fixtures.

Fixtures captured live 2026-12-22 (see ``tests/fixtures/espn_mma/``):
``scoreboard_upcoming.json`` (scheduled 13-bout card), ``scoreboard_finished.json``
(final card with winners) and ``scoreboard_empty.json`` (a day with no event).
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import httpx
import pytest

from app.core.sources.base import RateLimiter, SourceBlockedError
from app.core.sources.espn_mma import (
    LEAGUE_ID,
    PROVIDER,
    EspnMmaSource,
    _start_ms,
    _state,
    parse_scoreboard,
)

FIXTURES = Path(__file__).parent / "fixtures" / "espn_mma"

DAY = "2027-01-16"  # date the upcoming-card fixture was captured for


def _load(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch):
    """Keep the politeness limiter out of the offline tests."""
    import app.core.sources.espn_mma as mod
    monkeypatch.setattr(mod, "_limiter", RateLimiter(0))


def _ms(iso: str) -> int:
    return int(dt.datetime.fromisoformat(iso).timestamp() * 1000)  # py3.11+ "Z"


# ------------------------------------------------------------------------ pure parsers


def test_state_mapping():
    assert _state("pre") == "pre"
    assert _state("in") == "live"   # ESPN's live state is "in"
    assert _state("post") == "post"
    assert _state(None) == "pre"    # anything unknown counts as scheduled


def test_start_ms_parsing():
    assert _start_ms("2027-01-16T22:00Z") == _ms("2027-01-16T22:00:00+00:00")
    assert _start_ms("") is None
    assert _start_ms(None) is None
    assert _start_ms("garbage") is None


def test_parse_scoreboard_upcoming_full_card():
    payload = _load("scoreboard_upcoming.json")
    games = parse_scoreboard(payload)
    assert len(games) == 13  # the whole card, not just the main bout
    # every bout keeps its own fight time (the card spans clock times)
    starts = {c["id"]: _ms(c["date"]) for c in payload["events"][0]["competitions"]}
    for g in games:
        assert g.id.startswith(f"{PROVIDER}:mma:600062421:")
        assert g.league_id == LEAGUE_ID
        assert g.source == PROVIDER
        assert g.state == "pre"
        assert g.start_ms == starts[g.id.rsplit(":", 1)[-1]]
        assert g.end_ms is None
        assert g.time_valid
        # scheduled bouts have no winner yet
        assert not g.home.winner and not g.away.winner
        # both sides are fighters with provider ids and short names
        for side in (g.home, g.away):
            assert side.provider == PROVIDER
            assert side.provider_id
            assert side.name
            assert side.short_name
        # title carries the event name and both fighters
        assert g.title.startswith("UFC Fight Night: Rodriguez vs. Garcia: ")
        assert " vs " in g.title
        # status text is the weight class
        assert g.status_text  # e.g. "W Strawweight"


def test_parse_scoreboard_side_placement_by_order():
    """``order`` 1 is the home side even when ESPN lists order 2 first."""
    payload = _load("scoreboard_upcoming.json")
    games = {g.id: g for g in parse_scoreboard(payload)}
    game = next(g for g in games.values() if g.id.endswith(":401936041"))
    by_id = {s.provider_id: s for s in (game.home, game.away)}
    assert by_id["4348673"] is game.home   # Sam Hughes, order 1
    assert by_id["3102702"] is game.away   # Karolina Kowalkiewicz, order 2
    assert game.away.name == "Karolina Kowalkiewicz"
    assert game.home.name == "Sam Hughes"


def test_parse_scoreboard_finished_card_has_winners():
    games = parse_scoreboard(_load("scoreboard_finished.json"))
    assert len(games) == 14
    for g in games:
        assert g.id.startswith(f"{PROVIDER}:mma:600059339:")
        assert g.state == "post"
        # exactly one winner per finished bout
        assert g.home.winner != g.away.winner
    # known bout: Luciano (order 2) beat Spasić (order 1)
    game = next(g for g in games if g.id.endswith(":401902577"))
    assert game.home.winner is False and game.home.name == "Marina Spasić"
    assert game.away.winner is True and game.away.name == "Stephanie Luciano"
    assert game.title == "UFC Fight Night: Medić vs. Rodriguez: " \
                         "Marina Spasić vs Stephanie Luciano"


def test_parse_scoreboard_empty_day():
    assert parse_scoreboard(_load("scoreboard_empty.json")) == []
    assert parse_scoreboard({}) == []


def test_parse_scoreboard_skips_unusable_bouts():
    """No ids, no dates or nameless fighters -> the bout is skipped."""
    def bout(cid, date, comps):
        return {"id": cid, "date": date, "competitors": comps}

    fighter = {"id": "1", "order": 1, "athlete": {"displayName": "A"}}
    payload = {"events": [{"id": "e1", "name": "X", "competitions": [
        bout("c1", "2027-01-16T22:00Z", [fighter]),                    # one side only
        bout("", "2027-01-16T22:00Z", [fighter, dict(fighter, id="2", order=2)]),
        bout("c3", None, [dict(fighter, id="1"), dict(fighter, id="2", order=2)]),
        bout("c4", "2027-01-16T22:00Z",
             [{"order": 1, "athlete": {}}, {"order": 2, "athlete": {}}]),  # no names
        {"competitions": []},
    ]}]}
    # event without an id: its bouts cannot be namespaced either
    payload["events"].append({"name": "no id", "competitions": [
        bout("c5", "2027-01-16T22:00Z", [dict(fighter, id="1"),
                                         dict(fighter, id="2", order=2)])]})
    assert parse_scoreboard(payload) == []


def test_parse_scoreboard_dedupes_repeated_competition():
    """The same competition listed twice under one event yields one game."""
    bout = {"id": "c1", "date": "2027-01-16T22:00Z", "competitors": [
        {"id": "1", "order": 1, "athlete": {"displayName": "A"}},
        {"id": "2", "order": 2, "athlete": {"displayName": "B"}},
    ]}
    payload = {"events": [{"id": "e1", "name": "X", "competitions": [bout, bout]}]}
    assert len(parse_scoreboard(payload)) == 1


# ------------------------------------------------------------------------ fetch flow


def _handler(payload, seen: list):
    async def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=payload,
                              headers={"Content-Type": "application/json"})
    return handle


async def test_fetch_flow_one_request_for_the_whole_card():
    seen: list[str] = []
    src = EspnMmaSource(transport=httpx.MockTransport(_handler(_load("scoreboard_upcoming.json"), seen)))
    result = await src.fetch([LEAGUE_ID], DAY)

    assert len(seen) == 1  # no core-API round trips
    assert "/apis/site/v2/sports/mma/ufc/scoreboard" in seen[0]
    assert "dates=20270116" in seen[0]
    assert result.provider == PROVIDER
    assert len(result.games) == 13
    assert result.warnings == []


async def test_fetch_ignores_unrelated_leagues_without_requesting():
    seen: list[str] = []
    src = EspnMmaSource(transport=httpx.MockTransport(_handler({"events": []}, seen)))
    result = await src.fetch(["hockey/nhl", "soccer/eng.1"], DAY)
    assert result.games == []
    assert seen == []  # strict supports(): nothing to do, nothing fetched


async def test_fetch_bad_day_warns_without_requesting():
    seen: list[str] = []
    src = EspnMmaSource(transport=httpx.MockTransport(_handler({"events": []}, seen)))
    result = await src.fetch([LEAGUE_ID], "16-01-2027")
    assert seen == []
    assert len(result.warnings) == 1
    assert "bad day" in result.warnings[0]


async def test_fetch_http_error_becomes_warning():
    async def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    src = EspnMmaSource(transport=httpx.MockTransport(handle))
    result = await src.fetch([LEAGUE_ID], DAY)
    assert result.games == []
    assert len(result.warnings) == 1
    assert "scoreboard failed" in result.warnings[0]


@pytest.mark.parametrize("code", [403, 429])
async def test_fetch_blocked_raises(code):
    async def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(code)

    src = EspnMmaSource(transport=httpx.MockTransport(handle))
    with pytest.raises(SourceBlockedError) as excinfo:
        await src.fetch([LEAGUE_ID], DAY)
    assert excinfo.value.status_code == code
    assert PROVIDER in str(excinfo.value)


def test_supports_is_strict():
    src = EspnMmaSource()
    assert src.supports("mma/ufc")
    assert not src.supports("hockey/nhl")
    assert not src.supports("soccer/eng.1")
    assert not src.supports("mma/bellator")  # only UFC
    assert not src.supports("")


async def test_fetch_standings_is_none():
    assert await EspnMmaSource().fetch_standings(LEAGUE_ID) is None
