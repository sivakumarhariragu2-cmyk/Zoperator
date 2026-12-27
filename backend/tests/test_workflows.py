from datetime import datetime, timedelta, timezone
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

from app.core.config import get_settings

from app.models.task import Task
from app.models.workflow import Workflow


def test_list_workflows_initially_empty(client: TestClient) -> None:
    response = client.get("/api/workflows")
    assert response.status_code == 200
    assert response.json() == []


def test_list_workflows_returns_persisted_records(
    client: TestClient, db_session: Session
) -> None:
    wf = Workflow(
        name="Pricing Audit",
        description="Audit public pricing tiers",
        category="Data Extraction",
        schedule="On-Demand",
        estimated_duration="~45s",
        prompt_template="Extract enterprise pricing tiers.",
        steps_json=[
            {
                "id": "s1",
                "title": "Open Page",
                "actionType": "navigate",
                "instruction": "Navigate to pricing page.",
            }
        ],
    )
    db_session.add(wf)
    db_session.commit()

    response = client.get("/api/workflows")
    assert response.status_code == 200
    items = response.json()
    assert len(items) == 1
    assert items[0]["name"] == "Pricing Audit"
    assert items[0]["estimatedDuration"] == "~45s"
    assert items[0]["promptTemplate"] == "Extract enterprise pricing tiers."
    assert len(items[0]["steps"]) == 1


def test_workflow_crud_and_task_relationship(
    client: TestClient, db_session: Session
) -> None:
    create_payload = {
        "name": "Flipkart Price Watch",
        "description": "Extract top 5 phone prices",
        "category": "Data Extraction",
        "schedule": "Daily",
        "estimatedDuration": "~50s",
        "promptTemplate": "Search Flipkart for {{query}} and extract 5 products.",
        "executionMode": "replay_steps",
        "parameters": [
            {
                "name": "query",
                "label": "Search Query",
                "defaultValue": "mobile phones",
                "required": True,
            }
        ],
        "steps": [
            {
                "id": "s1",
                "title": "Open Flipkart",
                "actionType": "navigate",
                "instruction": "Navigate to Flipkart homepage",
                "target": "https://www.flipkart.com",
            }
        ],
    }

    create_resp = client.post("/api/workflows", json=create_payload)
    assert create_resp.status_code == 201
    created = create_resp.json()
    wf_id = created["id"]
    assert wf_id.startswith("wf-")
    assert created["name"] == "Flipkart Price Watch"
    assert created["estimatedDuration"] == "~50s"
    assert created["promptTemplate"] == create_payload["promptTemplate"]
    assert created["executionMode"] == "replay_steps"
    assert created["runCount"] == 0
    assert created["lastRunAt"] is None
    assert len(created["parameters"]) == 1
    assert created["parameters"][0]["defaultValue"] == "mobile phones"
    assert len(created["steps"]) == 1
    assert created["steps"][0]["target"] == "https://www.flipkart.com"

    # Detail GET
    get_resp = client.get(f"/api/workflows/{wf_id}")
    assert get_resp.status_code == 200
    assert get_resp.json()["id"] == wf_id

    # Category filter
    filtered = client.get("/api/workflows", params={"category": "Data Extraction"})
    assert filtered.status_code == 200
    assert len(filtered.json()) == 1
    empty_filter = client.get("/api/workflows", params={"category": "Research"})
    assert empty_filter.status_code == 200
    assert empty_filter.json() == []

    # Update PUT
    update_resp = client.put(
        f"/api/workflows/{wf_id}",
        json={
            "name": "Flipkart Top 5 Phones",
            "estimatedDuration": "~35s",
            "executionMode": "ai_plan",
            "steps": [
                {
                    "id": "s1",
                    "title": "Navigate",
                    "actionType": "navigate",
                    "instruction": "Open Flipkart",
                },
                {
                    "id": "s2",
                    "title": "Extract",
                    "actionType": "extract",
                    "instruction": "Extract 5 phones",
                },
            ],
        },
    )
    assert update_resp.status_code == 200
    updated = update_resp.json()
    assert updated["name"] == "Flipkart Top 5 Phones"
    assert updated["estimatedDuration"] == "~35s"
    assert updated["executionMode"] == "ai_plan"
    assert len(updated["steps"]) == 2

    # Link a Task to this workflow and verify nullable FK SET NULL on delete
    linked_task = Task(prompt="Run Flipkart watch", workflow_id=wf_id)
    db_session.add(linked_task)
    db_session.commit()
    task_id = linked_task.id

    del_resp = client.delete(f"/api/workflows/{wf_id}")
    assert del_resp.status_code == 204
    assert del_resp.content == b""

    assert client.get(f"/api/workflows/{wf_id}").status_code == 404
    db_session.expire_all()
    refreshed_task = db_session.get(Task, task_id)
    assert refreshed_task is not None
    assert refreshed_task.workflow_id is None


def test_workflow_validation_and_not_found_errors(client: TestClient) -> None:
    bad_blank = client.post(
        "/api/workflows",
        json={"name": "   ", "promptTemplate": "Valid prompt"},
    )
    assert bad_blank.status_code == 422

    bad_mode = client.post(
        "/api/workflows",
        json={
            "name": "Bad Mode",
            "promptTemplate": "Valid prompt",
            "executionMode": "invalid_mode",
        },
    )
    assert bad_mode.status_code == 422

    assert client.get("/api/workflows/wf-doesnotexist").status_code == 404
    assert (
        client.put("/api/workflows/wf-doesnotexist", json={"name": "X"}).status_code
        == 404
    )
    assert client.delete("/api/workflows/wf-doesnotexist").status_code == 404


def test_alembic_0005_migration_upgrade_and_downgrade_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend_dir = Path(__file__).resolve().parents[1]
    db_path = tmp_path / "alembic_workflow_test.db"
    db_url = f"sqlite:///{db_path}"
    monkeypatch.setenv("DATABASE_URL", db_url)
    get_settings.cache_clear()
    try:
        cfg = Config(str(backend_dir / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend_dir / "alembic"))
        cfg.set_main_option("sqlalchemy.url", db_url)

        command.upgrade(cfg, "head")

        engine = create_engine(db_url)
        inspector = inspect(engine)
        wf_cols = {col["name"] for col in inspector.get_columns("workflows")}
        task_cols = {col["name"] for col in inspector.get_columns("tasks")}
        assert {
            "execution_mode",
            "parameters_json",
            "source_task_id",
            "run_count",
            "last_run_at",
        }.issubset(wf_cols)
        assert "workflow_id" in task_cols
        engine.dispose()

        command.downgrade(cfg, "0004_documents")
        engine2 = create_engine(db_url)
        inspector2 = inspect(engine2)
        assert "workflow_id" not in {c["name"] for c in inspector2.get_columns("tasks")}
        assert "execution_mode" not in {c["name"] for c in inspector2.get_columns("workflows")}
        engine2.dispose()

        command.upgrade(cfg, "head")
    finally:
        get_settings.cache_clear()


def test_run_workflow_renders_parameters_updates_stats_and_calls_orchestrator(
    client: TestClient, db_session: Session
) -> None:
    from app.api.routes.tasks import get_task_orchestrator
    from app.main import app as fastapi_app

    create_resp = client.post(
        "/api/workflows",
        json={
            "name": "Parameterized Search",
            "promptTemplate": "Open {{site}} and search for {{query}}.",
            "parameters": [
                {
                    "name": "site",
                    "label": "Website",
                    "defaultValue": "https://example.com",
                    "required": True,
                },
                {
                    "name": "query",
                    "label": "Search Query",
                    "required": True,
                },
            ],
        },
    )
    assert create_resp.status_code == 201
    wf_id = create_resp.json()["id"]

    # Missing required parameter 'query' -> 422 and runCount stays 0
    missing_resp = client.post(f"/api/workflows/{wf_id}/run", json={"parameters": {}})
    assert missing_resp.status_code == 422
    assert client.get(f"/api/workflows/{wf_id}").json()["runCount"] == 0

    # Nonexistent workflow -> 404
    assert client.post("/api/workflows/wf-missing/run").status_code == 404

    called_with = []

    class FakeOrchestrator:
        async def run_task(self, db: Session, task: Task) -> Task:
            called_with.append((task.id, task.workflow_id, task.prompt))
            task.status = "completed"
            db.commit()
            db.refresh(task)
            return task

    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: FakeOrchestrator()
    try:
        run_resp = client.post(
            f"/api/workflows/{wf_id}/run",
            json={"parameters": {"query": "laptop"}},
        )
        assert run_resp.status_code == 200
        body = run_resp.json()
        assert body["workflowId"] == wf_id
        assert body["status"] == "completed"
        assert body["renderedPrompt"] == "Open https://example.com and search for laptop."
        assert body["runCount"] == 1
        assert body["lastRunAt"] is not None
        assert body["task"]["id"] == body["taskId"]
        assert body["task"]["workflowId"] == wf_id
        assert len(called_with) == 1
        assert called_with[0] == (
            body["taskId"],
            wf_id,
            "Open https://example.com and search for laptop.",
        )

        # Second run with override preserves approval gate status when orchestrator pauses
        class ApprovalOrchestrator:
            async def run_task(self, db: Session, task: Task) -> Task:
                task.status = "awaiting_approval"
                task.pending_approval_step = 2
                db.commit()
                db.refresh(task)
                return task

        fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: ApprovalOrchestrator()
        run_resp_2 = client.post(
            f"/api/workflows/{wf_id}/run",
            json={"parameters": {"site": "https://bing.com", "query": "AI"}},
        )
        assert run_resp_2.status_code == 200
        body2 = run_resp_2.json()
        assert body2["status"] == "awaiting_approval"
        assert body2["task"]["pendingApprovalStep"] == 2
        assert body2["renderedPrompt"] == "Open https://bing.com and search for AI."
        assert body2["runCount"] == 2
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_save_completed_task_as_replay_steps_workflow(
    client: TestClient, db_session: Session
) -> None:
    no_plan_done = Task(prompt="Completed without plan", status="completed", plan_json=None)
    planned_done = Task(
        prompt="Open https://example.com and extract h1",
        status="completed",
        plan_json={
            "task_objective": "Extract h1",
            "ordered_steps": [
                {
                    "step_number": 1,
                    "action_type": "navigate",
                    "target_description": "https://example.com",
                    "expected_outcome": "Loaded",
                    "verification_criteria": "Loaded",
                },
                {
                    "step_number": 2,
                    "action_type": "extract",
                    "target_description": "h1",
                    "expected_outcome": "Extracted",
                    "verification_criteria": "Extracted",
                },
            ],
            "verification_criteria": ["Extracted"],
        },
    )
    db_session.add_all([no_plan_done, planned_done])
    db_session.commit()

    # Cannot save replay_steps when task has no plan
    bad_save = client.post(
        f"/api/tasks/{no_plan_done.id}/save-workflow",
        json={"name": "No Plan Replay", "executionMode": "replay_steps"},
    )
    assert bad_save.status_code == 400

    # Saving planned task in replay_steps preserves ordered_steps and executionMode
    good_save = client.post(
        f"/api/tasks/{planned_done.id}/save-workflow",
        json={"name": "Saved Replay WF", "executionMode": "replay_steps"},
    )
    assert good_save.status_code == 201
    body = good_save.json()
    assert body["executionMode"] == "replay_steps"
    assert [s["actionType"] for s in body["steps"]] == ["navigate", "extract"]


def test_replay_steps_runtime_url_override_static_url_and_verify_body_title_heading(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    from app.api.routes.tasks import get_task_orchestrator
    from app.main import app as fastapi_app
    from app.services.browser_engine import PlaywrightBrowserEngine
    from app.services.task_orchestrator import TaskOrchestrator

    page_a = tmp_path / "page_a.html"
    page_a.write_text(
        "<!doctype html><html><head><title>Page A</title></head><body><h1>Static Page A Heading</h1></body></html>",
        encoding="utf-8",
    )
    page_b = tmp_path / "page_b.html"
    page_b.write_text(
        "<!doctype html><html><head><title>Page B</title></head><body><h1>Runtime Page B Heading</h1></body></html>",
        encoding="utf-8",
    )
    url_a = page_a.resolve().as_uri()
    url_b = page_b.resolve().as_uri()

    # 1. Static URL replay + verify body (title & heading, NO url field required)
    static_wf = client.post(
        "/api/workflows",
        json={
            "name": "Static Replay With Verify Body",
            "promptTemplate": "Open URL and extract page title and main heading.",
            "executionMode": "replay_steps",
            "steps": [
                {
                    "id": "s1",
                    "title": "Navigate",
                    "actionType": "navigate",
                    "instruction": "Open page",
                    "target": url_a,
                },
                {
                    "id": "s2",
                    "title": "Extract Heading",
                    "actionType": "extract",
                    "instruction": "Extract main heading",
                    "target": "h1",
                },
                {
                    "id": "s3",
                    "title": "Verify Body",
                    "actionType": "verify",
                    "instruction": "Verify extracted records contain valid title and heading",
                    "target": "body",
                },
            ],
        },
    ).json()

    # 2. Imported workflow with static navigate target + {{url}} parameter -> runtime url overrides step 1
    param_wf = client.post(
        "/api/workflows",
        json={
            "name": "Replay test",
            "promptTemplate": "Open {{url}} and extract the page title and main heading.",
            "executionMode": "replay_steps",
            "parameters": [{"name": "url", "label": "url", "required": True}],
            "steps": [
                {
                    "id": "s1",
                    "title": "Navigate",
                    "actionType": "navigate",
                    "instruction": "The browser successfully loads https://example.com.",
                    "target": "https://example.com",
                },
                {
                    "id": "s2",
                    "title": "Extract Heading",
                    "actionType": "extract",
                    "instruction": "Extract main heading",
                    "target": "h1",
                },
                {
                    "id": "s3",
                    "title": "Verify Body",
                    "actionType": "verify",
                    "instruction": "Verify extracted records contain valid title and heading",
                    "target": "body",
                },
            ],
        },
    ).json()

    class ForbiddenAIRouter:
        async def generate_plan(self, *_args, **_kwargs):
            raise AssertionError("AI planner MUST NOT be called in replay_steps mode")

    engine = PlaywrightBrowserEngine(headless=True)
    orchestrator = TaskOrchestrator(ai_router=ForbiddenAIRouter(), browser_engine=engine)
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orchestrator

    # Historical task whose assertion text must remain untouched
    historical_task = Task(
        prompt="Historical task",
        status="completed",
        verifications_json=[
            {
                "id": "ver-hist-1",
                "label": "The browser successfully loads https://example.com.",
                "type": "assertion",
                "status": "passed",
                "detail": "Historical run",
                "timestamp": "2026-12-25T10:00:00Z",
            }
        ],
    )
    db_session.add(historical_task)
    db_session.commit()
    hist_id = historical_task.id

    try:
        # Static URL works and verify body passes without false missing-URL failure
        r_static = client.post(f"/api/workflows/{static_wf['id']}/run")
        assert r_static.status_code == 200
        b_static = r_static.json()
        assert b_static["status"] == "completed"
        assert "Static Page A Heading" in str(b_static["task"]["extractedData"])

        # Runtime url overrides hardcoded https://example.com in both navigation AND verification assertions
        r_param = client.post(
            f"/api/workflows/{param_wf['id']}/run",
            json={"parameters": {"url": url_b}},
        )
        assert r_param.status_code == 200
        b_param = r_param.json()
        assert b_param["status"] == "completed"
        assert "Runtime Page B Heading" in str(b_param["task"]["extractedData"])
        assert "Example Domain" not in str(b_param["task"]["extractedData"])
        ver_labels = [v["label"] for v in b_param["task"]["verifications"]]
        assert any(url_b in lbl for lbl in ver_labels)
        assert not any("https://example.com" in lbl for lbl in ver_labels)

        # Markdown-wrapped URL parameter is normalized to plain URL in plan, assertions, and logs
        from app.models.execution_log import ExecutionLog
        from sqlalchemy import select

        r_md = client.post(
            f"/api/workflows/{param_wf['id']}/run",
            json={"parameters": {"url": f"[{url_b}]({url_b})"}},
        )
        assert r_md.status_code == 200
        b_md = r_md.json()
        assert b_md["status"] == "completed"
        assert b_md["renderedPrompt"] == f"Open {url_b} and extract the page title and main heading."
        md_ver_labels = [v["label"] for v in b_md["task"]["verifications"]]
        assert any(url_b in lbl for lbl in md_ver_labels)
        assert not any("https://example.com" in lbl for lbl in md_ver_labels)
        assert not any(f"[{url_b}]" in lbl for lbl in md_ver_labels)
        wf_log = db_session.scalar(
            select(ExecutionLog).where(
                ExecutionLog.task_id == b_md["taskId"],
                ExecutionLog.source == "workflow",
            )
        )
        assert wf_log is not None
        assert wf_log.metadata_json["parameters"]["url"] == url_b

        # Historical task assertions remain completely unchanged
        db_session.expire_all()
        hist_after = db_session.get(Task, hist_id)
        assert hist_after is not None
        assert (
            hist_after.verifications_json[0]["label"]
            == "The browser successfully loads https://example.com."
        )

        # Invalid verification (explicitly requests extracting URLs when record has no URL) still fails
        fail_wf = client.post(
            "/api/workflows",
            json={
                "name": "Missing URL Extract Fail",
                "promptTemplate": "Open {{url}} and extract product URLs.",
                "executionMode": "replay_steps",
                "parameters": [{"name": "url", "label": "url", "required": True}],
                "steps": [
                    {
                        "id": "s1",
                        "title": "Navigate",
                        "actionType": "navigate",
                        "instruction": "Open page",
                        "target": "{{url}}",
                    },
                    {
                        "id": "s2",
                        "title": "Extract Heading",
                        "actionType": "extract",
                        "instruction": "Extract heading only",
                        "target": "h1",
                    },
                    {
                        "id": "s3",
                        "title": "Verify URLs",
                        "actionType": "verify",
                        "instruction": "Verify extracted records include valid URLs",
                        "target": "body",
                    },
                ],
            },
        ).json()
        r_fail = client.post(
            f"/api/workflows/{fail_wf['id']}/run",
            json={"parameters": {"url": url_b}},
        )
        assert r_fail.status_code == 200
        assert r_fail.json()["status"] == "failed"
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_workflow_url_parameter_normalization_in_ai_plan_and_replay_steps_logs(
    client: TestClient, db_session: Session
) -> None:
    from app.api.routes.tasks import get_task_orchestrator
    from app.main import app as fastapi_app
    from app.models.execution_log import ExecutionLog
    from sqlalchemy import select

    ai_wf = client.post(
        "/api/workflows",
        json={
            "name": "AI Plan URL Norm",
            "promptTemplate": "Open {{url}} and search for {{query}}.",
            "executionMode": "ai_plan",
            "parameters": [
                {"name": "url", "label": "URL", "required": True},
                {"name": "query", "label": "Query", "required": True},
            ],
        },
    ).json()

    replay_wf = client.post(
        "/api/workflows",
        json={
            "name": "Replay Steps URL Norm",
            "promptTemplate": "Open {{url}} and search for {{query}}.",
            "executionMode": "replay_steps",
            "parameters": [
                {"name": "url", "label": "URL", "required": True},
                {"name": "query", "label": "Query", "required": True},
            ],
            "steps": [
                {
                    "id": "s1",
                    "title": "Navigate",
                    "actionType": "navigate",
                    "instruction": "The browser successfully loads https://example.com.",
                    "target": "https://example.com",
                }
            ],
        },
    ).json()

    class NoopOrchestrator:
        async def run_task(self, db: Session, task: Task) -> Task:
            task.status = "completed"
            db.commit()
            db.refresh(task)
            return task

    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: NoopOrchestrator()
    try:
        variants = [
            "[https://www.wikipedia.org](https://www.wikipedia.org)",
            "[Wikipedia](https://www.wikipedia.org)",
            "<https://www.wikipedia.org>",
            "https://www.wikipedia.org",
        ]
        for raw_url in variants:
            for wf in (ai_wf, replay_wf):
                resp = client.post(
                    f"/api/workflows/{wf['id']}/run",
                    json={
                        "parameters": {"url": raw_url, "query": "[AI & ML]"},
                        "targetUrl": raw_url,
                    },
                )
                assert resp.status_code == 200
                body = resp.json()
                assert (
                    body["renderedPrompt"]
                    == "Open https://www.wikipedia.org and search for [AI & ML]."
                )
                assert body["task"]["targetUrl"] == "https://www.wikipedia.org"

                wf_log = db_session.scalar(
                    select(ExecutionLog).where(
                        ExecutionLog.task_id == body["taskId"],
                        ExecutionLog.source == "workflow",
                    )
                )
                assert wf_log is not None
                assert wf_log.metadata_json["parameters"] == {
                    "url": "https://www.wikipedia.org",
                    "query": "[AI & ML]",
                }
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_list_workflow_runs_analytics_pagination_and_empty_state(
    client: TestClient, db_session: Session
) -> None:
    assert client.get("/api/workflows/wf-missing/runs").status_code == 404

    wf = Workflow(
        name="History Test Workflow",
        prompt_template="Run test",
    )
    db_session.add(wf)
    db_session.commit()

    # Empty runs initially
    empty_resp = client.get(f"/api/workflows/{wf.id}/runs")
    assert empty_resp.status_code == 200
    empty_data = empty_resp.json()
    assert empty_data["total"] == 0
    assert empty_data["hasMore"] is False
    assert empty_data["stats"]["totalRuns"] == 0
    assert empty_data["stats"]["successfulRuns"] == 0
    assert empty_data["stats"]["failedRuns"] == 0
    assert empty_data["stats"]["successRate"] is None
    assert empty_data["runs"] == []

    # Insert 3 runs (2 completed, 1 failed) with distinct created_at timestamps
    base = datetime(2026, 12, 25, 10, 0, 0, tzinfo=timezone.utc)
    t1 = Task(
        prompt="Run 1",
        workflow_id=wf.id,
        status="completed",
        duration_ms=1200,
        created_at=base,
        started_at=base,
        completed_at=base + timedelta(seconds=1),
    )
    t2 = Task(
        prompt="Run 2",
        workflow_id=wf.id,
        status="failed",
        duration_ms=800,
        error_message="Element not found",
        created_at=base + timedelta(minutes=5),
        started_at=base + timedelta(minutes=5),
        completed_at=base + timedelta(minutes=5, seconds=1),
    )
    t3 = Task(
        prompt="Run 3",
        workflow_id=wf.id,
        status="completed",
        duration_ms=1500,
        created_at=base + timedelta(minutes=10),
        started_at=base + timedelta(minutes=10),
        completed_at=base + timedelta(minutes=10, seconds=2),
    )
    db_session.add_all([t1, t2, t3])
    db_session.commit()

    # Page 1: limit=2, offset=0 -> newest first (t3, t2)
    p1 = client.get(f"/api/workflows/{wf.id}/runs", params={"limit": 2, "offset": 0})
    assert p1.status_code == 200
    d1 = p1.json()
    assert d1["total"] == 3
    assert d1["hasMore"] is True
    assert d1["stats"]["totalRuns"] == 3
    assert d1["stats"]["successfulRuns"] == 2
    assert d1["stats"]["failedRuns"] == 1
    assert d1["stats"]["successRate"] == 66.7
    assert d1["stats"]["lastRunAt"] is not None
    assert [r["taskId"] for r in d1["runs"]] == [t3.id, t2.id]
    assert d1["runs"][1]["errorMessage"] == "Element not found"
    assert d1["runs"][0]["durationMs"] == 1500

    # Page 2: limit=2, offset=2 -> oldest (t1)
    p2 = client.get(f"/api/workflows/{wf.id}/runs", params={"limit": 2, "offset": 2})
    assert p2.status_code == 200
    d2 = p2.json()
    assert d2["hasMore"] is False
    assert [r["taskId"] for r in d2["runs"]] == [t1.id]


def test_workflow_replay_steps_executes_without_ai_planner_and_validates_steps(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    from app.api.routes.tasks import get_task_orchestrator
    from app.main import app as fastapi_app
    from app.services.browser_engine import PlaywrightBrowserEngine
    from app.services.task_orchestrator import TaskOrchestrator

    html_file = tmp_path / "wf_replay.html"
    html_file.write_text(
        "<!doctype html><html><body><h1>Workflow Replay Heading</h1><button id='delete-account'>Delete</button></body></html>",
        encoding="utf-8",
    )
    local_url = html_file.resolve().as_uri()

    # 1. Invalid/empty steps in replay_steps mode -> rejected at create & update (400)
    empty_resp = client.post(
        "/api/workflows",
        json={
            "name": "Empty Replay WF",
            "promptTemplate": "Open page",
            "executionMode": "replay_steps",
            "steps": [],
        },
    )
    assert empty_resp.status_code == 400
    assert "no saved steps" in empty_resp.json()["detail"].lower()

    bad_action_resp = client.post(
        "/api/workflows",
        json={
            "name": "Bad Action WF",
            "promptTemplate": "Open page",
            "executionMode": "replay_steps",
            "steps": [
                {
                    "id": "s1",
                    "title": "Unknown",
                    "actionType": "unknown_action",
                    "instruction": "Do unknown",
                }
            ],
        },
    )
    assert bad_action_resp.status_code == 400

    # Creating as ai_plan with no steps succeeds, but switching to replay_steps without steps -> 400
    ai_wf = client.post(
        "/api/workflows",
        json={"name": "AI Only", "promptTemplate": "Open page", "executionMode": "ai_plan"},
    ).json()
    assert (
        client.put(f"/api/workflows/{ai_wf['id']}", json={"executionMode": "replay_steps"}).status_code
        == 400
    )

    # 2. Valid replay_steps workflow -> executes in order without AI planner
    wf_resp = client.post(
        "/api/workflows",
        json={
            "name": "Local Replay WF",
            "description": "Extract heading from local fixture",
            "promptTemplate": "Open {{url}} and extract h1",
            "executionMode": "replay_steps",
            "parameters": [{"name": "url", "label": "URL", "required": True}],
            "steps": [
                {
                    "id": "s1",
                    "title": "Navigate",
                    "actionType": "navigate",
                    "instruction": "Load local page",
                    "target": "{{url}}",
                },
                {
                    "id": "s2",
                    "title": "Extract H1",
                    "actionType": "extract",
                    "instruction": "Extract heading",
                    "target": "h1",
                },
                {
                    "id": "s3",
                    "title": "Verify H1",
                    "actionType": "verify",
                    "instruction": "Verify heading visible",
                    "target": "h1",
                },
            ],
        },
    )
    assert wf_resp.status_code == 201
    wf_id = wf_resp.json()["id"]
    original_steps = wf_resp.json()["steps"]

    class ForbiddenAIRouter:
        async def generate_plan(self, *_args, **_kwargs):
            raise AssertionError("AI planner MUST NOT be called in replay_steps mode")

    engine = PlaywrightBrowserEngine(headless=True)
    orchestrator = TaskOrchestrator(ai_router=ForbiddenAIRouter(), browser_engine=engine)
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orchestrator

    try:
        r1 = client.post(
            f"/api/workflows/{wf_id}/run",
            json={"parameters": {"url": local_url}},
        )
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["status"] == "completed"
        assert b1["runCount"] == 1
        assert b1["lastRunAt"] is not None
        assert b1["task"]["workflowId"] == wf_id
        assert [s["action"] for s in b1["task"]["steps"]] == ["navigate", "extract", "verify"]
        assert "Workflow Replay Heading" in str(b1["task"]["extractedData"])

        # Second run creates a new Task and increments runCount
        r2 = client.post(
            f"/api/workflows/{wf_id}/run",
            json={"parameters": {"url": local_url}},
        )
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["taskId"] != b1["taskId"]
        assert b2["runCount"] == 2

        # Saved workflow steps remain unchanged
        wf_after = client.get(f"/api/workflows/{wf_id}").json()
        assert wf_after["steps"] == original_steps

        # 3. Approval gate remains active for sensitive actions in replay_steps
        sensitive_wf = client.post(
            "/api/workflows",
            json={
                "name": "Sensitive Replay WF",
                "promptTemplate": "Delete account",
                "executionMode": "replay_steps",
                "steps": [
                    {
                        "id": "s1",
                        "title": "Navigate",
                        "actionType": "navigate",
                        "instruction": "Load page",
                        "target": local_url,
                    },
                    {
                        "id": "s2",
                        "title": "Click Delete",
                        "actionType": "click",
                        "instruction": "Click delete account button",
                        "target": "button#delete-account",
                    },
                ],
            },
        ).json()
        sens_run = client.post(f"/api/workflows/{sensitive_wf['id']}/run")
        assert sens_run.status_code == 200
        assert sens_run.json()["status"] == "awaiting_approval"
        assert sens_run.json()["task"]["pendingApprovalStep"] == 2
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_save_completed_task_as_replay_steps_workflow(
    client: TestClient, db_session: Session
) -> None:
    no_plan_done = Task(prompt="Completed without plan", status="completed", plan_json=None)
    planned_done = Task(
        prompt="Open https://example.com and extract h1",
        status="completed",
        plan_json={
            "task_objective": "Extract h1",
            "ordered_steps": [
                {
                    "step_number": 1,
                    "action_type": "navigate",
                    "target_description": "https://example.com",
                    "expected_outcome": "Loaded",
                    "verification_criteria": "Loaded",
                },
                {
                    "step_number": 2,
                    "action_type": "extract",
                    "target_description": "h1",
                    "expected_outcome": "Extracted",
                    "verification_criteria": "Extracted",
                },
            ],
            "verification_criteria": ["Extracted"],
        },
    )
    db_session.add_all([no_plan_done, planned_done])
    db_session.commit()

    # Cannot save replay_steps when task has no plan
    bad_save = client.post(
        f"/api/tasks/{no_plan_done.id}/save-workflow",
        json={"name": "No Plan Replay", "executionMode": "replay_steps"},
    )
    assert bad_save.status_code == 400

    # Saving planned task in replay_steps preserves ordered_steps and executionMode
    good_save = client.post(
        f"/api/tasks/{planned_done.id}/save-workflow",
        json={"name": "Saved Replay WF", "executionMode": "replay_steps"},
    )
    assert good_save.status_code == 201
    body = good_save.json()
    assert body["executionMode"] == "replay_steps"
    assert [s["actionType"] for s in body["steps"]] == ["navigate", "extract"]


def test_replay_steps_runtime_url_override_static_url_and_verify_body_title_heading(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    from app.api.routes.tasks import get_task_orchestrator
    from app.main import app as fastapi_app
    from app.services.browser_engine import PlaywrightBrowserEngine
    from app.services.task_orchestrator import TaskOrchestrator

    page_a = tmp_path / "page_a.html"
    page_a.write_text(
        "<!doctype html><html><head><title>Page A</title></head><body><h1>Static Page A Heading</h1></body></html>",
        encoding="utf-8",
    )
    page_b = tmp_path / "page_b.html"
    page_b.write_text(
        "<!doctype html><html><head><title>Page B</title></head><body><h1>Runtime Page B Heading</h1></body></html>",
        encoding="utf-8",
    )
    url_a = page_a.resolve().as_uri()
    url_b = page_b.resolve().as_uri()

    # 1. Static URL replay + verify body (title & heading, NO url field required)
    static_wf = client.post(
        "/api/workflows",
        json={
            "name": "Static Replay With Verify Body",
            "promptTemplate": "Open URL and extract page title and main heading.",
            "executionMode": "replay_steps",
            "steps": [
                {
                    "id": "s1",
                    "title": "Navigate",
                    "actionType": "navigate",
                    "instruction": "Open page",
                    "target": url_a,
                },
                {
                    "id": "s2",
                    "title": "Extract Heading",
                    "actionType": "extract",
                    "instruction": "Extract main heading",
                    "target": "h1",
                },
                {
                    "id": "s3",
                    "title": "Verify Body",
                    "actionType": "verify",
                    "instruction": "Verify extracted records contain valid title and heading",
                    "target": "body",
                },
            ],
        },
    ).json()

    # 2. Imported workflow with static navigate target + {{url}} parameter -> runtime url overrides step 1
    param_wf = client.post(
        "/api/workflows",
        json={
            "name": "Replay test",
            "promptTemplate": "Open {{url}} and extract the page title and main heading.",
            "executionMode": "replay_steps",
            "parameters": [{"name": "url", "label": "url", "required": True}],
            "steps": [
                {
                    "id": "s1",
                    "title": "Navigate",
                    "actionType": "navigate",
                    "instruction": "The browser successfully loads https://example.com.",
                    "target": "https://example.com",
                },
                {
                    "id": "s2",
                    "title": "Extract Heading",
                    "actionType": "extract",
                    "instruction": "Extract main heading",
                    "target": "h1",
                },
                {
                    "id": "s3",
                    "title": "Verify Body",
                    "actionType": "verify",
                    "instruction": "Verify extracted records contain valid title and heading",
                    "target": "body",
                },
            ],
        },
    ).json()

    class ForbiddenAIRouter:
        async def generate_plan(self, *_args, **_kwargs):
            raise AssertionError("AI planner MUST NOT be called in replay_steps mode")

    engine = PlaywrightBrowserEngine(headless=True)
    orchestrator = TaskOrchestrator(ai_router=ForbiddenAIRouter(), browser_engine=engine)
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orchestrator

    # Historical task whose assertion text must remain untouched
    historical_task = Task(
        prompt="Historical task",
        status="completed",
        verifications_json=[
            {
                "id": "ver-hist-1",
                "label": "The browser successfully loads https://example.com.",
                "type": "assertion",
                "status": "passed",
                "detail": "Historical run",
                "timestamp": "2026-12-25T10:00:00Z",
            }
        ],
    )
    db_session.add(historical_task)
    db_session.commit()
    hist_id = historical_task.id

    try:
        # Static URL works and verify body passes without false missing-URL failure
        r_static = client.post(f"/api/workflows/{static_wf['id']}/run")
        assert r_static.status_code == 200
        b_static = r_static.json()
        assert b_static["status"] == "completed"
        assert "Static Page A Heading" in str(b_static["task"]["extractedData"])

        # Runtime url overrides hardcoded https://example.com in both navigation AND verification assertions
        r_param = client.post(
            f"/api/workflows/{param_wf['id']}/run",
            json={"parameters": {"url": url_b}},
        )
        assert r_param.status_code == 200
        b_param = r_param.json()
        assert b_param["status"] == "completed"
        assert "Runtime Page B Heading" in str(b_param["task"]["extractedData"])
        assert "Example Domain" not in str(b_param["task"]["extractedData"])
        ver_labels = [v["label"] for v in b_param["task"]["verifications"]]
        assert any(url_b in lbl for lbl in ver_labels)
        assert not any("https://example.com" in lbl for lbl in ver_labels)

        # Markdown-wrapped URL parameter is normalized to plain URL in plan, assertions, and logs
        from app.models.execution_log import ExecutionLog
        from sqlalchemy import select

        r_md = client.post(
            f"/api/workflows/{param_wf['id']}/run",
            json={"parameters": {"url": f"[{url_b}]({url_b})"}},
        )
        assert r_md.status_code == 200
        b_md = r_md.json()
        assert b_md["status"] == "completed"
        assert b_md["renderedPrompt"] == f"Open {url_b} and extract the page title and main heading."
        md_ver_labels = [v["label"] for v in b_md["task"]["verifications"]]
        assert any(url_b in lbl for lbl in md_ver_labels)
        assert not any("https://example.com" in lbl for lbl in md_ver_labels)
        assert not any(f"[{url_b}]" in lbl for lbl in md_ver_labels)
        wf_log = db_session.scalar(
            select(ExecutionLog).where(
                ExecutionLog.task_id == b_md["taskId"],
                ExecutionLog.source == "workflow",
            )
        )
        assert wf_log is not None
        assert wf_log.metadata_json["parameters"]["url"] == url_b

        # Historical task assertions remain completely unchanged
        db_session.expire_all()
        hist_after = db_session.get(Task, hist_id)
        assert hist_after is not None
        assert (
            hist_after.verifications_json[0]["label"]
            == "The browser successfully loads https://example.com."
        )

        # Invalid verification (explicitly requests extracting URLs when record has no URL) still fails
        fail_wf = client.post(
            "/api/workflows",
            json={
                "name": "Missing URL Extract Fail",
                "promptTemplate": "Open {{url}} and extract product URLs.",
                "executionMode": "replay_steps",
                "parameters": [{"name": "url", "label": "url", "required": True}],
                "steps": [
                    {
                        "id": "s1",
                        "title": "Navigate",
                        "actionType": "navigate",
                        "instruction": "Open page",
                        "target": "{{url}}",
                    },
                    {
                        "id": "s2",
                        "title": "Extract Heading",
                        "actionType": "extract",
                        "instruction": "Extract heading only",
                        "target": "h1",
                    },
                    {
                        "id": "s3",
                        "title": "Verify URLs",
                        "actionType": "verify",
                        "instruction": "Verify extracted records include valid URLs",
                        "target": "body",
                    },
                ],
            },
        ).json()
        r_fail = client.post(
            f"/api/workflows/{fail_wf['id']}/run",
            json={"parameters": {"url": url_b}},
        )
        assert r_fail.status_code == 200
        assert r_fail.json()["status"] == "failed"
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_workflow_url_parameter_normalization_in_ai_plan_and_replay_steps_logs(
    client: TestClient, db_session: Session
) -> None:
    from app.api.routes.tasks import get_task_orchestrator
    from app.main import app as fastapi_app
    from app.models.execution_log import ExecutionLog
    from sqlalchemy import select

    ai_wf = client.post(
        "/api/workflows",
        json={
            "name": "AI Plan URL Norm",
            "promptTemplate": "Open {{url}} and search for {{query}}.",
            "executionMode": "ai_plan",
            "parameters": [
                {"name": "url", "label": "URL", "required": True},
                {"name": "query", "label": "Query", "required": True},
            ],
        },
    ).json()

    replay_wf = client.post(
        "/api/workflows",
        json={
            "name": "Replay Steps URL Norm",
            "promptTemplate": "Open {{url}} and search for {{query}}.",
            "executionMode": "replay_steps",
            "parameters": [
                {"name": "url", "label": "URL", "required": True},
                {"name": "query", "label": "Query", "required": True},
            ],
            "steps": [
                {
                    "id": "s1",
                    "title": "Navigate",
                    "actionType": "navigate",
                    "instruction": "The browser successfully loads https://example.com.",
                    "target": "https://example.com",
                }
            ],
        },
    ).json()

    class NoopOrchestrator:
        async def run_task(self, db: Session, task: Task) -> Task:
            task.status = "completed"
            db.commit()
            db.refresh(task)
            return task

    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: NoopOrchestrator()
    try:
        variants = [
            "[https://www.wikipedia.org](https://www.wikipedia.org)",
            "[Wikipedia](https://www.wikipedia.org)",
            "<https://www.wikipedia.org>",
            "https://www.wikipedia.org",
        ]
        for raw_url in variants:
            for wf in (ai_wf, replay_wf):
                resp = client.post(
                    f"/api/workflows/{wf['id']}/run",
                    json={
                        "parameters": {"url": raw_url, "query": "[AI & ML]"},
                        "targetUrl": raw_url,
                    },
                )
                assert resp.status_code == 200
                body = resp.json()
                assert (
                    body["renderedPrompt"]
                    == "Open https://www.wikipedia.org and search for [AI & ML]."
                )
                assert body["task"]["targetUrl"] == "https://www.wikipedia.org"

                wf_log = db_session.scalar(
                    select(ExecutionLog).where(
                        ExecutionLog.task_id == body["taskId"],
                        ExecutionLog.source == "workflow",
                    )
                )
                assert wf_log is not None
                assert wf_log.metadata_json["parameters"] == {
                    "url": "https://www.wikipedia.org",
                    "query": "[AI & ML]",
                }
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_save_completed_task_as_workflow_and_prevent_duplicates_or_incomplete(
    client: TestClient, db_session: Session
) -> None:
    from app.api.routes.tasks import get_task_orchestrator
    from app.main import app as fastapi_app

    # 1. Incomplete, failed, and cancelled tasks must be rejected
    for bad_status in ("queued", "failed", "cancelled"):
        t_bad = Task(prompt=f"Task {bad_status}", status=bad_status)
        db_session.add(t_bad)
        db_session.commit()
        resp = client.post(
            f"/api/tasks/{t_bad.id}/save-workflow",
            json={"name": "Should Fail", "category": "Operations"},
        )
        assert resp.status_code == 400

    # 2. Missing task -> 404
    assert (
        client.post(
            "/api/tasks/task-missing/save-workflow",
            json={"name": "Missing", "category": "Operations"},
        ).status_code
        == 404
    )

    # 3. Completed task with validated plan_json -> creates workflow with source_task_id
    completed_task = Task(
        prompt="Open https://example.com and extract the main heading.",
        status="completed",
        duration_ms=4200,
        plan_json={
            "objective": "Extract main heading from example.com",
            "steps": [
                {
                    "step_number": 1,
                    "action": "navigate",
                    "target_description": "https://example.com",
                    "expected_outcome": "Example Domain loads",
                    "requires_approval": False,
                },
                {
                    "step_number": 2,
                    "action": "extract",
                    "target_description": "h1",
                    "expected_outcome": "Main heading extracted",
                    "requires_approval": False,
                },
            ],
        },
    )
    db_session.add(completed_task)
    db_session.commit()

    save_resp = client.post(
        f"/api/tasks/{completed_task.id}/save-workflow",
        json={
            "name": "Example Heading Extractor",
            "description": "Extract heading from example.com",
            "category": "Data Extraction",
        },
    )
    assert save_resp.status_code == 201
    wf = save_resp.json()
    wf_id = wf["id"]
    assert wf["name"] == "Example Heading Extractor"
    assert wf["category"] == "Data Extraction"
    assert wf["sourceTaskId"] == completed_task.id
    assert wf["promptTemplate"] == completed_task.prompt
    assert wf["estimatedDuration"] == "~4s"
    assert len(wf["steps"]) == 2
    assert wf["steps"][0]["actionType"] == "navigate"
    assert wf["steps"][1]["actionType"] == "extract"

    # 4. Duplicate save from the same task -> 409 Conflict
    dup_resp = client.post(
        f"/api/tasks/{completed_task.id}/save-workflow",
        json={"name": "Duplicate Attempt", "category": "Operations"},
    )
    assert dup_resp.status_code == 409

    # 5. Saved workflow can be edited and executed through existing APIs
    edit_resp = client.put(
        f"/api/workflows/{wf_id}",
        json={"name": "Example Heading Extractor v2"},
    )
    assert edit_resp.status_code == 200
    assert edit_resp.json()["name"] == "Example Heading Extractor v2"

    class FakeOrchestrator:
        async def run_task(self, db: Session, task: Task) -> Task:
            task.status = "completed"
            db.commit()
            db.refresh(task)
            return task

    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: FakeOrchestrator()
    try:
        run_resp = client.post(f"/api/workflows/{wf_id}/run")
        assert run_resp.status_code == 200
        assert run_resp.json()["status"] == "completed"
        assert run_resp.json()["workflowId"] == wf_id
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_save_completed_task_as_replay_steps_workflow(
    client: TestClient, db_session: Session
) -> None:
    no_plan_done = Task(prompt="Completed without plan", status="completed", plan_json=None)
    planned_done = Task(
        prompt="Open https://example.com and extract h1",
        status="completed",
        plan_json={
            "task_objective": "Extract h1",
            "ordered_steps": [
                {
                    "step_number": 1,
                    "action_type": "navigate",
                    "target_description": "https://example.com",
                    "expected_outcome": "Loaded",
                    "verification_criteria": "Loaded",
                },
                {
                    "step_number": 2,
                    "action_type": "extract",
                    "target_description": "h1",
                    "expected_outcome": "Extracted",
                    "verification_criteria": "Extracted",
                },
            ],
            "verification_criteria": ["Extracted"],
        },
    )
    db_session.add_all([no_plan_done, planned_done])
    db_session.commit()

    # Cannot save replay_steps when task has no plan
    bad_save = client.post(
        f"/api/tasks/{no_plan_done.id}/save-workflow",
        json={"name": "No Plan Replay", "executionMode": "replay_steps"},
    )
    assert bad_save.status_code == 400

    # Saving planned task in replay_steps preserves ordered_steps and executionMode
    good_save = client.post(
        f"/api/tasks/{planned_done.id}/save-workflow",
        json={"name": "Saved Replay WF", "executionMode": "replay_steps"},
    )
    assert good_save.status_code == 201
    body = good_save.json()
    assert body["executionMode"] == "replay_steps"
    assert [s["actionType"] for s in body["steps"]] == ["navigate", "extract"]


def test_replay_steps_runtime_url_override_static_url_and_verify_body_title_heading(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    from app.api.routes.tasks import get_task_orchestrator
    from app.main import app as fastapi_app
    from app.services.browser_engine import PlaywrightBrowserEngine
    from app.services.task_orchestrator import TaskOrchestrator

    page_a = tmp_path / "page_a.html"
    page_a.write_text(
        "<!doctype html><html><head><title>Page A</title></head><body><h1>Static Page A Heading</h1></body></html>",
        encoding="utf-8",
    )
    page_b = tmp_path / "page_b.html"
    page_b.write_text(
        "<!doctype html><html><head><title>Page B</title></head><body><h1>Runtime Page B Heading</h1></body></html>",
        encoding="utf-8",
    )
    url_a = page_a.resolve().as_uri()
    url_b = page_b.resolve().as_uri()

    # 1. Static URL replay + verify body (title & heading, NO url field required)
    static_wf = client.post(
        "/api/workflows",
        json={
            "name": "Static Replay With Verify Body",
            "promptTemplate": "Open URL and extract page title and main heading.",
            "executionMode": "replay_steps",
            "steps": [
                {
                    "id": "s1",
                    "title": "Navigate",
                    "actionType": "navigate",
                    "instruction": "Open page",
                    "target": url_a,
                },
                {
                    "id": "s2",
                    "title": "Extract Heading",
                    "actionType": "extract",
                    "instruction": "Extract main heading",
                    "target": "h1",
                },
                {
                    "id": "s3",
                    "title": "Verify Body",
                    "actionType": "verify",
                    "instruction": "Verify extracted records contain valid title and heading",
                    "target": "body",
                },
            ],
        },
    ).json()

    # 2. Imported workflow with static navigate target + {{url}} parameter -> runtime url overrides step 1
    param_wf = client.post(
        "/api/workflows",
        json={
            "name": "Replay test",
            "promptTemplate": "Open {{url}} and extract the page title and main heading.",
            "executionMode": "replay_steps",
            "parameters": [{"name": "url", "label": "url", "required": True}],
            "steps": [
                {
                    "id": "s1",
                    "title": "Navigate",
                    "actionType": "navigate",
                    "instruction": "The browser successfully loads https://example.com.",
                    "target": "https://example.com",
                },
                {
                    "id": "s2",
                    "title": "Extract Heading",
                    "actionType": "extract",
                    "instruction": "Extract main heading",
                    "target": "h1",
                },
                {
                    "id": "s3",
                    "title": "Verify Body",
                    "actionType": "verify",
                    "instruction": "Verify extracted records contain valid title and heading",
                    "target": "body",
                },
            ],
        },
    ).json()

    class ForbiddenAIRouter:
        async def generate_plan(self, *_args, **_kwargs):
            raise AssertionError("AI planner MUST NOT be called in replay_steps mode")

    engine = PlaywrightBrowserEngine(headless=True)
    orchestrator = TaskOrchestrator(ai_router=ForbiddenAIRouter(), browser_engine=engine)
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orchestrator

    # Historical task whose assertion text must remain untouched
    historical_task = Task(
        prompt="Historical task",
        status="completed",
        verifications_json=[
            {
                "id": "ver-hist-1",
                "label": "The browser successfully loads https://example.com.",
                "type": "assertion",
                "status": "passed",
                "detail": "Historical run",
                "timestamp": "2026-12-25T10:00:00Z",
            }
        ],
    )
    db_session.add(historical_task)
    db_session.commit()
    hist_id = historical_task.id

    try:
        # Static URL works and verify body passes without false missing-URL failure
        r_static = client.post(f"/api/workflows/{static_wf['id']}/run")
        assert r_static.status_code == 200
        b_static = r_static.json()
        assert b_static["status"] == "completed"
        assert "Static Page A Heading" in str(b_static["task"]["extractedData"])

        # Runtime url overrides hardcoded https://example.com in both navigation AND verification assertions
        r_param = client.post(
            f"/api/workflows/{param_wf['id']}/run",
            json={"parameters": {"url": url_b}},
        )
        assert r_param.status_code == 200
        b_param = r_param.json()
        assert b_param["status"] == "completed"
        assert "Runtime Page B Heading" in str(b_param["task"]["extractedData"])
        assert "Example Domain" not in str(b_param["task"]["extractedData"])
        ver_labels = [v["label"] for v in b_param["task"]["verifications"]]
        assert any(url_b in lbl for lbl in ver_labels)
        assert not any("https://example.com" in lbl for lbl in ver_labels)

        # Markdown-wrapped URL parameter is normalized to plain URL in plan, assertions, and logs
        from app.models.execution_log import ExecutionLog
        from sqlalchemy import select

        r_md = client.post(
            f"/api/workflows/{param_wf['id']}/run",
            json={"parameters": {"url": f"[{url_b}]({url_b})"}},
        )
        assert r_md.status_code == 200
        b_md = r_md.json()
        assert b_md["status"] == "completed"
        assert b_md["renderedPrompt"] == f"Open {url_b} and extract the page title and main heading."
        md_ver_labels = [v["label"] for v in b_md["task"]["verifications"]]
        assert any(url_b in lbl for lbl in md_ver_labels)
        assert not any("https://example.com" in lbl for lbl in md_ver_labels)
        assert not any(f"[{url_b}]" in lbl for lbl in md_ver_labels)
        wf_log = db_session.scalar(
            select(ExecutionLog).where(
                ExecutionLog.task_id == b_md["taskId"],
                ExecutionLog.source == "workflow",
            )
        )
        assert wf_log is not None
        assert wf_log.metadata_json["parameters"]["url"] == url_b

        # Historical task assertions remain completely unchanged
        db_session.expire_all()
        hist_after = db_session.get(Task, hist_id)
        assert hist_after is not None
        assert (
            hist_after.verifications_json[0]["label"]
            == "The browser successfully loads https://example.com."
        )

        # Invalid verification (explicitly requests extracting URLs when record has no URL) still fails
        fail_wf = client.post(
            "/api/workflows",
            json={
                "name": "Missing URL Extract Fail",
                "promptTemplate": "Open {{url}} and extract product URLs.",
                "executionMode": "replay_steps",
                "parameters": [{"name": "url", "label": "url", "required": True}],
                "steps": [
                    {
                        "id": "s1",
                        "title": "Navigate",
                        "actionType": "navigate",
                        "instruction": "Open page",
                        "target": "{{url}}",
                    },
                    {
                        "id": "s2",
                        "title": "Extract Heading",
                        "actionType": "extract",
                        "instruction": "Extract heading only",
                        "target": "h1",
                    },
                    {
                        "id": "s3",
                        "title": "Verify URLs",
                        "actionType": "verify",
                        "instruction": "Verify extracted records include valid URLs",
                        "target": "body",
                    },
                ],
            },
        ).json()
        r_fail = client.post(
            f"/api/workflows/{fail_wf['id']}/run",
            json={"parameters": {"url": url_b}},
        )
        assert r_fail.status_code == 200
        assert r_fail.json()["status"] == "failed"
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_workflow_url_parameter_normalization_in_ai_plan_and_replay_steps_logs(
    client: TestClient, db_session: Session
) -> None:
    from app.api.routes.tasks import get_task_orchestrator
    from app.main import app as fastapi_app
    from app.models.execution_log import ExecutionLog
    from sqlalchemy import select

    ai_wf = client.post(
        "/api/workflows",
        json={
            "name": "AI Plan URL Norm",
            "promptTemplate": "Open {{url}} and search for {{query}}.",
            "executionMode": "ai_plan",
            "parameters": [
                {"name": "url", "label": "URL", "required": True},
                {"name": "query", "label": "Query", "required": True},
            ],
        },
    ).json()

    replay_wf = client.post(
        "/api/workflows",
        json={
            "name": "Replay Steps URL Norm",
            "promptTemplate": "Open {{url}} and search for {{query}}.",
            "executionMode": "replay_steps",
            "parameters": [
                {"name": "url", "label": "URL", "required": True},
                {"name": "query", "label": "Query", "required": True},
            ],
            "steps": [
                {
                    "id": "s1",
                    "title": "Navigate",
                    "actionType": "navigate",
                    "instruction": "The browser successfully loads https://example.com.",
                    "target": "https://example.com",
                }
            ],
        },
    ).json()

    class NoopOrchestrator:
        async def run_task(self, db: Session, task: Task) -> Task:
            task.status = "completed"
            db.commit()
            db.refresh(task)
            return task

    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: NoopOrchestrator()
    try:
        variants = [
            "[https://www.wikipedia.org](https://www.wikipedia.org)",
            "[Wikipedia](https://www.wikipedia.org)",
            "<https://www.wikipedia.org>",
            "https://www.wikipedia.org",
        ]
        for raw_url in variants:
            for wf in (ai_wf, replay_wf):
                resp = client.post(
                    f"/api/workflows/{wf['id']}/run",
                    json={
                        "parameters": {"url": raw_url, "query": "[AI & ML]"},
                        "targetUrl": raw_url,
                    },
                )
                assert resp.status_code == 200
                body = resp.json()
                assert (
                    body["renderedPrompt"]
                    == "Open https://www.wikipedia.org and search for [AI & ML]."
                )
                assert body["task"]["targetUrl"] == "https://www.wikipedia.org"

                wf_log = db_session.scalar(
                    select(ExecutionLog).where(
                        ExecutionLog.task_id == body["taskId"],
                        ExecutionLog.source == "workflow",
                    )
                )
                assert wf_log is not None
                assert wf_log.metadata_json["parameters"] == {
                    "url": "https://www.wikipedia.org",
                    "query": "[AI & ML]",
                }
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_list_workflow_runs_analytics_pagination_and_empty_state(
    client: TestClient, db_session: Session
) -> None:
    assert client.get("/api/workflows/wf-missing/runs").status_code == 404

    wf = Workflow(
        name="History Test Workflow",
        prompt_template="Run test",
    )
    db_session.add(wf)
    db_session.commit()

    # Empty runs initially
    empty_resp = client.get(f"/api/workflows/{wf.id}/runs")
    assert empty_resp.status_code == 200
    empty_data = empty_resp.json()
    assert empty_data["total"] == 0
    assert empty_data["hasMore"] is False
    assert empty_data["stats"]["totalRuns"] == 0
    assert empty_data["stats"]["successfulRuns"] == 0
    assert empty_data["stats"]["failedRuns"] == 0
    assert empty_data["stats"]["successRate"] is None
    assert empty_data["runs"] == []

    # Insert 3 runs (2 completed, 1 failed) with distinct created_at timestamps
    base = datetime(2026, 12, 25, 10, 0, 0, tzinfo=timezone.utc)
    t1 = Task(
        prompt="Run 1",
        workflow_id=wf.id,
        status="completed",
        duration_ms=1200,
        created_at=base,
        started_at=base,
        completed_at=base + timedelta(seconds=1),
    )
    t2 = Task(
        prompt="Run 2",
        workflow_id=wf.id,
        status="failed",
        duration_ms=800,
        error_message="Element not found",
        created_at=base + timedelta(minutes=5),
        started_at=base + timedelta(minutes=5),
        completed_at=base + timedelta(minutes=5, seconds=1),
    )
    t3 = Task(
        prompt="Run 3",
        workflow_id=wf.id,
        status="completed",
        duration_ms=1500,
        created_at=base + timedelta(minutes=10),
        started_at=base + timedelta(minutes=10),
        completed_at=base + timedelta(minutes=10, seconds=2),
    )
    db_session.add_all([t1, t2, t3])
    db_session.commit()

    # Page 1: limit=2, offset=0 -> newest first (t3, t2)
    p1 = client.get(f"/api/workflows/{wf.id}/runs", params={"limit": 2, "offset": 0})
    assert p1.status_code == 200
    d1 = p1.json()
    assert d1["total"] == 3
    assert d1["hasMore"] is True
    assert d1["stats"]["totalRuns"] == 3
    assert d1["stats"]["successfulRuns"] == 2
    assert d1["stats"]["failedRuns"] == 1
    assert d1["stats"]["successRate"] == 66.7
    assert d1["stats"]["lastRunAt"] is not None
    assert [r["taskId"] for r in d1["runs"]] == [t3.id, t2.id]
    assert d1["runs"][1]["errorMessage"] == "Element not found"
    assert d1["runs"][0]["durationMs"] == 1500

    # Page 2: limit=2, offset=2 -> oldest (t1)
    p2 = client.get(f"/api/workflows/{wf.id}/runs", params={"limit": 2, "offset": 2})
    assert p2.status_code == 200
    d2 = p2.json()
    assert d2["hasMore"] is False
    assert [r["taskId"] for r in d2["runs"]] == [t1.id]


def test_workflow_replay_steps_executes_without_ai_planner_and_validates_steps(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    from app.api.routes.tasks import get_task_orchestrator
    from app.main import app as fastapi_app
    from app.services.browser_engine import PlaywrightBrowserEngine
    from app.services.task_orchestrator import TaskOrchestrator

    html_file = tmp_path / "wf_replay.html"
    html_file.write_text(
        "<!doctype html><html><body><h1>Workflow Replay Heading</h1><button id='delete-account'>Delete</button></body></html>",
        encoding="utf-8",
    )
    local_url = html_file.resolve().as_uri()

    # 1. Invalid/empty steps in replay_steps mode -> rejected at create & update (400)
    empty_resp = client.post(
        "/api/workflows",
        json={
            "name": "Empty Replay WF",
            "promptTemplate": "Open page",
            "executionMode": "replay_steps",
            "steps": [],
        },
    )
    assert empty_resp.status_code == 400
    assert "no saved steps" in empty_resp.json()["detail"].lower()

    bad_action_resp = client.post(
        "/api/workflows",
        json={
            "name": "Bad Action WF",
            "promptTemplate": "Open page",
            "executionMode": "replay_steps",
            "steps": [
                {
                    "id": "s1",
                    "title": "Unknown",
                    "actionType": "unknown_action",
                    "instruction": "Do unknown",
                }
            ],
        },
    )
    assert bad_action_resp.status_code == 400

    # Creating as ai_plan with no steps succeeds, but switching to replay_steps without steps -> 400
    ai_wf = client.post(
        "/api/workflows",
        json={"name": "AI Only", "promptTemplate": "Open page", "executionMode": "ai_plan"},
    ).json()
    assert (
        client.put(f"/api/workflows/{ai_wf['id']}", json={"executionMode": "replay_steps"}).status_code
        == 400
    )

    # 2. Valid replay_steps workflow -> executes in order without AI planner
    wf_resp = client.post(
        "/api/workflows",
        json={
            "name": "Local Replay WF",
            "description": "Extract heading from local fixture",
            "promptTemplate": "Open {{url}} and extract h1",
            "executionMode": "replay_steps",
            "parameters": [{"name": "url", "label": "URL", "required": True}],
            "steps": [
                {
                    "id": "s1",
                    "title": "Navigate",
                    "actionType": "navigate",
                    "instruction": "Load local page",
                    "target": "{{url}}",
                },
                {
                    "id": "s2",
                    "title": "Extract H1",
                    "actionType": "extract",
                    "instruction": "Extract heading",
                    "target": "h1",
                },
                {
                    "id": "s3",
                    "title": "Verify H1",
                    "actionType": "verify",
                    "instruction": "Verify heading visible",
                    "target": "h1",
                },
            ],
        },
    )
    assert wf_resp.status_code == 201
    wf_id = wf_resp.json()["id"]
    original_steps = wf_resp.json()["steps"]

    class ForbiddenAIRouter:
        async def generate_plan(self, *_args, **_kwargs):
            raise AssertionError("AI planner MUST NOT be called in replay_steps mode")

    engine = PlaywrightBrowserEngine(headless=True)
    orchestrator = TaskOrchestrator(ai_router=ForbiddenAIRouter(), browser_engine=engine)
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orchestrator

    try:
        r1 = client.post(
            f"/api/workflows/{wf_id}/run",
            json={"parameters": {"url": local_url}},
        )
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["status"] == "completed"
        assert b1["runCount"] == 1
        assert b1["lastRunAt"] is not None
        assert b1["task"]["workflowId"] == wf_id
        assert [s["action"] for s in b1["task"]["steps"]] == ["navigate", "extract", "verify"]
        assert "Workflow Replay Heading" in str(b1["task"]["extractedData"])

        # Second run creates a new Task and increments runCount
        r2 = client.post(
            f"/api/workflows/{wf_id}/run",
            json={"parameters": {"url": local_url}},
        )
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["taskId"] != b1["taskId"]
        assert b2["runCount"] == 2

        # Saved workflow steps remain unchanged
        wf_after = client.get(f"/api/workflows/{wf_id}").json()
        assert wf_after["steps"] == original_steps

        # 3. Approval gate remains active for sensitive actions in replay_steps
        sensitive_wf = client.post(
            "/api/workflows",
            json={
                "name": "Sensitive Replay WF",
                "promptTemplate": "Delete account",
                "executionMode": "replay_steps",
                "steps": [
                    {
                        "id": "s1",
                        "title": "Navigate",
                        "actionType": "navigate",
                        "instruction": "Load page",
                        "target": local_url,
                    },
                    {
                        "id": "s2",
                        "title": "Click Delete",
                        "actionType": "click",
                        "instruction": "Click delete account button",
                        "target": "button#delete-account",
                    },
                ],
            },
        ).json()
        sens_run = client.post(f"/api/workflows/{sensitive_wf['id']}/run")
        assert sens_run.status_code == 200
        assert sens_run.json()["status"] == "awaiting_approval"
        assert sens_run.json()["task"]["pendingApprovalStep"] == 2
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_save_completed_task_as_replay_steps_workflow(
    client: TestClient, db_session: Session
) -> None:
    no_plan_done = Task(prompt="Completed without plan", status="completed", plan_json=None)
    planned_done = Task(
        prompt="Open https://example.com and extract h1",
        status="completed",
        plan_json={
            "task_objective": "Extract h1",
            "ordered_steps": [
                {
                    "step_number": 1,
                    "action_type": "navigate",
                    "target_description": "https://example.com",
                    "expected_outcome": "Loaded",
                    "verification_criteria": "Loaded",
                },
                {
                    "step_number": 2,
                    "action_type": "extract",
                    "target_description": "h1",
                    "expected_outcome": "Extracted",
                    "verification_criteria": "Extracted",
                },
            ],
            "verification_criteria": ["Extracted"],
        },
    )
    db_session.add_all([no_plan_done, planned_done])
    db_session.commit()

    # Cannot save replay_steps when task has no plan
    bad_save = client.post(
        f"/api/tasks/{no_plan_done.id}/save-workflow",
        json={"name": "No Plan Replay", "executionMode": "replay_steps"},
    )
    assert bad_save.status_code == 400

    # Saving planned task in replay_steps preserves ordered_steps and executionMode
    good_save = client.post(
        f"/api/tasks/{planned_done.id}/save-workflow",
        json={"name": "Saved Replay WF", "executionMode": "replay_steps"},
    )
    assert good_save.status_code == 201
    body = good_save.json()
    assert body["executionMode"] == "replay_steps"
    assert [s["actionType"] for s in body["steps"]] == ["navigate", "extract"]


def test_replay_steps_runtime_url_override_static_url_and_verify_body_title_heading(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    from app.api.routes.tasks import get_task_orchestrator
    from app.main import app as fastapi_app
    from app.services.browser_engine import PlaywrightBrowserEngine
    from app.services.task_orchestrator import TaskOrchestrator

    page_a = tmp_path / "page_a.html"
    page_a.write_text(
        "<!doctype html><html><head><title>Page A</title></head><body><h1>Static Page A Heading</h1></body></html>",
        encoding="utf-8",
    )
    page_b = tmp_path / "page_b.html"
    page_b.write_text(
        "<!doctype html><html><head><title>Page B</title></head><body><h1>Runtime Page B Heading</h1></body></html>",
        encoding="utf-8",
    )
    url_a = page_a.resolve().as_uri()
    url_b = page_b.resolve().as_uri()

    # 1. Static URL replay + verify body (title & heading, NO url field required)
    static_wf = client.post(
        "/api/workflows",
        json={
            "name": "Static Replay With Verify Body",
            "promptTemplate": "Open URL and extract page title and main heading.",
            "executionMode": "replay_steps",
            "steps": [
                {
                    "id": "s1",
                    "title": "Navigate",
                    "actionType": "navigate",
                    "instruction": "Open page",
                    "target": url_a,
                },
                {
                    "id": "s2",
                    "title": "Extract Heading",
                    "actionType": "extract",
                    "instruction": "Extract main heading",
                    "target": "h1",
                },
                {
                    "id": "s3",
                    "title": "Verify Body",
                    "actionType": "verify",
                    "instruction": "Verify extracted records contain valid title and heading",
                    "target": "body",
                },
            ],
        },
    ).json()

    # 2. Imported workflow with static navigate target + {{url}} parameter -> runtime url overrides step 1
    param_wf = client.post(
        "/api/workflows",
        json={
            "name": "Replay test",
            "promptTemplate": "Open {{url}} and extract the page title and main heading.",
            "executionMode": "replay_steps",
            "parameters": [{"name": "url", "label": "url", "required": True}],
            "steps": [
                {
                    "id": "s1",
                    "title": "Navigate",
                    "actionType": "navigate",
                    "instruction": "The browser successfully loads https://example.com.",
                    "target": "https://example.com",
                },
                {
                    "id": "s2",
                    "title": "Extract Heading",
                    "actionType": "extract",
                    "instruction": "Extract main heading",
                    "target": "h1",
                },
                {
                    "id": "s3",
                    "title": "Verify Body",
                    "actionType": "verify",
                    "instruction": "Verify extracted records contain valid title and heading",
                    "target": "body",
                },
            ],
        },
    ).json()

    class ForbiddenAIRouter:
        async def generate_plan(self, *_args, **_kwargs):
            raise AssertionError("AI planner MUST NOT be called in replay_steps mode")

    engine = PlaywrightBrowserEngine(headless=True)
    orchestrator = TaskOrchestrator(ai_router=ForbiddenAIRouter(), browser_engine=engine)
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orchestrator

    # Historical task whose assertion text must remain untouched
    historical_task = Task(
        prompt="Historical task",
        status="completed",
        verifications_json=[
            {
                "id": "ver-hist-1",
                "label": "The browser successfully loads https://example.com.",
                "type": "assertion",
                "status": "passed",
                "detail": "Historical run",
                "timestamp": "2026-12-25T10:00:00Z",
            }
        ],
    )
    db_session.add(historical_task)
    db_session.commit()
    hist_id = historical_task.id

    try:
        # Static URL works and verify body passes without false missing-URL failure
        r_static = client.post(f"/api/workflows/{static_wf['id']}/run")
        assert r_static.status_code == 200
        b_static = r_static.json()
        assert b_static["status"] == "completed"
        assert "Static Page A Heading" in str(b_static["task"]["extractedData"])

        # Runtime url overrides hardcoded https://example.com in both navigation AND verification assertions
        r_param = client.post(
            f"/api/workflows/{param_wf['id']}/run",
            json={"parameters": {"url": url_b}},
        )
        assert r_param.status_code == 200
        b_param = r_param.json()
        assert b_param["status"] == "completed"
        assert "Runtime Page B Heading" in str(b_param["task"]["extractedData"])
        assert "Example Domain" not in str(b_param["task"]["extractedData"])
        ver_labels = [v["label"] for v in b_param["task"]["verifications"]]
        assert any(url_b in lbl for lbl in ver_labels)
        assert not any("https://example.com" in lbl for lbl in ver_labels)

        # Markdown-wrapped URL parameter is normalized to plain URL in plan, assertions, and logs
        from app.models.execution_log import ExecutionLog
        from sqlalchemy import select

        r_md = client.post(
            f"/api/workflows/{param_wf['id']}/run",
            json={"parameters": {"url": f"[{url_b}]({url_b})"}},
        )
        assert r_md.status_code == 200
        b_md = r_md.json()
        assert b_md["status"] == "completed"
        assert b_md["renderedPrompt"] == f"Open {url_b} and extract the page title and main heading."
        md_ver_labels = [v["label"] for v in b_md["task"]["verifications"]]
        assert any(url_b in lbl for lbl in md_ver_labels)
        assert not any("https://example.com" in lbl for lbl in md_ver_labels)
        assert not any(f"[{url_b}]" in lbl for lbl in md_ver_labels)
        wf_log = db_session.scalar(
            select(ExecutionLog).where(
                ExecutionLog.task_id == b_md["taskId"],
                ExecutionLog.source == "workflow",
            )
        )
        assert wf_log is not None
        assert wf_log.metadata_json["parameters"]["url"] == url_b

        # Historical task assertions remain completely unchanged
        db_session.expire_all()
        hist_after = db_session.get(Task, hist_id)
        assert hist_after is not None
        assert (
            hist_after.verifications_json[0]["label"]
            == "The browser successfully loads https://example.com."
        )

        # Invalid verification (explicitly requests extracting URLs when record has no URL) still fails
        fail_wf = client.post(
            "/api/workflows",
            json={
                "name": "Missing URL Extract Fail",
                "promptTemplate": "Open {{url}} and extract product URLs.",
                "executionMode": "replay_steps",
                "parameters": [{"name": "url", "label": "url", "required": True}],
                "steps": [
                    {
                        "id": "s1",
                        "title": "Navigate",
                        "actionType": "navigate",
                        "instruction": "Open page",
                        "target": "{{url}}",
                    },
                    {
                        "id": "s2",
                        "title": "Extract Heading",
                        "actionType": "extract",
                        "instruction": "Extract heading only",
                        "target": "h1",
                    },
                    {
                        "id": "s3",
                        "title": "Verify URLs",
                        "actionType": "verify",
                        "instruction": "Verify extracted records include valid URLs",
                        "target": "body",
                    },
                ],
            },
        ).json()
        r_fail = client.post(
            f"/api/workflows/{fail_wf['id']}/run",
            json={"parameters": {"url": url_b}},
        )
        assert r_fail.status_code == 200
        assert r_fail.json()["status"] == "failed"
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_workflow_url_parameter_normalization_in_ai_plan_and_replay_steps_logs(
    client: TestClient, db_session: Session
) -> None:
    from app.api.routes.tasks import get_task_orchestrator
    from app.main import app as fastapi_app
    from app.models.execution_log import ExecutionLog
    from sqlalchemy import select

    ai_wf = client.post(
        "/api/workflows",
        json={
            "name": "AI Plan URL Norm",
            "promptTemplate": "Open {{url}} and search for {{query}}.",
            "executionMode": "ai_plan",
            "parameters": [
                {"name": "url", "label": "URL", "required": True},
                {"name": "query", "label": "Query", "required": True},
            ],
        },
    ).json()

    replay_wf = client.post(
        "/api/workflows",
        json={
            "name": "Replay Steps URL Norm",
            "promptTemplate": "Open {{url}} and search for {{query}}.",
            "executionMode": "replay_steps",
            "parameters": [
                {"name": "url", "label": "URL", "required": True},
                {"name": "query", "label": "Query", "required": True},
            ],
            "steps": [
                {
                    "id": "s1",
                    "title": "Navigate",
                    "actionType": "navigate",
                    "instruction": "The browser successfully loads https://example.com.",
                    "target": "https://example.com",
                }
            ],
        },
    ).json()

    class NoopOrchestrator:
        async def run_task(self, db: Session, task: Task) -> Task:
            task.status = "completed"
            db.commit()
            db.refresh(task)
            return task

    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: NoopOrchestrator()
    try:
        variants = [
            "[https://www.wikipedia.org](https://www.wikipedia.org)",
            "[Wikipedia](https://www.wikipedia.org)",
            "<https://www.wikipedia.org>",
            "https://www.wikipedia.org",
        ]
        for raw_url in variants:
            for wf in (ai_wf, replay_wf):
                resp = client.post(
                    f"/api/workflows/{wf['id']}/run",
                    json={
                        "parameters": {"url": raw_url, "query": "[AI & ML]"},
                        "targetUrl": raw_url,
                    },
                )
                assert resp.status_code == 200
                body = resp.json()
                assert (
                    body["renderedPrompt"]
                    == "Open https://www.wikipedia.org and search for [AI & ML]."
                )
                assert body["task"]["targetUrl"] == "https://www.wikipedia.org"

                wf_log = db_session.scalar(
                    select(ExecutionLog).where(
                        ExecutionLog.task_id == body["taskId"],
                        ExecutionLog.source == "workflow",
                    )
                )
                assert wf_log is not None
                assert wf_log.metadata_json["parameters"] == {
                    "url": "https://www.wikipedia.org",
                    "query": "[AI & ML]",
                }
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)
