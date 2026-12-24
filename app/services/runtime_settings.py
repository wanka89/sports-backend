"""Runtime-editable collection settings, stored in the DB.

The .env settings are fixed at startup; these rows let the admin (and the
frontend integration) steer the collector without a restart:

* scope toggles — games / standings / club artwork / transfers / frontend-only mode;
* per-provider on/off flags ("provider:<name>") — the runtime layer on top of
  the ``enabled_providers`` config;
* history retention ("retention_days") — how many days of finished games the
  backend keeps, purged on every scheduler history pass;
* auto-collect switch ("auto_collect", stage 34) — the operational on/off
  for the scheduler loop (.env ``scheduler_enabled`` stays the hard kill
  switch on top of it);
* pass intervals ("interval:<name>", stage 34) — runtime seconds for the
  live/scheduled/history cadences, overriding the .env defaults.

Stored as simple key/value rows so a fresh DB just uses the defaults
(everything on = the previous behaviour).
"""
from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy.orm import Session

from app.config import get_settings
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

#: stage 34: operational on/off for the scheduler loop (the .env
#: ``scheduler_enabled`` is the hard kill switch; this is the daily switch)
AUTO_COLLECT_KEY = "auto_collect"
AUTO_COLLECT_DEFAULT = True

#: stage 34: per-pass cadence overrides, seconds. Names mirror
#: scheduler.PASSES; defaults come from the .env settings, clamped to a
#: range that keeps the polite-calling promise (>=1 min, <=24 h).
INTERVAL_PREFIX = "interval:"
INTERVAL_KEYS = ("live", "scheduled", "history")
INTERVAL_MIN = 60
INTERVAL_MAX = 86400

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


def get_auto_collect(session: Session) -> bool:
    """Runtime auto-collect switch (default on)."""
    for row in _rows(session):
        if row.key == AUTO_COLLECT_KEY:
            return row.value.lower() in _TRUTHY
    return AUTO_COLLECT_DEFAULT


def set_auto_collect(session: Session, value: bool) -> bool:
    """Persist the auto-collect switch and return the new state."""
    session.merge(models.AppSetting(key=AUTO_COLLECT_KEY,
                                    value=str(bool(value)).lower()))
    session.commit()
    return get_auto_collect(session)


def _interval_defaults() -> dict[str, int]:
    settings = get_settings()
    return {
        "live": settings.live_poll_seconds,
        "scheduled": settings.scheduled_poll_seconds,
        "history": settings.history_poll_seconds,
    }


def get_stored_intervals(session: Session) -> dict[str, int]:
    """Only the cadences actually stored — overrides without the defaults.

    The scheduler merges these over its own interval table (which starts
    from the .env values or an explicit constructor argument), so a fresh
    DB changes nothing and unit tests keep their fixed cadences.
    """
    stored: dict[str, int] = {}
    for row in _rows(session):
        if row.key.startswith(INTERVAL_PREFIX):
            name = row.key[len(INTERVAL_PREFIX):]
            if name in INTERVAL_KEYS:
                try:
                    stored[name] = _clamp_interval(int(row.value))
                except ValueError:
                    pass
    return stored


def get_intervals(session: Session) -> dict[str, int]:
    """Effective pass cadences in seconds: stored rows over .env defaults."""
    return {**_interval_defaults(), **get_stored_intervals(session)}


def set_intervals(session: Session, updates: dict[str, int]) -> dict[str, int]:
    """Persist cadence overrides (seconds); unknown name -> ValueError."""
    for name, seconds in updates.items():
        if name not in INTERVAL_KEYS:
            raise ValueError(f"unknown interval '{name}'")
        session.merge(models.AppSetting(key=INTERVAL_PREFIX + name,
                                        value=str(_clamp_interval(seconds))))
    session.commit()
    return get_intervals(session)


def _clamp_interval(seconds: int) -> int:
    return max(INTERVAL_MIN, min(INTERVAL_MAX, int(seconds)))
