"""HTTP API. Serves ready-made data; no provider is called from here."""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core import models
from app.core.leagues import CATALOG
from app.core.schemas import (
    ClubOut,
    GameOut,
    GameSideOut,
    HealthOut,
    LeagueOut,
    StandingOut,
)
from app.db import get_session

router = APIRouter()


def _session():
    return get_session()


def _club_name(session: Session, club_id: str | None) -> tuple[str | None, str | None, str | None]:
    """Return (name, short_name, logo_url) for a club id, or (None, None, None)."""
    if not club_id:
        return None, None, None
    club = session.get(models.Club, club_id)
    if club is None:
        return None, None, None
    return club.name, club.short_name, club.logo_url


def _game_out(session: Session, game: models.Game) -> GameOut:
    league = session.get(models.League, game.league_id)
    hn, hs, hl = _club_name(session, game.home_club_id)
    an, as_, al = _club_name(session, game.away_club_id)
    home = GameSideOut(
        club_id=game.home_club_id, name=hn, short_name=hs, logo_url=hl,
        score=game.home_score, winner=bool(game.winner == "home"),
    ) if game.home_club_id else None
    away = GameSideOut(
        club_id=game.away_club_id, name=an, short_name=as_, logo_url=al,
        score=game.away_score, winner=bool(game.winner == "away"),
    ) if game.away_club_id else None
    return GameOut(
        id=game.id, league_id=game.league_id,
        league_name=league.name if league else game.league_id,
        source=game.source, start_ms=game.start_ms, end_ms=game.end_ms,
        state=game.state, status_text=game.status_text, title=game.title,
        all_day=game.all_day, time_valid=game.time_valid,
        home=home, away=away, winner=game.winner,
    )


@router.get("/health", response_model=HealthOut)
def health():
    session = _session()
    try:
        session.execute(models.League.__table__.select().limit(1))
        db_ok = True
    except Exception:  # noqa: BLE001 - health must never 500 on a broken DB
        db_ok = False
    settings = get_settings()
    providers = [p.strip() for p in settings.enabled_providers.split(",") if p.strip()]
    return HealthOut(status="ok", db_ok=db_ok, providers=providers)


@router.get("/leagues", response_model=list[LeagueOut])
def list_leagues():
    return [
        LeagueOut(
            id=lg.id, name=lg.name, sport=lg.sport, group=lg.group,
            countries=sorted(lg.countries) if lg.countries is not None else None,
            on_by_default=lg.on_by_default, home_first=lg.home_first, event=lg.event,
            source_hint=lg.source_hint,
        )
        for lg in CATALOG.all
    ]


@router.get("/leagues/games", response_model=list[GameOut])
def league_games(
    league_id: str = Query(..., description="League id, e.g. soccer/rus.1"),
    date: str = Query(..., description="ISO day YYYY-MM-DD (UTC)"),
):
    if CATALOG.by_id(league_id) is None:
        raise HTTPException(404, f"Unknown league '{league_id}'")
    try:
        start_ms, end_ms = _day_bounds(date)
    except ValueError:
        raise HTTPException(400, f"Invalid date '{date}', expected YYYY-MM-DD")
    session = _session()
    games = (
        session.query(models.Game)
        .filter(models.Game.league_id == league_id)
        .filter(models.Game.start_ms >= start_ms)
        .filter(models.Game.start_ms < end_ms)
        .order_by(models.Game.start_ms)
        .all()
    )
    return [_game_out(session, g) for g in games]


@router.get("/games/day", response_model=list[GameOut])
def day_games(date: str = Query(..., description="ISO day YYYY-MM-DD (UTC)")):
    """Every game stored for one day across all leagues — the calendar view."""
    try:
        start_ms, end_ms = _day_bounds(date)
    except ValueError:
        raise HTTPException(400, f"Invalid date '{date}', expected YYYY-MM-DD")
    session = _session()
    games = (
        session.query(models.Game)
        .filter(models.Game.start_ms >= start_ms)
        .filter(models.Game.start_ms < end_ms)
        .order_by(models.Game.start_ms)
        .all()
    )
    return [_game_out(session, g) for g in games]


def _latest_season(session: Session, league_id: str) -> str | None:
    """Highest season key stored for a league (keys are year-range strings)."""
    seasons = [
        s for (s,) in session.query(models.Standing.season)
        .filter(models.Standing.league_id == league_id)
        .distinct()
    ]
    return max(seasons) if seasons else None


@router.get("/leagues/standings", response_model=list[StandingOut])
def league_standings(
    league_id: str = Query(..., description="League id, e.g. soccer/rus.1"),
    season: str = Query("", description="Season key, empty = latest"),
):
    if CATALOG.by_id(league_id) is None:
        raise HTTPException(404, f"Unknown league '{league_id}'")
    session = _session()
    if not season:
        season = _latest_season(session, league_id)
        if season is None:
            return []
    rows = (
        session.query(models.Standing)
        .filter(models.Standing.league_id == league_id)
        .filter(models.Standing.season == season)
        .order_by(models.Standing.position)
        .all()
    )
    out = []
    for r in rows:
        name, _, logo = _club_name(session, r.club_id)
        out.append(
            StandingOut(
                league_id=r.league_id, season=r.season, position=r.position,
                club_id=r.club_id, club_name=name or "", logo_url=logo,
                played=r.played, won=r.won, drawn=r.drawn, lost=r.lost, points=r.points,
                goals_for=r.goals_for, goals_against=r.goals_against,
                conference=r.conference, division=r.division, division_rank=r.division_rank,
            )
        )
    return out


@router.get("/clubs", response_model=list[ClubOut])
def list_clubs(limit: int = Query(200, le=1000)):
    session = _session()
    clubs = session.query(models.Club).order_by(models.Club.name).limit(limit).all()
    return [ClubOut(id=c.id, name=c.name, short_name=c.short_name, logo_url=c.logo_url) for c in clubs]


@router.get("/clubs/{club_id}", response_model=ClubOut)
def get_club(club_id: str):
    session = _session()
    club = session.get(models.Club, club_id)
    if club is None:
        raise HTTPException(404, "Unknown club")
    return ClubOut(id=club.id, name=club.name, short_name=club.short_name, logo_url=club.logo_url)


@router.get("/games/{game_id}", response_model=GameOut)
def get_game(game_id: str):
    session = _session()
    game = session.get(models.Game, game_id)
    if game is None:
        raise HTTPException(404, "Unknown game")
    return _game_out(session, game)


def _day_bounds(date: str) -> tuple[int, int]:
    day = dt.date.fromisoformat(date)
    start = dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC)
    end = start + dt.timedelta(days=1)
    return int(start.timestamp() * 1000), int(end.timestamp() * 1000)
