"""Collection orchestration: fetch from enabled sources, persist, bookkeep.

One pass = games for a day + standings tables for every league each source can
serve. Sources are independent: a blocked or broken provider only affects its
own slice of the pass (its own ``SourceState`` row), the others still run.
Used by the manual admin endpoint now; the scheduler (stage 4) calls the same
function on its cadences. The DB session is synchronous while sources are
async — sqlite with ``check_same_thread=False`` makes that safe within a
single coroutine.
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy.orm import Session

from app.collect import persist, persist_standings
from app.config import get_settings
from app.core import models
from app.core.leagues import CATALOG
from app.core.sources import championat, espn, matchtv, sportsru
from app.core.sources.base import Source, SourceBlockedError
from app.db import get_session
from app.services.runtime_settings import get_scope

#: provider name -> factory; ``enabled_providers`` config picks the active ones
_SOURCE_POOL: dict[str, type] = {
    "sportsru": sportsru.SportsRuSource,
    "championat": championat.ChampionatSource,
    "matchtv": matchtv.MatchtvSource,
    "espn": espn.EspnSource,
}


def get_sources() -> list[Source]:
    """Active source instances — tests swap this out."""
    settings = get_settings()
    enabled = {p.strip() for p in settings.enabled_providers.split(",") if p.strip()}
    return [_SOURCE_POOL[name]() for name in _SOURCE_POOL if name in enabled]


def _now_ms() -> int:
    return int(dt.datetime.now(dt.UTC).timestamp() * 1000)


def _record_source_state(session: Session, provider: str, warnings: list[str], blocked: bool) -> None:
    """Update the per-provider bookkeeping row after a pass.

    ``blocked`` comes from a real 403/429: record ``blocked_until_ms`` so
    later passes short-circuit for the whole backoff window.
    """
    state = session.get(models.SourceState, provider) or models.SourceState(provider=provider)
    if blocked:
        state.blocked_until_ms = _now_ms() + get_settings().provider_block_seconds * 1000
        state.last_error = "; ".join(warnings)[:500] or "provider blocked (403/429)"
    elif warnings:
        state.last_error = "; ".join(warnings)[:500]
    else:
        state.last_ok_ms = _now_ms()
        state.last_error = None
        state.blocked_until_ms = 0
    session.add(state)
    session.commit()


async def collect(day: str | None = None, standings: bool | None = None) -> dict:
    """One collection pass over the active sources; returns a summary dict.

    Never raises for source problems — they land in ``warnings``. A blocked
    provider (previous 403/429) is skipped, but the other sources still run.

    ``standings=None`` defers to the runtime scope (``collect_standings``);
    an explicit True/False overrides it (manual admin trigger). The scope's
    ``collect_games``/``collect_clubs`` flags gate what gets fetched at all —
    with both off the games feed is never requested, so the backend does not
    pull data nobody asked for.
    """
    if day is None:
        day = dt.datetime.now(dt.UTC).date().isoformat()

    summary: dict = {
        "day": day,
        "leagues": [],
        "games_written": 0,
        "standings_written": 0,
        "warnings": [],
    }

    sources = get_sources()
    summary["leagues"] = sorted(
        {lid for source in sources for lid in _supported(source)}
    )

    session = get_session()
    try:
        scope = get_scope(session)
        if standings is None:
            standings = scope["collect_standings"]
        for source in sources:
            await _collect_one(session, source, day, standings, summary, scope)
    finally:
        session.close()

    return summary


def _supported(source: Source) -> list[str]:
    """League ids from the catalog that this source can serve."""
    return sorted(l.id for l in CATALOG.all if source.supports(l.id))


async def _collect_one(session: Session, source: Source, day: str, standings: bool,
                       summary: dict, scope: dict[str, bool]) -> None:
    """Fetch + persist one source; its failures stay inside this call."""
    # pre-check: honour an active block from an earlier pass
    state = session.get(models.SourceState, source.name)
    if state is not None and state.blocked_until_ms > _now_ms():
        summary["warnings"].append(
            f"{source.name} blocked until {state.blocked_until_ms} ms — pass skipped"
        )
        return

    source_warnings: list[str] = []
    blocked = False
    if scope["collect_games"] or scope["collect_clubs"]:
        try:
            result = await source.fetch(_supported(source), day)
            summary["games_written"] += persist(
                session, result,
                games=scope["collect_games"], clubs=scope["collect_clubs"],
            )
            source_warnings.extend(result.warnings)
        except SourceBlockedError as exc:
            blocked = True
            source_warnings.append(f"blocked: {exc}")
            summary["warnings"].append(f"{source.name} blocked: {exc}")
    # else: scope says neither games nor clubs are wanted — do not fetch the
    # games feed at all; standings (if on) still run below.

    if standings and not blocked:
        for league_id in _supported(source):
            try:
                table = await source.fetch_standings(league_id)
            except SourceBlockedError as exc:
                blocked = True
                source_warnings.append(f"blocked: {exc}")
                summary["warnings"].append(f"{source.name} blocked: {exc}")
                break
            if table is not None:
                summary["standings_written"] += persist_standings(session, table)

    _record_source_state(session, source.name, source_warnings, blocked)
