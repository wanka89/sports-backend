"""scorelive.ru provider — volleyball match feed.

One server-rendered page per day (``/volleyball/<day>/``; robots.txt allows
everything except ``/api/``): every volleyball tournament with that day's
matches. A tournament is a section whose header carries the URL slug; each
match is an ``<li>`` with stable data attributes:

    <li class="m is-live m-setsport" data-id="70992591"
        data-c="789230,788884" data-t="1884" data-ts="1797812700">
      <a class="m-link" href="...">
        <span class="m-time ..."><span class="m-min">3-й сет</span></span>
        <span class="m-teams">
          <span class="m-team[ win|lose]">  (x2, home first)
            <img src="/data/logos/w48/pari/<club id>.webp">
            <span class="m-name">Клуб</span>
          </span>
        </span>
        <span class="m-score"><b class="s1">0</b><b class="s2">2</b></span>
        <span class="m-sets">…per-set scores…</span>

``data-ts`` is the kickoff (unix seconds), ``data-c`` the two club ids
(home first), ``data-id`` the match id. Lifecycle: ``is-live`` (in play,
clock text like «3-й сет»), ``is-done`` (final — winner marked by ``win`` /
``lose`` side classes), no class = scheduled (``<time datetime=...>``).
The score is sets won; club names and clock text carry stray word-joiners
(U+2060) that get stripped.

Scope: the Russian men's Super League only (``volleyball/rus.1``). scorelive
has no women's Super League — its Russian women's entries are second-tier
«Лига Про» — so that league stays a coverage gap. There are also no
volleyball standings tables (only an NHL/NBA/EPL widget), so
``fetch_standings`` stays None.

All parsing is pure functions over the payload; tests run offline from
embedded fixtures with an injected ``MockTransport``.
"""
from __future__ import annotations

import datetime as dt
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
    StandingTable,
)

PROVIDER = "scorelive"
BASE = "https://scorelive.ru"
DAY_URL = BASE + "/volleyball/{day}/"

#: catalog league id -> scorelive tournament slug (section header link).
LEAGUE_TARGETS: dict[str, str] = {"volleyball/rus.1": "rossiya-superliga"}

#: one limiter shared by every ScoreliveSource instance (stage-4 politeness)
_limiter: RateLimiter | None = None


def _get_limiter() -> RateLimiter:
    global _limiter
    if _limiter is None:
        _limiter = RateLimiter(get_settings().provider_call_interval_seconds)
    return _limiter


# the site embeds invisible formatting chars (word joiners) inside words
_INVISIBLE_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")

_HEADER_RE = re.compile(r'<header class="tb-h">\s*<a href="/volleyball/([^/"]+)/"')
_LI_RE = re.compile(r"<li\b([^>]*)>(.*?)</li>", re.DOTALL)
_ATTR_RE = re.compile(r'(data-id|data-c|data-ts)="([^"]*)"')
_CLASS_RE = re.compile(r'class="([^"]*)"')
# split before each side span; the trailing ["\s] keeps the container
# <span class="m-teams"> out (its next char is "s", not a boundary)
_TEAM_SPLIT_RE = re.compile(r'(?=<span class="m-team["\s])')
_TEAM_CLASS_RE = re.compile(r'<span class="m-team([^"]*)"')
_NAME_RE = re.compile(r'<span class="m-name">\s*([^<]+?)\s*</span>')
_LOGO_RE = re.compile(r'<img[^>]*\bsrc="(/data/logos/[^"]+)"')
_SCORE_RE = re.compile(
    r'<b class="s1(?:\s+w)?">\s*(\d*)\s*</b>\s*<b class="s2(?:\s+w)?">\s*(\d*)\s*</b>')
_MIN_RE = re.compile(r'<span class="m-min">\s*([^<]+?)\s*</span>')


def _clean(text: str) -> str:
    """Strip invisible formatting chars, collapse inner whitespace."""
    return " ".join(_INVISIBLE_RE.sub("", text).split())


def _league_for_slug(slug: str) -> str | None:
    for league_id, target in LEAGUE_TARGETS.items():
        if target == slug:
            return league_id
    return None


def _parse_teams(inner: str) -> list[tuple[str, str | None, bool]]:
    """(name, logo_url, winner) per ``<span class="m-team">`` side, home first.

    ``win``/``lose`` side classes mark the winner once the match is done.
    """
    out: list[tuple[str, str | None, bool]] = []
    for chunk in _TEAM_SPLIT_RE.split(inner)[1:]:
        cm = _TEAM_CLASS_RE.match(chunk)
        side_class = cm.group(1) if cm else ""
        nm = _NAME_RE.search(chunk)
        if nm is None:
            continue
        lm = _LOGO_RE.search(chunk)
        logo = BASE + lm.group(1) if lm else None
        winner = bool(re.search(r"\bwin\b", side_class))
        out.append((_clean(nm.group(1)), logo, winner))
    return out


def _to_game(attrs: str, inner: str, league_id: str) -> GameRecord | None:
    """One match ``<li>`` -> GameRecord, or ``None`` when unusable."""
    data = dict(_ATTR_RE.findall(attrs))
    match_id = data.get("data-id")
    ts = data.get("data-ts", "")
    if not match_id or not ts.isdigit():
        return None
    cm = _CLASS_RE.search(attrs)
    cls = cm.group(1) if cm else ""
    if "is-live" in cls:
        state = "live"
    elif "is-done" in cls:
        state = "post"
    else:
        state = "pre"

    teams = _parse_teams(inner)
    if len(teams) < 2:
        return None

    club_ids = data.get("data-c", "").split(",")
    home_id = club_ids[0] if club_ids else None
    away_id = club_ids[1] if len(club_ids) > 1 else None

    sm = _SCORE_RE.search(inner)
    home_score = away_score = None
    if state != "pre" and sm and sm.group(1) and sm.group(2):
        home_score, away_score = sm.group(1), sm.group(2)

    status_text = None
    if state == "live":
        mm = _MIN_RE.search(inner)
        if mm:
            status_text = _clean(mm.group(1))

    home_name, home_logo, home_won = teams[0]
    away_name, away_logo, away_won = teams[1]
    return GameRecord(
        id=f"{PROVIDER}:volleyball:{match_id}",
        league_id=league_id,
        source=PROVIDER,
        start_ms=int(ts) * 1000,
        state=state,
        status_text=status_text,
        title=f"{home_name} — {away_name}",
        home=SideRecord(
            provider=PROVIDER,
            provider_id=home_id,
            name=home_name,
            logo_url=home_logo,
            score=home_score,
            winner=home_won,
        ),
        away=SideRecord(
            provider=PROVIDER,
            provider_id=away_id,
            name=away_name,
            logo_url=away_logo,
            score=away_score,
            winner=away_won,
        ),
        time_valid=True,
    )


def parse_day_html(html: str) -> list[GameRecord]:
    """Day page HTML -> GameRecords for the leagues scorelive serves.

    Tournament sections are located by their header slug; matches are read
    from the segment between consecutive headers. Sections outside the
    target set (other sports in the sidebar, other leagues) are skipped,
    and the same match id is never emitted twice.
    """
    headers = [(m.start(), m.group(1)) for m in _HEADER_RE.finditer(html)]
    games: list[GameRecord] = []
    seen: set[str] = set()
    for i, (pos, slug) in enumerate(headers):
        league_id = _league_for_slug(slug)
        if league_id is None:
            continue
        # segment: this tournament's section — up to the next tournament
        # header or the section's own close, whichever comes first (sidebar
        # markup after the last section must not leak in)
        ends: list[int] = []
        if i + 1 < len(headers):
            ends.append(headers[i + 1][0])
        close = html.find("</section>", pos)
        if close != -1:
            ends.append(close)
        end = min(ends) if ends else len(html)
        for attrs, inner in _LI_RE.findall(html[pos:end]):
            game = _to_game(attrs, inner, league_id)
            if game is not None and game.id not in seen:
                seen.add(game.id)
                games.append(game)
    return games


# ------------------------------------------------------------------------ source class


class ScoreliveSource(Source):
    """scorelive.ru client: volleyball games from the day feed page."""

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
            "Accept": "text/html",
            "Referer": BASE + "/",
        }

    async def _get(self, url: str) -> str:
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
            if "html" not in ctype:
                raise RuntimeError(f"expected HTML, got {ctype!r}")
            return resp.text

    def supports(self, league_id: str) -> bool:
        return league_id in LEAGUE_TARGETS

    async def fetch(self, leagues: list[str], day: str) -> SourceResult:
        """Games for ``day`` across the volleyball leagues scorelive serves.

        One request per pass (the whole day's feed), never raises: transport
        or parse problems land in ``warnings``.
        """
        result = SourceResult(provider=self.name)
        wanted = [lid for lid in leagues if self.supports(lid)]
        if not wanted:
            return result
        try:
            dt.date.fromisoformat(day)
        except ValueError:
            result.warnings.append(f"scorelive: bad day {day!r}")
            return result
        try:
            html = await self._get(DAY_URL.format(day=day))
        except SourceBlockedError:
            raise
        except Exception as exc:  # noqa: BLE001 - one bad day == warning, never a crash
            result.warnings.append(f"scorelive: {exc}")
            return result
        result.games = [g for g in parse_day_html(html) if g.league_id in wanted]
        return result

    async def fetch_standings(self, league_id: str) -> StandingTable | None:
        """Always ``None``: scorelive carries no volleyball standings."""
        return None
