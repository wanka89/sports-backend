"""sports.ru provider.

sports.ru runs its widgets on a GraphQL endpoint (``/gql/graphql/``) that
answers plain HTTP POSTs with browser-ish headers — no cookies, no HTML
parsing, and unlike the SSR pages it includes finished-match scores, winner
and period breakdowns. Two data paths matter to us:

* ``matchCenterQueries.byDate`` — day calendar for hockey; tournament ids are
  the site's URL slugs (``khl``, ``nhl``, ``vhl``, ``mhl``), one request
  covers every league.
* ``statQueries.<sport>.tournament(id: slug).currentSeason`` — per-league data
  for football: ``teaser`` (last/current/next match lists) for calendars and
  ``stages[].teamStanding.total`` / ``ranking[].teamStandings`` for tables.
* ``statQueries.football.transfers`` — the football transfers feed (stage 32):
  a global stream plus per-league filters keyed by the same URL slugs.

All parsing here is pure functions over the JSON payload; network access is
thin, so tests run offline from saved fixtures and the schedulers can retry
without side effects.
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
    StandingRow,
    StandingTable,
    TransferRecord,
)

ENDPOINT = "https://www.sports.ru/gql/graphql/"
PROVIDER = "sportsru"

#: one limiter per endpoint, shared by every SportsRuSource instance
_limiter: RateLimiter | None = None


def _get_limiter() -> RateLimiter:
    global _limiter
    if _limiter is None:
        _limiter = RateLimiter(get_settings().provider_call_interval_seconds)
    return _limiter

#: sports.ru tournament slug -> catalog league id (``app.core.leagues``).
SLUG_TO_LEAGUE: dict[str, str] = {
    "khl": "hockey/khl",
    "nhl": "hockey/nhl",
    "vhl": "hockey/matchtv.vhl",
    "mhl": "hockey/matchtv.mhl",
    "rfpl": "soccer/rus.1",
    "epl": "soccer/eng.1",
    "champions_league": "soccer/uefa.champions",
    "europa_league": "soccer/uefa.europa",
    "la_liga": "soccer/esp.1",
    "seria_a": "soccer/ita.1",
    "bundesliga": "soccer/ger.1",
    "ligue_1": "soccer/fra.1",
}
LEAGUE_TO_SLUG: dict[str, str] = {v: k for k, v in SLUG_TO_LEAGUE.items()}

# Hockey day calendar: every hockey league in one request.
Q_HOCKEY_BYDATE = """query byDate($filter: mcByDateInput!) { matchCenterQueries { byDate(filter: $filter) {
      totalCount
      edges { title node { ... on hockeyGroup {
        tournament { id name }
        games { id status scheduledAtStamp winner currentMinute period
          periodScore { type homeScore awayScore }
          home { score team { id name link normal: logotype(input: { resize: SIZE_32_32, multi: X1, ext: WEBP }) { url } } }
          away { score team { id name link normal: logotype(input: { resize: SIZE_32_32, multi: X1, ext: WEBP }) { url } } } } } } } } } }"""

# Football league schedule: finished / live / upcoming games of the current season.
Q_SOCCER_TEASER = """query soccerTeaser($tournamentId: ID!) { statQueries { football { tournament(id: $tournamentId) {
      id name currentSeason {
        teaser {
          last { id matchStatus scheduledAtStamp dateOnly winner
            periodScore { type homeScore awayScore } currentMinute currentTime
            home { score team { id name links { link } normal: logotype(input: { resize: SIZE_32_32, multi: X1, ext: WEBP }) { url } } }
            away { score team { id name links { link } normal: logotype(input: { resize: SIZE_32_32, multi: X1, ext: WEBP }) { url } } } }
          current { id matchStatus scheduledAtStamp dateOnly winner
            periodScore { type homeScore awayScore } currentMinute currentTime
            home { score team { id name links { link } normal: logotype(input: { resize: SIZE_32_32, multi: X1, ext: WEBP }) { url } } }
            away { score team { id name links { link } normal: logotype(input: { resize: SIZE_32_32, multi: X1, ext: WEBP }) { url } } } }
          next { id matchStatus scheduledAtStamp dateOnly winner
            periodScore { type homeScore awayScore } currentMinute currentTime
            home { score team { id name links { link } normal: logotype(input: { resize: SIZE_32_32, multi: X1, ext: WEBP }) { url } } }
            away { score team { id name links { link } normal: logotype(input: { resize: SIZE_32_32, multi: X1, ext: WEBP }) { url } } } }
        }
      }
    } } } }"""

# Football standings: current season, regular stage, overall table (with club logos).
Q_SOCCER_STANDINGS = """query standings($tournamentId: ID!) { statQueries { football { tournament(id: $tournamentId) { currentSeason {
      id name year
      stages { name type active teamStanding { total { rank team { id name normal: logotype(input: { resize: SIZE_32_32, multi: X1, ext: WEBP }) { url } }
  played win draw loss goalsFor goalsAgainst goalDiff points } } } } } } } }"""

# Hockey standings: per-conference rankings with division detail (with club logos).
Q_HOCKEY_STANDINGS = """query standings($tournamentId: ID!) { statQueries { hockey { tournament(id: $tournamentId) { currentSeason {
      id name
      ranking { conferenceName divisions { name } teamStandings {
        team { id name normal: logotype(input: { resize: SIZE_32_32, multi: X1, ext: WEBP }) { url } }
        conference division divisionRank conferenceRank divisionSeed conferenceSeed
        matchesPlayed wins loses points goalsFor goalsAgainst overtimeWins overtimeLosses
        shootoutWins shootoutLosses clinchStatus winPercentage } } } } } } }"""

# stage 32: football transfers — a news-style feed, football only (sports.ru
# has no hockey transfers; probed 23.12.2026). ``first`` caps at 50, and
# ``filter.tournamentId`` takes the site's URL slugs — the same keys as
# SLUG_TO_LEAGUE. Transfer nodes carry no tournament of their own, so a row's
# league is only known from the filter that fetched it (global rows: None).
Q_TRANSFER = """query transfers($filter: statTransferFilterInput, $first: Int!, $after: String) { statQueries { football { transfers(filter: $filter, first: $first, after: $after, sort: DATE_DESC) {
  totalCount
  edges { node { id type date age player { id name } teamFrom { id name } teamTo { id name } value { amount currency } } }
  pageInfo { hasNextPage endCursor }
} } } }"""

# sports.ru match status -> our pre/live/post lifecycle.
_STATE_BY_STATUS = {
    "NOT_STARTED": "pre",
    "POSTPONED": "pre",
    "DELAYED": "pre",
    "START_DELAYED": "pre",
    "UNDEFINED": "pre",
    "LIVE": "live",
    "CLOSED": "post",
    "ENDED": "post",
    "CANCELLED": "post",
    "ABANDONED": "post",
}

# Human-readable text for the abnormal states worth showing.
_STATUS_TEXT_RU = {
    "POSTPONED": "перенесён",
    "DELAYED": "задержка",
    "START_DELAYED": "задержка старта",
    "CANCELLED": "отменён",
    "ABANDONED": "прерван",
}

# sports.ru hockey period codes -> short display labels.
_PERIOD_LABEL = {"PERIOD_1": "П1", "PERIOD_2": "П2", "PERIOD_3": "П3", "PERIOD_4": "П4", "PERIOD_5": "П5"}


def _stamp_to_ms(stamp: int | None) -> int | None:
    """sports.ru gives unix seconds; our records use epoch millis."""
    return int(stamp) * 1000 if stamp else None


_YEAR_RE = re.compile(r"(\d{4})/(\d{4})")
_SHORT_YEAR_RE = re.compile(r"(\d{2})-(\d{2})")


def _season_key(season: dict) -> str:
    """Normalize a season to a "2026/2027"-style key.

    sports.ru names seasons inconsistently ("2026/2027" vs "NHL 2026/2027");
    without normalizing, the same season lands under two keys. The tournament
    id ("nhl_26-27") is the fallback when the name carries no year range.
    """
    name = season.get("name") or ""
    m = _YEAR_RE.search(name)
    if m:
        return f"{m.group(1)}/{m.group(2)}"
    m = _SHORT_YEAR_RE.search(season.get("id") or "")
    if m:
        return f"20{m.group(1)}/20{m.group(2)}"
    return name or season.get("id") or ""


def _utc_day(ms: int) -> str:
    return dt.datetime.fromtimestamp(ms / 1000, tz=dt.UTC).date().isoformat()


def _state(status: str | None) -> str:
    return _STATE_BY_STATUS.get((status or "").upper(), "pre")


def _status_text(match: dict, sport: str) -> str | None:
    """Short display text for a live/abnormal match, ``None`` for boring ones."""
    status = (match.get("status") or match.get("matchStatus") or "").upper()
    if status == "LIVE":
        if sport == "soccer":
            minute = match.get("currentMinute") or match.get("currentTime") or ""
            return f"{minute}'" if str(minute).strip() else None
        return _PERIOD_LABEL.get(match.get("period") or "", None)
    return _STATUS_TEXT_RU.get(status)


def _side_record(side: dict | None) -> SideRecord | None:
    """Build one SideRecord from a ``home``/``away`` node of any query."""
    if not side:
        return None
    team = side.get("team") or {}
    link = team.get("link") or (team.get("links") or {}).get("link") or None
    logo = (team.get("normal") or {}).get("url") or None
    return SideRecord(
        provider=PROVIDER,
        provider_id=team.get("id") or None,
        name=team.get("name") or link or "",
        logo_url=logo,
    )


def _to_game(match: dict, league_id: str, sport: str) -> GameRecord | None:
    """Map one sports.ru match node to a GameRecord; ``None`` if unusable."""
    home = _side_record(match.get("home"))
    away = _side_record(match.get("away"))
    if home is None and away is None:
        return None
    start_ms = _stamp_to_ms(match.get("scheduledAtStamp"))
    if start_ms is None:
        return None
    state = _state(match.get("status") or match.get("matchStatus"))

    # Scores only make sense once the match is under way or done; "pre" rows
    # carry placeholder zeros we must not surface.
    if state != "pre":
        raw_home = match.get("home") or {}
        raw_away = match.get("away") or {}
        if home is not None and raw_home.get("score") is not None:
            home.score = str(int(raw_home["score"]))
        if away is not None and raw_away.get("score") is not None:
            away.score = str(int(raw_away["score"]))

    winner = (match.get("winner") or "").upper()
    if winner == "HOME" and home:
        home.winner = True
    elif winner == "AWAY" and away:
        away.winner = True

    return GameRecord(
        id=f"{PROVIDER}:{sport}:{match.get('id')}",
        league_id=league_id,
        source=PROVIDER,
        start_ms=start_ms,
        state=state,
        status_text=_status_text(match, sport),
        home=home,
        away=away,
        all_day=bool(match.get("dateOnly")),
    )


def parse_hockey_bydate(payload: dict, day: str, slug_to_league: dict[str, str]) -> list[GameRecord]:
    """Hockey day calendar edges -> GameRecords for the leagues we asked about."""
    games: list[GameRecord] = []
    data = (payload.get("data") or {}).get("matchCenterQueries", {}).get("byDate") or {}
    for edge in data.get("edges") or []:
        league_id = slug_to_league.get((edge.get("node") or {}).get("tournament", {}).get("id")
                                       or edge.get("title") or "")
        if league_id is None:
            continue  # tournament we do not serve — skip silently
        for match in (edge.get("node") or {}).get("games") or []:
            start_ms = _stamp_to_ms(match.get("scheduledAtStamp"))
            if start_ms is None or _utc_day(start_ms) != day:
                continue
            game = _to_game(match, league_id, "hockey")
            if game is not None:
                games.append(game)
    return games


def parse_soccer_teaser(payload: dict, day: str | None, league_id: str) -> list[GameRecord]:
    """Football league teaser (last/current/next) -> GameRecords.

    ``day`` filters to one calendar day (UTC); ``None`` keeps everything.
    """
    games: list[GameRecord] = []
    season = ((payload.get("data") or {}).get("statQueries", {}).get("football", {}).get("tournament") or {}).get(
        "currentSeason"
    ) or {}
    teaser = season.get("teaser") or {}
    for key in ("last", "current", "next"):
        for match in teaser.get(key) or []:
            start_ms = _stamp_to_ms(match.get("scheduledAtStamp"))
            if start_ms is None:
                continue
            if day is not None and _utc_day(start_ms) != day:
                continue
            game = _to_game(match, league_id, "soccer")
            if game is not None:
                games.append(game)
    return games


def parse_soccer_standings(payload: dict, league_id: str) -> StandingTable | None:
    """Football standings: first stage carrying rows (the main table)."""
    season = ((payload.get("data") or {}).get("statQueries", {}).get("football", {}).get("tournament") or {}).get(
        "currentSeason"
    ) or {}
    season_key = _season_key(season)
    for stage in season.get("stages") or []:
        rows = ((stage.get("teamStanding") or {}).get("total")) or []
        if rows:
            table = StandingTable(league_id=league_id, season=season_key)
            for row in rows:
                team = row.get("team") or {}
                table.rows.append(
                    StandingRow(
                        provider=PROVIDER,
                        league_id=league_id,
                        season=season_key,
                        provider_id=team.get("id"),
                        name=team.get("name") or "",
                        logo_url=(team.get("normal") or {}).get("url"),
                        position=int(row.get("rank") or 0),
                        played=int(row.get("played") or 0),
                        won=int(row.get("win") or 0),
                        drawn=int(row.get("draw") or 0),
                        lost=int(row.get("loss") or 0),
                        points=int(row.get("points") or 0),
                        goals_for=row.get("goalsFor"),
                        goals_against=row.get("goalsAgainst"),
                    )
                )
            return table
    return None


def parse_hockey_standings(payload: dict, league_id: str) -> StandingTable | None:
    """Hockey standings: merge conference rankings into one league table.

    sports.ru reports per-conference tables; we sort the union by points and
    keep conference/division detail on each row.
    """
    season = ((payload.get("data") or {}).get("statQueries", {}).get("hockey", {}).get("tournament") or {}).get(
        "currentSeason"
    ) or {}
    season_key = _season_key(season)
    flat: list[tuple[StandingRow, dict]] = []
    for conf in season.get("ranking") or []:
        for row in conf.get("teamStandings") or []:
            team = row.get("team") or {}
            sr = StandingRow(
                provider=PROVIDER,
                league_id=league_id,
                season=season_key,
                provider_id=team.get("id"),
                name=team.get("name") or "",
                logo_url=(team.get("normal") or {}).get("url"),
                position=0,  # assigned after sorting
                played=int(row.get("matchesPlayed") or 0),
                won=int(row.get("wins") or 0),
                drawn=0,  # hockey has no draws
                lost=int(row.get("loses") or 0),
                points=int(row.get("points") or 0),
                goals_for=row.get("goalsFor"),
                goals_against=row.get("goalsAgainst"),
                conference=row.get("conference"),
                division=row.get("division"),
                division_rank=row.get("divisionRank"),
            )
            flat.append((sr, row))
    if not flat:
        return None
    flat.sort(key=lambda pair: (-pair[0].points, -pair[0].won, -(pair[0].goals_for or 0),
                                pair[1].get("conferenceSeed") or 0, pair[1].get("divisionSeed") or 0))
    table = StandingTable(league_id=league_id, season=season_key)
    for i, (sr, _) in enumerate(flat, start=1):
        sr.position = i
        table.rows.append(sr)
    return table


# ---------------------------------------------------------------- transfers (stage 32)


def _transfers_block(payload: dict) -> dict:
    """The ``transfers`` connection of a transfers payload ({} when absent)."""
    data = (payload.get("data") or {}).get("statQueries") or {}
    football = data.get("football") or {}
    return football.get("transfers") or {}


def _date_to_ms(value: object) -> int | None:
    """``2026-12-22T00:00:00Z`` -> UTC epoch millis; None when unparsable."""
    if not value:
        return None
    try:
        when = dt.datetime.fromisoformat(str(value))  # py3.11+ parses the "Z" suffix
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.UTC)
    return int(when.timestamp() * 1000)


def parse_transfers(payload: dict, league_id: str | None = None) -> list[TransferRecord]:
    """The transfers feed -> TransferRecords (stage 32).

    ``league_id`` is stamped only on league-filtered fetches: sports.ru
    transfer nodes carry no tournament, so global-feed rows keep ``None``.
    Nodes without an id or a parsable date are skipped — the schema marks
    both NON_NULL, but a shape change must not crash the whole pass.
    """
    out: list[TransferRecord] = []
    for edge in _transfers_block(payload).get("edges") or []:
        node = edge.get("node") or {}
        raw_id = node.get("id")
        date_ms = _date_to_ms(node.get("date"))
        if not raw_id or date_ms is None:
            continue
        player = node.get("player") or {}
        team_from = node.get("teamFrom") or {}
        team_to = node.get("teamTo") or {}
        value = node.get("value") or {}
        out.append(TransferRecord(
            id=f"{PROVIDER}:{raw_id}",
            source=PROVIDER,
            type=str(node.get("type") or "UNKNOWN"),
            date_ms=date_ms,
            player_id=player.get("id"),
            player_name=str(player.get("name") or ""),
            age=node.get("age"),
            team_from_id=team_from.get("id"),
            team_from_name=team_from.get("name"),
            team_to_id=team_to.get("id"),
            team_to_name=team_to.get("name"),
            value_amount=value.get("amount"),
            value_currency=value.get("currency"),
            league_id=league_id,
        ))
    return out


class SportsRuSource(Source):
    """sports.ru GraphQL client: day calendars for hockey, teasers + tables for football."""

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
            "Referer": "https://www.sports.ru/",
            "Content-Type": "application/json",
            "x-platform": "desktop",
        }

    async def _post(self, query: str, variables: dict) -> dict:
        await _get_limiter().wait()  # stage-4 politeness: min gap between calls
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
            resp = await client.post(ENDPOINT, json={"query": query, "variables": variables},
                                     headers=self._headers())
            if resp.status_code in (403, 429):
                raise SourceBlockedError(resp.status_code, PROVIDER)
            resp.raise_for_status()
            limit = get_settings().max_response_bytes
            if len(resp.content) > limit:
                raise RuntimeError(f"response too large: {len(resp.content)} > {limit}")
            payload = resp.json()
        if payload.get("errors"):
            raise RuntimeError(f"GraphQL errors: {payload['errors'][:1]}")
        return payload

    def supports(self, league_id: str) -> bool:
        return league_id in LEAGUE_TO_SLUG

    async def fetch(self, leagues: list[str], day: str) -> SourceResult:
        """Games for ``day`` across the leagues sports.ru can serve.

        Never raises: transport or GraphQL problems land in ``warnings``.
        """
        result = SourceResult(provider=self.name)
        wanted = [lid for lid in leagues if lid in LEAGUE_TO_SLUG]
        if not wanted:
            return result

        hockey_leagues = {lid for lid in wanted if lid.startswith("hockey/")}
        soccer_leagues = [lid for lid in wanted if lid.startswith("soccer/")]

        if hockey_leagues:
            slug_to_league = {LEAGUE_TO_SLUG[lid]: lid for lid in hockey_leagues}
            try:
                payload = await self._post(
                    Q_HOCKEY_BYDATE, {"filter": {"date": day, "sports": ["TEASER_ICEHOCKEY"]}}
                )
                result.games.extend(parse_hockey_bydate(payload, day, slug_to_league))
            except SourceBlockedError:
                raise  # blocking is pass-level: the collector must record it
            except Exception as exc:  # noqa: BLE001 - one broken league must not sink the pass
                result.warnings.append(f"hockey byDate failed: {exc!r}")

        for league_id in soccer_leagues:
            slug = LEAGUE_TO_SLUG[league_id]
            try:
                payload = await self._post(Q_SOCCER_TEASER, {"tournamentId": slug})
                result.games.extend(parse_soccer_teaser(payload, day, league_id))
            except SourceBlockedError:
                raise
            except Exception as exc:  # noqa: BLE001 - degrade to warning, keep going
                result.warnings.append(f"{league_id} teaser failed: {exc!r}")

        return result

    async def fetch_standings(self, league_id: str) -> StandingTable | None:
        """Current-season standings table for one league, or ``None``."""
        slug = LEAGUE_TO_SLUG.get(league_id)
        if slug is None:
            return None
        query, sport = (Q_SOCCER_STANDINGS, "soccer") if league_id.startswith("soccer/") else (Q_HOCKEY_STANDINGS, "hockey")
        try:
            payload = await self._post(query, {"tournamentId": slug})
        except SourceBlockedError:
            raise
        except Exception:  # noqa: BLE001 - unreachable source == None table, never a crash
            return None
        parser = parse_soccer_standings if sport == "soccer" else parse_hockey_standings
        return parser(payload, league_id)

    async def fetch_transfers(self, leagues: list[str]) -> SourceResult:
        """stage 32: the transfers feed — global stream + per-league filters.

        One global stream (freshest moves, up to two pages of 50) plus one
        filtered query per catalog league sports.ru covers. Per-league
        failures degrade to warnings; only a 403/429 aborts the whole fetch
        (``SourceBlockedError``), like every other sports.ru call.
        """
        result = SourceResult(provider=self.name)
        try:
            payload = await self._post(
                Q_TRANSFER, {"filter": None, "first": 50, "after": None})
            result.transfers.extend(parse_transfers(payload))
            info = _transfers_block(payload).get("pageInfo") or {}
            if info.get("hasNextPage") and info.get("endCursor"):
                payload2 = await self._post(
                    Q_TRANSFER, {"filter": None, "first": 50,
                                 "after": info["endCursor"]})
                result.transfers.extend(parse_transfers(payload2))
        except SourceBlockedError:
            raise
        except Exception as exc:  # noqa: BLE001 - degrade to warning, keep going
            result.warnings.append(f"transfers global feed failed: {exc!r}")

        for league_id in leagues:
            slug = LEAGUE_TO_SLUG.get(league_id)
            if not slug:
                continue
            try:
                page = await self._post(
                    Q_TRANSFER, {"filter": {"tournamentId": slug},
                                 "first": 50, "after": None})
                result.transfers.extend(parse_transfers(page, league_id))
            except SourceBlockedError:
                raise
            except Exception as exc:  # noqa: BLE001 - degrade to warning, keep going
                result.warnings.append(f"transfers {league_id} failed: {exc!r}")
        return result