"""championat tennis provider tests — offline, from saved fixtures."""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.core.sources import championat_tennis
from app.core.sources.base import RateLimiter, SourceBlockedError
from app.core.sources.championat_tennis import (
    ChampionatTennisSource,
    _league_for,
    _state,
    parse_day,
)

FIXTURES = Path(__file__).parent / "fixtures" / "championat_tennis"

DAY = "2026-02-01"  # date the season fixture was captured for (AO final weekend)


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _source(transport: httpx.MockTransport) -> ChampionatTennisSource:
    """Source with the shared politeness limiter neutralised for tests."""
    championat_tennis._limiter = RateLimiter(0)
    return ChampionatTennisSource(transport=transport)


def _handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == f"/stat/data/{DAY}":
        return httpx.Response(200, json=_fixture("day_2026_02_01"),
                              headers={"content-type": "application/json"})
    return httpx.Response(404)


# ------------------------------------------------------------------ classification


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
def test_league_classification(section, names, expected):
    assert _league_for(section, names) == expected


def test_state_lifecycle():
    assert _state({"flags": {"is_played": 1}}) == "post"
    # cancelled matches carry is_passed -> post, not live
    assert _state({"flags": {"is_passed": 1}, "status": {"label": "cans"}}) == "post"
    assert _state({"flags": {"live": 1}, "status": {"label": "live"}}) == "live"
    # a running set clock keeps the match live even if the flag lags
    assert _state({"flags": {}, "status": {"label": "live"}}) == "live"
    assert _state({"flags": {}, "status": {"label": "fin"}}) == "post"
    assert _state({"flags": {}, "status": {"label": "cans"}}) == "post"
    assert _state({"flags": {}, "status": {}}) == "pre"


# ----------------------------------------------------------------------- parsing


def test_parse_day_maps_atp_and_wta():
    games = parse_day(_fixture("day_2026_02_01"))
    assert games
    assert {g.league_id for g in games} == {"tennis/atp", "tennis/wta"}
    for g in games:
        assert g.id.startswith("championat_tennis:tennis:")
        assert g.home is not None and g.away is not None
        assert g.home.provider == "championat_tennis"
        assert ":" in g.title  # "{Tournament}: {A} - {B}"


def test_parse_day_grandslam_final_record():
    """The AO men's final: name-driven WTA/ATP split, set scores, winner."""
    games = parse_day(_fixture("day_2026_02_01"))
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


def test_parse_day_wta_grandslam():
    games = parse_day(_fixture("day_2026_02_01"))
    final = next(g for g in games if "1535560" in g.id)
    assert final.league_id == "tennis/wta"  # «Australian Open — девушки»
    assert final.away.winner and not final.home.winner


def test_parse_day_cancelled_match_is_post_without_scores():
    games = parse_day(_fixture("day_2026_02_01"))
    cancelled = next(g for g in games if "1535580" in g.id)
    assert cancelled.league_id == "tennis/atp"
    assert cancelled.state == "post"
    assert cancelled.home.score is None and cancelled.away.score is None
    assert not cancelled.home.winner and not cancelled.away.winner
    # no set line -> status_text falls back to the round name
    assert cancelled.status_text == "1-й круг"


def test_parse_day_offseason_has_no_tennis():
    """Off-season days simply carry no tennis block (live-checked 22.12.2026)."""
    assert parse_day(_fixture("day_offseason")) == []
    assert parse_day({}) == []


# ------------------------------------------------------------------- fetch flow


def test_supports_is_strict():
    source = _source(httpx.MockTransport(_handler))
    assert source.supports("tennis/atp")
    assert source.supports("tennis/wta")
    for lid in ("hockey/khl", "tennis", "tennis/mixed", "mma/ufc", ""):
        assert not source.supports(lid)


async def test_fetch_flow():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _handler(request)

    source = _source(httpx.MockTransport(handler))
    result = await source.fetch(["tennis/atp", "tennis/wta"], DAY)
    assert result.games
    assert {g.league_id for g in result.games} == {"tennis/atp", "tennis/wta"}
    assert not result.warnings
    # SSO cookie and browser UA must travel with the request
    assert seen[0].headers.get("cookie") == "unity_pause_sso=1"
    assert "User-Agent" in seen[0].headers


async def test_fetch_skips_unsupported_league_without_calling():
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return _handler(request)

    source = _source(httpx.MockTransport(handler))
    result = await source.fetch(["hockey/khl"], DAY)
    assert result.games == []
    assert calls == []  # nothing was fetched for a league we do not serve


async def test_fetch_blocked_403():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403)

    source = _source(httpx.MockTransport(handler))
    with pytest.raises(SourceBlockedError):
        await source.fetch(["tennis/atp"], DAY)


async def test_fetch_degrades_to_warning():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    source = _source(httpx.MockTransport(handler))
    result = await source.fetch(["tennis/atp", "tennis/wta"], DAY)
    assert result.games == []
    assert result.warnings
