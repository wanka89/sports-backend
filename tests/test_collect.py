"""Round-trip test: a fake SourceResult -> persist -> query via the API."""
from __future__ import annotations

import datetime as dt

from fastapi.testclient import TestClient

from app.collect import persist, persist_standings
from app.core import models
from app.core.sources.base import GameRecord, SideRecord, SourceResult, StandingRow, StandingTable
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
        assert g["league_name"] == "Russian Premier League"

        clubs = client.get("/clubs").json()
        # two clubs created from the two sides
        assert len(clubs) == 2
        names = {c["name"] for c in clubs}
        assert names == {"Зенит", "ЦСКА"}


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
        assert rows[0]["club_id"] == "sportsru:zenit"  # same club as the games pass
        assert all(r["season"] == "2026/2027" for r in rows)

        old = client.get("/leagues/standings",
                         params={"league_id": "soccer/rus.1", "season": "2025/2026"}).json()
        assert len(old) == 2

        # unknown league -> 404, no data -> empty list
        assert client.get("/leagues/standings", params={"league_id": "soccer/nope"}).status_code == 404
        empty = client.get("/leagues/standings", params={"league_id": "soccer/ger.1"}).json()
        assert empty == []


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

    monkeypatch.setattr(collector, "get_source", lambda: FakeSource())
    monkeypatch.setattr(collector, "_CALL_SPACING_S", 0)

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
