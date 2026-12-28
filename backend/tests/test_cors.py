from unittest.mock import AsyncMock, MagicMock

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api.routes.tasks import get_task_orchestrator
from app.core.config import Settings
from app.main import app

VERCEL_ORIGIN = "https://zoperator-6h19i5ob9-hariharans-projects-e1441220.vercel.app"
LEGACY_VERCEL_ORIGIN = "https://zoperator-an7re09wt-hariharans-projects-e1441220.vercel.app"
PROD_ORIGIN = "https://zoperator.vercel.app"
LOCAL_ORIGIN = "http://localhost:5173"


def test_cors_settings_include_expected_origins_without_wildcard() -> None:
    cfg = Settings(_env_file=None)
    assert "*" not in cfg.cors_origins
    for expected in (
        LOCAL_ORIGIN,
        "http://127.0.0.1:5173",
        PROD_ORIGIN,
        LEGACY_VERCEL_ORIGIN,
        VERCEL_ORIGIN,
    ):
        assert expected in cfg.cors_origins


def test_cors_options_preflight_for_core_endpoints(client: TestClient) -> None:
    for origin in (VERCEL_ORIGIN, PROD_ORIGIN, LOCAL_ORIGIN):
        for path, method in [
            ("/api/tasks", "GET"),
            ("/api/tasks", "POST"),
            ("/api/tasks/task-sample/run", "POST"),
            ("/api/sessions", "GET"),
            ("/api/workflows", "GET"),
        ]:
            resp = client.options(
                path,
                headers={
                    "Origin": origin,
                    "Access-Control-Request-Method": method,
                    "Access-Control-Request-Headers": "Content-Type, Authorization",
                },
            )
            assert resp.status_code == 200
            assert resp.headers.get("access-control-allow-origin") == origin
            assert resp.headers.get("access-control-allow-credentials") == "true"
            assert method in (resp.headers.get("access-control-allow-methods") or "")


def test_cors_credentialed_requests_and_task_execution(
    client: TestClient, db_session: Session
) -> None:
    headers = {
        "Origin": VERCEL_ORIGIN,
    }

    for path in ("/api/tasks", "/api/sessions", "/api/workflows"):
        resp = client.get(path, headers=headers)
        assert resp.status_code == 200
        assert resp.headers.get("access-control-allow-origin") == VERCEL_ORIGIN
        assert resp.headers.get("access-control-allow-credentials") == "true"

    create_resp = client.post(
        "/api/tasks",
        json={"prompt": "Open example.com and extract title", "mode": "autonomous"},
        headers=headers,
    )
    assert create_resp.status_code == 201
    assert create_resp.headers.get("access-control-allow-origin") == VERCEL_ORIGIN
    assert create_resp.headers.get("access-control-allow-credentials") == "true"
    task_id = create_resp.json()["id"]

    fake_orchestrator = MagicMock()
    fake_orchestrator.run_task = AsyncMock(return_value=db_session.get(
        __import__("app.models.task", fromlist=["Task"]).Task, task_id
    ))
    app.dependency_overrides[get_task_orchestrator] = lambda: fake_orchestrator
    try:
        run_resp = client.post(f"/api/tasks/{task_id}/run", headers=headers)
        assert run_resp.status_code == 200
        assert run_resp.headers.get("access-control-allow-origin") == VERCEL_ORIGIN
        assert run_resp.headers.get("access-control-allow-credentials") == "true"
    finally:
        app.dependency_overrides.clear()
