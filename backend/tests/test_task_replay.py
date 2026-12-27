from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session

from app.api.routes.tasks import get_task_orchestrator
from app.core.config import get_settings
from app.main import app as fastapi_app
from app.models.execution_log import ExecutionLog
from app.models.task import Task, TaskExecutionStep
from app.services.browser_engine import PlaywrightBrowserEngine
from app.services.task_orchestrator import TaskOrchestrator


def _valid_plan_dict(url: str, *, include_sensitive: bool = False) -> Dict[str, Any]:
    steps = [
        {
            "step_number": 1,
            "action_type": "navigate",
            "target_description": url,
            "expected_outcome": "Local page loads",
            "verification_criteria": "Page heading is visible",
            "requires_approval": False,
        },
        {
            "step_number": 2,
            "action_type": "extract",
            "target_description": "h1",
            "expected_outcome": "Heading extracted",
            "verification_criteria": "Heading text is non-empty",
            "requires_approval": include_sensitive,
        },
    ]
    if include_sensitive:
        steps[1] = {
            "step_number": 2,
            "action_type": "click",
            "target_description": "button#submit-order",
            "expected_outcome": "Order submitted",
            "verification_criteria": "Confirmation shown",
            "requires_approval": True,
            "approval_reason": "Sensitive submission action",
        }
    return {
        "task_objective": "Replay local fixture test",
        "ordered_steps": steps,
        "verification_criteria": ["Heading is extracted"],
        "provider": "gemini",
        "model": "gemini-2.5-flash",
    }


def test_replay_rejects_missing_or_unplanned_tasks(
    client: TestClient, db_session: Session
) -> None:
    assert client.post("/api/tasks/task-missing/replay").status_code == 404

    no_plan = Task(prompt="No plan yet", status="queued", plan_json=None)
    bad_plan = Task(prompt="Bad plan", status="failed", plan_json={"invalid": True})
    db_session.add_all([no_plan, bad_plan])
    db_session.commit()

    r1 = client.post(f"/api/tasks/{no_plan.id}/replay")
    assert r1.status_code == 400
    assert "no stored execution plan" in r1.json()["detail"].lower()

    r2 = client.post(f"/api/tasks/{bad_plan.id}/replay")
    assert r2.status_code == 400
    assert "invalid stored execution plan" in r2.json()["detail"].lower()


def test_replay_executes_stored_plan_without_ai_planner_and_preserves_original_task(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    html_file = tmp_path / "replay_page.html"
    html_file.write_text(
        "<!doctype html><html><body><h1>Deterministic Replay Works</h1></body></html>",
        encoding="utf-8",
    )
    local_url = html_file.resolve().as_uri()

    original_completed_at = datetime(2026, 12, 26, 10, 0, 0, tzinfo=timezone.utc)
    source_task = Task(
        prompt="Open local page and extract h1",
        mode="autonomous",
        status="completed",
        headless=True,
        plan_json=_valid_plan_dict(local_url),
        extracted_data_json=["Original Data"],
        completed_at=original_completed_at,
    )
    db_session.add(source_task)
    db_session.commit()
    source_id = source_task.id

    planner_calls = {"count": 0}

    class ForbiddenAIRouter:
        async def generate_plan(self, *_args, **_kwargs):
            planner_calls["count"] += 1
            raise AssertionError("AI planner MUST NOT be called during deterministic replay")

    engine = PlaywrightBrowserEngine(headless=True)
    orchestrator = TaskOrchestrator(ai_router=ForbiddenAIRouter(), browser_engine=engine)
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orchestrator

    try:
        resp = client.post(f"/api/tasks/{source_id}/replay")
        assert resp.status_code == 200
        body = resp.json()
        replay_id = body["replayTaskId"]
        assert replay_id != source_id
        assert body["parentTaskId"] == source_id
        assert body["status"] == "completed"
        assert body["task"]["parentTaskId"] == source_id
        assert planner_calls["count"] == 0

        # Original task history was never mutated
        db_session.expire_all()
        reloaded_source = db_session.get(Task, source_id)
        assert reloaded_source is not None
        assert reloaded_source.status == "completed"
        assert reloaded_source.extracted_data_json == ["Original Data"]

        # Replay lineage execution log recorded
        logs = list(
            db_session.scalars(
                select(ExecutionLog).where(
                    ExecutionLog.task_id == replay_id,
                    ExecutionLog.source == "replay",
                )
            ).all()
        )
        assert len(logs) == 1
        assert logs[0].metadata_json["parent_task_id"] == source_id
        assert logs[0].metadata_json["reused_stored_plan"] is True
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_replay_preserves_approval_gates_even_when_parent_was_approved(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    html_file = tmp_path / "approval_page.html"
    html_file.write_text(
        "<!doctype html><html><body><button id='submit-order'>Submit</button></body></html>",
        encoding="utf-8",
    )
    local_url = html_file.resolve().as_uri()

    source_task = Task(
        prompt="Click sensitive submit button",
        mode="autonomous",
        status="completed",
        headless=True,
        plan_json=_valid_plan_dict(local_url, include_sensitive=True),
        approved_steps_json=[2],
    )
    db_session.add(source_task)
    db_session.commit()

    class ForbiddenAIRouter:
        async def generate_plan(self, *_args, **_kwargs):
            raise AssertionError("AI planner MUST NOT be called during replay")

    engine = PlaywrightBrowserEngine(headless=True)
    orchestrator = TaskOrchestrator(ai_router=ForbiddenAIRouter(), browser_engine=engine)
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orchestrator

    try:
        resp = client.post(f"/api/tasks/{source_task.id}/replay")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "awaiting_approval"
        assert body["task"]["pendingApprovalStep"] == 2
        assert body["task"]["parentTaskId"] == source_task.id
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_alembic_0006_replay_lineage_upgrade_and_downgrade_sqlite(
    tmp_path: Path, monkeypatch
) -> None:
    backend_dir = Path(__file__).resolve().parents[1]
    db_path = tmp_path / "alembic_replay_test.db"
    db_url = f"sqlite:///{db_path}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    get_settings.cache_clear()
    try:
        cfg = Config(str(backend_dir / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend_dir / "alembic"))
        cfg.set_main_option("sqlalchemy.url", db_url)

        command.upgrade(cfg, "head")
        engine = create_engine(db_url)
        cols = {c["name"] for c in inspect(engine).get_columns("tasks")}
        assert "parent_task_id" in cols
        engine.dispose()

        command.downgrade(cfg, "0005_workflow_metadata")
        engine2 = create_engine(db_url)
        cols2 = {c["name"] for c in inspect(engine2).get_columns("tasks")}
        assert "parent_task_id" not in cols2
        engine2.dispose()

        command.upgrade(cfg, "head")
    finally:
        get_settings.cache_clear()


def test_step_replay_from_step_2_skips_step_1_restores_url_avoids_stale_data_and_preserves_source(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    html_file = tmp_path / "step_replay_page.html"
    html_file.write_text(
        "<!doctype html><html><body><h1>Fresh Step 2 Heading</h1></body></html>",
        encoding="utf-8",
    )
    local_url = html_file.resolve().as_uri()

    three_step_plan = {
        "task_objective": "Navigate, extract heading, and verify",
        "ordered_steps": [
            {
                "step_number": 1,
                "action_type": "navigate",
                "target_description": local_url,
                "expected_outcome": "Page loaded",
                "verification_criteria": "Page is reachable",
                "requires_approval": False,
            },
            {
                "step_number": 2,
                "action_type": "extract",
                "target_description": "h1",
                "expected_outcome": "Heading extracted",
                "verification_criteria": "Heading text present",
                "requires_approval": False,
            },
            {
                "step_number": 3,
                "action_type": "verify",
                "target_description": "h1",
                "expected_outcome": "Heading is visible",
                "verification_criteria": "h1 is visible",
                "requires_approval": False,
            },
        ],
        "verification_criteria": ["Heading extracted and visible"],
        "provider": "gemini",
        "model": "gemini-2.5-flash",
    }

    source_task = Task(
        prompt="Open local page, extract h1, and verify h1",
        mode="autonomous",
        status="failed",
        headless=True,
        target_url=local_url,
        plan_json=three_step_plan,
        extracted_data_json=[{"title": "STALE RECORD"}],
        error_message="Step 2 failed previously",
    )
    db_session.add(source_task)
    db_session.flush()
    db_session.add_all(
        [
            TaskExecutionStep(
                task_id=source_task.id,
                step_index=1,
                action="navigate",
                target=local_url,
                status="completed",
                duration_ms=250,
                note="Loaded local HTML",
            ),
            TaskExecutionStep(
                task_id=source_task.id,
                step_index=2,
                action="extract",
                target="h1",
                status="failed",
                note="Transient extraction error",
            ),
            TaskExecutionStep(
                task_id=source_task.id,
                step_index=3,
                action="verify",
                target="h1",
                status="pending",
            ),
        ]
    )
    db_session.commit()

    class ForbiddenAIRouter:
        async def generate_plan(self, *_args, **_kwargs):
            raise AssertionError("AI planner MUST NOT be called during step replay")

    executed_step_numbers = []
    engine = PlaywrightBrowserEngine(headless=True)
    orig_execute_step = engine.execute_step

    async def tracked_execute_step(session_id, step, approved=False, instruction=""):
        executed_step_numbers.append((step.step_number, step.action_type))
        return await orig_execute_step(
            session_id=session_id, step=step, approved=approved, instruction=instruction
        )

    engine.execute_step = tracked_execute_step  # type: ignore[method-assign]
    orchestrator = TaskOrchestrator(ai_router=ForbiddenAIRouter(), browser_engine=engine)
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orchestrator

    try:
        resp = client.post(f"/api/tasks/{source_task.id}/steps/2/replay")
        assert resp.status_code == 200
        body = resp.json()
        replay_id = body["replayTaskId"]
        assert replay_id != source_task.id
        assert body["parentTaskId"] == source_task.id
        assert body["status"] == "completed"

        # Step 1 from plan was NOT re-executed; only steps 2 & 3 ran
        assert (1, "navigate") not in executed_step_numbers
        assert executed_step_numbers == [(2, "extract"), (3, "verify")]

        # Step 1 inherited, steps 2 & 3 completed
        steps_out = body["task"]["steps"]
        assert len(steps_out) == 3
        assert steps_out[0]["status"] == "completed"
        assert "[Inherited from parent task]" in steps_out[0]["note"]
        assert steps_out[1]["status"] == "completed"
        assert steps_out[2]["status"] == "completed"

        # Stale data from source_task was NOT inherited into extraction replay
        extracted_json = str(body["task"]["extractedData"])
        assert "STALE RECORD" not in extracted_json
        assert "Fresh Step 2 Heading" in extracted_json

        # Original source task remains completely unchanged
        db_session.expire_all()
        src_after = db_session.get(Task, source_task.id)
        assert src_after is not None
        assert src_after.status == "failed"
        assert src_after.extracted_data_json == [{"title": "STALE RECORD"}]

        # Lineage & execution logs recorded
        logs = list(
            db_session.scalars(
                select(ExecutionLog).where(
                    ExecutionLog.task_id == replay_id,
                    ExecutionLog.source == "step_replay",
                )
            ).all()
        )
        assert len(logs) >= 1
        assert logs[0].metadata_json["parent_task_id"] == source_task.id
        assert logs[0].metadata_json["start_from_step"] == 2
        assert logs[0].metadata_json["inherited_extracted_data"] is False
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_step_replay_preserves_approval_gates_and_rejects_invalid_or_stateful_flows(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    html_file = tmp_path / "step_approval.html"
    html_file.write_text(
        "<!doctype html><html><body><button id='submit-order'>Submit</button></body></html>",
        encoding="utf-8",
    )
    local_url = html_file.resolve().as_uri()

    # 1. Approval gate preserved at step 2
    sensitive_task = Task(
        prompt="Open page and click submit",
        status="completed",
        headless=True,
        target_url=local_url,
        plan_json=_valid_plan_dict(local_url, include_sensitive=True),
        approved_steps_json=[2],
    )
    db_session.add(sensitive_task)
    db_session.commit()

    class ForbiddenAIRouter:
        async def generate_plan(self, *_args, **_kwargs):
            raise AssertionError("AI planner MUST NOT be called")

    engine = PlaywrightBrowserEngine(headless=True)
    orchestrator = TaskOrchestrator(ai_router=ForbiddenAIRouter(), browser_engine=engine)
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orchestrator
    try:
        app_resp = client.post(f"/api/tasks/{sensitive_task.id}/steps/2/replay")
        assert app_resp.status_code == 200
        assert app_resp.json()["status"] == "awaiting_approval"
        assert app_resp.json()["task"]["pendingApprovalStep"] == 2
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)

    # 2. Invalid step numbers & missing plan & missing task
    assert client.post("/api/tasks/task-missing/steps/1/replay").status_code == 404
    assert client.post(f"/api/tasks/{sensitive_task.id}/steps/0/replay").status_code == 400
    assert client.post(f"/api/tasks/{sensitive_task.id}/steps/99/replay").status_code == 400

    no_plan = Task(prompt="No plan", status="queued", plan_json=None)
    db_session.add(no_plan)
    db_session.commit()
    assert client.post(f"/api/tasks/{no_plan.id}/steps/1/replay").status_code == 400

    # 3. Unsupported mid-plan stateful flows (Forms, Gmail, Excel) rejected with 400
    form_task = Task(
        prompt="Fill Google Form at https://docs.google.com/forms/d/e/123/viewform",
        status="completed",
        plan_json=_valid_plan_dict("https://docs.google.com/forms/d/e/123/viewform"),
    )
    gmail_task = Task(
        prompt="Send an email to rahul@example.com about tomorrow's meeting",
        status="completed",
        plan_json=_valid_plan_dict("https://mail.google.com"),
    )
    excel_task = Task(
        prompt="Create Excel workbook",
        status="completed",
        plan_json={
            "task_objective": "Excel",
            "ordered_steps": [
                {
                    "step_number": 1,
                    "action_type": "excel_create",
                    "target_description": "test.xlsx",
                    "expected_outcome": "Created",
                    "verification_criteria": "Exists",
                    "requires_approval": False,
                },
                {
                    "step_number": 2,
                    "action_type": "excel_save",
                    "target_description": "test.xlsx",
                    "expected_outcome": "Saved",
                    "verification_criteria": "Saved",
                    "requires_approval": False,
                },
            ],
            "verification_criteria": ["Saved"],
        },
    )
    db_session.add_all([form_task, gmail_task, excel_task])
    db_session.commit()

    assert client.post(f"/api/tasks/{form_task.id}/steps/2/replay").status_code == 400
    assert client.post(f"/api/tasks/{gmail_task.id}/steps/2/replay").status_code == 400
    assert client.post(f"/api/tasks/{excel_task.id}/steps/2/replay").status_code == 400
