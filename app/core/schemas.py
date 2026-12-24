"""Pydantic response schemas — the ready-made shapes the frontend consumes."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict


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
    # stage 24: ranking support — which table within the league the row
    # belongs to ("" for classic single-table leagues; tennis "singles") and
    # the previous ranking position when the source tracks movement.
    table: str = ""
    previous_position: int | None = None


class HealthOut(BaseModel):
    status: str
    db_ok: bool
    providers: list[str]


class TransferOut(BaseModel):
    """One football transfer move as the UI shows it (stage 32).

    A news-style feed row: club names are stored as the provider writes them
    (no club resolution), and ``league_id`` is null for rows collected via
    the global feed (sports.ru transfer nodes carry no tournament).
    """

    id: str
    type: str                        # TRANSFER / LOAN / FREE_TRANSFER / ...
    date_ms: int
    player_id: str | None = None
    player_name: str
    age: int | None = None
    team_from_id: str | None = None
    team_from_name: str | None = None
    team_to_id: str | None = None
    team_to_name: str | None = None
    value_amount: int | None = None
    value_currency: str | None = None
    league_id: str | None = None     # catalog id or None (global feed)


class CollectSummary(BaseModel):
    """What one manual/scheduled collection pass wrote."""

    day: str
    leagues: list[str]
    games_written: int
    #: stage 26: owner games that gained their missing score from a secondary source
    games_supplemented: int = 0
    standings_written: int
    #: stage 32: football transfer rows upserted this pass
    transfers_written: int = 0
    warnings: list[str]


class ProviderStatusOut(BaseModel):
    """One source's bookkeeping row as the UI shows it."""

    name: str
    enabled: bool            # in enabled_providers config
    last_ok_ms: int = 0      # 0 = never had a successful pass
    last_error: str | None = None
    blocked_until_ms: int = 0
    blocked: bool = False    # 403/429 cooldown still active


class SettingsOut(BaseModel):
    """Config summary for the admin UI (read-only view of the .env-driven settings)."""

    enabled_providers: list[str]
    scheduler_enabled: bool
    live_poll_seconds: int
    scheduled_poll_seconds: int
    history_poll_seconds: int
    provider_call_interval_seconds: float
    provider_block_seconds: int
    http_timeout_seconds: float
    max_response_bytes: int


class StatusOut(BaseModel):
    """Everything the dashboard's overview page needs in one call."""

    status: str
    db_ok: bool
    league_count: int
    games: int
    clubs: int
    standings_rows: int
    transfers: int              # stage 32: football transfer rows stored
    providers: list[ProviderStatusOut]
    settings: SettingsOut


class RuntimeScopeOut(BaseModel):
    """What the collector is allowed to fetch (runtime toggles in the DB)."""

    collect_games: bool
    collect_standings: bool
    collect_clubs: bool
    collect_transfers: bool   # stage 32: football transfers feed
    frontend_only: bool   # collect just the leagues the frontend registered


class AdminSettingsOut(BaseModel):
    """The settings page payload: live scope + defaults + read-only .env view."""

    scope: RuntimeScopeOut
    defaults: RuntimeScopeOut
    providers: dict[str, bool]   # runtime per-source toggles
    retention_days: int          # history window the backend keeps
    auto_collect: bool           # stage 34: runtime scheduler on/off
    intervals: dict[str, int]    # stage 34: effective pass cadences, seconds
    env: SettingsOut


class ScopeUpdate(BaseModel):
    """Partial update for PUT /admin/settings; None = leave as-is.

    ``extra="allow"``: provider switches are dynamic — every new provider in
    the collector pool must be togglable without touching this model (the
    stage-18a UI test caught ``provider_premierleague`` being silently
    dropped -> 400 "Nothing to update"). Unknown names are still rejected
    by the handler against the provider pool.
    """

    model_config = ConfigDict(extra="allow")

    collect_games: bool | None = None
    collect_standings: bool | None = None
    collect_clubs: bool | None = None
    collect_transfers: bool | None = None
    frontend_only: bool | None = None
    retention_days: int | None = None
    auto_collect: bool | None = None   # stage 34: scheduler on/off
    # stage 34: cadence overrides in *minutes* ({"live": 1, "scheduled": 30});
    # the handler validates keys against the pass list and converts to seconds
    intervals: dict[str, int] | None = None
    provider_sportsru: bool | None = None
    provider_championat: bool | None = None
    provider_matchtv: bool | None = None
    provider_espn: bool | None = None
    provider_premierleague: bool | None = None


class SubscriptionsOut(BaseModel):
    """What the frontend registered as needed (GET/PUT /frontend/subscriptions)."""

    league_ids: list[str]
    frontend_only: bool   # current mode: on = backend collects just these
