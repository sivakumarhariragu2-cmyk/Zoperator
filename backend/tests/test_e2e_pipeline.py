from pathlib import Path
from typing import Any, Dict, Optional

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.routes.tasks import get_task_orchestrator
from app.main import app as fastapi_app
from app.models.browser_session import BrowserSession
from app.models.execution_log import ExecutionLog
from app.schemas.plan import PlannedStep, TaskExecutionPlan
from app.services.ai_router import AIProviderRouter, BaseAIProvider
from app.services.browser_engine import get_browser_engine
from app.services.task_orchestrator import TaskOrchestrator

E2E_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Z-Operator E2E Storefront</title>
</head>
<body>
  <h1 id="store-title">Obsidian Store</h1>
  <input id="coupon" type="text" placeholder="Promo code" />
  <button id="apply-btn" type="button" onclick="document.getElementById('price').textContent = '$80';">
    Apply Promo
  </button>
  <div id="price">$100</div>
  <button id="pay-btn" type="button" onclick="document.getElementById('order-status').textContent = 'Paid';">
    Submit Payment
  </button>
  <div id="order-status">Pending</div>
</body>
</html>
"""


class _DeterministicPlanner(BaseAIProvider):
    provider_name = "gemini"

    def __init__(self, plan: TaskExecutionPlan) -> None:
        self._plan = plan

    async def generate_plan(
        self, instruction: str, context: Optional[Dict[str, Any]] = None
    ) -> TaskExecutionPlan:
        return self._plan


@pytest.fixture()
def e2e_html_url(tmp_path: Path) -> str:
    f = tmp_path / "store.html"
    f.write_text(E2E_HTML, encoding="utf-8")
    return f.as_uri()


def _override_orchestrator(plan: TaskExecutionPlan) -> None:
    router = AIProviderRouter(primary=_DeterministicPlanner(plan))
    orchestrator = TaskOrchestrator(ai_router=router, browser_engine=get_browser_engine())
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orchestrator


def test_e2e_natural_language_plan_execute_extract_and_persist(
    client: TestClient, db_session: Session, e2e_html_url: str
) -> None:
    plan = TaskExecutionPlan(
        task_objective="Apply promo code and extract updated price.",
        ordered_steps=[
            PlannedStep(
                step_number=1,
                action_type="navigate",
                target_description=e2e_html_url,
                expected_outcome="Storefront loads",
                verification_criteria="Title is Z-Operator E2E Storefront",
            ),
            PlannedStep(
                step_number=2,
                action_type="type",
                target_description="#coupon",
                input_value="LAUNCH20",
                expected_outcome="Promo typed",
                verification_criteria="Input contains LAUNCH20",
            ),
            PlannedStep(
                step_number=3,
                action_type="click",
                target_description="#apply-btn",
                expected_outcome="Price updates to $80",
                verification_criteria="Price text is $80",
            ),
            PlannedStep(
                step_number=4,
                action_type="extract",
                target_description="#price",
                expected_outcome="Extract $80",
                verification_criteria="Extracted $80",
            ),
            PlannedStep(
                step_number=5,
                action_type="verify",
                target_description="#price",
                expected_outcome="Price element visible",
                verification_criteria="Price visible",
            ),
        ],
        verification_criteria=["Updated price $80 extracted and verified"],
        provider="gemini",
        model="gemini-3.5-flash-lite",
    )
    _override_orchestrator(plan)
    try:
        resp = client.post(
            "/api/tasks",
            json={
                "prompt": "Open storefront, apply promo LAUNCH20, and extract the updated price.",
                "mode": "autonomous",
                "auto_run": True,
            },
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data["status"] == "completed"
        assert data["plan"]["provider"] == "gemini"
        assert data["extractedData"][0]["title"] == "$80"
        assert len(data["steps"]) == 5
        assert all(s["status"] == "completed" for s in data["steps"])
        assert data["verifications"][0]["status"] == "passed"

        # Verify persistence via GET /api/tasks/{id}
        fetched = client.get(f"/api/tasks/{data['id']}")
        assert fetched.status_code == 200
        fetched_data = fetched.json()
        assert fetched_data["status"] == "completed"
        assert fetched_data["extractedData"][0]["title"] == "$80"
        assert len(fetched_data["steps"]) == 5

        logs = list(
            db_session.scalars(
                select(ExecutionLog).where(ExecutionLog.task_id == data["id"])
            ).all()
        )
        assert len(logs) >= 2
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_e2e_browser_failure_stops_immediately_and_marks_failed(
    client: TestClient, e2e_html_url: str
) -> None:
    plan = TaskExecutionPlan(
        task_objective="Click missing element and stop immediately.",
        ordered_steps=[
            PlannedStep(
                step_number=1,
                action_type="navigate",
                target_description=e2e_html_url,
                expected_outcome="Loaded",
                verification_criteria="Loaded",
            ),
            PlannedStep(
                step_number=2,
                action_type="click",
                target_description="#missing-element",
                expected_outcome="Click missing",
                verification_criteria="Clicked",
            ),
            PlannedStep(
                step_number=3,
                action_type="extract",
                target_description="#price",
                expected_outcome="Should never run",
                verification_criteria="N/A",
            ),
        ],
        verification_criteria=["All steps succeed"],
    )
    _override_orchestrator(plan)
    try:
        create_resp = client.post(
            "/api/tasks",
            json={"prompt": "Click missing element", "mode": "autonomous"},
        )
        task_id = create_resp.json()["id"]

        run_resp = client.post(f"/api/tasks/{task_id}/run")
        assert run_resp.status_code == 200
        data = run_resp.json()
        assert data["status"] == "failed"
        assert data["errorMessage"] is not None
        assert data["steps"][0]["status"] == "completed"
        assert data["steps"][1]["status"] == "failed"
        assert data["steps"][2]["status"] == "pending"
        assert data["verifications"][0]["status"] == "failed"
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_e2e_sensitive_action_approval_gate_and_resume(
    client: TestClient, e2e_html_url: str
) -> None:
    plan = TaskExecutionPlan(
        task_objective="Navigate and submit payment after human approval.",
        ordered_steps=[
            PlannedStep(
                step_number=1,
                action_type="navigate",
                target_description=e2e_html_url,
                expected_outcome="Loaded",
                verification_criteria="Loaded",
            ),
            PlannedStep(
                step_number=2,
                action_type="click",
                target_description="#pay-btn",
                expected_outcome="Submit payment order",
                verification_criteria="Order paid",
            ),
            PlannedStep(
                step_number=3,
                action_type="extract",
                target_description="#order-status",
                expected_outcome="Extract Paid status",
                verification_criteria="Status is Paid",
            ),
        ],
        verification_criteria=["Order marked Paid after approval"],
    )
    _override_orchestrator(plan)
    try:
        create_resp = client.post(
            "/api/tasks",
            json={"prompt": "Open store and submit payment", "mode": "supervised"},
        )
        task_id = create_resp.json()["id"]

        # Step 2 must pause at human approval gate
        run_resp = client.post(f"/api/tasks/{task_id}/run")
        assert run_resp.status_code == 200
        paused = run_resp.json()
        assert paused["status"] == "awaiting_approval"
        assert paused["pendingApprovalStep"] == 2
        assert paused["steps"][0]["status"] == "completed"
        assert paused["steps"][1]["status"] == "awaiting_approval"
        assert paused["steps"][2]["status"] == "pending"
        assert paused["extractedData"] == []

        # Approve step 2 and resume execution
        approve_resp = client.post(
            f"/api/tasks/{task_id}/approve",
            json={"approve": True, "step_number": 2},
        )
        assert approve_resp.status_code == 200
        completed = approve_resp.json()
        assert completed["status"] == "completed"
        assert completed["pendingApprovalStep"] is None
        assert completed["extractedData"][0]["title"] == "Paid"
        assert all(s["status"] == "completed" for s in completed["steps"])
        assert completed["verifications"][0]["status"] == "passed"
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_e2e_task_cancellation_terminates_session_safely(
    client: TestClient, db_session: Session, e2e_html_url: str
) -> None:
    plan = TaskExecutionPlan(
        task_objective="Pause at payment then cancel.",
        ordered_steps=[
            PlannedStep(
                step_number=1,
                action_type="navigate",
                target_description=e2e_html_url,
                expected_outcome="Loaded",
                verification_criteria="Loaded",
            ),
            PlannedStep(
                step_number=2,
                action_type="click",
                target_description="#pay-btn",
                expected_outcome="Submit payment",
                verification_criteria="Paid",
            ),
        ],
        verification_criteria=["Paid"],
    )
    _override_orchestrator(plan)
    try:
        create_resp = client.post(
            "/api/tasks",
            json={"prompt": "Open store and pay", "mode": "supervised", "auto_run": True},
        )
        paused = create_resp.json()
        assert paused["status"] == "awaiting_approval"
        session_id = paused["sessionId"]

        cancel_resp = client.post(f"/api/tasks/{paused['id']}/cancel")
        assert cancel_resp.status_code == 200
        cancelled = cancel_resp.json()
        assert cancelled["status"] == "cancelled"

        sess_row = db_session.get(BrowserSession, session_id)
        assert sess_row is not None
        assert sess_row.status == "terminated"
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_e2e_planning_transitions_to_running_and_executes_first_step(
    client: TestClient, db_session: Session, e2e_html_url: str
) -> None:
    """Regression: newly submitted task must move from planning -> running and execute step 1."""
    plan = TaskExecutionPlan(
        task_objective="Navigate to local HTML and verify title.",
        ordered_steps=[
            PlannedStep(
                step_number=1,
                action_type="navigate",
                target_description=e2e_html_url,
                expected_outcome="Page loads",
                verification_criteria="Loaded",
            ),
            PlannedStep(
                step_number=2,
                action_type="verify",
                target_description="#store-title",
                expected_outcome="Title visible",
                verification_criteria="Title visible",
            ),
        ],
        verification_criteria=["Store title visible"],
    )
    _override_orchestrator(plan)
    try:
        create_resp = client.post(
            "/api/tasks",
            json={"prompt": "Open store and verify title", "mode": "autonomous"},
        )
        assert create_resp.status_code == 201
        task_id = create_resp.json()["id"]
        assert create_resp.json()["status"] == "queued"

        run_resp = client.post(f"/api/tasks/{task_id}/run")
        assert run_resp.status_code == 200
        body = run_resp.json()
        assert body["status"] == "completed"
        assert body["sessionId"] is not None
        assert body["steps"][0]["status"] == "completed"
        assert body["steps"][0]["action"] == "navigate"

        logs = list(
            db_session.scalars(
                select(ExecutionLog).where(ExecutionLog.task_id == task_id)
            ).all()
        )
        assert any("Plan generated" in log.message for log in logs)
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_e2e_browser_launch_failure_does_not_leave_task_stuck_in_planning(
    client: TestClient, e2e_html_url: str
) -> None:
    """Regression: if browser session launch fails, task must transition to failed, never stay in planning."""
    plan = TaskExecutionPlan(
        task_objective="Open local HTML.",
        ordered_steps=[
            PlannedStep(
                step_number=1,
                action_type="navigate",
                target_description=e2e_html_url,
                expected_outcome="Loaded",
                verification_criteria="Loaded",
            )
        ],
        verification_criteria=["Loaded"],
    )

    class _FailingEngine:
        async def create_session(self, **_kwargs):
            raise RuntimeError("Simulated browser launch failure")

    router = AIProviderRouter(primary=_DeterministicPlanner(plan))
    orchestrator = TaskOrchestrator(ai_router=router, browser_engine=_FailingEngine())  # type: ignore[arg-type]
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orchestrator
    try:
        create_resp = client.post(
            "/api/tasks",
            json={"prompt": "Open store", "mode": "autonomous"},
        )
        task_id = create_resp.json()["id"]

        run_resp = client.post(f"/api/tasks/{task_id}/run")
        assert run_resp.status_code == 200
        body = run_resp.json()
        assert body["status"] == "failed"
        assert "Failed to start browser session" in (body["errorMessage"] or "")
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_e2e_orchestrator_delayed_search_and_card_extraction_plan(
    client: TestClient, tmp_path: Path
) -> None:
    """
    Integration regression: execute the exact AI-generated search plan through
    TaskOrchestrator (API -> TaskOrchestrator -> PlaywrightBrowserEngine -> resolve_adaptive_locator)
    when the search input renders asynchronously after domcontentloaded.
    """
    results_html = tmp_path / "results.html"
    results_html.write_text(
        """<!doctype html><html><head><title>Results</title></head><body>
        <div class="s-main-slot">
          <div data-component-type="s-search-result">
            <a href="/p/1"><h2><span>Prod Laptop A</span></h2></a>
            <span class="a-price"><span class="a-offscreen">₹49,990</span></span>
          </div>
          <div data-component-type="s-search-result">
            <a href="/p/2"><h2><span>Prod Laptop B</span></h2></a>
            <span class="a-price"><span class="a-offscreen">₹59,990</span></span>
          </div>
        </div></body></html>""",
        encoding="utf-8",
    )
    home_html = tmp_path / "home.html"
    home_html.write_text(
        f"""<!doctype html><html><head><title>Home</title></head><body>
        <div id="nav-slot"></div>
        <script>
          setTimeout(() => {{
            const slot = document.getElementById('nav-slot');
            slot.innerHTML = '<input id="twotabsearchtextbox" type="search" />' +
              '<button id="nav-search-submit-button" type="button" onclick="window.location.href=\\'{results_html.as_uri()}\\'">Go</button>';
          }}, 400);
        </script></body></html>""",
        encoding="utf-8",
    )

    plan = TaskExecutionPlan(
        task_objective="Open storefront, search for laptop, and extract first 5 products.",
        ordered_steps=[
            PlannedStep(
                step_number=1,
                action_type="navigate",
                target_description=home_html.as_uri(),
                expected_outcome="Homepage loaded",
                verification_criteria="Loaded",
            ),
            PlannedStep(
                step_number=2,
                action_type="type",
                target_description="#twotabsearchtextbox",
                input_value="laptop",
                expected_outcome="Typed laptop",
                verification_criteria="Typed",
            ),
            PlannedStep(
                step_number=3,
                action_type="click",
                target_description="#nav-search-submit-button",
                expected_outcome="Submitted search",
                verification_criteria="Results displayed",
            ),
            PlannedStep(
                step_number=4,
                action_type="extract",
                target_description="div.s-main-slot div[data-component-type='s-search-result']",
                expected_outcome="Products extracted",
                verification_criteria="Products present",
            ),
        ],
        verification_criteria=["Search results extracted"],
        provider="gemini",
        model="gemini-3.5-flash-lite",
    )
    _override_orchestrator(plan)
    try:
        create_resp = client.post(
            "/api/tasks",
            json={"prompt": "Open home, search laptop, extract products", "mode": "autonomous"},
        )
        assert create_resp.status_code == 201
        task_id = create_resp.json()["id"]

        run_resp = client.post(f"/api/tasks/{task_id}/run")
        assert run_resp.status_code == 200
        body = run_resp.json()
        assert body["status"] == "completed"
        assert len(body["steps"]) == 4
        assert all(s["status"] == "completed" for s in body["steps"])
        assert len(body["extractedData"]) == 2
        assert body["extractedData"][0]["title"] == "Prod Laptop A"
        assert body["extractedData"][0]["price"] == "49990"
        assert body["extractedData"][0]["currency"] == "INR"
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)
