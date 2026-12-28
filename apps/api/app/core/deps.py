from __future__ import annotations

from typing import Annotated

from fastapi import Header, HTTPException, status

from app.db.mongo import (
    BaselineRepository,
    BranchRepository,
    MongoBaselineRepository,
    MongoBranchRepository,
    ping_mongo,
)
from app.db.redis_client import ping_redis

DEFAULT_DEV_USER_ID = "demo-user"


def get_current_user_id(
    x_user_id: Annotated[str | None, Header(alias="X-User-Id")] = None,
) -> str:
    """Resolve user scope from X-User-Id header, defaulting to demo-user in local dev."""
    if x_user_id is None:
        return DEFAULT_DEV_USER_ID
    cleaned = x_user_id.strip()
    if not cleaned:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="X-User-Id header must not be empty.",
        )
    return cleaned


def get_baseline_repository() -> BaselineRepository:
    """Provide the baseline repository backed by MongoDB."""
    return MongoBaselineRepository()


def get_branch_repository() -> BranchRepository:
    """Provide the scenario branch repository backed by MongoDB."""
    return MongoBranchRepository()


async def check_mongo_connected() -> bool:
    """Health dependency checking live MongoDB connectivity."""
    return await ping_mongo()


async def check_redis_connected() -> bool:
    """Health dependency checking live Redis connectivity."""
    return await ping_redis()
