"""FastAPI application entrypoint."""
from __future__ import annotations

import asyncio
import contextlib
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api.admin import router as admin_router
from app.api.frontend import router as frontend_router
from app.api.routes import router
from app.config import get_settings
from app.db import init_db
from app.services.scheduler import CollectionScheduler


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    task = None
    if get_settings().scheduler_enabled:
        task = asyncio.create_task(CollectionScheduler().run(), name="collection-scheduler")
    yield
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


app = FastAPI(
    title="Sports Backend",
    description="Aggregates sports data from public sources and serves ready-made data to the frontend.",
    version="0.1.0",
    lifespan=lifespan,
)
# The frontend is a separate app on another origin; every route here is
# read-only JSON (or an explicit admin trigger), so CORS is opened fully.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(router)
app.include_router(admin_router)
app.include_router(frontend_router)

# The server web UI lives in app/static and is served by this same process;
# mounted last so the API routes above always win.
STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="ui")
