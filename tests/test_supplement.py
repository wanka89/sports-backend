"""Stage 26: cross-source score supplementation — pure merge logic."""
from __future__ import annotations

import asyncio

from app.core import supplement
from app.core.sources.base import GameRecord, SideRecord


def _side(provider: str, name: str, score: str | None = None, winner: bool = False) -> SideRecord:
    return SideRecord(provider=provider, provider_id=f"{provider}:{name}", name=name,
                      score=score, winner=winner)


def _game(gid: str, league: str, source: str, state: str,
          home_score: str | None, away_score: str | None,
          *, home: str = "Ак Барс", away: str = "Трактор",
          home_winner: bool = False, away_winner: bool = False,
          status_text: str | None = None) -> GameRecord:
    return GameRecord(
        id=f"{source}:{gid}", league_id=league, source=source,
        start_ms=1_766_000_000_000, state=state, status_text=status_text,
        home=_side(source, home, home_score, home_winner),
        away=_side(source, away, away_score, away_winner),
    )


MHL = "hockey/matchtv.mhl"


# ------------------------------------------------------------------ needs_scores

def test_needs_scores_gaps_and_non_gaps():
    assert supplement.needs_scores(_game("1", MHL, "matchtv", "pre", None, None)) is False
    assert supplement.needs_scores(_game("2", MHL, "matchtv", "live", "4", "2")) is False
    assert supplement.needs_scores(_game("3", MHL, "matchtv", "live", None, None)) is True
    assert supplement.needs_scores(_game("4", MHL, "matchtv", "live", "0", None)) is True
    assert supplement.needs_scores(_game("5", MHL, "matchtv", "post", None, None)) is True
    # a known 0 on both sides is a score, not a gap
    assert supplement.needs_scores(_game("6", MHL, "matchtv", "live", "0", "0")) is False
    # event-style games have no team sides at all
    sideless = _game("7", MHL, "matchtv", "live", None, None)
    sideless.home = sideless.away = None
    assert supplement.needs_scores(sideless) is False


# ------------------------------------------------------------------ merge: happy paths

def test_merge_fills_live_score_gap():
    owner = _game("1", MHL, "matchtv", "live", None, None, status_text=None)
    supp = _game("1", MHL, "championat", "live", "4", "2", status_text="3-й период")
    assert supplement.merge([owner], [supp]) == 1
    assert owner.home.score == "4" and owner.away.score == "2"
    assert owner.state == "live"
    assert owner.status_text == "3-й период", "live period clock transfers when owner has none"
    assert owner.id == "matchtv:1", "the row keeps the owner's identity"


def test_merge_handles_swapped_sides():
    owner = _game("1", MHL, "matchtv", "live", None, None)
    # the supplement writes the same fixture the other way around
    supp = _game("1", MHL, "championat", "live", "2", "4", home="Трактор", away="Ак Барс")
    assert supplement.merge([owner], [supp]) == 1
    assert owner.home.score == "4" and owner.away.score == "2"


def test_merge_adopts_finished_state_from_stale_owner():
    # owner feed stuck at LIVE with no score; the match actually finished
    owner = _game("1", MHL, "matchtv", "live", None, None, status_text="1-й период")
    supp = _game("1", MHL, "championat", "post", "3", "2",
                 home_winner=True, status_text=None)
    assert supplement.merge([owner], [supp]) == 1
    assert owner.state == "post"
    assert owner.home.score == "3" and owner.away.score == "2"
    assert owner.home.winner is True
    assert owner.status_text is None, "a finished game must not keep a period clock"


def test_merge_scores_zero_is_a_score():
    owner = _game("1", MHL, "matchtv", "live", None, None)
    supp = _game("1", MHL, "championat", "live", "0", "0")
    assert supplement.merge([owner], [supp]) == 1
    assert owner.home.score == "0" and owner.away.score == "0"


def test_merge_returns_count_of_touched_games():
    owners = [
        _game("1", MHL, "matchtv", "live", None, None),
        _game("2", MHL, "matchtv", "live", "1", "2"),          # already has scores
        _game("3", MHL, "matchtv", "pre", None, None),         # not started
        _game("4", MHL, "matchtv", "live", None, None,         # no supplement match
              home="Лада", away="Молот"),
    ]
    supps = [
        _game("1", MHL, "championat", "live", "4", "2"),
        _game("9", MHL, "championat", "live", "5", "5",        # matches nobody
              home="Локомотив", away="Автомобилист"),
    ]
    assert supplement.merge(owners, supps) == 1
    assert owners[1].home.score == "1" and owners[2].home.score is None
    assert owners[3].home.score is None


# ------------------------------------------------------------------ merge: refusals

def test_merge_never_moves_a_game_backwards():
    # owner already knows the final result; the supplement only has a stale live view
    owner = _game("1", MHL, "matchtv", "post", "3", "2", away_winner=True)
    supp = _game("1", MHL, "championat", "live", None, None, status_text="2-й период")
    assert supplement.merge([owner], [supp]) == 0
    assert owner.home.score == "3" and owner.state == "post"


def test_merge_skips_supplement_without_both_scores():
    owner = _game("1", MHL, "matchtv", "live", None, None)
    supp = _game("1", MHL, "championat", "live", "4", None)
    assert supplement.merge([owner], [supp]) == 0
    assert owner.home.score is None and owner.away.score is None


def test_merge_skips_pre_supplement():
    owner = _game("1", MHL, "matchtv", "live", None, None)
    supp = _game("1", MHL, "championat", "pre", None, None)
    assert supplement.merge([owner], [supp]) == 0
    assert owner.home.score is None


def test_merge_does_not_cross_leagues():
    owner = _game("1", MHL, "matchtv", "live", None, None)
    supp = _game("1", "hockey/matchtv.vhl", "championat", "live", "4", "2")
    assert supplement.merge([owner], [supp]) == 0
    assert owner.home.score is None


def test_merge_ignores_unmatched_names():
    owner = _game("1", MHL, "matchtv", "live", None, None)
    supp = _game("1", MHL, "championat", "live", "4", "2", home="Локомотив", away="Автомобилист")
    assert supplement.merge([owner], [supp]) == 0
    assert owner.home.score is None


def test_merge_matches_normalised_names():
    # cosmetic spelling differences the normaliser absorbs (case, ё)
    owner = _game("1", MHL, "matchtv", "live", None, None,
                  home="АКМ-Юниор", away="Стальные Лисы")
    supp = _game("1", MHL, "championat", "live", "4", "2",
                 home="акм-юниор", away="СТАЛЬНЫЕ ЛИСЫ")
    assert supplement.merge([owner], [supp]) == 1
    assert owner.home.score == "4" and owner.away.score == "2"


# ------------------------------------------------------------------ collector integration

import datetime as dt

from app.core import models
from app.core.sources.base import SourceBlockedError, SourceResult
from app.db import get_session
from app.services import collector

HOME = "АКМ-Юниор"
AWAY = "Стальные Лисы"


def _db_setup(tmp_path, monkeypatch):
    monkeypatch.setenv("SPORTS_DATABASE_URL", f"sqlite:///{tmp_path / 'supp.db'}")
    from app import config, db
    config.get_settings.cache_clear()
    db._engine = None
    db._SessionLocal = None
    session = get_session()
    models.Base.metadata.create_all(bind=db.get_engine())
    session.close()


class OwnerSource:
    """MatchTV-like: keeps the game live with no scores."""

    name = "matchtv"

    def supports(self, league_id: str) -> bool:
        return league_id == MHL

    async def fetch(self, leagues, day):
        return SourceResult(provider=self.name, games=[
            _game("hockey:552669751", MHL, self.name, "live", None, None,
                  home=HOME, away=AWAY)])

    async def fetch_standings(self, league_id):
        return None


def _supp_source(name: str, error: Exception | None = None):
    class SuppSource:
        def __init__(self):
            self.name = name
            self.calls: list[tuple] = []

        def supports(self, league_id: str) -> bool:
            return league_id == MHL

        async def fetch(self, leagues, day):
            self.calls.append((list(leagues), day))
            if error is not None:
                raise error
            return SourceResult(provider=name, games=[
                _game("ch-1", MHL, name, "post", "3", "2",
                      home=HOME, away=AWAY, home_winner=True)])

        async def fetch_standings(self, league_id):
            return None

    return SuppSource()


async def test_collect_supplements_scores_before_persist(tmp_path, monkeypatch):
    _db_setup(tmp_path, monkeypatch)
    supp = _supp_source("championat")
    monkeypatch.setattr(collector, "get_sources", lambda: [OwnerSource(), supp])

    summary = await collector.collect(day="2026-12-22", standings=False)

    assert summary["games_supplemented"] == 1
    assert summary["games_written"] == 1  # only the owner's games are persisted
    assert supp.calls == [([MHL], "2026-12-22")]  # one batched call, owner league only

    session = get_session()
    rows = session.query(models.Game).all()
    assert len(rows) == 1, "supplement games must never be persisted under their own ids"
    row = rows[0]
    assert row.id == "matchtv:hockey:552669751"  # the row keeps the owner's identity
    assert row.state == "post", "a finished supplement advances the stale live row"
    assert row.home_score == "3" and row.away_score == "2"
    assert row.winner == "home"
    session.close()


async def test_collect_survives_blocked_supplement(tmp_path, monkeypatch):
    _db_setup(tmp_path, monkeypatch)
    supp = _supp_source("championat", error=SourceBlockedError(429, "championat"))
    monkeypatch.setattr(collector, "get_sources", lambda: [OwnerSource(), supp])

    summary = await collector.collect(day="2026-12-22", standings=False)

    assert summary["games_supplemented"] == 0
    assert summary["games_written"] == 1, "the owner's pass must still succeed"
    assert any("championat blocked during supplementation" in w for w in summary["warnings"])

    session = get_session()
    state = session.get(models.SourceState, "championat")
    assert state is not None and state.blocked_until_ms > 0
    row = session.get(models.Game, "matchtv:hockey:552669751")
    assert row.state == "live" and row.home_score is None
    session.close()


class _KhlOwner:
    """A second, unrelated owner running in the same pass — stage 35 runs
    providers concurrently, so its persist interleaves with the supplement
    round-trip of the MHL owner."""

    name = "sportsru"

    def supports(self, league_id: str) -> bool:
        return league_id == "hockey/khl"

    async def fetch(self, leagues, day):
        await asyncio.sleep(0.05)
        return SourceResult(provider=self.name, games=[
            _game("khl:7", "hockey/khl", self.name, "post", "5", "1",
                  home="Ак Барс", away="Трактор")])

    async def fetch_standings(self, league_id):
        return None


async def test_parallel_owners_supplement_independently(tmp_path, monkeypatch):
    """Stage 35 regression: with providers running concurrently, a supplement
    fetch still merges into its own owner's *in-memory* result — it never
    reads rows another provider just persisted, and the other owner's games
    land untouched alongside."""
    _db_setup(tmp_path, monkeypatch)
    supp = _supp_source("championat")
    monkeypatch.setattr(collector, "get_sources",
                        lambda: [OwnerSource(), supp, _KhlOwner()])

    summary = await collector.collect(day="2026-12-22", standings=False)

    assert summary["games_supplemented"] == 1
    assert summary["games_written"] == 2  # both owners' games, each exactly once
    assert supp.calls == [([MHL], "2026-12-22")]  # one batched call, owner leagues only
    assert not any("supplement" in w for w in summary["warnings"])

    session = get_session()
    supp_row = session.get(models.Game, "matchtv:hockey:552669751")
    assert supp_row.home_score == "3" and supp_row.away_score == "2"
    assert supp_row.state == "post" and supp_row.winner == "home"
    khl_row = session.get(models.Game, "sportsru:khl:7")
    assert khl_row is not None and khl_row.home_score == "5"
    session.close()


async def test_collect_survives_broken_supplement(tmp_path, monkeypatch):
    _db_setup(tmp_path, monkeypatch)
    supp = _supp_source("championat", error=RuntimeError("boom"))
    monkeypatch.setattr(collector, "get_sources", lambda: [OwnerSource(), supp])

    summary = await collector.collect(day="2026-12-22", standings=False)

    assert summary["games_supplemented"] == 0
    assert summary["games_written"] == 1
    assert any("supplement fetch failed" in w for w in summary["warnings"])


async def test_no_supplement_fetch_without_gaps(tmp_path, monkeypatch):
    _db_setup(tmp_path, monkeypatch)

    class CompleteOwner(OwnerSource):
        async def fetch(self, leagues, day):
            return SourceResult(provider=self.name, games=[
                _game("hockey:552669751", MHL, self.name, "live", "4", "2",
                      home=HOME, away=AWAY)])

    supp = _supp_source("championat")
    monkeypatch.setattr(collector, "get_sources", lambda: [CompleteOwner(), supp])

    summary = await collector.collect(day="2026-12-22", standings=False)
    assert summary["games_supplemented"] == 0
    assert supp.calls == [], "no gaps means no extra request"


async def test_repair_supplements_when_owner_feed_still_lags(tmp_path, monkeypatch):
    """stage 26 follow-up: repair is the last chance for the day, so a
    lagging owner feed (live+null) is supplemented before persist — the
    row ends post with the secondary's final score."""
    _db_setup(tmp_path, monkeypatch)
    start = dt.datetime.now(dt.UTC) - dt.timedelta(days=3)
    session = get_session()
    session.add(models.Game(
        id="matchtv:hockey:552669751", league_id=MHL, source="matchtv",
        start_ms=int(start.timestamp() * 1000), state="live",
        title=f"{HOME} - {AWAY}"))
    session.commit()

    owner = OwnerSource()  # still live + null scores
    supp = _supp_source("championat")  # post 3:2
    monkeypatch.setitem(collector._SOURCE_POOL, "matchtv", lambda: owner)
    monkeypatch.setattr(collector, "get_sources", lambda: [owner, supp])

    repaired = await collector.repair_stale_live(session, dt.datetime.now(dt.UTC).date())

    assert repaired == 1
    assert supp.calls, "the lagging owner feed must trigger one supplement fetch"
    session.expire_all()
    row = session.get(models.Game, "matchtv:hockey:552669751")
    assert row.state == "post", "repair supplements a lagging feed before persist"
    assert row.home_score == "3" and row.away_score == "2"
    session.close()


async def test_collect_survives_broken_merge(tmp_path, monkeypatch):
    """A bug inside supplement.merge must degrade to a warning, not sink
    the owner's whole pass (same contract as a broken supplement fetch)."""
    _db_setup(tmp_path, monkeypatch)
    supp = _supp_source("championat")
    monkeypatch.setattr(collector, "get_sources", lambda: [OwnerSource(), supp])

    def boom(owner_games, supp_games):
        raise RuntimeError("merge bug")

    monkeypatch.setattr(collector.supplement, "merge", boom)

    summary = await collector.collect(day="2026-12-22", standings=False)

    assert summary["games_supplemented"] == 0
    assert summary["games_written"] == 1, "the owner's pass must still succeed"
    assert any("supplement merge failed" in w for w in summary["warnings"])

    session = get_session()
    row = session.get(models.Game, "matchtv:hockey:552669751")
    assert row.state == "live" and row.home_score is None
    session.close()


# ------------------------------------------------------------------ stale-live repair


async def test_repair_stale_live_refetches_owner_day(tmp_path, monkeypatch):
    _db_setup(tmp_path, monkeypatch)
    start = dt.datetime.now(dt.UTC) - dt.timedelta(days=3)
    session = get_session()
    session.add(models.Game(
        id="matchtv:hockey:552669751", league_id=MHL, source="matchtv",
        start_ms=int(start.timestamp() * 1000), state="live",
        title=f"{HOME} - {AWAY}"))
    # a game from today must be left alone
    session.add(models.Game(
        id="matchtv:hockey:999", league_id=MHL, source="matchtv",
        start_ms=int(dt.datetime.now(dt.UTC).timestamp() * 1000), state="live",
        title="Fresh live game"))
    session.commit()

    expected_day = start.astimezone(collector._MOSCOW).date().isoformat()
    fetched: list[tuple] = []

    class FixedSource:
        name = "matchtv"

        def supports(self, league_id: str) -> bool:
            return True

        async def fetch(self, leagues, day):
            fetched.append((list(leagues), day))
            return SourceResult(provider=self.name, games=[
                _game("hockey:552669751", MHL, self.name, "post", "3", "2",
                      home=HOME, away=AWAY, home_winner=True)])

        async def fetch_standings(self, league_id):
            return None

    monkeypatch.setitem(collector._SOURCE_POOL, "matchtv", lambda: FixedSource())
    today = dt.datetime.now(dt.UTC).date()
    repaired = await collector.repair_stale_live(session, today)

    assert repaired == 1
    assert fetched == [([MHL], expected_day)]
    session.expire_all()
    row = session.get(models.Game, "matchtv:hockey:552669751")
    assert row.state == "post"
    assert row.home_score == "3" and row.away_score == "2"
    assert row.winner == "home"
    fresh = session.get(models.Game, "matchtv:hockey:999")
    assert fresh.state == "live", "today's games are not stale"
    session.close()


async def test_repair_groups_utc_source_by_utc_day(tmp_path, monkeypatch):
    """stage 27: repair must refetch a non-MSK owner's feed by *its own*
    calendar day. A game that starts 23:30 UTC already belongs to the next
    Moscow day — grouping espn by Moscow date would request the wrong day."""
    _db_setup(tmp_path, monkeypatch)
    start = dt.datetime(2026, 12, 20, 23, 30, tzinfo=dt.UTC)  # MSK: 21.12 02:30
    session = get_session()
    session.add(models.Game(
        id="espn:soccer:777", league_id="soccer/eng.1", source="espn",
        start_ms=int(start.timestamp() * 1000), state="live", title="t"))
    session.commit()

    fetched: list[tuple] = []

    class EspnStub:
        name = "espn"

        async def fetch(self, leagues, day):
            fetched.append((list(leagues), day))
            return SourceResult(provider=self.name, games=[])

        async def fetch_standings(self, league_id):
            return None

    monkeypatch.setitem(collector._SOURCE_POOL, "espn", lambda: EspnStub())
    # today=22.12 -> cutoff 21.12 00:00 UTC; the row (20.12 23:30 UTC) is stale
    repaired = await collector.repair_stale_live(session, dt.date(2026, 12, 22))

    assert repaired == 1
    assert fetched == [(["soccer/eng.1"], "2026-12-20")], \
        "UTC-keyed sources group by UTC day, not by Moscow"
    session.close()


async def test_repair_skips_disabled_source(tmp_path, monkeypatch):
    _db_setup(tmp_path, monkeypatch)
    from app.services import runtime_settings

    start = dt.datetime.now(dt.UTC) - dt.timedelta(days=3)
    session = get_session()
    session.add(models.Game(
        id="matchtv:hockey:552669751", league_id=MHL, source="matchtv",
        start_ms=int(start.timestamp() * 1000), state="live", title="t"))
    session.commit()
    runtime_settings.set_provider_flag(session, list(collector._SOURCE_POOL), "matchtv", False)

    called = False

    class NeverSource:
        name = "matchtv"

        async def fetch(self, leagues, day):
            nonlocal called
            called = True
            raise AssertionError("must not run for a disabled provider")

        async def fetch_standings(self, league_id):
            return None

    monkeypatch.setitem(collector._SOURCE_POOL, "matchtv", lambda: NeverSource())
    today = dt.datetime.now(dt.UTC).date()
    repaired = await collector.repair_stale_live(session, today)

    assert repaired == 0
    assert called is False
    session.close()