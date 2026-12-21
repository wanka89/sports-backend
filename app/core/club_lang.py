"""Cross-language club names and logos (stage 20b).

The feeds live in three name worlds: championat/sportsru write clubs in
Russian, ESPN in English, and the UI serves both. This module bridges them
with static dictionaries and turns the bridge into one idempotent pass:

- ``club_names_football.json`` — OpenFootballBase CSV slice for the countries
  we collect from (RU/KZ/BLR): English label + Russian local name + Commons
  logo + Wikipedia link count (``scripts/extract_football_ru.py``);
- ``club_names_hockey.json`` — Wikidata Q4498974 (ice hockey club) ru/en
  labels + P154/P18 logos + sitelink count (``scripts/extract_hockey_wikidata.py``);
- ``club_names_extra.json`` — sport-scoped reviewed additions with source URLs;
- ``CLUB_RU`` (``espn_localize``) — the ESPN translation table, reverse-indexed
  as a secondary source.

Lookups are **sport-aware**: «Торпедо» is FC Torpedo Moscow in soccer but
HK Torpedo in hockey, so each covered sport answers from its own isolated
table (no cross-sport contamination — hockey's «СКА» never answers with
soccer's Rostov club). Sports without a snapshot share the merged tables.
Namesakes are disambiguated by popularity: «Зенит» becomes *Zenit Saint
Petersburg*, not Zenit Penza — the club with the most Wikipedia links wins.
Snapshots outrank CLUB_RU, which fills the gaps per sport (it covers
Western clubs the RU/KZ/BLR snapshots don't).

``enrich_clubs`` runs after every collection pass (see ``services/collector``)
and, per club, does the following:

1. a Russian ``name`` becomes its English canonical name — dictionary hit, or
   machine transliteration when the dictionary misses (marked approximate);
   the Russian name is preserved in ``name_ru`` and both variants are
   registered as merge aliases;
2. a missing ``name_ru`` is filled from the dictionaries (EN-named clubs);
3. a missing logo is filled — from the curated id map first, then the
   snapshots' Commons URLs.

Previously generated names upgrade when a reviewed dictionary entry arrives.
The pass is idempotent: canonical names match the dictionaries, filled fields
stay filled, so a second run changes nothing. Club **ids never change** — the
canonical ``sport/slug`` key from stage 20a is untouched.
"""
from __future__ import annotations

import json
import pathlib
from functools import lru_cache

from sqlalchemy.orm import Session

from app.core import models
from app.core.espn_localize import CLUB_RU
from app.core.names import has_cyrillic, normalize_name, transliterate

_DATA = pathlib.Path(__file__).resolve().parent.parent / "data"

#: alias sources written by this module
_SOURCE = "club_lang"
_SOURCE_TRANSLIT = "club_lang:translit"

#: snapshot file -> the sport it covers
_SNAPSHOTS = (
    ("club_names_football.json", "soccer"),
    ("club_names_hockey.json", "hockey"),
)

#: name tables: (ru -> en, en -> ru, logo-by-name); entries are
#: (tier, wiki_count, name) — tier 1 curated snapshot, tier 0 CLUB_RU
_Snap = tuple[dict[str, tuple[int, int, str]], dict[str, tuple[int, int, str]], dict[str, str]]


def _load(fname: str) -> list[dict]:
    path = _DATA / fname
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8")).get("clubs", [])


def _offer(table: dict[str, tuple[int, int, str]], key: str, entry: tuple[int, int, str]) -> None:
    """Keep the strongest entry for ``key`` (tier, then wiki count)."""
    current = table.get(key)
    if current is None or entry > current:
        table[key] = entry


@lru_cache(maxsize=1)
def _index() -> tuple[dict[str, _Snap], _Snap]:
    """Per-sport and merged name maps plus logo URLs, built once.

    A sport with a snapshot gets its own table: snapshot rows (tier 1) win
    over CLUB_RU (tier 0) inside it, and — crucially — no other sport's
    rows leak in, so hockey's «СКА» can never answer with soccer's Rostov
    club. Sports without a snapshot but with curated extras (basketball)
    get a table of extras + CLUB_RU only. Every snapshot name is offered
    under all its normalized spellings (``_keys``), so decorated or
    Kazakh-lettered rows match bare feed names.
    """
    curated = _load("club_names_extra.json")
    sports = {sport for _, sport in _SNAPSHOTS} | set(_EXTRA_RU) | {c["sport"] for c in curated}
    per_sport: dict[str, _Snap] = {sport: ({}, {}, {}) for sport in sports}
    merged: _Snap = ({}, {}, {})
    for fname, sport in _SNAPSHOTS:
        s: _Snap = per_sport[sport]
        for club in _load(fname):
            en = club["en"]
            # defensive: a mixed-script label («SКА-1946»-style Wikidata bugs)
            # would leak Cyrillic into canonical EN names and break the
            # idempotency of the rename pass — such rows are ignored
            if has_cyrillic(en):
                continue
            wiki = int(club.get("wiki", 0))
            for key in _keys(club["ru"]):
                _offer(s[0], key, (1, wiki, en))
                _offer(merged[0], key, (1, wiki, en))
            en_key = normalize_name(en)
            _offer(s[1], en_key, (1, wiki, club["ru"]))
            _offer(merged[1], en_key, (1, wiki, club["ru"]))
            logo = club.get("logo")
            if logo:
                for key in _keys(club["ru"]):
                    s[2].setdefault(key, logo)
                    merged[2].setdefault(key, logo)
                s[2].setdefault(en_key, logo)
                merged[2].setdefault(en_key, logo)
        per_sport[sport] = s
    # Curated extras go in after the snapshot rows (ties keep the snapshot);
    # they may also be the only rows a sport has (basketball).
    for sport, extra in _EXTRA_RU.items():
        s = per_sport[sport]
        for ru, en in extra.items():
            _offer(s[0], normalize_name(ru), (1, 0, en))
    # CLUB_RU is sport-blind and English-keyed: the tier-0 rows go into
    # every sport table as well, so Western clubs («Реал Мадрид» — soccer,
    # absent from the RU/KZ/BLR snapshots) stay reachable per sport; the
    # snapshots always outrank it by tier.
    for en, ru in CLUB_RU.items():
        _offer(merged[0], normalize_name(ru), (0, 0, en))
        _offer(merged[1], normalize_name(en), (0, 0, ru))
        for s in per_sport.values():
            _offer(s[0], normalize_name(ru), (0, 0, en))
            _offer(s[1], normalize_name(en), (0, 0, ru))
    # Reviewed additions are bidirectional and sport-scoped. Exact feed forms
    # are indexed without stripping city markers, which can distinguish namesakes.
    for club in curated:
        own = per_sport[club["sport"]]
        for table in (own, merged):
            _offer(table[0], normalize_name(club["ru"]), (2, 0, club["en"]))
            _offer(table[1], normalize_name(club["en"]), (2, 0, club["ru"]))
    return per_sport, merged


def _strip_country_tag(name: str) -> str:
    """Drop the parenthesised country tag championat appends («… (Польша)»).

    The tag is pure decoration — the marker tokens inside it («Заглембе Л»,
    «ЦСКА С») carry meaning and stay, so the marker's exact dictionary key
    gets its chance before the more aggressive stripping below.
    """
    s = name
    while "(" in s and ")" in s:
        open_at = s.index("(")
        close_at = s.index(")", open_at)
        s = s[:open_at] + s[close_at + 1:]
    return s


def _strip_decor(name: str) -> str:
    """Feed decorations that never appear in dictionary keys, removed.

    Championat/sports.ru decorate Western clubs with a country tag
    («Бенфика (Португалия)») or a one-letter city marker («Спартак М»,
    «Боруссия Д»); Kazakh feeds append the «ФК» club marker («Қайрат ФК»).
    The decorated form matches nothing, the bare one does. Trailing tokens
    are dropped only while another word remains, so real short names
    («Локо») survive.
    """
    tokens = _strip_country_tag(name).lower().split()
    while len(tokens) > 1 and (len(tokens[-1]) == 1 or tokens[-1] in _MARKERS):
        tokens.pop()
    return " ".join(tokens)


#: trailing tokens that only mark "this is a club" — dropped when matching
_MARKERS = {"фк", "хк", "футбольный", "хоккейный"}

#: Hand-checked dictionary of names the snapshots can't answer: championat
#: writes Western clubs in Russian shorthand («Бавария», «Боруссия Д» —
#: truncated city markers included) and its NHL/NBA clubs in transliterated
#: Russian, while «СКА» (Saint Petersburg) has only a decorated Wikidata
#: label. Keys are the normalized feed forms, scoped per sport so namesakes
#: don't cross over; real snapshot rows outrank them by wiki count.
_EXTRA_RU: dict[str, dict[str, str]] = {
    "hockey": {
        "ска": "SKA Saint Petersburg",
        "металлург мг": "Metallurg Magnitogorsk",
        "металлург нк": "Metallurg Novokuznetsk",
        # championat NHL clubs
        "баффало сэйбрз": "Buffalo Sabres",
        "чикаго блэкхоукс": "Chicago Blackhawks",
        "каролина харрикейнз": "Carolina Hurricanes",
        "коламбус блю джекетс": "Columbus Blue Jackets",
        "нэшвилл предаторз": "Nashville Predators",
        "нью-джерси дэвилз": "New Jersey Devils",
        "оттава сенаторз": "Ottawa Senators",
        "тампа-бэй лайтнинг": "Tampa Bay Lightning",
        "торонто мэйпл лифс": "Toronto Maple Leafs",
        "юта маммот": "Utah Mammoth",
        # championat city-marker forms the snapshots answer wrong:
        # bare «Спартак»/«Динамо» on Wikidata are Minsk/SPb clubs, while
        # championat means the Moscow KHL clubs; the exact «… М» key is
        # tried before the stripped one.
        "спартак м": "Spartak Moscow",
        "динамо м": "Dynamo Moscow",
        "динамо мн": "Dinamo Minsk",
        "динамо спб": "Dynamo Saint Petersburg",
        "шанхайские драконы": "Shanghai Dragons",
    },
    "soccer": {
        # championat Western-league clubs (RU shorthand, city markers,
        # truncations — championat style). Keys are the normalized feed
        # forms: lowercase, ё→е, hyphens kept.
        "бавария": "Bayern Munich",
        "байер": "Bayer Leverkusen",
        "бетис": "Real Betis",
        "боруссия д": "Borussia Dortmund",
        "боруссия м": "Borussia Mönchengladbach",
        "айнтрахт ф": "Eintracht Frankfurt",
        "вердер": "Werder Bremen",
        "оснабрюк": "VfL Osnabrück",
        "падерборн 07": "SC Paderborn 07",
        "шальке-04": "Schalke 04",
        "фрайбург": "SC Freiburg",
        "майнц": "1. FSV Mainz 05",
        "хоффенхайм": "TSG Hoffenheim",
        "вольфсбург": "VfL Wolfsburg",
        "эльферсберг": "SV Elversberg",
        # La Liga / Premier League / Ligue 1 shortforms
        "атлетико м": "Atlético Madrid",
        "атлетик б": "Athletic Bilbao",
        "реал мадрид": "Real Madrid",
        "барселона": "Barcelona",
        "сельта": "Celta Vigo",
        "осасуна": "Osasuna",
        "лорьян": "Lorient",
        "осер": "Auxerre",
        "ипсвич таун": "Ipswich Town",
        "халл сити": "Hull City",
        "ковентри сити": "Coventry City",
        # Poland / Eastern Europe
        "гкс катовице": "GKS Katowice",
        "гурник з": "Górnik Zabrze",
        "легия": "Legia Warsaw",
        "заглембе": "Zagłębie Lubin",
        # championat disambiguates Polish namesakes with city initials —
        # the same clubs as the bare forms above («Висла Кр»аків vs «Висла
        # Плоцк» in one table), so the marker forms must not strip down to
        # a different club's answer
        "заглембе л": "Zagłębie Lubin",
        "лех": "Lech Poznań",
        "лех п": "Lech Poznań",
        "радомяк": "Radomiak Radom",
        "ракув": "Raków Częstochowa",
        "погонь": "Pogoń Szczecin",
        "пяст": "Piast Gliwice",
        "видзев": "Widzew Łódź",
        "шленск": "Śląsk Wrocław",
        "висла кр": "Wisła Kraków",
        # newly promoted Ekstraklasa clubs championat writes without the
        # city part: «Мотор» (Люблин) = Motor Lublin, «Вечиста Краков» =
        # Wieczysta Kraków — verified against en.wikipedia/TheSportsDB
        "мотор": "Motor Lublin",
        "мотор люблин": "Motor Lublin",
        "вечиста": "Wieczysta Kraków",
        "вечиста краков": "Wieczysta Kraków",
        # championat city markers / country-tagged European clubs
        "динамо мх": "Dynamo Makhachkala",
        "корона": "Korona Kielce",
        "ларн": "Larne FC",
        "ки клаксвик": "KI Klaksvik",
        "шэмрок роверс": "Shamrock Rovers",
        "купс": "KuPS",
        "тун": "FC Thun",
        "ред булл зальцбург": "Red Bull Salzburg",
        # UEFA qualifying-round clubs championat tags with country names —
        # verified against Wikipedia/UEFA/Transfermarkt; the «Кр» marker is
        # Крайова (Craiova), not Kraków («Висла Кр» above is the other one)
        "эгнатия": "Egnatia",
        "кауно жальгирис": "Kauno Žalgiris",
        "иберия 1999": "Iberia 1999",
        "университатя кр": "Universitatea Craiova",
        # misc confident one-offs
        "викингур р": "Vikingur Reykjavik",
        "левски": "Levski Sofia",
        # championat's UEFA standings tag Bulgarian CSKA so it never strips
        # down to Moscow's («ЦСКА С (Болгария)» is a different club)
        "цска с": "CSKA Sofia",
        "нюрнберг": "1. FC Nürnberg",
        "хольштайн": "Holstein Kiel",
        "краковия": "Cracovia Kraków",
    },
    "basketball": {
        # championat NBA clubs (RU transliterations)
        "даллас маверикс": "Dallas Mavericks",
        "финикс санз": "Phoenix Suns",
        "голден стэйт уорриорз": "Golden State Warriors",
        "мемфис гриззлиз": "Memphis Grizzlies",
        "торонто рэпторс": "Toronto Raptors",
        # VTB/PBL Russian clubs
        "уникс": "UNICS Kazan",
        "локомотив-кубань": "Lokomotiv Kuban",
        "автодор": "Avtodor Saratov",
        "цска": "CSKA Moscow",
        "зенит": "Zenit Saint Petersburg",
        "енисей": "Enisey Krasnoyarsk",
        "парма": "Parma",
        "бетсити парма": "Parma",
    },
}

#: Curated logo URLs by canonical club id — for the rare clubs no snapshot
#: and no provider CDN carries an emblem for. championat's table HTML has no
#: <img> for the two Ekstraklasa newcomers «Мотор»/«Вечиста Краков», so the
#: badges come from TheSportsDB's free tier (both verified to fetch, 200 png;
#: see ``scripts/dbg_tsd2.py``). Keyed by the stable ``sport/slug`` id, so a
#: rename never orphans the entry; the enrich pass only *fills* missing logos,
#: which means championat's own emblem will take over once it has one.
_EXTRA_LOGOS = {
    "soccer/motor": "https://r2.thesportsdb.com/images/media/team/badge/7qevx11720351099.png",
    "soccer/vechista-krakov": "https://r2.thesportsdb.com/images/media/team/badge/sjv7bd1750699486.png",
}


#: Kazakh Cyrillic letters that Russian feeds write in their Russian form
#: («Қайрат» vs «Кайрат») — folding them lets one dictionary serve both
_KZ_FOLD = {"қ": "к", "ғ": "г", "ң": "н", "ұ": "у", "ү": "у", "һ": "н"}


def _fold_kz(text: str) -> str:
    return "".join(_KZ_FOLD.get(ch, ch) for ch in text)


def _keys(name: str) -> list[str]:
    """Every normalized spelling to try for a name, exact form first.

    Used by both the dictionary index and the lookups, so a snapshot row
    «Қайрат ФК» and a feed name «Кайрат» land on the same key. The country
    tag comes off before the marker tokens: «Викингур Р (Исландия)» tries
    «викингур р» (a curated key) before the bare «викингур».
    """
    candidates = (
        normalize_name(name),
        normalize_name(_strip_country_tag(name)),
        normalize_name(_strip_decor(name)),
        normalize_name(_fold_kz(name)),
        normalize_name(_fold_kz(_strip_country_tag(name))),
        normalize_name(_fold_kz(_strip_decor(name))),
    )
    out = []
    for key in candidates:
        if key and key not in out:
            out.append(key)
    return out


def _tables(sport: str | None) -> list[_Snap]:
    """The dictionaries to consult: the sport's own table when the
    snapshots cover it, the merged ones otherwise (and for sport-less
    lookups, where namesakes resolve by popularity alone).
    """
    per, merged = _index()
    if sport:
        own = per.get(sport)
        if own:
            return [own]
    return [merged]


def lookup_en(name: str, sport: str | None = None) -> str | None:
    """The best English name for a Russian (or any) club name, if known."""
    for tab in _tables(sport):
        for key in _keys(name):
            hit = tab[0].get(key)
            if hit:
                return hit[2]
    return None


def lookup_ru(name: str, sport: str | None = None) -> str | None:
    """The best Russian name for an English club name, if known."""
    for tab in _tables(sport):
        for key in _keys(name):
            hit = tab[1].get(key)
            if hit:
                return hit[2]
    return None


def lookup_logo(name: str, sport: str | None = None) -> str | None:
    """A Commons logo URL for the club name, if the snapshots have one."""
    for tab in _tables(sport):
        for key in _keys(name):
            hit = tab[2].get(key)
            if hit:
                return hit
    return None


def _machine_en(name: str) -> str:
    """Transliterated English stand-in for names the dictionaries miss.

    Approximate by nature («Спартак» -> "Spartak", «ЦСКА» -> "CSKA"); the
    alias row records the ``club_lang:translit`` source so the approximation
    stays visible. All-caps names stay all-caps.
    """
    t = transliterate(name)
    stripped = name.strip()
    if len(stripped) > 1 and stripped.upper() == stripped:
        return t.upper()
    return t.title()


def _register_alias(session: Session, sport: str, club: models.Club,
                    alias: str, lang: str, source: str) -> None:
    """Register a name variant for merging; first club to claim it wins.

    Autoflush is off, so rows added moments ago are invisible to queries —
    pending adds are scanned too, otherwise two clubs of one pass claiming
    the same name (championat writes «Лех»/«Лех П» for one Poznań club)
    would only collide at commit time.
    """
    if not alias:
        return
    existing = (
        session.query(models.ClubAlias)
        .filter_by(sport=sport, alias=alias)
        .one_or_none()
    )
    if existing is not None:
        return  # the alias belongs to somebody already — first writer wins
    for obj in session.new:
        if (isinstance(obj, models.ClubAlias)
                and obj.sport == sport and obj.alias == alias):
            return  # claimed by an earlier club of this very pass
    session.add(models.ClubAlias(
        sport=sport, alias=alias, club_id=club.id, lang=lang, source=source,
    ))


def enrich_clubs(session: Session) -> int:
    """One language/logo pass over every sport-scoped club; returns changes.

    Flushes first: clubs created moments ago in the same collection pass are
    still pending (autoflush is off), and this pass should enrich them too.
    """
    session.flush()
    changed = 0
    for club in session.query(models.Club).filter(models.Club.sport != "").all():
        sport = club.sport
        before = (club.name, club.name_ru, club.logo_url)

        # 1. Russian canonical name -> English
        if has_cyrillic(club.name):
            old = club.name
            if club.name_ru is None:
                club.name_ru = old  # the Russian name survives the rename
            en = lookup_en(old, sport)
            _register_alias(session, sport, club, normalize_name(old), "ru",
                            _SOURCE if en else _SOURCE_TRANSLIT)
            if club.name_ru != old:
                _register_alias(session, sport, club, normalize_name(club.name_ru),
                                "ru", _SOURCE)
            if en:
                club.name = en
                _register_alias(session, sport, club, normalize_name(en), "en", _SOURCE)
            else:
                # dictionary miss: transliterate, marked approximate
                club.name = _machine_en(old)

        # Revisit generated names when reviewed dictionary entries arrive.
        # Provenance of the exact current English alias distinguishes our
        # earlier snapshot choices from custom/provider-supplied names.
        elif club.name_ru:
            en = lookup_en(club.name_ru, sport)
            if en and en != club.name:
                generated = club.name == _machine_en(club.name_ru) or (
                    session.query(models.ClubAlias.id)
                    .filter_by(club_id=club.id, sport=sport, alias=normalize_name(club.name))
                    .filter(models.ClubAlias.source.in_((_SOURCE, _SOURCE_TRANSLIT)))
                    .first() is not None
                )
                if generated:
                    _register_alias(session, sport, club, normalize_name(club.name), "en",
                                    _SOURCE_TRANSLIT)
                    club.name = en
                    _register_alias(session, sport, club, normalize_name(en), "en", _SOURCE)

        # 2. missing Russian name (EN-named clubs the dictionaries missed)
        if club.name_ru is None:
            ru = lookup_ru(club.name, sport)
            if ru:
                club.name_ru = ru
                _register_alias(session, sport, club, normalize_name(ru), "ru", _SOURCE)

        # 3. missing logo: the curated id map first (exact club key, survives
        # renames), then the name-based snapshot Commons URLs
        if not club.logo_url:
            logo = _EXTRA_LOGOS.get(club.id) or lookup_logo(club.name, sport) or (
                lookup_logo(club.name_ru, sport) if club.name_ru else None
            )
            if logo:
                club.logo_url = logo

        # count real field changes only — a phantom count would break the
        # idempotency contract (a second pass must report 0)
        if (club.name, club.name_ru, club.logo_url) != before:
            changed += 1

    if changed:
        session.commit()
    return changed
