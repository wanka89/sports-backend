"""Jolpica provider — F1 calendar and drivers' championship.

Jolpica (``api.jolpi.ca/ergast/f1``) is the open-source successor of the
retired Ergast F1 API: plain JSON, no key, no cookie wall. Endpoints used
(verified live 2026-12-22, all HTTP 200):

* ``/current.json`` — the current season's calendar in
  ``MRData.RaceTable`` (``season`` + ``Races``; the 2026 season has 23
  races). Each race carries ``season``, ``round``, ``raceName``,
  ``Circuit.Location`` and the start ``date`` (``YYYY-MM-DD``) + ``time``
  (``HH:MM:SSZ``); session sub-documents (practice/qualifying) are ignored.
  A not-yet-started season answers with an empty list (``2027`` → ``Races:
  []``), which parses to no games rather than an error.
* ``/{season}/driverStandings.json`` — the season's championship table in
  the new ``MRData.StandingsTable.StandingsLists[0].DriverStandings``
  shape: per entry ``position``/``points``/``wins`` plus the nested
  ``Driver`` (id, names, nationality). Live-probe note: the round-suffixed
  form ``/{season}/driverStandings/1.json`` does *not* mean "after round 1"
  — the trailing number selects a *window of positions* (``/1.json`` →
  entry #1 only, ``/5.json`` → entry #5 only), so the bare path is what
  returns the full table and what this source requests.

Mapping: one race = one event-style :class:`GameRecord`, exactly like the
existing racing rows from espn (catalog ``event=True`` leagues carry no
teams): title-only, no home/away sides — ``persist`` handles title-only
games, and the task's "one SideRecord" idea has no consumer in the schema,
so we follow the established event pattern instead. Ids are namespaced
``jolpica:f1:{season}:{round}``; titles are ``F1 {season} Round {round}:
{raceName}`` (e.g. "F1 2026 Round 23: Abu Dhabi Grand Prix"). ``start_ms``
comes from the race ``date``+``time`` (UTC); ``state`` is ``pre`` before
the start moment and ``post`` after — there is no live phase yet (that is
the planned OpenF1 integration), and ``end_ms`` stays ``None``.

Fetch strategy: a single ``/current.json`` call per pass; a pass emits the
races whose ``date`` equals the requested day — the same day-window
semantics as the ESPN scoreboard (practice/qualifying sessions of the same
weekend are not separate entries). The parsed RaceTable is cached on the
instance so :meth:`JolpicaSource.fetch_standings` can resolve the season
without a second request; instances are per-pass, so the cache never goes
stale across passes.

Standings: the drivers' championship, one table per season (position,
points, wins; the driver as the "club"). ``constructorStandings`` is
available at ``/{season}/constructorStandings.json`` too but deliberately
not fetched — the drivers' table is the headline, and it keeps the pass at
two requests.

As everywhere: 403/429 raises :class:`SourceBlockedError` (the collector
records a ≥1 h block), any other failure degrades to warnings / ``None``.
"""
from __future__ import annotations

import datetime as dt

import httpx

from app.config import get_settings
from app.core.sources.base import (
    GameRecord,
    RateLimiter,
    Source,
    SourceBlockedError,
    SourceResult,
    StandingRow,
    StandingTable,
)

PROVIDER = "jolpica"

#: the one league this source serves — strict, nothing else
LEAGUE_ID = "racing/f1"

BASE_URL = "https://api.jolpi.ca/ergast/f1"
CURRENT_URL = BASE_URL + "/current.json"
STANDINGS_URL = BASE_URL + "/{season}/driverStandings.json"

#: Jolpica sits behind Cloudflare and 403s browser-spoofing UAs (their TLS
#: fingerprint doesn't match Chrome) but honours honest bot identities —
#: verified live 22.12.2026. Never fall back to settings.user_agent here.
USER_AGENT = "sports-backend/1.0 (+https://github.com/wanka89/sports-backend)"

#: shared politeness limiter (stage-4 rules) — tests swap this for RateLimiter(0)
_limiter: RateLimiter | None = None


def _get_limiter() -> RateLimiter:
    global _limiter
    if _limiter is None:
        _limiter = RateLimiter(get_settings().provider_call_interval_seconds)
    return _limiter


# --------------------------------------------------------------------- pure parsers


def _to_int(value: object) -> int:
    """Ergast serialises every number as a string; garbage becomes 0."""
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return 0


def _start_ms(race: dict) -> int | None:
    """Race start in epoch ms from ``date`` + ``time`` (UTC), or None."""
    date = str(race.get("date") or "")
    if not date:
        return None
    tm = str(race.get("time") or "00:00:00Z")
    try:
        start = dt.datetime.fromisoformat(f"{date}T{tm}")
    except ValueError:
        return None
    if start.tzinfo is None:  # defensive: Ergast always sends the Z suffix
        start = start.replace(tzinfo=dt.UTC)
    return int(start.timestamp() * 1000)


def parse_race_table(payload: dict, *, day: str | None = None,
                     now_ms: int | None = None) -> list[GameRecord]:
    """RaceTable → event-style GameRecords (one per race), day-filtered.

    ``day`` (``YYYY-MM-DD``) keeps only the races starting that day;
    ``now_ms`` decides pre/post around the start moment (default: now).
    Races without a usable date/round are kept with ``time_valid=False``
    so the calendar never silently loses a round.
    """
    table = (payload.get("MRData") or {}).get("RaceTable") or {}
    races = table.get("Races") or []
    if now_ms is None:
        now_ms = int(dt.datetime.now(dt.UTC).timestamp() * 1000)
    games: list[GameRecord] = []
    for race in races:
        if not isinstance(race, dict):
            continue
        season = str(race.get("season") or table.get("season") or "")
        round_ = str(race.get("round") or "")
        race_name = str(race.get("raceName") or "")
        if day is not None and str(race.get("date") or "") != day:
            continue
        start = _start_ms(race)
        games.append(
            GameRecord(
                id=f"jolpica:f1:{season}:{round_}",
                league_id=LEAGUE_ID,
                source=PROVIDER,
                # event-style: the race *is* the game, no home/away sides
                title=f"F1 {season} Round {round_}: {race_name}".strip(),
                start_ms=start or 0,
                end_ms=None,
                state="post" if start is not None and start <= now_ms else "pre",
                time_valid=start is not None,
                all_day=start is None,
            )
        )
    return games


def parse_driver_standings(payload: dict) -> StandingTable | None:
    """``/{season}/driverStandings.json`` payload → one StandingTable.

    New StandingsLists shape (see module docstring); ``None`` when the
    payload carries no list or no season key.
    """
    table = (payload.get("MRData") or {}).get("StandingsTable") or {}
    lists = table.get("StandingsLists") or []
    if not lists:
        return None
    first = lists[0] or {}
    season = str(table.get("season") or first.get("season") or "")
    if not season:
        return None
    rows: list[StandingRow] = []
    for entry in first.get("DriverStandings") or []:
        driver = entry.get("Driver") or {}
        provider_id = str(driver.get("driverId") or "")
        name = " ".join(filter(None, (str(driver.get("givenName") or ""),
                                      str(driver.get("familyName") or "")))).strip()
        rows.append(
            StandingRow(
                provider=PROVIDER,
                league_id=LEAGUE_ID,
                season=season,
                provider_id=provider_id,
                name=name or provider_id,
                position=_to_int(entry.get("position")),
                won=_to_int(entry.get("wins")),
                points=_to_int(entry.get("points")),
            )
        )
    rows.sort(key=lambda r: r.position)
    return StandingTable(league_id=LEAGUE_ID, season=season, rows=rows)


# ------------------------------------------------------------------------ source class


class JolpicaSource(Source):
    """Jolpica client: current-season F1 calendar + drivers' standings."""

    name = PROVIDER

    def __init__(self, timeout: float | None = None, user_agent: str | None = None,
                 transport: httpx.AsyncBaseTransport | None = None):
        settings = get_settings()
        self._timeout = timeout or settings.http_timeout_seconds
        self._user_agent = user_agent or USER_AGENT
        self._transport = transport  # tests inject MockTransport here
        self._race_table: dict = {}  # this pass's RaceTable, for season lookup

    def _headers(self) -> dict[str, str]:
        return {
            "User-Agent": self._user_agent,
            "Accept": "application/json",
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

    def supports(self, league_id: str) -> bool:
        return league_id == LEAGUE_ID

    async def fetch(self, leagues: list[str], day: str) -> SourceResult:
        """Games for ``day``: the F1 races starting exactly that day.

        One ``/current.json`` request per pass regardless of scope; blocking
        (403/429) propagates so the collector records it, any other failure
        lands in ``warnings``.
        """
        result = SourceResult(provider=self.name)
        if LEAGUE_ID not in leagues:
            return result
        try:
            dt.datetime.strptime(day, "%Y-%m-%d")
        except ValueError:
            result.warnings.append(f"bad day: {day!r}")
            return result
        try:
            payload = await self._get(CURRENT_URL)
        except SourceBlockedError:
            raise  # blocking is pass-level: the collector must record it
        except Exception as exc:  # noqa: BLE001 - a broken feed must not sink the pass
            result.warnings.append(f"current.json failed: {exc!r}")
            return result
        table = (payload.get("MRData") or {}).get("RaceTable") or {}
        self._race_table = table if isinstance(table, dict) else {}
        result.games = parse_race_table(payload, day=day)
        return result

    async def fetch_standings(self, league_id: str) -> StandingTable | None:
        """Drivers' championship for the current season, or ``None``.

        Season comes from this pass's cached RaceTable, else one extra
        ``/current.json`` probe. Blocking propagates; other failures give
        ``None`` (never a crash).
        """
        if not self.supports(league_id):
            return None
        try:
            season = str(self._race_table.get("season") or "")
            if not season:
                payload = await self._get(CURRENT_URL)
                season = str((payload.get("MRData") or {}).get("RaceTable", {}).get("season") or "")
            if not season:
                return None
            standings = await self._get(STANDINGS_URL.format(season=season))
        except SourceBlockedError:
            raise
        except Exception:  # noqa: BLE001 - unreachable source == None table, never a crash
            return None
        return parse_driver_standings(standings)