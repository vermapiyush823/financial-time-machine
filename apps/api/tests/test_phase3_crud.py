from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import HTTPException
from redis.exceptions import RedisError

from app.core.deps import get_baseline_repository, get_branch_repository
from app.db import mongo as mongo_module
from app.db import redis_client as redis_module
from app.db.redis_client import (
    compute_scenario_hash,
    get_cached_verdicts,
    set_cached_verdicts,
)
from app.engine.math_engine import simulate_scenario
from app.main import app
from app.schemas.contracts import (
    AgentVerdicts,
    BaselineProfile,
    BaselineProfileIn,
    BaselineProfileOut,
    GroundTruthReport,
    ScenarioBranchOut,
    ScenarioOverrides,
)


class InMemoryBaselineRepo:
    """In-memory BaselineRepository fake for offline route tests."""

    def __init__(self) -> None:
        self._store: dict[str, BaselineProfileOut] = {}
        self._counter = 0

    async def get_by_user(self, user_id: str) -> BaselineProfileOut | None:
        return self._store.get(user_id)

    async def upsert(self, user_id: str, profile: BaselineProfileIn) -> BaselineProfileOut:
        existing = self._store.get(user_id)
        if existing is None:
            self._counter += 1
            baseline_id = f"baseline-{self._counter}"
        else:
            baseline_id = existing.id

        record = BaselineProfileOut(
            id=baseline_id,
            userId=user_id,
            financialYear=profile.financialYear,
            taxRegime=profile.taxRegime,
            income=profile.income,
            expenses=profile.expenses,
            assets=profile.assets,
            updatedAt=datetime.now(UTC),
        )
        self._store[user_id] = record
        return record


class InMemoryBranchRepo:
    """In-memory BranchRepository fake storing lightweight branches without baselines."""

    def __init__(self) -> None:
        self.documents: dict[str, dict[str, Any]] = {}
        self._counter = 0
        self._base_time = datetime(2026, 1, 1, tzinfo=UTC)

    async def list_by_user(self, user_id: str) -> list[ScenarioBranchOut]:
        user_docs = [doc for doc in self.documents.values() if doc["userId"] == user_id]
        user_docs.sort(key=lambda d: (d["createdAt"], d["seq"]), reverse=True)
        return [self._to_out(doc) for doc in user_docs]

    async def get_by_id(self, user_id: str, branch_id: str) -> ScenarioBranchOut | None:
        doc = self.documents.get(branch_id)
        if doc is None or doc["userId"] != user_id:
            return None
        return self._to_out(doc)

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
        self._counter += 1
        branch_id = f"branch-{self._counter}"
        created_at = self._base_time + timedelta(seconds=self._counter)
        verdicts = agent_verdicts or AgentVerdicts()
        doc: dict[str, Any] = {
            "_id": branch_id,
            "seq": self._counter,
            "userId": user_id,
            "baselineId": baseline_id,
            "parentBranchId": parent_branch_id,
            "title": title,
            "scenarioHash": scenario_hash,
            "overrides": overrides.model_dump(mode="json"),
            "groundTruth": ground_truth.model_dump(mode="json"),
            "agentVerdicts": verdicts.model_dump(mode="json"),
            "createdAt": created_at,
        }
        self.documents[branch_id] = doc
        return self._to_out(doc)

    async def delete(self, user_id: str, branch_id: str) -> bool:
        doc = self.documents.get(branch_id)
        if doc is None or doc["userId"] != user_id:
            return False
        del self.documents[branch_id]
        return True

    @staticmethod
    def _to_out(doc: dict[str, Any]) -> ScenarioBranchOut:
        return ScenarioBranchOut(
            id=doc["_id"],
            userId=doc["userId"],
            baselineId=doc["baselineId"],
            parentBranchId=doc["parentBranchId"],
            title=doc["title"],
            scenarioHash=doc["scenarioHash"],
            overrides=ScenarioOverrides.model_validate(doc["overrides"]),
            groundTruth=GroundTruthReport.model_validate(doc["groundTruth"]),
            agentVerdicts=AgentVerdicts.model_validate(doc["agentVerdicts"]),
            createdAt=doc["createdAt"],
        )


class FakeAsyncRedis:
    """Minimal async Redis fake capturing keys, payloads, and TTLs."""

    def __init__(self, *, fail: bool = False) -> None:
        self.store: dict[str, tuple[str, int | None]] = {}
        self.fail = fail

    async def get(self, key: str) -> str | None:
        if self.fail:
            raise RedisError("connection lost")
        entry = self.store.get(key)
        return None if entry is None else entry[0]

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        if self.fail:
            raise RedisError("connection lost")
        self.store[key] = (value, ex)
        return True


def _sample_baseline_payload(*, annual_gross: float = 1_800_000) -> dict[str, Any]:
    return {
        "financialYear": "2026-27",
        "taxRegime": "new",
        "income": {
            "annualGross": annual_gross,
            "expectedHikePct": 8,
            "oldRegimeDeductions": 0,
        },
        "expenses": {
            "monthlyFixed": 45_000,
            "monthlyVariable": 25_000,
            "inflationPct": 6,
        },
        "assets": {
            "liquidCash": 500_000,
            "equityPortfolio": 1_000_000,
            "monthlySip": 35_000,
            "expectedEquityReturnPct": 12,
        },
    }


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def api_client() -> AsyncIterator[tuple[httpx.AsyncClient, InMemoryBaselineRepo, InMemoryBranchRepo]]:
    baseline_repo = InMemoryBaselineRepo()
    branch_repo = InMemoryBranchRepo()
    app.dependency_overrides[get_baseline_repository] = lambda: baseline_repo
    app.dependency_overrides[get_branch_repository] = lambda: branch_repo
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client, baseline_repo, branch_repo
    finally:
        app.dependency_overrides.clear()


def test_compute_scenario_hash_is_canonical_and_deterministic() -> None:
    baseline_a = {
        "financialYear": "2026-27",
        "taxRegime": "new",
        "assets": {
            "expectedEquityReturnPct": 12,
            "monthlySip": 35_000,
            "equityPortfolio": 1_000_000,
            "liquidCash": 500_000,
        },
        "expenses": {
            "inflationPct": 6,
            "monthlyVariable": 25_000,
            "monthlyFixed": 45_000,
        },
        "income": {
            "oldRegimeDeductions": 0,
            "expectedHikePct": 8,
            "annualGross": 1_800_000,
        },
    }
    baseline_b = _sample_baseline_payload()

    overrides_a = {
        "events": [
            {
                "value": 25_000,
                "type": "EMI_ADD",
                "endMonth": 36,
                "startMonth": 1,
                "mode": "delta",
                "gainRatio": 0.5,
            }
        ]
    }
    overrides_b = {
        "events": [
            {
                "startMonth": 1,
                "endMonth": 36,
                "type": "EMI_ADD",
                "mode": "delta",
                "value": 25_000,
                "gainRatio": 0.5,
            }
        ]
    }

    hash_a = compute_scenario_hash(baseline_a, overrides_a)
    hash_b = compute_scenario_hash(baseline_b, overrides_b)
    assert len(hash_a) == 64
    assert hash_a == hash_b

    changed_hash = compute_scenario_hash(
        _sample_baseline_payload(annual_gross=2_000_000),
        overrides_b,
    )
    assert changed_hash != hash_a


@pytest.mark.anyio
async def test_redis_cache_helpers_roundtrip_and_fail_loudly() -> None:
    fake_redis = FakeAsyncRedis()
    scenario_hash = "abc123"
    payload = {"tax": {"status": "GREEN"}, "overallVerdict": "GO"}

    assert await get_cached_verdicts(scenario_hash, client=fake_redis) is None  # type: ignore[arg-type]

    await set_cached_verdicts(scenario_hash, payload, client=fake_redis)  # type: ignore[arg-type]
    assert f"ftm:verdict:{scenario_hash}" in fake_redis.store
    _, ttl = fake_redis.store[f"ftm:verdict:{scenario_hash}"]
    assert ttl == 86400

    cached = await get_cached_verdicts(scenario_hash, client=fake_redis)  # type: ignore[arg-type]
    assert cached == payload

    failing_redis = FakeAsyncRedis(fail=True)
    with pytest.raises(HTTPException) as get_exc:
        await get_cached_verdicts(scenario_hash, client=failing_redis)  # type: ignore[arg-type]
    assert get_exc.value.status_code == 503

    with pytest.raises(HTTPException) as set_exc:
        await set_cached_verdicts(scenario_hash, payload, client=failing_redis)  # type: ignore[arg-type]
    assert set_exc.value.status_code == 503

    previous_client = redis_module._redis_client
    redis_module._redis_client = None
    try:
        with pytest.raises(HTTPException) as uninit_exc:
            await get_cached_verdicts(scenario_hash)
        assert uninit_exc.value.status_code == 503
    finally:
        redis_module._redis_client = previous_client


@pytest.mark.anyio
async def test_live_route_returns_503_when_mongo_uninitialized() -> None:
    previous_db = mongo_module._db
    mongo_module._db = None
    app.dependency_overrides.clear()
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            res = await client.get("/api/baseline")
            assert res.status_code == 503
    finally:
        mongo_module._db = previous_db


@pytest.mark.anyio
async def test_baseline_upsert_and_get_crud(
    api_client: tuple[httpx.AsyncClient, InMemoryBaselineRepo, InMemoryBranchRepo],
) -> None:
    client, _, _ = api_client

    missing_res = await client.get("/api/baseline")
    assert missing_res.status_code == 404

    payload = _sample_baseline_payload()
    put_res = await client.put("/api/baseline", json=payload)
    assert put_res.status_code == 200
    created = put_res.json()
    assert created["userId"] == "demo-user"
    assert created["financialYear"] == "2026-27"
    assert created["income"]["annualGross"] == 1_800_000
    first_id = created["id"]

    updated_payload = _sample_baseline_payload(annual_gross=2_200_000)
    upsert_res = await client.put("/api/baseline", json=updated_payload)
    assert upsert_res.status_code == 200
    updated = upsert_res.json()
    assert updated["id"] == first_id
    assert updated["income"]["annualGross"] == 2_200_000

    get_res = await client.get("/api/baseline")
    assert get_res.status_code == 200
    assert get_res.json()["income"]["annualGross"] == 2_200_000


@pytest.mark.anyio
async def test_branches_create_list_fork_delete_and_user_isolation(
    api_client: tuple[httpx.AsyncClient, InMemoryBaselineRepo, InMemoryBranchRepo],
) -> None:
    client, _, branch_repo = api_client
    alice_headers = {"X-User-Id": "alice"}
    bob_headers = {"X-User-Id": "bob"}

    # Cannot create branch before baseline exists
    no_baseline_res = await client.post(
        "/api/branches",
        headers=alice_headers,
        json={"title": "Car Loan", "overrides": {"events": []}},
    )
    assert no_baseline_res.status_code == 404

    # Create Alice's baseline
    baseline_payload = _sample_baseline_payload()
    baseline_res = await client.put("/api/baseline", headers=alice_headers, json=baseline_payload)
    assert baseline_res.status_code == 200
    baseline_id = baseline_res.json()["id"]

    # Create first branch
    car_overrides = {
        "events": [
            {
                "startMonth": 1,
                "endMonth": 1,
                "type": "LUMP_SUM_OUTFLOW",
                "value": 300_000,
            },
            {
                "startMonth": 1,
                "endMonth": 60,
                "type": "EMI_ADD",
                "value": 24_000,
            },
        ]
    }
    branch1_res = await client.post(
        "/api/branches",
        headers=alice_headers,
        json={"title": "Car Loan Plan", "overrides": car_overrides},
    )
    assert branch1_res.status_code == 201
    branch1 = branch1_res.json()
    assert branch1["userId"] == "alice"
    assert branch1["baselineId"] == baseline_id
    assert branch1["parentBranchId"] is None
    assert "baseline" not in branch1
    assert "baseline" not in branch_repo.documents[branch1["id"]]

    expected_baseline = BaselineProfile.model_validate(baseline_payload)
    expected_overrides = ScenarioOverrides.model_validate(car_overrides)
    expected_gt = simulate_scenario(expected_baseline, expected_overrides)
    expected_hash = compute_scenario_hash(expected_baseline, expected_overrides)
    assert branch1["groundTruth"] == expected_gt.model_dump()
    assert branch1["scenarioHash"] == expected_hash

    # Create second branch and verify newest-first ordering
    branch2_res = await client.post(
        "/api/branches",
        headers=alice_headers,
        json={"title": "Sabbatical 6M", "overrides": {"events": []}},
    )
    assert branch2_res.status_code == 201
    branch2 = branch2_res.json()

    list_res = await client.get("/api/branches", headers=alice_headers)
    assert list_res.status_code == 200
    listed_ids = [item["id"] for item in list_res.json()]
    assert listed_ids == [branch2["id"], branch1["id"]]

    # Fork branch1 with cloned overrides and default title
    fork_default_res = await client.post(
        f"/api/branches/{branch1['id']}/fork",
        headers=alice_headers,
    )
    assert fork_default_res.status_code == 201
    fork_default = fork_default_res.json()
    assert fork_default["parentBranchId"] == branch1["id"]
    assert fork_default["title"] == "Car Loan Plan (Fork)"
    assert fork_default["scenarioHash"] == branch1["scenarioHash"]
    assert fork_default["groundTruth"] == branch1["groundTruth"]

    # Fork branch1 with modified overrides and custom title
    fork_overrides = {
        "events": [
            {
                "startMonth": 1,
                "endMonth": 1,
                "type": "LUMP_SUM_OUTFLOW",
                "value": 500_000,
            }
        ]
    }
    fork_custom_res = await client.post(
        f"/api/branches/{branch1['id']}/fork",
        headers=alice_headers,
        json={"title": "Bigger Downpayment", "overrides": fork_overrides},
    )
    assert fork_custom_res.status_code == 201
    fork_custom = fork_custom_res.json()
    assert fork_custom["parentBranchId"] == branch1["id"]
    assert fork_custom["title"] == "Bigger Downpayment"
    assert fork_custom["scenarioHash"] != branch1["scenarioHash"]
    assert fork_custom["groundTruth"] != branch1["groundTruth"]

    # Cross-user isolation: Bob cannot see, fork, or delete Alice's data
    assert (await client.get("/api/baseline", headers=bob_headers)).status_code == 404
    assert (await client.get("/api/branches", headers=bob_headers)).json() == []
    assert (
        await client.post(f"/api/branches/{branch1['id']}/fork", headers=bob_headers)
    ).status_code == 404
    assert (
        await client.delete(f"/api/branches/{branch1['id']}", headers=bob_headers)
    ).status_code == 404

    # Delete Alice's branch and verify 404 on repeat
    del_res = await client.delete(f"/api/branches/{branch2['id']}", headers=alice_headers)
    assert del_res.status_code == 200
    assert del_res.json() == {"deleted": True, "id": branch2["id"]}

    del_again_res = await client.delete(f"/api/branches/{branch2['id']}", headers=alice_headers)
    assert del_again_res.status_code == 404

    # Validation checks
    empty_user_res = await client.get("/api/baseline", headers={"X-User-Id": "   "})
    assert empty_user_res.status_code == 400

    blank_title_res = await client.post(
        "/api/branches",
        headers=alice_headers,
        json={"title": "   ", "overrides": {"events": []}},
    )
    assert blank_title_res.status_code == 422
