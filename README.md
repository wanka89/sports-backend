# sports-backend

Backend for a sports app. It **collects** sports data — live scores, fixtures,
standings, match cards and club artwork — from public sources, and serves
**ready-made JSON** to the frontend over a REST API. The frontend never calls
providers directly: all parsing, normalization, deduplication and scheduling
happen here.

```
Source.fetch() → SourceResult → collect.persist() → SQLite → REST API → frontend
                        ↑
      scheduler (live / scheduled / history) drives the collector on timers
```

## Providers

Five swappable parsers behind the same `Source` interface
(`app/core/sources/`):

| Provider | Data | Notes |
|---|---|---|
| **sports.ru** | fixtures + standings for Russian leagues (RPL, KHL) | JSON endpoints, season keys normalized to `2026/2027` |
| **championat.com** | fixtures + standings for the same Russian set | cookie `unity_pause_sso=1`, tournament ids resolved at runtime and cached 24h |
| **matchtv.ru** | fixtures + live scores for 5 leagues (`matchtv.*`: VHL, MHL, WHL, VTB, Ekstraclasa) | no standings — MatchTV's season registry 404s for these leagues |
| **premierleague.com** | FA Cup games (whole season grid: rounds, scores, penalty shootouts) | Pulselive site API, no auth; kickoff is London wall time → UTC; season payload cached; no standings (knockout) |
| **ESPN** | fixtures + standings for uncovered leagues (sco.1, eng.2, por.1, ned.1, tur.1, mlb, nfl, f1, ufc, atp, wta) **and** as fallback for the championat/premierleague sets | site.api.espn.com; Russian club/conference/status names localized at ingestion |

**Provider assignment** (`app/core/sources/assignment.py`): each league has
exactly one owner for games and one for standings, chosen as the first
available (enabled, unblocked) provider in the chain. A blocked (403/429 →
1h block) or runtime-disabled provider hands its leagues to the next in
chain — collection never breaks on a single bad provider.

**Club merging** (`app/collect.py`): clubs carry a canonical `sport/slug`
id; a side resolves through a chain — exact provider identity, the
cross-language **ClubAlias** table (one sport, one club per normalized
alias, so «ЦСКА» meets ESPN's "CSKA ..."), then the normalized name within
the sport (lowercase, ё→е, quotes/punctuation → spaces). New clubs
register their name variants as aliases; the same club from two sources is
one record, not two.

**Club languages & logos** (`app/core/club_lang.py`): feeds live in two
name worlds — championat/sportsru/matchtv write Russian, ESPN writes
English — and the API serves both (`?lang=ru`). Static dictionaries bridge
them: pre-generated snapshots in `app/data/` (football clubs from
OpenFootballBase-Data for RU/KZ/BLR; hockey clubs from Wikidata Q4498974)
plus the hand-kept `CLUB_RU` table. Lookups are sport-aware («Торпедо» is
FC Torpedo Moscow in soccer, HK Torpedo in hockey); namesakes resolve by
Wikipedia popularity («Зенит» → Zenit Saint Petersburg). After every
collection pass an idempotent enrich step renames Russian canonical names
to English (keeping the Russian in `name_ru`, registering both variants as
merge aliases), fills missing Russian names, and fills missing logos.
Names the dictionaries miss get an honest machine transliteration
(«Спартак» → "Spartak", marked as approximate by its alias source); club
ids never change.

## Data model

- **League** — competition keyed by `sport/slug` (e.g. `soccer/rus.1`,
  `hockey/khl`). 29 leagues in the built-in catalog; all names in Russian.
- **Club** — canonical team keyed `sport/slug` (e.g. `soccer/arsenal`);
  English canonical `name` + Russian `name_ru`; one **ClubIdentity** row per
  `(provider, provider_id)`; **ClubAlias** rows link every name variant
  (RU/EN, transliterated) to the club so cross-source and cross-language
  feeds merge.
- **Game** — a match with two sides; state `pre` / `live` / `post`; scores
  only for non-`pre`, status text (period/minute) only for `live`. Times are
  UTC epoch milliseconds (`start_ms` / `end_ms`).
- **Standing** — one row of a league standings table per season
  (delete-and-insert per `(league_id, season)`).
- Game ids are `<provider>:<sport>:<provider id>` (e.g.
  `championat:hockey:4242`).

Also: **SourceState** (per-provider rate limiting / block window),
**AppSetting** (runtime settings), **Subscription** (frontend league
registrations).

## API

Read-only public routes (never call providers):

| Method | Path | Description |
|---|---|---|
| GET | `/health` | status, db ok, providers |
| GET | `/leagues` | league catalog |
| GET | `/leagues/games?league_id=soccer/rus.1&date=2026-12-16` | games for a league on a day |
| GET | `/games/day?date=2026-12-16` | all games for a day, every league |
| GET | `/leagues/standings?league_id=hockey/khl&season=` | standings (empty season = latest) |
| GET | `/clubs` | clubs (paginated) |
| GET | `/clubs/{club_id}` | one club |
| GET | `/games/{game_id}` | one match card |

Admin & frontend integration:

| Method | Path | Description |
|---|---|---|
| GET | `/admin/status` | dashboard payload for the web UI |
| GET/PUT | `/admin/settings` | runtime settings: collection scope, provider flags, retention |
| POST | `/admin/collect` | manual collection run |
| GET/PUT | `/frontend/subscriptions` | frontend registers the leagues it needs (full replace; unknown ids → 400) |

Interactive docs at `/docs`. CORS is open to all (the frontend is a separate
app); the web UI under `app/static/` is mounted at `/` **last**, so API
routes always win.

## Scheduler & runtime control

| Pass | Interval | What it does |
|---|---|---|
| `live` | 60 s | today's games — live scores and status of ongoing matches |
| `scheduled` | 30 min | today + tomorrow + standings refresh |
| `history` | 6 h | yesterday — final scores of finished games, then purge |

Runtime settings (stored in DB, editable via `/admin/settings` or the web
UI): collection scope (`collect_games` / `collect_standings` /
`collect_clubs`), per-provider on/off flags, `frontend_only` (collect just
the subscribed leagues; empty subscriptions = collect nothing), and
`retention_days` (default 14; the history pass deletes older games).

Politeness: 5 s minimum gap between provider calls, 403/429 → block that
provider for 1 hour (others keep working), 4 MB response cap.

## Web UI

A no-build vanilla SPA at `app/static/` (`index.html` + `style.css` +
`app.js` + `i18n.js`), bilingual (Russian/English), dark graphite theme with amber accent (`#f59e0b`),
six views: **Overview** (DB stats, providers, scheduler), **Collect**
(manual run + results), **Game calendar** (day strip ±7, games grouped by
sport, live first), **Standings**, **Settings** (runtime toggles),
**API** (endpoint docs + frontend integration guide). Responsive down to
phone widths (390px): sidebar becomes a header, the grid collapses, wide
standings scroll horizontally.

The RU/EN switch changes the interface and API data together, including
navigation, settings, documentation, calendar dates and status messages.
English is the default; the choice persists in localStorage["sports-lang"]
when browser storage is available. Calendar day boundaries remain UTC.
Static UI messages live in app/static/i18n.js; provider data uses the existing
?lang=ru / ?lang=en API. New renders abort pending read requests so stale
responses cannot restore the previous language. Counters use CLDR plural rules
for Russian and English, including zero, teens and compound numbers.
Live status text, conferences and divisions are translated at the API boundary
regardless of which provider supplied them.

The supplemental club dictionary in app/data/club_names_extra.json records
sport-specific bilingual names and their source websites. It covers the observed
name gaps and all 32 NFL teams. Collection upgrades earlier generated
English names when a reviewed name becomes available, preserving ids and aliases;
custom English names are left intact. Provider identities use sport-qualified
team ids (for example espn + hockey:1), preventing equal numeric ids in NHL,
NBA and NFL from mixing club names. Legacy ids are adopted lazily within their
own sport; no database reset is required.

## Data sourcing & attribution

Live data comes from the providers listed above. Static name/logo data is
pre-generated into `app/data/` (committed, refreshed offline by scripts):

| File | Source | Terms |
|---|---|---|
| `club_names_football.json` | [OpenFootballBase-Data](https://github.com/florentfougeres/OpenFootballBase-Data) club slice (RU/KZ/BLR): EN + RU names, Commons logos | club data derived from Wikidata (CC0); repo text CC BY-SA 4.0 — attribution kept in the snapshot |
| `club_names_hockey.json` | Wikidata Q4498974 (ice hockey club): ru/en labels + logo images | Wikidata data CC0; logos via Wikimedia Commons (per-file terms) |
| `CLUB_RU` (`espn_localize.py`) | hand-kept ESPN translation table | — |

Two Ekstraklasa newcomers («Мотор», «Вечиста Краков») have no emblem on
any provider CDN; their logo URLs come from TheSportsDB's free tier (free
key, non-commercial use — attribution per their terms) and live in the
curated `_EXTRA_LOGOS` map, so championat's own emblem takes over once it
has one.

## Run & test

```bash
python -m venv .venv
.venv\Scripts\pip install -e ".[dev]"        # Windows
# or: pip install -e ".[dev]"

.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000   # dev server
.venv\Scripts\python.exe -m pytest tests/ -q                    # tests
.venv\Scripts\python.exe -m ruff check app tests                # linter
```

Database defaults to `./data/sports.db` (SQLite, disposable; overridden with
`SPORTS_DATABASE_URL`). Other settings — env / `.env` with the `SPORTS_`
prefix (see `app/config.py`): provider list, poll intervals, politeness
limits. **Schema changes need a manual DB delete** — `create_all` does not
`ALTER TABLE`.