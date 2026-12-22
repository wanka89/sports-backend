"""championat.com provider.

Two access paths, both plain HTTP behind one cookie (``unity_pause_sso=1``);
without it the site answers with an SSO interstitial instead of data, so every
response is content-type-checked and degrades to a warning rather than a crash:

* ``/stat/data/<day>`` — the whole day's calendar as JSON: every sport, every
  tournament that day, with live scores, statuses, winners and club logos.
  One request covers all leagues, and each tournament node carries its URL
  section (``link``) plus a display name — enough to map it to a catalog
  league without any id lookup. Tennis (ATP/WTA) rides the same feed — stage
  25 merged the former championat_tennis provider in; grand-slam tournaments
  split tours by the competition name, and uncatalogued sections (Davis/Fed
  Cup, Olympic tennis) are skipped.
* ``/stat/tournament/search/`` — the tournament catalog. Tournament ids rotate
  per season, so they are resolved here at runtime and cached (never
  hardcoded). Standings live at ``/<sport>/_<section>/tournament/<id>/table/``
  as HTML; the parser anchors on the goals cell (``110-63``) so it survives
  the varying rank/form/icon columns, and dedupes hidden-tab duplicates.

All parsing is pure functions over the payload; tests run offline from saved
fixtures with an injected ``MockTransport``.
"""
from __future__ import annotations

import datetime as dt
import logging
import re
import time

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
)

log = logging.getLogger(__name__)

PROVIDER = "championat"
BASE = "https://www.championat.com"
DAY_URL = BASE + "/stat/data/{day}"  # canonical URL: no trailing slash (the
#                                   slashed variant 301-redirects into an SSO wall)
SEARCH_URL = BASE + "/stat/tournament/search/"
TABLE_URL = BASE + "/{sport}/_{section}/tournament/{tid}/table/"
_COOKIE = "unity_pause_sso=1"

#: championat sport label -> catalog sport (only "football" differs)
SPORT_BY_LABEL = {"football": "soccer", "hockey": "hockey", "basketball": "basketball"}

#: Championat times are Moscow wall time (fixed UTC+3, no tz database needed).
_MOSCOW = dt.timezone(dt.timedelta(hours=3))

#: catalog league id -> (sport label, URL section, name keyword). The keyword
#: keeps cups/super cups out of the same section ("Кубок Англии" vs "Премьер-
#: лига"), the section keeps look-alikes out ("Серия А" Cyrillic-А vs Series B).
LEAGUE_TARGETS: dict[str, tuple[str, str, str]] = {
    "soccer/rus.1": ("football", "russiapl", "Премьер-лига"),
    # Second League A/B (stage 19): one section, two tournaments; the search
    # catalog spells them «Россия — Leon-Вторая лига А/Б».
    "soccer/rus.2.a": ("football", "russia2d", "Вторая лига А"),
    "soccer/rus.2.b": ("football", "russia2d", "Вторая лига Б"),
    "soccer/eng.1": ("football", "england", "Премьер-лига"),
    "soccer/esp.1": ("football", "spain", "Ла Лига"),
    "soccer/ita.1": ("football", "italy", "Серия А"),
    "soccer/ger.1": ("football", "germany", "Бундеслига"),
    "soccer/fra.1": ("football", "france", "Лига 1"),
    "soccer/uefa.champions": ("football", "ucl", "Лига чемпионов"),
    "soccer/uefa.europa": ("football", "europeleague", "Лига Европы"),
    "soccer/usa.1": ("football", "mls", "Major League Soccer"),
    # Ekstraklasa tables (stage 16v audit): championat spells it «Экстракласса»
    # (their typo) in the tournament search. Games stay with MatchTV — see
    # GAMES_OVERRIDES in assignment.py.
    "soccer/matchtv.pol.1": ("football", "other", "Экстракласса"),
    "hockey/khl": ("hockey", "superleague", "КХЛ"),
    "hockey/nhl": ("hockey", "nhl", "регулярный чемпионат"),
    "hockey/matchtv.vhl": ("hockey", "highleague", "ВХЛ"),
    "hockey/matchtv.mhl": ("hockey", "mhl", "МХЛ"),
    "basketball/nba": ("basketball", "nba", "регулярный чемпионат"),
    "basketball/matchtv.vtb": ("basketball", "vtbleague", "Единая лига"),
}

#: the tennis leagues championat serves too (stage 25, merged from the former
#: championat_tennis provider — same day feed, different match schema)
TENNIS_LEAGUES: frozenset[str] = frozenset({"tennis/atp", "tennis/wta"})

#: tennis status labels that mean the match is over (or will never be played)
_TERMINAL_LABELS = frozenset({"fin", "cans", "postpon"})

#: WTA markers inside a grand-slam competition name
_WTA_NAME_RE = re.compile(r"\(ж\)|девуш|женщин", re.IGNORECASE)
#: tour section inside a tennis tournament link: /tennis/_atp/tournament/<id>/grid/
_SECTION_RE = re.compile(r"/tennis/_([a-z-]+)/tournament/")

#: one limiter shared by every ChampionatSource instance (stage-4 politeness)
_limiter: RateLimiter | None = None


def _get_limiter() -> RateLimiter:
    global _limiter
    if _limiter is None:
        _limiter = RateLimiter(get_settings().provider_call_interval_seconds)
    return _limiter


#: tournament-id cache: (sport, section, keyword) -> (expires_ms, tournament id).
#: Ids rotate per season, so the TTL is short; a miss just re-fetches the catalog.
_ID_TTL_MS = 24 * 3600 * 1000
_id_cache: dict[str, tuple[int, str]] = {}


# --------------------------------------------------------------------------- day calendar


def _league_for_node(sport_label: str, node: dict) -> str | None:
    """Map a day-data tournament node to a catalog league id, or ``None``.

    The node's ``link`` carries the URL section and its ``name`` /
    ``name_tournament`` the display name; together they identify the league
    without asking the search catalog (whose ids rotate per season).
    """
    m = re.search(r"/_([^/]+)/", node.get("link") or "")
    if not m:
        return None
    section = m.group(1)
    names = [node.get("name") or "", node.get("name_tournament") or ""]
    for league_id, (sl, sec, keyword) in LEAGUE_TARGETS.items():
        if sl == sport_label and sec == section and any(keyword in n for n in names):
            return league_id
    return None


def _state(flags: dict, status: dict) -> str:
    """Championat flags/status -> our pre/live/post lifecycle."""
    if flags.get("is_played") or flags.get("is_passed"):
        return "post"
    if flags.get("live"):
        return "live"
    label = (status.get("label") or "").lower()
    if label and label not in ("dns", "fin"):
        return "live"  # a period clock is running even if the flag lags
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


def _side_record(team: dict | None) -> SideRecord | None:
    if not team:
        return None
    icon = team.get("icon") or ""
    logo = icon if icon and "nopic" not in icon else None  # placeholder shields aren't artwork
    return SideRecord(
        provider=PROVIDER,
        provider_id=str(team["id"]) if team.get("id") else None,
        name=team.get("name") or "",
        logo_url=logo,
    )


_SHOOTOUT_RE = re.compile(r"^\s*(\d+)\s*:\s*(\d+)\s*$")


def _to_game(match: dict, league_id: str, sport_label: str) -> GameRecord | None:
    """Map one championat match node to a GameRecord; ``None`` if unusable."""
    teams = match.get("teams") or []
    if len(teams) < 2:
        return None
    sport = SPORT_BY_LABEL.get(sport_label, sport_label)
    start_ms, time_valid = _start_ms(match.get("date") or "", match.get("time"))
    if start_ms is None:
        return None
    flags = match.get("flags") or {}
    status = match.get("status") or {}
    state = _state(flags, status)

    home = _side_record(teams[0])
    away = _side_record(teams[1])

    # Scores only make sense once the match is under way or done; "pre" rows
    # carry placeholder zeros we must not surface.
    if state != "pre" and home is not None and away is not None:
        score = match.get("score") or {}
        th, ta = score.get("totalHome"), score.get("totalAway")
        extra = ((match.get("result") or {}).get("detailed") or {}).get("extra") or ""
        shootout = _SHOOTOUT_RE.match(extra)
        if th is not None and ta is not None:
            if shootout:  # soccer shootouts: main score + penalty suffix, e.g. "0 (3)"
                home.score = f"{th} ({shootout.group(1)})"
                away.score = f"{ta} ({shootout.group(2)})"
            else:
                home.score = str(th)
                away.score = str(ta)

    if teams[0].get("winner") == 1 and home:
        home.winner = True
    elif teams[1].get("winner") == 1 and away:
        away.winner = True

    return GameRecord(
        id=f"{PROVIDER}:{sport}:{match.get('id')}",
        league_id=league_id,
        source=PROVIDER,
        start_ms=start_ms,
        state=state,
        # live clock text ("2-й период, 56'") is worth showing; finished/dns rows are not
        status_text=status.get("name") if state == "live" else None,
        title=match.get("name") or "",
        home=home,
        away=away,
        time_valid=time_valid,
    )


def parse_day(payload: dict) -> list[GameRecord]:
    """Day-data JSON -> GameRecords for every league we serve."""
    games: list[GameRecord] = []
    for sport_label, block in (payload.get("matches") or {}).items():
        if sport_label == "tennis":
            games.extend(_tennis_day(block))  # stage 25: merged from championat_tennis
            continue
        for node in (block.get("tournaments") or {}).values():
            league_id = _league_for_node(sport_label, node)
            if league_id is None:
                continue  # tournament we do not serve — skip silently
            for match in node.get("matches") or []:
                game = _to_game(match, league_id, sport_label)
                if game is not None:
                    games.append(game)
    return games


# --------------------------------------------------------------------------- tennis (stage 25)

def _tennis_league_for(section: str | None, names: list[str]) -> str | None:
    """Map a tennis tournament to a catalog league id, or ``None`` to skip.

    ``section`` comes from the tournament link (``_atp``/``_wta``/
    ``_grandslam``/...); grand slams need the competition name to tell the
    tours apart: a ``(ж)`` marker or «девушки/женщин» means WTA, anything
    else (``(м)``, plain names) is mapped to **ATP** — an unmarked slam is
    treated as men's rather than dropped, since dropping would silently lose
    the match. Unknown sections (Davis/Fed Cup, Olympic tennis) are not in
    the catalog and are skipped silently.
    """
    if section == "atp":
        return "tennis/atp"
    if section == "wta":
        return "tennis/wta"
    if section == "grandslam":
        return "tennis/wta" if any(_WTA_NAME_RE.search(n) for n in names) else "tennis/atp"
    return None


def _tennis_state(match: dict) -> str:
    """Tennis flags/status -> our pre/live/post lifecycle.

    Unlike the team path this treats ``fin``/``cans``/``postpon`` labels as
    post: a tennis day row keeps its clock label long after the match ended.
    """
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


def _match_slug(match: dict) -> str:
    """Stable id piece from the match URL: ``/tennis/_atp/tournament/80690/match/1535580/``
    -> ``tennis-_atp-tournament-80690-match-1535580``; the bare match id is the
    fallback when the feed omits the link (pre-match rows sometimes do).
    """
    link = (match.get("link") or "").strip()
    if link:
        return link.strip("/").replace("/", "-")
    return str(match.get("id") or "")


def _set_scores(match: dict) -> str:
    """Set-by-set score line (``"6:4 6:0"``) or ``""`` when the feed has none."""
    score = match.get("score") or {}
    direct = score.get("direct") or {}
    return str(direct.get("main") or "")


def _tennis_side(team: dict | None) -> SideRecord | None:
    """One player side; ``provider_id`` is the championat player id when known."""
    if not team:
        return None
    players = team.get("players") or []
    player_id = str(players[0]["id"]) if players and players[0].get("id") else None
    name = team.get("name") or ""
    if not name and players:
        name = " ".join(p for p in (players[0].get("surname"), players[0].get("name")) if p)
    return SideRecord(provider=PROVIDER, provider_id=player_id, name=name)


def _tennis_game(match: dict, league_id: str, tournament_name: str) -> GameRecord | None:
    """Map one championat tennis match node to a GameRecord; ``None`` if unusable."""
    teams = match.get("teams") or []
    if len(teams) < 2:
        return None
    start_ms, time_valid = _start_ms(match.get("date") or "", match.get("time"))
    if start_ms is None:
        return None  # without a date the record cannot be placed on the calendar
    state = _tennis_state(match)

    home = _tennis_side(teams[0])
    away = _tennis_side(teams[1])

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


def _tennis_day(block: dict) -> list[GameRecord]:
    """The tennis block of the day feed -> GameRecords for ATP and WTA.

    Off-season months simply carry no ``tennis`` block (an empty day is
    normal, not an error); the match-level ``section`` overrides the
    tournament link's section when present.
    """
    games: list[GameRecord] = []
    for node in (block.get("tournaments") or {}).values():
        link = node.get("link") or ""
        m = _SECTION_RE.search(link)
        node_section = m.group(1) if m else None
        node_name = node.get("name") or ""
        for match in node.get("matches") or []:
            comp = ((match.get("tournament") or {}).get("name")) or ""
            section = match.get("section") or node_section
            league_id = _tennis_league_for(section, [comp, node_name])
            if league_id is None:
                continue  # Davis/Fed Cup/Olympic and other uncatalogued sections
            game = _tennis_game(match, league_id, comp or node_name)
            if game is not None:
                games.append(game)
    return games

# ------------------------------------------------------------------ standings (HTML)

# Title divs on group pages carry modifier classes ("tournament-title _sm")
# and wrapper divs may sit between the title and its table — hence the
# relaxed class match plus a guarded gap that never crosses another title
# div or an intervening table.
_PAIR_RE = re.compile(
    r'<div class="[^"]*tournament-title[^"]*"\s*>([^<]*?)\s*</div>'
    r'((?:(?!<table|tournament-title).)*?)'
    r'<table[^>]*>(.*?)</table>',
    re.DOTALL,
)
#: Knockout-panel titles on football group pages («Стыковые матчи»,
#: «Финал четырёх», «1/2 финала», «За 3-е место», переходные раунды): bracket
#: tables, not league groups — matched case-insensitively as substrings.
_KO_TITLE_MARKERS = ("стыков", "финал", "за 3-е место", "переходн")
_TABLE_RE = re.compile(r"<table[^>]*>(.*?)</table>", re.DOTALL)
_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.DOTALL)
_CELL_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.DOTALL)
_TEAM_RE = re.compile(r"/teams/(\d+)/")
_NAME_CLASS_RE = re.compile(r'table-item__name">\s*([^<]+?)\s*<')
_NAME_LINK_RE = re.compile(r'/teams/\d+/[^>]*>\s*([^<]+?)\s*<')
_LOGO_RE = re.compile(r'<img[^>]+src="(https://img\.championat\.com/[^"]*/team/[^"]+)"')
_GOALS_RE = re.compile(r"^(\d+)\s*-\s*(\d+)$")
_PANE_RE = re.compile(r'<div class="tournament-tabs[^"]*"[^>]*data-type="([^"]+)"')


def _season(html: str, sport: str = "") -> str | None:
    """Current season ("2026/2027") from the page's activeTournament embed."""
    i = html.find('"activeTournament"')
    if i < 0:
        return None
    m = re.search(r'"year"\s*:\s*"(\d{4}/\d{4})"', html[i:i + 800])
    if m:
        return m.group(1)
    # Fall–spring leagues (Вторая лига) spell the season with a single year
    # ("2026"); expand with the sport convention — soccer counts the start
    # year, hockey/basketball the end year.
    m = re.search(r'"year"\s*:\s*"(\d{4})"', html[i:i + 800])
    if not m:
        return None
    year = int(m.group(1))
    if sport == "soccer":
        return f"{year}/{year + 1}"
    if sport in ("hockey", "basketball"):
        return f"{year - 1}/{year}"
    return None


def _all_tab(html: str) -> str:
    """Content of the standings' "all" tab (home/away tabs are duplicates).

    The tabs are siblings in document order; slicing between the tab markers
    avoids tracking nested divs. No tabs at all -> the whole page is the table.
    """
    marks = list(_PANE_RE.finditer(html))
    if not marks:
        return html
    ends = [m.start() for m in marks[1:]] + [len(html)]
    for mark, end in zip(marks, ends):
        if mark.group(1) == "all":
            return html[mark.end():end]
    return html[marks[0].end():ends[0]]  # no explicit "all": first tab wins


def _cells(row_html: str) -> list[str]:
    """Row cells as plain text: tags stripped, inner whitespace collapsed."""
    return [" ".join(re.sub(r"<[^>]+>", " ", c).split()) for c in _CELL_RE.findall(row_html)]


def _parse_row(row_html: str) -> tuple[str, str, str | None, list[str]] | None:
    """(team_id, name, logo_url, cells) for a club row, ``None`` for others."""
    tm = _TEAM_RE.search(row_html)
    if not tm:
        return None
    nm = _NAME_CLASS_RE.search(row_html) or _NAME_LINK_RE.search(row_html)
    logo = _LOGO_RE.search(row_html)
    return tm.group(1), nm.group(1) if nm else "", logo.group(1) if logo else None, _cells(row_html)


def _row_stats(cells: list[str], name: str) -> dict | None:
    """Stats block of one row, anchored on the goals cell (``110-63``).

    Everything between the club-name cell and the goals cell is the stat
    prefix: 7 numbers = hockey (И В ВО ВБ ПБ ПО П), 4 = football (И В Н П).
    After the goals come points then percentage.
    """
    name_idx = next((i for i, c in enumerate(cells) if c == name), None)
    goals_idx = next((i for i, c in enumerate(cells) if _GOALS_RE.match(c)), None)
    if name_idx is None or goals_idx is None or goals_idx <= name_idx:
        return None
    prefix = [c for c in cells[name_idx + 1:goals_idx] if re.fullmatch(r"\d+", c)]
    played, won, drawn, lost = 0, 0, 0, 0
    if len(prefix) == 7:  # hockey: wins include OT/shootout wins, losses include both
        played = int(prefix[0])
        won = int(prefix[1]) + int(prefix[2]) + int(prefix[3])
        lost = int(prefix[4]) + int(prefix[5]) + int(prefix[6])
    elif len(prefix) == 4:  # football: И В Н П
        played, won, drawn, lost = (int(x) for x in prefix)
    elif len(prefix) == 3:  # basketball: И В П (no draws)
        played, won, lost = (int(x) for x in prefix)
    else:
        return None
    gm = _GOALS_RE.match(cells[goals_idx])
    points = next((int(c) for c in cells[goals_idx + 1:] if re.fullmatch(r"\d+", c)), 0)
    return {
        "played": played, "won": won, "drawn": drawn, "lost": lost,
        "points": points,
        "goals_for": int(gm.group(1)), "goals_against": int(gm.group(2)),
    }


def _is_ko_title(title: str) -> bool:
    """True for knockout-panel titles («Стыковые матчи», «Финал четырёх»...)."""
    lowered = title.casefold()
    return any(marker in lowered for marker in _KO_TITLE_MARKERS)


def parse_standings_html(html: str, league_id: str) -> StandingTable | None:
    """Standings page HTML -> StandingTable, or ``None`` when unparsable.

    The page repeats the table per hidden tab (all/home/away) and, for hockey,
    adds conference/division sub-tables. We take the "all" tab, use the widest
    table as the main one (overall order + positions), and merge conference /
    division metadata from the titled sub-tables by team id.

    МХЛ merges conference and division into one title ("Западная Конференция —
    Золотой"): it splits on the dash into conference + division, ranked within
    the sub-table. Football group pages (Вторая лига) carry no overall table —
    the «Группа …» sub-tables are unioned, one conference per group, while
    knockout panels are never grouped.
    """
    season = _season(html, league_id.split("/", 1)[0])
    if not season:
        return None
    segment = _all_tab(html)
    pairs = _PAIR_RE.findall(segment)
    if pairs:
        tables = [(title, body) for title, _gap, body in pairs]
    else:
        tables = [("", body) for body in _TABLE_RE.findall(segment)]

    meta: dict[str, dict] = {}  # team_id -> conference/division detail
    groups: list[tuple[str, list[tuple]]] = []  # football group sub-tables, doc order
    main_body = ""
    main_count = 0
    for title, body in tables:
        rows = _parse_row_all(body)
        if _is_ko_title(title):
            continue  # knockout brackets are not a league group
        if "онференция" in title:  # Конференция (МХЛ adds the division tier)
            base, sep, tier = title.partition("—")
            for rank, (tid, _name, _logo, _cells) in enumerate(rows, start=1):
                entry = meta.setdefault(tid, {})  # merge: sub-table order varies
                entry["conference"] = base.strip() if sep else title.strip()
                if sep:
                    entry["division"] = tier.strip()
                    entry["division_rank"] = rank
                else:
                    entry.setdefault("division_rank", None)
            continue
        if "ивизион" in title:  # Дивизион
            for rank, (tid, _name, _logo, _cells) in enumerate(rows, start=1):
                meta.setdefault(tid, {})["division"] = title.strip()
                meta[tid]["division_rank"] = rank
            continue
        if "руппа" in title:  # Группа (football second-league style groups)
            groups.append((title.strip(), rows))
            for tid, _name, _logo, _cells in rows:
                meta.setdefault(tid, {})["conference"] = title.strip()
            continue
        if len(rows) > main_count:
            main_body, main_count = body, len(rows)

    table = StandingTable(league_id=league_id, season=season)
    if main_body:
        source_rows = [p for p in (_parse_row(r) for r in _ROW_RE.findall(main_body)) if p]
    elif groups:
        # Grouped league without an overall table: union the group tables,
        # each team keeping its within-group order; its conference (the group
        # title) already sits in ``meta``.
        source_rows = [row for _title, rows in groups for row in rows]
    else:
        return None

    seen: set[str] = set()
    position = 0  # only club rows count towards the position; headers don't
    for tid, name, logo, cells in source_rows:
        if tid in seen:
            continue  # hidden-tab duplicates
        seen.add(tid)
        position += 1
        stats = _row_stats(cells, name) or {}
        extra = meta.get(tid, {})
        table.rows.append(
            StandingRow(
                provider=PROVIDER,
                league_id=league_id,
                season=season,
                provider_id=tid,
                name=name,
                logo_url=logo,
                position=position,
                played=stats.get("played", 0),
                won=stats.get("won", 0),
                drawn=stats.get("drawn", 0),
                lost=stats.get("lost", 0),
                points=stats.get("points", 0),
                goals_for=stats.get("goals_for"),
                goals_against=stats.get("goals_against"),
                conference=extra.get("conference"),
                division=extra.get("division"),
                division_rank=extra.get("division_rank"),
            )
        )
    return table or None


def _parse_row_all(body: str) -> list[tuple[str, str, str | None, list[str]]]:
    rows = []
    for row_html in _ROW_RE.findall(body):
        parsed = _parse_row(row_html)
        if parsed is not None:
            rows.append(parsed)
    return rows


# ------------------------------------------------------------------------ source class


class ChampionatSource(Source):
    """championat.com client: day calendar JSON + HTML standings tables."""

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
            "Referer": BASE + "/stat/",
        }

    async def _get(self, url: str, want: str) -> str | dict:
        """GET with politeness/cap/blocking rules; ``want`` is "json" or "html".

        An SSO interstitial (HTML where JSON was asked, or vice versa) raises —
        callers degrade it to a warning or ``None``.
        """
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
            if want == "json" and "json" not in ctype:
                raise RuntimeError(f"expected JSON, got {ctype!r} (SSO wall?)")
            if want == "html" and "html" not in ctype:
                raise RuntimeError(f"expected HTML, got {ctype!r}")
            return resp.json() if want == "json" else resp.text

    def supports(self, league_id: str) -> bool:
        return league_id in LEAGUE_TARGETS or league_id in TENNIS_LEAGUES

    async def _resolve_tournament_id(self, sport_label: str, section: str, keyword: str) -> str | None:
        """Catalog lookup for one tournament's current-season id, cached."""
        key = f"{sport_label}:{section}:{keyword}"
        now = int(time.time() * 1000)
        hit = _id_cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
        payload = await self._get(SEARCH_URL, want="json")
        sports = payload if isinstance(payload, list) else []
        for sport in sports:
            if sport.get("label") != sport_label:
                continue
            for tournament in sport.get("tournaments") or []:
                m = re.search(rf"/{sport_label}/_{re.escape(section)}/tournament/(\d+)/",
                              tournament.get("link") or "")
                if m and keyword in (tournament.get("name") or ""):
                    _id_cache[key] = (now + _ID_TTL_MS, m.group(1))
                    return m.group(1)
        # nothing matched: log the target, so a renamed tournament surfaces as
        # a warning instead of a silently empty standings table
        log.warning("championat catalog: no %s/%s tournament matching %r",
                    sport_label, section, keyword)
        return None

    async def fetch(self, leagues: list[str], day: str) -> SourceResult:
        """Games for ``day`` across the leagues championat can serve.

        Never raises: transport or payload problems land in ``warnings``.
        """
        result = SourceResult(provider=self.name)
        wanted = [lid for lid in leagues if self.supports(lid)]
        if not wanted:
            return result
        try:
            payload = await self._get(DAY_URL.format(day=day), want="json")
        except SourceBlockedError:
            raise  # blocking is pass-level: the collector must record it
        except Exception as exc:  # noqa: BLE001 - one bad day must not sink the pass
            result.warnings.append(f"day data failed: {exc!r}")
            return result
        served = set(wanted)
        result.games = [g for g in parse_day(payload) if g.league_id in served]
        return result

    async def fetch_standings(self, league_id: str) -> StandingTable | None:
        """Current-season standings table for one league, or ``None``."""
        target = LEAGUE_TARGETS.get(league_id)
        if target is None:
            return None
        sport_label, section, keyword = target
        try:
            tid = await self._resolve_tournament_id(sport_label, section, keyword)
            if tid is None:
                return None
            html = await self._get(TABLE_URL.format(sport=sport_label, section=section, tid=tid),
                                   want="html")
        except SourceBlockedError:
            raise
        except Exception:  # noqa: BLE001 - unreachable source == None table, never a crash
            return None
        return parse_standings_html(html, league_id)
