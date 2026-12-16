# sports-backend

Backend for a sports app. It **collects and stores** sports data — live scores,
fixtures, standings, match cards and club artwork — from public data sources,
and serves **ready-made data** to the frontend over a REST API. The frontend
only consumes finished payloads; all parsing, normalization and scheduling
happen here.

## Architecture

```
app/
  main.py            FastAPI app (lifespan inits DB + seeds leagues)
  config.py          Settings (env / .env)
  db.py              SQLite engine, session, schema init + league seeding
  collect.py         SourceResult -> DB rows (idempotent upsert)
  api/routes.py      REST API (read-only; never calls a provider)
  core/
    models.py        SQLAlchemy models: League, Club, ClubIdentity, Game, Standing
    leagues.py       League catalog (sport/slug ids, countries, flags)
    schemas.py       Pydantic response schemas (the shapes the frontend gets)
    sources/
      base.py        Source abstraction (SideRecord / GameRecord / SourceResult)
      sportsru.py    (stage 2) custom sports.ru page parser
```

Data flow: **Source.fetch() -> SourceResult -> collect.persist() -> SQLite -> API -> frontend.**

Providers are swappable behind the `Source` interface. The **sports.ru parser is
the first active source**; ESPN / Championat / MatchTV / KHL / NHL are kept as
future adapters under the same contract.

## Data model

- **League** — competition keyed by `sport/slug` (e.g. `soccer/rus.1`, `hockey/khl`).
- **Club** — canonical team; one **ClubIdentity** row per `(provider, provider_id)`
  so the same club from two sources is linked, artwork kept.
- **Game** — a match with two sides, live score, state (`pre` / `live` / `post`),
  winner, status text.
- **Standing** — one row of a league standings table per season.

## API

| Method | Path | Description |
|---|---|---|
| GET | `/health` | status, db ok, enabled providers |
| GET | `/leagues` | league catalog |
| GET | `/leagues/games?league_id=soccer/rus.1&date=2026-12-16` | games for a league on a day |
| GET | `/leagues/standings?league_id=soccer/rus.1&season=` | standings table |
| GET | `/clubs` | clubs (paginated) |
| GET | `/clubs/{club_id}` | one club |
| GET | `/games/{game_id}` | one match card |

Interactive docs at `/docs` when the server runs.

## Run

```bash
python -m venv .venv
.venv\Scripts\pip install -e ".[dev]"        # Windows
# or: pip install -e ".[dev]"

uvicorn app.main:app --reload                 # dev server on :8000
pytest                                        # tests
```

Database defaults to `./data/sports.db` (SQLite). Override with `SPORTS_DATABASE_URL`.

## Status

- **Stage 1 (done):** project scaffold, core models, league catalog, source
  abstraction, collector, REST API, tests.
- **Stage 2:** sports.ru page parser (custom).
- **Stage 3:** storage tuning + richer API (match cards, artwork).
- **Stage 4:** collection scheduler (live/scheduled/history cadence).
- **Stage 5:** future providers (ESPN / Championat / MatchTV / KHL / NHL).
