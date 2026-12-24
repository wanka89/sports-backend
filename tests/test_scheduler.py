"""Stage-4 tests: rate limiter, provider blocking, scheduler cadences."""
from __future__ import annotations

import datetime as dt
import time

import httpx
import pytest

from app.core import models
from app.core.sources import sportsru
from app.core.sources.base import RateLimiter, SourceBlockedError
from app.db import get_session
from app.services import collector
from app.services import scheduler as scheduler_mod


def _db_setup(tmp_path, monkeypatch):
    monkeypatch.setenv("SPORTS_DATABASE_URL", f"sqlite:///{tmp_path / 'sched.db'}")
    from app import config, db
    config.get_settings.cache_clear()
    db._engine = None
    db._SessionLocal = None
    session = get_session()
    models.Base.metadata.create_all(bind=db.get_engine())
    session.close()


async def test_rate_limiter_enforces_min_spacing():
    rl = RateLimiter(0.05)
    start = time.monotonic()
    for _ in range(3):
        await rl.wait()
    # first call passes instantly, the other two wait out the gaps
    assert time.monotonic() - start >= 0.09


def _source_with(handler) -> sportsru.SportsRuSource:
    sportsru._limiter = RateLimiter(0)  # politeness gap must not slow tests
    return sportsru.SportsRuSource(transport=httpx.MockTransport(handler))


async def test_http_403_raises_source_blocked():
    def handler(request):
        return httpx.Response(403, json={"errors": [{"message": "forbidden"}]})

    src = _source_with(handler)
    with pytest.raises(SourceBlockedError) as exc_info:
        await src._post("query { ping }", {})
    assert exc_info.value.status_code == 403


async def test_oversize_response_is_rejected(monkeypatch):
    def handler(request):
        return httpx.Response(200, json={"data": {"blob": "x" * 50_000}})

    from app import config
    monkeypatch.setenv("SPORTS_MAX_RESPONSE_BYTES", "1000")
    config.get_settings.cache_clear()
    src = _source_with(handler)
    try:
        with pytest.raises(RuntimeError, match="too large"):
            await src._post("query { ping }", {})
    finally:
        monkeypatch.delenv("SPORTS_MAX_RESPONSE_BYTES", raising=False)
        config.get_settings.cache_clear()


async def test_scheduler_runs_due_passes(tmp_path, monkeypatch):
    _db_setup(tmp_path, monkeypatch)  # stage 34: every tick reads runtime settings
    calls: list[tuple[str, bool, str]] = []

    async def fake_collect(day=None, standings=True, label="manual"):
        calls.append((day, standings, label))
        return {"day": day, "games_written": 0, "standings_written": 0,
                "games_supplemented": 0, "warnings": [], "leagues": []}

    monkeypatch.setattr(collector, "collect", fake_collect)
    # the history pass also prunes past the retention window — stub it out here
    purged = {"n": 0}

    def fake_purge(session, days):
        purged["n"] += 1
        return 0

    monkeypatch.setattr(collector, "purge_old_games", fake_purge)

    # stage 26: the history pass also repairs stale live games — stub it out too
    repaired = {"n": 0}

    async def fake_repair(session, today):
        repaired["n"] += 1
        return 0

    monkeypatch.setattr(collector, "repair_stale_live", fake_repair)
    sched = scheduler_mod.CollectionScheduler(
        intervals={"live": 10, "scheduled": 100, "history": 3600}
    )

    # first tick: everything is due
    fired = await sched._tick(1000.0)
    assert fired == ["live", "scheduled", "history"]
    assert len(calls) == 4  # live: today, scheduled: today+tomorrow, history: yesterday
    # stage 33: each pass names itself on the progress hub
    assert [c[2] for c in calls] == ["live", "scheduled", "scheduled", "history"]

    today = collector.moscow_today()  # stage 27: the scheduler runs on Moscow days
    days = {c[0] for c in calls}
    assert days == {
        today.isoformat(),
        (today + dt.timedelta(days=1)).isoformat(),
        (today - dt.timedelta(days=1)).isoformat(),
    }
    # standings refresh happens only on the scheduled pass (today + tomorrow)
    assert len([c for c in calls if c[1]]) == 2
    assert all(c[1] for c in calls if c[0] == (today + dt.timedelta(days=1)).isoformat())

    assert await sched._tick(1005.0) == []  # nothing due yet
    fired = await sched._tick(1011.0)
    assert fired == ["live"]  # only live crossed its 10 s interval
    assert purged["n"] == 1  # exactly one prune, on the history pass
    assert repaired["n"] == 1  # and exactly one stale-live repair, same pass


async def test_scheduler_auto_switch_pauses_and_resumes(tmp_path, monkeypatch):
    """stage 34: the runtime auto-collect switch stops the tick entirely."""
    _db_setup(tmp_path, monkeypatch)
    calls: list[str] = []

    async def fake_collect(day=None, standings=True, label="manual"):
        calls.append(label)
        return {"day": day, "games_written": 0, "standings_written": 0,
                "games_supplemented": 0, "warnings": [], "leagues": []}

    monkeypatch.setattr(collector, "collect", fake_collect)
    sched = scheduler_mod.CollectionScheduler(
        intervals={"live": 10, "scheduled": 100, "history": 3600}
    )

    from app.services import runtime_settings

    session = get_session()
    runtime_settings.set_auto_collect(session, False)
    session.close()

    assert await sched._tick(1000.0) == []  # paused: nothing is due-checked
    assert calls == []

    session = get_session()
    runtime_settings.set_auto_collect(session, True)
    session.close()

    # no catch-up storm: the tick simply resumes on the normal schedule
    assert await sched._tick(1001.0) == ["live", "scheduled", "history"]
    assert calls == ["live", "scheduled", "scheduled", "history"]


async def test_scheduler_interval_override_retunes_passes(tmp_path, monkeypatch):
    """stage 34: stored interval rows override the cadences on the next tick."""
    _db_setup(tmp_path, monkeypatch)

    async def fake_collect(day=None, standings=True, label="manual"):
        return {"day": day, "games_written": 0, "standings_written": 0,
                "games_supplemented": 0, "warnings": [], "leagues": []}

    monkeypatch.setattr(collector, "collect", fake_collect)
    sched = scheduler_mod.CollectionScheduler(
        intervals={"live": 10, "scheduled": 100, "history": 3600}
    )

    from app.services import runtime_settings

    # first tick establishes the baseline: everything runs, live last ran at 1000
    assert await sched._tick(1000.0) == ["live", "scheduled", "history"]

    # the admin stretches the live cadence to an hour; scheduled/history rows
    # stay untouched, so they keep the constructor values
    session = get_session()
    runtime_settings.set_intervals(session, {"live": 3600})
    session.close()

    # with the old 10 s cadence live would be due again well before 1100;
    # the 1 h override pushes it out, so nothing fires at 1005
    assert await sched._tick(1005.0) == []
    # live is out of the way, but the untouched scheduled pass still fires
    assert await sched._tick(1101.0) == ["scheduled"]


def test_moscow_today_rolls_at_msk_midnight():
    """stage 27: the product calendar flips at 00:00 MSK, not at UTC midnight —
    during 21:00–23:59 UTC (00:00–02:59 MSK next day) the passes must ask the
    MSK-keyed feeds for the *new* Moscow day."""
    late_utc = dt.datetime(2026, 12, 22, 22, 30, tzinfo=dt.UTC)
    assert collector.moscow_today(late_utc) == dt.date(2026, 12, 23)
    early_utc = dt.datetime(2026, 12, 22, 10, 0, tzinfo=dt.UTC)
    assert collector.moscow_today(early_utc) == dt.date(2026, 12, 22)


async def test_blocked_error_records_one_hour_block(tmp_path, monkeypatch):
    _db_setup(tmp_path, monkeypatch)

    class BlockedSource:
        name = "sportsru"

        def supports(self, league_id: str) -> bool:
            return True

        async def fetch(self, leagues, day):
            raise SourceBlockedError(429, "sportsru")

        async def fetch_standings(self, league_id):
            return None

    monkeypatch.setattr(collector, "get_sources", lambda: [BlockedSource()])
    summary = await collector.collect(day="2026-12-16")

    assert summary["games_written"] == 0
    assert summary["standings_written"] == 0
    assert any("blocked" in w for w in summary["warnings"])

    session = get_session()
    state = session.get(models.SourceState, "sportsru")
    assert state is not None
    # the 403/429 rule: blocked at least one hour into the future
    assert state.blocked_until_ms > int((dt.datetime.now(dt.UTC) + dt.timedelta(minutes=59)).timestamp() * 1000)
    session.close()


async def test_collect_skips_while_blocked(tmp_path, monkeypatch):
    _db_setup(tmp_path, monkeypatch)

    called = False

    class FakeSource:
        name = "sportsru"

        def supports(self, league_id: str) -> bool:
            return True

        async def fetch(self, leagues, day):
            nonlocal called
            called = True
            raise AssertionError("must not run while blocked")

        async def fetch_standings(self, league_id):
            return None

    monkeypatch.setattr(collector, "get_sources", lambda: [FakeSource()])

    session = get_session()
    session.add(models.SourceState(
        provider="sportsru",
        blocked_until_ms=int((dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)).timestamp() * 1000),
    ))
    session.commit()
    session.close()

    summary = await collector.collect(day="2026-12-16")
    assert called is False
    assert summary["games_written"] == 0
    assert any("blocked" in w for w in summary["warnings"])
