"""Collection orchestration: fetch from enabled sources, persist, bookkeep.

One pass = games for a day + standings tables for every league the source can
serve. Used by the manual admin endpoint now; the scheduler (stage 4) will
call the same function on its cadences. The DB session is synchronous while
sources are async — sqlite with ``check_same_thread=False`` makes that safe
within a single coroutine.
"""
from __future__ import annotations

import asyncio
import datetime as dt

from sqlalchemy.orm import Session

from app.collect import persist, persist_standings
from app.core import models
from app.core.sources import sportsru
from app.db import get_session

#: pause between standings calls, seconds (sports.ru spaces its own
#: per-league teaser calls inside ``fetch`` already).
_CALL_SPACING_S = 0.25


def get_source() -> sportsru.SportsRuSource:
    """Source factory — tests swap this out."""
    return sportsru.SportsRuSource()


def _now_ms() -> int:
    return int(dt.datetime.now(dt.UTC).timestamp() * 1000)


def _record_source_state(session: Session, provider: str, warnings: list[str]) -> None:
    """Update the per-provider bookkeeping row after a pass."""
    state = session.get(models.SourceState, provider) or models.SourceState(provider=provider)
    if warnings:
        state.last_error = "; ".join(warnings)[:500]
    else:
        state.last_ok_ms = _now_ms()
        state.last_error = None
        state.blocked_until_ms = 0
    session.add(state)
    session.commit()


async def collect(day: str | None = None, standings: bool = True) -> dict:
    """One collection pass over the active sources; returns a summary dict.

    Never raises for source problems — they land in ``warnings``.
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

    source = get_source()
    # LEAGUE_TO_SLUG keys are league ids; values are provider slugs.
    league_ids = sorted(lid for lid in sportsru.LEAGUE_TO_SLUG if source.supports(lid))
    summary["leagues"] = league_ids

    session = get_session()
    try:
        result = await source.fetch(league_ids, day)
        summary["games_written"] = persist(session, result)
        summary["warnings"].extend(result.warnings)

        if standings:
            for league_id in league_ids:
                table = await source.fetch_standings(league_id)
                if table is not None:
                    summary["standings_written"] += persist_standings(session, table)
                await asyncio.sleep(_CALL_SPACING_S)

        _record_source_state(session, source.name, summary["warnings"])
    finally:
        session.close()

    return summary
