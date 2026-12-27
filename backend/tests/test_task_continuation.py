from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api.routes.tasks import get_task_orchestrator
from app.main import app as fastapi_app
from app.models.task import Task, TaskExecutionStep
from app.models.workflow import Workflow
from app.schemas.task import StructuredExtractionResult
from app.services.task_orchestrator import TaskOrchestrator


def test_continue_cross_website_task_with_excel_export_without_browser(
    client: TestClient,
    db_session: Session,
    tmp_path: Path,
) -> None:
    wf = Workflow(
        name="Phone Compare Flow",
        description="Compare phone prices",
        prompt_template="Compare {model}",
        category="research",
    )
    db_session.add(wf)
    db_session.flush()

    source_task = Task(
        prompt="Compare Samsung Galaxy S24 across Flipkart, Amazon and Croma",
        mode="cross_website",
        status="partial_success",
        workflow_id=wf.id,
        structured_results_json={
            "cross_website_report": {
                "task_id": "src",
                "objective": "Samsung Galaxy S24",
                "outcome": "partial_success",
                "urls": [
                    "https://www.flipkart.com/",
                    "https://www.amazon.in/",
                    "https://www.croma.com/",
                ],
                "site_results": [
                    {
                        "website_url": "https://www.flipkart.com/",
                        "website_label": "flipkart.com",
                        "status": "completed",
                        "records": [
                            {
                                "website_label": "flipkart.com",
                                "record_url": "https://www.flipkart.com/s24/p/itm1",
                                "original_values": {"title": "Samsung Galaxy S24", "price": "₹74,999"},
                                "normalized_values": {
                                    "title": "Samsung Galaxy S24",
                                    "price": "₹74,999",
                                    "url": "https://www.flipkart.com/s24/p/itm1",
                                },
                            }
                        ],
                    },
                    {
                        "website_url": "https://www.amazon.in/",
                        "website_label": "amazon.in",
                        "status": "completed",
                        "records": [
                            {
                                "website_label": "amazon.in",
                                "record_url": "https://www.amazon.in/dp/B0S24",
                                "original_values": {"title": "Samsung Galaxy S24 5G", "price": "₹72,999"},
                                "normalized_values": {
                                    "title": "Samsung Galaxy S24 5G",
                                    "price": "₹72,999",
                                    "url": "https://www.amazon.in/dp/B0S24",
                                },
                            }
                        ],
                    },
                ],
            }
        },
    )
    db_session.add(source_task)
    db_session.commit()
    db_session.refresh(source_task)

    def _forbid_browser(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("Browser extraction MUST NOT run for Excel export continuation")

    def _forbid_ai(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("AI planner MUST NOT run for Excel export continuation")

    excel_calls: List[str] = []

    class _FakeExcelEngine:
        def resolve_export_path(
            self, raw_path: str | Path, **_kw: Any
        ) -> Path:
            return (tmp_path / Path(str(raw_path)).name).resolve()

        def create_workbook(self, sheet_name: str = "Results") -> str:
            excel_calls.append("create")
            return "excel-sess-1"

        def write_cells(self, sid: str, range_spec: str, values: List[List[Any]]) -> Dict[str, Any]:
            excel_calls.append(f"write:{len(values)}")
            assert len(values) == 3  # 1 header + 2 product rows
            assert values[0][0] == "Retailer"
            assert values[0][1] == "Product Name"
            assert values[0][2] == "Selling Price"
            assert values[0][8] == "Product URL"
            return {"written": len(values)}

        def save_workbook(self, sid: str, filename: str | Path) -> Path:
            excel_calls.append(f"save:{filename}")
            p = Path(filename) if Path(filename).is_absolute() else (tmp_path / filename)
            p.write_text("xlsx-ok", encoding="utf-8")
            return p

        def verify_saved_values(
            self,
            path: Path,
            expected_cells: Dict[str, Any],
            sheet_name: str | None = None,
        ) -> SimpleNamespace:
            excel_calls.append("verify")
            return SimpleNamespace(verified=True, mismatches=[])

        def close_session(self, sid: str) -> None:
            excel_calls.append("close")

    orch = TaskOrchestrator(
        ai_router=SimpleNamespace(generate_plan=_forbid_ai),  # type: ignore[arg-type]
        browser_engine=SimpleNamespace(  # type: ignore[arg-type]
            create_session=_forbid_browser,
            execute_step=_forbid_browser,
        ),
        excel_engine=_FakeExcelEngine(),  # type: ignore[arg-type]
    )

    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orch
    try:
        resp = client.post(
            f"/api/tasks/{source_task.id}/continue",
            json={"command": "Export results to S24_Report.xlsx"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["parentTaskId"] == source_task.id
        assert body["routingMode"] == "export_excel"
        assert body["status"] == "completed"
        assert body["task"]["workflowId"] == wf.id
        assert body["task"]["parentTaskId"] == source_task.id
        assert excel_calls == [
            "create",
            "write:3",
            f"save:{(tmp_path / 'S24_Report.xlsx').resolve()}",
            "close",
            "verify",
        ]

        # Original task history untouched
        db_session.expire_all()
        reloaded = db_session.get(Task, source_task.id)
        assert reloaded is not None
        assert reloaded.status == "partial_success"
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_continue_extraction_with_filter_and_multihop_lineage(
    client: TestClient,
    db_session: Session,
) -> None:
    source_task = Task(
        prompt="Extract laptop prices",
        mode="autonomous",
        status="completed",
        extracted_data_json=[
            {"title": "Laptop A", "price": "₹65,000", "url": "https://shop.example/a"},
            {"title": "Laptop B", "price": "₹89,000", "url": "https://shop.example/b"},
            {"title": "Laptop C", "price": "₹72,500", "url": "https://shop.example/c"},
        ],
    )
    db_session.add(source_task)
    db_session.commit()
    db_session.refresh(source_task)

    def _forbid(*_a: Any, **_kw: Any) -> Any:
        raise AssertionError("Browser/AI must not run for filter_reuse continuation")

    orch = TaskOrchestrator(
        ai_router=SimpleNamespace(generate_plan=_forbid),  # type: ignore[arg-type]
        browser_engine=SimpleNamespace(create_session=_forbid, execute_step=_forbid),  # type: ignore[arg-type]
    )
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orch
    try:
        # Hop 1: filter under ₹75,000
        r1 = client.post(
            f"/api/tasks/{source_task.id}/continue",
            json={"command": "Filter products under ₹75,000"},
        )
        assert r1.status_code == 200, r1.text
        b1 = r1.json()
        assert b1["routingMode"] == "filter_reuse"
        assert b1["status"] == "completed"
        assert len(b1["task"]["extractedData"]) == 2
        titles = [r["title"] for r in b1["task"]["extractedData"]]
        assert titles == ["Laptop A", "Laptop C"]

        # Hop 2: continue from the filtered task (lineage preserved across tasks)
        hop1_id = b1["continuationTaskId"]
        r2 = client.post(
            f"/api/tasks/{hop1_id}/continue",
            json={"command": "Find the cheapest product"},
        )
        assert r2.status_code == 200, r2.text
        b2 = r2.json()
        assert b2["parentTaskId"] == hop1_id
        assert len(b2["task"]["extractedData"]) == 1
        assert b2["task"]["extractedData"][0]["title"] == "Laptop A"
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_continue_partial_task_resumes_unfinished_step_and_missing_context_pauses(
    client: TestClient,
    db_session: Session,
) -> None:
    # 1. Partial/failed task with step 1 completed and step 2 failed -> resumes at step 2
    partial_task = Task(
        prompt="Open example.com and extract heading",
        mode="autonomous",
        status="failed",
        plan_json={
            "task_objective": "Extract heading",
            "provider": "gemini",
            "requires_human_approval": False,
            "ordered_steps": [
                {
                    "step_number": 1,
                    "action_type": "navigate",
                    "target_description": "https://example.com",
                    "expected_outcome": "Loaded",
                    "verification_criteria": "Loaded",
                    "requires_approval": False,
                },
                {
                    "step_number": 2,
                    "action_type": "extract",
                    "target_description": "h1",
                    "expected_outcome": "Heading",
                    "verification_criteria": "Heading extracted",
                    "requires_approval": False,
                },
            ],
            "verification_criteria": ["Heading extracted"],
        },
    )
    db_session.add(partial_task)
    db_session.flush()
    db_session.add(
        TaskExecutionStep(
            task_id=partial_task.id,
            step_index=1,
            action="navigate",
            target="https://example.com",
            status="completed",
        )
    )
    db_session.add(
        TaskExecutionStep(
            task_id=partial_task.id,
            step_index=2,
            action="extract",
            target="h1",
            status="failed",
        )
    )
    db_session.commit()

    executed_steps: List[int] = []

    class _FakeResumeBrowser:
        async def create_session(self, headless: bool = True, label: str = ""):
            return SimpleNamespace(
                id="sess-res-1",
                label=label,
                engine="playwright",
                status="active",
                current_url="https://example.com",
                page_title="Example",
                viewport="1280x800",
                last_heartbeat=None,
            )

        async def close_session(self, sid: str) -> None:
            return None

        async def navigate_session(self, sid: str, url: str) -> None:
            return None

        async def execute_step(self, session_id: str, step: Any, **_kw: Any):
            executed_steps.append(step.step_number)
            return SimpleNamespace(
                status="completed",
                duration_ms=50,
                current_url="https://example.com",
                page_title="Example",
                extracted_data=[{"title": "Example Domain"}],
                structured_extraction=StructuredExtractionResult(
                    type="generic",
                    records=[{"title": "Example Domain", "url": "https://example.com"}],
                    total_extracted=1,
                    requested_count=1,
                ),
                recovery_notes=[],
            )

    orch = TaskOrchestrator(
        ai_router=SimpleNamespace(),  # type: ignore[arg-type]
        browser_engine=_FakeResumeBrowser(),  # type: ignore[arg-type]
    )
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orch
    try:
        res = client.post(
            f"/api/tasks/{partial_task.id}/continue",
            json={"command": "Resume unfinished steps"},
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["routingMode"] == "resume_unfinished"
        assert body["status"] == "completed"
        assert executed_steps == [2]  # Step 1 was NOT re-executed

        # 2. Missing context for export asks user (status=paused, needs_input)
        empty_task = Task(
            prompt="Some empty task",
            mode="autonomous",
            status="failed",
        )
        db_session.add(empty_task)
        db_session.commit()
        empty_res = client.post(
            f"/api/tasks/{empty_task.id}/continue",
            json={"command": "Export to Excel"},
        )
        assert empty_res.status_code == 200, empty_res.text
        assert empty_res.json()["routingMode"] == "needs_input"
        assert empty_res.json()["status"] == "paused"
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_normal_task_input_detects_continuation_and_exports_without_browser(
    client: TestClient,
    db_session: Session,
    tmp_path: Path,
) -> None:
    wf = Workflow(
        name="S24 Comparison",
        description="Compare S24",
        prompt_template="Compare {model}",
        category="research",
    )
    db_session.add(wf)
    db_session.flush()

    source_task = Task(
        prompt="Compare Samsung Galaxy S24 across Flipkart and Amazon",
        mode="cross_website",
        status="partial_success",
        workflow_id=wf.id,
        structured_results_json={
            "cross_website_report": {
                "urls": ["https://www.flipkart.com/", "https://www.amazon.in/"],
                "site_results": [
                    {
                        "website_url": "https://www.flipkart.com/",
                        "website_label": "flipkart.com",
                        "status": "completed",
                        "records": [
                            {
                                "website_label": "flipkart.com",
                                "record_url": "https://www.flipkart.com/samsung-s24/p/1",
                                "original_values": {
                                    "title": "Samsung Galaxy S24 5G (Onyx Black, 256 GB)",
                                    "price": "₹74,999",
                                    "rating": "4.5",
                                },
                                "normalized_values": {
                                    "title": "Samsung Galaxy S24 5G (Onyx Black, 256 GB)",
                                    "price": "₹74,999",
                                    "rating": "4.5",
                                    "url": "https://www.flipkart.com/samsung-s24/p/1",
                                },
                            }
                        ],
                    },
                    {
                        "website_url": "https://www.amazon.in/",
                        "website_label": "amazon.in",
                        "status": "completed",
                        "records": [
                            {
                                "website_label": "amazon.in",
                                "record_url": "https://www.amazon.in/dp/B0S24",
                                "original_values": {
                                    "title": "Samsung Galaxy S24 5G",
                                    "price": "₹72,999",
                                },
                                "normalized_values": {
                                    "title": "Samsung Galaxy S24 5G",
                                    "price": "₹72,999",
                                    "url": "https://www.amazon.in/dp/B0S24",
                                },
                            }
                        ],
                    },
                ],
            }
        },
    )
    db_session.add(source_task)
    db_session.commit()
    db_session.refresh(source_task)

    written_tables: List[List[List[Any]]] = []

    class _FakeExcelEngine:
        def resolve_export_path(self, raw_path: str | Path, **_kw: Any) -> Path:
            return (tmp_path / Path(str(raw_path)).name).resolve()

        def create_workbook(self, sheet_name: str = "Results") -> str:
            return "excel-norm-1"

        def write_cells(self, sid: str, range_spec: str, values: List[List[Any]]) -> Dict[str, Any]:
            written_tables.append(values)
            return {"written": len(values)}

        def save_workbook(self, sid: str, filename: str | Path) -> Path:
            p = Path(filename)
            p.write_text("xlsx-ok", encoding="utf-8")
            return p

        def verify_saved_values(
            self,
            path: Path,
            expected_cells: Dict[str, Any],
            sheet_name: str | None = None,
        ) -> SimpleNamespace:
            return SimpleNamespace(verified=True, mismatches=[])

        def close_session(self, sid: str) -> None:
            return None

    def _forbid(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("Browser and AI planner MUST NOT run for normal-input Excel export")

    orch = TaskOrchestrator(
        ai_router=SimpleNamespace(generate_plan=_forbid),  # type: ignore[arg-type]
        browser_engine=SimpleNamespace(create_session=_forbid, execute_step=_forbid),  # type: ignore[arg-type]
        excel_engine=_FakeExcelEngine(),  # type: ignore[arg-type]
    )
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orch
    try:
        create_res = client.post(
            "/api/tasks",
            json={"prompt": "Export the latest comparison to Excel as Samsung_S24_Comparison.xlsx"},
        )
        assert create_res.status_code == 201, create_res.text
        created = create_res.json()
        assert created["mode"] == "autonomous"
        assert created["parentTaskId"] == source_task.id
        assert created["workflowId"] == wf.id

        run_res = client.post(f"/api/tasks/{created['id']}/run")
        assert run_res.status_code == 200, run_res.text
        done = run_res.json()
        assert done["status"] == "completed"
        assert done["targetUrl"].endswith("Samsung_S24_Comparison.xlsx")
        assert len(written_tables) == 1
        headers = written_tables[0][0]
        assert headers == [
            "Retailer",
            "Product Name",
            "Selling Price",
            "MRP",
            "Rating",
            "Review Count",
            "Availability",
            "Key Specifications",
            "Product URL",
            "Source Website",
            "Extraction Timestamp",
        ]
        assert len(written_tables[0]) == 3  # header + Flipkart + Amazon
        assert written_tables[0][1][0] == "flipkart.com"
        assert written_tables[0][2][0] == "amazon.in"
        # Missing MRP must remain blank (""), never fabricated
        assert written_tables[0][1][3] == ""

        # Ambiguous prompt with multiple matching tasks pauses and asks user
        second_task = Task(
            prompt="Compare iPhone 15 across Flipkart and Amazon",
            mode="cross_website",
            status="completed",
            extracted_data_json=[{"website": "flipkart.com", "title": "iPhone 15", "price": "₹69,999"}],
        )
        db_session.add(second_task)
        db_session.commit()

        ambig_res = client.post(
            "/api/tasks",
            json={"prompt": "Create Excel from previous task results"},
        )
        assert ambig_res.status_code == 201, ambig_res.text
        ambig = ambig_res.json()
        assert ambig["status"] == "paused"
        assert "Multiple matching previous tasks" in (ambig["errorMessage"] or "")
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_centralized_export_path_resolver_security_and_documents(tmp_path: Path) -> None:
    from app.core.config import get_user_documents_dir
    from app.services.excel_engine import ExcelAutomationEngine, ExcelSecurityError

    docs_dir = get_user_documents_dir()
    assert docs_dir.name.lower() == "documents"

    allowed_custom = tmp_path / "custom_exports"
    unauthorized = tmp_path / "unauthorized"
    unauthorized.mkdir(parents=True, exist_ok=True)

    engine = ExcelAutomationEngine(allowed_roots=[allowed_custom])
    # Default relative filename resolves inside primary allowed root & creates dir
    resolved = engine.resolve_export_path("Samsung_S24_Comparison.xlsx")
    assert resolved == (allowed_custom / "Samsung_S24_Comparison.xlsx").resolve()
    assert allowed_custom.is_dir()

    # Custom authorized absolute path succeeds
    sub = engine.resolve_export_path(allowed_custom / "nested" / "report.xlsx")
    assert sub == (allowed_custom / "nested" / "report.xlsx").resolve()

    # Unauthorized directory rejected
    try:
        engine.resolve_export_path(unauthorized / "evil.xlsx")
        raise AssertionError("Expected ExcelSecurityError for unauthorized directory")
    except ExcelSecurityError:
        pass

    # Path traversal rejected
    try:
        engine.resolve_export_path(str(allowed_custom) + "/../unauthorized/evil.xlsx")
        raise AssertionError("Expected ExcelSecurityError for path traversal")
    except ExcelSecurityError:
        pass
