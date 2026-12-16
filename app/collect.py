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
from app.core.sources.base import GameRecord, SideRecord, SourceResult


def _now_ms() -> int:
    return int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)


def _resolve_club(session: Session, side: SideRecord) -> str:
    """Find or create the canonical club for one side; return its id."""
    if not side.provider_id:
        # Fighters/nations without a provider id: key on the name.
        provider_id = side.name.strip().lower()
    else:
        provider_id = side.provider_id

    identity = (
        session.query(models.ClubIdentity)
        .filter_by(provider=side.provider, provider_id=provider_id)
        .one_or_none()
    )
    if identity is not None:
        identity.provider_name = side.name or identity.provider_name
        identity.logo_url = side.logo_url or identity.logo_url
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
    return club_id


def _winner_home_away(home: SideRecord, away: SideRecord) -> str | None:
    if home.winner and not away.winner:
        return "home"
    if away.winner and not home.winner:
        return "away"
    return None


def persist(session: Session, result: SourceResult) -> int:
    """Upsert all games in ``result``. Returns the number of games written."""
    written = 0
    for g in result.games:
        home_id = _resolve_club(session, g.home) if g.home else None
        away_id = _resolve_club(session, g.away) if g.away else None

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

    # Persist standalone club identities too.
    for c in result.clubs:
        _resolve_club(
            session,
            SideRecord(
                provider=c.provider,
                provider_id=c.provider_id,
                name=c.name,
                short_name=c.short_name,
                logo_url=c.logo_url,
            ),
        )

    session.commit()
    return written
