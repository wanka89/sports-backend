"""Round-trip test: a fake SourceResult -> persist -> query via the API."""
from __future__ import annotations

import asyncio
import datetime as dt
import time

import pytest
from fastapi.testclient import TestClient

from app.collect import persist, persist_standings, persist_transfers
from app.core import models
from app.core.sources.base import (
    GameRecord,
    SideRecord,
    SourceResult,
    StandingRow,
    StandingTable,
    TransferRecord,
)
from app.db import get_session
from app.main import app


def _ms(day: int, hour: int = 0) -> int:
    d = dt.datetime(2026, 12, day, hour, tzinfo=dt.UTC)
    return int(d.timestamp() * 1000)


def _sample_result() -> SourceResult:
    return SourceResult(
        provider="sportsru",
        games=[
            GameRecord(
                id="sportsru:soccer:9001",
                league_id="soccer/rus.1",
                source="sportsru",
                start_ms=_ms(16, 18),
                state="live",
                status_text="67'",
                home=SideRecord(provider="sportsru", provider_id="zenit", name="Зенит", score="2", winner=True),
                away=SideRecord(provider="sportsru", provider_id="cska", name="ЦСКА", score="1"),
            )
        ],
        clubs=[],
    )


def test_persist_and_serve(tmp_path, monkeypatch):
    # Point the app at a throwaway SQLite file.
    monkeypatch.setenv("SPORTS_DATABASE_URL", "sqlite:///" + str(tmp_path / "t.db"))
    from app import config
    config.get_settings.cache_clear()
    from app import db
    db._engine = None
    db._SessionLocal = None

    session = get_session()
    models.Base.metadata.create_all(bind=db.get_engine())
    written = persist(session, _sample_result())
    assert written == 1
    session.close()

    with TestClient(app) as client:
        games = client.get("/leagues/games?league_id=soccer/rus.1&date=2026-12-16").json()
        assert len(games) == 1
        g = games[0]
        assert g["state"] == "live"
        assert g["home"]["score"] == "2"
        assert g["away"]["score"] == "1"
        assert g["winner"] == "home"
        assert g["league_name"] == "Russian Premier League"  # default lang=en (stage 16b)
        ru = client.get("/leagues/games", params={"league_id": "soccer/rus.1", "date": "2026-12-16", "lang": "ru"}).json()[0]
        assert ru["league_name"] == "Российская Премьер-лига"

        clubs = client.get("/clubs").json()
        # two clubs created from the two sides, canonical sport/slug ids
        assert len(clubs) == 2
        names = {c["name"] for c in clubs}
        assert names == {"Зенит", "ЦСКА"}
        assert {c["id"] for c in clubs} == {"soccer/zenit", "soccer/cska"}
        # the id contains a slash — the path-converter route must serve it
        one = client.get("/clubs/soccer/zenit").json()
        assert one["id"] == "soccer/zenit" and one["name"] == "Зенит"


def test_persist_never_regresses_known_score_to_null(tmp_path, monkeypatch):
    """stage 26 follow-up: a lagging owner feed must not wipe a stored score.

    MatchTV keeps started games at ``live`` with ``score: null`` for hours;
    once a score is known (own feed or supplement), a later pass whose feed
    still lags must not regress the row back to a null score. A fresh
    ``pre`` row may still clear it legitimately (postponement/reschedule).
    """
    monkeypatch.setenv("SPORTS_DATABASE_URL", "sqlite:///" + str(tmp_path / "t.db"))
    from app import config
    config.get_settings.cache_clear()
    from app import db
    db._engine = None
    db._SessionLocal = None

    session = get_session()
    models.Base.metadata.create_all(bind=db.get_engine())
    persist(session, _sample_result())  # live, 2:1 known

    def lagging(state: str) -> SourceResult:
        return SourceResult(
            provider="sportsru",
            games=[GameRecord(
                id="sportsru:soccer:9001", league_id="soccer/rus.1", source="sportsru",
                start_ms=_ms(16, 18), state=state, status_text=None,
                home=SideRecord(provider="sportsru", provider_id="zenit", name="Зенит"),
                away=SideRecord(provider="sportsru", provider_id="cska", name="ЦСКА"),
            )],
            clubs=[],
        )

    persist(session, lagging("live"))  # owner feed regressed to null scores
    session.expire_all()
    row = session.get(models.Game, "sportsru:soccer:9001")
    assert row.home_score == "2" and row.away_score == "1", \
        "a lagging started-game row keeps the known score"

    persist(session, lagging("pre"))  # reschedule legitimately clears it
    session.expire_all()
    row = session.get(models.Game, "sportsru:soccer:9001")
    assert row.state == "pre"
    assert row.home_score is None and row.away_score is None
    session.close()


def _standings_table(season: str) -> StandingTable:
    return StandingTable(
        league_id="soccer/rus.1",
        season=season,
        rows=[
            StandingRow(provider="sportsru", league_id="soccer/rus.1", season=season,
                        provider_id="zenit", name="Зенит", position=1,
                        played=17, won=12, drawn=3, lost=2, points=39,
                        goals_for=34, goals_against=15),
            StandingRow(provider="sportsru", league_id="soccer/rus.1", season=season,
                        provider_id="cska", name="ЦСКА", position=2,
                        played=17, won=9, drawn=5, lost=3, points=32,
                        goals_for=25, goals_against=18),
        ],
    )


def test_standings_persist_and_serve(tmp_path, monkeypatch):
    monkeypatch.setenv("SPORTS_DATABASE_URL", "sqlite:///" + str(tmp_path / "s.db"))
    from app import config
    config.get_settings.cache_clear()
    from app import db
    db._engine = None
    db._SessionLocal = None

    session = get_session()
    models.Base.metadata.create_all(bind=db.get_engine())
    persist(session, _sample_result())  # creates the zenit/cska clubs
    written = persist_standings(session, _standings_table("2026/2027"))
    assert written == 2

    # idempotent: re-persisting the same season replaces, never duplicates
    persist_standings(session, _standings_table("2026/2027"))
    assert session.query(models.Standing).count() == 2
    # a second season coexists with the first
    persist_standings(session, _standings_table("2025/2026"))
    assert session.query(models.Standing).count() == 4
    session.close()

    with TestClient(app) as client:
        rows = client.get("/leagues/standings", params={"league_id": "soccer/rus.1"}).json()
        # empty season -> latest ("2026/2027" > "2025/2026")
        assert len(rows) == 2
        assert rows[0]["club_name"] == "Зенит"
        assert rows[0]["position"] == 1
        assert rows[0]["goals_for"] == 34
        assert rows[0]["goals_against"] == 15
        assert rows[0]["club_id"] == "soccer/zenit"  # same club as the games pass
        assert all(r["season"] == "2026/2027" for r in rows)

        old = client.get("/leagues/standings",
                         params={"league_id": "soccer/rus.1", "season": "2025/2026"}).json()
        assert len(old) == 2

        # unknown league -> 404, no data -> empty list
        assert client.get("/leagues/standings", params={"league_id": "soccer/nope"}).status_code == 404
        empty = client.get("/leagues/standings", params={"league_id": "soccer/ger.1"}).json()
        assert empty == []


def _tennis_table(season: str, table_key: str) -> StandingTable:
    """Stage 24: a tennis ranking table — position + points, no И/В/П."""
    def row(pos: int, prev: int | None, pid: str, name: str, points: int) -> StandingRow:
        return StandingRow(provider="espn", league_id="tennis/atp", season=season,
                           provider_id=pid, name=name, position=pos,
                           points=points, table_key=table_key, previous_position=prev)

    return StandingTable(
        league_id="tennis/atp",
        season=season,
        rows=[row(1, 3, "2375", "Alexander Zverev", 10350),
              row(2, 2, "3163", "Jannik Sinner", 7950),
              row(3, 5, "9802", "Carlos Alcaraz", 7600)],
    )


def test_tennis_rankings_round_trip(tmp_path, monkeypatch):
    """Stage 24: table_key + previous_position survive persist -> API, and
    persisting one table never wipes another table of the same league."""
    monkeypatch.setenv("SPORTS_DATABASE_URL", "sqlite:///" + str(tmp_path / "t.db"))
    from app import config
    config.get_settings.cache_clear()
    from app import db
    db._engine = None
    db._SessionLocal = None

    session = get_session()
    models.Base.metadata.create_all(bind=db.get_engine())
    assert persist_standings(session, _tennis_table("2026", "singles")) == 3
    # idempotent re-persist
    persist_standings(session, _tennis_table("2026", "singles"))
    # a (future) doubles table coexists with singles
    assert persist_standings(session, _tennis_table("2026", "doubles")) == 3
    assert session.query(models.Standing).count() == 6
    # ...and updating singles leaves the doubles rows in place
    persist_standings(session, _tennis_table("2026", "singles"))
    assert session.query(models.Standing).count() == 6
    session.close()

    with TestClient(app) as client:
        rows = client.get("/leagues/standings", params={"league_id": "tennis/atp"}).json()
        assert len(rows) == 6
        assert all(r["table"] in ("singles", "doubles") for r in rows)
        singles = [r for r in rows if r["table"] == "singles"]
        assert len(singles) == 3
        top = singles[0]
        assert top["club_name"] == "Alexander Zverev"
        assert top["points"] == 10350
        assert top["previous_position"] == 3
        assert top["played"] == 0  # ranking rows carry no match stats

        # the table filter narrows to one table
        only = client.get("/leagues/standings",
                          params={"league_id": "tennis/atp", "table": "doubles"}).json()
        assert len(only) == 3
        assert all(r["table"] == "doubles" for r in only)


def test_init_db_migrates_legacy_standings_table(tmp_path, monkeypatch):
    """Stage 24: a pre-table_key standings table is rebuilt, not patched in place."""
    path = tmp_path / "legacy.db"
    monkeypatch.setenv("SPORTS_DATABASE_URL", "sqlite:///" + str(path))
    from app import config
    config.get_settings.cache_clear()
    # emulate an old database: standings without table_key/previous_position
    from sqlalchemy import create_engine

    from app import db
    legacy = create_engine(f"sqlite:///{path}")
    with legacy.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE standings (id INTEGER PRIMARY KEY, league_id TEXT, "
            "season TEXT, club_id TEXT, position INTEGER, updated_ms INTEGER)")
        conn.exec_driver_sql("INSERT INTO standings VALUES (1, 'soccer/rus.1', '2025/2026', 'x', 1, 0)")
    legacy.dispose()

    db._engine = None
    db._SessionLocal = None
    db.init_db()  # drops the stale standings table and rebuilds it
    from sqlalchemy import inspect as sa_inspect
    session = get_session()
    cols = {c["name"] for c in sa_inspect(db.get_engine()).get_columns("standings")}
    assert {"table_key", "previous_position"} <= cols
    assert session.query(models.Standing).count() == 0  # derived data, repopulated next pass
    session.close()


def _db_setup(tmp_path, monkeypatch):
    monkeypatch.setenv("SPORTS_DATABASE_URL", "sqlite:///" + str(tmp_path / "m.db"))
    from app import config
    config.get_settings.cache_clear()
    from app import db
    db._engine = None
    db._SessionLocal = None
    session = get_session()
    models.Base.metadata.create_all(bind=db.get_engine())
    return session


def _khl_result(provider: str, home_id: str, away_id: str,
                home_name: str, away_name: str) -> SourceResult:
    return SourceResult(
        provider=provider,
        games=[
            GameRecord(
                id=f"{provider}:hockey:1",
                league_id="hockey/khl",
                source=provider,
                start_ms=_ms(16),
                state="post",
                home=SideRecord(provider=provider, provider_id=home_id, name=home_name, score="3"),
                away=SideRecord(provider=provider, provider_id=away_id, name=away_name, score="2"),
            )
        ],
    )


def test_cross_provider_club_merge(tmp_path, monkeypatch):
    """Same club from two providers -> one club row with two identities."""
    session = _db_setup(tmp_path, monkeypatch)

    persist(session, _khl_result("championat", "2502", "2531", "Ак Барс", "Торпедо"))
    # sportsru fallback pass: same clubs, other provider ids, decorative quotes
    persist(session, _khl_result("sportsru", "692", "1024", "«Ак Барс»", "Торпедо"))

    clubs = session.query(models.Club).all()
    assert len(clubs) == 2  # not 4 — each club merged across providers
    ak_bars = session.get(models.Club, "hockey/ak-bars")
    assert ak_bars is not None  # canonical sport/slug key (stage 20a)
    assert len(ak_bars.identities) == 2
    assert {i.provider for i in ak_bars.identities} == {"championat", "sportsru"}
    # the sportsru game points at the club championat created first
    g = session.get(models.Game, "sportsru:hockey:1")
    assert g.home_club_id == "hockey/ak-bars"
    assert g.away_club_id == "hockey/torpedo"
    # re-running the championat pass changes nothing (idempotent merge)
    persist(session, _khl_result("championat", "2502", "2531", "Ак Барс", "Торпедо"))
    assert session.query(models.Club).count() == 2
    session.close()


def _espn_bruins_result(provider_id: str = "1") -> SourceResult:
    return SourceResult(
        provider="espn",
        games=[GameRecord(
            id=f"espn:hockey:{provider_id}", league_id="hockey/nhl", source="espn",
            start_ms=_ms(16), state="post",
            home=SideRecord(provider="espn", provider_id=provider_id, name="Boston Bruins",
                            name_ru="Бостон Брус", score="2"),
            away=SideRecord(provider="espn", provider_id="2", name="New York Rangers", score="1"),
        )],
    )


def test_cross_language_alias_merge(tmp_path, monkeypatch):
    """ESPN creates the club with name_ru; the RU feed lands on it via alias."""
    session = _db_setup(tmp_path, monkeypatch)

    persist(session, _espn_bruins_result())
    club = session.get(models.Club, "hockey/boston-bruins")
    assert club is not None
    # the name variants got registered as aliases
    aliases = {a.alias for a in club.aliases}
    assert aliases == {"boston bruins", "бостон брус"}
    langs = {a.alias: a.lang for a in club.aliases}
    assert langs == {"boston bruins": "en", "бостон брус": "ru"}

    # championat writes the club in Russian with its own provider id
    persist(session, SourceResult(
        provider="championat",
        games=[GameRecord(
            id="championat:hockey:77", league_id="hockey/khl", source="championat",
            start_ms=_ms(16), state="post",
            home=SideRecord(provider="championat", provider_id="111", name="Бостон Брус", score="3"),
            away=SideRecord(provider="championat", provider_id="222", name="Торпедо", score="1"),
        )],
    ))
    # Bruins merged via alias; Rangers (espn) and Торпедо (new) persist
    assert session.query(models.Club).count() == 3
    bruins = session.get(models.Club, "hockey/boston-bruins")
    assert len(bruins.identities) == 2
    assert {i.provider for i in bruins.identities} == {"espn", "championat"}
    g = session.get(models.Game, "championat:hockey:77")
    assert g.home_club_id == "hockey/boston-bruins"  # RU name hit the ru alias
    aliases_before = session.query(models.ClubAlias).count()

    # a third feed, same names, yet another ids: alias hits again, no churn
    persist(session, SourceResult(
        provider="sportsru",
        games=[GameRecord(
            id="sportsru:hockey:9", league_id="hockey/khl", source="sportsru",
            start_ms=_ms(16), state="post",
            home=SideRecord(provider="sportsru", provider_id="500", name="«Бостон Брус»", score="2"),
            away=SideRecord(provider="sportsru", provider_id="501", name="Торпедо", score="2"),
        )],
    ))
    assert session.query(models.Club).count() == 3
    # expire_on_commit=False keeps the in-memory relationship stale — query the
    # table directly for the third provider's attachment
    provs = {i.provider for i in session.query(models.ClubIdentity).filter_by(club_id="hockey/boston-bruins").all()}
    assert provs == {"espn", "championat", "sportsru"}
    assert session.query(models.ClubAlias).count() == aliases_before  # aliases stable
    session.close()


def test_slug_collision_gets_suffix(tmp_path, monkeypatch):
    """Two soccer clubs slugging to the same key -> the second gets ``-2``.

    «Арсенал» (championat) and "Arsenal" (ESPN) normalise differently and no
    alias links them yet — the language dictionaries land in stage 20b; until
    then the keys must at least not collide.
    """
    session = _db_setup(tmp_path, monkeypatch)

    persist(session, SourceResult(
        provider="espn",
        games=[GameRecord(
            id="espn:soccer:1", league_id="soccer/rus.1", source="espn",
            start_ms=_ms(16), state="post",
            home=SideRecord(provider="espn", provider_id="a1", name="Arsenal"),
            away=SideRecord(provider="espn", provider_id="a2", name="Chelsea"),
        )],
    ))
    persist(session, SourceResult(
        provider="championat",
        games=[GameRecord(
            id="championat:soccer:2", league_id="soccer/rus.1", source="championat",
            start_ms=_ms(16), state="post",
            home=SideRecord(provider="championat", provider_id="11", name="Арсенал"),
            away=SideRecord(provider="championat", provider_id="12", name="Челси"),
        )],
    ))
    clubs = {c.id for c in session.query(models.Club).all()}
    # «Арсенал» transliterates to "arsenal" — the ESPN club's key; the
    # collision forces the ``-2`` suffix (Челси -> chelsi, no collision there)
    assert clubs == {"soccer/arsenal", "soccer/arsenal-2", "soccer/chelsea", "soccer/chelsi"}
    session.close()


def test_same_name_different_sport_stays_split(tmp_path, monkeypatch):
    """«Зенит» in soccer and in basketball are different clubs."""
    session = _db_setup(tmp_path, monkeypatch)

    soccer = SourceResult(
        provider="sportsru",
        games=[GameRecord(
            id="sportsru:soccer:1", league_id="soccer/rus.1", source="sportsru",
            start_ms=_ms(16), state="post",
            home=SideRecord(provider="sportsru", provider_id="zenit", name="Зенит"),
            away=SideRecord(provider="sportsru", provider_id="cska", name="ЦСКА"),
        )],
    )
    basketball = SourceResult(
        provider="championat",
        games=[GameRecord(
            id="championat:basketball:1", league_id="basketball/nba", source="championat",
            start_ms=_ms(16), state="post",
            home=SideRecord(provider="championat", provider_id="zenit", name="Зенит"),
            away=SideRecord(provider="championat", provider_id="cska", name="ЦСКА"),
        )],
    )
    persist(session, soccer)
    persist(session, basketball)

    clubs = session.query(models.Club).all()
    assert len(clubs) == 4  # sport scope keeps soccer/basketball «Зенит» apart
    sports = {c.sport for c in clubs}
    assert sports == {"soccer", "basketball"}
    session.close()


def test_purge_respects_retention(tmp_path, monkeypatch):
    """Games older than the retention window are deleted, newer ones stay."""
    session = _db_setup(tmp_path, monkeypatch)
    now_ms = int(dt.datetime.now(dt.UTC).timestamp() * 1000)
    day_ms = 86_400_000
    # three finished games: 30 days old, 14 days + 1 h old, yesterday
    old_ms = now_ms - 30 * day_ms
    edge_ms = now_ms - (14 * day_ms + 3_600_000)
    recent_ms = now_ms - day_ms
    for gid, start in (("a", old_ms), ("b", edge_ms), ("c", recent_ms)):
        session.add(models.Game(
            id=f"championat:hockey:{gid}", league_id="hockey/khl", source="championat",
            start_ms=start, state="post", title=f"Game {gid}",
        ))
    session.commit()

    from app.services import collector
    deleted = collector.purge_old_games(session, 14)
    assert deleted == 2  # the 30-day and the 14-day+1h games go, yesterday stays

    left = {g.id for g in session.query(models.Game).all()}
    assert left == {"championat:hockey:c"}
    session.close()


def test_admin_collect_endpoint(tmp_path, monkeypatch):
    """POST /admin/collect with a stubbed source: games + tables land in the DB."""
    monkeypatch.setenv("SPORTS_DATABASE_URL", "sqlite:///" + str(tmp_path / "a.db"))
    from app import config
    config.get_settings.cache_clear()
    from app import db
    db._engine = None
    db._SessionLocal = None
    from app.services import collector

    class FakeSource:
        name = "sportsru"

        def supports(self, league_id: str) -> bool:
            return league_id == "soccer/rus.1"

        async def fetch(self, leagues, day):
            return _sample_result()

        async def fetch_standings(self, league_id):
            return _standings_table("2026/2027")

    monkeypatch.setattr(collector, "get_sources", lambda: [FakeSource()])

    with TestClient(app) as client:
        resp = client.post("/admin/collect", params={"day": "2026-12-16"})
        assert resp.status_code == 200
        summary = resp.json()
        assert summary["games_written"] == 1
        assert summary["standings_written"] == 2
        assert summary["warnings"] == []

        games = client.get("/leagues/games?league_id=soccer/rus.1&date=2026-12-16").json()
        assert len(games) == 1
        rows = client.get("/leagues/standings", params={"league_id": "soccer/rus.1"}).json()
        assert len(rows) == 2

        # source state got bookkeeping
        state = get_session().query(models.SourceState).one()
        assert state.provider == "sportsru"
        assert state.last_error is None
        assert state.last_ok_ms > 0


# ------------------------------------------------------- progress hub (stage 33)


async def test_collect_announces_progress(tmp_path, monkeypatch):
    """collect() narrates its pass on the progress hub: begin → per-source
    timings → done with the summary; the total counts only the assigned
    providers plus the transfers step when one is planned."""
    monkeypatch.setenv("SPORTS_DATABASE_URL", "sqlite:///" + str(tmp_path / "pr.db"))
    from app import config
    config.get_settings.cache_clear()
    from app import db
    db._engine = None
    db._SessionLocal = None
    from app.services import collector
    from app.services.progress import progress

    class FakeSource:
        name = "sportsru"

        def supports(self, league_id: str) -> bool:
            return league_id == "soccer/rus.1"

        async def fetch(self, leagues, day):
            return _sample_result()

        async def fetch_standings(self, league_id):
            return _standings_table("2026/2027")

    monkeypatch.setattr(collector, "get_sources", lambda: [FakeSource()])
    session = get_session()
    models.Base.metadata.create_all(bind=db.get_engine())
    session.close()
    progress.reset()
    try:
        summary = await collector.collect(day="2026-12-16", standings=True,
                                          label="manual")
        events = list(progress.recent)
        assert next(e["type"] for e in events) == "begin"
        assert events[-1]["type"] == "done"
        begin = events[0]
        assert begin["label"] == "manual"
        assert begin["day"] == "2026-12-16"
        # FakeSource has no fetch_transfers, so the transfers step is not planned
        assert begin["total"] == 1
        done_events = [e for e in events if e["type"] == "source_done"]
        assert len(done_events) == 1
        assert done_events[0]["name"] == "sportsru"
        assert done_events[0]["ms"] >= 0
        assert done_events[0]["step"] == 1
        assert events[-1]["label"] == "manual"
        assert events[-1]["summary"]["games_written"] == summary["games_written"]
        assert progress.snapshot()["active"] is False
    finally:
        progress.reset()


class _SleepySource:
    """Fake source owning one league; sleeps, fails, or returns a canned
    result — building block for the stage-35 parallel-pass tests."""

    def __init__(self, name: str, league: str, *, delay: float = 0.0,
                 error: Exception | None = None,
                 result: SourceResult | None = None):
        self.name = name
        self._league = league
        self._delay = delay
        self._error = error
        self._result = result

    def supports(self, league_id: str) -> bool:
        return league_id == self._league

    async def fetch(self, leagues, day):
        await asyncio.sleep(self._delay)
        if self._error is not None:
            raise self._error
        return self._result or SourceResult(provider=self.name, games=[])

    async def fetch_standings(self, league_id):
        return None


def _stage35_env(tmp_path, monkeypatch, sources):
    """Throwaway DB + fake source list + fresh progress hub.

    Returns the ``(collector, progress)`` modules to drive/assert against.
    """
    monkeypatch.setenv("SPORTS_DATABASE_URL", "sqlite:///" + str(tmp_path / "par.db"))
    from app import config
    config.get_settings.cache_clear()
    from app import db
    db._engine = None
    db._SessionLocal = None
    from app.services import collector
    from app.services.progress import progress
    monkeypatch.setattr(collector, "get_sources", lambda: sources)
    session = get_session()
    models.Base.metadata.create_all(bind=db.get_engine())
    session.close()
    progress.reset()
    return collector, progress


async def test_collect_providers_run_in_parallel(tmp_path, monkeypatch):
    """Stage 35: providers within one pass run concurrently — the wall time
    is the slowest provider, not the sum (two 0.4 s sources finish in ~0.4 s;
    the old sequential loop needed ~0.8 s)."""
    sources = [
        _SleepySource("sportsru", "hockey/nhl", delay=0.4),
        _SleepySource("championat", "soccer/rus.1", delay=0.4),
    ]
    collector, progress = _stage35_env(tmp_path, monkeypatch, sources)
    try:
        t0 = time.monotonic()
        summary = await collector.collect(day="2026-12-16", standings=False)
        elapsed = time.monotonic() - t0
        assert elapsed < 0.7, f"providers ran sequentially ({elapsed:.2f}s ≥ 0.8s expected)"
        assert elapsed >= 0.35, "a pass faster than its own slowest source is suspicious"
        assert summary["games_written"] == 0
        assert progress.snapshot()["active"] is False
    finally:
        progress.reset()


async def test_collect_merges_warnings_in_pool_order(tmp_path, monkeypatch):
    """Stage 35: results merge deterministically — the summary lists the
    warnings in ``_SOURCE_POOL`` order even when the pool-earlier provider
    finishes last (sportsru fails slowly, championat fails fast)."""
    slow = _SleepySource("sportsru", "hockey/nhl", delay=0.25,
                         error=RuntimeError("slow-boom"))
    fast = _SleepySource("championat", "soccer/rus.1",
                         error=RuntimeError("fast-boom"))
    collector, progress = _stage35_env(tmp_path, monkeypatch, [slow, fast])
    try:
        summary = await collector.collect(day="2026-12-16", standings=False)
        slow_at = next(i for i, w in enumerate(summary["warnings"]) if "slow-boom" in w)
        fast_at = next(i for i, w in enumerate(summary["warnings"]) if "fast-boom" in w)
        assert slow_at < fast_at, "warnings must merge in pool order, not completion order"
        events = list(progress.recent)
        assert events[-1]["type"] == "done"
    finally:
        progress.reset()


async def test_collect_provider_crash_is_isolated(tmp_path, monkeypatch):
    """Stage 35 (deliberate change vs. the sequential loop): a provider
    raising mid-pass costs only its own slice — a warning in the summary —
    while the other providers still finish and the pass closes 'done'."""
    broken = _SleepySource("championat", "soccer/rus.1", error=RuntimeError("boom"))
    good = _SleepySource(
        "sportsru", "hockey/khl",
        result=_khl_result("sportsru", "1", "2", "Ак Барс", "Трактор"))
    collector, progress = _stage35_env(tmp_path, monkeypatch, [broken, good])
    try:
        summary = await collector.collect(day="2026-12-16", standings=False)
        assert summary["games_written"] == 1, "the healthy provider must still persist"
        assert any("boom" in w for w in summary["warnings"])
        events = list(progress.recent)
        assert events[-1]["type"] == "done"
        assert progress.snapshot()["active"] is False
    finally:
        progress.reset()


async def test_collect_reports_crash_on_hub(tmp_path, monkeypatch):
    """A failure *outside* the provider loop (here: the club-enrichment step)
    still closes the pass as an error event and re-raises — the hub must not
    stay 'active' after a crash. Since stage 35 a broken *provider* no longer
    sinks the pass (test_collect_provider_crash_is_isolated)."""
    good = _SleepySource(
        "sportsru", "hockey/khl",
        result=_khl_result("sportsru", "1", "2", "Ак Барс", "Трактор"))
    collector, progress = _stage35_env(tmp_path, monkeypatch, [good])

    def boom(_session):
        raise RuntimeError("boom")

    monkeypatch.setattr(collector.club_lang, "enrich_clubs", boom)
    try:
        with pytest.raises(RuntimeError, match="boom"):
            await collector.collect(day="2026-12-16", standings=False)
        events = list(progress.recent)
        assert events[-1]["type"] == "error"
        assert "boom" in events[-1]["error"]
        assert progress.snapshot()["active"] is False
    finally:
        progress.reset()


def test_admin_progress_and_stream_endpoints(tmp_path, monkeypatch):
    """GET /admin/collect/progress answers a state snapshot; GET
    /admin/collect/stream is an SSE response whose first frame is the state."""
    monkeypatch.setenv("SPORTS_DATABASE_URL", "sqlite:///" + str(tmp_path / "ad.db"))
    from app import config
    config.get_settings.cache_clear()
    from app import db
    db._engine = None
    db._SessionLocal = None
    from app.services.progress import progress

    progress.reset()
    try:
        with TestClient(app) as client:
            resp = client.get("/admin/collect/progress")
            assert resp.status_code == 200
            body = resp.json()
            assert body["type"] == "state"
            assert body["active"] is False

            with client.stream("GET", "/admin/collect/stream") as stream:
                assert stream.status_code == 200
                assert stream.headers["content-type"].startswith("text/event-stream")
                assert stream.headers["x-accel-buffering"] == "no"
                first = next(stream.iter_text())
                assert first.startswith("event: state\n")
                # the payload must carry its own type: the UI reducer switches
                # on ev.type, and a typeless snapshot silently fails to repaint
                # the panel when a viewer returns to the view mid-pass
                assert '"type": "state"' in first
                assert '"active": false' in first
    finally:
        progress.reset()


# ------------------------------------------------------------- transfers (stage 32)


def _transfer(rec_id: str, *, date_ms: int, league_id: str | None = None,
              type_: str = "TRANSFER", value: tuple[int, str] | None = None,
              team_from: tuple[str, str] | None = None,
              team_to: tuple[str, str] | None = ("fc_x", "Клуб X")) -> TransferRecord:
    amount, currency = value or (None, None)
    tf_id, tf_name = team_from or (None, None)
    tt_id, tt_name = team_to or (None, None)
    return TransferRecord(
        id=rec_id, source="sportsru", type=type_, date_ms=date_ms,
        player_id=f"p_{rec_id}", player_name=f"Игрок {rec_id}", age=21,
        team_from_id=tf_id, team_from_name=tf_name,
        team_to_id=tt_id, team_to_name=tt_name,
        value_amount=amount, value_currency=currency, league_id=league_id,
    )


def test_transfers_persist_and_serve(tmp_path, monkeypatch):
    """persist_transfers upserts by id; GET /transfers filters and orders."""
    session = _db_setup(tmp_path, monkeypatch)

    records = [
        _transfer("sportsru:1", date_ms=_ms(20), league_id="soccer/rus.1",
                  value=(700000, "EUR"), team_from=("pfk_y", "Динамо")),
        _transfer("sportsru:2", date_ms=_ms(22), type_="LOAN",
                  team_from=("waterford", "Уотерфорд")),
        _transfer("sportsru:3", date_ms=_ms(21), team_from=None),  # null teamFrom
    ]
    assert persist_transfers(session, records) == 3
    # idempotent upsert: same ids update in place, no duplicates
    assert persist_transfers(session, records) == 3
    assert session.query(models.Transfer).count() == 3
    session.close()

    with TestClient(app) as client:
        # newest first (date_ms desc): 22, 21, 20
        rows = client.get("/transfers").json()
        assert [r["id"] for r in rows] == ["sportsru:2", "sportsru:3", "sportsru:1"]
        top = rows[0]
        assert top["type"] == "LOAN"
        assert top["team_from_name"] == "Уотерфорд"
        assert top["league_id"] is None  # global-feed row keeps null league

        # league filter: only the RPL row
        rpl = client.get("/transfers", params={"league_id": "soccer/rus.1"}).json()
        assert [r["id"] for r in rpl] == ["sportsru:1"]
        assert rpl[0]["value_amount"] == 700000 and rpl[0]["value_currency"] == "EUR"

        # type filter is case-insensitive
        loan = client.get("/transfers", params={"type": "loan"}).json()
        assert [r["id"] for r in loan] == ["sportsru:2"]

        # limit caps rows (newest first)
        assert len(client.get("/transfers", params={"limit": 2}).json()) == 2

        # unknown league -> 404, not 500
        assert client.get("/transfers", params={"league_id": "soccer/nope"}).status_code == 404


def test_transfers_batch_dedupes_same_id(tmp_path, monkeypatch):
    """One batch may carry the same transfer twice (global + league feed)."""
    session = _db_setup(tmp_path, monkeypatch)

    # the global-stream copy has no league; the league-filtered copy carries
    # the link — session.get cannot see the pending first insert, so without
    # dedupe the batch would hit UNIQUE constraint failed: transfers.id
    records = [
        _transfer("sportsru:1", date_ms=_ms(20)),
        _transfer("sportsru:1", date_ms=_ms(20), league_id="soccer/rus.1",
                  value=(700000, "EUR")),
    ]
    assert persist_transfers(session, records) == 1
    assert session.query(models.Transfer).count() == 1
    row = session.query(models.Transfer).one()
    assert row.league_id == "soccer/rus.1"  # last copy (league feed) wins

    # a league-less re-fetch must not wipe the known league link
    assert persist_transfers(session, [_transfer("sportsru:1", date_ms=_ms(20))]) == 1
    assert session.query(models.Transfer).one().league_id == "soccer/rus.1"
    session.close()


def test_admin_collect_transfers_step(tmp_path, monkeypatch):
    """POST /admin/collect runs the transfers step when sportsru has the feed."""
    monkeypatch.setenv("SPORTS_DATABASE_URL", "sqlite:///" + str(tmp_path / "tr.db"))
    from app import config
    config.get_settings.cache_clear()
    from app import db
    db._engine = None
    db._SessionLocal = None
    from app.services import collector

    seen_leagues: list[list[str]] = []

    class FakeSource:
        name = "sportsru"

        def supports(self, league_id: str) -> bool:
            return league_id == "soccer/rus.1"

        async def fetch(self, leagues, day):
            return SourceResult(provider="sportsru")

        async def fetch_standings(self, league_id):
            return StandingTable(league_id=league_id, season="2026/2027", rows=[])

        async def fetch_transfers(self, leagues):
            seen_leagues.append(leagues)
            return SourceResult(
                provider="sportsru",
                transfers=[_transfer("sportsru:777", date_ms=_ms(22),
                                     league_id="soccer/rus.1")],
            )

    monkeypatch.setattr(collector, "get_sources", lambda: [FakeSource()])

    with TestClient(app) as client:
        summary = client.post("/admin/collect", params={"day": "2026-12-16"}).json()
        assert summary["transfers_written"] == 1
        # RPL is queried first among the leagues sports.ru can filter
        assert seen_leagues and seen_leagues[0][0] == "soccer/rus.1"
        rows = client.get("/transfers").json()
        assert [r["id"] for r in rows] == ["sportsru:777"]


def test_admin_collect_transfers_toggle_off(tmp_path, monkeypatch):
    """With collect_transfers off, the transfers step is skipped entirely."""
    monkeypatch.setenv("SPORTS_DATABASE_URL", "sqlite:///" + str(tmp_path / "toff.db"))
    from app import config
    config.get_settings.cache_clear()
    from app import db
    db._engine = None
    db._SessionLocal = None
    from app.services import collector

    called = False

    class FakeSource:
        name = "sportsru"

        def supports(self, league_id: str) -> bool:
            return league_id == "soccer/rus.1"

        async def fetch(self, leagues, day):
            return SourceResult(provider="sportsru")

        async def fetch_standings(self, league_id):
            return StandingTable(league_id=league_id, season="2026/2027", rows=[])

        async def fetch_transfers(self, leagues):
            nonlocal called
            called = True
            return SourceResult(provider="sportsru",
                                transfers=[_transfer("sportsru:9", date_ms=_ms(22))])

    monkeypatch.setattr(collector, "get_sources", lambda: [FakeSource()])

    with TestClient(app) as client:
        # flip the scope flag off
        resp = client.put("/admin/settings", json={"collect_transfers": False})
        assert resp.status_code == 200
        summary = client.post("/admin/collect", params={"day": "2026-12-16"}).json()
        assert summary["transfers_written"] == 0
        assert called is False  # the feed was never requested
        assert client.get("/transfers").json() == []
