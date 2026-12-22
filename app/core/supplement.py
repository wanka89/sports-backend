"""Cross-source score supplementation (stage 26).

An owner feed does not always carry live scores: MatchTV's match centre keeps
MHL/VHL games at ``LIVE`` with ``score: null`` for hours after the final
whistle, while championat's feed for the same day has both the in-progress
score and the finished result. Since every league's games come from exactly
one provider (stage 9), those gaps used to surface as "in play, no score"
cards even though another provider knew the score all along.

This module is the pure half of the fix. The collector detects the gaps,
fetches the first reachable *supplement* provider from the assignment chain
for the affected leagues, and merges its scores into the owner's records
**before** persisting — the row keeps the owner's id, league and artwork and
simply gains the score (and, when the supplement is further along the
lifecycle than a stale owner feed, the real end state).

Matching is by normalised team name within the same league: the Russian
feeds MatchTV and championat/sports.ru use spell the same club names
identically, and the conservative :func:`~app.core.names.normalize_name`
absorbs cosmetic differences. A wrong merge is worse than a missed one, so
anything that does not match exactly is left untouched.
"""
from __future__ import annotations

from collections.abc import Iterable

from app.core.names import normalize_name
from app.core.sources.base import GameRecord

#: lifecycle order — a game never travels backwards; when the supplement is
#: further along (post while the owner still says live) its state wins.
_STATE_RANK = {"pre": 0, "live": 1, "post": 2}


def needs_scores(game: GameRecord) -> bool:
    """True for a started team game missing at least one side's score."""
    if game.state == "pre" or game.home is None or game.away is None:
        return False
    return game.home.score is None or game.away.score is None


def _key(name: str) -> str:
    return normalize_name(name)


def _index(games: Iterable[GameRecord]) -> dict[tuple[str, str, str], tuple[GameRecord, bool]]:
    """(league, home key, away key) -> (game, sides swapped?), both orientations."""
    index: dict[tuple[str, str, str], tuple[GameRecord, bool]] = {}
    for g in games:
        if g.home is None or g.away is None:
            continue
        index.setdefault((g.league_id, _key(g.home.name), _key(g.away.name)), (g, False))
        index.setdefault((g.league_id, _key(g.away.name), _key(g.home.name)), (g, True))
    return index


def merge(owner_games: list[GameRecord], supplement_games: Iterable[GameRecord]) -> int:
    """Fill score gaps in ``owner_games`` from ``supplement_games``, in place.

    Returns the number of owner games touched. A supplement game only
    contributes when it carries *both* scores; then the owner gains the score
    and winner flags, the supplement's period/status text when its live game
    has none, and — when the supplement is further along the lifecycle (the
    match finished while the owner feed stayed stale) — the end state itself.
    """
    index = _index(supplement_games)
    touched = 0
    for g in owner_games:
        if not needs_scores(g) or g.home is None or g.away is None:
            continue
        hit = index.get((g.league_id, _key(g.home.name), _key(g.away.name)))
        if hit is None:
            continue
        m, swapped = hit
        if m.home is None or m.away is None or m.state == "pre":
            continue
        supp_home, supp_away = (m.away, m.home) if swapped else (m.home, m.away)
        if supp_home.score is None or supp_away.score is None:
            continue  # the supplement does not know the score either
        g.home.score, g.away.score = supp_home.score, supp_away.score
        if supp_home.winner:
            g.home.winner = True
        if supp_away.winner:
            g.away.winner = True
        if _STATE_RANK.get(m.state, 0) > _STATE_RANK.get(g.state, 0):
            # the match is further along than the owner feed claims (stale
            # "live"): adopt the real end state, scores are copied above
            g.state = m.state
            g.status_text = m.status_text if m.state == "live" else None
        elif g.state == "live" and m.state == "live" and g.status_text is None:
            g.status_text = m.status_text  # period clock the owner does not carry
        touched += 1
    return touched