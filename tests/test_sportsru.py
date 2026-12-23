"""sports.ru source tests — offline, from saved GraphQL fixtures."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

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
                  sportsru.Q_SOCCER_STANDINGS, sportsru.Q_HOCKEY_STANDINGS, sportsru.Q_TRANSFER):
        assert query.count("{") == query.count("}")


# ------------------------------------------------------------- transfers (stage 32)


def test_parse_transfers_global():
    records = sportsru.parse_transfers(_fixture("transfers_global"))
    assert len(records) == 50  # one per edge, all have id + date
    for r in records:
        assert r.source == "sportsru"
        assert r.id.startswith("sportsru:")
        assert r.league_id is None       # global feed carries no tournament
        assert r.date_ms > 0
    # a loan with both clubs and no fee
    loan = next(r for r in records if r.id == "sportsru:222613434")
    assert loan.type == "LOAN"
    assert loan.team_from_name == "Уотерфорд Юнайтед"
    assert loan.team_to_name == "Уэксфорд"
    assert loan.value_amount is None and loan.value_currency is None
    # a null teamFrom (free agent / back from loan) stays null, not ""
    free = next(r for r in records if r.id == "sportsru:214584359")
    assert free.type == "BACK_FROM_LOAN"
    assert free.team_from_id is None and free.team_from_name is None


def test_parse_transfers_league_stamps_and_value():
    records = sportsru.parse_transfers(_fixture("transfers_rfpl"), "soccer/rus.1")
    assert len(records) == 2
    for r in records:
        assert r.league_id == "soccer/rus.1"   # league-filtered fetch stamps the catalog id
    rubin = next(r for r in records if r.id == "sportsru:222250273")
    assert rubin.value_amount == 700000 and rubin.value_currency == "EUR"
    assert rubin.team_from_name == "Динамо Самарканд"
    assert rubin.team_to_name == "Рубин"
    assert rubin.age == 22
    # the second row has null teamFrom and null value — both must survive
    shalenko = next(r for r in records if r.id == "sportsru:219844298")
    assert shalenko.team_from_id is None and shalenko.team_from_name is None
    assert shalenko.value_amount is None and shalenko.value_currency is None


def test_parse_transfers_skips_broken_nodes():
    """A node without an id or with an unparsable date is dropped, not crashed on."""
    payload = {"data": {"statQueries": {"football": {"transfers": {"edges": [
        {"node": {"id": "1", "type": "TRANSFER", "date": "2026-12-22T00:00:00Z",
                  "player": {"id": "p", "name": "P"}}},
        {"node": {"id": "", "type": "TRANSFER", "date": "2026-12-22T00:00:00Z"}},   # no id
        {"node": {"id": "3", "type": "TRANSFER", "date": "не-дата"}},               # bad date
        {"node": {"id": "4", "type": "TRANSFER", "date": "2026-12-22T00:00:00Z"}},
    ]}}}}}
    records = sportsru.parse_transfers(payload)
    assert [r.id for r in records] == ["sportsru:1", "sportsru:4"]


def test_parse_transfers_empty_block():
    assert sportsru.parse_transfers({}) == []
    assert sportsru.parse_transfers({"data": {"statQueries": {"football": {}}}}) == []


async def test_fetch_transfers_paginates_and_filters(monkeypatch):
    """Global stream pulls up to two pages; each league gets one slug-filtered call."""
    calls: list[dict] = []

    async def fake_post(query, variables):
        calls.append(variables)
        if variables.get("filter") is not None:
            return _fixture("transfers_rfpl")
        # global feed: page 1 when ``after`` is None, page 2 with the cursor
        return _fixture("transfers_global" if variables.get("after") is None
                        else "transfers_global_p2")

    src = SportsRuSource()
    monkeypatch.setattr(src, "_post", fake_post)
    result = await src.fetch_transfers(["soccer/rus.1"])

    # 50 (page 1) + 50 (page 2) + 2 (rfpl) = 102
    assert len(result.transfers) == 102
    assert result.warnings == []
    # the league-filtered call carries the sports.ru slug
    filtered = [c for c in calls if c.get("filter")]
    assert filtered and filtered[0]["filter"]["tournamentId"] == "rfpl"
    # global rows keep league_id None; league rows are stamped
    assert all(r.league_id is None for r in result.transfers[:100])
    assert all(r.league_id == "soccer/rus.1" for r in result.transfers[100:])


async def test_fetch_transfers_block_reraises(monkeypatch):
    """A 403/429 on the global feed aborts the whole fetch (SourceBlockedError)."""
    from app.core.sources.base import SourceBlockedError

    async def blocked(query, variables):
        raise SourceBlockedError("403")

    src = SportsRuSource()
    monkeypatch.setattr(src, "_post", blocked)
    with pytest.raises(SourceBlockedError):
        await src.fetch_transfers(["soccer/rus.1"])