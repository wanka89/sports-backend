"""Stage-9 tests: per-league provider assignment (no double games, fallbacks)."""
from __future__ import annotations

from app.core.leagues import CATALOG
from app.core.sources import assignment
from app.core.sources.base import Source, SourceResult


class FakeSource(Source):
    """Provider stub claiming a fixed set of leagues."""

    def __init__(self, name: str, leagues: set[str]):
        self.name = name
        self._leagues = leagues

    def supports(self, league_id: str) -> bool:
        return league_id in self._leagues

    async def fetch(self, leagues, day):
        return SourceResult(provider=self.name)

    async def fetch_standings(self, league_id):
        return None


def _real_sources() -> dict[str, FakeSource]:
    """Fakes mirroring the real providers' coverage tables."""
    from app.core.sources import (
        championat,
        championat_tennis,
        espn,
        espn_mma,
        jolpica,
        matchtv,
        premierleague,
        scorehockey,
        scorelive,
        sportsru,
    )

    return {
        "sportsru": FakeSource("sportsru", set(sportsru.SLUG_TO_LEAGUE.values())),
        "championat": FakeSource("championat", set(championat.LEAGUE_TARGETS)),
        "matchtv": FakeSource("matchtv", set(matchtv.LEAGUE_KEYWORDS)),
        "espn": FakeSource("espn", set(espn.LEAGUE_TARGETS)),
        "espnmma": FakeSource("espnmma", set(espn_mma.LEAGUE_IDS)),
        "premierleague": FakeSource("premierleague", set(premierleague.LEAGUE_TARGETS)),
        "scorehockey": FakeSource("scorehockey", set(scorehockey.LEAGUE_TARGETS)),
        "scorelive": FakeSource("scorelive", set(scorelive.LEAGUE_TARGETS)),
        "jolpica": FakeSource("jolpica", {jolpica.LEAGUE_ID}),
        "championat_tennis": FakeSource("championat_tennis", set(championat_tennis.LEAGUES)),
    }


def _all_leagues(m: dict[str, list[str]]) -> list[str]:
    return [lid for lids in m.values() for lid in lids]


def test_every_supported_league_gets_exactly_one_games_owner():
    sources = _real_sources()
    games_map = assignment.assign_games(sources, CATALOG.ids())
    owners = _all_leagues(games_map)
    assert len(owners) == len(set(owners))  # nobody gets a league twice
    supported = {
        lid for s in sources.values() for lid in CATALOG.ids() if s.supports(lid)
    }
    assert set(owners) == supported  # nobody is left behind


def test_healthy_all_providers_assignment():
    sources = _real_sources()
    games = assignment.assign_games(sources, CATALOG.ids())
    standings = assignment.assign_standings(sources, CATALOG.ids())

    # championat leads games for the Russian/European set
    assert "hockey/khl" in games["championat"]
    assert "hockey/nhl" in games["championat"]
    assert "soccer/rus.1" in games["championat"]
    assert "basketball/nba" in games["championat"]  # ESPN backs it up when blocked
    assert "soccer/usa.1" in games["championat"]

    # matchtv owns the games of the leagues it namespaces
    assert "hockey/matchtv.vhl" in games["matchtv"]
    assert "hockey/matchtv.mhl" in games["matchtv"]
    assert "basketball/matchtv.vtb" in games["matchtv"]
    assert "hockey/matchtv.whl" in games["matchtv"]
    assert "soccer/matchtv.pol.1" in games["matchtv"]

    # espn owns the leagues nobody else covers
    assert "soccer/sco.1" in games["espn"]
    assert "baseball/mlb" in games["espn"]
    # stage 16v: the event-style set ESPN still serves alone (NFL) — stage 23
    # moved UFC to espnmma, F1 to Jolpica and tennis to championat_tennis
    assert "football/nfl" in games["espn"]

    # stage 23: espnmma owns the UFC fight cards; ESPN no longer does
    assert "mma/ufc" in games["espnmma"]
    assert "mma/ufc" not in games.get("espn", [])

    # stage 23: jolpica owns the F1 games and the drivers' table
    assert "racing/f1" in games["jolpica"]
    assert "racing/f1" not in games.get("espn", [])
    assert "racing/f1" in standings["jolpica"]

    # stage 23: championat_tennis owns the ATP/WTA games (espn no longer does)
    for lid in ("tennis/atp", "tennis/wta"):
        assert lid in games["championat_tennis"]
        assert lid not in games.get("espn", [])

    # stage 18a: premierleague owns the FA Cup games; ESPN backs it up
    assert "soccer/eng.fa" in games["premierleague"]
    assert "soccer/eng.fa" not in games.get("espn", [])

    # scorelive owns the volleyball day feed — nobody else carries volleyball
    assert "volleyball/rus.1" in games["scorelive"]
    assert "volleyball/rus.1" not in games.get("championat", [])
    assert "volleyball/rus.1" not in games.get("sportsru", [])

    # standings: MatchTV has no tables — championat owns the Russian leagues'
    assert "hockey/matchtv.vhl" in standings["championat"]
    assert "basketball/matchtv.vtb" in standings["championat"]
    assert "hockey/matchtv.vhl" not in standings.get("matchtv", [])
    assert "soccer/sco.1" in standings["espn"]
    # ЖХЛ standings: championat/sports.ru have no table — scorehockey fills it
    assert "hockey/matchtv.whl" in standings["scorehockey"]
    assert "hockey/matchtv.whl" not in standings.get("championat", [])
    # volleyball standings: no provider carries any, so nobody owns it
    assert "volleyball/rus.1" not in _all_leagues(standings)

    # and again: one owner per league per kind
    assert len(_all_leagues(games)) == len(set(_all_leagues(games)))
    assert len(_all_leagues(standings)) == len(set(_all_leagues(standings)))


def test_blocked_championat_falls_through_to_backups():
    sources = _real_sources()
    games = assignment.assign_games(sources, CATALOG.ids(), frozenset({"championat"}))
    # hockey + the football leagues sports.ru also knows go to sports.ru
    assert "hockey/khl" in games.get("sportsru", [])
    assert "hockey/nhl" in games.get("sportsru", [])
    assert "soccer/eng.1" in games.get("sportsru", [])
    assert "hockey/khl" not in games.get("championat", [])
    # the rest of championat's set (MLS, NBA, VHL family it does not back up)
    # lands on ESPN — the stage-10 fallback, no league left behind
    assert "soccer/usa.1" in games.get("espn", [])
    assert "basketball/nba" in games.get("espn", [])
    # and again: one owner per league
    assert len(_all_leagues(games)) == len(set(_all_leagues(games)))
    # standings follow the same chain: sportsru backs up hockey, ESPN the rest
    standings = assignment.assign_standings(sources, CATALOG.ids(), frozenset({"championat"}))
    assert "hockey/khl" in standings.get("sportsru", [])
    assert "soccer/usa.1" in standings.get("espn", [])
    assert "basketball/nba" in standings.get("espn", [])
    assert len(_all_leagues(standings)) == len(set(_all_leagues(standings)))


def test_disabled_matchtv_falls_back_to_championat():
    sources = _real_sources()
    sources.pop("matchtv")  # disabled via config
    games = assignment.assign_games(sources, CATALOG.ids())
    assert "hockey/matchtv.vhl" in games.get("championat", [])
    assert "hockey/matchtv.mhl" in games.get("championat", [])
    assert "basketball/matchtv.vtb" in games.get("championat", [])
    # Ekstraklasa: championat now backs it up (stage 16v added its tables)
    assert "soccer/matchtv.pol.1" in games.get("championat", [])
    # ЖХЛ is MatchTV-only -> no games owner at all
    assert "hockey/matchtv.whl" not in _all_leagues(games)
    # standings: Ekstraklasa tables come from championat too
    standings = assignment.assign_standings(sources, CATALOG.ids())
    assert "soccer/matchtv.pol.1" in standings.get("championat", [])


def test_disabled_scorelive_leaves_volleyball_unowned():
    """The volleyball chain is scorelive-only: no backup exists."""
    sources = _real_sources()
    sources.pop("scorelive")  # disabled via config
    games = assignment.assign_games(sources, CATALOG.ids())
    assert "volleyball/rus.1" not in _all_leagues(games)
    # everything else keeps its owner
    assert "hockey/khl" in games["championat"]

    # blocked works the same
    games = assignment.assign_games(_real_sources(), CATALOG.ids(),
                                    frozenset({"scorelive"}))
    assert "volleyball/rus.1" not in _all_leagues(games)


def test_blocked_scorehockey_leaves_whl_standings_unowned():
    """ЖХЛ standings ride scorehockey alone; games stay MatchTV's."""
    sources = _real_sources()
    sources.pop("scorehockey")
    standings = assignment.assign_standings(sources, CATALOG.ids())
    assert "hockey/matchtv.whl" not in _all_leagues(standings)
    # games are unaffected — MatchTV still owns the ЖХЛ calendar
    games = assignment.assign_games(sources, CATALOG.ids())
    assert "hockey/matchtv.whl" in games["matchtv"]


def test_stage23_f1_owned_by_jolpica():
    """Stage 23: racing/f1 belongs to Jolpica for games and standings alike."""
    sources = _real_sources()
    assert assignment.assign_games(sources, ["racing/f1"]) == {"jolpica": ["racing/f1"]}
    assert assignment.assign_standings(sources, ["racing/f1"]) == {"jolpica": ["racing/f1"]}
    # like volleyball there is no fallback: blocked or missing jolpica means
    # the league goes unfetched rather than falling back to ESPN's stub
    blocked = assignment.assign_games(sources, ["racing/f1"], blocked=frozenset({"jolpica"}))
    assert blocked == {}
    without = {k: v for k, v in sources.items() if k != "jolpica"}
    assert assignment.assign_games(without, ["racing/f1"]) == {}
    assert assignment.assign_standings(without, ["racing/f1"]) == {}


def test_disabled_premierleague_falls_back_to_espn():
    """Stage 18a: the FA Cup chain is ("premierleague", "espn") — when the
    site-API provider is off (or blocked), ESPN re-owns the games."""
    sources = _real_sources()
    sources.pop("premierleague")  # disabled via config
    games = assignment.assign_games(sources, CATALOG.ids())
    assert "soccer/eng.fa" in games.get("espn", [])
    assert len(_all_leagues(games)) == len(set(_all_leagues(games)))

    # blocked (403/429) works the same: the chain falls through to ESPN
    games = assignment.assign_games(_real_sources(), CATALOG.ids(),
                                    frozenset({"premierleague"}))
    assert "soccer/eng.fa" in games.get("espn", [])


def test_espnmma_owns_ufc_games():
    """Stage 23: mma/ufc is assigned to espnmma — sole owner, no fallback."""
    sources = _real_sources()
    assert assignment.assign_games(sources, ["mma/ufc"]) == {"espnmma": ["mma/ufc"]}
    # the real provider backs the fake: strict single-league support
    from app.core.sources.espn_mma import EspnMmaSource
    real = EspnMmaSource()
    assert real.supports("mma/ufc")
    assert not real.supports("hockey/nhl")
    assert not real.supports("")
    # like volleyball: no backup — with espnmma off or blocked UFC goes unfetched
    sources.pop("espnmma")
    assert assignment.assign_games(sources, ["mma/ufc"]) == {}
    assert assignment.assign_games(_real_sources(), ["mma/ufc"],
                                   frozenset({"espnmma"})) == {}


def test_no_sources_nothing_assigned():
    games = assignment.assign_games({}, CATALOG.ids())
    assert games == {}


def test_override_leads_actually_support_their_league():
    sources = _real_sources()
    for lid, chain in assignment.GAMES_OVERRIDES.items():
        assert lid in CATALOG.ids()
        assert chain[0] in sources
        assert sources[chain[0]].supports(lid)


def test_tennis_leagues_assigned_to_championat_tennis():
    """Stage 23: championat's tennis day feed owns the ATP/WTA games."""
    assert assignment.GAMES_OVERRIDES["tennis/atp"] == ("championat_tennis", "espn")
    assert assignment.GAMES_OVERRIDES["tennis/wta"] == ("championat_tennis", "espn")
    sources = _real_sources()
    games = assignment.assign_games(sources, CATALOG.ids())
    assert "tennis/atp" in games["championat_tennis"]
    assert "tennis/wta" in games["championat_tennis"]
    # ESPN is only the backup while championat_tennis is healthy
    assert "tennis/atp" not in games.get("espn", [])
    assert "tennis/wta" not in games.get("espn", [])
    # ...but it must keep serving tennis when championat_tennis is unavailable
    games = assignment.assign_games(sources, CATALOG.ids(),
                                    frozenset({"championat_tennis"}))
    assert "tennis/atp" in games.get("espn", [])
    assert "tennis/wta" in games.get("espn", [])


def test_tennis_standings_come_from_espn_rankings():
    """Stage 24: the ATP/WTA ranking tables are ESPN's standings chain alone."""
    assert assignment.STANDINGS_OVERRIDES["tennis/atp"] == ("espn",)
    assert assignment.STANDINGS_OVERRIDES["tennis/wta"] == ("espn",)
    sources = _real_sources()
    standings = assignment.assign_standings(sources, CATALOG.ids())
    for lid in ("tennis/atp", "tennis/wta"):
        assert lid in standings["espn"]
        # championat_tennis owns the games but serves no tables
        assert lid not in standings.get("championat_tennis", [])
    # no fallback exists: when ESPN is blocked the rankings simply go unfetched
    standings = assignment.assign_standings(sources, CATALOG.ids(), frozenset({"espn"}))
    for lid in ("tennis/atp", "tennis/wta"):
        assert lid not in _all_leagues(standings)