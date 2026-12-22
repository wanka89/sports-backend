"""ESPN source tests — offline, from saved site-API fixtures."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import httpx
import pytest

from app.core import models
from app.core.sources.base import RateLimiter, SourceBlockedError
from app.core.sources.espn import (
    LEAGUE_TARGETS,
    EspnSource,
    _season_key,
    _start_ms,
    _state,
    _status_text,
    parse_rankings,
    parse_scoreboard,
    parse_standings,
)
from app.db import get_session

FIXTURES = Path(__file__).parent / "fixtures" / "espn"
MMA_FIXTURES = Path(__file__).parent / "fixtures" / "espn_mma"  # stage 25: espnmma merged in

DAY = "2026-12-16"  # date the NHL scoreboard fixture was captured for
MMA_DAY = "2027-01-16"  # date the UFC fight-card fixture was captured for

# every league ESPN serves: the uncovered set plus the championat fallback
# set (stage 10) — kept in sync with the source, not restated here.
# Stage 25 merged espnmma back in: UFC fight cards are espn games again;
# only F1 races go elsewhere (Jolpica, stage 23).
SERVED = set(LEAGUE_TARGETS)
#: leagues the collector actually hands ESPN for games in this stage
GAME_SERVED = SERVED - {"racing/f1"}


def _fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _mma_fixture(name: str):
    return json.loads((MMA_FIXTURES / name).read_text(encoding="utf-8"))


def _ms(iso: str) -> int:
    return int(dt.datetime.fromisoformat(iso).timestamp() * 1000)  # py3.11+ "Z"


def _source(transport: httpx.MockTransport) -> EspnSource:
    espn_limiter = RateLimiter(0)  # politeness gap must not slow tests
    import app.core.sources.espn as espn_mod
    espn_mod._limiter = espn_limiter
    return EspnSource(transport=transport)


def _handler(request: httpx.Request) -> httpx.Response:
    """Route fixture payloads by URL; unknown paths 404 like the real site.

    The scoreboard fixture is reused for every league request, so its event
    ids are tagged with the league slug — real ESPN ids are unique per
    league, and the collector test must not collapse leagues onto one id.
    """
    path = request.url.path
    if "/scoreboard" in path and "/sports/mma/" in path:
        # stage 25: the mma scoreboard serves fight cards — the NHL fixture's
        # competitors are teams (no ``athlete`` entries), so this path needs
        # its own fixture to be anything but empty
        return httpx.Response(200, json=_mma_fixture("scoreboard_upcoming.json"),
                              headers={"content-type": "application/json"})
    if "/scoreboard" in path:
        payload = json.loads(json.dumps(_fixture("scoreboard_nhl.json")))
        tag = path.rstrip("/").split("/")[-2]  # league slug segment
        for event in payload["events"]:
            event["id"] = f"{tag}:{event['id']}"
        return httpx.Response(200, json=payload,
                              headers={"content-type": "application/json"})
    if "/standings" in path:
        fixture = ("standings_nhl.json" if "/sports/hockey/" in path
                   or "/sports/baseball/" in path
                   else "standings_eng1.json")
        return httpx.Response(200, json=_fixture(fixture),
                              headers={"content-type": "application/json"})
    if "/rankings" in path:  # stage 24: tennis has no league tables
        return httpx.Response(200, json=_fixture("tennis_rankings_atp.json"),
                              headers={"content-type": "application/json"})
    return httpx.Response(404)


# ------------------------------------------------------------------ pure parsers


def test_parse_scoreboard_maps_finished_games():
    games = parse_scoreboard(_fixture("scoreboard_eng1.json"), "soccer/sco.1")
    assert games  # the fixture day had 5 finished Premier-League games
    for g in games:
        assert g.source == "espn"
        assert g.id.startswith("espn:soccer:")
        assert g.state == "post"
        assert g.status_text is None  # finished rows show no clock
        assert g.home is not None and g.away is not None
        assert g.home.score is not None and g.away.score is not None
        assert g.home.logo_url and "a.espncdn.com" in g.home.logo_url
        assert g.title
    # a decisive game marks exactly one winner; a draw marks none
    decisive = [g for g in games if g.home.score != g.away.score]
    assert decisive, "fixture should contain at least one decisive game"
    for g in decisive:
        assert g.home.winner != g.away.winner
    assert not any(g.home.winner and g.away.winner for g in games)


def test_pre_games_carry_no_scores():
    games = parse_scoreboard(_fixture("scoreboard_nhl.json"), "baseball/mlb")
    assert games  # NHL day fixture: games scheduled for later that day
    assert all(g.state == "pre" for g in games)
    for g in games:
        assert g.home.score is None and g.away.score is None
        assert not g.home.winner and not g.away.winner


def test_state_mapping():
    assert _state("pre") == "pre"
    assert _state("in") == "live"
    assert _state("post") == "post"
    assert _state("SCHEDULED") == "pre"  # never claim live/post on a guess
    assert _state(None) == "pre"


def test_start_ms_parses_utc_zulu():
    ms, valid = _start_ms("2026-12-16T20:30:00Z")
    assert valid
    assert ms == int(dt.datetime(2026, 12, 16, 20, 30, tzinfo=dt.UTC).timestamp() * 1000)
    assert _start_ms(None) == (None, False)
    assert _start_ms("garbage") == (None, False)


def test_status_text_keeps_espn_form():
    # displayClock/period live on the event status; the state one level down.
    # Stored in ESPN's own form — localisation happens at API render time.
    live = {"displayClock": "12:34", "period": 1, "type": {"state": "in"}}
    assert _status_text(live) == "P1, 12:34"
    assert _status_text({"displayClock": "0:00", "type": {"state": "in"}}) is None
    assert _status_text({"type": {"state": "post", "shortDetail": "FT"}}) is None
    # no period number: the clock alone
    assert _status_text({"displayClock": "12:34"}) == "12:34"


def test_status_text_ru_renders_stored_form():
    from app.core.espn_localize import status_text_ru

    assert status_text_ru("P3, 12:34", "hockey") == "3-й период, 12:34"
    assert status_text_ru("P1, 12:34", "basketball") == "1-я четверть, 12:34"
    assert status_text_ru("P2, 12:34", "soccer") == "2-й тайм, 12:34"
    assert status_text_ru("12:34", "hockey") == "12:34"          # no period: unchanged
    assert status_text_ru("3-й период, 12:34", "hockey") == "3-й период, 12:34"  # already Russian
    assert status_text_ru(None, "hockey") is None
    assert status_text_ru("P?, 12:34", "hockey") == "P?, 12:34"  # garbage: pass through


def test_season_key_normalises_espn_forms():
    assert _season_key({"seasonYears": "2026-27"}) == "2026/2027"
    assert _season_key({"displayName": "2026-27 English Premier League"}) == "2026/2027"
    assert _season_key(None) is None
    assert _season_key({"year": 2027}) is None  # bare year is ambiguous — not used
    assert _season_key({"displayName": "2026"}) is None  # baseball single-year: skipped
    # stage 19: MLS-style payloads carry only a bare year + "2027 MLS"; expand
    # with the sport convention instead of dropping the whole table
    assert _season_key({"year": 2027, "displayName": "2027 MLS"}, "soccer") == "2027/2028"
    assert _season_key({"year": 2027}, "hockey") == "2026/2027"
    assert _season_key({"year": 2027}, "baseball") is None  # unknown convention: skip


def test_parse_standings_soccer_bare_year_season():
    """Stage 19 live-check: MLS season has no seasonYears ("2027 MLS")."""
    payload = {
        "season": {"year": 2027, "displayName": "2027 MLS"},
        "children": [
            {"name": "Eastern Conference", "standings": {"entries": [
                _entry("1", "Chicago Fire FC", gamesPlayed=18, points=28),
            ]}},
            {"name": "Western Conference", "standings": {"entries": [
                _entry("2", "Portland Timbers", gamesPlayed=18, points=27),
            ]}},
        ],
    }
    table = parse_standings(payload, "soccer/usa.1")
    assert table is not None
    assert table.season == "2027/2028"
    assert [r.conference for r in table.rows] == ["Eastern Conference", "Western Conference"]



def test_parse_standings_soccer():
    table = parse_standings(_fixture("standings_eng1.json"), "soccer/sco.1")
    assert table is not None
    assert table.season == "2026/2027"
    assert len(table.rows) == 20
    assert all(r.conference is None for r in table.rows)  # soccer has no splits
    assert table.rows[0].position == 1
    assert [r.position for r in table.rows] == list(range(1, 21))
    top = table.rows[0]
    assert top.played > 0 and top.won + top.drawn + top.lost == top.played
    assert top.goals_for is not None and top.goals_against is not None
    assert top.logo_url and "a.espncdn.com" in top.logo_url
    assert top.provider == "espn" and top.provider_id


def test_parse_standings_hockey_conferences():
    table = parse_standings(_fixture("standings_nhl.json"), "baseball/mlb")
    assert table is not None
    assert table.season == "2026/2027"
    conferences = {r.conference for r in table.rows}
    assert conferences == {"Eastern Conference", "Western Conference"}  # stored in ESPN's English
    assert len(table.rows) == 32  # 16 per conference at capture time
    for r in table.rows:
        assert r.goals_for is None  # hockey pointsFor is points, not goals
        assert r.won + r.lost <= r.played
        assert r.logo_url and "a.espncdn.com" in r.logo_url


def test_parse_standings_garbage_is_none():
    assert parse_standings({}, "soccer/sco.1") is None
    assert parse_standings({"season": {"seasonYears": "nope"}}, "soccer/sco.1") is None


# ------------------------------------------------------------------ stage 24: tennis rankings


def test_parse_rankings_tennis_singles():
    """Stage 24: ATP rankings payload -> one 'singles' table, calendar-year season."""
    table = parse_rankings(_fixture("tennis_rankings_atp.json"), "tennis/atp")
    assert table is not None
    assert table.league_id == "tennis/atp"
    assert table.season == "2026"  # from the ranking update date 2026-12-17
    assert len(table.rows) == 10
    assert all(r.table_key == "singles" for r in table.rows)
    assert [r.position for r in table.rows] == list(range(1, 11))
    top = table.rows[0]
    assert top.provider == "espn" and top.provider_id == "2375"
    assert top.name == "Alexander Zverev"
    assert top.position == 1 and top.previous_position == 1
    assert top.points == 10350  # 10350.0 in the payload, stored as int
    assert top.played == 0 and top.won == 0 and top.lost == 0  # ranking rows have no W/L
    assert all(r.provider_id and r.points >= 0 for r in table.rows)


def test_parse_rankings_movement_and_gaps():
    """previous_position drives the UI arrow; unparsable values stay None/0."""
    payload = {"rankings": [{"update": "2026-12-17T08:00Z", "ranks": [
        {"current": 1, "previous": 3, "points": "100.0",
         "athlete": {"id": "10", "displayName": "Up Player"}},
        {"current": 2, "previous": None, "points": "90",
         "athlete": {"id": "11", "displayName": "New Player"}},
        {"current": None, "previous": "x", "points": None,
         "athlete": {"id": "12", "displayName": "Sloppy Player"}},
        {"current": 4, "athlete": {}},  # no name -> skipped
    ]}]}
    table = parse_rankings(payload, "tennis/wta")
    assert table is not None
    assert len(table.rows) == 3
    up, new, sloppy = table.rows
    assert (up.position, up.previous_position, up.points) == (1, 3, 100)
    assert (new.position, new.previous_position) == (2, None)
    assert sloppy.position == 3  # falls back to payload order
    assert sloppy.previous_position is None and sloppy.points == 0


def test_parse_rankings_garbage_is_none():
    assert parse_rankings({}, "tennis/atp") is None
    assert parse_rankings({"rankings": [{"ranks": [], "update": "2026-12-17T08:00Z"}]},
                          "tennis/atp") is None
    # no update date -> no season key -> the whole table is dropped
    assert parse_rankings({"rankings": [{"ranks": [
        {"current": 1, "athlete": {"id": "1", "displayName": "X"}}]}]}, "tennis/atp") is None


# --------------------------------------------- stage 19: divisions and overall order


def _entry(team_id: str, name: str, **stats: int) -> dict:
    """Minimal standings entry: team identity plus named stats."""
    return {
        "team": {"id": team_id, "displayName": name},
        "stats": [{"name": k, "value": v} for k, v in stats.items()],
    }


def test_parse_standings_soccer_conferences():
    """Stage 19: conference-split soccer (MLS) must not lose children[1:]."""
    payload = {
        "season": {"seasonYears": "2026-27"},
        "children": [
            {"name": "Eastern Conference", "standings": {"entries": [
                _entry("1", "Inter Miami CF", gamesPlayed=10, wins=6, ties=2,
                       losses=2, pointsFor=20, pointsAgainst=12, points=20),
                _entry("2", "Columbus Crew", gamesPlayed=10, wins=4, ties=3,
                       losses=3, pointsFor=14, pointsAgainst=13, points=15),
            ]}},
            {"name": "Western Conference", "standings": {"entries": [
                _entry("3", "LA Galaxy", gamesPlayed=10, wins=3, ties=3,
                       losses=4, pointsFor=11, pointsAgainst=15, points=12),
            ]}},
        ],
    }
    table = parse_standings(payload, "soccer/usa.1")
    assert table is not None
    assert len(table.rows) == 3
    # every row carries its conference (ESPN English, localised at render)
    assert {r.conference for r in table.rows} == {"Eastern Conference", "Western Conference"}
    assert all(r.conference for r in table.rows)
    # league-wide position in payload order — no per-conference restart
    assert [r.position for r in table.rows] == [1, 2, 3]
    assert all(r.division is None and r.division_rank is None for r in table.rows)
    top = table.rows[0]
    assert top.won == 6 and top.drawn == 2 and top.lost == 2
    assert top.goals_for == 20 and top.goals_against == 12


def test_parse_standings_divisions_from_grand_children():
    """Stage 19: division grandChildren fill division + division_rank."""
    payload = {
        "season": {"seasonYears": "2026-27"},
        "children": [
            {"name": "Eastern Conference", "grandChildren": [
                {"name": "Atlantic Division", "standings": {"entries": [
                    _entry("1", "Boston Bruins", gamesPlayed=10, wins=7, losses=3, points=17),
                    _entry("2", "Buffalo Sabres", gamesPlayed=10, wins=4, losses=6, points=9),
                ]}},
                {"name": "Metropolitan Division", "standings": {"entries": [
                    _entry("3", "Washington Capitals", gamesPlayed=10, wins=6, losses=4, points=13),
                    _entry("4", "New York Rangers", gamesPlayed=10, wins=5, losses=5, points=11),
                    _entry("5", "New Jersey Devils", gamesPlayed=10, wins=3, losses=7, points=7),
                ]}},
            ]},
            {"name": "Western Conference", "grandChildren": [
                {"name": "Central Division", "standings": {"entries": [
                    _entry("6", "Colorado Avalanche", gamesPlayed=10, wins=8, losses=2, points=19),
                ]}},
            ]},
        ],
    }
    table = parse_standings(payload, "hockey/nhl")
    assert table is not None
    rows = table.rows
    assert len(rows) == 6
    # league-wide ranking across conferences and divisions, payload order
    assert [r.position for r in rows] == list(range(1, 7))
    # division name from the grandChild, rank restarting inside each one
    by_division: dict[str, list] = {}
    for r in rows:
        by_division.setdefault(r.division, []).append(r)
    assert set(by_division) == {"Atlantic Division", "Metropolitan Division",
                                "Central Division"}
    for division_rows in by_division.values():
        assert [r.division_rank for r in division_rows] == \
            list(range(1, len(division_rows) + 1))
    # the conference still comes from the child name
    conference_of = {r.division: r.conference for r in rows}
    assert conference_of["Atlantic Division"] == "Eastern Conference"
    assert conference_of["Central Division"] == "Western Conference"
    assert rows[0].name == "Boston Bruins" and rows[0].division_rank == 1


def test_parse_standings_soccer_single_child_stays_flat():
    """Stage 19 regression: a lone season-group child is not a conference."""
    payload = {
        "season": {"seasonYears": "2026-27"},
        "children": [
            {"name": "2026-27 English Premier League", "standings": {"entries": [
                _entry("57", "Arsenal FC", gamesPlayed=10, wins=7, ties=2, losses=1,
                       pointsFor=21, pointsAgainst=8, points=23),
                _entry("58", "Liverpool FC", gamesPlayed=10, wins=6, ties=3, losses=1,
                       pointsFor=19, pointsAgainst=9, points=21),
                _entry("59", "Manchester City", gamesPlayed=10, wins=5, ties=3, losses=2,
                       pointsFor=17, pointsAgainst=10, points=18),
            ]}},
        ],
    }
    table = parse_standings(payload, "soccer/eng.1")
    assert table is not None
    assert [r.position for r in table.rows] == [1, 2, 3]
    assert all(r.conference is None for r in table.rows)
    assert all(r.division is None and r.division_rank is None for r in table.rows)


def test_parse_standings_hockey_position_continuous_across_conferences():
    """Stage 19: KHL/NHL fallback tables must not repeat position=1 per child."""
    payload = {
        "season": {"seasonYears": "2026-27"},
        "children": [
            {"name": "Eastern Conference", "standings": {"entries": [
                _entry("1", "Boston Bruins", gamesPlayed=10, wins=7, losses=3, points=17),
                _entry("2", "Buffalo Sabres", gamesPlayed=10, wins=5, losses=5, points=15),
            ]}},
            {"name": "Western Conference", "standings": {"entries": [
                _entry("3", "Colorado Avalanche", gamesPlayed=10, wins=6, losses=4, points=16),
                _entry("4", "San Jose Sharks", gamesPlayed=10, wins=2, losses=8, points=12),
            ]}},
        ],
    }
    table = parse_standings(payload, "hockey/nhl")
    assert table is not None
    assert [r.position for r in table.rows] == [1, 2, 3, 4]
    assert len({r.position for r in table.rows}) == 4  # unique overall order
    assert {r.conference for r in table.rows} == {"Eastern Conference", "Western Conference"}
    assert all(r.division is None and r.division_rank is None for r in table.rows)


def test_espn_names_stay_english_with_russian_translation():
    """Stage-16: English is canonical, the Russian translation rides in name_ru."""
    games = parse_scoreboard(_fixture("scoreboard_nhl.json"), "hockey/nhl")
    assert games
    for g in games:
        assert g.title == f"{g.home.name} — {g.away.name}"  # home-first
        assert not any("\u0400" <= ch <= "\u04ff" for ch in g.home.name)
        assert g.home.name_ru and any("\u0400" <= ch <= "\u04ff" for ch in g.home.name_ru)
        assert g.away.name_ru and any("\u0400" <= ch <= "\u04ff" for ch in g.away.name_ru)
    # standings rows too — every NHL club is in the dictionary
    table = parse_standings(_fixture("standings_nhl.json"), "hockey/nhl")
    assert table
    for r in table.rows:
        assert not any("\u0400" <= ch <= "\u04ff" for ch in r.name)
        assert r.name_ru and any("\u0400" <= ch <= "\u04ff" for ch in r.name_ru)


def test_localisation_passes_unknown_names_through():
    from app.core.espn_localize import club_ru, conference_ru

    assert club_ru("Arsenal") == "Арсенал"
    assert club_ru("Paris Saint-Germain") == "ПСЖ"
    assert club_ru("Some Future Club FC") == "Some Future Club FC"  # no guess, no crash
    assert conference_ru("Western Conference") == "Западная конференция"
    assert conference_ru("Some Conference") == "Some Conference"
    assert conference_ru(None) is None


# --------------------------------------------- stage 25: mma fight cards (espnmma merged)


def test_parse_scoreboard_mma_upcoming_full_card():
    """The mma scoreboard is the whole day's fight card: every bout in
    ``competitions[]``, not one game per event (stage 25, merged from
    espnmma — 13 bouts here)."""
    payload = _mma_fixture("scoreboard_upcoming.json")
    games = parse_scoreboard(payload, "mma/ufc")
    assert len(games) == 13  # the whole card, not just the main bout
    # every bout keeps its own fight time (the card spans clock times)
    starts = {c["id"]: _ms(c["date"]) for c in payload["events"][0]["competitions"]}
    for g in games:
        assert g.id.startswith("espn:mma:600062421:")
        assert g.league_id == "mma/ufc" and g.source == "espn"
        assert g.state == "pre"
        assert g.start_ms == starts[g.id.split(":")[-1]]
        assert g.end_ms is None
        assert g.time_valid
        # scheduled bouts have no winner yet
        assert not g.home.winner and not g.away.winner
        # both sides are fighters with provider ids and short names
        for side in (g.home, g.away):
            assert side.provider == "espn"
            assert side.provider_id
            assert side.name
            assert side.short_name
        # title carries the event name and both fighters; status_text the weight class
        assert g.title.startswith("UFC Fight Night: Rodriguez vs. Garcia: ")
        assert " vs " in g.title
        assert g.status_text  # e.g. "W Strawweight"


def test_parse_scoreboard_mma_sides_placed_by_order():
    """``order`` 1 is the home side even when ESPN lists order 2 first."""
    payload = _mma_fixture("scoreboard_upcoming.json")
    games = {g.id.split(":")[-1]: g for g in parse_scoreboard(payload, "mma/ufc")}
    game = games["401936041"]
    by_id = {s.provider_id: s for s in (game.home, game.away)}
    assert by_id["4348673"] is game.home   # Sam Hughes, order 1
    assert by_id["3102702"] is game.away   # Karolina Kowalkiewicz, order 2
    assert game.away.name == "Karolina Kowalkiewicz"
    assert game.home.name == "Sam Hughes"


def test_parse_scoreboard_mma_finished_card_has_winners():
    """The finished card marks winners; fights carry no set/goal scores."""
    games = parse_scoreboard(_mma_fixture("scoreboard_finished.json"), "mma/ufc")
    assert len(games) == 14
    for g in games:
        assert g.id.startswith("espn:mma:600059339:")
        assert g.state == "post"
        assert g.home.score is None and g.away.score is None
        # exactly one winner per finished bout
        assert g.home.winner != g.away.winner
    # known bout: Luciano (order 2) beat Spasić (order 1)
    game = next(g for g in games if g.id.endswith(":401902577"))
    assert game.home.winner is False and game.home.name == "Marina Spasić"
    assert game.away.winner is True and game.away.name == "Stephanie Luciano"
    assert game.title == "UFC Fight Night: Medić vs. Rodriguez: " \
                         "Marina Spasić vs Stephanie Luciano"


def test_parse_scoreboard_mma_empty_day():
    assert parse_scoreboard(_mma_fixture("scoreboard_empty.json"), "mma/ufc") == []
    assert parse_scoreboard({}, "mma/ufc") == []


def test_parse_scoreboard_mma_skips_unusable_bouts():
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
    assert parse_scoreboard(payload, "mma/ufc") == []


def test_parse_scoreboard_mma_dedupes_repeated_competition():
    """The same competition listed twice under one event yields one game."""
    bout = {"id": "c1", "date": "2027-01-16T22:00Z", "competitors": [
        {"id": "1", "order": 1, "athlete": {"displayName": "A"}},
        {"id": "2", "order": 2, "athlete": {"displayName": "B"}},
    ]}
    payload = {"events": [{"id": "e1", "name": "X", "competitions": [bout, bout]}]}
    assert len(parse_scoreboard(payload, "mma/ufc")) == 1


def test_parse_scoreboard_racing_race_has_no_sides():
    """Stage 16v: F1 events are race sessions — stored title-only."""
    payload = {"events": [{
        "id": "600057451",
        "name": "Etihad Airways Abu Dhabi Grand Prix",
        "date": "2026-12-04T09:30:00Z",
        "status": {"type": {"state": "post"}},
        "competitions": [{"competitors": [{"order": i} for i in range(1, 23)]}],
    }]}
    games = parse_scoreboard(payload, "racing/f1")
    assert len(games) == 1
    g = games[0]
    assert g.id == "espn:racing:600057451"
    assert g.title == "Etihad Airways Abu Dhabi Grand Prix"
    assert g.home is None and g.away is None
    assert g.state == "post"


def test_parse_scoreboard_event_without_competitors_is_skipped():
    """Tennis tournaments arrive as bare events until matches exist."""
    payload = {"events": [{
        "id": "865-2026",
        "date": "2026-12-09T05:00:00Z",
        "status": {"type": {"state": "post"}},
        "competitions": [{"competitors": []}],
    }]}
    assert parse_scoreboard(payload, "tennis/atp") == []


# ------------------------------------------------------------------ source plumbing


def _fixture_event_count():
    return len(parse_scoreboard(_fixture("scoreboard_nhl.json"), "soccer/sco.1"))


async def test_fetch_day_flow_filters_to_requested_leagues():
    src = _source(httpx.MockTransport(_handler))
    result = await src.fetch(["soccer/sco.1", "soccer/eng.2", "soccer/rus.1"], DAY)
    assert result.warnings == []
    assert {g.league_id for g in result.games} == {"soccer/sco.1", "soccer/eng.2"}
    # every served league gets the fixture's events
    assert len(result.games) == 2 * _fixture_event_count()


async def test_fetch_sends_day_as_yyyymmdd():
    asked: list[str] = []

    def handler(request):
        asked.append(request.url.params.get("dates", ""))
        return _handler(request)

    src = _source(httpx.MockTransport(handler))
    await src.fetch(["soccer/sco.1"], DAY)
    assert asked == ["20261216"]


async def test_fetch_one_league_failure_stays_a_warning():
    def handler(request):
        if "/tur.1/" in request.url.path:
            return httpx.Response(500)
        return _handler(request)

    src = _source(httpx.MockTransport(handler))
    result = await src.fetch(["soccer/sco.1", "soccer/tur.1"], DAY)
    assert result.games  # sco.1 still delivered
    assert result.warnings, "the broken league must be reported, not fatal"


async def test_fetch_403_raises_source_blocked():
    def blocked(request):
        return httpx.Response(403)

    src = _source(httpx.MockTransport(blocked))
    with pytest.raises(SourceBlockedError) as exc_info:
        await src.fetch(["soccer/sco.1"], DAY)
    assert exc_info.value.status_code == 403


async def test_fetch_unsupported_leagues_never_touches_network():
    def never(request):
        raise AssertionError("must not call the network")

    src = _source(httpx.MockTransport(never))
    result = await src.fetch(["soccer/rus.1", "hockey/khl", "cricket/intl"], DAY)
    assert result.games == [] and result.warnings == []


async def test_fetch_standings_is_none_for_unsupported():
    def never(request):
        raise AssertionError("must not call the network")

    src = _source(httpx.MockTransport(never))
    assert await src.fetch_standings("soccer/rus.1") is None


async def test_fetch_standings_mma_is_none():
    """Stage 25: UFC has no standings table — the guard must not hit the network."""
    def never(request):
        raise AssertionError("must not call the network")

    src = _source(httpx.MockTransport(never))
    assert await src.fetch_standings("mma/ufc") is None


async def test_fetch_mma_uses_the_ufc_scoreboard():
    """Stage 25: one request per day serves the whole fight card."""
    seen: list[str] = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json=_mma_fixture("scoreboard_upcoming.json"),
                              headers={"content-type": "application/json"})

    src = _source(httpx.MockTransport(handler))
    result = await src.fetch(["mma/ufc"], MMA_DAY)
    assert len(seen) == 1
    assert "/apis/site/v2/sports/mma/ufc/scoreboard" in seen[0]
    assert "dates=20270116" in seen[0]
    assert len(result.games) == 13
    assert result.warnings == []


async def test_fetch_bad_day_warns_without_requesting():
    seen: list[str] = []

    def handler(request):
        seen.append(str(request.url))
        return _handler(request)

    src = _source(httpx.MockTransport(handler))
    result = await src.fetch(["mma/ufc", "soccer/sco.1"], "16-01-2027")
    assert seen == []
    assert len(result.warnings) == 1
    assert "bad day" in result.warnings[0]


async def test_fetch_standings_tennis_uses_rankings_endpoint():
    """Stage 24: tennis standings come from the rankings endpoint, not /standings."""
    seen: list[str] = []

    def handler(request):
        seen.append(request.url.path)
        return _handler(request)

    src = _source(httpx.MockTransport(handler))
    table = await src.fetch_standings("tennis/atp")
    assert table is not None
    assert seen and seen[0].endswith("/sports/tennis/atp/rankings")
    assert table.season == "2026"
    assert all(r.table_key == "singles" for r in table.rows)


async def test_fetch_standings_tennis_404_stays_none():
    def gone(request):
        return httpx.Response(404)

    src = _source(httpx.MockTransport(gone))
    assert await src.fetch_standings("tennis/wta") is None


def test_supports_covers_fallback_set_too():
    src = EspnSource()
    # uncovered set — ESPN owns these every pass
    assert src.supports("soccer/sco.1")
    assert src.supports("baseball/mlb")
    # championat's set — ESPN serves it as fallback (stage 10)
    assert src.supports("soccer/eng.1")
    assert src.supports("soccer/uefa.champions")
    assert src.supports("soccer/usa.1")
    assert src.supports("hockey/nhl")
    assert src.supports("basketball/nba")
    # stage 25: UFC fight cards are espn games again — but only UFC
    assert src.supports("mma/ufc")
    assert not src.supports("mma/bellator")
    # still out of scope: Russian leagues nobody-but-championat/matchtv names
    assert not src.supports("soccer/rus.1")
    assert not src.supports("hockey/khl")
    assert not src.supports("hockey/matchtv.vhl")
    assert not src.supports("cricket/intl")


# ------------------------------------------------------------------ collector integration


async def test_collect_writes_espn_games_and_standings(tmp_path, monkeypatch):
    from app import config, db
    from app.services import collector

    monkeypatch.setenv("SPORTS_DATABASE_URL", "sqlite:///" + str(tmp_path / "espn.db"))
    config.get_settings.cache_clear()
    db._engine = None
    db._SessionLocal = None

    session = get_session()
    models.Base.metadata.create_all(bind=db.get_engine())
    session.close()

    src = _source(httpx.MockTransport(_handler))
    monkeypatch.setattr(collector, "get_sources", lambda: [src])

    summary = await collector.collect(day=DAY, standings=True)
    n_games = _fixture_event_count()
    soccer_rows = len(parse_standings(_fixture("standings_eng1.json"), "soccer/x").rows)
    hockey_rows = len(parse_standings(_fixture("standings_nhl.json"), "hockey/x").rows)
    # stage 24: tennis tables come from the rankings endpoint (fixture cut to
    # 10 players), not from the league-standings payload
    tennis = {"tennis/atp", "tennis/wta"}
    ranking_rows = len(parse_rankings(_fixture("tennis_rankings_atp.json"), "tennis/atp").rows)
    # the mock handler serves hockey/baseball paths the NHL table and every
    # other sport the soccer one — mirror that split in the expectation
    hockeyish = [lid for lid in SERVED if lid.split("/")[0] in ("hockey", "baseball")]
    # stage 23: F1 standings moved to Jolpica, so this espn-only pool no
    # longer serves racing/f1 even though espn still supports it. Stage 25:
    # UFC fights are espn games again, but the league has no standings table.
    espn_owned = SERVED - {"racing/f1"}
    mma_games = len(parse_scoreboard(_mma_fixture("scoreboard_upcoming.json"), "mma/ufc"))
    assert summary["games_written"] == (
        (len(GAME_SERVED) - 1) * n_games + mma_games  # fixture day per league + UFC card
    )
    assert summary["standings_written"] == (
        (len(espn_owned - tennis - {"mma/ufc"}) - len(hockeyish)) * soccer_rows
        + len(hockeyish) * hockey_rows
        + len(tennis) * ranking_rows
    )
    assert summary["warnings"] == []

    session = get_session()
    games = session.query(models.Game).count()
    assert games == (len(GAME_SERVED) - 1) * n_games + mma_games
    state = session.get(models.SourceState, "espn")
    assert state.last_error is None and state.last_ok_ms > 0
    session.close()