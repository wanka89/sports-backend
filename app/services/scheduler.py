"""Background collection scheduler.

Three cadences, all in seconds (from settings, overridable at runtime via
the admin "Расписание сбора" settings — stage 34):

* ``live``      — today's games, no standings. Keeps in-progress scores fresh.
* ``scheduled`` — today **and tomorrow's** games + standings refresh, so the
  frontend always has an upcoming calendar and up-to-date tables.
* ``history``   — yesterday's games, picking up final scores once matches end.

The loop is deliberately simple: one task, 1 s tick, passes run sequentially.
Rate limiting and 403/429 blocking live in the source/collector, so a
throttled provider is recorded once and every later pass short-circuits —
the scheduler itself needs no backoff logic.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import time

from app.config import get_settings
from app.db import get_session
from app.services import collector
from app.services.runtime_settings import (
    get_auto_collect,
    get_retention,
    get_scope,
    get_stored_intervals,
)

log = logging.getLogger(__name__)

#: pass names in run order; history uses a day in the past
PASSES = ("live", "scheduled", "history")


class CollectionScheduler:
    def __init__(self, *, tick_s: float = 1.0,
                 intervals: dict[str, float] | None = None):
        settings = get_settings()
        self._tick_s = tick_s
        self._intervals = intervals or {
            "live": settings.live_poll_seconds,
            "scheduled": settings.scheduled_poll_seconds,
            "history": settings.history_poll_seconds,
        }
        self._last_run: dict[str, float] = {}  # monotonic clock, -inf = never
        #: stage 34: operational on/off, refreshed from the DB every tick
        self._auto = True

    def _refresh_runtime(self) -> None:
        """Pick up the runtime auto switch and stored interval overrides.

        A broken DB read keeps the last known state instead of stopping
        passes — the scheduler must never die on a settings hiccup.
        """
        session = get_session()
        try:
            self._auto = get_auto_collect(session)
            self._intervals.update(get_stored_intervals(session))
        except Exception:
            log.exception("runtime settings read failed; keeping current schedule")
        finally:
            session.close()

    def due(self, now: float) -> list[str]:
        """Passes whose interval has elapsed at ``now`` (monotonic seconds)."""
        return [
            name for name in PASSES
            if now - self._last_run.get(name, -float("inf")) >= self._intervals.get(name, 0.0)
        ]

    async def _perform(self, name: str) -> None:
        # the product calendar is Moscow time (stage 27): during the
        # 00:00–02:59 MSK window a UTC "today" would ask the MSK-keyed day
        # feeds (MatchTV/Championat/...) for yesterday and skip the night.
        today = collector.moscow_today()
        if name == "live":
            days, wants_standings = [today], False
        elif name == "scheduled":
            days, wants_standings = [today, today + dt.timedelta(days=1)], True
        else:  # history
            days, wants_standings = [today - dt.timedelta(days=1)], False
        # the runtime scope can veto standings globally (admin "не надо таблиц")
        session = get_session()
        try:
            standings_on = get_scope(session)["collect_standings"]
        finally:
            session.close()
        standings = wants_standings and standings_on
        for day in days:
            summary = await collector.collect(day=day.isoformat(), standings=standings,
                                              label=name)
            log.info(
                "scheduler %s pass day=%s games=%d supplemented=%d standings=%d warnings=%d",
                name, day.isoformat(), summary["games_written"],
                summary.get("games_supplemented", 0),
                summary["standings_written"], len(summary["warnings"]),
            )
        # after the history pass: repair games stuck live on earlier days
        # (stage 26), then prune past the retention window
        if name == "history":
            session = get_session()
            try:
                repaired = await collector.repair_stale_live(session, today)
                if repaired:
                    log.info("scheduler history pass repaired %d stale live games", repaired)
                purged = collector.purge_old_games(session, get_retention(session))
                if purged:
                    log.info("scheduler history pass purged %d games past retention", purged)
            finally:
                session.close()

    async def _tick(self, now: float | None = None) -> list[str]:
        """Run every due pass; returns the pass names that fired. Testable core."""
        now = time.monotonic() if now is None else now
        # stage 34: the settings page can pause the schedule and retune the
        # cadences live; both are picked up before anything is due-checked
        self._refresh_runtime()
        if not self._auto:
            return []
        fired: list[str] = []
        for name in self.due(now):
            self._last_run[name] = now  # claim before the (slow) pass runs
            await self._perform(name)
            fired.append(name)
        return fired

    async def run(self) -> None:
        """The lifespan task: tick forever, never die on a bad pass."""
        while True:
            await asyncio.sleep(self._tick_s)
            try:
                await self._tick()
            except Exception:
                log.exception("collection pass failed")
