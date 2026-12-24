"""Admin/ops endpoints: manual collection trigger + dashboard status.

The stage-4 scheduler calls ``app.services.collector.collect`` on its
cadences; these endpoints exist so the server web UI (and humans) can check
what the sources are doing and trigger collection without waiting.
"""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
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
from app.services.progress import progress
from app.services.runtime_settings import (
    DEFAULTS,
    INTERVAL_KEYS,
    get_auto_collect,
    get_intervals,
    get_provider_flags,
    get_retention,
    get_scope,
    set_auto_collect,
    set_intervals,
    set_provider_flag,
    set_retention,
    set_scope,
)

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
            games = clubs = standings_rows = transfers = 0
            states: list[models.SourceState] = []
        else:
            games = session.scalar(func.count(models.Game.id)) or 0
            clubs = session.scalar(func.count(models.Club.id)) or 0
            standings_rows = session.scalar(func.count(models.Standing.id)) or 0
            transfers = session.scalar(func.count(models.Transfer.id)) or 0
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
        transfers=transfers,
        providers=providers,
        settings=_settings_out(settings),
    )


def _settings_payload(session) -> AdminSettingsOut:
    """One consistent snapshot of every runtime-editable setting."""
    return AdminSettingsOut(
        scope=RuntimeScopeOut(**get_scope(session)),
        defaults=RuntimeScopeOut(**DEFAULTS),
        providers=get_provider_flags(session, collector.provider_names()),
        retention_days=get_retention(session),
        auto_collect=get_auto_collect(session),
        intervals=get_intervals(session),
        env=_settings_out(get_settings()),
    )


@router.get("/settings", response_model=AdminSettingsOut)
def read_settings() -> AdminSettingsOut:
    """Live collection scope + provider switches + retention + .env summary."""
    session = get_session()
    try:
        return _settings_payload(session)
    finally:
        session.close()


@router.put("/settings", response_model=AdminSettingsOut)
def write_settings(update: ScopeUpdate) -> AdminSettingsOut:
    """Flip runtime toggles; unset fields stay as they are.

    Accepts scope booleans, per-provider switches (``provider_<name>``),
    ``frontend_only``, ``retention_days``, ``auto_collect`` and cadence
    overrides (``intervals``, minutes per pass) in one payload.
    """
    updates = {k: v for k, v in update.model_dump().items() if v is not None}
    if not updates:
        raise HTTPException(400, "Nothing to update — send at least one field")

    pool = collector.provider_names()
    scope_updates = {k: v for k, v in updates.items() if k in DEFAULTS}
    provider_updates = {k[len("provider_"):]: v for k, v in updates.items()
                        if k.startswith("provider_")}
    unknown = sorted(set(provider_updates) - set(pool))
    if unknown:
        raise HTTPException(400, f"unknown providers: {', '.join(unknown)}")
    retention = updates.get("retention_days")
    auto_collect = updates.get("auto_collect")
    intervals = updates.get("intervals")
    if intervals is not None:
        unknown_passes = sorted(set(intervals) - set(INTERVAL_KEYS))
        if unknown_passes:
            raise HTTPException(400, f"unknown passes: {', '.join(unknown_passes)}")
        bad = {k: v for k, v in intervals.items()
               if not isinstance(v, int) or not 1 <= v <= 1440}
        if bad:
            raise HTTPException(400, "intervals must be whole minutes, 1..1440")

    session = get_session()
    try:
        if scope_updates:
            set_scope(session, scope_updates)
        for name, value in provider_updates.items():
            set_provider_flag(session, pool, name, value)
        if retention is not None:
            set_retention(session, retention)
        if auto_collect is not None:
            set_auto_collect(session, auto_collect)
        if intervals is not None:
            set_intervals(session, {k: v * 60 for k, v in intervals.items()})
        return _settings_payload(session)
    finally:
        session.close()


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


@router.get("/collect/progress")
async def collect_progress():
    """Snapshot of the progress hub (stage 33): whether a pass is running
    right now, its plan/step state, and the recent event tail for a UI that
    (re)connects mid-pass."""
    return progress.snapshot()


@router.get("/collect/stream")
async def collect_stream(request: Request):
    """SSE stream of collection progress (stage 33).

    Emits a ``state`` snapshot on connect, then ``begin``/``phase``/
    ``source_done``/``warning``/``done``/``error`` events for every pass —
    scheduler ticks included — until the client disconnects. ``: ping``
    comment frames keep idle streams alive through proxies."""

    async def gen():
        async for chunk in progress.sse():
            if await request.is_disconnected():
                break
            yield chunk

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
