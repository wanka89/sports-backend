"""Collector: turn a SourceResult into persisted rows.

Idempotent: re-running with the same data does not duplicate. Clubs carry a
canonical ``sport/slug`` id (stage 20a) and resolve through a three-level
chain: exact provider identity, the cross-language ``ClubAlias`` table, then
the normalised name within the sport. The same club arriving from two
providers (championat, sports.ru fallback, ESPN) collapses to one record with
artwork instead of forking a duplicate — and a Russian «ЦСКА» can now land on
the club ESPN created as "HC CSKA Moscow" through a registered alias.
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy.orm import Session

from app.core import models
from app.core.names import has_cyrillic as _has_cyrillic
from app.core.names import normalize_name as _normalize_name
from app.core.names import slugify as _slugify
from app.core.names import transliterate as _transliterate
from app.core.sources.base import SideRecord, SourceResult, StandingTable, TransferRecord


def _now_ms() -> int:
    return int(dt.datetime.now(dt.UTC).timestamp() * 1000)


def _canon_key(value: str) -> str:
    return value.strip().casefold().replace("ё", "е")


#: Canonical RU conference labels (keyed by :func:`_canon_key`) so spelling
#: variants across sources converge on one stored form: sports.ru's short
#: «Запад»/«Восток», championat's capitalised «Западная Конференция».
#: English ESPN values ("Eastern Conference") are absent on purpose — they
#: pass through untouched and the API translates them per language.
_CONFERENCE_CANON: dict[str, str] = {
    _canon_key(label): label
    for label in (
        "Западная конференция",
        "Восточная конференция",
    )
}
_CONFERENCE_CANON.update({"запад": "Западная конференция", "восток": "Восточная конференция"})

#: Canonical RU division labels (the forms the UI/localiser expects), incl.
#: the МХЛ tier names; English values pass through like conferences.
_DIVISION_CANON: dict[str, str] = {
    _canon_key(label): label
    for label in (
        "Атлантический дивизион",
        "Центральный дивизион",
        "Юго-Восточный дивизион",
        "Северо-Западный дивизион",
        "Тихоокеанский дивизион",
        "Юго-Западный дивизион",
        "Столичный дивизион",
        "Дивизион Боброва",
        "Дивизион Тарасова",
        "Дивизион Харламова",
        "Дивизион Чернышёва",
        "Золотой",
        "Серебряный",
        "Бронзовый",
    )
}


def _canon_label(value: str | None, canon: dict[str, str]) -> str | None:
    """Canonicalise a stored conference/division label; unknown values pass through."""
    if not value:
        return value
    return canon.get(_canon_key(value), value)


def _sport_of(league_id: str | None) -> str:
    """Sport segment of a catalog league id ('' when unknown)."""
    return league_id.split("/", 1)[0] if league_id and "/" in league_id else ""


class _ClubCache:
    """Per-persist-call caches for :func:`_resolve_club`.

    ``by_identity``: (provider, provider_id) -> club_id.
    ``by_name``: (sport, normalised name) -> club_id.
    ``by_alias``: (sport, normalised alias) -> club_id.
    ``by_key``: canonical club ids minted in this call (uncommitted, so DB
    queries cannot see them — collision checks consult this set too).
    ``owned_aliases``: (sport, alias) pairs registered in this call.

    The session runs with ``autoflush=False``, so clubs created moments ago
    are invisible to queries; the caches keep repeat lookups (the same club in
    two games of a day, standings after games) correct without flushing.
    """

    def __init__(self) -> None:
        self.by_identity: dict[tuple[str, str], str] = {}
        self.by_name: dict[tuple[str, str], str] = {}
        self.by_alias: dict[tuple[str, str], str] = {}
        self.by_key: set[str] = set()
        self.owned_aliases: set[tuple[str, str]] = set()


def _find_by_name(session: Session, sport: str, norm: str) -> str | None:
    """An existing club in ``sport`` whose normalised name equals ``norm``."""
    for club in session.query(models.Club).filter(models.Club.sport == sport).all():
        if _normalize_name(club.name) == norm:
            return club.id
    return None


def _find_by_alias(session: Session, sport: str, norm: str) -> str | None:
    """A club in ``sport`` registered under the normalised alias ``norm``."""
    row = (
        session.query(models.ClubAlias)
        .filter_by(sport=sport, alias=norm)
        .one_or_none()
    )
    return row.club_id if row else None


def _club_key(session: Session, cache: _ClubCache, sport: str, name: str) -> str:
    """Mint a unique canonical id ``sport/slug``; collisions get ``-2``, ``-3``.

    Committed clubs come from the DB, clubs minted in this call from
    ``cache.by_key`` (uncommitted rows are invisible to queries).
    """
    base = f"{sport}/{_slugify(name)}"
    candidate = base
    n = 2
    while candidate in cache.by_key or session.query(models.Club.id).filter_by(id=candidate).first():
        candidate = f"{base}-{n}"
        n += 1
    cache.by_key.add(candidate)
    return candidate


def _register_aliases(session: Session, cache: _ClubCache, sport: str,
                      club_id: str, side: SideRecord) -> None:
    """Teach the alias table every name variant this side knows.

    Variants: the source name, its Russian translation, and the Latin
    transliteration of a Cyrillic name — the cheap cross-language bridge
    («ЦСКА» -> ``cska`` meets ESPN's "CSKA ..."). Unique (sport, alias): the
    first club to claim an alias keeps it; later collisions are skipped.
    """
    variants: list[tuple[str, str | None]] = []  # (normalised alias, lang)
    name_norm = _normalize_name(side.name)
    variants.append((name_norm, "ru" if _has_cyrillic(side.name) else "en"))
    if side.name_ru:
        ru_norm = _normalize_name(side.name_ru)
        if ru_norm != name_norm:
            variants.append((ru_norm, "ru"))
    if _has_cyrillic(side.name):
        translit_norm = _normalize_name(_transliterate(side.name))
        if translit_norm and translit_norm != name_norm:
            variants.append((translit_norm, "en"))

    for alias, lang in variants:
        key = (sport, alias)
        if alias and key not in cache.owned_aliases:
            cache.owned_aliases.add(key)
            if _find_by_alias(session, sport, alias) is None:
                session.add(models.ClubAlias(
                    sport=sport, alias=alias, club_id=club_id,
                    lang=lang, source=side.provider,
                ))
                cache.by_alias[key] = club_id  # unique (sport, alias): uncommitted, cache must answer repeat lookups


def _resolve_club(session: Session, side: SideRecord,
                  cache: _ClubCache | None = None,
                  league_id: str | None = None) -> str:
    """Find or create the canonical club for one side; return its id.

    Lookup chain, first hit wins (stage 20a):

    1. sport-scoped provider identity ``(provider, sport:provider_id)``;
    2. a registered :class:`ClubAlias` in the same sport — the source name or
       its Russian translation, so cross-language feeds merge;
    3. an existing club in the sport whose normalised name matches.

    New clubs get a canonical ``sport/slug`` id; their name variants are
    registered as aliases so the next provider can attach. Without a
    ``league_id`` (standalone club records) there is no sport scope and the
    legacy ``provider:provider_id`` key is used instead — no merge happens.
    """
    raw_id = side.provider_id or side.name.strip().lower()
    sport = _sport_of(league_id)
    # Provider team ids (notably ESPN's numeric ids) are unique only within
    # a sport. Qualify new identities without changing the existing DB schema.
    provider_id = f"{sport}:{raw_id}" if sport else raw_id
    identity_key = (side.provider, provider_id)
    if not sport and cache is not None:
        matches = {club_id for (provider, key), club_id in cache.by_identity.items()
                   if provider == side.provider and key.partition(":")[2] == raw_id}
        if len(matches) == 1:
            return matches.pop()  # artwork row for a club seen in this batch
    if cache is not None and identity_key in cache.by_identity:
        return cache.by_identity[identity_key]

    identity = (
        session.query(models.ClubIdentity)
        .filter_by(provider=side.provider, provider_id=provider_id)
        .one_or_none()
    )
    if identity is None and sport:
        # Lazily adopt a legacy unqualified row only when it belongs to this
        # sport. A colliding id in another sport must resolve by its own name.
        legacy = (session.query(models.ClubIdentity)
                  .filter_by(provider=side.provider, provider_id=raw_id).one_or_none())
        if legacy is not None:
            owner = session.get(models.Club, legacy.club_id)
            if owner is not None and owner.sport == sport:
                legacy.provider_id = provider_id
                identity = legacy
    elif identity is None and not sport:
        # Standalone artwork has no league id. Reuse an unambiguous scoped
        # identity, but never choose arbitrarily between different sports.
        candidates = [
            row for row in session.query(models.ClubIdentity).filter_by(provider=side.provider)
            if row.provider_id.partition(":")[2] == raw_id
        ]
        if len(candidates) > 1:
            candidates = [row for row in candidates
                          if _normalize_name(row.provider_name or "") == _normalize_name(side.name)]
        if len(candidates) == 1:
            identity = candidates[0]
    if identity is not None:
        identity.provider_name = side.name or identity.provider_name
        identity.logo_url = side.logo_url or identity.logo_url
        club = session.get(models.Club, identity.club_id)
        if club is not None and side.name_ru and club.name_ru != side.name_ru:
            club.name_ru = side.name_ru  # keep the Russian translation fresh
        if cache is not None:
            cache.by_identity[identity_key] = identity.club_id
        return identity.club_id

    norm = _normalize_name(side.name) if sport and side.name else ""
    merge_key = (sport, norm) if sport and norm else None

    club_id: str | None = None
    if merge_key is not None:
        # alias layer first: source name, then its Russian translation
        for candidate in (norm, _normalize_name(side.name_ru) if side.name_ru else ""):
            if not candidate:
                continue
            if cache is not None and (sport, candidate) in cache.by_alias:
                club_id = cache.by_alias[(sport, candidate)]
                break
            found = _find_by_alias(session, sport, candidate)
            if found:
                club_id = found
                break

    if club_id is None and merge_key is not None:
        if cache is not None and merge_key in cache.by_name:
            club_id = cache.by_name[merge_key]
        else:
            club_id = _find_by_name(session, sport, norm)

    if club_id is None:
        if sport:
            club_id = _club_key(session, cache, sport, side.name)
        else:
            club_id = f"{side.provider}:{provider_id}"  # standalone record, no sport scope
        club = session.get(models.Club, club_id)
        if club is None:
            club = models.Club(
                id=club_id,
                name=side.name,
                name_ru=side.name_ru,
                short_name=side.short_name,
                sport=sport,
                logo_url=side.logo_url,
                updated_ms=_now_ms(),
            )
            session.add(club)
            if sport:
                _register_aliases(session, cache, sport, club_id, side)
        elif club.name_ru is None and side.name_ru:
            club.name_ru = side.name_ru

    # attach this provider identity
    session.add(
        models.ClubIdentity(
            club_id=club_id,
            provider=side.provider,
            provider_id=provider_id,
            provider_name=side.name,
            logo_url=side.logo_url,
        )
    )
    if cache is not None:
        cache.by_identity[identity_key] = club_id
        if merge_key is not None:
            cache.by_name[merge_key] = club_id
    return club_id


def _winner_home_away(home: SideRecord, away: SideRecord) -> str | None:
    if home.winner and not away.winner:
        return "home"
    if away.winner and not home.winner:
        return "away"
    return None


def persist(session: Session, result: SourceResult, *, games: bool = True, clubs: bool = True) -> int:
    """Upsert games and standalone club identities from ``result``.

    The ``games``/``clubs`` flags let the collector honour the runtime scope:
    a pass can write just one half (or neither) without re-fetching the
    source. Returns the number of games written.
    """
    written = 0
    cache = _ClubCache()
    if games:
        for g in result.games:
            home_id = _resolve_club(session, g.home, cache=cache, league_id=g.league_id) if g.home else None
            away_id = _resolve_club(session, g.away, cache=cache, league_id=g.league_id) if g.away else None

            existing = session.get(models.Game, g.id)
            game = existing or models.Game(id=g.id, league_id=g.league_id, source=g.source)
            game.start_ms = g.start_ms
            game.end_ms = g.end_ms
            game.state = g.state
            game.status_text = g.status_text
            game.title = g.title or (
                f"{g.home.name} - {g.away.name}" if g.home and g.away else ""
            )
            game.all_day = g.all_day
            game.time_valid = g.time_valid
            game.home_club_id = home_id
            game.away_club_id = away_id
            home_score = g.home.score if g.home else None
            away_score = g.away.score if g.away else None
            if existing is not None and g.state != "pre":
                # stage 26: a lagging owner feed must not regress a known
                # score back to null (MatchTV holds started games at
                # live+null for hours while the score is known elsewhere);
                # a fresh ``pre`` row may still clear scores legitimately
                # (postponement / reschedule).
                home_score = home_score if home_score is not None else existing.home_score
                away_score = away_score if away_score is not None else existing.away_score
            game.home_score = home_score
            game.away_score = away_score
            if g.home and g.away:
                game.winner = _winner_home_away(g.home, g.away)
            game.updated_ms = _now_ms()
            session.add(game)
            written += 1

    # Persist standalone club identities too (artwork catalogue).
    if clubs:
        for c in result.clubs:
            _resolve_club(
                session,
                cache=cache,
                side=SideRecord(
                    provider=c.provider,
                    provider_id=c.provider_id,
                    name=c.name,
                    name_ru=c.name_ru,
                    short_name=c.short_name,
                    logo_url=c.logo_url,
                ),
            )

    session.commit()
    return written


def persist_transfers(session: Session, records: list[TransferRecord]) -> int:
    """Upsert transfer rows by their namespaced id (stage 32).

    No club resolution: transfer feeds mention far more clubs (lower leagues,
    foreign teams) than the catalogue cares to canonicalise, so team names
    are stored exactly as the provider writes them. Re-fetching the same feed
    updates the rows in place; returns the number of records written.

    The same transfer can arrive twice in one batch — the global stream
    carries no league while the per-league filter carries its link — and
    ``session.get`` does not see rows pending in the unit of work, so the
    batch is deduped by id up front (last copy wins: the league-filtered
    one keeps the league link). A league-less re-fetch never regresses an
    existing non-null league link back to null.
    """
    unique: dict[str, TransferRecord] = {}
    for rec in records:
        unique[rec.id] = rec
    written = 0
    for rec in unique.values():
        existing = session.get(models.Transfer, rec.id)
        row = existing or models.Transfer(id=rec.id, source=rec.source)
        row.type = rec.type
        row.date_ms = rec.date_ms
        row.player_id = rec.player_id
        row.player_name = rec.player_name
        row.age = rec.age
        row.team_from_id = rec.team_from_id
        row.team_from_name = rec.team_from_name
        row.team_to_id = rec.team_to_id
        row.team_to_name = rec.team_to_name
        row.value_amount = rec.value_amount
        row.value_currency = rec.value_currency
        if rec.league_id is not None:
            row.league_id = rec.league_id
        elif existing is not None:
            # ``row is existing`` here: keep the stored link, never regress
            # a known league to null via a league-less copy
            row.league_id = existing.league_id
        row.collected_at_ms = _now_ms()
        session.add(row)
        written += 1
    session.commit()
    return written


def persist_standings(session: Session, table: StandingTable) -> int:
    """Replace the stored tables for one (league, season) with ``table``.

    Delete-and-insert keeps the write idempotent and drops clubs that left
    the table (transfers, relegations) without extra bookkeeping. The delete
    is scoped to the ``table_key`` values the snapshot carries (stage 24): a
    tennis ``singles`` update leaves a later ``doubles`` table untouched, and
    classic leagues (``table_key=""``) behave exactly as before. Club
    identities resolve through the same ``_resolve_club`` as games, so a club
    appearing in both games and standings is one record with artwork.
    Conference/division labels are canonicalised (case/ё variants and the
    short «Запад»/«Восток» forms converge; English ESPN labels pass through).
    """
    keys = {row.table_key for row in table.rows}
    delete_q = session.query(models.Standing).filter_by(league_id=table.league_id, season=table.season)
    if keys:
        delete_q = delete_q.filter(models.Standing.table_key.in_(keys))
    delete_q.delete()
    written = 0
    cache = _ClubCache()
    for row in table.rows:
        club_id = _resolve_club(
            session,
            cache=cache,
            league_id=table.league_id,
            side=SideRecord(
                provider=row.provider,
                provider_id=row.provider_id,
                name=row.name,
                name_ru=row.name_ru,
                logo_url=row.logo_url,
            ),
        )
        session.add(
            models.Standing(
                league_id=table.league_id,
                season=table.season,
                club_id=club_id,
                table_key=row.table_key,
                position=row.position,
                played=row.played,
                won=row.won,
                drawn=row.drawn,
                lost=row.lost,
                points=row.points,
                goals_for=row.goals_for,
                goals_against=row.goals_against,
                conference=_canon_label(row.conference, _CONFERENCE_CANON),
                division=_canon_label(row.division, _DIVISION_CANON),
                division_rank=row.division_rank,
                previous_position=row.previous_position,
                updated_ms=_now_ms(),
            )
        )
        written += 1
    session.commit()
    return written
