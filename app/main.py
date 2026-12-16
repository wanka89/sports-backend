"""FastAPI application entrypoint."""
from __future__ import annotations

import asyncio
import contextlib
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.admin import router as admin_router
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
app.include_router(router)
app.include_router(admin_router)
