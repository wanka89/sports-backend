"""API language selection (stage 16b).

Rule from the product owner: only an exact ``ru`` (case-insensitive) selects
Russian; ``en`` and any other value select English, which is also the default
when ``lang`` is absent. Data checked end-to-end through the read-only API:
league names, club names, game titles, ESPN live-clock text and conference
labels.
"""
from __future__ import annotations

import datetime as dt

from fastapi.testclient import TestClient

from app.collect import persist, persist_standings
from app.core import models
from app.core.sources.base import (
    GameRecord,
    SideRecord,
    SourceResult,
    StandingRow,
    StandingTable,
)
from app.db import get_session
from app.main import app


def _ms(day: int, hour: int = 0) -> int:
    d = dt.datetime(2026, 12, day, hour, tzinfo=dt.UTC)
    return int(d.timestamp() * 1000)


def _seed(tmp_path, monkeypatch):
    monkeypatch.setenv("SPORTS_DATABASE_URL", "sqlite:///" + str(tmp_path / "lang.db"))
    from app import config, db

    config.get_settings.cache_clear()
    db._engine = None
    db._SessionLocal = None
    session = get_session()
    models.Base.metadata.create_all(bind=db.get_engine())

    persist(session, SourceResult(
        provider="espn",
        games=[
            GameRecord(
                id="espn:hockey:501",
                league_id="hockey/nhl",
                source="espn",
                start_ms=_ms(16, 20),
                state="live",
                status_text="P2, 12:34",  # ESPN's stored form
                title="Boston Bruins — New York Rangers",
                home=SideRecord(
                    provider="espn", provider_id="1", name="Boston Bruins",
                    name_ru="Бостон Брус", score="2", winner=True,
                ),
                away=SideRecord(
                    provider="espn", provider_id="2", name="New York Rangers",
                    name_ru="Нью-Йорк Рейнджерс", score="1",
                ),
            ),
        ],
        clubs=[],
    ))
    persist_standings(session, StandingTable(
        league_id="hockey/nhl",
        season="2026/2027",
        rows=[
            StandingRow(
                provider="espn", league_id="hockey/nhl", season="2026/2027",
                provider_id="1", name="Boston Bruins", name_ru="Бостон Брус",
                position=1, played=30, won=20, lost=10, points=40,
                conference="Eastern Conference",
            ),
        ],
    ))
    session.close()


def test_leagues_default_to_english(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    with TestClient(app) as client:
        leagues = {l["id"]: l for l in client.get("/leagues").json()}
        assert leagues["hockey/nhl"]["name"] == "NHL"
        assert leagues["soccer/rus.1"]["name"] == "Russian Premier League"


def test_exact_ru_is_russian(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    with TestClient(app) as client:
        leagues = {l["id"]: l for l in client.get("/leagues", params={"lang": "ru"}).json()}
        assert leagues["hockey/nhl"]["name"] == "НХЛ"
        assert leagues["soccer/rus.1"]["name"] == "Российская Премьер-лига"


def test_case_and_whitespace_tolerated(tmp_path, monkeypatch):
    """``RU``/`` ru `` still select Russian — the rule is "exact word ru"."""
    _seed(tmp_path, monkeypatch)
    with TestClient(app) as client:
        for val in ("RU", " ru ", "Ru"):
            leagues = {l["id"]: l["name"] for l in client.get("/leagues", params={"lang": val}).json()}
            assert leagues["hockey/nhl"] == "НХЛ"


def test_any_other_value_is_english(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    with TestClient(app) as client:
        for val in ("de", "fr", "ru-RU", "english", "0"):
            leagues = {l["id"]: l["name"] for l in client.get("/leagues", params={"lang": val}).json()}
            assert leagues["hockey/nhl"] == "NHL"


def test_games_localise_names_title_and_clock(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    with TestClient(app) as client:
        en = client.get("/games/day", params={"date": "2026-12-16"}).json()[0]
        assert en["league_name"] == "NHL"
        assert en["home"]["name"] == "Boston Bruins"
        assert en["status_text"] == "P2, 12:34"
        assert en["title"] == "Boston Bruins — New York Rangers"

        ru = client.get("/games/day", params={"date": "2026-12-16", "lang": "ru"}).json()[0]
        assert ru["league_name"] == "НХЛ"
        assert ru["home"]["name"] == "Бостон Брус"
        assert ru["away"]["name"] == "Нью-Йорк Рейнджерс"
        assert ru["status_text"] == "2-й период, 12:34"
        assert ru["title"] == "Бостон Брус — Нью-Йорк Рейнджерс"

        # same game by id, same rule
        one_en = client.get("/games/espn:hockey:501").json()
        one_ru = client.get("/games/espn:hockey:501", params={"lang": "ru"}).json()
        assert one_en["league_name"] == "NHL" and one_ru["league_name"] == "НХЛ"


def test_standings_localise_clubs_and_conferences(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    with TestClient(app) as client:
        en = client.get("/leagues/standings", params={"league_id": "hockey/nhl"}).json()
        assert en[0]["club_name"] == "Boston Bruins"
        assert en[0]["conference"] == "Eastern Conference"

        ru = client.get("/leagues/standings", params={"league_id": "hockey/nhl", "lang": "ru"}).json()
        assert ru[0]["club_name"] == "Бостон Брус"
        assert ru[0]["conference"] == "Восточная конференция"


def test_russian_feed_clubs_stay_russian_in_english_mode(tmp_path, monkeypatch):
    """Known tech debt, pinned: championat clubs have no English name yet —
    English requests fall back to the stored Russian name instead of crashing."""
    _seed(tmp_path, monkeypatch)
    session = get_session()
    persist(session, SourceResult(
        provider="championat",
        games=[
            GameRecord(
                id="championat:hockey:4242",
                league_id="hockey/khl",
                source="championat",
                start_ms=_ms(16, 19),
                state="post",
                home=SideRecord(provider="championat", provider_id="111", name="ЦСКА", score="5", winner=True),
                away=SideRecord(provider="championat", provider_id="222", name="Ак Барс", score="3"),
            ),
        ],
        clubs=[],
    ))
    session.close()
    with TestClient(app) as client:
        games = client.get("/games/day", params={"date": "2026-12-16"}).json()
        khl = next(g for g in games if g["league_id"] == "hockey/khl")
        assert khl["league_name"] == "KHL"          # league itself is bilingual
        assert khl["home"]["name"] == "ЦСКА"        # club falls back to Russian
        ru = client.get("/games/day", params={"date": "2026-12-16", "lang": "ru"}).json()
        khl_ru = next(g for g in ru if g["league_id"] == "hockey/khl")
        assert khl_ru["home"]["name"] == "ЦСКА"
        assert khl_ru["league_name"] == "КХЛ"


def test_russian_provider_live_clock_and_table_groups_follow_language(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    session = get_session()
    game = session.get(models.Game, "espn:hockey:501")
    game.status_text = "1-й период, 13'"
    standing = session.query(models.Standing).one()
    standing.conference = "Восточная Конференция — Золотой"
    standing.division = "Дивизион Чернышёва"
    session.commit()
    session.close()
    with TestClient(app) as client:
        for path in ("/games/espn:hockey:501", "/games/day?date=2026-12-16",
                     "/leagues/games?league_id=hockey/nhl&date=2026-12-16"):
            en = client.get(path).json()
            ru = client.get(path + ("&" if "?" in path else "?") + "lang=ru").json()
            assert (en[0] if isinstance(en, list) else en)["status_text"] == "P1, 13'"
            assert (ru[0] if isinstance(ru, list) else ru)["status_text"] == "1-й период, 13'"
        en = client.get("/leagues/standings", params={"league_id": "hockey/nhl"}).json()[0]
        ru = client.get("/leagues/standings", params={"league_id": "hockey/nhl", "lang": "ru"}).json()[0]
        assert en["conference"] == "Eastern Conference — Gold"
        assert en["division"] == "Chernyshev Division"
        assert ru["conference"] == "Восточная конференция — Золотой"
        assert ru["division"] == "Дивизион Чернышёва"
