from pathlib import Path
from typing import Any, Dict, Optional

from fastapi.testclient import TestClient
import openpyxl
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.routes.tasks import get_task_orchestrator
from app.main import app as fastapi_app
from app.models.execution_log import ExecutionLog
from app.schemas.plan import PlannedStep, TaskExecutionPlan
from app.services.ai_router import AIProviderRouter, BaseAIProvider
from app.services.browser_engine import get_browser_engine
from app.services.excel_engine import ExcelAutomationEngine
from app.services.task_orchestrator import TaskOrchestrator


class _DeterministicPlanner(BaseAIProvider):
    provider_name = "gemini"

    def __init__(self, plan: TaskExecutionPlan) -> None:
        self._plan = plan

    async def generate_plan(
        self, instruction: str, context: Optional[Dict[str, Any]] = None
    ) -> TaskExecutionPlan:
        return self._plan


def _override_orchestrator(
    plan: TaskExecutionPlan, excel_engine: ExcelAutomationEngine
) -> None:
    router = AIProviderRouter(primary=_DeterministicPlanner(plan))
    orchestrator = TaskOrchestrator(
        ai_router=router,
        browser_engine=get_browser_engine(),
        excel_engine=excel_engine,
    )
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orchestrator


def test_orchestrator_excel_create_write_format_save_and_openpyxl_verify(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    allowed = tmp_path / "excel_out"
    allowed.mkdir()
    target_file = allowed / "internship_tracker.xlsx"

    plan = TaskExecutionPlan(
        task_objective="Create Internship Tracker workbook with 3 sample records, format header, and save.",
        ordered_steps=[
            PlannedStep(
                step_number=1,
                action_type="excel_create",
                target_description="Internship Tracker",
                expected_outcome="Created sheet Internship Tracker",
                verification_criteria="Sheet exists",
            ),
            PlannedStep(
                step_number=2,
                action_type="excel_write",
                target_description="A1:D1",
                input_value='[["Name", "Company", "Role", "Status"]]',
                expected_outcome="Headers written",
                verification_criteria="A1:D1 contains headers",
            ),
            PlannedStep(
                step_number=3,
                action_type="excel_write",
                target_description="A2:D4",
                input_value='[["Aarav", "Acme", "SWE Intern", "Applied"], ["Diya", "Globex", "ML Intern", "Interview"], ["Kabir", "Initech", "Backend Intern", "Offer"]]',
                expected_outcome="Three records written",
                verification_criteria="A2:D4 populated",
            ),
            PlannedStep(
                step_number=4,
                action_type="excel_format",
                target_description="A1:D1",
                input_value="bold=true",
                expected_outcome="Header formatted bold",
                verification_criteria="A1:D1 bold",
            ),
            PlannedStep(
                step_number=5,
                action_type="excel_save",
                target_description="internship_tracker.xlsx",
                expected_outcome="Workbook saved",
                verification_criteria="File exists on disk",
            ),
        ],
        verification_criteria=["Internship Tracker saved and verified via openpyxl"],
        provider="gemini",
        model="gemini-3.5-flash-lite",
    )

    excel_engine = ExcelAutomationEngine(allowed_roots=[allowed], visible=False)
    _override_orchestrator(plan, excel_engine)
    try:
        resp = client.post(
            "/api/tasks",
            json={
                "prompt": "Create an Excel sheet named Internship Tracker. Add columns Name, Company, Role and Status. Enter three sample records, format the header and save it.",
                "mode": "autonomous",
                "auto_run": True,
            },
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data["status"] == "completed"
        assert data["sessionId"] is None  # Browser was not launched for pure Excel task
        assert len(data["steps"]) == 5
        assert all(s["status"] == "completed" for s in data["steps"])
        assert data["targetUrl"] == str(target_file.resolve())
        assert data["structuredResults"]["type"] == "table"
        record = data["extractedData"][0]
        assert record["workbook_path"] == str(target_file.resolve())
        assert record["sheet"] == "Internship Tracker"
        assert record["A1"] == "Name"
        assert record["B2"] == "Acme"
        assert record["D4"] == "Offer"
        assert data["verifications"][0]["status"] == "passed"
        assert "openpyxl" in data["verifications"][0]["label"].lower()

        # Verify DB persistence via GET /api/tasks/{id}
        fetched = client.get(f"/api/tasks/{data['id']}")
        assert fetched.status_code == 200
        assert fetched.json()["status"] == "completed"
        assert fetched.json()["extractedData"][0]["A2"] == "Aarav"

        logs = list(
            db_session.scalars(
                select(ExecutionLog).where(ExecutionLog.task_id == data["id"])
            ).all()
        )
        assert any(log.source == "excel_engine" for log in logs)
    finally:
        excel_engine.shutdown()
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_orchestrator_excel_overwrite_requires_approval_and_resumes(
    client: TestClient, tmp_path: Path
) -> None:
    allowed = tmp_path / "approval_ws"
    allowed.mkdir()
    existing_file = allowed / "existing.xlsx"

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    ws["A1"] = "OldValue"
    wb.save(str(existing_file))
    wb.close()

    plan = TaskExecutionPlan(
        task_objective="Open existing workbook, update A1, and save.",
        ordered_steps=[
            PlannedStep(
                step_number=1,
                action_type="excel_open",
                target_description="existing.xlsx",
                expected_outcome="Opened existing workbook",
                verification_criteria="Workbook open",
            ),
            PlannedStep(
                step_number=2,
                action_type="excel_write",
                target_description="A1",
                input_value="UpdatedValue",
                expected_outcome="Updated A1",
                verification_criteria="A1 is UpdatedValue",
            ),
            PlannedStep(
                step_number=3,
                action_type="excel_save",
                target_description="existing.xlsx",
                expected_outcome="Saved workbook",
                verification_criteria="Saved to disk",
            ),
        ],
        verification_criteria=["Workbook updated after human approval"],
    )

    excel_engine = ExcelAutomationEngine(allowed_roots=[allowed], visible=False)
    _override_orchestrator(plan, excel_engine)
    try:
        create_resp = client.post(
            "/api/tasks",
            json={"prompt": "Update existing.xlsx A1", "mode": "supervised"},
        )
        task_id = create_resp.json()["id"]

        run_resp = client.post(f"/api/tasks/{task_id}/run")
        assert run_resp.status_code == 200
        paused = run_resp.json()
        assert paused["status"] == "awaiting_approval"
        assert paused["pendingApprovalStep"] == 3
        assert paused["steps"][0]["status"] == "completed"
        assert paused["steps"][1]["status"] == "completed"
        assert paused["steps"][2]["status"] == "awaiting_approval"
        assert "overwriting existing excel workbook" in paused["errorMessage"].lower()

        approve_resp = client.post(
            f"/api/tasks/{task_id}/approve",
            json={"approve": True, "step_number": 3},
        )
        assert approve_resp.status_code == 200
        completed = approve_resp.json()
        assert completed["status"] == "completed"
        assert completed["extractedData"][0]["A1"] == "UpdatedValue"
    finally:
        excel_engine.shutdown()
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_orchestrator_excel_outside_allowed_dir_fails_and_cleans_up(
    client: TestClient, tmp_path: Path
) -> None:
    allowed = tmp_path / "sandboxed_excel"
    allowed.mkdir()
    outside = tmp_path / "outside.xlsx"

    plan = TaskExecutionPlan(
        task_objective="Attempt unauthorized Excel save outside allowed directory.",
        ordered_steps=[
            PlannedStep(
                step_number=1,
                action_type="excel_create",
                target_description="Sheet1",
                expected_outcome="Created",
                verification_criteria="Created",
            ),
            PlannedStep(
                step_number=2,
                action_type="excel_save",
                target_description=str(outside),
                expected_outcome="Save outside allowed root",
                verification_criteria="Saved",
            ),
        ],
        verification_criteria=["Should fail security check"],
    )

    excel_engine = ExcelAutomationEngine(allowed_roots=[allowed], visible=False)
    _override_orchestrator(plan, excel_engine)
    try:
        resp = client.post(
            "/api/tasks",
            json={"prompt": "Save workbook outside allowed dir", "auto_run": True},
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data["status"] == "failed"
        assert data["steps"][0]["status"] == "completed"
        assert data["steps"][1]["status"] == "failed"
        assert "outside allowed excel directories" in data["errorMessage"].lower()
        assert not outside.exists()
    finally:
        excel_engine.shutdown()
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_orchestrator_excel_sheet_qualified_ranges_with_spaces(
    client: TestClient, tmp_path: Path
) -> None:
    allowed = tmp_path / "qualified_orch"
    allowed.mkdir()
    target_file = allowed / "qualified_tracker.xlsx"

    plan = TaskExecutionPlan(
        task_objective="Create Internship Tracker using sheet-qualified ranges.",
        ordered_steps=[
            PlannedStep(
                step_number=1,
                action_type="excel_create",
                target_description="Internship Tracker",
                expected_outcome="Created sheet",
                verification_criteria="Sheet exists",
            ),
            PlannedStep(
                step_number=2,
                action_type="excel_write",
                target_description="Internship Tracker!A1:D1",
                input_value="Name,Company,Role,Status",
                expected_outcome="Headers written",
                verification_criteria="Headers in A1:D1",
            ),
            PlannedStep(
                step_number=3,
                action_type="excel_write",
                target_description="'Internship Tracker'!A2:D2",
                input_value="Alice,Acme,SWE,Applied",
                expected_outcome="Row written",
                verification_criteria="Row in A2:D2",
            ),
            PlannedStep(
                step_number=4,
                action_type="excel_format",
                target_description="Internship Tracker!A1:D1",
                input_value="bold=true",
                expected_outcome="Header formatted",
                verification_criteria="Bold header",
            ),
            PlannedStep(
                step_number=5,
                action_type="excel_save",
                target_description="qualified_tracker.xlsx",
                expected_outcome="Saved",
                verification_criteria="Saved",
            ),
        ],
        verification_criteria=["Sheet-qualified ranges executed and verified"],
    )

    excel_engine = ExcelAutomationEngine(allowed_roots=[allowed], visible=False)
    _override_orchestrator(plan, excel_engine)
    try:
        resp = client.post(
            "/api/tasks",
            json={"prompt": "Create Internship Tracker with qualified ranges", "auto_run": True},
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data["status"] == "completed"
        assert data["targetUrl"] == str(target_file.resolve())
        assert data["verifications"][0]["status"] == "passed"
        assert data["extractedData"][0]["Internship Tracker!A1"] == "Name"
        assert data["extractedData"][0]["Internship Tracker!D2"] == "Applied"
    finally:
        excel_engine.shutdown()
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_excel_overwrite_approval_preserves_written_cells_across_new_orchestrator_instance(
    client: TestClient, tmp_path: Path
) -> None:
    """
    Regression test for the bug where pausing at excel_save (overwrite approval) and
    resuming in a new HTTP request (new TaskOrchestrator instance) lost the active
    Excel COM session and saved an empty workbook over the target file.
    """
    import json

    allowed = tmp_path / "excel_out"
    allowed.mkdir()
    target_file = allowed / "OPPO_A78_Cases.xlsx"
    # Pre-create an empty file to trigger the overwrite approval gate on excel_save
    wb_init = openpyxl.Workbook()
    wb_init.save(str(target_file))
    wb_init.close()

    rows = [
        ["Flipkart SmartBuy OPPO A78 5G Case", "₹299", "https://www.flipkart.com/p/1"],
        ["PHONE WALEY OPPO A78 5G Cover", "₹189", "https://www.flipkart.com/p/2"],
        ["Mobiclonics Oppo A78 4G Cover", "₹145", "https://www.flipkart.com/p/3"],
        ["Pikkme Oppo A78 5G Cover", "₹170", "https://www.flipkart.com/p/4"],
        ["PJE OPPO A78 5G Cover", "₹207", "https://www.flipkart.com/p/5"],
    ]
    plan = TaskExecutionPlan(
        task_objective="Save 5 OPPO A78 cases to OPPO_A78_Cases.xlsx",
        ordered_steps=[
            PlannedStep(
                step_number=1,
                action_type="excel_create",
                target_description="OPPO_A78_Cases.xlsx",
                expected_outcome="Created workbook",
                verification_criteria="Workbook created",
            ),
            PlannedStep(
                step_number=2,
                action_type="excel_write",
                target_description="A1:C1",
                input_value='[["Product Name", "Price", "Product URL"]]',
                expected_outcome="Headers written",
                verification_criteria="A1:C1 populated",
            ),
            PlannedStep(
                step_number=3,
                action_type="excel_write",
                target_description="A2:C6",
                input_value=json.dumps(rows),
                expected_outcome="5 rows written",
                verification_criteria="A2:C6 populated",
            ),
            PlannedStep(
                step_number=4,
                action_type="excel_save",
                target_description="OPPO_A78_Cases.xlsx",
                expected_outcome="Saved workbook",
                verification_criteria="File saved",
            ),
        ],
        verification_criteria=["All 5 products persisted and verified"],
    )

    excel_engine = ExcelAutomationEngine(allowed_roots=[allowed], visible=False)
    router = AIProviderRouter(primary=_DeterministicPlanner(plan))
    # Return a fresh TaskOrchestrator per request, matching production get_task_orchestrator()
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: TaskOrchestrator(
        ai_router=router,
        browser_engine=get_browser_engine(),
        excel_engine=excel_engine,
    )
    try:
        create_resp = client.post(
            "/api/tasks",
            json={"prompt": "Save 5 OPPO A78 cases to OPPO_A78_Cases.xlsx", "auto_run": True},
        )
        assert create_resp.status_code == 201
        paused = create_resp.json()
        assert paused["status"] == "awaiting_approval"
        assert paused["pendingApprovalStep"] == 4

        approve_resp = client.post(
            f"/api/tasks/{paused['id']}/approve",
            json={"approve": True},
        )
        assert approve_resp.status_code == 200
        finished = approve_resp.json()
        assert finished["status"] == "completed", finished.get("errorMessage")
        assert finished["verifications"][0]["status"] == "passed"

        # Independently reopen the saved file with openpyxl
        wb = openpyxl.load_workbook(str(target_file), data_only=True)
        try:
            ws = wb.active
            sheet_rows = [list(r) for r in ws.iter_rows(values_only=True)]
        finally:
            wb.close()

        assert sheet_rows[0] == ["Product Name", "Price", "Product URL"]
        assert len(sheet_rows) == 6
        assert sheet_rows[1:] == rows
    finally:
        excel_engine.shutdown()
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_excel_save_without_active_session_raises_error(tmp_path: Path) -> None:
    import pytest
    from app.services.excel_engine import ExcelEngineError

    allowed = tmp_path / "excel_out"
    allowed.mkdir()
    excel_engine = ExcelAutomationEngine(allowed_roots=[allowed], visible=False)
    save_step = PlannedStep(
        step_number=1,
        action_type="excel_save",
        target_description="missing.xlsx",
        expected_outcome="Save",
        verification_criteria="Saved",
    )
    orch = TaskOrchestrator(
        ai_router=AIProviderRouter(primary=_DeterministicPlanner(TaskExecutionPlan(
            task_objective="Save without create",
            ordered_steps=[save_step],
            verification_criteria=["Saved"],
        ))),
        browser_engine=get_browser_engine(),
        excel_engine=excel_engine,
    )
    try:
        with pytest.raises(ExcelEngineError, match="no active Excel workbook session"):
            orch._execute_excel_step("task-missing-session", save_step)
    finally:
        excel_engine.shutdown()
