from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.execution_log import ExecutionLog


def test_list_tasks_initially_empty(client: TestClient) -> None:
    response = client.get("/api/tasks")
    assert response.status_code == 200
    assert response.json() == []


def test_create_and_fetch_task_persists_queued_state(
    client: TestClient, db_session: Session
) -> None:
    payload = {
        "prompt": "Open pricing page and extract enterprise tier details.",
        "mode": "autonomous",
        "headless": True,
        "max_steps": 20,
        "strict_verification": True,
    }
    create_resp = client.post("/api/tasks", json=payload)
    assert create_resp.status_code == 201
    created = create_resp.json()

    assert created["id"].startswith("task-")
    assert created["prompt"] == payload["prompt"]
    assert created["mode"] == "autonomous"
    assert created["status"] == "queued"
    assert created["steps"] == []
    assert created["verifications"] == []
    assert "createdAt" in created

    # Verify audit log was persisted
    logs = list(db_session.scalars(select(ExecutionLog)).all())
    assert len(logs) == 1
    assert logs[0].task_id == created["id"]
    assert logs[0].level == "INFO"

    # Fetch single task
    get_resp = client.get(f"/api/tasks/{created['id']}")
    assert get_resp.status_code == 200
    assert get_resp.json()["id"] == created["id"]

    # List tasks includes newly created task
    list_resp = client.get("/api/tasks")
    assert list_resp.status_code == 200
    assert len(list_resp.json()) == 1


def test_get_missing_task_returns_404(client: TestClient) -> None:
    response = client.get("/api/tasks/task-does-not-exist")
    assert response.status_code == 404
    assert "not found" in response.json()["detail"].lower()


def test_create_task_rejects_empty_prompt(client: TestClient) -> None:
    response = client.post("/api/tasks", json={"prompt": "", "mode": "autonomous"})
    assert response.status_code == 422


def test_delete_task_removes_only_target_and_returns_404_when_missing(client) -> None:
    t1 = client.post("/api/tasks", json={"prompt": "Keep task one"}).json()
    t2 = client.post("/api/tasks", json={"prompt": "Delete task two"}).json()

    del_resp = client.delete(f"/api/tasks/{t2['id']}")
    assert del_resp.status_code == 204

    assert client.get(f"/api/tasks/{t2['id']}").status_code == 404
    assert client.get(f"/api/tasks/{t1['id']}").status_code == 200
    assert client.delete(f"/api/tasks/{t2['id']}").status_code == 404
