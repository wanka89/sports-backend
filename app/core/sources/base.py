"""Source abstraction.

Every data provider (the sports.ru page parser now, ESPN/Championat/MatchTV/
KHL/NHL later) implements :class:`Source` and returns normalised records. The
collector turns those into DB rows, so a provider never touches SQLAlchemy and
the API never talks to a provider directly. This keeps sources swappable and
lets us mix "old" providers with new custom parsers behind one interface.
"""
from __future__ import annotations

import abc
import asyncio
import time
from dataclasses import dataclass, field


class SourceBlockedError(RuntimeError):
    """Provider answered 403/429 — back off for a long time (stage-4 rule: ≥1 h).

    Raised by sources on throttle responses; the collector records the block
    in ``SourceState`` and every later pass short-circuits until it expires.
    """

    def __init__(self, status_code: int, provider: str = ""):
        super().__init__(f"{provider or 'source'} blocked with HTTP {status_code}")
        self.status_code = status_code


class RateLimiter:
    """Serialises async calls to at most one per ``interval`` seconds.

    All calls to the same endpoint share one instance; concurrent callers
    queue on the internal lock instead of stampeding the provider.
    """

    def __init__(self, interval_s: float):
        self._interval = float(interval_s)
        self._last = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            now = time.monotonic()
            delta = now - self._last
            if delta < self._interval:
                await asyncio.sleep(self._interval - delta)
            self._last = time.monotonic()


@dataclass
class SideRecord:
    """One side of a match as the provider writes it.

    ``provider``/``provider_id`` locate the club across sources; ``name`` and
    ``logo_url`` feed the canonical club and its artwork.
    """

    provider: str
    provider_id: str | None
    name: str
    name_ru: str | None = None   # Russian translation when the source gives one (ESPN via CLUB_RU)
    short_name: str | None = None
    logo_url: str | None = None
    score: str | None = None
    winner: bool = False


@dataclass
class GameRecord:
    """A normalised match/session produced by a source for one day."""

    id: str                 # namespaced, unique: "<provider>:<sport>:<provider id>"
    league_id: str          # must exist in the LeagueCatalog
    source: str             # provider name
    start_ms: int           # UTC epoch millis
    state: str              # "pre" | "live" | "post"
    end_ms: int | None = None
    status_text: str | None = None
    title: str = ""
    home: SideRecord | None = None
    away: SideRecord | None = None
    all_day: bool = False
    time_valid: bool = True


@dataclass
class ClubRecord:
    """A club identity discovered by a source (even with no game attached)."""

    provider: str
    provider_id: str
    name: str
    name_ru: str | None = None
    short_name: str | None = None
    logo_url: str | None = None


@dataclass
class StandingRow:
    """One league-table row normalised from a source.

    ``provider``/``provider_id`` identify the club the same way as
    :class:`SideRecord`, so standings and games share one club identity.
    """

    provider: str
    league_id: str
    season: str
    provider_id: str | None
    name: str
    name_ru: str | None = None
    position: int = 0
    played: int = 0
    won: int = 0
    drawn: int = 0
    lost: int = 0
    points: int = 0
    goals_for: int | None = None
    goals_against: int | None = None
    conference: str | None = None   # hockey: conference name (Запад/Восток)
    division: str | None = None     # hockey: division name
    division_rank: int | None = None
    logo_url: str | None = None     # club artwork, when the source provides it
    # stage 24: tennis-style rankings. ``table_key`` names one of several
    # tables a league may carry (``singles``/``doubles``/``race``); empty
    # string keeps the classic one-table-per-league behaviour. A ranking row
    # has no played/won/lost — instead ``previous_position`` feeds the
    # up/down movement arrow.
    table_key: str = ""
    previous_position: int | None = None


@dataclass
class StandingTable:
    """A full league table snapshot for one season."""

    league_id: str
    season: str
    rows: list[StandingRow] = field(default_factory=list)


@dataclass
class TransferRecord:
    """One football transfer from a provider feed (stage 32).

    ``id`` is namespaced by the provider (``sportsru:222613434``) so the
    collector can upsert across passes; ``league_id`` is the catalog id and
    is set only when the row came from a league-filtered request — sports.ru
    transfer nodes carry no tournament of their own. Names are stored as the
    provider writes them; transfers are a news-style feed, no club resolution.
    """

    id: str
    source: str
    type: str                    # TRANSFER / LOAN / FREE_TRANSFER / BACK_FROM_LOAN / ...
    date_ms: int                 # move date, UTC epoch millis
    player_id: str | None = None
    player_name: str = ""
    age: int | None = None
    team_from_id: str | None = None
    team_from_name: str | None = None
    team_to_id: str | None = None
    team_to_name: str | None = None
    value_amount: int | None = None
    value_currency: str | None = None
    league_id: str | None = None


@dataclass
class SourceResult:
    """What a single provider fetch produced."""

    provider: str
    games: list[GameRecord] = field(default_factory=list)
    clubs: list[ClubRecord] = field(default_factory=list)
    transfers: list[TransferRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class Source(abc.ABC):
    """Base contract for a data provider."""

    #: unique machine name, used as the ``source``/``provider`` key
    name: str = ""

    @abc.abstractmethod
    async def fetch(self, leagues: list[str], day: str) -> SourceResult:
        """Return games (and any club identities) for ``day`` across ``leagues``.

        ``day`` is an ISO date ``YYYY-MM-DD``. Implementations must be resilient:
        a malformed or empty answer yields an empty :class:`SourceResult`, never
        an exception that aborts the whole collection pass.
        """
        raise NotImplementedError

    async def fetch_standings(self, league_id: str) -> StandingTable | None:
        """Current-season standings table for one league, or ``None``.

        Default is "not available"; sources with table data override it.
        """
        return None

    async def fetch_transfers(self, leagues: list[str]) -> SourceResult:
        """Transfers feed covering ``leagues`` (stage 32).

        Default is "not available" — football transfers currently come from
        sports.ru only; sources with a transfers feed override it.
        """
        return SourceResult(provider=self.name)

    #: leagues this provider can serve; None = "whatever the catalog has"
    def supports(self, league_id: str) -> bool:
        return True
