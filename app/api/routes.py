"""HTTP API. Serves ready-made data; no provider is called from here.

Response language (stage 16): read-only endpoints take ``?lang=``. Only an
exact ``ru`` (case-insensitive, surrounding whitespace ignored) selects
Russian; ``en`` and any other value select English, which is also the
default when the parameter is absent.
"""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core import models
from app.core.espn_localize import (
    conference_en,
    conference_ru,
    division_en,
    division_ru,
    status_text_en,
    status_text_ru,
)
from app.core.leagues import CATALOG
from app.core.schemas import (
    ClubOut,
    GameOut,
    GameSideOut,
    HealthOut,
    LeagueOut,
    StandingOut,
    TransferOut,
)
from app.db import get_session

router = APIRouter()

LANG_PARAM = Query(
    "en",
    description="Response language: only \"ru\" (case-insensitive) is Russian; anything else is English",
)


def _is_ru(lang: str) -> bool:
    return lang.strip().lower() == "ru"


def _league_name(league: models.League | None, ru: bool) -> str:
    """Russian or English display name for a league row."""
    if league is None:
        return ""
    if ru:
        return league.name
    return league.name_en or league.name


def _session():
    return get_session()


def _club_name(session: Session, club_id: str | None, ru: bool) -> tuple[str | None, str | None, str | None]:
    """Return (name, short_name, logo_url) for a club id, in the wanted language.

    Russian: the club's ``name_ru`` when we have one, else the stored name
    (clubs from the Russian feeds are natively Russian). English: the stored
    name (ESPN's canonical); clubs from the Russian feeds stay Russian until
    a cross-language alias table lands — known tech debt, not a crash.
    """
    if not club_id:
        return None, None, None
    club = session.get(models.Club, club_id)
    if club is None:
        return None, None, None
    name = club.name_ru if (ru and club.name_ru) else club.name
    return name, club.short_name, club.logo_url


def _game_out(session: Session, game: models.Game, ru: bool) -> GameOut:
    league = session.get(models.League, game.league_id)
    hn, hs, hl = _club_name(session, game.home_club_id, ru)
    an, as_, al = _club_name(session, game.away_club_id, ru)
    home = GameSideOut(
        club_id=game.home_club_id, name=hn, short_name=hs, logo_url=hl,
        score=game.home_score, winner=bool(game.winner == "home"),
    ) if game.home_club_id else None
    away = GameSideOut(
        club_id=game.away_club_id, name=an, short_name=as_, logo_url=al,
        score=game.away_score, winner=bool(game.winner == "away"),
    ) if game.away_club_id else None
    # the title follows the requested language when both sides resolved,
    # otherwise the stored title (event-style leagues, half-filled sides)
    title = f"{hn} — {an}" if hn and an else (game.title or "")
    status = game.status_text
    if status and league is not None:
        status = status_text_ru(status, league.sport) if ru else status_text_en(status, league.sport)
    return GameOut(
        id=game.id, league_id=game.league_id,
        league_name=_league_name(league, ru) or game.league_id,
        source=game.source, start_ms=game.start_ms, end_ms=game.end_ms,
        state=game.state, status_text=status, title=title,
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
def list_leagues(lang: str = LANG_PARAM):
    ru = _is_ru(lang)
    return [
        LeagueOut(
            id=lg.id,
            name=lg.name if ru else (lg.name_en or lg.name),
            sport=lg.sport, group=lg.group,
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
    lang: str = LANG_PARAM,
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
    ru = _is_ru(lang)
    return [_game_out(session, g, ru) for g in games]


@router.get("/games/day", response_model=list[GameOut])
def day_games(
    date: str = Query(..., description="ISO day YYYY-MM-DD (UTC)"),
    lang: str = LANG_PARAM,
):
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
    ru = _is_ru(lang)
    return [_game_out(session, g, ru) for g in games]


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
    table: str = Query("", description="Table within the league (stage 24: tennis "
                                       "'singles'), empty = every table"),
    lang: str = LANG_PARAM,
):
    if CATALOG.by_id(league_id) is None:
        raise HTTPException(404, f"Unknown league '{league_id}'")
    ru = _is_ru(lang)
    session = _session()
    if not season:
        season = _latest_season(session, league_id)
        if season is None:
            return []
    query = (
        session.query(models.Standing)
        .filter(models.Standing.league_id == league_id)
        .filter(models.Standing.season == season)
    )
    if table:
        query = query.filter(models.Standing.table_key == table)
    rows = query.order_by(models.Standing.table_key, models.Standing.position).all()
    out = []
    for r in rows:
        name, _, logo = _club_name(session, r.club_id, ru)
        conference = conference_ru(r.conference) if ru else conference_en(r.conference)
        out.append(
            StandingOut(
                league_id=r.league_id, season=r.season, position=r.position,
                club_id=r.club_id, club_name=name or "", logo_url=logo,
                played=r.played, won=r.won, drawn=r.drawn, lost=r.lost, points=r.points,
                goals_for=r.goals_for, goals_against=r.goals_against,
                conference=conference, division=division_ru(r.division) if ru else division_en(r.division),
                division_rank=r.division_rank,
                table=r.table_key, previous_position=r.previous_position,
            )
        )
    return out


@router.get("/clubs", response_model=list[ClubOut])
def list_clubs(
    limit: int = Query(200, le=1000),
    lang: str = LANG_PARAM,
):
    ru = _is_ru(lang)
    session = _session()
    clubs = session.query(models.Club).order_by(models.Club.name).limit(limit).all()
    return [
        ClubOut(
            id=c.id,
            name=(c.name_ru if (ru and c.name_ru) else c.name),
            short_name=c.short_name,
            logo_url=c.logo_url,
        )
        for c in clubs
    ]


@router.get("/clubs/{club_id:path}", response_model=ClubOut)
def get_club(club_id: str, lang: str = LANG_PARAM):
    # ``:path`` — canonical club ids contain a slash (soccer/arsenal)
    ru = _is_ru(lang)
    session = _session()
    club = session.get(models.Club, club_id)
    if club is None:
        raise HTTPException(404, "Unknown club")
    return ClubOut(
        id=club.id,
        name=(club.name_ru if (ru and club.name_ru) else club.name),
        short_name=club.short_name,
        logo_url=club.logo_url,
    )


@router.get("/games/{game_id}", response_model=GameOut)
def get_game(game_id: str, lang: str = LANG_PARAM):
    ru = _is_ru(lang)
    session = _session()
    game = session.get(models.Game, game_id)
    if game is None:
        raise HTTPException(404, "Unknown game")
    return _game_out(session, game, ru)


@router.get("/transfers", response_model=list[TransferOut])
def list_transfers(
    league_id: str = Query("", description="Catalog league id (e.g. soccer/rus.1); empty = every transfer"),
    type: str = Query("", description="Transfer type (TRANSFER / LOAN / FREE_TRANSFER / ...); empty = every type"),
    limit: int = Query(100, ge=1, le=500, description="Max rows, newest first"),
    lang: str = LANG_PARAM,
):
    """Football transfers feed (stage 32) — newest first, read-only.

    A news-style listing, not a match calendar: club names are stored exactly
    as the provider (sports.ru) writes them, and ``league_id`` is null for rows
    gathered from the global feed. ``lang`` is accepted for family consistency
    but nothing here is localized — the UI labels transfer types itself.
    """
    if league_id and CATALOG.by_id(league_id) is None:
        raise HTTPException(404, f"Unknown league '{league_id}'")
    session = _session()
    query = session.query(models.Transfer)
    if league_id:
        query = query.filter(models.Transfer.league_id == league_id)
    if type:
        query = query.filter(models.Transfer.type == type.strip().upper())
    rows = query.order_by(models.Transfer.date_ms.desc()).limit(limit).all()
    return [
        TransferOut(
            id=t.id, type=t.type, date_ms=t.date_ms,
            player_id=t.player_id, player_name=t.player_name, age=t.age,
            team_from_id=t.team_from_id, team_from_name=t.team_from_name,
            team_to_id=t.team_to_id, team_to_name=t.team_to_name,
            value_amount=t.value_amount, value_currency=t.value_currency,
            league_id=t.league_id,
        )
        for t in rows
    ]


def _day_bounds(date: str) -> tuple[int, int]:
    day = dt.date.fromisoformat(date)
    start = dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC)
    end = start + dt.timedelta(days=1)
    return int(start.timestamp() * 1000), int(end.timestamp() * 1000)
