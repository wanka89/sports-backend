"""Collector: turn a SourceResult into persisted rows.

Idempotent: re-running with the same data does not duplicate. Clubs are keyed
by (provider, provider_id); on top of that, stage 9 merges clubs whose
normalised names are equal within one sport, so the same club arriving from
two providers (e.g. championat, then sports.ru after a fallback block)
collapses to a single record with artwork instead of forking a second one.
Cross-language aliases (ESPN vs the Russian feeds) are a later concern handled
by an alias/metadata table.
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy.orm import Session

from app.core import models
from app.core.sources.base import SideRecord, SourceResult, StandingTable

#: characters that only decorate club names — «АО "Спартак"» vs АО Спартак
_QUOTE_CHARS = "«»\"'`´'’“”"


def _now_ms() -> int:
    return int(dt.datetime.now(dt.UTC).timestamp() * 1000)


def _normalize_name(name: str) -> str:
    """Conservative normalisation for cross-provider club matching.

    Lowercase, ё->е, quotes/punctuation -> space, whitespace collapsed.
    Deliberately does not strip words or translate anything: only cosmetic
    differences should merge («ХК СКА» vs «хк ска»), anything else stays
    distinct — a wrong merge is worse than a missed one.
    """
    s = name.lower().replace("ё", "е")
    for ch in _QUOTE_CHARS:
        s = s.replace(ch, " ")
    s = "".join(ch if ch.isalnum() or ch == "-" else " " for ch in s)
    return " ".join(s.split())


def _sport_of(league_id: str | None) -> str:
    """Sport segment of a catalog league id ('' when unknown)."""
    return league_id.split("/", 1)[0] if league_id and "/" in league_id else ""


class _ClubCache:
    """Per-persist-call caches for :func:`_resolve_club`.

    ``by_identity``: (provider, provider_id) -> club_id.
    ``by_name``: (sport, normalised name) -> club_id.

    The session runs with ``autoflush=False``, so clubs created moments ago
    are invisible to queries; the caches keep repeat lookups (the same club in
    two games of a day, standings after games) correct without flushing.
    """

    def __init__(self) -> None:
        self.by_identity: dict[tuple[str, str], str] = {}
        self.by_name: dict[tuple[str, str], str] = {}


def _find_by_name(session: Session, sport: str, norm: str) -> str | None:
    """An existing club in ``sport`` whose normalised name equals ``norm``."""
    for club in session.query(models.Club).filter(models.Club.sport == sport).all():
        if _normalize_name(club.name) == norm:
            return club.id
    return None


def _resolve_club(session: Session, side: SideRecord,
                  cache: _ClubCache | None = None,
                  league_id: str | None = None) -> str:
    """Find or create the canonical club for one side; return its id.

    Identity is keyed by (provider, provider_id). Before creating a new club,
    stage 9 looks for an existing one in the same sport whose normalised name
    matches: the same club from two providers then attaches its identity to
    the existing record instead of forking a duplicate. ``league_id`` supplies
    the sport scope — without it (standalone club records) no merge happens.
    """
    provider_id = side.provider_id or side.name.strip().lower()
    identity_key = (side.provider, provider_id)
    if cache is not None and identity_key in cache.by_identity:
        return cache.by_identity[identity_key]

    identity = (
        session.query(models.ClubIdentity)
        .filter_by(provider=side.provider, provider_id=provider_id)
        .one_or_none()
    )
    if identity is not None:
        identity.provider_name = side.name or identity.provider_name
        identity.logo_url = side.logo_url or identity.logo_url
        club = session.get(models.Club, identity.club_id)
        if club is not None and side.name_ru and club.name_ru != side.name_ru:
            club.name_ru = side.name_ru  # keep the Russian translation fresh
        if cache is not None:
            cache.by_identity[identity_key] = identity.club_id
        return identity.club_id

    sport = _sport_of(league_id)
    norm = _normalize_name(side.name) if sport and side.name else ""
    merge_key = (sport, norm) if sport and norm else None

    club_id: str | None = None
    if merge_key is not None:
        if cache is not None and merge_key in cache.by_name:
            club_id = cache.by_name[merge_key]
        else:
            club_id = _find_by_name(session, sport, norm)

    if club_id is None:
        club_id = f"{side.provider}:{provider_id}"
        club = session.get(models.Club, club_id)
        if club is None:
            club = models.Club(
                id=club_id,
                name=side.name,
                name_ru=side.name_ru,
                short_name=side.short_name,
                sport=sport,
                logo_url=side.logo_url,
                updated_ms=_now_ms(),
            )
            session.add(club)
        elif club.name_ru is None and side.name_ru:
            club.name_ru = side.name_ru

    # attach this provider identity
    session.add(
        models.ClubIdentity(
            club_id=club_id,
            provider=side.provider,
            provider_id=provider_id,
            provider_name=side.name,
            logo_url=side.logo_url,
        )
    )
    if cache is not None:
        cache.by_identity[identity_key] = club_id
        if merge_key is not None:
            cache.by_name[merge_key] = club_id
    return club_id


def _winner_home_away(home: SideRecord, away: SideRecord) -> str | None:
    if home.winner and not away.winner:
        return "home"
    if away.winner and not home.winner:
        return "away"
    return None


def persist(session: Session, result: SourceResult, *, games: bool = True, clubs: bool = True) -> int:
    """Upsert games and standalone club identities from ``result``.

    The ``games``/``clubs`` flags let the collector honour the runtime scope:
    a pass can write just one half (or neither) without re-fetching the
    source. Returns the number of games written.
    """
    written = 0
    cache = _ClubCache()
    if games:
        for g in result.games:
            home_id = _resolve_club(session, g.home, cache=cache, league_id=g.league_id) if g.home else None
            away_id = _resolve_club(session, g.away, cache=cache, league_id=g.league_id) if g.away else None

            existing = session.get(models.Game, g.id)
            game = existing or models.Game(id=g.id, league_id=g.league_id, source=g.source)
            game.start_ms = g.start_ms
            game.end_ms = g.end_ms
            game.state = g.state
            game.status_text = g.status_text
            game.title = g.title or (
                f"{g.home.name} - {g.away.name}" if g.home and g.away else ""
            )
            game.all_day = g.all_day
            game.time_valid = g.time_valid
            game.home_club_id = home_id
            game.away_club_id = away_id
            game.home_score = g.home.score if g.home else None
            game.away_score = g.away.score if g.away else None
            if g.home and g.away:
                game.winner = _winner_home_away(g.home, g.away)
            game.updated_ms = _now_ms()
            session.add(game)
            written += 1

    # Persist standalone club identities too (artwork catalogue).
    if clubs:
        for c in result.clubs:
            _resolve_club(
                session,
                cache=cache,
                side=SideRecord(
                    provider=c.provider,
                    provider_id=c.provider_id,
                    name=c.name,
                    name_ru=c.name_ru,
                    short_name=c.short_name,
                    logo_url=c.logo_url,
                ),
            )

    session.commit()
    return written


def persist_standings(session: Session, table: StandingTable) -> int:
    """Replace the stored table for one (league, season) with ``table``.

    Delete-and-insert keeps the write idempotent and drops clubs that left
    the table (transfers, relegations) without extra bookkeeping. Club
    identities resolve through the same ``_resolve_club`` as games, so a club
    appearing in both games and standings is one record with artwork.
    """
    (
        session.query(models.Standing)
        .filter_by(league_id=table.league_id, season=table.season)
        .delete()
    )
    written = 0
    cache = _ClubCache()
    for row in table.rows:
        club_id = _resolve_club(
            session,
            cache=cache,
            league_id=table.league_id,
            side=SideRecord(
                provider=row.provider,
                provider_id=row.provider_id,
                name=row.name,
                name_ru=row.name_ru,
                logo_url=row.logo_url,
            ),
        )
        session.add(
            models.Standing(
                league_id=table.league_id,
                season=table.season,
                club_id=club_id,
                position=row.position,
                played=row.played,
                won=row.won,
                drawn=row.drawn,
                lost=row.lost,
                points=row.points,
                goals_for=row.goals_for,
                goals_against=row.goals_against,
                conference=row.conference,
                division=row.division,
                division_rank=row.division_rank,
                updated_ms=_now_ms(),
            )
        )
        written += 1
    session.commit()
    return written
