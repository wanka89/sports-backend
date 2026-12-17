"""Premier League (Pulselive SDP) provider — the FA Cup calendar.

premierleague.com's site API is plain JSON with no auth:

* ``/api/v2/matches?competition=1&season=YYYY&_limit=200`` — the English FA
  Cup grid for one season: every tie of every round (``phase``), both clubs
  with stable ids and badge URLs, kickoff as **London wall time**, score +
  minute while in play, final score and penalty-shootout outcome when
  finished. Without an explicit ``_limit`` the API pages 10 rows at a time;
  the cursor is ``pagination._next``, replayed as ``&_next=<token>`` (a
  plain ``next=`` is ignored — verified live).

Scope: the FA Cup only (competition 1) — the catalog's ``soccer/eng.fa``.
Assignment (stage 18а) puts premierleague ahead of ESPN: premierleague owns
the games every pass while enabled, ESPN backs it up when premierleague is
blocked (403/429) or switched off. The Championship (competition 10) is
already ESPN's — deliberately not collected here.

Two quirks this provider handles:

* ``kickoff`` is naive local time (``Europe/London``); it is converted to UTC
  with ``zoneinfo`` (the ``tzdata`` package on Windows). Without a tz database
  we approximate British summer time (+1 from March to October).
* Cup ties can be drawn after 90/120 minutes — the winner is whoever
  progresses on penalties (``resultType == "PenaltyShootout"`` with
  ``homePenaltyScore``/``awayPenaltyScore``), so a level score line alone
  never marks a winner.

The season payload is cached in-process (30 s when the requested day is
today, 10 minutes otherwise) so the 60-second live pass costs one request
per cache window, not one per minute.

All parsing is pure functions over the payload; tests run offline from saved
fixtures with an injected ``MockTransport``.
"""
from __future__ import annotations

import datetime as dt
import time
import zoneinfo

import httpx

from app.config import get_settings
from app.core.espn_localize import CLUB_RU
from app.core.sources.base import (
    GameRecord,
    RateLimiter,
    SideRecord,
    Source,
    SourceBlockedError,
    SourceResult,
    StandingTable,
)

PROVIDER = "premierleague"
BASE = "https://sdp-prem-prod.premier-league-prod.pulselive.com/api/v2"
MATCHES_URL = BASE + "/matches?competition={competition}&season={season}&_limit=200"
MATCHES_NEXT_URL = BASE + "/matches?competition={competition}&season={season}&_limit=200&_next={token}"
BADGE_URL = "https://resources.premierleague.com/premierleague/badges/t{club_id}.svg"

#: catalog league id -> SDP competition id. The FA Cup only (stage 18а).
LEAGUE_TARGETS: dict[str, int] = {"soccer/eng.fa": 1}

#: pagination safety cap, and cache lifetimes (seconds on the monotonic clock)
_MAX_PAGES = 12
_TODAY_TTL = 30.0
_SEASON_TTL = 600.0

#: (competition, season) -> (expires_at, raw match dicts); tests clear it
_season_cache: dict[tuple[int, int], tuple[float, list[dict]]] = {}

#: one limiter shared by every PremierleagueSource instance (stage-4 politeness)
_limiter: RateLimiter | None = None


def _get_limiter() -> RateLimiter:
    global _limiter
    if _limiter is None:
        _limiter = RateLimiter(get_settings().provider_call_interval_seconds)
    return _limiter


try:
    _LONDON: dt.tzinfo | None = zoneinfo.ZoneInfo("Europe/London")
except zoneinfo.ZoneInfoNotFoundError:  # no tz database on this host (Windows w/o tzdata)
    _LONDON = None


def _season_for_day(day: dt.date) -> int:
    """Date -> SDP season id that owns it (an English season starts in July).

    December 2026 belongs to season 2026; January 2027 still belongs to it
    (the cup runs autumn–spring); July 2027 opens season 2027.
    """
    return day.year if day.month >= 7 else day.year - 1


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _start_ms(kickoff: str | None) -> tuple[int | None, bool]:
    """Kickoff (naive Europe/London wall time) -> (epoch millis, valid)."""
    if not kickoff:
        return None, False
    try:
        when = dt.datetime.strptime(kickoff, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None, False
    if _LONDON is not None:
        when = when.replace(tzinfo=_LONDON)
    else:  # British summer-time approximation: BST (+1) March through October
        when = when.replace(tzinfo=dt.timezone(
            dt.timedelta(hours=1 if 3 <= when.month <= 10 else 0)))
    return int(when.timestamp() * 1000), True


def _state(period: str | None) -> str:
    """SDP ``period`` -> our pre/live/post lifecycle.

    "PreMatch" is the schedule, "FullTime" is final; anything else (halves,
    extra time) means the ball is rolling.
    """
    if period == "PreMatch":
        return "pre"
    if period == "FullTime":
        return "post"
    return "live"


def _side_record(team: dict | None, with_score: bool) -> SideRecord | None:
    """One club -> SideRecord (stable id + badge artwork + RU name when known)."""
    if not team:
        return None
    club_id = team.get("id")
    name = team.get("name") or ""
    known_id = club_id not in (None, "")
    return SideRecord(
        provider=PROVIDER,
        provider_id=str(club_id) if known_id else None,
        name=name,
        name_ru=CLUB_RU.get(name) or None,  # EPL clubs get RU names for free
        short_name=team.get("shortName") or None,
        logo_url=BADGE_URL.format(club_id=club_id) if known_id else None,
        score=str(team["score"]) if with_score and _int(team.get("score")) is not None else None,
    )


def _to_game(match: dict, league_id: str) -> GameRecord | None:
    """Map one SDP tie to a GameRecord; ``None`` if unusable."""
    sport = league_id.split("/", 1)[0]
    start_ms, time_valid = _start_ms(match.get("kickoff"))
    if start_ms is None:
        return None
    state = _state(match.get("period"))
    home = _side_record(match.get("homeTeam"), state != "pre")
    away = _side_record(match.get("awayTeam"), state != "pre")
    if home is None or away is None:
        return None

    # Cup winner: higher score at full time; a drawn tie is decided on
    # penalties — the shootout scores live on the match itself.
    if state == "post":
        hs, as_ = _int((match.get("homeTeam") or {}).get("score")), \
            _int((match.get("awayTeam") or {}).get("score"))
        if hs is not None and as_ is not None:
            if hs > as_:
                home.winner = True
            elif as_ > hs:
                away.winner = True
            elif match.get("resultType") == "PenaltyShootout":
                hp, ap = _int(match.get("homePenaltyScore")), _int(match.get("awayPenaltyScore"))
                if hp is not None and ap is not None and hp > ap:
                    home.winner = True
                elif hp is not None and ap is not None and ap > hp:
                    away.winner = True

    clock = (match.get("clock") or "").strip()
    status_text = f"{clock}′" if state == "live" and clock.isdigit() else None

    return GameRecord(
        id=f"{PROVIDER}:{sport}:{match.get('matchId')}",
        league_id=league_id,
        source=PROVIDER,
        start_ms=start_ms,
        state=state,
        status_text=status_text,
        title=f"{home.name} — {away.name}" if home.name and away.name else "",
        home=home,
        away=away,
        time_valid=time_valid,
    )


def parse_matches(rows: list[dict], league_id: str, day: str | None = None) -> list[GameRecord]:
    """Raw SDP match dicts -> GameRecords; ``day`` filters to that local date.

    The kickoff string keeps its London wall-clock date, so the day filter is
    a plain string comparison — no timezone edge cases at midnight.
    """
    games: list[GameRecord] = []
    for match in rows:
        if day is not None and not str(match.get("kickoff") or "").startswith(day):
            continue
        game = _to_game(match, league_id)
        if game is not None:
            games.append(game)
    return games


# ------------------------------------------------------------------------ source class


class PremierleagueSource(Source):
    """Premier League site-API client: FA Cup season grid, cached per season."""

    name = PROVIDER

    def __init__(self, timeout: float | None = None, user_agent: str | None = None,
                 transport: httpx.AsyncBaseTransport | None = None):
        settings = get_settings()
        self._timeout = timeout or settings.http_timeout_seconds
        self._user_agent = user_agent or settings.user_agent
        self._transport = transport  # tests inject MockTransport here

    def _headers(self) -> dict[str, str]:
        return {
            "User-Agent": self._user_agent,
            "Accept": "application/json",
            "Referer": "https://www.premierleague.com/",
        }

    async def _get(self, url: str) -> dict:
        """GET with politeness/cap/blocking rules; raises on 403/429."""
        await _get_limiter().wait()  # stage-4 politeness: min gap between calls
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport,
                                     headers=self._headers(), follow_redirects=True) as client:
            resp = await client.get(url)
            if resp.status_code in (403, 429):
                raise SourceBlockedError(resp.status_code, PROVIDER)
            resp.raise_for_status()
            limit = get_settings().max_response_bytes
            if len(resp.content) > limit:
                raise RuntimeError(f"response too large: {len(resp.content)} > {limit}")
            ctype = resp.headers.get("content-type", "")
            if "json" not in ctype:
                raise RuntimeError(f"expected JSON, got {ctype!r}")
            return resp.json()

    async def _season_rows(self, competition: int, season: int, ttl: float) -> list[dict]:
        """Whole-season match list, cached; follows the ``_next`` cursor."""
        now = time.monotonic()
        hit = _season_cache.get((competition, season))
        if hit and hit[0] > now:
            return hit[1]
        rows: list[dict] = []
        url = MATCHES_URL.format(competition=competition, season=season)
        for _ in range(_MAX_PAGES):
            payload = await self._get(url)
            rows.extend(payload.get("data") or [])
            token = (payload.get("pagination") or {}).get("_next")
            if not token:
                break
            url = MATCHES_NEXT_URL.format(
                competition=competition, season=season, token=token)
        _season_cache[(competition, season)] = (now + ttl, rows)
        return rows

    def supports(self, league_id: str) -> bool:
        return league_id in LEAGUE_TARGETS

    async def fetch(self, leagues: list[str], day: str) -> SourceResult:
        """FA Cup ties for ``day``; one (cached) request per season.

        Never raises for payload problems: they land in ``warnings``. Blocking
        (403/429) propagates — the collector must record it.
        """
        result = SourceResult(provider=self.name)
        wanted = [lid for lid in leagues if self.supports(lid)]
        if not wanted:
            return result
        try:
            stamp = dt.date.fromisoformat(day)
        except ValueError:
            result.warnings.append(f"bad day: {day!r}")
            return result
        today = dt.date.today()
        ttl = _TODAY_TTL if stamp == today else _SEASON_TTL
        for league_id in wanted:
            competition = LEAGUE_TARGETS[league_id]
            season = _season_for_day(stamp)
            try:
                rows = await self._season_rows(competition, season, ttl)
            except SourceBlockedError:
                raise
            except Exception as exc:  # noqa: BLE001 - one season must not sink the pass
                result.warnings.append(f"FA Cup season {season} failed: {exc!r}")
                continue
            result.games.extend(parse_matches(rows, league_id, day))
        return result

    async def fetch_standings(self, league_id: str) -> StandingTable | None:
        """Always ``None`` — the FA Cup is a knockout, it has no league table."""
        return None