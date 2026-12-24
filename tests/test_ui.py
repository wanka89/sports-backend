"""Server web UI stage: static serving + the admin-status/day-calendar endpoints."""
from __future__ import annotations

import datetime as dt

from fastapi.testclient import TestClient

from app.collect import persist
from app.core import models
from app.core.sources.base import GameRecord, SideRecord, SourceResult
from app.db import get_session
from app.main import app


def _ms(day: int, hour: int = 0) -> int:
    d = dt.datetime(2026, 12, day, hour, tzinfo=dt.UTC)
    return int(d.timestamp() * 1000)


def _db_setup(tmp_path, monkeypatch):
    monkeypatch.setenv("SPORTS_DATABASE_URL", "sqlite:///" + str(tmp_path / "ui.db"))
    from app import config, db
    config.get_settings.cache_clear()
    db._engine = None
    db._SessionLocal = None
    session = get_session()
    models.Base.metadata.create_all(bind=db.get_engine())
    session.close()


def _seed(tmp_path, monkeypatch):
    _db_setup(tmp_path, monkeypatch)
    session = get_session()
    persist(session, SourceResult(
        provider="championat",
        games=[
            GameRecord(
                id="championat:hockey:4242",
                league_id="hockey/khl",
                source="championat",
                start_ms=_ms(16, 20),
                state="post",
                home=SideRecord(provider="championat", provider_id="111", name="ЦСКА", score="5", winner=True),
                away=SideRecord(provider="championat", provider_id="222", name="Ак Барс", score="3"),
            ),
            GameRecord(
                id="sportsru:soccer:777",
                league_id="soccer/rus.1",
                source="sportsru",
                start_ms=_ms(15, 18),  # a different day
                state="post",
                home=SideRecord(provider="sportsru", provider_id="zenit", name="Зенит", score="2"),
                away=SideRecord(provider="sportsru", provider_id="cska", name="ЦСКА", score="1"),
            ),
        ],
        clubs=[],
    ))
    # bookkeeping rows the status endpoint should surface; the block expiry is
    # relative to *now* so the test does not rot as the calendar moves on
    session.add(models.SourceState(provider="sportsru", last_ok_ms=_ms(16, 1)))
    now_ms = int(dt.datetime.now(dt.UTC).timestamp() * 1000)
    session.add(models.SourceState(provider="championat", last_error="SSO wall?",
                                   blocked_until_ms=now_ms + 3_600_000))
    session.commit()
    session.close()


def test_static_files_served(tmp_path, monkeypatch):
    _db_setup(tmp_path, monkeypatch)
    with TestClient(app) as client:
        r = client.get("/")
        assert r.status_code == 200
        assert "Sports Backend" in r.text
        assert r.headers["content-type"].startswith("text/html")

        css = client.get("/style.css")
        assert css.status_code == 200
        assert "css" in css.headers["content-type"]

        js = client.get("/app.js")
        assert js.status_code == 200
        # Stage-18a web-UI test caught two manual-collect regressions here:
        # 1) btn.querySelector("span") on the span-less button threw TypeError
        #    before the try/finally, freezing the button forever;
        # 2) the fetch had no method (GET) while /admin/collect is POST-only.
        assert 'btn.querySelector("span")' not in js.text
        assert 'method: "POST"' in js.text
        assert "/admin/collect?day=" in js.text

        # The message catalog must be served before the UI executes.
        messages = client.get("/i18n.js")
        assert messages.status_code == 200
        assert "function t(" in messages.text
        # Asset links carry ?v= cache-busting query strings; compare by file.
        assert r.text.index('src="/i18n.js') < r.text.index('src="/app.js')



def test_admin_status(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    with TestClient(app) as client:
        st = client.get("/admin/status").json()
        assert st["status"] == "ok"
        assert st["db_ok"] is True
        assert st["games"] == 2
        assert st["clubs"] == 4
        assert st["league_count"] >= 29

        by_name = {p["name"]: p for p in st["providers"]}
        assert "sportsru" in by_name and "championat" in by_name
        champ = by_name["championat"]
        assert champ["enabled"] is True
        assert champ["last_error"] == "SSO wall?"
        # blocked_until_ms is tomorrow -> still blocked now
        assert champ["blocked"] is True
        sru = by_name["sportsru"]
        assert sru["last_ok_ms"] > 0 and sru["blocked"] is False

        s = st["settings"]
        assert "sportsru" in s["enabled_providers"]
        assert s["provider_call_interval_seconds"] == 5.0
        assert s["max_response_bytes"] == 4_000_000


def test_day_games(tmp_path, monkeypatch):
    _seed(tmp_path, monkeypatch)
    with TestClient(app) as client:
        games = client.get("/games/day", params={"date": "2026-12-16"}).json()
        assert len(games) == 1  # only the KHL game is on the 16th
        g = games[0]
        assert g["id"] == "championat:hockey:4242"
        assert g["league_name"] == "KHL"  # default language is English (stage 16b)
        ru = client.get("/games/day", params={"date": "2026-12-16", "lang": "ru"}).json()[0]
        assert ru["league_name"] == "КХЛ"
        assert g["winner"] == "home"

        other = client.get("/games/day", params={"date": "2026-12-15"}).json()
        assert len(other) == 1 and other[0]["source"] == "sportsru"

        # bad input -> 400, not 500
        assert client.get("/games/day", params={"date": "16.12.2026"}).status_code == 400
        assert client.get("/games/day").status_code == 422  # missing param


def test_settings_roundtrip(tmp_path, monkeypatch):
    """GET returns defaults; PUT flips toggles and persists them."""
    _db_setup(tmp_path, monkeypatch)
    with TestClient(app) as client:
        data = client.get("/admin/settings").json()
        assert data["scope"] == {"collect_games": True, "collect_standings": True,
                                 "collect_clubs": True, "collect_transfers": True,
                                 "frontend_only": False}
        assert data["defaults"]["collect_games"] is True
        assert data["providers"] == {"sportsru": True, "championat": True,
                                     "matchtv": True, "espn": True,
                                     "premierleague": True,
                                     "scorehockey": True, "scorelive": True,
                                 "jolpica": True}
        assert data["retention_days"] == 14
        assert data["env"]["live_poll_seconds"] == 60

        upd = client.put("/admin/settings", json={"collect_standings": False})
        assert upd.status_code == 200
        assert upd.json()["scope"]["collect_standings"] is False
        assert upd.json()["scope"]["collect_games"] is True  # untouched stays on

        # a later GET still sees the flip
        assert client.get("/admin/settings").json()["scope"]["collect_standings"] is False

        # empty update -> 400, not a silent no-op
        assert client.put("/admin/settings", json={}).status_code == 400


def test_every_provider_flag_roundtrips(tmp_path, monkeypatch):
    """Each provider in the pool accepts a runtime flag flip.

    The stage-18a UI test caught ScopeUpdate silently dropping
    provider_premierleague (Pydantic's default extra="ignore"): the settings
    toggle died with a 400 "Nothing to update". The model now allows extra
    keys, and this roundtrip keeps every future provider honest — plus a
    truly unknown name is still rejected.
    """
    _db_setup(tmp_path, monkeypatch)
    with TestClient(app) as client:
        names = client.get("/admin/settings").json()["providers"]
        assert "premierleague" in names  # the flag the UI test caught
        for name in names:
            r = client.put("/admin/settings", json={f"provider_{name}": False})
            assert r.status_code == 200, f"{name}: off-flip rejected"
            assert r.json()["providers"][name] is False
        for name in names:
            r = client.put("/admin/settings", json={f"provider_{name}": True})
            assert r.status_code == 200, f"{name}: on-flip rejected"
            assert r.json()["providers"][name] is True

        # extra="allow" must not weaken validation of unknown providers
        assert client.put("/admin/settings",
                          json={"provider_nosuch": True}).status_code == 400


def test_provider_and_retention_roundtrip(tmp_path, monkeypatch):
    """Per-source switches and the retention window persist at runtime."""
    _db_setup(tmp_path, monkeypatch)
    with TestClient(app) as client:
        upd = client.put("/admin/settings", json={"provider_matchtv": False, "retention_days": 30})
        assert upd.status_code == 200
        assert upd.json()["providers"]["matchtv"] is False
        assert upd.json()["providers"]["sportsru"] is True   # untouched stays on
        assert upd.json()["retention_days"] == 30

        # a later GET still sees both
        data = client.get("/admin/settings").json()
        assert data["providers"]["matchtv"] is False
        assert data["retention_days"] == 30

        # retention is clamped server-side, unknown provider -> 400
        assert client.put("/admin/settings", json={"retention_days": 9999}).json()["retention_days"] == 365
        assert client.put("/admin/settings", json={"provider_nope": False}).status_code == 400


def test_schedule_settings_roundtrip(tmp_path, monkeypatch):
    """stage 34: the auto-collect switch and per-pass interval overrides."""
    _db_setup(tmp_path, monkeypatch)
    with TestClient(app) as client:
        data = client.get("/admin/settings").json()
        assert data["auto_collect"] is True
        env = data["env"]
        # fresh DB: effective cadences are exactly the .env defaults
        assert data["intervals"] == {
            "live": env["live_poll_seconds"],
            "scheduled": env["scheduled_poll_seconds"],
            "history": env["history_poll_seconds"],
        }

        upd = client.put("/admin/settings", json={"auto_collect": False})
        assert upd.status_code == 200
        assert upd.json()["auto_collect"] is False
        assert client.get("/admin/settings").json()["auto_collect"] is False
        upd = client.put("/admin/settings", json={"auto_collect": True})
        assert upd.json()["auto_collect"] is True

        # minutes in, seconds out; untouched passes keep their defaults
        upd = client.put("/admin/settings", json={"intervals": {"live": 5, "scheduled": 45}})
        assert upd.status_code == 200
        intervals = upd.json()["intervals"]
        assert intervals["live"] == 300
        assert intervals["scheduled"] == 2700
        assert intervals["history"] == env["history_poll_seconds"]
        assert client.get("/admin/settings").json()["intervals"]["live"] == 300

        # unknown pass names and out-of-range minutes -> 400
        assert client.put("/admin/settings",
                          json={"intervals": {"nope": 5}}).status_code == 400
        assert client.put("/admin/settings",
                          json={"intervals": {"live": 0}}).status_code == 400
        assert client.put("/admin/settings",
                          json={"intervals": {"live": 2000}}).status_code == 400
        # the rejected writes changed nothing
        assert client.get("/admin/settings").json()["intervals"]["live"] == 300


def test_frontend_subscription_endpoints(tmp_path, monkeypatch):
    """The frontend registers its league list; unknown ids are rejected."""
    _db_setup(tmp_path, monkeypatch)
    with TestClient(app) as client:
        r = client.get("/frontend/subscriptions").json()
        assert r == {"league_ids": [], "frontend_only": False}

        upd = client.put("/frontend/subscriptions",
                         json={"league_ids": ["soccer/eng.1", "hockey/khl"]}).json()
        assert upd["league_ids"] == ["hockey/khl", "soccer/eng.1"]  # sorted
        assert upd["frontend_only"] is False

        # replacing the list is wholesale, not additive
        client.put("/frontend/subscriptions", json={"league_ids": ["soccer/rus.1"]})
        assert client.get("/frontend/subscriptions").json()["league_ids"] == ["soccer/rus.1"]

        assert client.put("/frontend/subscriptions",
                          json={"league_ids": ["soccer/nope"]}).status_code == 400


def test_provider_toggle_gates_collect(tmp_path, monkeypatch):
    """A switched-off provider is skipped entirely, its league is not fetched."""
    _db_setup(tmp_path, monkeypatch)
    from app.services import collector

    calls = {"fetch": 0}

    class FakeSource:
        name = "sportsru"

        def supports(self, league_id: str) -> bool:
            return True

        async def fetch(self, leagues, day):
            calls["fetch"] += 1
            raise AssertionError("disabled provider must not be fetched")

        async def fetch_standings(self, league_id):
            return None

    monkeypatch.setattr(collector, "get_sources", lambda: [FakeSource()])

    with TestClient(app) as client:
        client.put("/admin/settings", json={"provider_sportsru": False})
        summary = client.post("/admin/collect", params={"day": "2026-12-16"}).json()
        assert calls["fetch"] == 0
        assert summary["games_written"] == 0
        assert any("sportsru disabled" in w for w in summary["warnings"])


def test_frontend_only_mode(tmp_path, monkeypatch):
    """With frontend_only on, just the registered leagues are collected."""
    _db_setup(tmp_path, monkeypatch)
    from app.services import collector

    seen: list[list[str]] = []

    class FakeSource:
        name = "sportsru"

        def supports(self, league_id: str) -> bool:
            return True

        async def fetch(self, leagues, day):
            seen.append(list(leagues))
            return SourceResult(
                provider="sportsru",
                games=[GameRecord(
                    id=f"sportsru:soccer:{i}", league_id=lid, source="sportsru",
                    start_ms=_ms(16, 18), state="pre",
                    home=SideRecord(provider="sportsru", provider_id=f"h{i}", name="A"),
                    away=SideRecord(provider="sportsru", provider_id=f"a{i}", name="B"),
                ) for i, lid in enumerate(leagues)],
            )

        async def fetch_standings(self, league_id):
            return None

    monkeypatch.setattr(collector, "get_sources", lambda: [FakeSource()])

    with TestClient(app) as client:
        # registered subscription -> the pass narrows to it
        client.put("/frontend/subscriptions", json={"league_ids": ["soccer/rus.1"]})
        client.put("/admin/settings", json={"frontend_only": True})
        summary = client.post("/admin/collect", params={"day": "2026-12-16"}).json()
        assert summary["games_written"] == 1
        assert seen and seen[-1] == ["soccer/rus.1"]

        # empty registry -> nothing is fetched at all
        client.put("/frontend/subscriptions", json={"league_ids": []})
        summary = client.post("/admin/collect", params={"day": "2026-12-16"}).json()
        assert summary["games_written"] == 0
        assert any("no subscriptions registered" in w for w in summary["warnings"])

        # mode off -> the full catalog is back
        client.put("/admin/settings", json={"frontend_only": False})
        summary = client.post("/admin/collect", params={"day": "2026-12-16"}).json()
        assert summary["games_written"] >= 2


def test_cors_open(tmp_path, monkeypatch):
    """An external frontend on another origin can read the API."""
    _db_setup(tmp_path, monkeypatch)
    with TestClient(app) as client:
        r = client.get("/games/day", params={"date": "2026-12-16"},
                       headers={"Origin": "http://localhost:5173"})
        assert r.status_code == 200
        assert r.headers["access-control-allow-origin"] == "*"


def test_scope_gates_collect(tmp_path, monkeypatch):
    """The runtime scope decides what is actually fetched from the sources."""
    _db_setup(tmp_path, monkeypatch)
    from app.core.sources.base import ClubRecord
    from app.services import collector

    calls = {"fetch": 0, "standings": 0}

    class FakeSource:
        name = "sportsru"

        def supports(self, league_id: str) -> bool:
            return league_id == "soccer/rus.1"

        async def fetch(self, leagues, day):
            calls["fetch"] += 1
            return SourceResult(
                provider="sportsru",
                games=[GameRecord(
                    id="sportsru:soccer:9001", league_id="soccer/rus.1", source="sportsru",
                    start_ms=_ms(16, 18), state="live", status_text="67'",
                    home=SideRecord(provider="sportsru", provider_id="zenit", name="A", score="2"),
                    away=SideRecord(provider="sportsru", provider_id="cska", name="B", score="1"),
                )],
                clubs=[ClubRecord(provider="sportsru", provider_id="zenit", name="A")],
            )

        async def fetch_standings(self, league_id):
            calls["standings"] += 1  # implicit None = "no table for this league"

    monkeypatch.setattr(collector, "get_sources", lambda: [FakeSource()])

    with TestClient(app) as client:
        # all off -> neither feed is requested at all
        client.put("/admin/settings", json={"collect_games": False, "collect_clubs": False,
                                            "collect_standings": False})
        summary = client.post("/admin/collect", params={"day": "2026-12-16"}).json()
        assert summary["games_written"] == 0 and summary["standings_written"] == 0
        assert calls["fetch"] == 0 and calls["standings"] == 0

        # clubs-only -> feed fetched once, but no games written
        client.put("/admin/settings", json={"collect_games": True, "collect_clubs": False})
        summary = client.post("/admin/collect", params={"day": "2026-12-16"}).json()
        assert calls["fetch"] == 1
        assert summary["games_written"] == 1
