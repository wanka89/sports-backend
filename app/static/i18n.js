/* Static UI messages. Russian is the source language; English is the default.
   Provider data is localized by the API and never passed through t(). */
"use strict";

const UI_EN = {
  "Панель сервера": "Server console",
  "Обновить": "Refresh",
  "Обновить данные": "Refresh data",
  "Язык интерфейса": "Interface language",
  "ни разу": "never",
  "с назад": "s ago",
  "мин назад": "min ago",
  "ч назад": "h ago",
  "дн назад": "d ago",
  "ч": "h",
  "мин": "min",
  "с": "s",
  "Обзор": "Overview",
  "Здоровье сервера, источники и сегодняшние игры": "Server health, providers and today's games",
  "Сбор данных": "Data collection",
  "Запуск коллекции вручную и состояние провайдеров": "Manual collection and provider status",
  "Календарь игр": "Game calendar",
  "Выберите день в календаре — игры сгруппированы по видам спорта, live и ближайшие сверху": "Choose a day — games are grouped by sport, with live and upcoming games first",
  "Таблицы": "Standings",
  "Таблица": "Table",
  "Сингл": "Singles",
  "Пары": "Doubles",
  "Гонка сезона": "Season race",
  "Игрок": "Player",
  "Очки рейтинга": "Ranking points",
  "Турнирные таблицы сезонов": "Season standings",
  "Настройки": "Settings",
  "Что именно собирает бэкенд — и темп опроса источников": "Collection scope and provider polling intervals",
  "Как фронтенду подключаться к данным: эндпоинты, примеры, сценарии": "Frontend integration: endpoints, examples and usage",
  "Футбол": "Football",
  "Хоккей": "Ice hockey",
  "Баскетбол": "Basketball",
  "Теннис": "Tennis",
  "ММА": "MMA",
  "Волейбол": "Volleyball",
  "Амер. футбол": "American football",
  "Бейсбол": "Baseball",
  "Автоспорт": "Motorsport",
  "Крикет": "Cricket",
  "Разное": "Other",
  "Спорты США": "US sports",
  "Единоборства": "Combat sports",
  "Очки": "Points scored",
  "Шайбы": "Goals",
  "Голы": "Goals",
  "На сегодня игр пока нет": "No games for today yet",
  "Запустите сбор во вкладке «Сбор данных» — или подождите планировщика.": "Run collection in the Data collection tab, or wait for the scheduler.",
  "матчей в базе": "games in database",
  "клубов": "clubs",
  "строк таблиц": "standings rows",
  "лиг в каталоге": "leagues in catalog",
  "Источники": "Providers",
  "Итого": "Total",
  "из": "of",
  "включено": "enabled",
  "Планировщик": "Scheduler",
  "Состояние": "Status",
  "включён": "enabled",
  "выключен": "disabled",
  "Live-счёт": "Live scores",
  "Календарь": "Fixtures",
  "Итоги": "Results",
  "Пауза между запросами": "Delay between requests",
  "Блок 403/429": "403/429 block",
  "Лимит ответа": "Response limit",
  "МБ": "MB",
  "Сегодня в игре": "Today's games",
  "День": "Day",
  "обновить таблицы": "refresh standings",
  "Запустить сбор": "Run collection",
  "займёт ~": "takes ~",
  "Состояние источников": "Provider status",
  "Оформление": "Appearance",
  "хранится в этом браузере": "stored in this browser",
  "Следовать системной теме": "Follow system theme",
  "автопереключение светлой и тёмной по настройке системы": "auto-switch between light and dark based on the system setting",
  "Светлая тема": "Light theme",
  "Тёмная тема": "Dark theme",
  "Идёт сбор…": "Collecting…",
  "Идёт сбор данных…": "Collecting data…",
  "Результат —": "Result —",
  "игр записано": "games saved",
  "лиг:": "leagues:",
  "счёт дополнен:": "scores supplemented:",
  "предупреждений": "warnings",
  "без ошибок": "no errors",
  "Предупреждение": "Warning",
  "Сбор завершён:": "Collection complete:",
  "игр,": "games,",
  "Сбор не удался": "Collection failed",
  "Шаг": "Step",
  "Источник:": "Source:",
  "параллельно": "in parallel",
  "Снимок прогресса сбора: идёт ли проход сейчас, шаг/итого и хвост последних событий.": "Snapshot of collection progress: whether a pass is running right now, step/total and the tail of recent events.",
  "SSE-поток прогресса сбора: begin / phase / source_done / warning / done / error в реальном времени, включая пассы планировщика.": "SSE stream of collection progress: begin / phase / source_done / warning / done / error events in real time, scheduler passes included.",
  "Пн": "Mon",
  "Вт": "Tue",
  "Ср": "Wed",
  "Чт": "Thu",
  "Пт": "Fri",
  "Сб": "Sat",
  "Вс": "Sun",
  "Предыдущий месяц": "Previous month",
  "Следующий месяц": "Next month",
  "Предыдущий день": "Previous day",
  "Следующий день": "Next day",
  "Сегодня": "Today",
  "авто": "auto",
  "Пауза автообновления": "Pause auto-refresh",
  "Возобновить автообновление": "Resume auto-refresh",
  "игр": "games",
  "в эфире": "live",
  "Все": "All",
  "Нет игр за этот день": "No games for this day",
  "В базе пусто на эту дату. Попробуйте соседний день в календаре или запустите сбор во вкладке «Сбор данных».": "No data for this date. Try a nearby day or run collection in the Data collection tab.",
  "Все лиги": "All leagues",
  "Лига": "League",
  "сезон…": "season…",
  "Ошибка загрузки": "Loading failed",
  "API не ответил — попробуйте обновить.": "The API did not respond. Try refreshing.",
  "сезон": "season",
  "нет данных": "no data",
  "Таблица пуста": "No standings yet",
  "Для «": "For “",
  "» ещё не собрано ни одной строки — запустите сбор с включёнными таблицами.": "”, no rows have been collected yet. Run collection with standings enabled.",
  "Трансферы": "Transfers",
  "Лента футбольных трансферов sports.ru: переходы, аренды, свободные агенты — новые сверху": "sports.ru football transfers feed: moves, loans, free agents — newest first",
  "Тип": "Type",
  "Все типы": "All types",
  "загрузка…": "Loading…",
  "Переход": "Transfer",
  "Аренда": "Loan",
  "Свободный трансфер": "Free transfer",
  "Возврат с аренды": "Return from loan",
  "Свободный агент": "Free agent",
  "Просмотр": "Trial",
  "млн": "M",
  "тыс": "K",
  "Трансферов пока нет": "No transfers yet",
  "Запустите сбор с включёнными трансферами — лента обновится автоматически.": "Run collection with transfers enabled — the feed updates automatically.",
  "Лента трансферов sports.ru: переходы, аренды, свободные агенты. Глобальная лента + лиги каталога.": "sports.ru transfers feed: moves, loans, free agents. Global stream plus catalog leagues.",
  "Лента футбольных трансферов sports.ru — новые сверху. Имена клубов и игроков приходят как у источника и не локализируются.": "sports.ru football transfers feed — newest first. Club and player names come from the source as-is and are not localized.",
  "id лиги из /leagues; пусто = все лиги": "League id from /leagues; empty = every league",
  "тип перехода; пусто = все типы": "Transfer type; empty = every type",
  "сколько вернуть, по умолчанию 100, максимум 500": "Number to return; default 100, maximum 500",
  "Игры и календарь": "Games and fixtures",
  "Матчи всех лиг за день: расписание, live-счёт идущих, итоговые результаты.": "Daily games across all leagues: fixtures, live scores and final results.",
  "Турнирные таблицы": "League standings",
  "Таблицы сезонов по всем лигам. Планировщик обновляет их раз в 30 минут вместе с календарём.": "Season standings for all leagues. The scheduler refreshes them every 30 minutes alongside fixtures.",
  "Каталог клубов": "Club catalog",
  "Отдельные карточки клубов с эмблемами — помимо клубов, которые встречаются в матчах и таблицах.": "Separate club profiles with logos, in addition to clubs appearing in games and standings.",
  "Только по заявкам фронтенда": "Subscribed leagues only",
  "Собирать лишь лиги, зарегистрированные фронтендом (PUT /frontend/subscriptions). Пустой список — не собирать ничего.": "Collect only leagues registered by the frontend (PUT /frontend/subscriptions). An empty list means no collection.",
  "ВХЛ, ЖХЛ, Экстракласс — календарь и live-счёт, таблицы не отдаёт.": "VHL, WHL and Ekstraklasa fixtures and live scores; no standings.",
  "Зарубежные лиги и автоматический fallback при блоке/выключении основных.": "International leagues and automatic fallback when primary providers are blocked or disabled.",
  "Кубок Англии: полная сетка по раундам, счёт и пенальти; при блоке подхватывает ESPN.": "FA Cup: full round schedule, scores and penalty shootouts; ESPN takes over if blocked.",
  "Объём сбора": "Collection scope",
  "переключатели работают сразу — планировщик и ручной сбор их учитывают": "changes apply immediately to scheduled and manual collection",
  "Хранить историю": "History retention",
  "Итоговые матчи младше этого окна (по умолчанию 14 дней) не удаляются; старше — вычищаются планировщиком.": "Finished games within this window (14 days by default) are kept; older games are removed by the scheduler.",
  "выключение источника останавливает его сбор; его лиги уходят следующему в цепочке": "disabling a provider passes its leagues to the next provider in the chain",
  "Темп и вежливость": "Polling and rate limits",
  "задаётся в .env, изменение — только с рестартом": "configured in .env; restart required for changes",
  "Расписание сбора": "Collection schedule",
  "применяется сразу — планировщик перечитывает настройки каждый тик": "applies immediately — the scheduler re-reads these settings on every tick",
  "Автосбор данных": "Automatic collection",
  "Планировщик выполняет проходы по расписанию; выключение останавливает только автоматический сбор — ручная кнопка «Запустить сбор» работает всегда.": "The scheduler runs its passes on schedule; switching this off only pauses automatic collection — the manual Run button always works.",
  "автосбор": "auto collection",
  "Интервал live-счёта": "Live scores interval",
  "Как часто обновлять live-счёт сегодняшних игр.": "How often to refresh live scores for today's games.",
  "Интервал расписания": "Schedule interval",
  "Как часто обновлять календарь (сегодня и завтра) и таблицы.": "How often to refresh the calendar (today and tomorrow) and the tables.",
  "Интервал истории": "History interval",
  "Как часто подтягивать итоги вчерашних игр, чистить старое и ремонтировать зависшие live-матчи.": "How often to pick up yesterday's results, prune old games and repair stuck live ones.",
  "По умолчанию": "Default",
  "Интервалы": "Polling intervals",
  "Интервал вызова провайдера": "Provider request interval",
  "Блок после 403/429": "Block after 403/429",
  "Таймаут HTTP / лимит ответа": "HTTP timeout / response limit",
  "Активные провайдеры": "Active providers",
  "выключено": "disabled",
  "хранить": "keep",
  "дн.": "days",
  "— сохранено": "— saved",
  "История": "History",
  "Жив ли сервер и база, какие провайдеры активны.": "Server and database health, and active providers.",
  "Каталог лиг: id, название, вид спорта, страны, флаги отображения.": "League catalog: id, name, sport, countries and display flags.",
  "КХЛ": "KHL",
  "id лиги из /leagues, напр. hockey/khl": "League id from /leagues, e.g. hockey/khl",
  "день YYYY-MM-DD (UTC)": "Day in YYYY-MM-DD format (UTC)",
  "ЦСКА": "CSKA",
  "Ак Барс": "Ak Bars",
  "Все игры дня по всем лигам — источник для календаря.": "All games on a day across all leagues; the calendar data source.",
  "— тот же формат списка игр, что и у /leagues/games, но без фильтра по лиге": "— same game list format as /leagues/games, without a league filter",
  "Турнирная таблица лиги. Без season — последний собранный сезон.": "League standings. Without season, returns the latest collected season.",
  "id лиги": "League id",
  "необязательно, напр. 2026/2027; пусто = последний": "Optional, e.g. 2026/2027; empty = latest",
  "Западная конференция": "Western Conference",
  "Клубы с эмблемами (имена, сокращения, logo_url). Сортировка по имени.": "Clubs with logos (names, abbreviations, logo_url), sorted by name.",
  "сколько вернуть, по умолчанию 200, максимум 1000": "Number to return; default 200, maximum 1000",
  "Один клуб по id. 404, если не найден.": "One club by id. Returns 404 if not found.",
  "Ручной запуск сбора. Провайдеры дёргаются только отсюда и от планировщика и внутри пасса выполняются параллельно; ошибка одного источника — warning, остальные продолжают.": "Run collection manually. Only this endpoint and the scheduler call providers, and within a pass they run in parallel; one source failing is a warning while the others continue.",
  "необязательно YYYY-MM-DD; пусто = сегодня": "Optional YYYY-MM-DD; empty = today",
  "необязательно true/false; пусто = следовать настройке «Турнирные таблицы»": "Optional true/false; empty = use the League standings setting",
  "Снимок для дашборда: счётчики БД, состояние провайдеров, настройки.": "Dashboard snapshot: database counts, provider status and settings.",
  "Runtime-настройки: объём сбора, автосбор, интервалы проходов, вкл/выкл источников, окно хранения истории + read-only сводка из .env.": "Runtime settings: collection scope, auto collection, pass intervals, provider switches, retention window and read-only .env values.",
  "Переключить объём сбора, автосбор (auto_collect), интервалы проходов в минутах (intervals), источники (provider_sportsru и т.п.), frontend_only и retention_days. Пустые поля не трогаются.": "Update collection scope, auto collection (auto_collect), pass intervals in minutes (intervals), providers (provider_sportsru, etc.), frontend_only and retention_days. Omitted fields stay unchanged.",
  "Какие лиги зарегистрировал фронтенд и включён ли режим «только по заявкам». Для фронтенда: собираются только эти лиги.": "Registered frontend leagues and subscription-only mode. In that mode, only these leagues are collected.",
  "Зарегистрировать список нужных фронтенду лиг (полная замена). Неизвестные id — 400.": "Register the leagues needed by the frontend (full replacement). Unknown ids return 400.",
  "Как подключить фронтенд": "Frontend integration",
  "Поднимите бэкенд:": "Start the backend:",
  ". База и каталог лиг инициализируются сами.": ". The database and league catalog initialize automatically.",
  "Все ответы — UTF-8 JSON. Авторизации нет,": "All responses are UTF-8 JSON. No authentication is required,",
  "CORS открыт": "CORS is open",
  ": любой origin может читать данные (см. настройку middleware в": ": any origin can read data (see middleware configuration in",
  "Фронтенд просто делает GET-запросы. Провайдеры на запросы не дёргаются: бэкенд сам обновляет базу по расписанию (live-счёт — раз в минуту), поэтому эндпоинты быстрые.": "The frontend sends GET requests. These do not call providers: the backend refreshes its database on a schedule (live scores every minute), keeping endpoints fast.",
  "Язык данных:": "Data language:",
  "— русские названия лиг, клубов и live-статусов. Без параметра или с любым другим значением (": "— Russian league names, club names and live status text. Without the parameter or with any other value (",
  ") — английский; он по умолчанию. Работает у всех читающих эндпоинтов.": ") — English, the default. Supported by all public data endpoints.",
  "Интерактивная схема и «попробовать»:": "Interactive schema and API explorer:",
  "сегодняшние игры для календаря (английские названия по умолчанию)": "Today's calendar games (English names by default)",
  "то же самое по-русски": "The same data in Russian",
  "турнирная таблица КХЛ (последний сезон)": "KHL standings (latest season)",
  "Рекомендуемый опрос": "Recommended polling",
  "Игры дня (live-счёт)": "Daily games (live scores)",
  "— раз в 1–5 минут": "— every 1–5 minutes",
  "Календарь на завтра": "Tomorrow's fixtures",
  "завтра — раз в час": "tomorrow — hourly",
  "— раз за сессию экрана": "— once per screen session",
  "Эмблемы клубов": "Club logos",
  "— закэшировать при старте приложения": "— cache at application startup",
  "Страница не загрузилась": "Page failed to load",
  "Проверка связи…": "Checking connection…",
  "сервер недоступен": "server unavailable",
  "источник": "provider",
  "источника": "providers",
  "источников": "providers",
  "проблемы с базой данных": "database error",
  "В ЭФИРЕ": "LIVE",
  "Клуб": "Club",
  "И": "P",
  "Н": "D",
  "В": "W",
  "П": "L",
  "О": "Pts",
  "блок": "blocked",
  "онлайн": "online",
  "ещё не запускался": "not run yet",
  "идёт": "running",
  "завершён": "done",
  "ожидание": "waiting",
  "с ошибками": "with errors",
  "пропущен": "skipped",
  "дополнено": "supplemented",
  "изменено": "modified",
  "Календарь и таблицы российских лиг; резервный источник в цепочке сбора.": "Fixtures and standings for Russian leagues; a fallback provider in the collection chain.",
  "Календарь и таблицы российских и зарубежных лиг; при блоке его подхватывает ESPN.": "Fixtures and standings for Russian and international leagues; ESPN takes over if blocked.",
  "Игры одной лиги за один день. Параметры league_id и date обязательны.": "Games for one league on one day. Both league_id and date are required.",
  "Одна игра по id вида <provider>:<sport>:<id>.": "One game by id in <provider>:<sport>:<id> format."
};

function t(message) {
  return lang === "ru" ? message : (UI_EN[message] ?? message);
}

// Grammatical forms for counts, including Russian fractional values.
const UI_COUNTS = {
  "games": {
    "ru": {
      "one": "игра",
      "few": "игры",
      "many": "игр",
      "other": "игры"
    },
    "en": {
      "one": "game",
      "other": "games"
    }
  },
  "savedGames": {
    "ru": {
      "one": "игра записана",
      "few": "игры записаны",
      "many": "игр записано",
      "other": "игры записаны"
    },
    "en": {
      "one": "game saved",
      "other": "games saved"
    }
  },
  "storedGames": {
    "ru": {
      "one": "матч в базе",
      "few": "матча в базе",
      "many": "матчей в базе",
      "other": "матча в базе"
    },
    "en": {
      "one": "game in database",
      "other": "games in database"
    }
  },
  "clubs": {
    "ru": {
      "one": "клуб",
      "few": "клуба",
      "many": "клубов",
      "other": "клуба"
    },
    "en": {
      "one": "club",
      "other": "clubs"
    }
  },
  "standingRows": {
    "ru": {
      "one": "строка таблиц",
      "few": "строки таблиц",
      "many": "строк таблиц",
      "other": "строки таблиц"
    },
    "en": {
      "one": "standings row",
      "other": "standings rows"
    }
  },
  "transfers": {
    "ru": {
      "one": "трансфер",
      "few": "трансфера",
      "many": "трансферов",
      "other": "трансфера"
    },
    "en": {
      "one": "transfer",
      "other": "transfers"
    }
  },
  "catalogLeagues": {
    "ru": {
      "one": "лига в каталоге",
      "few": "лиги в каталоге",
      "many": "лиг в каталоге",
      "other": "лиги в каталоге"
    },
    "en": {
      "one": "league in catalog",
      "other": "leagues in catalog"
    }
  },
  "warnings": {
    "ru": {
      "one": "предупреждение",
      "few": "предупреждения",
      "many": "предупреждений",
      "other": "предупреждения"
    },
    "en": {
      "one": "warning",
      "other": "warnings"
    }
  },
  "days": {
    "ru": {
      "one": "день",
      "few": "дня",
      "many": "дней",
      "other": "дня"
    },
    "en": {
      "one": "day",
      "other": "days"
    }
  },
  "providers": {
    "ru": {
      "one": "источник",
      "few": "источника",
      "many": "источников",
      "other": "источника"
    },
    "en": {
      "one": "provider",
      "other": "providers"
    }
  }
};

function countLabel(key, value) {
  const forms = UI_COUNTS[key][lang];
  const category = new Intl.PluralRules(locale()).select(value);
  return forms[category] ?? forms.other;
}

function fmtCount(key, value) {
  return new Intl.NumberFormat(locale()).format(value) + " " + countLabel(key, value);
}
