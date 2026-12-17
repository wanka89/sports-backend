"""championat.com source tests — offline, from saved fixtures."""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.core import models
from app.core.sources.base import RateLimiter, SourceBlockedError
from app.core.sources.championat import (
    ChampionatSource,
    _state,
    parse_day,
    parse_standings_html,
)
from app.db import get_session

FIXTURES = Path(__file__).parent / "fixtures" / "championat"

DAY = "2026-12-16"  # date the fixtures were captured for

# leagues the day fixture actually covers (soccer season was off that day)
# — Ekstraklasa (stage 16v) is in the fixture: championat names it
# «Польша — Экстракласса» in the day feed too.
SERVED = {
    "hockey/khl", "hockey/nhl", "hockey/matchtv.vhl", "hockey/matchtv.mhl",
    "basketball/nba", "basketball/matchtv.vtb", "soccer/matchtv.pol.1",
}


def _fixture_json(name: str):
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _fixture_text(name: str) -> str:
    return (FIXTURES / f"{name}.html").read_text(encoding="utf-8")


def _source(transport: httpx.MockTransport) -> ChampionatSource:
    championat_limiter = RateLimiter(0)  # politeness gap must not slow tests
    import app.core.sources.championat as champ_mod
    champ_mod._limiter = championat_limiter
    champ_mod._id_cache.clear()
    return ChampionatSource(transport=transport)


def _handler(request: httpx.Request) -> httpx.Response:
    """Route fixture payloads by URL; unknown paths 404 like the real site."""
    path = request.url.path
    if "/stat/data/" in path:
        return httpx.Response(200, json=_fixture_json("day_2026_12_16"),
                              headers={"content-type": "application/json"})
    if "/stat/tournament/search/" in path:
        return httpx.Response(200, json=_fixture_json("search_catalog"),
                              headers={"content-type": "application/json"})
    if path.endswith("/hockey/_superleague/tournament/7092/table/"):
        return httpx.Response(200, text=_fixture_text("khl_table"),
                              headers={"content-type": "text/html"})
    return httpx.Response(404)


# ------------------------------------------------------------------ pure parsers


def test_parse_day_maps_served_leagues():
    games = parse_day(_fixture_json("day_2026_12_16"))
    assert games, "fixture has games on this day"
    assert {g.league_id for g in games} == SERVED  # cups/women/etc. are skipped
    for g in games:
        assert g.source == "championat"
        assert g.id.startswith("championat:")
        assert g.state in {"pre", "live", "post"}
        assert g.home is not None and g.away is not None
        assert g.home.provider_id and g.away.provider_id


def test_parse_day_live_game_carries_clock_and_score():
    games = parse_day(_fixture_json("day_2026_12_16"))
    live = [g for g in games if g.state == "live"]
    assert live, "fixture captured mid-evening: some games are live"
    for g in live:
        assert g.status_text  # live clock ("Перерыв", "3-я четверть, 5'"...)
        assert g.home.score is not None and g.away.score is not None


def test_parse_day_finished_games_have_scores_and_winners():
    games = parse_day(_fixture_json("day_2026_12_16"))
    post = [g for g in games if g.state == "post"]
    assert post
    for g in post:
        assert g.home.score is not None and g.away.score is not None
        assert g.status_text is None  # finished rows don't show a clock
    winners = [g for g in post if g.home.winner or g.away.winner]
    assert winners == post  # hockey/basketball: every finished game has a winner


def test_state_mapping():
    assert _state({"is_played": True}, {}) == "post"
    assert _state({"is_passed": True}, {}) == "post"
    assert _state({"live": True}, {}) == "live"
    assert _state({}, {"label": "1t"}) == "live"
    assert _state({}, {"label": "dns"}) == "pre"
    assert _state({}, {}) == "pre"


def test_standings_khl_with_conferences_and_divisions():
    table = parse_standings_html(_fixture_text("khl_table"), "hockey/khl")
    assert table is not None
    assert table.season == "2026/2027"
    assert len(table.rows) == 22  # 11 west + 11 east
    assert [r.position for r in table.rows] == list(range(1, 23))
    assert {r.conference for r in table.rows} == {"Западная Конференция", "Восточная Конференция"}
    assert all(r.division and r.division_rank for r in table.rows)
    assert all(r.drawn == 0 for r in table.rows)  # hockey rows never draw
    top = table.rows[0]
    assert top.name == "ЦСКА" and top.points == 53
    assert top.played == 34 and top.won == 25 and top.lost == 9  # В+ВО+ВБ / П+ПО+ПБ
    assert top.goals_for == 110 and top.goals_against == 63
    assert top.logo_url and "img.championat.com" in top.logo_url


def test_standings_rpl_soccer_rows():
    table = parse_standings_html(_fixture_text("rpl_table"), "soccer/rus.1")
    assert table is not None
    assert table.season == "2026/2027"
    assert len(table.rows) == 16
    assert all(r.conference is None and r.division is None for r in table.rows)
    top = table.rows[0]
    assert top.name == "Динамо М"
    assert (top.played, top.won, top.drawn, top.lost, top.points) == (17, 11, 3, 3, 36)


def test_standings_vtb_basketball_rows():
    table = parse_standings_html(_fixture_text("vtb_table"), "basketball/matchtv.vtb")
    assert table is not None
    assert table.season == "2026/2027"
    assert len(table.rows) == 11
    assert all(r.drawn == 0 for r in table.rows)  # basketball has no draws
    top = table.rows[0]
    assert top.name == "ЦСКА"
    assert (top.played, top.won, top.lost, top.points) == (12, 12, 0, 24)
    assert top.goals_for == 1119  # basketball "goals" are points scored


# ------------------------------------------------------------------ source plumbing


async def test_fetch_day_flow_filters_to_requested_leagues():
    src = _source(httpx.MockTransport(_handler))
    result = await src.fetch(["hockey/khl", "hockey/nhl"], DAY)
    assert result.warnings == []
    assert {g.league_id for g in result.games} <= {"hockey/khl", "hockey/nhl"}
    assert result.games, "KHL+NHL games exist in the day fixture"


async def test_fetch_unsupported_leagues_never_touches_network():
    def never(request):
        raise AssertionError("must not call the network")

    src = _source(httpx.MockTransport(never))
    result = await src.fetch(["cricket/intl"], DAY)
    assert result.games == [] and result.warnings == []


async def test_fetch_403_raises_source_blocked():
    def blocked(request):
        return httpx.Response(403)

    src = _source(httpx.MockTransport(blocked))
    with pytest.raises(SourceBlockedError) as exc_info:
        await src.fetch(["hockey/khl"], DAY)
    assert exc_info.value.status_code == 403


async def test_fetch_sso_wall_degrades_to_warning():
    def wall(request):
        return httpx.Response(200, text="<html>Sign in</html>",
                              headers={"content-type": "text/html"})

    src = _source(httpx.MockTransport(wall))
    result = await src.fetch(["hockey/khl"], DAY)
    assert result.games == []
    assert result.warnings, "HTML where JSON was asked must be reported, not raised"


async def test_fetch_standings_resolves_id_and_parses_table():
    served: list[str] = []

    def handler(request):
        served.append(request.url.path)
        return _handler(request)

    src = _source(httpx.MockTransport(handler))
    table = await src.fetch_standings("hockey/khl")
    assert table is not None
    assert len(table.rows) == 22
    # id resolved from the catalog at runtime, then the table fetched
    assert "/stat/tournament/search/" in served[0]
    assert served[1].endswith("/hockey/_superleague/tournament/7092/table/")


async def test_fetch_standings_caches_tournament_id():
    searches = 0

    def handler(request):
        nonlocal searches
        if "/stat/tournament/search/" in request.url.path:
            searches += 1
        return _handler(request)

    src = _source(httpx.MockTransport(handler))
    first = await src.fetch_standings("hockey/khl")
    second = await src.fetch_standings("hockey/khl")
    assert first is not None and second is not None
    assert searches == 1, "the resolved id must be cached, not re-looked-up"


async def test_fetch_standings_unsupported_is_none():
    def never(request):
        raise AssertionError("must not call the network")

    src = _source(httpx.MockTransport(never))
    assert await src.fetch_standings("soccer/rus.1") is None


async def test_supports_matches_league_targets():
    src = ChampionatSource()
    assert src.supports("hockey/khl")
    assert src.supports("soccer/eng.1")
    assert src.supports("basketball/nba")
    assert not src.supports("cricket/intl")
    assert not src.supports("soccer/ger.2")


# ------------------------------------------------------------------ collector integration


async def test_collect_writes_championat_games_and_standings(tmp_path, monkeypatch):
    from app import config, db
    from app.services import collector

    monkeypatch.setenv("SPORTS_DATABASE_URL", "sqlite:///" + str(tmp_path / "champ.db"))
    config.get_settings.cache_clear()
    db._engine = None
    db._SessionLocal = None

    session = get_session()
    models.Base.metadata.create_all(bind=db.get_engine())
    session.close()

    src = _source(httpx.MockTransport(_handler))
    monkeypatch.setattr(collector, "get_sources", lambda: [src])

    summary = await collector.collect(day=DAY, standings=True)
    assert summary["games_written"] > 0
    assert summary["standings_written"] == 22  # the KHL table only
    assert summary["warnings"] == []

    session = get_session()
    khl = session.query(models.Standing).filter_by(league_id="hockey/khl").count()
    assert khl == 22
    state = session.get(models.SourceState, "championat")
    assert state.last_error is None and state.last_ok_ms > 0
    session.close()
