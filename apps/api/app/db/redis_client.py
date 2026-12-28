from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Mapping
from typing import Any

import redis.asyncio as redis_async
from fastapi import HTTPException, status
from pydantic import BaseModel
from redis.exceptions import RedisError

from app.core.config import settings

logger = logging.getLogger(__name__)

CACHE_KEY_PREFIX = "ftm:verdict:"
DEFAULT_CACHE_TTL_SECONDS = 86400

_redis_client: redis_async.Redis | None = None


async def init_redis() -> None:
    """Initialize async Redis client without crashing startup if unreachable."""
    global _redis_client
    if not settings.redis_url.strip():
        logger.warning("REDIS_URL is not set; Redis will remain disconnected.")
        _redis_client = None
        return

    try:
        _redis_client = redis_async.from_url(
            settings.redis_url,
            encoding="utf-8",
            decode_responses=True,
            socket_connect_timeout=3,
            socket_timeout=3,
        )
        await asyncio.wait_for(_redis_client.ping(), timeout=2.0)
        logger.info("Connected to Redis.")
    except (RedisError, TimeoutError, OSError, ValueError) as exc:
        logger.warning("Redis unavailable during startup (%s); continuing disconnected.", exc)


async def close_redis() -> None:
    """Close the async Redis client cleanly on shutdown."""
    global _redis_client
    if _redis_client is not None:
        await _redis_client.aclose()
    _redis_client = None


async def ping_redis(timeout_seconds: float = 1.5) -> bool:
    """Return True if Redis responds to PING within timeout, else False."""
    if _redis_client is None:
        return False
    try:
        result = await asyncio.wait_for(_redis_client.ping(), timeout=timeout_seconds)
        return bool(result)
    except (RedisError, TimeoutError, OSError):
        return False


def get_redis_client() -> redis_async.Redis:
    """Return active async Redis client or fail explicitly with HTTP 503."""
    if _redis_client is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Redis connection is not initialized.",
        )
    return _redis_client


def build_verdict_cache_key(scenario_hash: str) -> str:
    """Return canonical Redis key for cached scenario verdicts."""
    return f"{CACHE_KEY_PREFIX}{scenario_hash}"


def compute_scenario_hash(
    baseline: Mapping[str, Any] | BaseModel,
    overrides: Mapping[str, Any] | BaseModel,
) -> str:
    """Compute deterministic SHA-256 over canonically sorted {baseline, overrides} JSON."""
    baseline_data = (
        baseline.model_dump(mode="json") if isinstance(baseline, BaseModel) else dict(baseline)
    )
    overrides_data = (
        overrides.model_dump(mode="json") if isinstance(overrides, BaseModel) else dict(overrides)
    )
    canonical = json.dumps(
        {"baseline": baseline_data, "overrides": overrides_data},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def get_cached_verdicts(
    scenario_hash: str,
    client: redis_async.Redis | None = None,
) -> dict[str, Any] | None:
    """Fetch cached verdicts JSON from Redis or raise HTTP 503 on failure."""
    redis_conn = client if client is not None else get_redis_client()
    key = build_verdict_cache_key(scenario_hash)
    try:
        raw = await redis_conn.get(key)
    except (RedisError, OSError, TimeoutError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Redis service is unavailable.",
        ) from exc

    if raw is None:
        return None
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        return None
    return parsed


async def set_cached_verdicts(
    scenario_hash: str,
    payload: Mapping[str, Any] | BaseModel,
    ttl_seconds: int = DEFAULT_CACHE_TTL_SECONDS,
    client: redis_async.Redis | None = None,
) -> None:
    """Store serialized verdicts JSON in Redis under ftm:verdict:{hash} with TTL."""
    redis_conn = client if client is not None else get_redis_client()
    key = build_verdict_cache_key(scenario_hash)
    data = payload.model_dump(mode="json") if isinstance(payload, BaseModel) else dict(payload)
    serialized = json.dumps(data, sort_keys=True, separators=(",", ":"))
    try:
        await redis_conn.set(key, serialized, ex=ttl_seconds)
    except (RedisError, OSError, TimeoutError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Redis service is unavailable.",
        ) from exc
