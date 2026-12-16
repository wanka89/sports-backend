"""Pydantic response schemas — the ready-made shapes the frontend consumes."""
from __future__ import annotations

from pydantic import BaseModel


class LeagueOut(BaseModel):
    id: str
    name: str
    sport: str
    group: str
    countries: list[str] | None  # None = on everywhere
    on_by_default: bool
    home_first: bool
    event: bool
    source_hint: str | None


class ClubOut(BaseModel):
    id: str
    name: str
    short_name: str | None
    logo_url: str | None


class GameSideOut(BaseModel):
    club_id: str | None
    name: str | None
    short_name: str | None
    logo_url: str | None
    score: str | None
    winner: bool


class GameOut(BaseModel):
    id: str
    league_id: str
    league_name: str
    source: str
    start_ms: int
    end_ms: int | None
    state: str
    status_text: str | None
    title: str
    all_day: bool
    time_valid: bool
    home: GameSideOut | None
    away: GameSideOut | None
    winner: str | None


class StandingOut(BaseModel):
    league_id: str
    season: str
    position: int
    club_id: str
    club_name: str
    logo_url: str | None
    played: int
    won: int
    drawn: int
    lost: int
    points: int
    goals_for: int | None = None
    goals_against: int | None = None
    conference: str | None = None   # hockey only
    division: str | None = None     # hockey only
    division_rank: int | None = None


class HealthOut(BaseModel):
    status: str
    db_ok: bool
    providers: list[str]


class CollectSummary(BaseModel):
    """What one manual/scheduled collection pass wrote."""

    day: str
    leagues: list[str]
    games_written: int
    standings_written: int
    warnings: list[str]
