"""FastAPI application entrypoint."""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.admin import router as admin_router
from app.api.routes import router
from app.db import init_db


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    # Scheduler wiring lands in a later stage; for now just ensure the DB exists.
    yield


app = FastAPI(
    title="Sports Backend",
    description="Aggregates sports data from public sources and serves ready-made data to the frontend.",
    version="0.1.0",
    lifespan=lifespan,
)
app.include_router(router)
app.include_router(admin_router)
