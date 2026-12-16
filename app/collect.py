"""Collector: turn a SourceResult into persisted rows.

Idempotent: re-running with the same data does not duplicate. Clubs are keyed
by (provider, provider_id); the same club from two providers stays two
identities for now (cross-provider merging is a later concern handled by an
alias/metadata table).
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy.orm import Session

from app.core import models
from app.core.sources.base import SideRecord, SourceResult, StandingTable


def _now_ms() -> int:
    return int(dt.datetime.now(dt.UTC).timestamp() * 1000)


def _resolve_club(session: Session, side: SideRecord,
                  cache: dict[tuple[str, str], str] | None = None) -> str:
    """Find or create the canonical club for one side; return its id.

    The session runs with ``autoflush=False``, so pending clubs are invisible
    to queries: without ``cache``, one result containing the same club twice
    (a club playing two games a day, standings after games) would create two
    Club rows with the same id and fail the commit. The caller passes one
    cache dict per result.
    """
    if not side.provider_id:
        # Fighters/nations without a provider id: key on the name.
        provider_id = side.name.strip().lower()
    else:
        provider_id = side.provider_id
    if cache is not None:
        key = (side.provider, provider_id)
        if key in cache:
            return cache[key]

    identity = (
        session.query(models.ClubIdentity)
        .filter_by(provider=side.provider, provider_id=provider_id)
        .one_or_none()
    )
    if identity is not None:
        identity.provider_name = side.name or identity.provider_name
        identity.logo_url = side.logo_url or identity.logo_url
        if cache is not None:
            cache[(side.provider, provider_id)] = identity.club_id
        return identity.club_id

    club_id = f"{side.provider}:{provider_id}"
    club = session.get(models.Club, club_id)
    if club is None:
        club = models.Club(
            id=club_id,
            name=side.name,
            short_name=side.short_name,
            logo_url=side.logo_url,
            updated_ms=_now_ms(),
        )
        session.add(club)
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
        cache[(side.provider, provider_id)] = club_id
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
    cache: dict[tuple[str, str], str] = {}
    if games:
        for g in result.games:
            home_id = _resolve_club(session, g.home, cache) if g.home else None
            away_id = _resolve_club(session, g.away, cache) if g.away else None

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
    cache: dict[tuple[str, str], str] = {}
    for row in table.rows:
        club_id = _resolve_club(
            session,
            cache=cache,
            side=SideRecord(
                provider=row.provider,
                provider_id=row.provider_id,
                name=row.name,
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
