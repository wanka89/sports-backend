"""League catalog.

Port of the Android app's ``Leagues`` registry: each competition has a stable
``sport/slug`` id, display names (Russian canonical + English), sport/group,
the countries it is on by default in (``countries``; ``None`` = everywhere,
empty = nowhere until picked), and flags the collectors and API rely on
(home-first ordering, event-style leagues with no teams). Static reference
data shared by every source.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class League:
    id: str
    name: str                      # Russian (canonical in DB)
    name_en: str                  # English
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
VOLLEY_RUS = "volleyball/rus.1"


def _football(id_: str, name: str, name_en: str, countries: frozenset[str] | None, hint: str | None = None) -> League:
    return League(id_, name, name_en, "soccer", "Football", countries, home_first=True, source_hint=hint)


def _hockey(id_: str, name: str, name_en: str, countries: frozenset[str] | None, hint: str | None = None) -> League:
    return League(id_, name, name_en, "hockey", "Hockey", countries, home_first=True, source_hint=hint)


def _basketball(id_: str, name: str, name_en: str, countries: frozenset[str] | None, hint: str | None = None) -> League:
    return League(id_, name, name_en, "basketball", "Basketball", countries, home_first=True, source_hint=hint)


def _volleyball(id_: str, name: str, name_en: str, countries: frozenset[str] | None, hint: str | None = None) -> League:
    return League(id_, name, name_en, "volleyball", "Volleyball", countries, home_first=True, source_hint=hint)


def _cricket(id_: str, name: str, name_en: str, countries: frozenset[str] | None) -> League:
    return League(id_, name, name_en, "cricket", "Cricket", countries, home_first=True)


BUILTIN: list[League] = [
    # -- Football: international top flights --
    _football("soccer/eng.1", "Премьер-лига", "Premier League", None, "espn"),
    _football("soccer/uefa.champions", "Лига чемпионов", "UEFA Champions League", None, "espn"),
    _football("soccer/uefa.europa", "Лига Европы", "UEFA Europa League", frozenset({"GB", "IE", "ES", "IT", "DE", "FR", "PT", "NL"}), "espn"),
    _football("soccer/eng.2", "Чемпионшип", "Championship", frozenset({"GB", "IE"}), "espn"),
    _football("soccer/eng.fa", "Кубок Англии", "FA Cup", frozenset({"GB", "IE"}), "espn"),
    _football("soccer/sco.1", "Премьер-лига Шотландии", "Scottish Premiership", frozenset({"GB"}), "espn"),
    _football("soccer/esp.1", "Ла Лига", "La Liga", frozenset({"ES", "MX", "AR", "CO"}), "espn"),
    _football("soccer/ita.1", "Серия А", "Serie A", frozenset({"IT"}), "espn"),
    _football("soccer/ger.1", "Бундеслига", "Bundesliga", frozenset({"DE", "AT", "CH"}), "espn"),
    _football("soccer/fra.1", "Лига 1", "Ligue 1", frozenset({"FR", "BE", "CH"}), "espn"),
    _football("soccer/por.1", "Лига Португалии", "Liga Portugal", frozenset({"PT"}), "espn"),
    _football("soccer/ned.1", "Эредивизи", "Eredivisie", frozenset({"NL", "BE"}), "espn"),
    _football("soccer/tur.1", "Суперлига", "Süper Lig", frozenset({"TR"}), "espn"),
    _football("soccer/usa.1", "МЛС", "MLS", frozenset({"US", "CA"}), "espn"),
    # -- Football: Russia / CIS (sports.ru focus) --
    _football(RPL, "Российская Премьер-лига", "Russian Premier League", frozenset(), "sportsru"),
    # Second League A/B (stage 19): grouped tables served by championat.
    _football("soccer/rus.2.a", "Вторая лига А", "Second League A", frozenset(), "championat"),
    _football("soccer/rus.2.b", "Вторая лига Б", "Second League B", frozenset(), "championat"),
    _football(EKSTRAKLASA, "Экстракласс", "Ekstraklasa", frozenset(), "matchtv"),
    # -- Hockey --
    _hockey("hockey/nhl", "НХЛ", "NHL", frozenset({"US", "CA"}), "nhl"),
    _hockey(KHL, "КХЛ", "KHL", frozenset(), "sportsru"),
    _hockey(VHL, "ВХЛ", "VHL", frozenset(), "matchtv"),
    _hockey(MHL, "МХЛ", "MHL", frozenset(), "matchtv"),
    _hockey(WHL, "Женская хоккейная лига", "Women's Hockey League", frozenset(), "matchtv"),
    # -- Basketball --
    _basketball("basketball/nba", "НБА", "NBA", frozenset({"US", "CA", "PH"}), "espn"),
    _basketball(VTB, "Единая лига ВТБ", "VTB United League", frozenset(), "matchtv"),
    # -- Volleyball: Russia (scorelive carries the men's Super League day feed;
    # the women's Super League has no clean source yet and stays a gap) --
    _volleyball(VOLLEY_RUS, "Суперлига", "Russian Volleyball Super League", frozenset(), "scorelive"),
    # -- American sports --
    League("football/nfl", "НФЛ", "NFL", "football", "US sports", frozenset({"US", "CA"})),
    League("baseball/mlb", "МЛБ", "MLB", "baseball", "US sports", frozenset({"US", "CA", "DO"}), source_hint="espn"),
    # -- Motorsport / fighting / tennis (event leagues, no teams) --
    League("racing/f1", "Формула-1", "Formula 1", "racing", "Motorsport", None, home_first=False,
           event=True, source_hint="jolpica"),
    # stage 25: espn serves real two-sided fights again (espnmma merged in),
    # so no event flag here
    League("mma/ufc", "UFC", "UFC", "mma", "Fighting", None, home_first=False,
           source_hint="espn"),
    League("tennis/atp", "ATP", "ATP", "tennis", "Tennis", None, home_first=False,
           event=True, source_hint="championat"),
    League("tennis/wta", "WTA", "WTA", "tennis", "Tennis", None, home_first=False,
           event=True, source_hint="championat"),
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