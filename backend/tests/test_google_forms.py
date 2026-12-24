import asyncio
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi.testclient import TestClient
import pytest

from app.api.routes.tasks import get_task_orchestrator
from app.main import app as fastapi_app
from app.schemas.plan import PlannedStep, TaskExecutionPlan
from app.services.ai_router import AIProviderRouter, BaseAIProvider
from app.services.browser_engine import (
    BrowserActionError,
    PlaywrightBrowserEngine,
    get_browser_engine,
    requires_human_approval,
)
from app.services.dom_intelligence import inspect_form_dom
from app.services.task_orchestrator import TaskOrchestrator


class _RecordingPlanner(BaseAIProvider):
    provider_name = "gemini"

    def __init__(self, plan: Optional[TaskExecutionPlan] = None) -> None:
        self._plan = plan
        self.called = False

    async def generate_plan(
        self, instruction: str, context: Optional[Dict[str, Any]] = None
    ) -> TaskExecutionPlan:
        self.called = True
        assert self._plan is not None
        return self._plan


def test_google_form_missing_url_pauses_without_calling_planner(
    client: TestClient,
) -> None:
    planner = _RecordingPlanner()
    orchestrator = TaskOrchestrator(
        ai_router=AIProviderRouter(primary=planner),
        browser_engine=get_browser_engine(),
    )
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orchestrator
    try:
        resp = client.post(
            "/api/tasks",
            json={
                "prompt": "Open my Google Form, fill in my name and email, and submit.",
                "mode": "autonomous",
                "auto_run": True,
            },
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data["status"] == "paused"
        assert "real google form url" in (data["errorMessage"] or "").lower()
        assert data["plan"] is None
        assert planner.called is False
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_google_form_placeholder_url_rejected_and_real_url_preserved(
    client: TestClient,
) -> None:
    # 1. User supplies placeholder URL -> paused, never executes
    planner1 = _RecordingPlanner()
    orch1 = TaskOrchestrator(
        ai_router=AIProviderRouter(primary=planner1),
        browser_engine=get_browser_engine(),
    )
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orch1
    try:
        resp = client.post(
            "/api/tasks",
            json={
                "prompt": "Open Google Form https://forms.gle/sample-form-link and fill it out.",
                "mode": "autonomous",
            },
        )
        task_id = resp.json()["id"]
        plan_resp = client.post(f"/api/tasks/{task_id}/plan")
        assert plan_resp.status_code == 200
        assert plan_resp.json()["status"] == "paused"
        assert planner1.called is False
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)

    # 2. User supplies real URL, planner hallucinates placeholder -> real URL preserved verbatim
    real_url = "https://docs.google.com/forms/d/e/1FAIpQLSdRealFormABC123/viewform?usp=sf_link"
    hallucinated_plan = TaskExecutionPlan(
        task_objective="Fill out the Google Form.",
        ordered_steps=[
            PlannedStep(
                step_number=1,
                action_type="navigate",
                target_description="https://forms.gle/sample-form-link",
                expected_outcome="Form loaded",
                verification_criteria="Form visible",
            ),
            PlannedStep(
                step_number=2,
                action_type="verify",
                target_description="form",
                expected_outcome="Form visible",
                verification_criteria="Form visible",
            ),
        ],
        verification_criteria=["Form loaded"],
    )
    planner2 = _RecordingPlanner(hallucinated_plan)
    orch2 = TaskOrchestrator(
        ai_router=AIProviderRouter(primary=planner2),
        browser_engine=get_browser_engine(),
    )
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orch2
    try:
        resp2 = client.post(
            "/api/tasks",
            json={"prompt": f"Inspect Google Form {real_url}", "mode": "autonomous"},
        )
        tid = resp2.json()["id"]
        plan_resp2 = client.post(f"/api/tasks/{tid}/plan")
        assert plan_resp2.status_code == 200
        body = plan_resp2.json()
        assert body["status"] == "planning"
        assert body["targetUrl"] == real_url
        assert body["plan"]["ordered_steps"][0]["target_description"] == real_url
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_google_form_dom_inspection_mixed_controls_verify_and_submit_approval(
    client: TestClient, tmp_path: Path
) -> None:
    # Fixture A: Mixed controls (text, radio, checkbox, dropdown, Submit)
    mixed_form = tmp_path / "google_form_mixed.html"
    mixed_form.write_text(
        """<!doctype html><html><head><title>Workshop Registration</title></head><body>
        <form id="gform">
          <div role="listitem">
            <div role="heading">Full Name</div>
            <input id="name-inp" type="text" aria-label="Full Name" />
          </div>
          <div role="listitem">
            <div role="heading">Track</div>
            <div role="radiogroup">
              <div role="radio" aria-label="AI Track" aria-checked="false" onclick="this.setAttribute('aria-checked','true')">AI Track</div>
              <div role="radio" aria-label="Web Track" aria-checked="false" onclick="this.setAttribute('aria-checked','true')">Web Track</div>
            </div>
          </div>
          <div role="listitem">
            <div role="heading">Topics</div>
            <input id="cb-agents" type="checkbox" aria-label="Autonomous Agents" />
          </div>
          <div role="listitem">
            <div role="heading">Experience Level</div>
            <select id="exp-select" aria-label="Experience Level">
              <option value="Beginner">Beginner</option>
              <option value="Intermediate">Intermediate</option>
            </select>
          </div>
          <button id="submit-form-btn" type="submit" onclick="document.getElementById('submitted').textContent='SUBMITTED'; return false;">Submit</button>
          <div id="submitted"></div>
        </form></body></html>""",
        encoding="utf-8",
    )

    # Fixture B: Text-only form (must NOT assume radio/checkbox/dropdown exist)
    text_only_form = tmp_path / "google_form_text_only.html"
    text_only_form.write_text(
        """<!doctype html><html><head><title>Simple Feedback</title></head><body>
        <form>
          <div role="listitem">
            <div role="heading">Feedback</div>
            <textarea aria-label="Feedback"></textarea>
          </div>
        </form></body></html>""",
        encoding="utf-8",
    )

    async def _inspect_check() -> None:
        engine = PlaywrightBrowserEngine(headless=True)
        try:
            sess = await engine.create_session()
            await engine.execute_step(
                sess.id,
                PlannedStep(step_number=1, action_type="navigate", target_description=mixed_form.as_uri(), expected_outcome="Loaded", verification_criteria="Loaded"),
            )
            mixed_info = await inspect_form_dom(sess.page)
            assert len(mixed_info["text_fields"]) == 1
            assert len(mixed_info["radio_groups"]) == 1
            assert len(mixed_info["checkbox_groups"]) == 1
            assert len(mixed_info["dropdowns"]) == 1
            assert "Submit" in mixed_info["submit_buttons"]

            await engine.execute_step(
                sess.id,
                PlannedStep(step_number=2, action_type="navigate", target_description=text_only_form.as_uri(), expected_outcome="Loaded", verification_criteria="Loaded"),
            )
            text_info = await inspect_form_dom(sess.page)
            assert len(text_info["text_fields"]) == 1
            assert text_info["radio_groups"] == []
            assert text_info["checkbox_groups"] == []
            assert text_info["dropdowns"] == []
            assert text_info["submit_buttons"] == []
        finally:
            await engine.close_all()

    asyncio.run(_inspect_check())

    # End-to-end orchestrator check: fill, verify values, and PAUSE before Submit
    plan = TaskExecutionPlan(
        task_objective="Fill form controls, verify entered values, and request approval before Submit.",
        ordered_steps=[
            PlannedStep(step_number=1, action_type="navigate", target_description=mixed_form.as_uri(), expected_outcome="Loaded", verification_criteria="Loaded"),
            PlannedStep(step_number=2, action_type="type", target_description="#name-inp", input_value="Hariharan", expected_outcome="Name typed", verification_criteria="Name filled"),
            PlannedStep(step_number=3, action_type="verify", target_description="#name-inp", input_value="Hariharan", expected_outcome="Verify name value", verification_criteria="Value equals Hariharan"),
            PlannedStep(step_number=4, action_type="click", target_description="AI Track", expected_outcome="Selected AI Track", verification_criteria="AI Track checked"),
            PlannedStep(step_number=5, action_type="select", target_description="#exp-select", input_value="Intermediate", expected_outcome="Selected Intermediate", verification_criteria="Intermediate selected"),
            PlannedStep(step_number=6, action_type="verify", target_description="#exp-select", input_value="Intermediate", expected_outcome="Verify dropdown value", verification_criteria="Dropdown equals Intermediate"),
            PlannedStep(step_number=7, action_type="click", target_description="#submit-form-btn", expected_outcome="Submit form", verification_criteria="Submitted"),
        ],
        verification_criteria=["Form values verified and submission gated for approval"],
    )
    assert requires_human_approval(plan.ordered_steps[-1]) is not None

    orch = TaskOrchestrator(
        ai_router=AIProviderRouter(primary=_RecordingPlanner(plan)),
        browser_engine=get_browser_engine(),
    )
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orch
    try:
        r = client.post(
            "/api/tasks",
            json={"prompt": "Fill workshop form and submit", "mode": "autonomous", "auto_run": True},
        )
        assert r.status_code == 201
        body = r.json()
        # Must pause at step 7 (Submit) without auto-submitting!
        assert body["status"] == "awaiting_approval"
        assert body["pendingApprovalStep"] == 7
        assert all(s["status"] == "completed" for s in body["steps"][:6])
        assert body["steps"][6]["status"] == "awaiting_approval"
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)
