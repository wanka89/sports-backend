"""ESPN provider.

ESPN's public site API (``site.api.espn.com``) serves plain JSON with no auth
and no cookie wall — unlike championat, nothing has to be reverse-engineered:

* ``/apis/site/v2/sports/{sport}/{slug}/scoreboard?dates=YYYYMMDD`` — one
  league's day: events with UTC timestamps, statuses (pre/in/post), competitor
  scores, winners and club logos (``a.espncdn.com`` CDN). ESPN has no
  sport-level scoreboard, so each league is its own request. The MMA
  scoreboard is the exception to one-event-one-game: a UFC event carries the
  whole fight card (9-14 bouts, both fighters inlined) in ``competitions[]``,
  so the mma branch of ``parse_scoreboard`` walks events -> competitions
  (stage 25 merged the former espnmma provider back in).
* ``/apis/v2/sports/{sport}/{slug}/standings`` — the current-season table
  (no ``season`` param needed: the API defaults to the live season and names
  it in ``season.seasonYears``, e.g. "2026-27"). Hockey/basketball and
  conference-split soccer (MLS) arrive as conference children, division
  splits ride along as ``grandChildren``; plain soccer as a single season
  group. Baseball is the exception: its seasons are single-year ("2026") and the default request
  returns an off-season stub for the *next* year, so its table parses to
  ``None`` until we revisit season selection for it.

Catalog slugs are ESPN's own, so mapping is identity. Scope (stage 10): the
leagues no other provider covers *plus* the championat-owned set as a
fallback — assignment (``app/core/sources/assignment.py``) hands each league
exactly one owner per pass, so ESPN only fetches the championat leagues while
championat is blocked (403/429) or disabled; game ids are
provider-namespaced either way, so there is no double-row risk.

Season keys are normalised to the shared "2026/2027" form. Note ESPN numbers
seasons inconsistently (soccer: start year, hockey: end year), but its
``seasonYears`` field is always the "start-end" pair — that is what we anchor
on, with the display name as fallback.

All parsing is pure functions over the payload; tests run offline from saved
fixtures with an injected ``MockTransport``.
"""
from __future__ import annotations

import datetime as dt
import re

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
    StandingRow,
    StandingTable,
)

PROVIDER = "espn"
BASE = "https://site.api.espn.com"
SCOREBOARD_URL = BASE + "/apis/site/v2/sports/{sport}/{slug}/scoreboard?dates={yyyymmdd}"
STANDINGS_URL = BASE + "/apis/v2/sports/{sport}/{slug}/standings"
# stage 24: tennis has no league tables — ESPN serves the official ATP/WTA
# rankings from a separate site-v2 endpoint (the league standings endpoint
# answers tennis with an empty season shell).
RANKINGS_URL = BASE + "/apis/site/v2/sports/{sport}/{slug}/rankings"

#: catalog league id -> (ESPN sport path, league slug). The catalog slugs are
#: ESPN's own, so sport is the only real translation.
#:
#: Two groups. The first is owned by ESPN every pass (no other provider
#: covers them). The second is championat's primary set, which ESPN serves
#: as fallback: the assignment chain tries championat first and only falls
#: through to ESPN while it is blocked (403/429) or disabled — so each league
#: still has exactly one owner per pass.
#:
#: usa.1 is the one fallback league whose standings ESPN answers with an
#: off-season stub in winter (no season, no rows) — same caveat as baseball/mlb.
LEAGUE_TARGETS: dict[str, tuple[str, str]] = {
    # uncovered set — ESPN is the sole owner every pass
    "soccer/sco.1": ("soccer", "sco.1"),
    "soccer/eng.2": ("soccer", "eng.2"),
    "soccer/eng.fa": ("soccer", "eng.fa"),
    "soccer/por.1": ("soccer", "por.1"),
    "soccer/ned.1": ("soccer", "ned.1"),
    "soccer/tur.1": ("soccer", "tur.1"),
    "baseball/mlb": ("baseball", "mlb"),
    # event-style set (stage 16v audit): NFL is a normal team league; the
    # tennis scoreboards carry tournament-level events (matches appear as
    # per-match events during a tournament); the UFC scoreboard serves fight
    # cards — one event, every bout in ``competitions[]`` (stage 25 merged
    # espnmma back in); F1 events are race sessions without home/away sides
    # — stored title-only so the calendar shows the schedule.
    "football/nfl": ("football", "nfl"),
    "tennis/atp": ("tennis", "atp"),
    "tennis/wta": ("tennis", "wta"),
    "mma/ufc": ("mma", "ufc"),
    "racing/f1": ("racing", "f1"),
    # fallback set — championat leads; ESPN takes over when it is blocked
    "soccer/eng.1": ("soccer", "eng.1"),
    "soccer/esp.1": ("soccer", "esp.1"),
    "soccer/ita.1": ("soccer", "ita.1"),
    "soccer/ger.1": ("soccer", "ger.1"),
    "soccer/fra.1": ("soccer", "fra.1"),
    "soccer/uefa.champions": ("soccer", "uefa.champions"),
    "soccer/uefa.europa": ("soccer", "uefa.europa"),
    "soccer/usa.1": ("soccer", "usa.1"),
    "hockey/nhl": ("hockey", "nhl"),
    "basketball/nba": ("basketball", "nba"),
}

#: one limiter shared by every EspnSource instance (stage-4 politeness)
_limiter: RateLimiter | None = None


def _get_limiter() -> RateLimiter:
    global _limiter
    if _limiter is None:
        _limiter = RateLimiter(get_settings().provider_call_interval_seconds)
    return _limiter


_YEAR_RANGE_RE = re.compile(r"(\d{2,4})\s*[-/]\s*(\d{2,4})")


def _season_key(season: dict | None, sport: str = "") -> str | None:
    """ESPN season -> shared "2026/2027" key.

    ``seasonYears`` ("2026-27") is the reliable field; the display name
    ("2026-27 English Premier League") is the fallback. Years may arrive
    short ("27"), so both halves are expanded. Some leagues (MLS) carry only
    ``year`` and a bare display name ("2027 MLS"): expand it with the sport
    convention — soccer counts the start year, hockey/basketball the end
    year — instead of dropping the whole table.
    """
    if not season:
        return None
    for candidate in (season.get("seasonYears") or "", season.get("displayName") or ""):
        m = _YEAR_RANGE_RE.search(candidate)
        if m:
            def full(year: str) -> str:
                return year if len(year) == 4 else f"20{year}"
            return f"{full(m.group(1))}/{full(m.group(2))}"
    year = season.get("year")
    if isinstance(year, int) and 2000 < year < 2100:
        if sport == "soccer":
            return f"{year}/{year + 1}"
        if sport in ("hockey", "basketball"):
            return f"{year - 1}/{year}"
    return None


def _state(state_name: str | None) -> str:
    """ESPN status state -> our pre/live/post lifecycle.

    ESPN uses "pre"/"in"/"post"; anything unknown (postponements, delays)
    stays "pre" — never claim live/post on a guess.
    """
    if state_name == "in":
        return "live"
    if state_name == "post":
        return "post"
    return "pre"


def _start_ms(iso: str | None) -> tuple[int | None, bool]:
    """ESPN event date (UTC, "Z" suffix) -> (epoch millis, valid)."""
    if not iso:
        return None, False
    try:
        when = dt.datetime.fromisoformat(iso)  # py3.11+ parses the "Z" suffix
    except ValueError:
        return None, False
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.UTC)
    return int(when.timestamp() * 1000), True


def _status_text(status: dict | None) -> str | None:
    """Live clock text for an in-progress game, else ``None``.

    The clock fields (``displayClock``/``period``) sit on the event status;
    the lifecycle name/state sit one level down in ``status.type``.
    Finished rows ("FT", "Final/OT") carry shortDetail but show no clock.

    Stored in ESPN's own form ("P3, 12:34"); the API renders it per request
    language (``espn_localize.status_text_ru`` for Russian).
    """
    if not status:
        return None
    clock = (status.get("displayClock") or "").strip()
    if clock and clock != "0:00":
        period = status.get("period")
        return f"P{period}, {clock}" if period else clock
    return None


def _side_record(comp: dict | None, with_score: bool) -> SideRecord | None:
    """One competitor -> SideRecord (club identity + artwork, score optional).

    Team sports carry ``team``; the mma fight-card path parses athletes
    separately (``_fighter``), so this stays team-only.
    """
    if not comp:
        return None
    team = comp.get("team") or {}
    ident = team or comp.get("athlete") or {}
    score = comp.get("score")
    raw_name = (ident.get("displayName") or ident.get("name")
                or ident.get("fullName") or "")
    return SideRecord(
        provider=PROVIDER,
        provider_id=str(ident["id"]) if ident.get("id") else None,
        name=raw_name,  # English canonical; the Russian goes to name_ru
        name_ru=CLUB_RU.get(raw_name) or None,
        logo_url=team.get("logo") or None,
        score=str(score) if with_score and score not in (None, "") else None,
        winner=bool(comp.get("winner")),
    )


def _to_game(event: dict, league_id: str) -> GameRecord | None:
    """Map one scoreboard event to a GameRecord; ``None`` if unusable.

    Racing sessions (F1) have no home/away sides — the race is stored
    title-only so the calendar shows the schedule. Everything else needs two
    competitors carrying ``team`` — the mma league never reaches here
    (``parse_scoreboard`` dispatches fight cards to ``_to_mma_game``).
    """
    sport = league_id.split("/", 1)[0]
    comp = (event.get("competitions") or [{}])[0]
    competitors = comp.get("competitors") or []
    status = event.get("status") or {}
    state = _state((status.get("type") or {}).get("state"))
    start_ms, time_valid = _start_ms(event.get("date") or comp.get("date"))
    if start_ms is None:
        return None

    if sport == "racing":
        # Race calendar row: no sides, title from the event/competition name.
        title = event.get("name") or comp.get("summary") or ""
        return GameRecord(
            id=f"{PROVIDER}:{sport}:{event.get('id')}",
            league_id=league_id,
            source=PROVIDER,
            start_ms=start_ms,
            state=state,
            status_text=_status_text(status) if state == "live" else None,
            title=title,
            time_valid=time_valid,
        )

    if len(competitors) < 2:
        return None

    # Place sides by their homeAway flag; unflagged feeds fall back to list
    # order — the first competitor becomes home.
    flagged = any(c.get("homeAway") in ("home", "away") for c in competitors)
    sides: dict[str, SideRecord | None] = {}
    for idx, side_comp in enumerate(competitors):
        slot = "home" if (side_comp.get("homeAway") == "home" or (not flagged and idx == 0)) else "away"
        side = _side_record(side_comp, with_score=(state != "pre"))
        if sides.get(slot) is None:
            sides[slot] = side
    home = sides.get("home")
    away = sides.get("away")
    if home is None or away is None:
        return None

    return GameRecord(
        id=f"{PROVIDER}:{sport}:{event.get('id')}",
        league_id=league_id,
        source=PROVIDER,
        start_ms=start_ms,
        state=state,
        status_text=_status_text(status) if state == "live" else None,
        # ESPN's "Arsenal at Chelsea" -> "Chelsea — Arsenal" (home-first, ru)
        title=f"{home.name} — {away.name}" if home.name and away.name else "",
        home=home,
        away=away,
        time_valid=time_valid,
    )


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


def _to_mma_game(event: dict, comp: dict, league_id: str) -> GameRecord | None:
    """One competition (bout) of a UFC event -> GameRecord, or ``None``.

    The mma scoreboard serves fight cards (stage 25, merged from espnmma):
    one event is a whole day's card and ``competitions[]`` carries every
    bout with both fighters. A bout id needs the event *and* the competition
    id; bouts missing either are unusable and dropped. The weight class
    (``type.abbreviation``) rides in ``status_text``.
    """
    event_id = str(event.get("id") or "")
    comp_id = str(comp.get("id") or "")
    if not event_id or not comp_id:
        return None
    start_ms, time_valid = _start_ms(comp.get("date") or event.get("date"))
    if start_ms is None:
        return None  # no usable start time — same rule as the team sports
    home, away = _sides(comp.get("competitors"))
    if home is None or away is None:
        return None
    ctype = comp.get("type") or {}
    weight = ctype.get("abbreviation") or ctype.get("text")
    status = comp.get("status") or event.get("status") or {}
    return GameRecord(
        id=f"{PROVIDER}:mma:{event_id}:{comp_id}",
        league_id=league_id,
        source=PROVIDER,
        start_ms=start_ms,
        state=_state((status.get("type") or {}).get("state")),
        end_ms=None,
        status_text=weight,
        title=f"{event.get('name') or 'UFC'}: {home.name} vs {away.name}",
        home=home,
        away=away,
        all_day=False,
        time_valid=time_valid,
    )


def parse_scoreboard(payload: dict, league_id: str) -> list[GameRecord]:
    """Scoreboard JSON -> GameRecords for one league.

    The mma league is the exception: its events are fight cards, so the
    games are the ``competitions[]`` entries (deduped by id), not the events.
    """
    games: list[GameRecord] = []
    if league_id.split("/", 1)[0] == "mma":
        seen: set[str] = set()
        for event in payload.get("events") or []:
            for comp in event.get("competitions") or []:
                game = _to_mma_game(event, comp, league_id)
                if game is not None and game.id not in seen:
                    seen.add(game.id)
                    games.append(game)
        return games
    for event in payload.get("events") or []:
        game = _to_game(event, league_id)
        if game is not None:
            games.append(game)
    return games


def _stat(stats: list[dict], name: str) -> int | None:
    """Named stat of one standings entry as int, ``None`` when absent."""
    for stat in stats or []:
        if stat.get("name") == name:
            try:
                return int(stat.get("value"))
            except (TypeError, ValueError):
                return None
    return None


def _rows_from_entries(entries: list[dict], league_id: str, season: str,
                        conference: str | None, division: str | None = None,
                        position_start: int = 1) -> list[StandingRow]:
    """Standings entries -> rows for one (sub)table, in listed order.

    ``position_start`` keeps ``position`` a league-wide ranking across
    sub-tables (payload order, no duplicates between conferences), while
    ``division_rank`` restarts at 1 inside each division.
    """
    sport = league_id.split("/", 1)[0]
    rows: list[StandingRow] = []
    for idx, entry in enumerate(entries):
        rank = position_start + idx
        team = entry.get("team") or {}
        name = team.get("displayName") or team.get("name") or ""
        stats = entry.get("stats") or []
        won = _stat(stats, "wins") or 0
        lost = _stat(stats, "losses") or 0
        played = _stat(stats, "gamesPlayed") or (won + lost)
        # soccer tables count draws; hockey/basketball never do. ESPN calls
        # soccer draws "ties".
        drawn = _stat(stats, "ties") or 0
        # pointsFor/pointsAgainst are goals for soccer/basketball, but points
        # totals for hockey — only take them where they are goals.
        goals_for = goals_against = None
        if sport in ("soccer", "basketball"):
            goals_for = _stat(stats, "pointsFor")
            goals_against = _stat(stats, "pointsAgainst")
        logos = team.get("logos") or []
        logo = logos[0].get("href") if logos and isinstance(logos[0], dict) else None
        rows.append(
            StandingRow(
                provider=PROVIDER,
                league_id=league_id,
                season=season,
                provider_id=str(team["id"]) if team.get("id") else None,
                name=name,
                name_ru=CLUB_RU.get(name) or None,
                logo_url=logo,
                position=rank,
                played=played,
                won=won,
                drawn=drawn,
                lost=lost,
                points=_stat(stats, "points") or 0,
                goals_for=goals_for,
                goals_against=goals_against,
                conference=conference,  # ESPN English; the API localises for ru
                division=division,
                division_rank=(idx + 1) if division else None,
            )
        )
    return rows


def parse_standings(payload: dict, league_id: str) -> StandingTable | None:
    """Standings JSON -> StandingTable, or ``None`` when unparsable.

    ``children`` are the sub-tables: hockey/basketball and conference-split
    soccer (MLS) arrive as conference children, a division-split league
    carries divisions as ``grandChildren`` inside a conference. A lone
    soccer child is the season group itself ("2026-27 English Premier
    League"), not a conference, so it stays flat. ``position`` is the
    league-wide ranking in payload order; ``division_rank`` restarts inside
    each division.
    """
    sport = league_id.split("/", 1)[0]
    season = _season_key(payload.get("season"), sport)
    if not season:
        return None

    table = StandingTable(league_id=league_id, season=season)

    root = payload.get("standings")
    if root and root.get("entries"):  # flat table, no conference split
        table.rows = _rows_from_entries(root["entries"], league_id, season, None)
        return table or None

    children = payload.get("children") or []
    # A single soccer child is the season group, not a conference — keep
    # its name out of the rows (conference stays None, as before).
    flat_single = sport == "soccer" and len(children) == 1

    position = 0
    for child in children:  # one child per conference (or season group)
        conference = None if flat_single else child.get("name")
        divisions = child.get("grandChildren") or []
        if divisions:  # conference carrying division sub-tables
            for division in divisions:
                entries = (division.get("standings") or {}).get("entries") or []
                rows = _rows_from_entries(entries, league_id, season, conference,
                                          division.get("name"),
                                          position_start=position + 1)
                position += len(rows)
                table.rows.extend(rows)
            continue
        entries = (child.get("standings") or {}).get("entries") or []
        rows = _rows_from_entries(entries, league_id, season, conference,
                                  position_start=position + 1)
        position += len(rows)
        table.rows.extend(rows)

    return table or None


def parse_rankings(payload: dict, league_id: str) -> StandingTable | None:
    """Tennis rankings JSON -> StandingTable, or ``None`` when unparsable.

    Shape (site/v2/sports/tennis/{atp,wta}/rankings):
    ``rankings[0].ranks`` carries one entry per ranked player —
    ``current``/``previous`` position, ``points``, ``trend`` and an ``athlete``
    block (id + displayName). There is no season field; the ranking as-of
    date (``update``) names the season (tennis years are single calendar
    years). Rows are ``table_key="singles"`` — doubles rankings do not exist
    on this endpoint (``availableRankings`` lists the official table only),
    but the key leaves room for them.
    """
    ranking = (payload.get("rankings") or [{}])[0]
    ranks = ranking.get("ranks") or []
    if not ranks:
        return None

    update = str(ranking.get("update") or "")
    season = update[:4] if len(update) >= 4 and update[:4].isdigit() else ""
    if not season:
        return None

    table = StandingTable(league_id=league_id, season=season)
    for idx, rank in enumerate(ranks):
        athlete = rank.get("athlete") or {}
        name = athlete.get("displayName") or athlete.get("shortname") or ""
        if not name:
            continue
        try:
            current = int(rank["current"])
        except (KeyError, TypeError, ValueError):
            current = idx + 1  # unparsable rank falls back to payload order
        try:
            previous = int(rank["previous"]) if rank.get("previous") is not None else None
        except (TypeError, ValueError):
            previous = None
        try:
            points = int(float(rank.get("points") or 0))
        except (TypeError, ValueError):
            points = 0
        table.rows.append(
            StandingRow(
                provider=PROVIDER,
                league_id=league_id,
                season=season,
                provider_id=str(athlete["id"]) if athlete.get("id") else None,
                name=name,
                name_ru=CLUB_RU.get(name) or None,
                position=current,
                points=points,
                table_key="singles",
                previous_position=previous,
            )
        )
    return table or None


# ------------------------------------------------------------------------ source class


class EspnSource(Source):
    """ESPN site-API client: per-league scoreboard + current-season standings."""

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
        return league_id in LEAGUE_TARGETS

    async def fetch(self, leagues: list[str], day: str) -> SourceResult:
        """Games for ``day`` across the leagues ESPN can serve.

        One scoreboard request per league (ESPN has no sport-level feed);
        individual league failures land in ``warnings``, blocking (403/429)
        propagates — the collector must record it.
        """
        result = SourceResult(provider=self.name)
        wanted = [lid for lid in leagues if self.supports(lid)]
        if not wanted:
            return result
        try:
            stamp = dt.datetime.strptime(day, "%Y-%m-%d")
        except ValueError:
            result.warnings.append(f"bad day: {day!r}")
            return result
        for league_id in wanted:
            sport, slug = LEAGUE_TARGETS[league_id]
            try:
                payload = await self._get(
                    SCOREBOARD_URL.format(sport=sport, slug=slug,
                                          yyyymmdd=f"{stamp:%Y%m%d}")
                )
            except SourceBlockedError:
                raise  # blocking is pass-level: the collector must record it
            except Exception as exc:  # noqa: BLE001 - one league must not sink the pass
                result.warnings.append(f"scoreboard {league_id} failed: {exc!r}")
                continue
            result.games.extend(parse_scoreboard(payload, league_id))
        return result

    async def fetch_standings(self, league_id: str) -> StandingTable | None:
        """Current-season standings for one league, or ``None``.

        No ``season`` param: the API defaults to the live season and names it
        in the payload, which becomes the season key.

        Tennis is the exception (stage 24): the league standings endpoint
        answers with an empty shell, the real table lives on the rankings
        endpoint — a single ``singles`` ranking of the official ATP/WTA tour.
        """
        target = LEAGUE_TARGETS.get(league_id)
        if target is None:
            return None
        sport, slug = target
        if sport == "mma":
            return None  # UFC has no standings table — fight cards only
        url = (RANKINGS_URL if league_id.startswith("tennis/") else STANDINGS_URL)
        try:
            payload = await self._get(url.format(sport=sport, slug=slug))
        except SourceBlockedError:
            raise
        except Exception:  # noqa: BLE001 - unreachable source == None table, never a crash
            return None
        if league_id.startswith("tennis/"):
            return parse_rankings(payload, league_id)
        return parse_standings(payload, league_id)