"""MatchTV source tests — offline, from a saved match-center fixture."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import httpx
import pytest

from app.core import models
from app.core.sources.base import RateLimiter, SourceBlockedError
from app.core.sources.matchtv import (
    MatchtvSource,
    _start_ms,
    _state,
    _status_text,
    parse_day,
)
from app.db import get_session

FIXTURES = Path(__file__).parent / "fixtures" / "matchtv"

DAY = "2026-12-16"  # date the fixture was captured for

# the fixture's day covered all five matchtv.* leagues (cups are skipped)
SERVED = {
    "hockey/matchtv.vhl", "hockey/matchtv.mhl", "hockey/matchtv.whl",
    "basketball/matchtv.vtb", "soccer/matchtv.pol.1",
}


def _fixture():
    return json.loads((FIXTURES / "match_center.json").read_text(encoding="utf-8"))


def _source(transport: httpx.MockTransport) -> MatchtvSource:
    matchtv_limiter = RateLimiter(0)  # politeness gap must not slow tests
    import app.core.sources.matchtv as mt_mod
    mt_mod._limiter = matchtv_limiter
    return MatchtvSource(transport=transport)


def _handler(request: httpx.Request) -> httpx.Response:
    """Route fixture payloads by URL; unknown paths 404 like the real site."""
    path = request.url.path
    if "/api/v1/games/match-center" in path:
        return httpx.Response(200, json=_fixture(),
                              headers={"content-type": "application/json"})
    return httpx.Response(404)


# ------------------------------------------------------------------ pure parsers


def test_parse_day_maps_all_matchtv_leagues():
    games = parse_day(_fixture())
    assert {g.league_id for g in games} == SERVED  # cups/others are skipped
    assert len(games) == 12
    for g in games:
        assert g.source == "matchtv"
        assert g.id.startswith("matchtv:")
        assert g.state in {"pre", "live", "post"}
        assert g.home is not None and g.away is not None
        assert g.home.provider_id and g.away.provider_id
        assert g.home.logo_url and "s-cdn.sportbox.ru" in g.home.logo_url


def test_parse_day_finished_games_have_scores_and_winners():
    games = parse_day(_fixture())
    post = [g for g in games if g.state == "post"]
    assert post == games  # the fixture's day is over for every served league
    for g in post:
        assert g.home.score is not None and g.away.score is not None
        assert g.status_text is None  # finished rows don't show a clock
        assert g.home.winner or g.away.winner  # hockey/basketball/soccer all end with a winner


def test_state_mapping():
    assert _state("FUTURE") == "pre"
    assert _state("LIVE") == "live"
    assert _state("END") == "post"
    assert _state("CANCELLED") == "pre"  # never claim live/post on a guess
    assert _state(None) == "pre"


def test_start_ms_parses_moscow_offset():
    ms, valid = _start_ms("2026-12-16T23:00:00+03:00")
    assert valid
    assert ms == int(dt.datetime(2026, 12, 16, 20, 0, tzinfo=dt.UTC).timestamp() * 1000)
    assert _start_ms(None) == (None, False)
    assert _start_ms("garbage") == (None, False)


def test_status_text_live_clock():
    event = {
        "eventState": "LIVE",
        "periodText": "Т2",
        "liveTime": {"title": "90", "isAddedTime": True, "isNumeric": True},
    }
    assert _status_text(event) == "Т2, 90′"
    assert _status_text({"liveTime": {"title": "56"}}) == "56′"
    assert _status_text({"eventState": "END"}) is None


def test_extra_score_goes_in_parentheses():
    event = {
        "id": "x1",
        "startTime": "2026-12-16T20:00:00+03:00",
        "eventState": "END",
        "homeParticipant": {"id": "h", "name": "Х", "score": {"total": "1", "extra": "3"}, "isWinner": True},
        "guestParticipant": {"id": "g", "name": "Г", "score": {"total": "0", "extra": "2"}},
    }
    games = parse_day({"result": [{"id": "SOCCER", "championships": [
        {"name": "Чемпионат Польши 2026-27. Тур 4", "events": [event]}
    ]}]})
    assert games[0].home.score == "1 (3)"
    assert games[0].away.score == "0 (2)"


def test_pre_games_carry_no_scores():
    event = {
        "id": "x2",
        "startTime": "2026-12-16T23:00:00+03:00",
        "eventState": "FUTURE",
        "homeParticipant": {"id": "h", "name": "Х", "score": {"total": "", "extra": ""}},
        "guestParticipant": {"id": "g", "name": "Г", "score": {"total": "", "extra": ""}},
    }
    games = parse_day({"result": [{"id": "HOCKEY", "championships": [
        {"name": "ВХЛ. 2026-27. Декабрь", "events": [event]}
    ]}]})
    assert games[0].state == "pre"
    assert games[0].home.score is None and games[0].away.score is None


# ------------------------------------------------------------------ source plumbing


async def test_fetch_day_flow_filters_to_requested_leagues():
    src = _source(httpx.MockTransport(_handler))
    result = await src.fetch(["hockey/matchtv.vhl", "basketball/matchtv.vtb"], DAY)
    assert result.warnings == []
    assert {g.league_id for g in result.games} == {"hockey/matchtv.vhl", "basketball/matchtv.vtb"}
    assert len(result.games) == 6  # 3 VHL + 3 VTB in the fixture


async def test_fetch_sends_day_as_yyyymmdd():
    asked: list[str] = []

    def handler(request):
        asked.append(request.url.params.get("date", ""))
        return _handler(request)

    src = _source(httpx.MockTransport(handler))
    await src.fetch(["hockey/matchtv.vhl"], DAY)
    assert asked == ["20261216"]


async def test_fetch_unsupported_leagues_never_touches_network():
    def never(request):
        raise AssertionError("must not call the network")

    src = _source(httpx.MockTransport(never))
    result = await src.fetch(["hockey/khl", "cricket/intl"], DAY)
    assert result.games == [] and result.warnings == []


async def test_fetch_403_raises_source_blocked():
    def blocked(request):
        return httpx.Response(403)

    src = _source(httpx.MockTransport(blocked))
    with pytest.raises(SourceBlockedError) as exc_info:
        await src.fetch(["hockey/matchtv.vhl"], DAY)
    assert exc_info.value.status_code == 403


async def test_fetch_html_wall_degrades_to_warning():
    def wall(request):
        return httpx.Response(200, text="<html>Sign in</html>",
                              headers={"content-type": "text/html"})

    src = _source(httpx.MockTransport(wall))
    result = await src.fetch(["hockey/matchtv.vhl"], DAY)
    assert result.games == []
    assert result.warnings, "HTML where JSON was asked must be reported, not raised"


async def test_fetch_standings_is_none_without_network():
    def never(request):
        raise AssertionError("must not call the network")

    src = _source(httpx.MockTransport(never))
    assert await src.fetch_standings("hockey/matchtv.vhl") is None


def test_supports_only_matchtv_leagues():
    src = MatchtvSource()
    assert src.supports("hockey/matchtv.vhl")
    assert src.supports("soccer/matchtv.pol.1")
    assert src.supports("basketball/matchtv.vtb")
    assert not src.supports("hockey/khl")
    assert not src.supports("soccer/rus.1")
    assert not src.supports("cricket/intl")


# ------------------------------------------------------------------ collector integration


async def test_collect_writes_matchtv_games(tmp_path, monkeypatch):
    from app import config, db
    from app.services import collector

    monkeypatch.setenv("SPORTS_DATABASE_URL", "sqlite:///" + str(tmp_path / "mtv.db"))
    config.get_settings.cache_clear()
    db._engine = None
    db._SessionLocal = None

    session = get_session()
    models.Base.metadata.create_all(bind=db.get_engine())
    session.close()

    src = _source(httpx.MockTransport(_handler))
    monkeypatch.setattr(collector, "get_sources", lambda: [src])

    summary = await collector.collect(day=DAY, standings=True)
    assert summary["games_written"] == 12
    assert summary["standings_written"] == 0  # matchtv has no standings in this stage
    assert summary["warnings"] == []

    session = get_session()
    games = session.query(models.Game).count()
    assert games == 12
    state = session.get(models.SourceState, "matchtv")
    assert state.last_error is None and state.last_ok_ms > 0
    session.close()