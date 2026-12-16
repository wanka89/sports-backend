"""League catalog.

Port of the Android app's ``Leagues`` registry: each competition has a stable
``sport/slug`` id, display name, sport/group, the countries it is on by default
in (``countries``; ``None`` = everywhere, empty = nowhere until picked), and
flags the collectors and API rely on (home-first ordering, event-style leagues
with no teams). Static reference data shared by every source.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class League:
    id: str
    name: str
    sport: str
    group: str = ""
    countries: frozenset[str] | None = None  # None = global/on-everywhere; empty = off until picked
    home_first: bool = True
    event: bool = False             # no teams: F1, UFC, tennis, golf
    source_hint: str | None = None  # e.g. "sportsru", "espn", "matchtv"

    @property
    def on_by_default(self) -> bool:
        return self.countries is None or len(self.countries) > 0


# Id constants reused across sources.
CRICKET_INTL = "cricket/intl"
KHL = "hockey/khl"
RPL = "soccer/rus.1"
VHL = "hockey/matchtv.vhl"
MHL = "hockey/matchtv.mhl"
WHL = "hockey/matchtv.whl"
VTB = "basketball/matchtv.vtb"
EKSTRAKLASA = "soccer/matchtv.pol.1"


def _football(id_: str, name: str, countries: frozenset[str] | None, hint: str | None = None) -> League:
    return League(id_, name, "soccer", "Football", countries, home_first=True, source_hint=hint)


def _hockey(id_: str, name: str, countries: frozenset[str] | None, hint: str | None = None) -> League:
    return League(id_, name, "hockey", "Hockey", countries, home_first=True, source_hint=hint)


def _basketball(id_: str, name: str, countries: frozenset[str] | None, hint: str | None = None) -> League:
    return League(id_, name, "basketball", "Basketball", countries, home_first=True, source_hint=hint)


def _cricket(id_: str, name: str, countries: frozenset[str] | None) -> League:
    return League(id_, name, "cricket", "Cricket", countries, home_first=True)


BUILTIN: list[League] = [
    # -- Football: international top flights --
    _football("soccer/eng.1", "Premier League", None, "espn"),
    _football("soccer/uefa.champions", "Champions League", None, "espn"),
    _football("soccer/uefa.europa", "Europa League", frozenset({"GB", "IE", "ES", "IT", "DE", "FR", "PT", "NL"}), "espn"),
    _football("soccer/eng.2", "Championship", frozenset({"GB", "IE"}), "espn"),
    _football("soccer/eng.fa", "FA Cup", frozenset({"GB", "IE"}), "espn"),
    _football("soccer/sco.1", "Scottish Premiership", frozenset({"GB"}), "espn"),
    _football("soccer/esp.1", "LaLiga", frozenset({"ES", "MX", "AR", "CO"}), "espn"),
    _football("soccer/ita.1", "Serie A", frozenset({"IT"}), "espn"),
    _football("soccer/ger.1", "Bundesliga", frozenset({"DE", "AT", "CH"}), "espn"),
    _football("soccer/fra.1", "Ligue 1", frozenset({"FR", "BE", "CH"}), "espn"),
    _football("soccer/por.1", "Liga Portugal", frozenset({"PT"}), "espn"),
    _football("soccer/ned.1", "Eredivisie", frozenset({"NL", "BE"}), "espn"),
    _football("soccer/tur.1", "Süper Lig", frozenset({"TR"}), "espn"),
    _football("soccer/usa.1", "MLS", frozenset({"US", "CA"}), "espn"),
    # -- Football: Russia / CIS (sports.ru focus) --
    _football(RPL, "Russian Premier League", frozenset(), "sportsru"),
    _football(EKSTRAKLASA, "Ekstraklasa", frozenset(), "matchtv"),
    # -- Hockey --
    _hockey("hockey/nhl", "NHL", frozenset({"US", "CA"}), "nhl"),
    _hockey(KHL, "KHL", frozenset(), "sportsru"),
    _hockey(VHL, "VHL", frozenset(), "matchtv"),
    _hockey(MHL, "MHL", frozenset(), "matchtv"),
    _hockey(WHL, "Women's Hockey League", frozenset(), "matchtv"),
    # -- Basketball --
    _basketball("basketball/nba", "NBA", frozenset({"US", "CA", "PH"}), "espn"),
    _basketball(VTB, "VTB United League", frozenset(), "matchtv"),
    # -- American sports --
    League("football/nfl", "NFL", "football", "US sports", frozenset({"US", "CA"})),
    _basketball("baseball/mlb", "MLB", frozenset({"US", "CA", "DO"}), "espn"),
    # -- Motorsport / fighting / tennis (event leagues, no teams) --
    League("racing/f1", "Formula 1", "racing", "Motorsport", None, home_first=False, event=True),
    League("mma/ufc", "UFC", "mma", "Fighting", None, home_first=False, event=True),
    League("tennis/atp", "ATP", "tennis", "Tennis", None, home_first=False, event=True),
    League("tennis/wta", "WTA", "tennis", "Tennis", None, home_first=False, event=True),
]


class LeagueCatalog:
    def __init__(self, leagues: list[League] | None = None):
        self._all = list(leagues or BUILTIN)
        self._by_id = {lg.id: lg for lg in self._all}

    @property
    def all(self) -> list[League]:
        return list(self._all)

    def by_id(self, id_: str) -> League | None:
        return self._by_id.get(id_)

    def ids(self) -> list[str]:
        return [lg.id for lg in self._all]

    def is_matchtv_only(self, id_: str) -> bool:
        return id_.split("/", 1)[1].startswith("matchtv.") if "/" in id_ else False


CATALOG = LeagueCatalog()
