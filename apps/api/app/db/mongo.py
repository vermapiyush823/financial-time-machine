from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Protocol

from bson import ObjectId
from fastapi import HTTPException, status
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorCollection, AsyncIOMotorDatabase
from pymongo import ASCENDING, DESCENDING, ReturnDocument
from pymongo.errors import PyMongoError

from app.core.config import settings
from app.schemas.contracts import (
    AgentVerdicts,
    BaselineProfileIn,
    BaselineProfileOut,
    GroundTruthReport,
    ScenarioBranchOut,
    ScenarioOverrides,
)

logger = logging.getLogger(__name__)

_client: AsyncIOMotorClient[dict[str, Any]] | None = None
_db: AsyncIOMotorDatabase[dict[str, Any]] | None = None


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _doc_to_baseline(doc: Mapping[str, Any]) -> BaselineProfileOut:
    return BaselineProfileOut(
        id=str(doc["_id"]),
        userId=doc["userId"],
        financialYear=doc["financialYear"],
        taxRegime=doc["taxRegime"],
        income=doc["income"],
        expenses=doc["expenses"],
        assets=doc["assets"],
        updatedAt=_ensure_utc(doc["updatedAt"]),
    )


def _doc_to_branch(doc: Mapping[str, Any]) -> ScenarioBranchOut:
    parent_id = doc.get("parentBranchId")
    return ScenarioBranchOut(
        id=str(doc["_id"]),
        userId=doc["userId"],
        baselineId=str(doc["baselineId"]),
        parentBranchId=str(parent_id) if parent_id is not None else None,
        title=doc["title"],
        scenarioHash=doc["scenarioHash"],
        overrides=ScenarioOverrides.model_validate(doc["overrides"]),
        groundTruth=GroundTruthReport.model_validate(doc["groundTruth"]),
        agentVerdicts=AgentVerdicts.model_validate(doc.get("agentVerdicts") or {}),
        createdAt=_ensure_utc(doc["createdAt"]),
    )


async def ensure_indexes() -> None:
    """Create required MongoDB indexes for baselines and scenario branches."""
    if _db is None:
        return
    await _db["baseline_profiles"].create_index(
        [("userId", ASCENDING)],
        unique=True,
        name="uniq_baseline_user_id",
    )
    await _db["scenario_branches"].create_index(
        [("userId", ASCENDING), ("createdAt", DESCENDING)],
        name="idx_branches_user_created_at",
    )
    await _db["scenario_branches"].create_index(
        [("userId", ASCENDING), ("scenarioHash", ASCENDING)],
        name="idx_branches_user_scenario_hash",
    )


async def init_mongo() -> None:
    """Initialize Motor client and ensure indexes without crashing startup if offline."""
    global _client, _db
    if not settings.mongodb_uri.strip():
        logger.warning("MONGODB_URI is not set; MongoDB will remain disconnected.")
        _client = None
        _db = None
        return

    try:
        _client = AsyncIOMotorClient(
            settings.mongodb_uri,
            serverSelectionTimeoutMS=5000,
            connectTimeoutMS=5000,
            socketTimeoutMS=5000,
            tz_aware=True,
        )
        _db = _client[settings.mongodb_db_name]
        await asyncio.wait_for(ensure_indexes(), timeout=5.0)
        logger.info("Connected to MongoDB database '%s'.", settings.mongodb_db_name)
    except (PyMongoError, TimeoutError, OSError, ValueError) as exc:
        logger.warning("MongoDB unavailable during startup (%s); continuing disconnected.", exc)


async def close_mongo() -> None:
    """Close the Motor client cleanly on shutdown."""
    global _client, _db
    if _client is not None:
        _client.close()
    _client = None
    _db = None


async def ping_mongo(timeout_seconds: float = 1.5) -> bool:
    """Return True if MongoDB responds to ping within timeout, else False."""
    if _client is None:
        return False
    try:
        await asyncio.wait_for(_client.admin.command("ping"), timeout=timeout_seconds)
        return True
    except (PyMongoError, TimeoutError, OSError):
        return False


def get_database() -> AsyncIOMotorDatabase[dict[str, Any]]:
    """Return active MongoDB database or fail explicitly with HTTP 503."""
    if _db is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="MongoDB connection is not initialized.",
        )
    return _db


def get_baseline_profiles_collection() -> AsyncIOMotorCollection[dict[str, Any]]:
    return get_database()["baseline_profiles"]


def get_scenario_branches_collection() -> AsyncIOMotorCollection[dict[str, Any]]:
    return get_database()["scenario_branches"]


def get_finance_doc_chunks_collection() -> AsyncIOMotorCollection[dict[str, Any]]:
    return get_database()["finance_doc_chunks"]


class BaselineRepository(Protocol):
    """Repository interface for user-scoped baseline profiles."""

    async def get_by_user(self, user_id: str) -> BaselineProfileOut | None: ...

    async def upsert(self, user_id: str, profile: BaselineProfileIn) -> BaselineProfileOut: ...


class BranchRepository(Protocol):
    """Repository interface for user-scoped Git-style scenario branches."""

    async def list_by_user(self, user_id: str) -> list[ScenarioBranchOut]: ...

    async def get_by_id(self, user_id: str, branch_id: str) -> ScenarioBranchOut | None: ...

    async def create(
        self,
        *,
        user_id: str,
        baseline_id: str,
        parent_branch_id: str | None,
        title: str,
        scenario_hash: str,
        overrides: ScenarioOverrides,
        ground_truth: GroundTruthReport,
        agent_verdicts: AgentVerdicts | None = None,
    ) -> ScenarioBranchOut: ...

    async def delete(self, user_id: str, branch_id: str) -> bool: ...


class MongoBaselineRepository:
    """Async MongoDB repository for baseline_profiles."""

    def __init__(self, collection: AsyncIOMotorCollection[dict[str, Any]] | None = None) -> None:
        self._collection = (
            collection if collection is not None else get_baseline_profiles_collection()
        )

    async def get_by_user(self, user_id: str) -> BaselineProfileOut | None:
        try:
            doc = await self._collection.find_one({"userId": user_id})
        except (PyMongoError, TimeoutError, OSError) as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="MongoDB service is unavailable.",
            ) from exc
        if doc is None:
            return None
        return _doc_to_baseline(doc)

    async def upsert(self, user_id: str, profile: BaselineProfileIn) -> BaselineProfileOut:
        now = datetime.now(UTC)
        payload = {
            **profile.model_dump(mode="json"),
            "userId": user_id,
            "updatedAt": now,
        }
        try:
            doc = await self._collection.find_one_and_update(
                {"userId": user_id},
                {"$set": payload},
                upsert=True,
                return_document=ReturnDocument.AFTER,
            )
        except (PyMongoError, TimeoutError, OSError) as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="MongoDB service is unavailable.",
            ) from exc
        if doc is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Failed to persist baseline profile.",
            )
        return _doc_to_baseline(doc)


class MongoBranchRepository:
    """Async MongoDB repository for scenario_branches."""

    def __init__(self, collection: AsyncIOMotorCollection[dict[str, Any]] | None = None) -> None:
        self._collection = (
            collection if collection is not None else get_scenario_branches_collection()
        )

    async def list_by_user(self, user_id: str) -> list[ScenarioBranchOut]:
        try:
            cursor = self._collection.find({"userId": user_id}).sort(
                [("createdAt", DESCENDING), ("_id", DESCENDING)]
            )
            docs = await cursor.to_list(length=None)
        except (PyMongoError, TimeoutError, OSError) as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="MongoDB service is unavailable.",
            ) from exc
        return [_doc_to_branch(doc) for doc in docs]

    async def get_by_id(self, user_id: str, branch_id: str) -> ScenarioBranchOut | None:
        if not ObjectId.is_valid(branch_id):
            return None
        try:
            doc = await self._collection.find_one(
                {"_id": ObjectId(branch_id), "userId": user_id}
            )
        except (PyMongoError, TimeoutError, OSError) as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="MongoDB service is unavailable.",
            ) from exc
        if doc is None:
            return None
        return _doc_to_branch(doc)

    async def create(
        self,
        *,
        user_id: str,
        baseline_id: str,
        parent_branch_id: str | None,
        title: str,
        scenario_hash: str,
        overrides: ScenarioOverrides,
        ground_truth: GroundTruthReport,
        agent_verdicts: AgentVerdicts | None = None,
    ) -> ScenarioBranchOut:
        created_at = datetime.now(UTC)
        verdicts = agent_verdicts or AgentVerdicts()
        doc: dict[str, Any] = {
            "userId": user_id,
            "baselineId": ObjectId(baseline_id) if ObjectId.is_valid(baseline_id) else baseline_id,
            "parentBranchId": (
                ObjectId(parent_branch_id)
                if parent_branch_id is not None and ObjectId.is_valid(parent_branch_id)
                else parent_branch_id
            ),
            "title": title,
            "scenarioHash": scenario_hash,
            "overrides": overrides.model_dump(mode="json"),
            "groundTruth": ground_truth.model_dump(mode="json"),
            "agentVerdicts": verdicts.model_dump(mode="json"),
            "createdAt": created_at,
        }
        try:
            result = await self._collection.insert_one(doc)
        except (PyMongoError, TimeoutError, OSError) as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="MongoDB service is unavailable.",
            ) from exc
        doc["_id"] = result.inserted_id
        return _doc_to_branch(doc)

    async def delete(self, user_id: str, branch_id: str) -> bool:
        if not ObjectId.is_valid(branch_id):
            return False
        try:
            result = await self._collection.delete_one(
                {"_id": ObjectId(branch_id), "userId": user_id}
            )
        except (PyMongoError, TimeoutError, OSError) as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="MongoDB service is unavailable.",
            ) from exc
        return result.deleted_count > 0
