"""MatchTV provider.

One request covers everything this stage needs:

* ``/api/v1/games/match-center?date=YYYYMMDD`` — the whole day's feed grouped
  by sport and championship, with live scores, event states (FUTURE/LIVE/END),
  period clock text, winners and club icons (sportbox CDN). No auth, no cookie
  wall — plain JSON.

League mapping goes through the championship display name: MatchTV titles are
stable enough ("ВХЛ. 2026-27. Декабрь", "Чемпионат Польши 2026-27. Тур 4") to
anchor on a sport label + a name keyword, like championat does with its URL
section. Championships we do not serve are skipped silently.

MatchTV only serves the catalog's ``matchtv.*`` leagues (VHL/MHL/WHL/VTB/
Ekstraklasa): KHL/NHL/RPL are already collected from championat and sports.ru,
and duplicating their games adds noise without adding coverage.

Standings are deliberately **not** collected from MatchTV in this stage: its
season registry (``/api/v1/seasons/list`` + ``/{seasonId}/tables``) only covers
the big leagues (RPL/KHL/NHL/MHL/VTB) that championat/sports.ru already fill,
and answers 404 for exactly the leagues this provider exists for (ВХЛ/ЖХЛ/
Экстракласса — checked live against the production host). Revisit when the
season ids for the junior leagues become discoverable.

All parsing is pure functions over the payload; tests run offline from a saved
fixture with an injected ``MockTransport``.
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

PROVIDER = "matchtv"
BASE = "https://matchtv.ru"
DAY_URL = BASE + "/api/v1/games/match-center?date={yyyymmdd}"

#: MatchTV sport label -> catalog sport
SPORT_BY_LABEL = {"SOCCER": "soccer", "HOCKEY": "hockey", "BASKETBALL": "basketball"}

#: catalog league id -> (MatchTV sport label, championship-name keyword).
#: The sport label disambiguates look-alikes ("ВТБ" never matches a hockey
#: championship), the keyword keeps cups out ("Кубок Польши" vs "Чемпионат
#: Польши").
LEAGUE_KEYWORDS: dict[str, tuple[str, str]] = {
    "hockey/matchtv.vhl": ("HOCKEY", "ВХЛ"),
    "hockey/matchtv.mhl": ("HOCKEY", "МХЛ"),
    "hockey/matchtv.whl": ("HOCKEY", "ЖХЛ"),
    "basketball/matchtv.vtb": ("BASKETBALL", "ВТБ"),
    "soccer/matchtv.pol.1": ("SOCCER", "Чемпионат Польши"),
}

#: one limiter shared by every MatchtvSource instance (stage-4 politeness)
_limiter: RateLimiter | None = None


def _get_limiter() -> RateLimiter:
    global _limiter
    if _limiter is None:
        _limiter = RateLimiter(get_settings().provider_call_interval_seconds)
    return _limiter


def _league_for_championship(sport_label: str, name: str) -> str | None:
    """Map a championship node to a catalog league id, or ``None``."""
    for league_id, (sl, keyword) in LEAGUE_KEYWORDS.items():
        if sl == sport_label and keyword in name:
            return league_id
    return None


def _state(event_state: str | None) -> str:
    """MatchTV eventState -> our pre/live/post lifecycle.

    Unknown states (postponements, cancellations) stay "pre": we never claim a
    game is live or finished on a guess.
    """
    if event_state == "LIVE":
        return "live"
    if event_state == "END":
        return "post"
    return "pre"


def _start_ms(iso: str | None) -> tuple[int | None, bool]:
    """ISO start time (MatchTV stamps Moscow +03:00) -> (epoch millis, valid).

    ``fromisoformat`` handles the fixed offset natively; no tz database needed.
    """
    if not iso:
        return None, False
    try:
        when = dt.datetime.fromisoformat(iso)
    except ValueError:
        return None, False
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone(dt.timedelta(hours=3)))
    return int(when.timestamp() * 1000), True


def _status_text(event: dict) -> str | None:
    """Live clock text for an in-progress game ("Т2, 90′"), else ``None``."""
    live = event.get("liveTime")
    if not live:
        return None
    title = live.get("title")
    if not title:
        return None
    period = event.get("periodText")
    if period:
        return f"{period}, {title}′"
    return f"{title}′"


def _side_record(participant: dict | None) -> SideRecord | None:
    if not participant:
        return None
    icon = participant.get("icon") or ""
    logo = icon if icon else None
    return SideRecord(
        provider=PROVIDER,
        provider_id=participant.get("id"),
        name=participant.get("name") or "",
        logo_url=logo,
    )


def _scores(side: SideRecord, participant: dict | None) -> None:
    """Attach score to a side; shootouts/extra periods go in parentheses."""
    if not participant:
        return
    score = participant.get("score") or {}
    total = score.get("total")
    extra = score.get("extra")
    if total in (None, ""):
        return
    if extra not in (None, ""):
        side.score = f"{total} ({extra})"
    else:
        side.score = str(total)


def _to_game(event: dict, league_id: str, sport_label: str) -> GameRecord | None:
    """Map one match-center event to a GameRecord; ``None`` if unusable."""
    sport = SPORT_BY_LABEL.get(sport_label, sport_label.lower())
    start_ms, time_valid = _start_ms(event.get("startTime"))
    if start_ms is None:
        return None
    state = _state(event.get("eventState"))

    home = _side_record(event.get("homeParticipant"))
    away = _side_record(event.get("guestParticipant"))
    if state != "pre":
        _scores(home, event.get("homeParticipant"))
        _scores(away, event.get("guestParticipant"))
    if event.get("homeParticipant", {}).get("isWinner") and home is not None:
        home.winner = True
    elif event.get("guestParticipant", {}).get("isWinner") and away is not None:
        away.winner = True

    return GameRecord(
        id=f"{PROVIDER}:{sport}:{event.get('id')}",
        league_id=league_id,
        source=PROVIDER,
        start_ms=start_ms,
        state=state,
        status_text=_status_text(event) if state == "live" else None,
        title=event.get("tour") or "",
        home=home,
        away=away,
        time_valid=time_valid,
    )


def parse_day(payload: dict) -> list[GameRecord]:
    """Match-center JSON -> GameRecords for every league we serve."""
    games: list[GameRecord] = []
    for sport_block in payload.get("result") or []:
        sport_label = sport_block.get("id") or ""
        for champ in sport_block.get("championships") or []:
            league_id = _league_for_championship(sport_label, champ.get("name") or "")
            if league_id is None:
                continue  # championship we do not serve — skip silently
            for event in champ.get("events") or []:
                game = _to_game(event, league_id, sport_label)
                if game is not None:
                    games.append(game)
    return games


# ------------------------------------------------------------------------ source class


class MatchtvSource(Source):
    """MatchTV client: day match-center JSON. Standings not available (see module doc)."""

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
            "Referer": BASE + "/match-center",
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
        return league_id in LEAGUE_KEYWORDS

    async def fetch(self, leagues: list[str], day: str) -> SourceResult:
        """Games for ``day`` across the leagues MatchTV can serve.

        Never raises for payload problems: they land in ``warnings``. Blocking
        (403/429) propagates — the collector must record it.
        """
        result = SourceResult(provider=self.name)
        wanted = [lid for lid in leagues if self.supports(lid)]
        if not wanted:
            return result
        try:
            stamp = dt.datetime.strptime(day, "%Y-%m-%d")
            payload = await self._get(DAY_URL.format(yyyymmdd=f"{stamp:%Y%m%d}"))
        except SourceBlockedError:
            raise
        except Exception as exc:  # noqa: BLE001 - one bad day must not sink the pass
            result.warnings.append(f"match-center failed: {exc!r}")
            return result
        served = set(wanted)
        result.games = [g for g in parse_day(payload) if g.league_id in served]
        return result

    async def fetch_standings(self, league_id: str) -> StandingTable | None:
        """Always ``None`` — see the module docstring for why standings are skipped."""
        return None