"""Collection orchestration: fetch from enabled sources, persist, bookkeep.

Stage 9: leagues are split between providers by *assignment* (see
``app.core.sources.assignment``) — every league's games come from exactly one
provider and its standings table from exactly one, so the calendar no longer
doubles and tables no longer flip-flop. A provider blocked from an earlier
pass is skipped and its leagues fall through to the next in the chain. Sources
stay independent: a blocked or broken provider only affects its own slice of
the pass (its own ``SourceState`` row), the others still run.

Used by the manual admin endpoint; the scheduler (stage 4) calls the same
function on its cadences. The DB session is synchronous while sources are
async — sqlite with ``check_same_thread=False`` makes that safe within a
single coroutine.
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy.orm import Session

from app.collect import persist, persist_standings
from app.config import get_settings
from app.core import club_lang, models
from app.core.leagues import CATALOG
from app.core.sources import (
    assignment,
    championat,
    championat_tennis,
    espn,
    espn_mma,
    jolpica,
    matchtv,
    premierleague,
    scorehockey,
    scorelive,
    sportsru,
)
from app.core.sources.base import Source, SourceBlockedError
from app.db import get_session
from app.services.runtime_settings import get_provider_flags, get_scope

#: a day in milliseconds — the retention window's unit
_DAY_MS = 86_400_000

#: provider name -> factory; ``enabled_providers`` config picks the active ones
_SOURCE_POOL: dict[str, type] = {
    "sportsru": sportsru.SportsRuSource,
    "championat": championat.ChampionatSource,
    "matchtv": matchtv.MatchtvSource,
    "espn": espn.EspnSource,
    # stage 23: UFC fight cards — the day's scoreboard carries the whole card
    # (both fighters, weights, winners) in one request
    "espnmma": espn_mma.EspnMmaSource,
    "premierleague": premierleague.PremierleagueSource,
    # ЖХЛ standings (games stay with MatchTV) and the volleyball day feed
    "scorehockey": scorehockey.ScorehockeySource,
    "scorelive": scorelive.ScoreliveSource,
    # F1 calendar + drivers' championship (stage 23)
    "jolpica": jolpica.JolpicaSource,
    "championat_tennis": championat_tennis.ChampionatTennisSource,
}


def get_sources() -> list[Source]:
    """Active source instances — tests swap this out."""
    settings = get_settings()
    enabled = {p.strip() for p in settings.enabled_providers.split(",") if p.strip()}
    return [_SOURCE_POOL[name]() for name in _SOURCE_POOL if name in enabled]


def provider_names() -> list[str]:
    """Every known provider name (pool order), enabled or not."""
    return list(_SOURCE_POOL)


def _now_ms() -> int:
    return int(dt.datetime.now(dt.UTC).timestamp() * 1000)


def purge_old_games(session: Session, retention_days: int) -> int:
    """Delete finished games older than the retention window; returns the count.

    The scheduler's history pass calls this after collection, so the DB keeps
    roughly ``retention_days`` of history and no more (the frontend decides
    the window via /admin/settings). Standings are season-based and untouched.
    """
    cutoff = _now_ms() - retention_days * _DAY_MS
    deleted = session.query(models.Game).filter(models.Game.start_ms < cutoff).delete(
        synchronize_session=False
    )
    session.commit()
    return deleted


def _record_source_state(session: Session, provider: str, warnings: list[str], blocked: bool) -> None:
    """Update the per-provider bookkeeping row after a pass.

    ``blocked`` comes from a real 403/429: record ``blocked_until_ms`` so
    later passes short-circuit for the whole backoff window.
    """
    state = session.get(models.SourceState, provider) or models.SourceState(provider=provider)
    if blocked:
        state.blocked_until_ms = _now_ms() + get_settings().provider_block_seconds * 1000
        state.last_error = "; ".join(warnings)[:500] or "provider blocked (403/429)"
    elif warnings:
        state.last_error = "; ".join(warnings)[:500]
    else:
        state.last_ok_ms = _now_ms()
        state.last_error = None
        state.blocked_until_ms = 0
    session.add(state)
    session.commit()


def _blocked_names(session: Session, sources: dict[str, Source]) -> set[str]:
    """Providers with an active block recorded by an earlier pass."""
    now = _now_ms()
    blocked: set[str] = set()
    for name in sources:
        state = session.get(models.SourceState, name)
        if state is not None and state.blocked_until_ms > now:
            blocked.add(name)
    return blocked


async def collect(day: str | None = None, standings: bool | None = None) -> dict:
    """One collection pass over the active sources; returns a summary dict.

    Each league is fetched from exactly one provider for games and one for
    standings (stage-9 assignment). A provider blocked from an earlier pass
    is skipped; its leagues fall through to the next provider in the chain.
    A provider switched off in the runtime settings is skipped entirely.

    ``standings=None`` defers to the runtime scope (``collect_standings``);
    an explicit True/False overrides it (manual admin trigger). The scope's
    ``collect_games``/``collect_clubs`` flags gate what gets fetched at all —
    with both off the games feed is never requested, so the backend does not
    pull data nobody asked for. With ``frontend_only`` on, the pass shrinks
    to the leagues the frontend registered via /frontend/subscriptions.
    """
    if day is None:
        day = dt.datetime.now(dt.UTC).date().isoformat()

    summary: dict = {
        "day": day,
        "leagues": [],
        "games_written": 0,
        "standings_written": 0,
        "warnings": [],
    }

    session = get_session()
    try:
        scope = get_scope(session)
        if standings is None:
            standings = scope["collect_standings"]

        # runtime provider switches sit on top of the enabled_providers config
        flags = get_provider_flags(session, _SOURCE_POOL)
        disabled = {name for name, on in flags.items() if not on}
        for name in sorted(disabled):
            summary["warnings"].append(f"{name} disabled in settings — skipped")
        sources = {name: source for name, source in
                   ((s.name, s) for s in get_sources()) if name not in disabled}

        blocked = _blocked_names(session, sources)
        for name in sorted(blocked):
            state = session.get(models.SourceState, name)
            summary["warnings"].append(
                f"{name} blocked until {state.blocked_until_ms} ms — pass skipped"
            )

        league_ids = CATALOG.ids()
        if scope["frontend_only"]:
            registered = {row.league_id for row in session.query(models.Subscription).all()}
            league_ids = [lid for lid in league_ids if lid in registered]
            if not league_ids:
                summary["warnings"].append(
                    "frontend_only mode: no subscriptions registered — nothing to collect"
                )
        games_map = assignment.assign_games(sources, league_ids, frozenset(blocked))
        standings_map = (
            assignment.assign_standings(sources, league_ids, frozenset(blocked))
            if standings else {}
        )

        assigned: set[str] = set()
        for lids in games_map.values():
            assigned.update(lids)
        for lids in standings_map.values():
            assigned.update(lids)
        summary["leagues"] = sorted(assigned)

        # one pass per provider over its assigned slice; pool order keeps the
        # run deterministic (in a healthy pass only owners run — backups get
        # empty slices and are skipped).
        for provider in _SOURCE_POOL:
            source = sources.get(provider)
            if source is None:
                continue
            games = games_map.get(provider, [])
            tables = standings_map.get(provider, [])
            if not games and not tables:
                continue
            await _collect_one(session, source, day, games, tables, summary, scope)

        # stage 20b: language/logo enrichment — runs on every pass, idempotent,
        # so clubs from earlier passes catch up too (cheap: dict lookups).
        summary["clubs_enriched"] = club_lang.enrich_clubs(session)
    finally:
        session.close()

    return summary


async def _collect_one(session: Session, source: Source, day: str,
                       games_leagues: list[str], standings_leagues: list[str],
                       summary: dict, scope: dict[str, bool]) -> None:
    """Fetch + persist one source's assigned leagues; failures stay local.

    A ``SourceBlockedError`` mid-pass marks the provider blocked (the next
    passes short-circuit it and its leagues fall through to the chain's next
    entry); its standings slice is skipped for this pass.
    """
    source_warnings: list[str] = []
    blocked = False
    if games_leagues and (scope["collect_games"] or scope["collect_clubs"]):
        try:
            result = await source.fetch(games_leagues, day)
            summary["games_written"] += persist(
                session, result,
                games=scope["collect_games"], clubs=scope["collect_clubs"],
            )
            source_warnings.extend(result.warnings)
        except SourceBlockedError as exc:
            blocked = True
            source_warnings.append(f"blocked: {exc}")
            summary["warnings"].append(f"{source.name} blocked: {exc}")
    # else: no games assigned, or scope says neither games nor clubs are
    # wanted — do not fetch the games feed at all.

    if standings_leagues and not blocked:
        for league_id in standings_leagues:
            try:
                table = await source.fetch_standings(league_id)
            except SourceBlockedError as exc:
                blocked = True
                source_warnings.append(f"blocked: {exc}")
                summary["warnings"].append(f"{source.name} blocked: {exc}")
                break
            if table is not None:
                summary["standings_written"] += persist_standings(session, table)

    _record_source_state(session, source.name, source_warnings, blocked)