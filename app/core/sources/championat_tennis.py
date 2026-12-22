"""championat.com tennis provider (stage 23) — ATP/WTA schedules and results.

Source of truth: the same day-calendar JSON the site itself renders
(``/stat/data/<day>`` behind the ``unity_pause_sso=1`` cookie). Live probes on
22.12.2026 showed the ``/tennis/`` landing page carries no match list at all
(off-season it is pure news; the schedule block championat renders there is
fed by this JSON), so parsing the HTML landing page would be parsing news
headlines — the day feed is the real schedule/results structure, verified
against captured season data (Australian Open, Eastbourne, Båstad...).

Tournament classification into the two catalog leagues:

* the feed's tournament ``link`` / match ``section`` says ``atp`` or ``wta``
  directly — those map 1:1;
* ``grandslam`` covers both tours in one section, so the competition name
  decides: a ``(ж)`` marker or «девушки/женщин» means WTA, anything else
  (``(м)``, plain names) is mapped to **ATP** — an unmarked slam is treated as
  men's rather than dropped, since dropping would silently lose the match;
* other sections (Davis/Fed Cup, Olympic tennis...) are not in the catalog
  and are skipped.

Off-season note: in December the feed simply has no ``tennis`` block (checked
live 22.12.2026) — an empty day is normal, not an error.

All parsing is pure functions over the payload; tests run offline from saved
fixtures with an injected ``MockTransport``.
"""
from __future__ import annotations

import datetime as dt
import logging
import re

import httpx

from app.config import get_settings
from app.core.sources.base import (
    GameRecord,
    RateLimiter,
    SideRecord,
    Source,
    SourceBlockedError,
    SourceResult,
)

log = logging.getLogger(__name__)

PROVIDER = "championat_tennis"
BASE = "https://www.championat.com"
DAY_URL = BASE + "/stat/data/{day}"  # canonical URL: no trailing slash (the
#                                     slashed variant 301-redirects into an SSO wall)
_COOKIE = "unity_pause_sso=1"

#: the only leagues this provider serves (``supports()`` is strict about them)
LEAGUES: frozenset[str] = frozenset({"tennis/atp", "tennis/wta"})

#: Championat times are Moscow wall time (fixed UTC+3, no tz database needed).
_MOSCOW = dt.timezone(dt.timedelta(hours=3))

#: tennis status labels that mean the match is over (or will never be played)
_TERMINAL_LABELS = frozenset({"fin", "cans", "postpon"})

#: WTA markers inside a grand-slam competition name
_WTA_NAME_RE = re.compile(r"\(ж\)|девуш|женщин", re.IGNORECASE)
#: tour section inside a tournament link: /tennis/_atp/tournament/<id>/grid/
_SECTION_RE = re.compile(r"/tennis/_([a-z-]+)/tournament/")

#: one limiter shared by every ChampionatTennisSource instance (stage-4 politeness)
_limiter: RateLimiter | None = None


def _get_limiter() -> RateLimiter:
    global _limiter
    if _limiter is None:
        _limiter = RateLimiter(get_settings().provider_call_interval_seconds)
    return _limiter


# --------------------------------------------------------------------------- parsing


def _league_for(section: str | None, names: list[str]) -> str | None:
    """Map a tennis tournament to a catalog league id, or ``None`` to skip.

    ``section`` comes from the tournament link (``_atp``/``_wta``/
    ``_grandslam``/...); grand slams need the competition name to tell the
    tours apart. Unknown sections (Davis/Fed Cup, Olympic tennis) are not in
    the catalog and are skipped silently.
    """
    if section == "atp":
        return "tennis/atp"
    if section == "wta":
        return "tennis/wta"
    if section == "grandslam":
        # unmarked/unrecognised slam names default to ATP (see module docstring)
        return "tennis/wta" if any(_WTA_NAME_RE.search(n) for n in names) else "tennis/atp"
    return None


def _state(match: dict) -> str:
    """Championat flags/status -> our pre/live/post lifecycle."""
    flags = match.get("flags") or {}
    if flags.get("is_played") or flags.get("is_passed"):
        return "post"
    if flags.get("live"):
        return "live"
    label = str((match.get("status") or {}).get("label") or "").lower()
    if label in _TERMINAL_LABELS:
        return "post"  # finished, cancelled or postponed — done for our purposes
    if label:
        return "live"  # a set clock is running even if the flag lags
    return "pre"


def _start_ms(date_str: str, time_str: str | None) -> tuple[int | None, bool]:
    """MSK wall date+time -> (epoch millis, time_valid); ``None`` ms if unparseable."""
    try:
        base = dt.datetime.strptime(date_str, "%Y-%m-%d")
    except ValueError:
        return None, False
    valid = True
    if time_str:
        try:
            hm = dt.datetime.strptime(time_str.strip(), "%H:%M")
            base = base.replace(hour=hm.hour, minute=hm.minute)
        except ValueError:
            valid = False  # keep the date, flag the time as unreliable
    else:
        valid = False
    return int(base.replace(tzinfo=_MOSCOW).timestamp() * 1000), valid


def _match_slug(match: dict) -> str:
    """Stable id piece from the match URL: ``/tennis/_atp/tournament/80690/match/1535580/``
    -> ``tennis-_atp-tournament-80690-match-1535580``; the bare match id is the
    fallback when the feed omits the link (pre-match rows sometimes do).
    """
    link = (match.get("link") or "").strip()
    if link:
        return link.strip("/").replace("/", "-")
    return str(match.get("id") or "")


def _set_scores(match: dict) -> list[str]:
    """Set-by-set score line (``"6:4 6:0"``) or ``""`` when the feed has none."""
    score = match.get("score") or {}
    direct = score.get("direct") or {}
    return str(direct.get("main") or "")


def _side_record(team: dict | None) -> SideRecord | None:
    """One player side; ``provider_id`` is the championat player id when known."""
    if not team:
        return None
    players = team.get("players") or []
    player_id = str(players[0]["id"]) if players and players[0].get("id") else None
    name = team.get("name") or ""
    if not name and players:
        name = " ".join(p for p in (players[0].get("surname"), players[0].get("name")) if p)
    return SideRecord(provider=PROVIDER, provider_id=player_id, name=name)


def _to_game(match: dict, league_id: str, tournament_name: str) -> GameRecord | None:
    """Map one championat tennis match node to a GameRecord; ``None`` if unusable."""
    teams = match.get("teams") or []
    if len(teams) < 2:
        return None
    start_ms, time_valid = _start_ms(match.get("date") or "", match.get("time"))
    if start_ms is None:
        return None  # without a date the record cannot be placed on the calendar
    state = _state(match)

    home = _side_record(teams[0])
    away = _side_record(teams[1])

    # scores only make sense once the match is under way or done; "pre" rows
    # carry no set data we must not surface
    sets = _set_scores(match) if state != "pre" else ""
    if sets and home is not None and away is not None:
        tokens = sets.split()
        for side, index in ((home, 0), (away, 1)):
            side.score = " ".join(t.split(":")[index] for t in tokens if ":" in t)

    if teams[0].get("winner") == 1 and home:
        home.winner = True
    elif teams[1].get("winner") == 1 and away:
        away.winner = True

    # status: the set line once there is one, the round («1-й круг», «Финал»)
    # before/during the match
    round_name = (match.get("group") or {}).get("name") or None
    status_text = sets or round_name

    players_line = match.get("name") or ""
    title = f"{tournament_name}: {players_line}" if tournament_name else players_line

    return GameRecord(
        id=f"{PROVIDER}:tennis:{_match_slug(match)}",
        league_id=league_id,
        source=PROVIDER,
        start_ms=start_ms,
        state=state,
        status_text=status_text,
        title=title,
        home=home,
        away=away,
        time_valid=time_valid,
    )


def parse_day(payload: dict) -> list[GameRecord]:
    """Day-data JSON -> GameRecords for the ATP and WTA tennis leagues."""
    tennis = (payload.get("matches") or {}).get("tennis") or {}
    games: list[GameRecord] = []
    for node in (tennis.get("tournaments") or {}).values():
        link = node.get("link") or ""
        m = _SECTION_RE.search(link)
        node_section = m.group(1) if m else None
        node_name = node.get("name") or ""
        for match in node.get("matches") or []:
            comp = ((match.get("tournament") or {}).get("name")) or ""
            section = match.get("section") or node_section
            league_id = _league_for(section, [comp, node_name])
            if league_id is None:
                continue  # Davis/Fed Cup/Olympic and other uncatalogued sections
            game = _to_game(match, league_id, comp or node_name)
            if game is not None:
                games.append(game)
    return games


# ------------------------------------------------------------------------ source class


class ChampionatTennisSource(Source):
    """championat.com tennis client: day-calendar JSON for ATP/WTA."""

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
            "Cookie": _COOKIE,
            "Referer": BASE + "/tennis/",
        }

    async def _get(self, url: str) -> dict:
        """GET with politeness/cap/blocking rules; returns the decoded JSON."""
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
                raise RuntimeError(f"expected JSON, got {ctype!r} (SSO wall?)")
            return resp.json()

    def supports(self, league_id: str) -> bool:
        return league_id in LEAGUES

    async def fetch(self, leagues: list[str], day: str) -> SourceResult:
        """Tennis games for ``day`` across the leagues we serve.

        Never raises: transport or payload problems land in ``warnings``.
        """
        result = SourceResult(provider=self.name)
        wanted = [lid for lid in leagues if self.supports(lid)]
        if not wanted:
            return result
        try:
            payload = await self._get(DAY_URL.format(day=day))
        except SourceBlockedError:
            raise  # blocking is pass-level: the collector must record it
        except Exception as exc:  # noqa: BLE001 - one bad day must not sink the pass
            result.warnings.append(f"tennis day data failed: {exc!r}")
            return result
        served = set(wanted)
        result.games = [g for g in parse_day(payload) if g.league_id in served]
        return result
