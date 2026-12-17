"""Frontend integration: what the frontend needs collected.

The Android/web frontend tells the backend which leagues it actually shows.
While the runtime ``frontend_only`` scope is on, the collector fetches just
these — the backend stops pulling data nobody asked for and only serves the
people asking. The list is replaced wholesale on every PUT (idempotent
register); unknown league ids are rejected so typos never silently narrow
the subscription.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.core import models
from app.core.leagues import CATALOG
from app.core.schemas import SubscriptionsOut
from app.db import get_session
from app.services.runtime_settings import get_scope

router = APIRouter(prefix="/frontend", tags=["frontend"])


class SubscriptionsUpdate(BaseModel):
    """Full replacement of the frontend's league list."""

    league_ids: list[str]


@router.get("/subscriptions", response_model=SubscriptionsOut)
def read_subscriptions() -> SubscriptionsOut:
    """The registered leagues + the current frontend_only mode."""
    session = get_session()
    try:
        ids = [row.league_id for row in session.query(models.Subscription).all()]
        frontend_only = get_scope(session)["frontend_only"]
    finally:
        session.close()
    return SubscriptionsOut(league_ids=sorted(ids), frontend_only=frontend_only)


@router.put("/subscriptions", response_model=SubscriptionsOut)
def write_subscriptions(update: SubscriptionsUpdate) -> SubscriptionsOut:
    """Register the leagues the frontend needs (replaces the old list)."""
    known = set(CATALOG.ids())
    unknown = sorted(set(update.league_ids) - known)
    if unknown:
        raise HTTPException(400, f"unknown league ids: {', '.join(unknown)}")

    session = get_session()
    try:
        session.query(models.Subscription).delete()
        for league_id in set(update.league_ids):
            session.add(models.Subscription(league_id=league_id))
        session.commit()
        ids = [row.league_id for row in session.query(models.Subscription).all()]
        frontend_only = get_scope(session)["frontend_only"]
    finally:
        session.close()
    return SubscriptionsOut(league_ids=sorted(ids), frontend_only=frontend_only)
