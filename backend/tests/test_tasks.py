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


def test_get_task_logs_chronological_pagination_and_404(client, db_session) -> None:
    from datetime import datetime, timedelta, timezone
    from app.models.execution_log import ExecutionLog
    from app.models.task import Task, TaskExecutionStep

    # Missing task -> 404
    assert client.get("/api/tasks/task-missing/logs").status_code == 404

    # Task with empty logs (no logs added directly; create ORM task directly)
    empty_task = Task(prompt="Empty logs task", status="queued")
    db_session.add(empty_task)
    db_session.commit()

    empty_resp = client.get(f"/api/tasks/{empty_task.id}/logs")
    assert empty_resp.status_code == 200
    empty_body = empty_resp.json()
    assert empty_body["total"] == 0
    assert empty_body["hasMore"] is False
    assert empty_body["logs"] == []

    # Task with chronological logs, step_id link, metadata step_number, and another task's log
    task_a = Task(prompt="Task A", status="completed")
    task_b = Task(prompt="Task B", status="completed")
    db_session.add_all([task_a, task_b])
    db_session.flush()

    step_2 = TaskExecutionStep(
        task_id=task_a.id,
        step_index=2,
        action="click",
        status="completed",
    )
    db_session.add(step_2)
    db_session.flush()

    base = datetime(2026, 12, 26, 10, 0, 0, tzinfo=timezone.utc)
    log_1 = ExecutionLog(
        task_id=task_a.id,
        level="INFO",
        source="api",
        message="First chronological log",
        created_at=base,
    )
    log_2 = ExecutionLog(
        task_id=task_a.id,
        step_id=step_2.id,
        level="INFO",
        source="browser_engine",
        message="Second log via step_id",
        metadata_json={"action": "click"},
        created_at=base + timedelta(seconds=5),
    )
    log_3 = ExecutionLog(
        task_id=task_a.id,
        level="ERROR",
        source="verification",
        message="Third log via metadata step_number",
        metadata_json={"step_number": 3},
        created_at=base + timedelta(seconds=10),
    )
    other_log = ExecutionLog(
        task_id=task_b.id,
        level="INFO",
        source="api",
        message="Should not leak into Task A",
        created_at=base + timedelta(seconds=2),
    )
    db_session.add_all([log_3, log_1, other_log, log_2])
    db_session.commit()

    # Page 1: limit=2, offset=0 -> chronological order (log_1, log_2)
    p1 = client.get(f"/api/tasks/{task_a.id}/logs", params={"limit": 2, "offset": 0})
    assert p1.status_code == 200
    b1 = p1.json()
    assert b1["taskId"] == task_a.id
    assert b1["total"] == 3
    assert b1["hasMore"] is True
    assert [l["message"] for l in b1["logs"]] == [
        "First chronological log",
        "Second log via step_id",
    ]
    assert b1["logs"][0]["stepNumber"] is None
    assert b1["logs"][1]["stepNumber"] == 2
    assert b1["logs"][1]["metadata"] == {"action": "click"}

    # Page 2: limit=2, offset=2 -> log_3
    p2 = client.get(f"/api/tasks/{task_a.id}/logs", params={"limit": 2, "offset": 2})
    assert p2.status_code == 200
    b2 = p2.json()
    assert b2["hasMore"] is False
    assert len(b2["logs"]) == 1
    assert b2["logs"][0]["message"] == "Third log via metadata step_number"
    assert b2["logs"][0]["stepNumber"] == 3
    assert b2["logs"][0]["level"] == "ERROR"
