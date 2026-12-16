"""sports.ru source tests — offline, from saved GraphQL fixtures."""
from __future__ import annotations

import json
from pathlib import Path

from app.core.sources import sportsru
from app.core.sources.sportsru import (
    SportsRuSource,
    _state,
    _status_text,
    parse_hockey_bydate,
    parse_hockey_standings,
    parse_soccer_standings,
    parse_soccer_teaser,
)

FIXTURES = Path(__file__).parent / "fixtures" / "sportsru"


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


DAY = "2026-12-16"  # date the fixtures were captured for


def test_hockey_bydate_maps_leagues_and_states():
    payload = _fixture("bydate_hockey")
    games = parse_hockey_bydate(payload, DAY, {"khl": "hockey/khl", "nhl": "hockey/nhl"})
    assert games, "fixture has KHL+NHL games on this day"

    leagues = {g.league_id for g in games}
    assert leagues == {"hockey/khl", "hockey/nhl"}  # unmapped slugs are skipped

    states = {g.state for g in games}
    assert states == {"pre", "live", "post"}
    for g in games:
        assert g.source == "sportsru"
        assert g.id.startswith("sportsru:hockey:")
        assert g.home is not None and g.away is not None
        assert g.home.provider_id and g.away.provider_id


def test_hockey_finished_game_has_winner_and_scores():
    payload = _fixture("bydate_hockey")
    games = parse_hockey_bydate(
        payload, DAY,
        {"khl": "hockey/khl", "nhl": "hockey/nhl", "vhl": "hockey/matchtv.vhl", "mhl": "hockey/matchtv.mhl"},
    )
    finished = [g for g in games if g.state == "post"]
    assert finished, "fixture contains finished games"
    winners = [g for g in finished if g.home.winner or g.away.winner]
    assert winners, "finished games must carry a winner"
    for g in winners:
        assert g.home.score is not None and g.away.score is not None
        assert g.home.winner != g.away.winner


def test_pre_games_have_no_scores_but_logos():
    payload = _fixture("bydate_hockey")
    games = parse_hockey_bydate(payload, DAY, {"khl": "hockey/khl"})
    pre = [g for g in games if g.state == "pre"]
    assert pre
    for g in pre:
        assert g.home.score is None and g.away.score is None
    for g in games:
        assert g.home.logo_url and g.away.logo_url
        assert "pictures.cdn.sports.ru" in g.home.logo_url


def test_live_game_status_text():
    payload = _fixture("bydate_hockey")
    games = parse_hockey_bydate(payload, DAY, {"khl": "hockey/khl"})
    live = [g for g in games if g.state == "live"]
    assert live
    assert live[0].status_text in {"П1", "П2", "П3", "П4", "П5"}


def test_soccer_teaser_pre_games():
    payload = _fixture("soccer_teaser_rfpl")
    games = parse_soccer_teaser(payload, None, "soccer/rus.1")  # day=None -> whole season teaser
    assert games
    for g in games:
        assert g.league_id == "soccer/rus.1"
        assert g.id.startswith("sportsru:soccer:")
        assert g.state in {"pre", "live", "post"}
    # RFPL fixture captured mid-offseason: everything is scheduled
    assert all(g.state == "pre" for g in games)
    assert all(g.home.score is None and g.away.score is None for g in games)
    assert games[0].home.provider_id == "fc_kryliya_sovetov_samara"
    assert games[0].away.provider_id == "fc_lokomotiv_moscow"


def test_soccer_teaser_day_filter():
    payload = _fixture("soccer_teaser_rfpl")
    import datetime as dt

    g = parse_soccer_teaser(payload, None, "soccer/rus.1")[0]
    day = dt.datetime.fromtimestamp(g.start_ms / 1000, tz=dt.UTC).date().isoformat()
    same_day = parse_soccer_teaser(payload, day, "soccer/rus.1")
    assert same_day, "the game's own UTC day must match"
    other = parse_soccer_teaser(payload, "2000-01-01", "soccer/rus.1")
    assert not other


def test_soccer_standings_full_table():
    table = parse_soccer_standings(_fixture("soccer_standings_rfpl"), "soccer/rus.1")
    assert table is not None
    assert table.season == "2026/2027"
    assert len(table.rows) == 16
    top = table.rows[0]
    assert top.position == 1
    assert top.provider_id == "fc_dinamo_moscow"
    assert top.points == 36 and top.played == 17
    assert top.won == 11 and top.drawn == 3 and top.lost == 3
    positions = [r.position for r in table.rows]
    assert positions == sorted(positions)


def test_hockey_standings_merged_conferences():
    table = parse_hockey_standings(_fixture("hockey_standings_khl"), "hockey/khl")
    assert table is not None
    assert table.season == "2026/2027"
    assert len(table.rows) == 22  # 11 West + 11 East
    positions = [r.position for r in table.rows]
    assert positions == list(range(1, 23))
    # sorted by points descending
    points = [r.points for r in table.rows]
    assert points == sorted(points, reverse=True)
    conferences = {r.conference for r in table.rows}
    assert conferences == {"Запад", "Восток"}
    assert all(r.division for r in table.rows)
    assert all(r.drawn == 0 for r in table.rows)


def test_season_key_normalizes_league_prefixes():
    """sports.ru names seasons "2026/2027" for KHL but "NHL 2026/2027" elsewhere."""
    assert sportsru._season_key({"name": "2026/2027", "id": "khl_26-27"}) == "2026/2027"
    assert sportsru._season_key({"name": "NHL 2026/2027", "id": "nhl_26-27"}) == "2026/2027"
    assert sportsru._season_key({"id": "vhl_26-27"}) == "2026/2027"  # nameless fallback
    assert sportsru._season_key({"name": "Лига выживания"}) == "Лига выживания"
    assert sportsru._season_key({}) == ""


def test_status_mapping():
    assert _state("LIVE") == "live"
    assert _state("NOT_STARTED") == "pre"
    assert _state("not_started") == "pre"
    assert _state("CLOSED") == "post"
    assert _state("ENDED") == "post"
    assert _state("CANCELLED") == "post"
    assert _state("POSTPONED") == "pre"
    assert _state(None) == "pre"
    assert _status_text({"matchStatus": "LIVE", "currentMinute": "67"}, "soccer") == "67'"
    assert _status_text({"status": "LIVE", "period": "PERIOD_3"}, "hockey") == "П3"
    assert _status_text({"status": "CLOSED"}, "hockey") is None
    assert _status_text({"status": "CANCELLED"}, "soccer") == "отменён"


def test_source_skips_unsupported_leagues():
    src = SportsRuSource()
    assert src.supports("hockey/khl")
    assert src.supports("soccer/rus.1")
    assert not src.supports("cricket/intl")
    assert not src.supports("basketball/nba")


async def test_fetch_is_resilient_to_transport_errors(monkeypatch):
    async def boom(*args, **kwargs):
        raise RuntimeError("network down")

    src = SportsRuSource()
    monkeypatch.setattr(src, "_post", boom)
    result = await src.fetch(["hockey/khl", "soccer/rus.1", "cricket/intl"], DAY)
    assert result.games == []
    assert result.warnings, "failures must be reported, not raised"


async def test_fetch_filters_by_league_list(monkeypatch):
    """Hockey is one batched call; soccer gets one teaser call per league."""
    calls: list[str] = []

    async def fake_post(query, variables):
        calls.append(variables.get("tournamentId") or str(variables.get("filter")))
        return _fixture("bydate_hockey")

    src = SportsRuSource()
    monkeypatch.setattr(src, "_post", fake_post)
    result = await src.fetch(["hockey/khl", "soccer/rus.1"], DAY)
    assert sorted(calls) == sorted(["{'date': '2026-12-16', 'sports': ['TEASER_ICEHOCKEY']}", "rfpl"])
    # hockey games present; soccer teaser payload has no football node -> no soccer games
    assert any(g.league_id == "hockey/khl" for g in result.games)
    assert not any(g.league_id == "soccer/rus.1" for g in result.games)


async def test_fetch_unsupported_only(monkeypatch):
    src = SportsRuSource()

    async def never(*args, **kwargs):
        raise AssertionError("must not call the network")

    monkeypatch.setattr(src, "_post", never)
    result = await src.fetch(["cricket/intl", "mma/ufc"], DAY)
    assert result.games == []
    assert result.warnings == []


def test_queries_are_brace_balanced():
    for query in (sportsru.Q_HOCKEY_BYDATE, sportsru.Q_SOCCER_TEASER,
                  sportsru.Q_SOCCER_STANDINGS, sportsru.Q_HOCKEY_STANDINGS):
        assert query.count("{") == query.count("}")