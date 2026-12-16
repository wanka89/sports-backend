"""Round-trip test: a fake SourceResult -> persist -> query via the API."""
from __future__ import annotations

import datetime as dt

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core import models
from app.core.sources.base import GameRecord, SideRecord, SourceResult
from app.db import get_session
from app.main import app
from app.collect import persist


def _ms(day: int, hour: int = 0) -> int:
    d = dt.datetime(2026, 12, day, hour, tzinfo=dt.timezone.utc)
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
    import app.config as config
    config.get_settings.cache_clear()
    import app.db as db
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
