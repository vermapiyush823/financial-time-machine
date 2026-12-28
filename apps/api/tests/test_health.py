from __future__ import annotations

from fastapi.testclient import TestClient

from app.core.deps import check_mongo_connected, check_redis_connected
from app.main import app


def test_health_check_lifespan_resilience() -> None:
    """FastAPI startup and /health must not crash even when datastores are offline."""
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["service"] == "ftm-api"
    assert payload["mongo"] in ("connected", "disconnected")
    assert payload["redis"] in ("connected", "disconnected")


def test_health_check_reports_connected_dependencies() -> None:
    app.dependency_overrides[check_mongo_connected] = lambda: True
    app.dependency_overrides[check_redis_connected] = lambda: True
    try:
        client = TestClient(app)
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json() == {
            "status": "ok",
            "service": "ftm-api",
            "mongo": "connected",
            "redis": "connected",
        }
    finally:
        app.dependency_overrides.clear()


def test_health_check_reports_disconnected_dependencies() -> None:
    app.dependency_overrides[check_mongo_connected] = lambda: False
    app.dependency_overrides[check_redis_connected] = lambda: False
    try:
        client = TestClient(app)
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json() == {
            "status": "ok",
            "service": "ftm-api",
            "mongo": "disconnected",
            "redis": "disconnected",
        }
    finally:
        app.dependency_overrides.clear()
