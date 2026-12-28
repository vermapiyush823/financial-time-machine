from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import settings
from app.core.deps import check_mongo_connected, check_redis_connected
from app.db.mongo import close_mongo, init_mongo
from app.db.redis_client import close_redis, init_redis
from app.routes import baseline, branches
from app.schemas.contracts import HealthResponse


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Manage async MongoDB and Redis lifecycle cleanly without crashing startup."""
    await asyncio.gather(init_mongo(), init_redis())
    try:
        yield
    finally:
        await asyncio.gather(close_mongo(), close_redis())


app = FastAPI(
    title="What-If Financial Time Machine API",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(baseline.router)
app.include_router(branches.router)


@app.get("/health", response_model=HealthResponse)
async def health_check(
    mongo_ok: Annotated[bool, Depends(check_mongo_connected)],
    redis_ok: Annotated[bool, Depends(check_redis_connected)],
) -> HealthResponse:
    """Return service and datastore health status."""
    return HealthResponse(
        status="ok",
        service="ftm-api",
        mongo="connected" if mongo_ok else "disconnected",
        redis="connected" if redis_ok else "disconnected",
    )
