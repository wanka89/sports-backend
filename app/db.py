"""Database engine and session helpers."""
from __future__ import annotations

import pathlib

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import get_settings
from app.core import models

_engine = None
_SessionLocal = None


def _ensure_parent(url: str) -> None:
    # sqlite:///./data/sports.db -> make sure ./data exists
    if url.startswith("sqlite:///"):
        path = url.removeprefix("sqlite:///")
        parent = pathlib.Path(path).parent
        if parent and str(parent) not in ("", "."):
            parent.mkdir(parents=True, exist_ok=True)


def get_engine():
    global _engine
    if _engine is None:
        settings = get_settings()
        _ensure_parent(settings.database_url)
        _engine = create_engine(
            settings.database_url,
            connect_args={"check_same_thread": False}
            if settings.database_url.startswith("sqlite")
            else {},
            future=True,
        )
    return _engine


def init_db() -> None:
    """Create all tables and seed the league catalog. Idempotent."""
    models.Base.metadata.create_all(bind=get_engine())
    _seed_leagues()


def _seed_leagues() -> None:
    from app.core.leagues import CATALOG

    session = get_session()
    try:
        for lg in CATALOG.all:
            existing = session.get(models.League, lg.id)
            if existing is None:
                session.add(
                    models.League(
                        id=lg.id,
                        name=lg.name,
                        name_en=lg.name_en,
                        sport=lg.sport,
                        group=lg.group,
                        country=",".join(sorted(lg.countries)) if lg.countries is not None else None,
                        on_by_default=lg.on_by_default,
                        home_first=lg.home_first,
                        event=lg.event,
                        source_hint=lg.source_hint,
                    )
                )
            else:
                # catalog metadata may change (renames in stage 12, sport
                # fixes like baseball/mlb) — the DB copy follows, ids never
                # change; create_all does not ALTER existing rows
                if existing.name != lg.name:
                    existing.name = lg.name
                if existing.name_en != lg.name_en:
                    existing.name_en = lg.name_en
                if existing.sport != lg.sport:
                    existing.sport = lg.sport
                if existing.group != lg.group:
                    existing.group = lg.group
        session.commit()
    finally:
        session.close()


def get_session():
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(bind=get_engine(), autoflush=False, expire_on_commit=False)
    return _SessionLocal()
