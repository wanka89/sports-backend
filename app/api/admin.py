"""Admin/ops endpoints: manual collection trigger + dashboard status.

The stage-4 scheduler calls ``app.services.collector.collect`` on its
cadences; these endpoints exist so the server web UI (and humans) can check
what the sources are doing and trigger collection without waiting.
"""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import func

from app.config import Settings, get_settings
from app.core import models
from app.core.leagues import CATALOG
from app.core.schemas import (
    AdminSettingsOut,
    CollectSummary,
    ProviderStatusOut,
    RuntimeScopeOut,
    ScopeUpdate,
    SettingsOut,
    StatusOut,
)
from app.db import get_session
from app.services import collector
from app.services.runtime_settings import DEFAULTS, get_scope, set_scope

router = APIRouter(prefix="/admin", tags=["admin"])


def _now_ms() -> int:
    return int(dt.datetime.now(dt.UTC).timestamp() * 1000)


def _settings_out(settings: Settings) -> SettingsOut:
    """The read-only .env view, shared by /status and /settings."""
    return SettingsOut(
        enabled_providers=sorted(
            p.strip() for p in settings.enabled_providers.split(",") if p.strip()
        ),
        scheduler_enabled=settings.scheduler_enabled,
        live_poll_seconds=settings.live_poll_seconds,
        scheduled_poll_seconds=settings.scheduled_poll_seconds,
        history_poll_seconds=settings.history_poll_seconds,
        provider_call_interval_seconds=settings.provider_call_interval_seconds,
        provider_block_seconds=settings.provider_block_seconds,
        http_timeout_seconds=settings.http_timeout_seconds,
        max_response_bytes=settings.max_response_bytes,
    )


@router.get("/status", response_model=StatusOut)
def status() -> StatusOut:
    """Dashboard snapshot: db health, source bookkeeping, config summary."""
    settings = get_settings()
    enabled = {p.strip() for p in settings.enabled_providers.split(",") if p.strip()}
    session = get_session()
    try:
        db_ok = True
        try:
            session.execute(models.Game.__table__.select().limit(1))
        except Exception:  # noqa: BLE001 - broken db shows as db_ok=False
            db_ok = False
            games = clubs = standings_rows = 0
            states: list[models.SourceState] = []
        else:
            games = session.scalar(func.count(models.Game.id)) or 0
            clubs = session.scalar(func.count(models.Club.id)) or 0
            standings_rows = session.scalar(func.count(models.Standing.id)) or 0
            states = session.query(models.SourceState).all()
    finally:
        session.close()

    providers = [
        ProviderStatusOut(
            name=st.provider,
            enabled=st.provider in enabled,
            last_ok_ms=st.last_ok_ms,
            last_error=st.last_error,
            blocked_until_ms=st.blocked_until_ms,
            blocked=st.blocked_until_ms > _now_ms(),
        )
        for st in states
    ]
    # sources that have never run yet still deserve a row
    pool = set(collector.provider_names())
    providers += [
        ProviderStatusOut(name=name, enabled=name in enabled)
        for name in sorted(pool - {p.name for p in providers})
    ]
    providers.sort(key=lambda p: p.name)

    return StatusOut(
        status="ok",
        db_ok=db_ok,
        league_count=len(CATALOG.all),
        games=games,
        clubs=clubs,
        standings_rows=standings_rows,
        providers=providers,
        settings=_settings_out(settings),
    )


@router.get("/settings", response_model=AdminSettingsOut)
def read_settings() -> AdminSettingsOut:
    """Live collection scope + defaults + the read-only .env summary."""
    session = get_session()
    try:
        scope = get_scope(session)
    finally:
        session.close()
    return AdminSettingsOut(
        scope=RuntimeScopeOut(**scope),
        defaults=RuntimeScopeOut(**DEFAULTS),
        env=_settings_out(get_settings()),
    )


@router.put("/settings", response_model=AdminSettingsOut)
def write_settings(update: ScopeUpdate) -> AdminSettingsOut:
    """Flip runtime scope toggles; unset fields stay as they are."""
    updates = {k: v for k, v in update.model_dump().items() if v is not None}
    if not updates:
        raise HTTPException(400, "Nothing to update — send at least one field")
    session = get_session()
    try:
        scope = set_scope(session, updates)
    finally:
        session.close()
    return AdminSettingsOut(
        scope=RuntimeScopeOut(**scope),
        defaults=RuntimeScopeOut(**DEFAULTS),
        env=_settings_out(get_settings()),
    )


@router.post("/collect", response_model=CollectSummary)
async def collect_now(
    day: str = Query("", description="ISO day YYYY-MM-DD (UTC); empty = today"),
    standings: bool | None = Query(None, description="refresh standings; empty = follow the runtime scope"),
):
    target_day = day or None
    if day:
        try:
            dt.date.fromisoformat(day)
        except ValueError:
            raise HTTPException(400, f"Invalid date '{day}', expected YYYY-MM-DD")
    summary = await collector.collect(day=target_day, standings=standings)
    return CollectSummary(**summary)
