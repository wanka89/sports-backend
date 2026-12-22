"""ESPN-MMA provider — UFC fight cards from ESPN's public site API.

The MMA scoreboard (``site.api.espn.com/apis/site/v2/sports/mma/ufc/
scoreboard?dates=YYYYMMDD``) is the same plain-JSON feed as the team-sport
scoreboards, but it serves fight cards: every ``events[]`` entry is one
tournament (usually one per day) and its ``competitions[]`` is the *whole*
card (9-14 bouts), each bout with both fighters inlined — verified live
2026-12-22 against scheduled and finished events:

    events[i]: id, name ("UFC Fight Night: Rodriguez vs. Garcia"), date
      competitions[j]:
        id, date ("2027-01-16T22:00Z"),
        type.abbreviation ("W Strawweight")     -- the weight class
        status.type.state ("pre" | "in" | "post")
        competitors[2]:  id (= athlete id), order (1|2), winner (bool),
          athlete.displayName / athlete.shortName ("K. Kowalkiewicz"),
          records[0].summary ("16-10-0")

One request per day therefore yields every game: a bout is one game
(``espnmma:mma:{event_id}:{competition_id}``), the two fighters are the
home/away sides (``order`` 1 = home), and ``winner`` marks the victor once
the bout is over. Scheduled bouts carry no winner yet (both ``False``).

Why not the core API (``sports.core.api.espn.com``): probed live on the same
day, its season list (``seasons/{year}/types/2/events``) returns bare ``$ref``
stubs, and an event's card links out every athlete, record and status
separately — resolving one event costs ~2N+1 extra requests (~40 bouts' worth
of $refs at the politeness interval). The site scoreboard already carries the
identical data inline — the full card even on the event day itself — so the
provider sticks to the single scoreboard request and no season cache.

Scope is exactly one league (``mma/ufc``, strict ``supports()``); UFC has no
standings table.
"""
from __future__ import annotations

import datetime as dt

import httpx

from app.config import get_settings
from app.core.sources.base import (
    GameRecord,
    RateLimiter,
    SideRecord,
    Source,
    SourceBlockedError,
    SourceResult,
    StandingTable,
)

PROVIDER = "espnmma"

#: The one league this provider owns (assignment.py routes mma/ufc here).
LEAGUE_ID = "mma/ufc"
LEAGUE_IDS: tuple[str, ...] = (LEAGUE_ID,)

#: site-API scoreboard for one day — the whole UFC card rides along
SCOREBOARD_URL = ("https://site.api.espn.com/apis/site/v2/sports/mma/ufc/"
                  "scoreboard?dates={yyyymmdd}")

#: ESPN shares the limiter across this provider's endpoints
_limiter: RateLimiter | None = None


def _get_limiter() -> RateLimiter:
    global _limiter
    if _limiter is None:
        _limiter = RateLimiter(get_settings().provider_call_interval_seconds)
    return _limiter


# ------------------------------------------------------------------------ parsing


def _state(raw: object) -> str:
    """ESPN core/scoreboard state names -> the shared pre/live/post trio."""
    return {"in": "live", "post": "post"}.get(str(raw or ""), "pre")


def _start_ms(value: object) -> int | None:
    """ISO timestamp ("2027-01-16T22:00Z") -> UTC epoch millis, or None."""
    if not value:
        return None
    try:
        when = dt.datetime.fromisoformat(str(value))  # py3.11+ parses the "Z" suffix
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.UTC)
    return int(when.timestamp() * 1000)


def _fighter(entry: dict) -> SideRecord | None:
    """One competitor entry -> SideRecord; ``None`` when it has no name."""
    athlete = entry.get("athlete") or {}
    name = athlete.get("displayName") or athlete.get("fullName") or ""
    if not name:
        return None
    provider_id = entry.get("id") or athlete.get("id")
    return SideRecord(
        provider=PROVIDER,
        provider_id=str(provider_id) if provider_id else None,
        name=name,
        short_name=athlete.get("shortName"),
        winner=bool(entry.get("winner")),
    )


def _sides(competitors: object) -> tuple[SideRecord | None, SideRecord | None]:
    """The bout's two fighters -> (home, away); ``order`` 1 is the home side.

    ESPN lists the competitors in no fixed position (order 2 may come first),
    so placement keys on the ``order`` field, falling back to list position.
    """
    home: SideRecord | None = None
    away: SideRecord | None = None
    for entry in competitors or []:
        if entry.get("type") not in (None, "athlete"):
            continue  # teams/coaches never appear here, but stay defensive
        side = _fighter(entry)
        if side is None:
            return None, None
        if entry.get("order") == 2 and away is None:
            away = side
        elif home is None:
            home = side
        elif away is None:
            away = side
    return home, away


def _to_game(event: dict, comp: dict) -> GameRecord | None:
    """One competition (bout) -> GameRecord, or ``None`` when unusable."""
    event_id = str(event.get("id") or "")
    comp_id = str(comp.get("id") or "")
    if not event_id or not comp_id:
        return None
    start = _start_ms(comp.get("date") or event.get("date"))
    if start is None:
        return None  # no usable start time — same rule as espn.py
    home, away = _sides(comp.get("competitors"))
    if home is None or away is None:
        return None
    status = comp.get("status") or event.get("status") or {}
    weight = (comp.get("type") or {}).get("abbreviation") \
        or (comp.get("type") or {}).get("text")
    return GameRecord(
        id=f"{PROVIDER}:mma:{event_id}:{comp_id}",
        league_id=LEAGUE_ID,
        source=PROVIDER,
        start_ms=start,
        state=_state((status.get("type") or {}).get("state")),
        end_ms=None,
        status_text=weight,
        title=f"{event.get('name') or 'UFC'}: {home.name} vs {away.name}",
        home=home,
        away=away,
        all_day=False,
        time_valid=True,
    )


def parse_scoreboard(payload: dict) -> list[GameRecord]:
    """UFC scoreboard JSON -> GameRecords, one per bout on the day's card(s)."""
    games: list[GameRecord] = []
    seen: set[str] = set()
    for event in (payload or {}).get("events") or []:
        for comp in event.get("competitions") or []:
            game = _to_game(event, comp)
            if game is not None and game.id not in seen:
                seen.add(game.id)
                games.append(game)
    return games


# ------------------------------------------------------------------------ source class


class EspnMmaSource(Source):
    """ESPN site-API client: the day's UFC fight card in one request."""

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
        """Strict: this provider serves the UFC fight card and nothing else."""
        return league_id in LEAGUE_IDS

    async def fetch(self, leagues: list[str], day: str) -> SourceResult:
        """The whole fight card for ``day`` — one scoreboard request.

        Never raises except on blocking (403/429), which must propagate so
        the collector records the block.
        """
        result = SourceResult(provider=self.name)
        wanted = [lid for lid in leagues if self.supports(lid)]
        if not wanted:
            return result
        try:
            stamp = dt.datetime.strptime(day, "%Y-%m-%d")
        except ValueError:
            result.warnings.append(f"espnmma: bad day {day!r}")
            return result
        try:
            payload = await self._get(SCOREBOARD_URL.format(yyyymmdd=f"{stamp:%Y%m%d}"))
        except SourceBlockedError:
            raise  # blocking is pass-level: the collector must record it
        except Exception as exc:  # noqa: BLE001 - one bad day == warning, never a crash
            result.warnings.append(f"espnmma: scoreboard failed: {exc!r}")
            return result
        result.games = parse_scoreboard(payload)
        return result

    async def fetch_standings(self, league_id: str) -> StandingTable | None:
        """Always ``None``: UFC has no standings table."""
        return None
