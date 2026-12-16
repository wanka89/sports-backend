"""Admin/ops endpoints: manual collection trigger.

The stage-4 scheduler will call ``app.services.collector.collect`` on its
cadences; this endpoint exists so collection can be verified (and triggered)
without waiting.
"""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, HTTPException, Query

from app.core.schemas import CollectSummary
from app.services import collector

router = APIRouter(prefix="/admin", tags=["admin"])


@router.post("/collect", response_model=CollectSummary)
async def collect_now(
    day: str = Query("", description="ISO day YYYY-MM-DD (UTC); empty = today"),
    standings: bool = Query(True, description="also refresh standings tables"),
):
    target_day = day or None
    if day:
        try:
            dt.date.fromisoformat(day)
        except ValueError:
            raise HTTPException(400, f"Invalid date '{day}', expected YYYY-MM-DD")
    summary = await collector.collect(day=target_day, standings=standings)
    return CollectSummary(**summary)
