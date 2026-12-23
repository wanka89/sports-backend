"""Runtime-editable collection settings, stored in the DB.

The .env settings are fixed at startup; these rows let the admin (and the
frontend integration) steer the collector without a restart:

* scope toggles — games / standings / club artwork / transfers / frontend-only mode;
* per-provider on/off flags ("provider:<name>") — the runtime layer on top of
  the ``enabled_providers`` config;
* history retention ("retention_days") — how many days of finished games the
  backend keeps, purged on every scheduler history pass.

Stored as simple key/value rows so a fresh DB just uses the defaults
(everything on = the previous behaviour).
"""
from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy.orm import Session

from app.core import models

#: toggles the admin can flip; default = everything collected, full catalog
SCOPE_KEYS = ("collect_games", "collect_standings", "collect_clubs", "collect_transfers", "frontend_only")
DEFAULTS = {
    "collect_games": True,
    "collect_standings": True,
    "collect_clubs": True,
    "collect_transfers": True,
    "frontend_only": False,
}

#: provider flags live under "provider:<name>"; default: all providers on
PROVIDER_PREFIX = "provider:"

#: history retention window, days (default 14, clamped to the range below)
RETENTION_KEY = "retention_days"
RETENTION_DEFAULT = 14
RETENTION_MIN = 1
RETENTION_MAX = 365

_TRUTHY = ("1", "true", "yes", "on")


def _rows(session: Session) -> list[models.AppSetting]:
    return session.query(models.AppSetting).all()


def get_scope(session: Session) -> dict[str, bool]:
    """Stored scope on top of the defaults; missing keys stay at default."""
    scope = dict(DEFAULTS)
    for row in _rows(session):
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


def get_provider_flags(session: Session, pool: Iterable[str]) -> dict[str, bool]:
    """Runtime on/off per provider; every pool member defaults to on."""
    flags = {name: True for name in pool}
    for row in _rows(session):
        if row.key.startswith(PROVIDER_PREFIX):
            name = row.key[len(PROVIDER_PREFIX):]
            if name in flags:
                flags[name] = row.value.lower() in _TRUTHY
    return flags


def set_provider_flag(session: Session, pool: Iterable[str], name: str, value: bool) -> dict[str, bool]:
    """Flip one provider's runtime toggle; unknown provider -> ValueError."""
    if name not in set(pool):
        raise ValueError(f"unknown provider '{name}'")
    session.merge(models.AppSetting(key=PROVIDER_PREFIX + name, value=str(bool(value)).lower()))
    session.commit()
    return get_provider_flags(session, pool)


def get_retention(session: Session) -> int:
    """Stored history retention in days (default 14)."""
    for row in _rows(session):
        if row.key == RETENTION_KEY:
            try:
                return _clamp_retention(int(row.value))
            except ValueError:
                pass
    return RETENTION_DEFAULT


def set_retention(session: Session, days: int) -> int:
    """Persist the retention window, clamped to [RETENTION_MIN, RETENTION_MAX]."""
    session.merge(models.AppSetting(key=RETENTION_KEY, value=str(_clamp_retention(days))))
    session.commit()
    return get_retention(session)


def _clamp_retention(days: int) -> int:
    return max(RETENTION_MIN, min(RETENTION_MAX, int(days)))
