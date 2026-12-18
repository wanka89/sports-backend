"""Stage 20b: the club_lang dictionaries and the idempotent enrich pass."""
from __future__ import annotations

import datetime as dt

from fastapi.testclient import TestClient

from app.collect import persist
from app.core import club_lang, models
from app.core.sources.base import GameRecord, SideRecord, SourceResult
from app.db import get_session


def _ms(day: int, hour: int = 0) -> int:
    d = dt.datetime(2026, 12, day, hour, tzinfo=dt.UTC)
    return int(d.timestamp() * 1000)


def _game_result(provider: str, league_id: str, sport: str,
                 home: str, away: str) -> SourceResult:
    return SourceResult(
        provider=provider,
        games=[
            GameRecord(
                id=f"{provider}:{sport}:1",
                league_id=league_id,
                source=provider,
                start_ms=_ms(16, 18),
                state="pre",
                home=SideRecord(provider=provider, provider_id="h", name=home),
                away=SideRecord(provider=provider, provider_id="a", name=away),
            )
        ],
        clubs=[],
    )


def _fresh_db(tmp_path, monkeypatch):
    """Throwaway SQLite DB, same dance as test_collect.py."""
    monkeypatch.setenv("SPORTS_DATABASE_URL", "sqlite:///" + str(tmp_path / "t.db"))
    from app import config
    config.get_settings.cache_clear()
    from app import db
    db._engine = None
    db._SessionLocal = None
    session = get_session()
    models.Base.metadata.create_all(bind=db.get_engine())
    return session


# --- pure lookups: no DB involved -----------------------------------------


def test_lookup_is_sport_aware():
    # namesakes resolve per sport, tables are isolated
    assert club_lang.lookup_en("Торпедо", "hockey") == "Torpedo Nizhny Novgorod"
    assert club_lang.lookup_en("Торпедо", "soccer") == "FC Torpedo Moscow"
    assert club_lang.lookup_en("ЦСКА", "hockey") == "HC CSKA Moscow"
    assert club_lang.lookup_en("ЦСКА", "soccer") == "PFC CSKA Moscow"
    assert club_lang.lookup_en("ЦСКА", "basketball") == "CSKA Moscow"
    # «СКА»: hockey means Saint Petersburg, soccer the Rostov club
    assert club_lang.lookup_en("СКА", "hockey") == "SKA Saint Petersburg"
    assert club_lang.lookup_en("СКА", "soccer") == "FC SKA Rostov-on-Don"


def test_lookup_feed_decorations():
    # country tag / club marker / city marker come off before matching
    assert club_lang.lookup_en("Бенфика (Португалия)", "soccer") == "Benfica"
    assert club_lang.lookup_en("Қайрат ФК", "soccer") == "FC Kairat"
    assert club_lang.lookup_en("Кайрат", "soccer") == "FC Kairat"  # Kazakh letters folded
    assert club_lang.lookup_en("Қайрат", "soccer") == "FC Kairat"
    assert club_lang.lookup_en("Динамо М", "hockey") == "Dynamo Moscow"
    assert club_lang.lookup_en("Металлург Мг", "hockey") == "Metallurg Magnitogorsk"
    assert club_lang.lookup_en("Металлург Нк", "hockey") == "Metallurg Novokuznetsk"


def test_lookup_uefa_qualifying_clubs():
    # championat country-tags UEFA qualifying clubs the snapshots miss;
    # «Кр» here is Крайова (Craiova), not Kraków («Висла Кр» is the other)
    assert club_lang.lookup_en("Эгнатия  (Албания)", "soccer") == "Egnatia"
    assert club_lang.lookup_en("Кауно Жальгирис  (Литва)", "soccer") == "Kauno Žalgiris"
    assert club_lang.lookup_en("Иберия 1999  (Грузия)", "soccer") == "Iberia 1999"
    assert club_lang.lookup_en("Университатя Кр  (Румыния)", "soccer") == "Universitatea Craiova"


def test_lookup_polish_newcomers():
    # Ekstraklasa newcomers championat writes without the city part;
    # neither the snapshots nor any provider CDN name them
    assert club_lang.lookup_en("Мотор", "soccer") == "Motor Lublin"
    assert club_lang.lookup_en("Вечиста Краков", "soccer") == "Wieczysta Kraków"
    assert club_lang.lookup_en("Мотор Люблин", "soccer") == "Motor Lublin"


def test_translit_covers_u():
    # regression: «у» was missing from TRANSLIT, so clubs like «Уралмаш»
    # got mixed-script names («Уralmash») that never stabilised — every
    # enrich pass kept "fixing" them, breaking the idempotency contract
    from app.core.names import transliterate
    assert transliterate("Уралмаш") == "uralmash"
    assert not club_lang.has_cyrillic(transliterate("Тайфун"))


def test_lookup_reverse_and_logo():
    # CLUB_RU answers English->Russian even in a snapshot-covered sport
    assert club_lang.lookup_ru("Arsenal", "soccer") == "Арсенал"
    assert club_lang.lookup_en("Реал Мадрид", "soccer") == "Real Madrid"
    # Commons logo for a snapshot club, keyed by either language
    assert club_lang.lookup_logo("HC CSKA Moscow", "hockey") is not None
    assert club_lang.lookup_logo("СКА", "hockey") is None  # bare key has no logo row
    assert club_lang.lookup_logo("SKA Saint Petersburg", "hockey") is not None


# --- the enrich pass -------------------------------------------------------


def test_enrich_renames_and_keeps_ids(tmp_path, monkeypatch):
    session = _fresh_db(tmp_path, monkeypatch)
    persist(session, _game_result("championat", "hockey/khl", "hockey", "Торпедо", "СКА"))
    changed = club_lang.enrich_clubs(session)
    assert changed >= 2
    home = session.query(models.Club).filter(models.Club.id == "hockey/torpedo").one()
    assert home.name == "Torpedo Nizhny Novgorod"  # dictionary hit
    assert home.name_ru == "Торпедо"               # Russian survives the rename
    away = session.query(models.Club).filter(models.Club.id == "hockey/ska").one()
    assert away.name == "SKA Saint Petersburg"
    assert away.logo_url  # logo filled from the snapshot
    # the EN name is a merge alias, the RU name was registered by persist
    aliases = {a.alias: a.source for a in session.query(models.ClubAlias).all()}
    assert aliases.get("torpedo nizhny novgorod") == "club_lang"
    assert "торпедо" in aliases
    session.close()


def test_enrich_alias_collision_same_name(tmp_path, monkeypatch):
    # championat writes one Poznań club as «Лех» and «Лех П» (its own
    # city-marker form): both clubs rename to the same English name and
    # claim the same merge alias in one pass — first writer wins, and the
    # second club's pending row must not collide at commit (UNIQUE)
    session = _fresh_db(tmp_path, monkeypatch)
    persist(session, _game_result("championat", "soccer/matchtv.pol.1", "soccer", "Лех", "Лех П"))
    club_lang.enrich_clubs(session)
    lekh = session.query(models.Club).filter(models.Club.id == "soccer/lekh").one()
    lekh_p = session.query(models.Club).filter(models.Club.id == "soccer/lekh-p").one()
    assert lekh.name == "Lech Poznań"
    assert lekh.name_ru == "Лех"
    assert lekh_p.name == "Lech Poznań"
    assert lekh_p.name_ru == "Лех П"  # the feed form survives the rename
    rows = (session.query(models.ClubAlias)
            .filter(models.ClubAlias.sport == "soccer",
                    models.ClubAlias.alias == "lech poznań").all())
    assert len(rows) == 1  # exactly one owner; a duplicate would raise at commit
    session.close()


def test_enrich_is_idempotent(tmp_path, monkeypatch):
    session = _fresh_db(tmp_path, monkeypatch)
    persist(session, _game_result("sportsru", "soccer/rus.1", "soccer", "Зенит", "ЦСКА"))
    first = club_lang.enrich_clubs(session)
    assert first >= 2
    second = club_lang.enrich_clubs(session)
    assert second == 0  # nothing left to do
    session.close()


def test_enrich_translit_fallback(tmp_path, monkeypatch):
    session = _fresh_db(tmp_path, monkeypatch)
    persist(session, _game_result("championat", "hockey/vhl", "hockey", "Абвг", "Ижсталь"))
    club_lang.enrich_clubs(session)
    invented = session.query(models.Club).filter(models.Club.id == "hockey/abvg").one()
    # dictionaries miss -> approximate transliteration, marked as such
    assert invented.name == "Abvg"
    assert invented.name_ru == "Абвг"
    # the translit alias exists (whoever wrote it first — persist registers
    # one too; the club_lang writer path is covered by the rename test)
    aliases = {a.alias for a in session.query(models.ClubAlias).all()}
    assert "abvg" in aliases
    # real VHL club the dictionaries do know
    izhstal = session.query(models.Club).filter(models.Club.id == "hockey/izhstal").one()
    assert izhstal.name == "Izhstal"  # translit fallback; the snapshot has no row
    assert izhstal.name_ru == "Ижсталь"
    session.close()


def test_enrich_polish_newcomers_fill_logo(tmp_path, monkeypatch):
    # the two pol.1 newcomers get verified EN names and their logos come
    # from the curated id map — championat's CDN has no emblem for them
    session = _fresh_db(tmp_path, monkeypatch)
    persist(session, _game_result("championat", "soccer/matchtv.pol.1", "soccer",
                                  "Мотор", "Вечиста Краков"))
    club_lang.enrich_clubs(session)
    motor = session.query(models.Club).filter(models.Club.id == "soccer/motor").one()
    assert motor.name == "Motor Lublin"
    assert motor.name_ru == "Мотор"
    assert motor.logo_url == club_lang._EXTRA_LOGOS["soccer/motor"]
    vechista = session.query(models.Club).filter(
        models.Club.id == "soccer/vechista-krakov").one()
    assert vechista.name == "Wieczysta Kraków"
    assert vechista.name_ru == "Вечиста Краков"
    assert vechista.logo_url == club_lang._EXTRA_LOGOS["soccer/vechista-krakov"]
    # idempotent: a second pass changes nothing
    assert club_lang.enrich_clubs(session) == 0
    session.close()


def test_enrich_fills_russian_for_english_clubs(tmp_path, monkeypatch):
    session = _fresh_db(tmp_path, monkeypatch)
    persist(session, _game_result("espn", "soccer/eng.1", "soccer", "Arsenal", "Chelsea"))
    club_lang.enrich_clubs(session)
    arsenal = session.query(models.Club).filter(models.Club.id == "soccer/arsenal").one()
    assert arsenal.name == "Arsenal"          # already English
    assert arsenal.name_ru == "Арсенал"       # CLUB_RU fills the gap
    chelsea = session.query(models.Club).filter(models.Club.id == "soccer/chelsea").one()
    assert chelsea.name_ru == "Челси"
    aliases = {a.alias for a in session.query(models.ClubAlias).all()}
    assert "арсенал" in aliases               # RU variant registered for merging
    session.close()


def test_enriched_clubs_serve_russian_via_api(tmp_path, monkeypatch):
    from app.main import app

    session = _fresh_db(tmp_path, monkeypatch)
    persist(session, _game_result("championat", "hockey/khl", "hockey", "Торпедо", "СКА"))
    club_lang.enrich_clubs(session)
    session.close()

    with TestClient(app) as client:
        ru = client.get("/clubs", params={"lang": "ru"}).json()
        assert {c["name"] for c in ru} == {"Торпедо", "СКА"}
        en = client.get("/clubs").json()  # default lang=en
        assert {c["name"] for c in en} == {"Torpedo Nizhny Novgorod", "SKA Saint Petersburg"}