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

Stage 35: within one pass the providers run *concurrently* (``asyncio.gather``
over the pool), so the wall time is the slowest provider instead of the sum.
The session invariant above still holds: every sync session op runs inside one
synchronous block of a provider coroutine — no coroutine holds pending state
across an ``await`` — so the shared session serialises on the event loop and
no commit can flush another coroutine's half-built rows.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import time
from collections.abc import Mapping

from sqlalchemy.orm import Session

from app.collect import persist, persist_standings, persist_transfers
from app.config import get_settings
from app.core import club_lang, models, supplement
from app.core.leagues import CATALOG
from app.core.sources import (
    assignment,
    championat,
    espn,
    jolpica,
    matchtv,
    premierleague,
    scorehockey,
    scorelive,
    sportsru,
)
from app.core.sources.base import Source, SourceBlockedError, SourceResult
from app.db import get_session
from app.services.progress import progress
from app.services.runtime_settings import get_provider_flags, get_scope

log = logging.getLogger(__name__)

#: a day in milliseconds — the retention window's unit
_DAY_MS = 86_400_000

#: day feeds keyed by Moscow date — Russian providers stamp their date-keyed
#: feeds with local wall time (MatchTV stamps +03:00, Championat is Moscow
#: wall time, sports.ru/Scorelive likewise). Everything else (the ESPN
#: scoreboard, Premier League's London kickoffs, Jolpica) advances on UTC.
_MOSCOW = dt.timezone(dt.timedelta(hours=3))
_MSK_DAY_FEEDS = frozenset({"matchtv", "championat", "sportsru", "scorelive"})


def _feed_tz(source_name: str) -> dt.tzinfo:
    """Calendar a provider's day feed advances on (stage 27)."""
    return _MOSCOW if source_name in _MSK_DAY_FEEDS else dt.UTC


def moscow_today(now: dt.datetime | None = None) -> dt.date:
    """The product calendar day (Moscow).

    The frontend and the day feeds (MatchTV/Championat among them) are keyed
    by Moscow date, so the scheduler derives live/scheduled/history days from
    this rather than UTC — during the 00:00–02:59 MSK window a UTC ``today``
    would ask MSK feeds for yesterday's date and skip the night's games.
    """
    return (now or dt.datetime.now(dt.UTC)).astimezone(_MOSCOW).date()

#: stale-live repair (stage 26): how many past days one pass may refetch
_REPAIR_MAX_DAYS_PER_PASS = 4

#: provider name -> factory; ``enabled_providers`` config picks the active ones
_SOURCE_POOL: dict[str, type] = {
    "sportsru": sportsru.SportsRuSource,
    "championat": championat.ChampionatSource,
    "matchtv": matchtv.MatchtvSource,
    "espn": espn.EspnSource,  # incl. UFC fight cards (stage 25 merged espnmma)
    "premierleague": premierleague.PremierleagueSource,
    # ЖХЛ standings (games stay with MatchTV) and the volleyball day feed
    "scorehockey": scorehockey.ScorehockeySource,
    "scorelive": scorelive.ScoreliveSource,
    # F1 calendar + drivers' championship (stage 23)
    "jolpica": jolpica.JolpicaSource,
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


async def repair_stale_live(session: Session, today: dt.date) -> int:
    """Refetch past days for games stuck in ``live``; returns rows given a second chance.

    The live pass only fetches today and the history pass only yesterday, so
    a match still "in play" when its day slipped by never gets revisited —
    and owner feeds do keep stale rows live for hours (MatchTV holds finished
    MHL/VHL games at ``LIVE`` with ``score: null`` long after the whistle).
    This groups such rows by (source, start date in that source's feed
    timezone — Moscow for the Russian feeds, UTC for the rest, stage 27),
    refetches the owner's day feed for the most recent stale days (capped
    per source), supplements score gaps through the secondary chain like a
    normal pass and persists on top: the upsert by id flips each row to its
    real end state with the final score. Disabled/unknown/blocked sources are
    skipped; the next history pass retries them.
    """
    cutoff_ms = int(
        dt.datetime.combine(today - dt.timedelta(days=1), dt.time.min, dt.UTC).timestamp() * 1000
    )
    stale = (
        session.query(models.Game)
        .filter(models.Game.state == "live", models.Game.start_ms < cutoff_ms)
        .all()
    )
    if not stale:
        return 0

    flags = get_provider_flags(session, _SOURCE_POOL)
    groups: dict[str, dict[str, set[str]]] = {}   # source -> {day -> league ids}
    counts: dict[str, dict[str, int]] = {}        # source -> {day -> stale rows}
    for g in stale:
        if not flags.get(g.source, False):
            continue
        day_str = dt.datetime.fromtimestamp(
            g.start_ms / 1000, _feed_tz(g.source)).date().isoformat()
        groups.setdefault(g.source, {}).setdefault(day_str, set()).add(g.league_id)
        counts.setdefault(g.source, {}).setdefault(day_str, 0)
        counts[g.source][day_str] += 1

    repaired = 0
    for src_name in sorted(groups):
        state = session.get(models.SourceState, src_name)
        if state is not None and state.blocked_until_ms > _now_ms():
            continue  # blocked — a later pass retries
        factory = _SOURCE_POOL.get(src_name)
        if factory is None:
            continue
        source = factory()
        # newest stale day first, bounded so one pass cannot explode into
        # dozens of requests; remaining days wait for the next history pass
        days = sorted(groups[src_name], reverse=True)[:_REPAIR_MAX_DAYS_PER_PASS]
        for day_str in days:
            try:
                result = await source.fetch(sorted(groups[src_name][day_str]), day_str)
            except SourceBlockedError as exc:
                _record_source_state(session, src_name, [f"blocked: {exc}"], True)
                log.warning("repair: %s blocked during stale-live repair: %s", src_name, exc)
                break
            except Exception as exc:  # noqa: BLE001 - one broken day must not stop the repair
                log.warning("repair: %s fetch failed for %s: %s", src_name, day_str, exc)
                continue
            # stage 26 follow-up: this repair is the last chance for the day —
            # the live/history passes no longer cover it — so a lagging owner
            # feed (live+null) gets the same supplementation a normal pass
            # enjoys before the rows are persisted on top.
            if any(supplement.needs_scores(g) for g in result.games):
                supp_sources, supp_blocked = _supp_context(session)
                try:
                    await _supplement_gaps(session, source, result, day_str,
                                           supp_sources, supp_blocked, {"warnings": []})
                except Exception as exc:  # noqa: BLE001 - supplement must never sink the repair
                    log.warning("repair: %s supplementation failed for %s: %s",
                                src_name, day_str, exc)
            persist(session, result, games=True, clubs=False)
            repaired += counts[src_name][day_str]
            log.info("repair: %s day=%s refetched for %d stale live row(s)",
                     src_name, day_str, counts[src_name][day_str])
    return repaired


def _supp_context(session: Session) -> tuple[Mapping[str, Source], frozenset[str]]:
    """Enabled + unblocked source map for supplement lookups (stage 26).

    Mirrors ``collect()``'s view of the world (runtime-disabled providers and
    currently blocked ones excluded) so the repair pass supplements through
    exactly the same chain as a normal collection pass.
    """
    flags = get_provider_flags(session, _SOURCE_POOL)
    disabled = {name for name, on in flags.items() if not on}
    sources = {name: s for name, s in ((s.name, s) for s in get_sources())
               if name not in disabled}
    return sources, frozenset(_blocked_names(session, sources))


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


async def collect(day: str | None = None, standings: bool | None = None,
                  label: str = "manual") -> dict:
    """One collection pass over the active sources; returns a summary dict.

    Each league is fetched from exactly one provider for games and one for
    standings (stage-9 assignment). A provider blocked from an earlier pass
    is skipped; its leagues fall through to the next provider in the chain.
    A provider switched off in the runtime settings is skipped entirely.
    Within one pass the providers run concurrently (stage 35); a provider
    failing mid-pass only costs its own slice (a warning, not a dead pass).

    ``standings=None`` defers to the runtime scope (``collect_standings``);
    an explicit True/False overrides it (manual admin trigger). The scope's
    ``collect_games``/``collect_clubs`` flags gate what gets fetched at all —
    with both off the games feed is never requested, so the backend does not
    pull data nobody asked for. ``collect_transfers`` gates the separate
    football transfers feed (stage 32). With ``frontend_only`` on, the pass
    shrinks to the leagues the frontend registered via /frontend/subscriptions.

    ``label`` names the pass for the progress hub (stage 33): "manual" for
    the admin trigger, the scheduler pass name ("live"/"scheduled"/
    "history") for background runs.
    """
    if day is None:
        day = moscow_today().isoformat()

    summary: dict = {
        "day": day,
        "leagues": [],
        "games_written": 0,
        "games_supplemented": 0,
        "standings_written": 0,
        "transfers_written": 0,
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

        # stage 33: announce the pass on the progress hub once the plan is
        # known — total counts the sources that will actually run, plus the
        # transfers step when sportsru serves it this pass.
        planned = sum(
            1 for provider in _SOURCE_POOL
            if provider in sources
            and (games_map.get(provider) or standings_map.get(provider))
        )
        transfers_planned = bool(
            scope["collect_transfers"]
            and "sportsru" in sources
            and "sportsru" not in blocked
            and getattr(sources["sportsru"], "fetch_transfers", None)
        )
        if transfers_planned:
            planned += 1
        pass_id = progress.begin(label, day, standings, planned)

        try:
            # stage 35: providers run concurrently — the wall time of a pass
            # is the slowest provider instead of the sum of all. Each
            # coroutine owns a local delta (own warnings list + counters);
            # the deltas merge into the shared summary in _SOURCE_POOL order
            # after gather, so the result never depends on interleaving. A
            # provider raising an unexpected exception degrades to a warning —
            # one broken source must not sink the whole pass (deliberate
            # change vs. the old sequential loop). The shared DB session
            # stays safe: persist/persist_standings never await mid-way, so
            # no coroutine can observe another's half-built rows (module
            # docstring).
            async def _provider_pass(provider: str, source: Source,
                                     games: list[str], tables: list[str]) -> dict:
                delta: dict = {"warnings": [], "games_written": 0,
                               "games_supplemented": 0, "standings_written": 0}
                progress.step(pass_id, provider)
                t0 = time.monotonic()
                try:
                    await _collect_one(session, source, day, games, tables, delta, scope,
                                       sources=sources, blocked=frozenset(blocked))
                except SourceBlockedError as exc:
                    delta["warnings"].append(f"{source.name} blocked: {exc}")
                except Exception as exc:  # noqa: BLE001 - isolate one bad provider
                    log.warning("collect: %s failed: %s", source.name, exc)
                    delta["warnings"].append(f"{source.name} failed: {exc}")
                for warn in delta["warnings"]:
                    progress.note(pass_id, warn)
                progress.source_done(
                    pass_id, provider, int((time.monotonic() - t0) * 1000),
                    warnings=len(delta["warnings"]),
                )
                return delta

            coros = []
            for provider in _SOURCE_POOL:
                source = sources.get(provider)
                if source is None:
                    continue
                games = games_map.get(provider, [])
                tables = standings_map.get(provider, [])
                if not games and not tables:
                    continue
                coros.append(_provider_pass(provider, source, games, tables))
            deltas = await asyncio.gather(*coros)

            # deterministic merge: pool order, not completion order
            for delta in deltas:
                summary["games_written"] += delta["games_written"]
                summary["games_supplemented"] += delta["games_supplemented"]
                summary["standings_written"] += delta["standings_written"]
                summary["warnings"].extend(delta["warnings"])

            # stage 32: transfers — a news-style feed, not part of the per-league
            # game assignment, so it runs as its own step after the provider loop.
            # Gated by its own scope flag; only sports.ru has a transfers feed.
            if scope["collect_transfers"]:
                if transfers_planned:
                    progress.step(pass_id, "transfers")
                    warn_before = len(summary["warnings"])
                    t0 = time.monotonic()
                await _collect_transfers(session, sources, blocked, league_ids, summary)
                if transfers_planned:
                    _note_new(summary, warn_before, pass_id)
                    progress.source_done(
                        pass_id, "transfers", int((time.monotonic() - t0) * 1000),
                        warnings=len(summary["warnings"]) - warn_before,
                    )

            # stage 20b: language/logo enrichment — runs on every pass, idempotent,
            # so clubs from earlier passes catch up too (cheap: dict lookups).
            summary["clubs_enriched"] = club_lang.enrich_clubs(session)
        except BaseException as exc:
            progress.finish(pass_id, error=str(exc) or type(exc).__name__)
            raise
        progress.finish(pass_id, summary=summary)
    finally:
        session.close()

    return summary


def _note_new(summary: dict, start: int, pass_id: str) -> None:
    """Forward warnings raised since index ``start`` to the progress hub
    (stage 33) so the console shows problems while the pass runs."""
    for warn in summary["warnings"][start:]:
        progress.note(pass_id, warn)


def _transfers_leagues(league_ids: list[str]) -> list[str]:
    """Catalog leagues sports.ru can filter transfers by, RPL first (stage 32).

    The global transfers stream needs no league; these are the per-league
    filters. ``soccer/rus.1`` (the Russian Premier League) is queried first —
    it is the home market and the densest transfer feed.
    """
    covered = [lid for lid in league_ids if lid in sportsru.LEAGUE_TO_SLUG]
    covered.sort(key=lambda lid: (lid != "soccer/rus.1", lid))
    return covered


async def _collect_transfers(session: Session, sources: Mapping[str, Source],
                             blocked: frozenset[str], league_ids: list[str],
                             summary: dict) -> None:
    """Fetch + persist the football transfers feed (stage 32).

    Transfers are a news-style stream rather than a per-league game
    assignment, so this is its own step after the provider loop. Only
    sports.ru serves them; when it is disabled, blocked this pass, or has no
    ``fetch_transfers`` (test doubles), the step is a no-op. A mid-call block
    is recorded like any other provider block so later passes short-circuit.
    """
    source = sources.get("sportsru")
    if source is None or "sportsru" in blocked:
        return  # disabled / not enabled / already blocked this pass
    fetch_transfers = getattr(source, "fetch_transfers", None)
    if fetch_transfers is None:
        return  # a source without a transfers feed (test doubles, legacy fakes)
    leagues = _transfers_leagues(league_ids)
    try:
        result = await fetch_transfers(leagues)
    except SourceBlockedError as exc:
        _record_source_state(session, "sportsru", [f"blocked: {exc}"], True)
        summary["warnings"].append(f"sportsru blocked (transfers): {exc}")
        return
    except Exception as exc:  # noqa: BLE001 - a broken feed must not sink the pass
        summary["warnings"].append(f"sportsru transfers failed: {exc}")
        return
    summary["warnings"].extend(result.warnings)
    summary["transfers_written"] += persist_transfers(session, result.transfers)


async def _collect_one(session: Session, source: Source, day: str,
                       games_leagues: list[str], standings_leagues: list[str],
                       summary: dict, scope: dict[str, bool],
                       sources: Mapping[str, Source] | None = None,
                       blocked: frozenset[str] = frozenset()) -> None:
    """Fetch + persist one source's assigned leagues; failures stay local.

    A ``SourceBlockedError`` mid-pass marks the provider blocked (the next
    passes short-circuit it and its leagues fall through to the chain's next
    entry); its standings slice is skipped for this pass.

    Stage 26: when the owner feed comes back with started games that carry no
    score (MatchTV keeps MHL/VHL at ``LIVE`` with ``score: null`` for hours),
    the first reachable secondary provider of each league's chain is asked
    for the same day and its scores are merged into the records *before*
    persisting, so the row keeps the owner's identity and simply gains the
    score. ``sources``/``blocked`` carry the pass context for that lookup.
    """
    source_warnings: list[str] = []
    blocked_flag = False
    if games_leagues and (scope["collect_games"] or scope["collect_clubs"]):
        try:
            result = await source.fetch(games_leagues, day)
            if sources is not None:
                summary["games_supplemented"] += await _supplement_gaps(
                    session, source, result, day, sources, blocked, summary)
            summary["games_written"] += persist(
                session, result,
                games=scope["collect_games"], clubs=scope["collect_clubs"],
            )
            source_warnings.extend(result.warnings)
        except SourceBlockedError as exc:
            blocked_flag = True
            source_warnings.append(f"blocked: {exc}")
            summary["warnings"].append(f"{source.name} blocked: {exc}")
    # else: no games assigned, or scope says neither games nor clubs are
    # wanted — do not fetch the games feed at all.

    if standings_leagues and not blocked_flag:
        for league_id in standings_leagues:
            try:
                table = await source.fetch_standings(league_id)
            except SourceBlockedError as exc:
                blocked_flag = True
                source_warnings.append(f"blocked: {exc}")
                summary["warnings"].append(f"{source.name} blocked: {exc}")
                break
            if table is not None:
                summary["standings_written"] += persist_standings(session, table)

    _record_source_state(session, source.name, source_warnings, blocked_flag)


def _supp_plan(sources: Mapping[str, Source], blocked: frozenset[str],
               gapped_leagues: list[str], owner_name: str) -> dict[str, list[str]]:
    """Secondary provider -> leagues it should cover, via the assignment chain.

    For every gapped league the chain's entries after the owner are scanned
    for the first provider that is present in this pass, not blocked and
    ``supports()`` the league; that provider gets one batched fetch call for
    all leagues assigned to it.
    """
    plan: dict[str, list[str]] = {}
    for lid in gapped_leagues:
        league = CATALOG.by_id(lid)
        if league is not None and league.event:
            continue  # event leagues have no team sides to supplement
        for name in assignment.chain_for(lid)[1:]:
            supp = sources.get(name)
            if supp is None or name == owner_name or name in blocked:
                continue
            if supp.supports(lid):
                plan.setdefault(name, []).append(lid)
                break
    return plan


async def _supplement_gaps(session: Session, source: Source, result: SourceResult,
                           day: str, sources: Mapping[str, Source],
                           blocked: frozenset[str], summary: dict) -> int:
    """Fill score gaps in the owner's feed; returns the number of games touched.

    A secondary provider's games are merged in memory only — never persisted:
    their ids live in the secondary's namespace, and persisting them would
    duplicate every card under a second source. Failures of the supplement
    fetch are warnings, not errors: the owner's pass must succeed regardless.
    """
    gapped = sorted({g.league_id for g in result.games if supplement.needs_scores(g)})
    if not gapped:
        return 0
    plan = _supp_plan(sources, blocked, gapped, source.name)
    touched = 0
    for name in sorted(plan):
        lids = sorted(plan[name])
        try:
            supp_result = await sources[name].fetch(lids, day)
        except SourceBlockedError as exc:
            _record_source_state(session, name, [f"blocked: {exc}"], True)
            summary["warnings"].append(f"{name} blocked during supplementation: {exc}")
            continue  # the chain has more links — try the next one
        except Exception as exc:  # noqa: BLE001 - a broken supplement must not sink the owner's pass
            summary["warnings"].append(f"{name} supplement fetch failed ({', '.join(lids)}): {exc}")
            continue
        before = touched
        try:
            touched += supplement.merge(result.games, supp_result.games)
        except Exception as exc:  # noqa: BLE001 - a broken merge must not sink the owner's pass
            summary["warnings"].append(f"{name} supplement merge failed: {exc}")
            continue
        log.debug("%s supplemented %d score gap(s) into %s", name, touched - before, source.name)
    return touched