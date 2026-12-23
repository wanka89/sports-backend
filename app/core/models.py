"""SQLAlchemy 2.0 models for the sports backend.

The shapes mirror the Android app's core model (Game / Side / League) but are
normalised for storage: clubs are canonical entities with one row per
provider-specific identity, so the same club coming from ESPN, Championat or
sports.ru collapses to a single record with artwork.
"""
from __future__ import annotations

import datetime as dt

from sqlalchemy import Boolean, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# Game lifecycle, same three states the frontend already understands.
PRE = "pre"   # scheduled, not started
LIVE = "live"  # in progress
POST = "post"  # finished


class Base(DeclarativeBase):
    pass


def _now_ms() -> int:
    return int(dt.datetime.now(dt.UTC).timestamp() * 1000)


class League(Base):
    """A competition, keyed by a stable ``sport/slug`` id (e.g. ``soccer/rus.1``)."""

    __tablename__ = "leagues"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String)            # Russian (catalog canonical)
    name_en: Mapped[str | None] = mapped_column(String, nullable=True)  # English name
    sport: Mapped[str] = mapped_column(String)          # soccer, hockey, basketball, ...
    group: Mapped[str] = mapped_column(String, default="")
    country: Mapped[str | None] = mapped_column(String, nullable=True)  # comma-separated ISO-2 list; None = global
    on_by_default: Mapped[bool] = mapped_column(Boolean, default=False)
    home_first: Mapped[bool] = mapped_column(Boolean, default=True)
    event: Mapped[bool] = mapped_column(Boolean, default=False)  # no teams: F1, UFC, tennis
    source_hint: Mapped[str | None] = mapped_column(String, nullable=True)

    games: Mapped[list[Game]] = relationship(back_populates="league")


class Club(Base):
    """A canonical team / fighter / nation, keyed ``sport/slug`` (stage 20a).

    The id is derived from the club's slugified name and never changes after
    creation, so renaming a club later does not reissue its key. ``name`` holds
    the English canonical name when the source supplies one; clubs from the
    Russian feeds carry their Russian name until the language-data enrichment
    fills in English. ``name_ru`` is the Russian translation (ESPN via CLUB_RU,
    later via the language snapshots).
    """

    __tablename__ = "clubs"

    id: Mapped[str] = mapped_column(String, primary_key=True)   # sport/slug, e.g. soccer/arsenal
    name: Mapped[str] = mapped_column(String)            # canonical English when known (RU feeds: Russian until enriched)
    name_ru: Mapped[str | None] = mapped_column(String, nullable=True)  # Russian translation
    short_name: Mapped[str | None] = mapped_column(String, nullable=True)
    sport: Mapped[str] = mapped_column(String, default="")  # merge scope: soccer/hockey/basketball/...
    logo_url: Mapped[str | None] = mapped_column(String, nullable=True)
    updated_ms: Mapped[int] = mapped_column(Integer, default=_now_ms)

    identities: Mapped[list[ClubIdentity]] = relationship(
        back_populates="club", cascade="all, delete-orphan"
    )
    aliases: Mapped[list[ClubAlias]] = relationship(
        back_populates="club", cascade="all, delete-orphan"
    )


class ClubAlias(Base):
    """One name variant of a club — the cross-language / cross-provider bridge.

    Within one sport a normalised alias points at exactly one club (unique
    ``(sport, alias)`` — first writer wins), so a Russian-feed «ЦСКА» and an
    ESPN "HC CSKA Moscow" variant land on the same record instead of forking
    a duplicate. ``lang`` records which language the variant is in when known;
    ``source`` is the provider whose feed supplied it.
    """

    __tablename__ = "club_aliases"
    __table_args__ = (UniqueConstraint("sport", "alias", name="uq_sport_alias"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sport: Mapped[str] = mapped_column(String)
    alias: Mapped[str] = mapped_column(String)          # normalised name variant
    club_id: Mapped[str] = mapped_column(ForeignKey("clubs.id", ondelete="cascade"))
    lang: Mapped[str | None] = mapped_column(String, nullable=True)  # ru / en when known
    source: Mapped[str] = mapped_column(String)         # provider that supplied the variant

    club: Mapped[Club] = relationship(back_populates="aliases")


class ClubIdentity(Base):
    """One source's view of a club: its id and the name the feed writes it as."""

    __tablename__ = "club_identities"
    __table_args__ = (UniqueConstraint("provider", "provider_id", name="uq_provider_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    club_id: Mapped[str] = mapped_column(ForeignKey("clubs.id", ondelete="cascade"))
    provider: Mapped[str] = mapped_column(String)  # espn, championat, sportsru, matchtv, ...
    provider_id: Mapped[str] = mapped_column(String)
    provider_name: Mapped[str | None] = mapped_column(String, nullable=True)
    logo_url: Mapped[str | None] = mapped_column(String, nullable=True)

    club: Mapped[Club] = relationship(back_populates="identities")


class Game(Base):
    """A match / session / fight card, with its two sides and live score."""

    __tablename__ = "games"

    id: Mapped[str] = mapped_column(String, primary_key=True)  # namespaced source id
    league_id: Mapped[str] = mapped_column(ForeignKey("leagues.id"))
    source: Mapped[str] = mapped_column(String)  # which provider produced this row
    start_ms: Mapped[int] = mapped_column(Integer)  # UTC epoch millis
    end_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    state: Mapped[str] = mapped_column(String)  # pre / live / post
    status_text: Mapped[str | None] = mapped_column(String, nullable=True)
    title: Mapped[str] = mapped_column(String)
    all_day: Mapped[bool] = mapped_column(Boolean, default=False)
    time_valid: Mapped[bool] = mapped_column(Boolean, default=True)

    home_club_id: Mapped[str | None] = mapped_column(ForeignKey("clubs.id"), nullable=True)
    away_club_id: Mapped[str | None] = mapped_column(ForeignKey("clubs.id"), nullable=True)
    home_score: Mapped[str | None] = mapped_column(String, nullable=True)
    away_score: Mapped[str | None] = mapped_column(String, nullable=True)
    winner: Mapped[str | None] = mapped_column(String, nullable=True)  # home / away / None
    updated_ms: Mapped[int] = mapped_column(Integer, default=_now_ms)

    league: Mapped[League] = relationship(back_populates="games")


class Standing(Base):
    """One row of a league standings table for a season.

    Stage 24: a league may carry several tables (tennis singles/doubles
    rankings, future race tables), so a row is keyed by
    ``(league_id, season, table_key, club_id)``. ``table_key`` is ``""`` for
    classic one-table leagues; ``previous_position`` carries ranking movement
    (a ranking row has no played/won/lost, just position + points).
    """

    __tablename__ = "standings"
    __table_args__ = (
        UniqueConstraint("league_id", "season", "table_key", "club_id", name="uq_stand_row"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    league_id: Mapped[str] = mapped_column(ForeignKey("leagues.id"))
    season: Mapped[str] = mapped_column(String)
    club_id: Mapped[str] = mapped_column(ForeignKey("clubs.id"))
    table_key: Mapped[str] = mapped_column(String(32), default="", server_default="")
    position: Mapped[int] = mapped_column(Integer)
    played: Mapped[int] = mapped_column(Integer, default=0)
    won: Mapped[int] = mapped_column(Integer, default=0)
    drawn: Mapped[int] = mapped_column(Integer, default=0)
    lost: Mapped[int] = mapped_column(Integer, default=0)
    points: Mapped[int] = mapped_column(Integer, default=0)
    goals_for: Mapped[int | None] = mapped_column(Integer, nullable=True)
    goals_against: Mapped[int | None] = mapped_column(Integer, nullable=True)
    conference: Mapped[str | None] = mapped_column(String, nullable=True)  # hockey: Запад/Восток
    division: Mapped[str | None] = mapped_column(String, nullable=True)    # hockey: division name
    division_rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    previous_position: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_ms: Mapped[int] = mapped_column(Integer, default=_now_ms)


class Transfer(Base):
    """One football transfer move (stage 32).

    A news-style feed row, not a match: keyed by the provider-namespaced id so
    repeated passes upsert instead of duplicating. ``league_id`` is nullable —
    sports.ru transfer nodes carry no tournament, so rows collected via the
    global feed have no league; league-filtered fetches stamp the catalog id.
    Club names are stored as the provider writes them (no club resolution:
    transfers mention far more clubs than the catalog cares to canonicalise).
    """

    __tablename__ = "transfers"

    id: Mapped[str] = mapped_column(String, primary_key=True)  # namespaced source id
    source: Mapped[str] = mapped_column(String)
    type: Mapped[str] = mapped_column(String)  # TRANSFER / LOAN / FREE_TRANSFER / ...
    date_ms: Mapped[int] = mapped_column(Integer)  # move date, UTC epoch millis
    player_id: Mapped[str | None] = mapped_column(String, nullable=True)
    player_name: Mapped[str] = mapped_column(String)
    age: Mapped[int | None] = mapped_column(Integer, nullable=True)
    team_from_id: Mapped[str | None] = mapped_column(String, nullable=True)
    team_from_name: Mapped[str | None] = mapped_column(String, nullable=True)
    team_to_id: Mapped[str | None] = mapped_column(String, nullable=True)
    team_to_name: Mapped[str | None] = mapped_column(String, nullable=True)
    value_amount: Mapped[int | None] = mapped_column(Integer, nullable=True)
    value_currency: Mapped[str | None] = mapped_column(String, nullable=True)
    league_id: Mapped[str | None] = mapped_column(String, nullable=True)  # catalog id or None (global feed)
    collected_at_ms: Mapped[int] = mapped_column(Integer, default=_now_ms)


class SourceState(Base):
    """Bookkeeping per source: last success, backoff, etc."""

    __tablename__ = "source_state"

    provider: Mapped[str] = mapped_column(String, primary_key=True)
    last_ok_ms: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    blocked_until_ms: Mapped[int] = mapped_column(Integer, default=0)


class AppSetting(Base):
    """Runtime-editable settings (key/value), layered over the .env defaults.

    Holds the collection scope ("only fetch what is asked for"), per-provider
    on/off toggles ("provider:<name>") and the history retention window
    ("retention_days").
    """

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[str] = mapped_column(String)


class Subscription(Base):
    """A league the frontend says it needs.

    The frontend registers its list via ``PUT /frontend/subscriptions``; while
    the runtime ``frontend_only`` scope is on, the collector fetches nothing
    except these leagues — the backend works only for the people asking.
    """

    __tablename__ = "subscriptions"

    league_id: Mapped[str] = mapped_column(String, primary_key=True)
    updated_ms: Mapped[int] = mapped_column(Integer, default=_now_ms)
