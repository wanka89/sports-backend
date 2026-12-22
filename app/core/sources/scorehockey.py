"""scorehockey.ru provider — the ЖХЛ (women's hockey league) standings.

The site is plain server-rendered HTML with no anti-bot wall and its
robots.txt allows every page, so one request carries the whole season
table: ``/league/<slug>/table/``. Row shape, verified live:

    <td class="pos">1</td>
    <td>…<a href="/team/khimik-zh/">Химик (ж)</a>…</td>
    <td>17</td>          # И   played
    <td>14</td>          # В   wins in regulation time
    <td>2</td>           # ВО  wins in OT / on bullets
    <td>0</td>           # ПО  losses in OT / on bullets
    <td>1</td>           # П   losses in regulation time
    <td>78:17</td>       # Ш   goals for:against
    <td>+61</td>         # ±   goal difference
    <td><b>32</b></td>   # О   points

The season comes from the page header («Россия · сезон 2026»). Wins and
losses collapse into one each (championat-style): regulation + OT/shootout.

Standings only: the site's match feed overlaps MatchTV's ЖХЛ calendar, so
games stay with MatchTV (see assignment.py) and ``fetch`` returns nothing —
this provider exists to close the ЖХЛ standings gap, where championat and
sports.ru carry no table at all.

All parsing is pure functions over the payload; tests run offline from
embedded fixtures with an injected ``MockTransport``.
"""
from __future__ import annotations

import re

import httpx

from app.config import get_settings
from app.core.sources.base import (
    RateLimiter,
    Source,
    SourceBlockedError,
    SourceResult,
    StandingRow,
    StandingTable,
)

PROVIDER = "scorehockey"
BASE = "https://scorehockey.ru"
TABLE_URL = BASE + "/league/{slug}/table/"

#: catalog league id -> scorehockey league slug. The ЖХЛ only: no other
#: catalog league has a table here we serve (KHL/NHL/VHL/MHL tables stay
#: with championat/sports.ru/ESPN).
LEAGUE_TARGETS: dict[str, str] = {"hockey/matchtv.whl": "zhhl"}

#: one limiter shared by every ScorehockeySource instance (stage-4 politeness)
_limiter: RateLimiter | None = None


def _get_limiter() -> RateLimiter:
    global _limiter
    if _limiter is None:
        _limiter = RateLimiter(get_settings().provider_call_interval_seconds)
    return _limiter


_SEASON_RE = re.compile(r"сезон\s+(\d{4})")
_TABLE_RE = re.compile(
    r'<table[^>]*class="[^"]*\bstand\b[^"]*"[^>]*>(.*?)</table>', re.DOTALL)
_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.DOTALL)
_CELL_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.DOTALL)
_TEAM_RE = re.compile(r'/team/([^/"]+)/[^>]*>\s*([^<]+?)\s*<')
_POS_RE = re.compile(r'<td class="pos">\s*(\d+)\s*</td>')
_GOALS_RE = re.compile(r"^(\d+)\s*:\s*(\d+)$")
_INT_RE = re.compile(r"^\d+$")


def _season(html: str) -> str | None:
    """Season label ("2026") from the league header, or ``None``."""
    m = _SEASON_RE.search(html)          # «Россия · сезон 2026»
    if m:
        return m.group(1)
    m = re.search(r"<h1>[^<]*?(\d{4})", html)  # «…турнирная таблица 2026»
    return m.group(1) if m else None


def _cells(row_html: str) -> list[str]:
    """Row cells as plain text: tags stripped, inner whitespace collapsed."""
    return [" ".join(re.sub(r"<[^>]+>", " ", c).split())
            for c in _CELL_RE.findall(row_html)]


def parse_standings_html(html: str, league_id: str) -> StandingTable | None:
    """Standings page HTML -> StandingTable, or ``None`` when unparsable.

    The table is a single ``<table class="tbl stand">``: position, club
    (link ``/team/<slug>/`` = stable provider id), then И В ВО ПО П Ш ± О.
    Rows without a club link (headers, legend) are skipped.
    """
    season = _season(html)
    if not season:
        return None
    m = _TABLE_RE.search(html)
    if not m:
        return None

    table = StandingTable(league_id=league_id, season=season)
    position = 0  # only club rows count towards the position
    for row_html in _ROW_RE.findall(m.group(1)):
        tm = _TEAM_RE.search(row_html)
        if tm is None:
            continue
        slug, name = tm.group(1), tm.group(2)
        cells = _cells(row_html)
        goals_idx = next((i for i, c in enumerate(cells) if _GOALS_RE.match(c)), None)
        if goals_idx is None:
            continue
        # stats before the goals cell: И В ВО ПО П (five plain numbers)
        prefix = [int(c) for c in cells[1:goals_idx] if _INT_RE.match(c)]
        if len(prefix) != 5:
            continue
        played, won_reg, won_ot, lost_ot, lost_reg = prefix
        gm = _GOALS_RE.match(cells[goals_idx])
        # points: last plain number after the goals cell (± is signed)
        points = next((int(c) for c in reversed(cells[goals_idx + 1:])
                       if _INT_RE.match(c)), None)
        if points is None:
            continue
        pm = _POS_RE.search(row_html)
        if pm:
            position = int(pm.group(1))
        else:
            position += 1
        table.rows.append(
            StandingRow(
                provider=PROVIDER,
                league_id=league_id,
                season=season,
                provider_id=slug,
                name=name,
                position=position,
                played=played,
                won=won_reg + won_ot,
                drawn=0,                 # hockey tables have no draws
                lost=lost_reg + lost_ot,
                points=points,
                goals_for=int(gm.group(1)),
                goals_against=int(gm.group(2)),
            )
        )
    return table or None


# ------------------------------------------------------------------------ source class


class ScorehockeySource(Source):
    """scorehockey.ru client: ЖХЛ standings tables (games belong to MatchTV)."""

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
        """Always empty: this provider serves standings only.

        The ЖХЛ games feed stays with MatchTV (GAMES chains in assignment.py);
        scorehockey's match markup would duplicate it.
        """
        return SourceResult(provider=self.name)

    async def fetch_standings(self, league_id: str) -> StandingTable | None:
        """Current-season ЖХЛ table for one league, or ``None``.

        Unreachable or unparsable pages degrade to ``None``; blocking
        (403/429) propagates — the collector must record it.
        """
        slug = LEAGUE_TARGETS.get(league_id)
        if slug is None:
            return None
        try:
            html = await self._get(TABLE_URL.format(slug=slug))
        except SourceBlockedError:
            raise
        except Exception:  # noqa: BLE001 - unreachable source == None table, never a crash
            return None
        return parse_standings_html(html, league_id)
