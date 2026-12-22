"""championat.com source tests — offline, from saved fixtures."""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.core import models
from app.core.sources.base import RateLimiter, SourceBlockedError
from app.core.sources.championat import (
    ChampionatSource,
    _season,
    _state,
    _tennis_league_for,
    _tennis_state,
    parse_day,
    parse_standings_html,
)
from app.db import get_session

FIXTURES = Path(__file__).parent / "fixtures" / "championat"
TENNIS_FIXTURES = Path(__file__).parent / "fixtures" / "championat_tennis"  # stage 25 merged

DAY = "2026-12-16"  # date the fixtures were captured for
TENNIS_DAY = "2026-02-01"  # date the season fixture was captured for (AO final weekend)

# leagues the day fixture actually covers (soccer season was off that day)
# — Ekstraklasa (stage 16v) is in the fixture: championat names it
# «Польша — Экстракласса» in the day feed too.
SERVED = {
    "hockey/khl", "hockey/nhl", "hockey/matchtv.vhl", "hockey/matchtv.mhl",
    "basketball/nba", "basketball/matchtv.vtb", "soccer/matchtv.pol.1",
}


def _fixture_json(name: str):
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _fixture_text(name: str) -> str:
    return (FIXTURES / f"{name}.html").read_text(encoding="utf-8")


def _source(transport: httpx.MockTransport) -> ChampionatSource:
    championat_limiter = RateLimiter(0)  # politeness gap must not slow tests
    import app.core.sources.championat as champ_mod
    champ_mod._limiter = championat_limiter
    champ_mod._id_cache.clear()
    return ChampionatSource(transport=transport)


def _handler(request: httpx.Request) -> httpx.Response:
    """Route fixture payloads by URL; unknown paths 404 like the real site."""
    path = request.url.path
    if "/stat/data/" in path:
        return httpx.Response(200, json=_fixture_json("day_2026_12_16"),
                              headers={"content-type": "application/json"})
    if "/stat/tournament/search/" in path:
        return httpx.Response(200, json=_fixture_json("search_catalog"),
                              headers={"content-type": "application/json"})
    if path.endswith("/hockey/_superleague/tournament/7092/table/"):
        return httpx.Response(200, text=_fixture_text("khl_table"),
                              headers={"content-type": "text/html"})
    return httpx.Response(404)


# ------------------------------------------------------------------ pure parsers


def test_parse_day_maps_served_leagues():
    games = parse_day(_fixture_json("day_2026_12_16"))
    assert games, "fixture has games on this day"
    assert {g.league_id for g in games} == SERVED  # cups/women/etc. are skipped
    for g in games:
        assert g.source == "championat"
        assert g.id.startswith("championat:")
        assert g.state in {"pre", "live", "post"}
        assert g.home is not None and g.away is not None
        assert g.home.provider_id and g.away.provider_id


def test_parse_day_live_game_carries_clock_and_score():
    games = parse_day(_fixture_json("day_2026_12_16"))
    live = [g for g in games if g.state == "live"]
    assert live, "fixture captured mid-evening: some games are live"
    for g in live:
        assert g.status_text  # live clock ("Перерыв", "3-я четверть, 5'"...)
        assert g.home.score is not None and g.away.score is not None


def test_parse_day_finished_games_have_scores_and_winners():
    games = parse_day(_fixture_json("day_2026_12_16"))
    post = [g for g in games if g.state == "post"]
    assert post
    for g in post:
        assert g.home.score is not None and g.away.score is not None
        assert g.status_text is None  # finished rows don't show a clock
    winners = [g for g in post if g.home.winner or g.away.winner]
    assert winners == post  # hockey/basketball: every finished game has a winner


def test_state_mapping():
    assert _state({"is_played": True}, {}) == "post"
    assert _state({"is_passed": True}, {}) == "post"
    assert _state({"live": True}, {}) == "live"
    assert _state({}, {"label": "1t"}) == "live"
    assert _state({}, {"label": "dns"}) == "pre"
    assert _state({}, {}) == "pre"


def test_standings_khl_with_conferences_and_divisions():
    table = parse_standings_html(_fixture_text("khl_table"), "hockey/khl")
    assert table is not None
    assert table.season == "2026/2027"
    assert len(table.rows) == 22  # 11 west + 11 east
    assert [r.position for r in table.rows] == list(range(1, 23))
    assert {r.conference for r in table.rows} == {"Западная Конференция", "Восточная Конференция"}
    assert all(r.division and r.division_rank for r in table.rows)
    assert all(r.drawn == 0 for r in table.rows)  # hockey rows never draw
    top = table.rows[0]
    assert top.name == "ЦСКА" and top.points == 53
    assert top.played == 34 and top.won == 25 and top.lost == 9  # В+ВО+ВБ / П+ПО+ПБ
    assert top.goals_for == 110 and top.goals_against == 63
    assert top.logo_url and "img.championat.com" in top.logo_url


def test_standings_rpl_soccer_rows():
    table = parse_standings_html(_fixture_text("rpl_table"), "soccer/rus.1")
    assert table is not None
    assert table.season == "2026/2027"
    assert len(table.rows) == 16
    assert all(r.conference is None and r.division is None for r in table.rows)
    top = table.rows[0]
    assert top.name == "Динамо М"
    assert (top.played, top.won, top.drawn, top.lost, top.points) == (17, 11, 3, 3, 36)


def test_standings_vtb_basketball_rows():
    table = parse_standings_html(_fixture_text("vtb_table"), "basketball/matchtv.vtb")
    assert table is not None
    assert table.season == "2026/2027"
    assert len(table.rows) == 11
    assert all(r.drawn == 0 for r in table.rows)  # basketball has no draws
    top = table.rows[0]
    assert top.name == "ЦСКА"
    assert (top.played, top.won, top.lost, top.points) == (12, 12, 0, 24)
    assert top.goals_for == 1119  # basketball "goals" are points scored


# ------------------------------------------------------------------ source plumbing


async def test_fetch_day_flow_filters_to_requested_leagues():
    src = _source(httpx.MockTransport(_handler))
    result = await src.fetch(["hockey/khl", "hockey/nhl"], DAY)
    assert result.warnings == []
    assert {g.league_id for g in result.games} <= {"hockey/khl", "hockey/nhl"}
    assert result.games, "KHL+NHL games exist in the day fixture"


async def test_fetch_unsupported_leagues_never_touches_network():
    def never(request):
        raise AssertionError("must not call the network")

    src = _source(httpx.MockTransport(never))
    result = await src.fetch(["cricket/intl"], DAY)
    assert result.games == [] and result.warnings == []


async def test_fetch_403_raises_source_blocked():
    def blocked(request):
        return httpx.Response(403)

    src = _source(httpx.MockTransport(blocked))
    with pytest.raises(SourceBlockedError) as exc_info:
        await src.fetch(["hockey/khl"], DAY)
    assert exc_info.value.status_code == 403


async def test_fetch_sso_wall_degrades_to_warning():
    def wall(request):
        return httpx.Response(200, text="<html>Sign in</html>",
                              headers={"content-type": "text/html"})

    src = _source(httpx.MockTransport(wall))
    result = await src.fetch(["hockey/khl"], DAY)
    assert result.games == []
    assert result.warnings, "HTML where JSON was asked must be reported, not raised"


async def test_fetch_standings_resolves_id_and_parses_table():
    served: list[str] = []

    def handler(request):
        served.append(request.url.path)
        return _handler(request)

    src = _source(httpx.MockTransport(handler))
    table = await src.fetch_standings("hockey/khl")
    assert table is not None
    assert len(table.rows) == 22
    # id resolved from the catalog at runtime, then the table fetched
    assert "/stat/tournament/search/" in served[0]
    assert served[1].endswith("/hockey/_superleague/tournament/7092/table/")


async def test_fetch_standings_caches_tournament_id():
    searches = 0

    def handler(request):
        nonlocal searches
        if "/stat/tournament/search/" in request.url.path:
            searches += 1
        return _handler(request)

    src = _source(httpx.MockTransport(handler))
    first = await src.fetch_standings("hockey/khl")
    second = await src.fetch_standings("hockey/khl")
    assert first is not None and second is not None
    assert searches == 1, "the resolved id must be cached, not re-looked-up"


async def test_fetch_standings_unsupported_is_none():
    def never(request):
        raise AssertionError("must not call the network")

    src = _source(httpx.MockTransport(never))
    assert await src.fetch_standings("soccer/rus.1") is None


async def test_supports_matches_league_targets():
    src = ChampionatSource()
    assert src.supports("hockey/khl")
    assert src.supports("soccer/eng.1")
    assert src.supports("basketball/nba")
    # stage 25: tennis merged in from championat_tennis
    assert src.supports("tennis/atp")
    assert src.supports("tennis/wta")
    assert not src.supports("cricket/intl")
    assert not src.supports("soccer/ger.2")
    assert not src.supports("tennis/mixed")
    assert not src.supports("mma/ufc")
    assert not src.supports("")


# ---------------------------------------------------------- stage 25: tennis (championat_tennis merged)

def _tennis_fixture(name: str) -> dict:
    return json.loads((TENNIS_FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _tennis_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == f"/stat/data/{TENNIS_DAY}":
        return httpx.Response(200, json=_tennis_fixture("day_2026_02_01"),
                              headers={"content-type": "application/json"})
    return httpx.Response(404)


@pytest.mark.parametrize("section,names,expected", [
    ("atp", ["Монпелье"], "tennis/atp"),
    ("wta", ["Абу-Даби"], "tennis/wta"),
    # grand slams carry both tours; the competition name decides
    ("grandslam", ["Australian Open (м)"], "tennis/atp"),
    ("grandslam", ["Australian Open — девушки"], "tennis/wta"),
    ("grandslam", ["Уимблдон (ж)"], "tennis/wta"),
    # an unmarked slam defaults to ATP rather than being dropped
    ("grandslam", ["Australian Open"], "tennis/atp"),
    # team competitions are not in the catalog
    ("davis", ["Битва наций"], None),
])
def test_tennis_league_classification(section, names, expected):
    assert _tennis_league_for(section, names) == expected


def test_tennis_state_lifecycle():
    assert _tennis_state({"flags": {"is_played": 1}}) == "post"
    # cancelled matches carry is_passed -> post, not live
    assert _tennis_state({"flags": {"is_passed": 1}, "status": {"label": "cans"}}) == "post"
    assert _tennis_state({"flags": {"live": 1}, "status": {"label": "live"}}) == "live"
    # a running set clock keeps the match live even if the flag lags
    assert _tennis_state({"flags": {}, "status": {"label": "live"}}) == "live"
    assert _tennis_state({"flags": {}, "status": {"label": "fin"}}) == "post"
    assert _tennis_state({"flags": {}, "status": {"label": "cans"}}) == "post"
    assert _tennis_state({"flags": {}, "status": {}}) == "pre"


def test_tennis_parse_day_maps_atp_and_wta():
    games = parse_day(_tennis_fixture("day_2026_02_01"))
    assert games
    assert {g.league_id for g in games} == {"tennis/atp", "tennis/wta"}
    for g in games:
        assert g.id.startswith("championat:tennis:")
        assert g.home is not None and g.away is not None
        assert g.home.provider == "championat"
        assert ":" in g.title  # "{Tournament}: {A} - {B}"


def test_tennis_parse_day_grandslam_final_record():
    """The AO men's final: name-driven WTA/ATP split, set scores, winner."""
    games = parse_day(_tennis_fixture("day_2026_02_01"))
    final = next(g for g in games if "1535534" in g.id)
    assert final.league_id == "tennis/atp"  # «Australian Open (м)»
    assert final.title == "Australian Open (м): Карлос Алькарас - Новак Джокович"
    assert final.state == "post"
    assert final.status_text == "2:6 6:2 6:3 7:5"
    assert final.home.score == "2 6 6 7" and final.away.score == "6 2 3 5"
    assert final.home.winner and not final.away.winner
    assert final.home.provider_id == "4701"
    assert final.time_valid
    # 2026-02-01 11:45 MSK (fixed UTC+3)
    assert final.start_ms == 1769935500000


def test_tennis_parse_day_wta_grandslam():
    games = parse_day(_tennis_fixture("day_2026_02_01"))
    final = next(g for g in games if "1535560" in g.id)
    assert final.league_id == "tennis/wta"  # «Australian Open — девушки»
    assert final.away.winner and not final.home.winner


def test_tennis_parse_day_cancelled_match_is_post_without_scores():
    games = parse_day(_tennis_fixture("day_2026_02_01"))
    cancelled = next(g for g in games if "1535580" in g.id)
    assert cancelled.league_id == "tennis/atp"
    assert cancelled.state == "post"
    assert cancelled.home.score is None and cancelled.away.score is None
    assert not cancelled.home.winner and not cancelled.away.winner
    # no set line -> status_text falls back to the round name
    assert cancelled.status_text == "1-й круг"


def test_tennis_parse_day_offseason_has_no_tennis():
    """Off-season days simply carry no tennis block (live-checked 22.12.2026)."""
    assert parse_day(_tennis_fixture("day_offseason")) == []
    assert parse_day({}) == []


async def test_tennis_fetch_flow():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _tennis_handler(request)

    src = _source(httpx.MockTransport(handler))
    result = await src.fetch(["tennis/atp", "tennis/wta"], TENNIS_DAY)
    assert result.games
    assert {g.league_id for g in result.games} == {"tennis/atp", "tennis/wta"}
    assert not result.warnings
    # SSO cookie and browser UA must travel with the request
    assert seen[0].headers.get("cookie") == "unity_pause_sso=1"
    assert "User-Agent" in seen[0].headers


async def test_tennis_fetch_unsupported_league_without_calling():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return _tennis_handler(request)

    src = _source(httpx.MockTransport(handler))
    result = await src.fetch(["mma/ufc"], TENNIS_DAY)
    assert result.games == []
    assert calls == []  # nothing was fetched for a league we do not serve


async def test_tennis_fetch_http_error_degrades_to_warning():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    src = _source(httpx.MockTransport(handler))
    result = await src.fetch(["tennis/atp", "tennis/wta"], TENNIS_DAY)
    assert result.games == []
    assert result.warnings


# ------------------------------------------------------------------ collector integration


async def test_collect_writes_championat_games_and_standings(tmp_path, monkeypatch):
    from app import config, db
    from app.services import collector

    monkeypatch.setenv("SPORTS_DATABASE_URL", "sqlite:///" + str(tmp_path / "champ.db"))
    config.get_settings.cache_clear()
    db._engine = None
    db._SessionLocal = None

    session = get_session()
    models.Base.metadata.create_all(bind=db.get_engine())
    session.close()

    src = _source(httpx.MockTransport(_handler))
    monkeypatch.setattr(collector, "get_sources", lambda: [src])

    summary = await collector.collect(day=DAY, standings=True)
    assert summary["games_written"] > 0
    assert summary["standings_written"] == 22  # the KHL table only
    assert summary["warnings"] == []

    session = get_session()
    khl = session.query(models.Standing).filter_by(league_id="hockey/khl").count()
    assert khl == 22
    state = session.get(models.SourceState, "championat")
    assert state.last_error is None and state.last_ok_ms > 0
    session.close()


# ---------------------------------------------------------- inline fixtures (stage 22+)
# Grouped/tiered table pages are built inline instead of saved HTML files: the
# structures are small and the edge cases (dash-merged МХЛ titles, KO panels,
# round-result columns) are easier to read as literals.

_SEASON_EMBED = (
    '<script>{"activeTournament":{"year":"2026/2027","tournamentId":"t1"},"menu":[]}</script>'
)


def _row(tid: int, name: str, cells: list) -> str:
    tds = "".join(f"<td>{c}</td>" for c in cells)
    return (
        f'<tr><td class="results-table__item">'
        f'<a href="/hockey/_mhl/tournament/7270/teams/{tid}/result/" class="table-item">'
        f'<span class="table-item__name">{name}</span></a></td>{tds}</tr>'
    )


def _hockey_row(tid: int, name: str, played: int, won: int, lost: int,
                gf: int, ga: int, points: int) -> str:
    """One standings row: rank, club, И В ВО ВБ ПБ ПО П, goals, points, %."""
    cells = [played, won, 0, 0, 0, 0, lost, f"{gf}-{ga}", points, "60.0"]
    return _row(tid, name, cells)


def _football_row(tid: int, name: str, rounds: list[str], played: int, won: int,
                  drawn: int, lost: int, gf: int, ga: int, points: int,
                  pct: str = "78.6") -> str:
    """Second-league row: round results (``3 : 2``) sit between the club and И В Н П."""
    cells = [*rounds, played, won, drawn, lost, f"{gf}-{ga}", points, pct]
    return _row(tid, name, cells)


def _titled(title: str, body: str, *, cls: str = "tournament-title", gap: str = "") -> str:
    """A titled sub-table; ``gap`` mimics the wrapper divs group pages add."""
    return (
        f'<div class="{cls}">{title}</div>{gap}'
        f'<table class="results-table"><tbody>{body}</tbody></table>'
    )


def _pane(dtype: str, inner: str) -> str:
    return f'<div class="tournament-tabs__content _light" data-type="{dtype}">{inner}</div>'


def test_standings_mhl_splits_dash_merged_conference_titles():
    """МХЛ merges conference and tier into one title; split into both fields."""
    html = (
        _SEASON_EMBED
        + _pane("all",
                _titled("МХЛ",
                        _hockey_row(101, "Алроса", 30, 20, 10, 120, 90, 65)
                        + _hockey_row(102, "Сталь", 30, 18, 12, 110, 95, 60)
                        + _hockey_row(103, "Рубин", 30, 15, 15, 100, 100, 50)
                        + _hockey_row(104, "Чайка", 30, 12, 18, 90, 110, 40))
                + _titled("Западная Конференция — Золотой",
                          _hockey_row(101, "Алроса", 30, 20, 10, 120, 90, 65)
                          + _hockey_row(102, "Сталь", 30, 18, 12, 110, 95, 60))
                + _titled("Восточная Конференция — Серебряный",
                          _hockey_row(103, "Рубин", 30, 15, 15, 100, 100, 50)
                          + _hockey_row(104, "Чайка", 30, 12, 18, 90, 110, 40)))
    )
    table = parse_standings_html(html, "hockey/matchtv.mhl")
    assert table is not None
    assert [r.position for r in table.rows] == [1, 2, 3, 4]
    by_id = {r.provider_id: r for r in table.rows}
    assert by_id["101"].conference == "Западная Конференция"
    assert by_id["101"].division == "Золотой"
    assert by_id["101"].division_rank == 1
    assert by_id["102"].conference == "Западная Конференция"
    assert by_id["102"].division == "Золотой"
    assert by_id["102"].division_rank == 2
    assert by_id["103"].conference == "Восточная Конференция"
    assert by_id["103"].division == "Серебряный"
    assert by_id["103"].division_rank == 1
    assert by_id["104"].division_rank == 2


def test_standings_conference_subtable_after_division_keeps_both():
    """Sub-table order varies: a division listed before its conference must survive."""
    rows_ab = (
        _hockey_row(201, "Ак Барс", 34, 22, 12, 130, 100, 70)
        + _hockey_row(202, "Трактор", 34, 20, 14, 120, 105, 66)
    )
    html = (
        _SEASON_EMBED
        + _pane("all",
                _titled("КХЛ", rows_ab)
                + _titled("Дивизион Боброва", rows_ab)
                + _titled("Западная Конференция", rows_ab))
    )
    table = parse_standings_html(html, "hockey/khl")
    assert table is not None
    for row in table.rows:
        assert row.conference == "Западная Конференция"
        assert row.division == "Дивизион Боброва"
    assert [r.division_rank for r in table.rows] == [1, 2]


_GOLD_ROWS = (
    _football_row(301, "Динамо Кр", ["3 : 2", "1 : 2", "0 : 1"], 28, 21, 3, 4, 56, 23, 66)
    + _football_row(302, "Родина", ["1 : 1", "0 : 0"], 28, 15, 8, 5, 44, 30, 53)
)
_SILVER_ROWS = _football_row(303, "Зенит-2", ["3 : 0", "1 : 1"], 28, 18, 6, 4, 50, 25, 60)
_KO_ROWS = (
    '<tr><td><a href="/football/_russia2d/tournament/7130/teams/399/result/" class="table-item">'
    '<span class="table-item__name">Ставрополь</span></a></td><td>2 : 1</td></tr>'
)
_SCROLL_GAP = '<div class="table-scrollable _collapse-columns"><div class="table-scrollable__wrapper">'


def test_standings_football_group_tables_union_and_ko_panel_excluded():
    """Grouped league: no overall table — union the groups, skip the KO bracket."""
    html = (
        _SEASON_EMBED
        + _pane("group",
                _titled("Группа Золото. 1-й этап", _GOLD_ROWS,
                        cls="tournament-title _hidden-td", gap=_SCROLL_GAP)
                + _titled("Группа Серебро. 1-й этап", _SILVER_ROWS,
                          cls="tournament-title _hidden-td", gap=_SCROLL_GAP))
        + _pane("playoff", _titled("Стыковые матчи", _KO_ROWS, cls="tournament-title _sm"))
    )
    table = parse_standings_html(html, "soccer/rus.2.a")
    assert table is not None
    assert [r.provider_id for r in table.rows] == ["301", "302", "303"]
    assert table.rows[0].conference == "Группа Золото. 1-й этап"
    assert table.rows[2].conference == "Группа Серебро. 1-й этап"
    # round-result columns must not leak into И В Н П / points
    top = table.rows[0]
    assert (top.played, top.won, top.drawn, top.lost) == (28, 21, 3, 4)
    assert (top.goals_for, top.goals_against, top.points) == (56, 23, 66)


def test_standings_single_year_season_expands_by_sport():
    """Stage 19 live-check: Вторая лига Б spells the season "2026" only."""
    embed = '<script>{"activeTournament":{"year":"2026","tournamentId":"t1"},"menu":[]}</script>'
    html = (
        embed
        + _pane("group",
                _titled("Группа 1", _GOLD_ROWS, cls="tournament-title _hidden-td", gap=_SCROLL_GAP))
    )
    table = parse_standings_html(html, "soccer/rus.2.b")
    assert table is not None
    assert table.season == "2026/2027"  # soccer counts the start year
    # hockey/basketball pages count the end year; unknown sports stay None
    assert _season(embed, "hockey") == "2025/2026"
    assert _season(embed, "tennis") is None


def test_standings_ko_titles_skipped_on_tabless_pages():
    """Without tab markers the whole page is the table — KO titles still excluded."""
    html = (
        _SEASON_EMBED
        + _titled("Группа Золото. 1-й этап", _GOLD_ROWS)
        + _titled("Финал четырёх", _KO_ROWS)
    )
    table = parse_standings_html(html, "soccer/rus.2.b")
    assert table is not None
    assert [r.provider_id for r in table.rows] == ["301", "302"]


async def test_second_league_a_resolves_russia2d_tournament():
    """End-to-end: soccer/rus.2.a -> «Россия — Leon-Вторая лига А» -> grouped table."""
    def h(request: httpx.Request) -> httpx.Response:
        if "/stat/tournament/search/" in request.url.path:
            return httpx.Response(200, json=[{
                "label": "football", "name": "Футбол",
                "tournaments": [{
                    "name": "Россия — Leon-Вторая лига А",
                    "link": "/football/_russia2d/tournament/7130/",
                }],
            }])
        if "/football/_russia2d/tournament/7130/table/" in request.url.path:
            html = _SEASON_EMBED + _pane("group", _titled(
                "Группа Золото. 1-й этап", _GOLD_ROWS,
                cls="tournament-title _hidden-td", gap=_SCROLL_GAP))
            return httpx.Response(200, text=html, headers={"content-type": "text/html"})
        return httpx.Response(200, text="<html></html>")

    src = _source(httpx.MockTransport(h))
    assert src.supports("soccer/rus.2.a")
    assert src.supports("soccer/rus.2.b")
    table = await src.fetch_standings("soccer/rus.2.a")
    assert table is not None
    assert table.season == "2026/2027"
    assert {r.conference for r in table.rows} == {"Группа Золото. 1-й этап"}


async def test_unresolved_tournament_logs_warning(caplog):
    """A renamed tournament must surface as a warning, not a silent empty table."""
    import logging

    def h(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[{"label": "football", "name": "Футбол",
                                          "tournaments": []}])

    src = _source(httpx.MockTransport(h))
    with caplog.at_level(logging.WARNING, logger="app.core.sources.championat"):
        table = await src.fetch_standings("soccer/rus.2.a")
    assert table is None
    assert "Вторая лига А" in caplog.text
