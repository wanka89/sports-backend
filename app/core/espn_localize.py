"""Russian translations for ESPN's English payload (stages 12 + 16).

Since stage 16 the DB stores English as the canonical club name (``Club.name``)
with the Russian translation alongside it (``Club.name_ru``), so the API can
serve either language per request (``?lang=ru``). This module is the
translation layer: the ESPN parser keeps English names and looks up ``CLUB_RU``
to fill ``name_ru``; the API applies ``club_ru`` / ``conference_ru`` /
``status_text_ru`` when rendering Russian responses.

Two dictionaries plus helpers:

* ``CLUB_RU`` — English display name -> Russian name, in the style Russian
  sports media use (Манчестер Сити, ПСЖ, Бавария Мюнхен, Бостон Селтикс...).
  Keys are ESPN's exact ``displayName`` values, so a lookup miss just means
  ESPN renamed something — the English name passes through unchanged.
* ``CONFERENCE_RU`` — ESPN's hockey/basketball conference labels.
* ``status_text_ru`` — live-clock text: ESPN says "P3, 12:34", Russian says
  "3-й период, 12:34" (soccer: halves, basketball: quarters, baseball: innings).

Cup competitions (FA Cup, UCL, UEL) pull teams from any club country, so the
map is not exhaustive there — clubs outside the dictionary keep their
English names rather than guessing.
"""
from __future__ import annotations

import re

#: English display name -> Russian. Keyed by ESPN's displayName as served.
CLUB_RU: dict[str, str] = {
    # ---- Premier League ----
    "Arsenal": "Арсенал",
    "Aston Villa": "Астон Вилла",
    "Brentford": "Брентфорд",
    "Brighton & Hove Albion": "Брайтон энд Хоув Альбион",
    "Chelsea": "Челси",
    "Crystal Palace": "Кристал Пэлас",
    "Everton": "Эвертон",
    "Fulham": "Фулхэм",
    "Ipswich Town": "Ипсвич",
    "Leeds United": "Лидс Юнайтед",
    "Liverpool": "Ливерпуль",
    "Manchester City": "Манчестер Сити",
    "Manchester United": "Манчестер Юнайтед",
    "Newcastle United": "Ньюкасл Юнайтед",
    "Nottingham Forest": "Ноттингем Форест",
    "Sunderland": "Сандерленд",
    "Tottenham Hotspur": "Тоттенхэм Хотспур",
    "West Ham United": "Вест Хэм Юнайтед",
    "Wolverhampton Wanderers": "Вулверхэмптон",
    "AFC Bournemouth": "Борнмут",
    # second-tier English clubs (Championship)
    "Birmingham City": "Бирмингем",
    "Blackburn Rovers": "Блэкберн",
    "Bolton Wanderers": "Болтон",
    "Bristol City": "Бристоль",
    "Burnley": "Берли",
    "Cardiff City": "Кардифф",
    "Charlton Athletic": "Чарльтон",
    "Derby County": "Дерби Каунти",
    "Lincoln City": "Линкольн",
    "Middlesbrough": "Мидлсбро",
    "Millwall": "Миллуолл",
    "Norwich City": "Норвич",
    "Portsmouth": "Портсмут",
    "Preston North End": "Престон",
    "Queens Park Rangers": "Куинз Парк Рейнджерс",
    "Sheffield United": "Шеффилд Юнайтед",
    "Southampton": "Саутгемптон",
    "Stoke City": "Стоук",
    "Swansea City": "Суонси",
    "Watford": "Уотфорд",
    "West Bromwich Albion": "Вест Бромвич Альбион",
    "Wrexham": "Рексэм",
    # English clubs seen in cup runs / older ESPN seasons
    "Coventry City": "Ковентри",
    "Hull City": "Халл",
    # ---- La Liga ----
    "Alavés": "Алавес",
    "Athletic Club": "Атлетик Бильбао",
    "Atlético Madrid": "Атлетико Мадрид",
    "Barcelona": "Барселона",
    "Celta Vigo": "Сельта Виго",
    "Deportivo": "Депортиво",
    "Elche": "Эльче",
    "Espanyol": "Эспаньол",
    "Getafe": "Хетафе",
    "Levante": "Леванте",
    "Málaga": "Малага",
    "Osasuna": "Осауна",
    "Racing Santander": "Расинг Сантандер",
    "Rayo Vallecano": "Райо Вальекано",
    "Real Betis": "Реал Бетис",
    "Real Madrid": "Реал Мадрид",
    "Real Sociedad": "Реал Сосьедад",
    "Sevilla": "Севилья",
    "Valencia": "Валенсия",
    "Villarreal": "Вильярреал",
    # ---- Serie A ----
    "AC Milan": "Милан",
    "AS Roma": "Рома",
    "Atalanta": "Аталанта",
    "Bologna": "Болонья",
    "Cagliari": "Кальяри",
    "Como": "Комо",
    "Fiorentina": "Фиорентина",
    "Frosinone": "Фрозиноне",
    "Genoa": "Дженоа",
    "Internazionale": "Интер",
    "Juventus": "Ювентус",
    "Lazio": "Лацио",
    "Lecce": "Лечче",
    "Monza": "Монца",
    "Napoli": "Наполи",
    "Parma": "Парма",
    "Sassuolo": "Сассуоло",
    "Torino": "Торино",
    "Udinese": "Удинезе",
    "Venezia": "Венеция",
    # ---- Bundesliga ----
    "1. FC Union Berlin": "Унион Берлин",
    "Bayer Leverkusen": "Байер Леверкузен",
    "Bayern Munich": "Бавария Мюнхен",
    "Borussia Dortmund": "Боруссия Дортмунд",
    "Borussia Mönchengladbach": "Боруссия Менхенгладбах",
    "Eintracht Frankfurt": "Айнтрахт Франкфурт",
    "FC Augsburg": "Аугсбург",
    "FC Cologne": "Кёльн",
    "Hamburg SV": "Гамбург",
    "Mainz": "Майнц",
    "RB Leipzig": "РБ Лейпциг",
    "SC Freiburg": "Фрайбург",
    "SC Paderborn 07": "Падерборн",
    "SV Elversberg": "Эльверсберг",
    "Schalke 04": "Шальке 04",
    "TSG Hoffenheim": "Хоффенхайм",
    "VfB Stuttgart": "Штутгарт",
    "Werder Bremen": "Вердер Бремен",
    # ---- Ligue 1 ----
    "AJ Auxerre": "Ожер",
    "AS Monaco": "Монако",
    "Angers": "Анже",
    "Brest": "Брест",
    "Le Havre AC": "Гавр",
    "Le Mans": "Ле-Ман",
    "Lens": "Ланс",
    "Lille": "Лилль",
    "Lorient": "Лориан",
    "Lyon": "Лион",
    "Marseille": "Марсель",
    "Nice": "Ницца",
    "Paris FC": "Пари FC",
    "Paris Saint-Germain": "ПСЖ",
    "Stade Rennais": "Ренн",
    "Strasbourg": "Страсбург",
    "Toulouse": "Тулуза",
    "Troyes": "Труа",
    # ---- Liga Portugal ----
    "Académico de Viseu": "Академику Вишеу",
    "Alverca": "Алверка",
    "Arouca": "Арука",
    "Benfica": "Бенфика",
    "Braga": "Брага",
    "C.D. Nacional": "Насионал",
    "Casa Pia": "Каса Пиа",
    "Estoril": "Эшторил",
    "Estrela": "Эштрела Амадора",
    "FC Famalicao": "Фамаликан",
    "FC Porto": "Порту",
    "Gil Vicente": "Жил Висенте",
    "Maritimo": "Маритиму",
    "Moreirense": "Морейренсе",
    "Rio Ave": "Риу Аве",
    "Santa Clara": "Санта-Клара",
    "Sporting CP": "Спортинг Лиссабон",
    "Vitória de Guimaraes": "Витория Гимараеш",
    # ---- Eredivisie ----
    "ADO Den Haag": "АДО Ден Хаг",
    "AZ Alkmaar": "АЗ Алкмаар",
    "Ajax Amsterdam": "Аякс",
    "Excelsior": "Эксельсиор",
    "FC Groningen": "Гронинген",
    "FC Twente": "Твенте",
    "FC Utrecht": "Утрехт",
    "Feyenoord Rotterdam": "Фейеноорд",
    "Fortuna Sittard": "Фортуна Ситтард",
    "Go Ahead Eagles": "Го Ахед Иглз",
    "Heerenveen": "Херенвен",
    "NEC Nijmegen": "НЕК Неймеген",
    "PEC Zwolle": "ПЕК Зволле",
    "PSV Eindhoven": "ПСВ",
    "SC Cambuur": "Камбур",
    "Sparta Rotterdam": "Спарта Роттердам",
    "Telstar": "Телстар",
    "Willem II": "Виллем II",
    # ---- Scottish Premiership ----
    "Aberdeen": "Абердин",
    "Celtic": "Селтик",
    "Dundee": "Данди",
    "Dundee United": "Данди Юнайтед",
    "Falkirk": "Фалкирк",
    "Heart of Midlothian": "Хартс",
    "Hibernian": "Хиберниан",
    "Kilmarnock": "Килмарнок",
    "Motherwell": "Мазервелл",
    "Rangers": "Рейнджерс",
    "St Johnstone": "Сент-Джонстон",
    "St Mirren": "Сент-Миррен",
    # ---- Süper Lig ----
    "Alanyaspor": "Аланьяспор",
    "Amed SFK": "Амед",
    "Besiktas": "Бешикташ",
    "Caykur Rizespor": "Ризеспор",
    "Erzurum BB": "Эрзурум",
    "Eyupspor": "Эйюпспор",
    "Fenerbahce": "Фенербахче",
    "Galatasaray": "Галатасарай",
    "Gaziantep FK": "Газьянтеп",
    "Genclerbirligi": "Генчлербирлиги",
    "Goztepe": "Гёзтепе",
    "Istanbul Basaksehir": "Истанбул Башакшехир",
    "Kasimpasa": "Касымпаша",
    "Kocaelispor": "Коджаэлиспор",
    "Konyaspor": "Коньяспор",
    "Samsunspor": "Самсунспор",
    "Trabzonspor": "Трабзонспор",
    "Çorum FK": "Чорум",
    # ---- clubs seen only in UCL / UEL runs ----
    "AEK Athens": "АЕК Афины",
    "Bodo/Glimt": "Буде-Глимт",
    "Club Brugge": "Брюгге",
    "LASK Linz": "ЛАСК",
    "Sabah FK": "Сабах",
    "Shakhtar Donetsk": "Шахтёр Донецк",
    "Slavia Prague": "Славия Прага",
    "Slovan Bratislava": "Слован Братислава",
    "Viking FK": "Виленд",
    "Anderlecht": "Андерлехт",
    "Ararat-Armenia": "Арарат-Армения",
    "Dinamo Zagreb": "Динамо Загреб",
    "Ferencvaros": "Ференцварош",
    "Hapoel Be'er": "Хапоэль Беэр-Шева",
    "Jagiellonia Bialystok": "Ягеллония",
    "Lech Poznan": "Лех Познань",
    "Levski Sofia": "Левски София",
    "Lillestrom": "Лиллестрём",
    "NK Celje": "Целле",
    "OFI Crete": "ОФИ Крит",
    "Olympiacos": "Олимпиакос",
    "Omonia Nicosia": "Омония",
    "RB Salzburg": "Зальцбург",
    "SK Sturm Graz": "Штурм Грац",
    "Sparta Prague": "Спарта Прага",
    "Union St.-Gilloise": "Юнион Сент-Жиллуа",
    "Viktoria Plzen": "Виктория Пльзень",
    # ---- MLS ----
    "Atlanta United FC": "Аталанта Юнайтед",
    "Austin FC": "Остин",
    "CF Montréal": "Монреаль",
    "Charlotte FC": "Шарлотт",
    "Chicago Fire FC": "Чикаго Файр",
    "Colorado Rapids": "Колорадо Рэпидз",
    "Columbus Crew": "Коламбус Крю",
    "D.C. United": "ДИ СИ Юнайтед",
    "FC Cincinnati": "Цинциннати",
    "FC Dallas": "Даллас",
    "Houston Dynamo FC": "Хьюстон Динамо",
    "Inter Miami CF": "Интер Майами",
    "LA Galaxy": "Лос-Анджелес Гэлакси",
    "LAFC": "Лос-Анджелес ФК",
    "Minnesota United FC": "Миннесота Юнайтед",
    "Nashville SC": "Нэшвилл",
    "New England Revolution": "Нью-Ингленд Революшн",
    "New York City FC": "Нью-Йорк Сити",
    "Orlando City SC": "Орландо Сити",
    "Philadelphia Union": "Филадельфия Юнион",
    "Portland Timbers": "Портленд Тимберс",
    "Real Salt Lake": "Реал Солт-Лейк",
    "Red Bull New York": "Ред Булл Нью-Йорк",
    "San Diego FC": "Сан-Диего",
    "San Jose Earthquakes": "Сан-Хосе Эртквейкс",
    "Seattle Sounders FC": "Сиэтл Саундерс",
    "Sporting Kansas City": "Спортинг Канзас-Сити",
    "St. Louis CITY SC": "Сент-Луис Сити",
    "Toronto FC": "Торонто",
    "Vancouver Whitecaps": "Ванкувер Уайткапс",
    # ---- NBA ----
    "Atlanta Hawks": "Атланта Хоукс",
    "Boston Celtics": "Бостон Селтикс",
    "Brooklyn Nets": "Бруклин Нетс",
    "Charlotte Hornets": "Шарлотт Хорнетс",
    "Chicago Bulls": "Чикаго Буллз",
    "Cleveland Cavaliers": "Кливленд Кавальерс",
    "Dallas Mavericks": "Даллас Мэверикс",
    "Denver Nuggets": "Денвер Наггетс",
    "Detroit Pistons": "Детройт Пистонс",
    "Golden State Warriors": "Голден Стейт Уорриорз",
    "Houston Rockets": "Хьюстон Рокетс",
    "Indiana Pacers": "Индиана Пэйсерс",
    "LA Clippers": "Лос-Анджелес Клипперс",
    "Los Angeles Lakers": "Лос-Анджелес Лейкерс",
    "Memphis Grizzlies": "Мемфис Гриззлис",
    "Miami Heat": "Майами Хит",
    "Milwaukee Bucks": "Милуоки Бакс",
    "Minnesota Timberwolves": "Миннесота Тимбервулвз",
    "New Orleans Pelicans": "Нью-Орлеан Пеликанс",
    "New York Knicks": "Нью-Йорк Никс",
    "Oklahoma City Thunder": "Оклахома-Сити Тандер",
    "Orlando Magic": "Орландо Мэджик",
    "Philadelphia 76ers": "Филадельфия Сиксерс",
    "Phoenix Suns": "Финикс Санс",
    "Portland Trail Blazers": "Портленд Трэйл Блэйзерс",
    "Sacramento Kings": "Сакраменто Кингз",
    "San Antonio Spurs": "Сан-Антонио Сперс",
    "Toronto Raptors": "Торонто Рапторс",
    "Utah Jazz": "Юта Джаз",
    "Washington Wizards": "Вашингтон Уизардс",
    # ---- NHL ----
    "Anaheim Ducks": "Анахайм Дакс",
    "Boston Bruins": "Бостон Брюинз",
    "Buffalo Sabres": "Баффало Сэйбрс",
    "Calgary Flames": "Калгари Флэймз",
    "Carolina Hurricanes": "Каролина Херрикейнс",
    "Chicago Blackhawks": "Чикаго Блэкхокс",
    "Colorado Avalanche": "Колорадо Эвеланш",
    "Columbus Blue Jackets": "Колумбус Блю-Джекетс",
    "Dallas Stars": "Даллас Старз",
    "Detroit Red Wings": "Детройт Ред Уингз",
    "Edmonton Oilers": "Эдмонтон Ойлерз",
    "Florida Panthers": "Флорида Пантерз",
    "Los Angeles Kings": "Лос-Анджелес Кингз",
    "Minnesota Wild": "Миннесота Уайлд",
    "Montreal Canadiens": "Монреаль Канадиенс",
    "Nashville Predators": "Нэшвилл Предаторс",
    "New Jersey Devils": "Нью-Джерси Девилз",
    "New York Islanders": "Нью-Йорк Айлендерс",
    "New York Rangers": "Нью-Йорк Рейнджерс",
    "Ottawa Senators": "Оттава Сэнаторс",
    "Philadelphia Flyers": "Филадельфия Флайерз",
    "Pittsburgh Penguins": "Питтсбург Пингвинз",
    "San Jose Sharks": "Сан-Хосе Шаркс",
    "Seattle Kraken": "Сиэтл Кракен",
    "St. Louis Blues": "Сент-Луис Блюз",
    "Tampa Bay Lightning": "Тампа-Бай Лайтнинг",
    "Toronto Maple Leafs": "Торонто Мейпл Лифс",
    "Utah Mammoth": "Юта Маммот",
    "Vancouver Canucks": "Ванкувер Кэнакс",
    "Vegas Golden Knights": "Вегас Голден Найтс",
    "Washington Capitals": "Вашингтон Кэпиталз",
    "Winnipeg Jets": "Виннипег Джетс",
    # ---- MLB ----
    "Arizona Diamondbacks": "Аризона Даймондбэкс",
    "Athletics": "Атлетикс",
    "Atlanta Braves": "Атланта Брэйвз",
    "Baltimore Orioles": "Балтимор Ориолз",
    "Boston Red Sox": "Бостон Ред Сокс",
    "Chicago Cubs": "Чикаго Кабс",
    "Chicago White Sox": "Чикаго Уайт Сокс",
    "Cincinnati Reds": "Цинциннати Редс",
    "Cleveland Guardians": "Кливленд Гардианс",
    "Colorado Rockies": "Колорадо Рокис",
    "Detroit Tigers": "Детройт Тайгерс",
    "Houston Astros": "Хьюстон Астрос",
    "Kansas City Royals": "Канзас-Сити Роялс",
    "Los Angeles Angels": "Лос-Анджелес Энджелс",
    "Los Angeles Dodgers": "Лос-Анджелес Доджерс",
    "Miami Marlins": "Майами Марлинс",
    "Milwaukee Brewers": "Милуоки Брюэрс",
    "Minnesota Twins": "Миннесота Твинс",
    "New York Mets": "Нью-Йорк Метс",
    "New York Yankees": "Нью-Йорк Янкис",
    "Philadelphia Phillies": "Филадельфия Филлис",
    "Pittsburgh Pirates": "Питтсбург Пиратс",
    "San Diego Padres": "Сан-Диего Падрес",
    "San Francisco Giants": "Сан-Франциско Джайентс",
    "Seattle Mariners": "Сиэтл Маринерс",
    "St. Louis Cardinals": "Сент-Луис Кардиналс",
    "Tampa Bay Rays": "Тампа-Бай Рэйс",
    "Texas Rangers": "Техас Рейнджерс",
    "Toronto Blue Jays": "Торонто Блю Джейс",
    "Washington Nationals": "Вашингтон Нэшнлс",
}

# ESPN's conference labels (hockey / basketball standings) plus the short
# Russian forms sports.ru-style feeds store («Запад»/«Восток»).
CONFERENCE_RU: dict[str, str] = {
    "Eastern Conference": "Восточная конференция",
    "Western Conference": "Западная конференция",
    "Запад": "Западная конференция",
    "Восток": "Восточная конференция",
}

#: live-clock noun per sport ("3-й период, 12:34")
_PERIOD_NOUNS: dict[str, str] = {
    "soccer": "тайм",
    "basketball": "четверть",
    "football": "четверть",
    "tennis": "сет",
    "volleyball": "сет",
    "hockey": "период",
    "baseball": "иннинг",
}


def club_ru(name: str) -> str:
    """English club name -> Russian; unknown names pass through unchanged."""
    return CLUB_RU.get(name, name)


def conference_ru(name: str | None) -> str | None:
    return _conference(name, True)


def period_ru(sport: str, period: int | None, clock: str) -> str:
    """ESPN live status -> Russian clock text ("P2, 12:34" -> "2-й тайм, 12:34")."""
    noun = _PERIOD_NOUNS.get(sport, "период")
    if period:
        suffix = "я" if noun == "четверть" else "й"  # 1-я четверть / 1-й период
        return f"{period}-{suffix} {noun}, {clock}"
    return clock


def status_text_ru(stored: str | None, sport: str) -> str | None:
    """Stored ESPN clock text ("P3, 12:34") -> Russian, for ``?lang=ru``.

    Known English status labels are translated too; unknown text passes through.
    """
    if not stored:
        return None
    text = stored.strip()
    match = re.fullmatch(r"P(\d+)(?:,\s*(.*))?", text)
    if match:
        result = period_ru(sport, int(match[1]), match[2] or "")
        return result.rstrip(", ")
    return _label(text, _STATUS_LABELS, True)
# Data labels are translated at the API boundary for every provider.
# Unknown labels pass through, so a newly introduced tournament is still readable.
_DIVISIONS = {
    "Atlantic Division": "Атлантический дивизион",
    "Central Division": "Центральный дивизион",
    "Southeast Division": "Юго-Восточный дивизион",
    "Northwest Division": "Северо-Западный дивизион",
    "Pacific Division": "Тихоокеанский дивизион",
    "Southwest Division": "Юго-Западный дивизион",
    "Metropolitan Division": "Столичный дивизион",
    "Chernyshev Division": "Дивизион Чернышёва",
    "Kharlamov Division": "Дивизион Харламова",
    "Tarasov Division": "Дивизион Тарасова",
    "Bobrov Division": "Дивизион Боброва",
}
_STATUS_LABELS = {
    "Postponed": "перенесён",
    "Delayed": "задержка",
    "Start delayed": "задержка старта",
    "Cancelled": "отменён",
    "Abandoned": "прерван",
    "Overtime": "овертайм",
    "Shootout": "буллиты",
    "Penalty shootout": "серия пенальти",
    "Break": "перерыв",
    "Half-time": "перерыв между таймами",
    "Intermission": "перерыв между периодами",
}
_TIERS = {"Gold": "Золотой", "Silver": "Серебряный", "Bronze": "Бронзовый"}


def _label(name: str | None, table: dict[str, str], ru: bool) -> str | None:
    if name is None:
        return None
    key = name.strip().casefold().replace("ё", "е")
    for en, local in table.items():
        if key in (en.casefold(), local.casefold().replace("ё", "е")):
            return local if ru else en
    return name


def conference_en(name: str | None) -> str | None:
    return _conference(name, False)


def _conference(name: str | None, ru: bool) -> str | None:
    if name is None:
        return None
    parts = re.split(r"\s*[—–]\s*", name, maxsplit=1)
    base = _label(parts[0], CONFERENCE_RU, ru)
    if len(parts) == 1:
        return base
    return f"{base} — {_label(parts[1], _TIERS, ru)}"


def division_en(name: str | None) -> str | None:
    return _label(name, _DIVISIONS, False)


def division_ru(name: str | None) -> str | None:
    return _label(name, _DIVISIONS, True)


def status_text_en(stored: str | None, sport: str) -> str | None:
    if not stored:
        return None
    text = stored.strip()
    if text.casefold() == "перерыв":
        return "Half-time" if sport == "soccer" else "Intermission" if sport == "hockey" else "Break"
    text = re.sub(
        r"(\d+)-(?:й|я|ой)\s+(?:тайм|период|четверть|иннинг|сет)",
        lambda m: f"P{m[1]}", text, flags=re.IGNORECASE,
    )
    text = re.sub(r"\b[ПТЧ](\d+)\b", lambda m: f"P{m[1]}", text)
    text = re.sub(r"\bОТ\b", "OT", text, flags=re.IGNORECASE)
    text = re.sub(r"\bБУЛ\b", "SO", text, flags=re.IGNORECASE)
    return _label(text, _STATUS_LABELS, False)
