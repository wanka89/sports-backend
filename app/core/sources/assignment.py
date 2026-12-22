"""Per-league provider assignment (stage 9).

Before this stage every enabled provider fetched every league it knew about,
so the same match landed in the DB two or three times (championat + sports.ru
on KHL/NHL, all three on VHL/MHL) and standings tables flip-flopped between
providers on every scheduled pass. Now each league gets an *ordered chain* of
providers for games and — separately — for standings; the collector hands each
provider only the leagues it owns, so every league's games come from exactly
one source.

The first chain entry that is enabled, not currently blocked, and whose
``supports()`` accepts the league wins. A blocked or disabled provider's
leagues therefore fall through to the next one automatically — no config,
no manual intervention.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping

from app.core.sources.base import Source

#: Chains are tried in order; the first available supporter takes the league.
#: championat leads because it covers games *and* standings for the whole
#: Russian/European set; sports.ru backs it up; matchtv is the fallback for
#: the Russian leagues it namespaced; espn (stage 10) serves the uncovered
#: leagues every pass *and* closes championat's set as a fallback whenever
#: championat is blocked or disabled.
GAMES_DEFAULT: tuple[str, ...] = ("championat", "sportsru", "matchtv", "espn")

#: Leagues where MatchTV's match centre is the richer feed (live hockey /
#: basketball for the leagues only it namespaces), so it leads there.
GAMES_OVERRIDES: dict[str, tuple[str, ...]] = {
    "hockey/matchtv.vhl": ("matchtv", "championat", "sportsru"),
    "hockey/matchtv.mhl": ("matchtv", "championat", "sportsru"),
    "basketball/matchtv.vtb": ("matchtv", "championat"),
    # championat gained Ekstraklasa standings (stage 16v), but MatchTV's
    # match centre stays the richer day feed for the league's games.
    "soccer/matchtv.pol.1": ("matchtv", "championat"),
    # stage 18a: premierleague.com's site API carries the whole FA Cup grid
    # (every round, scores, penalties) — ESPN stays as the fallback.
    "soccer/eng.fa": ("premierleague", "espn"),
    # volleyball: scorelive's day feed is the only clean source; championat /
    # sports.ru / MatchTV carry no volleyball at all, so there is no backup —
    # when scorelive is off or blocked the league simply goes unfetched.
    "volleyball/rus.1": ("scorelive",),
    # stage 25: espnmma merged back into espn — its day scoreboard is the
    # only clean UFC feed (full fight card with both fighters inline); espn
    # owns the league again with no backup, so when it is off or blocked the
    # league simply goes unfetched (stage 23 had it alone on espnmma).
    "mma/ufc": ("espn",),
    # stage 23: F1 gets its own open-data source — Jolpica (the Ergast
    # successor) serves the full season calendar with real UTC start times;
    # ESPN's racing stub (title only, no schedule granularity) is dropped.
    # Like volleyball there is no fallback: when Jolpica is off or blocked
    # the league simply goes unfetched for that pass.
    "racing/f1": ("jolpica",),
    # stage 25: championat_tennis merged into championat — the same day feed
    # carries the ATP/WTA schedule and results (the /tennis/ landing page
    # itself renders no match list); espn backs it up so tennis keeps
    # coverage while championat is off or blocked.
    "tennis/atp": ("championat", "espn"),
    "tennis/wta": ("championat", "espn"),
}

#: Standings: MatchTV serves no tables at all, so championat/sports.ru own
#: the Russian leagues' tables even when MatchTV owns their games. ESPN's
#: leagues fall through to it (championat/sports.ru do not support them).
STANDINGS_DEFAULT: tuple[str, ...] = ("championat", "sportsru", "espn")
#: ЖХЛ is the one Russian league championat/sports.ru have no table for —
#: scorehockey.ru's season page fills it while MatchTV keeps the games.
STANDINGS_OVERRIDES: dict[str, tuple[str, ...]] = {
    "hockey/matchtv.whl": ("scorehockey",),
    # stage 23: the F1 drivers' table comes from Jolpica's championship
    # endpoint; ESPN supports the league but has no usable F1 standings.
    "racing/f1": ("jolpica",),
    # stage 24: tennis has no league tables — the ATP/WTA official rankings
    # are the natural "table". ESPN's league-standings endpoint answers
    # tennis with an empty shell, but its rankings endpoint (site/v2) serves
    # 150 ranked players; championat's ranking pages are bot-walled, so ESPN
    # owns this chain alone.
    "tennis/atp": ("espn",),
    "tennis/wta": ("espn",),
}


def chain_for(league_id: str, *, standings: bool = False) -> tuple[str, ...]:
    """The provider chain for one league, games or standings."""
    if standings:
        return STANDINGS_OVERRIDES.get(league_id, STANDINGS_DEFAULT)
    return GAMES_OVERRIDES.get(league_id, GAMES_DEFAULT)


def _assign(sources: Mapping[str, Source], league_ids: Iterable[str],
            blocked: frozenset[str], *, standings: bool) -> dict[str, list[str]]:
    """provider -> league ids it owns in this pass."""
    out: dict[str, list[str]] = {}
    for lid in league_ids:
        for name in chain_for(lid, standings=standings):
            source = sources.get(name)
            if source is None or name in blocked:
                continue
            if source.supports(lid):
                out.setdefault(name, []).append(lid)
                break
    return {name: sorted(lids) for name, lids in out.items()}


def assign_games(sources: Mapping[str, Source], league_ids: Iterable[str],
                 blocked: frozenset[str] = frozenset()) -> dict[str, list[str]]:
    """Games owner per league, grouped by provider."""
    return _assign(sources, league_ids, blocked, standings=False)


def assign_standings(sources: Mapping[str, Source], league_ids: Iterable[str],
                     blocked: frozenset[str] = frozenset()) -> dict[str, list[str]]:
    """Standings owner per league, grouped by provider."""
    return _assign(sources, league_ids, blocked, standings=True)