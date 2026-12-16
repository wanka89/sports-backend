"""Runtime-editable collection scope, stored in the DB.

The .env settings are fixed at startup; these toggles let the admin (and the
future frontend integration) tell the collector to skip data nobody asks
for — games / standings / club artwork — instead of fetching everything on
every pass. Stored as simple key/value rows so a fresh DB just uses the
defaults (everything on = the previous behaviour).
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.core import models

#: toggles the admin can flip; all default to on (previous behaviour)
SCOPE_KEYS = ("collect_games", "collect_standings", "collect_clubs")
DEFAULTS = {key: True for key in SCOPE_KEYS}

_TRUTHY = ("1", "true", "yes", "on")


def get_scope(session: Session) -> dict[str, bool]:
    """Stored scope on top of the defaults; missing keys stay at default."""
    scope = dict(DEFAULTS)
    for row in session.query(models.AppSetting).all():
        if row.key in scope:
            scope[row.key] = row.value.lower() in _TRUTHY
    return scope


def set_scope(session: Session, updates: dict[str, bool]) -> dict[str, bool]:
    """Persist ``updates`` (known keys only) and return the full scope."""
    for key, value in updates.items():
        if key not in SCOPE_KEYS:
            raise ValueError(f"unknown setting '{key}'")
        session.merge(models.AppSetting(key=key, value=str(bool(value)).lower()))
    session.commit()
    return get_scope(session)