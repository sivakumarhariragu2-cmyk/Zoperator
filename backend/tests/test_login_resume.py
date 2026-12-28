from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api.routes.tasks import get_task_orchestrator
from app.core.auth import get_optional_current_user
from app.main import app
from app.models.task import Task
from app.models.user import User
from app.schemas.task import StructuredExtractionResult
from app.services.browser_engine import StepExecutionResult
from app.services.dom_intelligence import detect_auth_completed, detect_mandatory_login
from app.services.task_orchestrator import TaskOrchestrator


class _FakePage:
    def __init__(self, url: str, eval_result: Any):
        self.url = url
        self._eval_result = eval_result

    async def evaluate(self, script: str, *args: Any) -> Any:
        if callable(self._eval_result):
            return self._eval_result(script, *args)
        return self._eval_result


@pytest.mark.anyio
async def test_detect_mandatory_login_skips_public_and_optional_login_pages() -> None:
    # Public page with no password/OTP inputs
    public_page = _FakePage(
        "https://en.wikipedia.org/wiki/Artificial_intelligence",
        {
            "hasPassword": False,
            "hasOtp": False,
            "explicitPrompt": False,
            "targetAccessible": False,
            "mainTextLen": 5000,
            "hasSearchOrProducts": True,
            "title": "Artificial intelligence - Wikipedia",
        },
    )
    assert await detect_mandatory_login(public_page) is None

    # Optional login: header Sign In exists, but requested search/target is accessible
    optional_login_page = _FakePage(
        "https://www.amazon.in/s?k=iphone",
        {
            "hasPassword": False,
            "hasOtp": False,
            "explicitPrompt": False,
            "targetAccessible": True,
            "mainTextLen": 1800,
            "hasSearchOrProducts": True,
            "title": "Amazon.in : iphone",
        },
    )
    assert await detect_mandatory_login(optional_login_page, expected_action_target="#twotabsearchtextbox") is None


@pytest.mark.anyio
async def test_detect_mandatory_login_flags_auth_wall_and_failed_login_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.services.dom_intelligence.detect_captcha_or_antibot",
        AsyncMock(return_value=None),
    )

    login_wall_page = _FakePage(
        "https://portal.example.com/signin",
        {
            "hasPassword": True,
            "hasOtp": False,
            "explicitPrompt": True,
            "targetAccessible": False,
            "mainTextLen": 200,
            "hasSearchOrProducts": False,
            "title": "Sign in",
        },
    )
    detected = await detect_mandatory_login(login_wall_page)
    assert detected is not None
    assert "Login Required" in detected["reason"]
    assert detected["login_url"] == "https://portal.example.com/signin"

    # Failed login attempt still on auth wall with error alert
    def _eval_failed(script: str, *args: Any) -> Any:
        if "expectedTarget" in script:
            return {
                "hasPassword": True,
                "hasOtp": False,
                "explicitPrompt": True,
                "targetAccessible": False,
                "mainTextLen": 200,
                "hasSearchOrProducts": False,
                "title": "Sign in",
            }
        return "Incorrect password. Please try again."

    failed_page = _FakePage("https://portal.example.com/signin", _eval_failed)
    auth_res = await detect_auth_completed(failed_page, pre_login_url="https://portal.example.com/signin")
    assert auth_res["authenticated"] is False
    assert "Incorrect password" in (auth_res["error"] or "")

    # Successful login redirects to dashboard without password wall
    dashboard_page = _FakePage(
        "https://portal.example.com/dashboard",
        {
            "hasPassword": False,
            "hasOtp": False,
            "explicitPrompt": False,
            "targetAccessible": True,
            "mainTextLen": 2400,
            "hasSearchOrProducts": False,
            "title": "Dashboard",
        },
    )
    ok_res = await detect_auth_completed(dashboard_page, pre_login_url="https://portal.example.com/signin")
    assert ok_res["authenticated"] is True
    assert ok_res["error"] is None


def test_mandatory_login_pause_failed_check_and_auto_resume_same_session(
    client: TestClient, db_session: Session
) -> None:
    session_id = "sess-auth-1234"
    task = Task(
        prompt="Open portal.example.com and export dashboard summary",
        mode="autonomous",
        status="queued",
        session_id=None,
        plan_json={
            "task_objective": "Open portal and export dashboard",
            "ordered_steps": [
                {
                    "step_number": 1,
                    "action_type": "navigate",
                    "target_description": "https://portal.example.com/dashboard",
                    "expected_outcome": "Open dashboard",
                    "verification_criteria": "Dashboard visible",
                },
                {
                    "step_number": 2,
                    "action_type": "extract",
                    "target_description": "main",
                    "expected_outcome": "Extract dashboard summary",
                    "verification_criteria": "Data extracted",
                },
            ],
            "verification_criteria": ["Dashboard extracted"],
            "provider": "deterministic",
        },
    )
    db_session.add(task)
    db_session.commit()
    db_session.refresh(task)

    fake_session_obj = MagicMock()
    fake_session_obj.id = session_id
    fake_session_obj.label = "Task auth"
    fake_session_obj.engine = "chromium"
    fake_session_obj.status = "running"
    fake_session_obj.current_url = "https://portal.example.com/signin"
    fake_session_obj.page_title = "Sign in"
    fake_session_obj.viewport = "1366x768"
    fake_session_obj.last_heartbeat = datetime.now(timezone.utc)

    fake_browser = MagicMock()
    fake_browser.create_session = AsyncMock(return_value=fake_session_obj)
    fake_browser.get_session = MagicMock(return_value=fake_session_obj)
    fake_browser.close_session = AsyncMock(return_value=None)
    fake_browser.stop_session = AsyncMock(return_value=None)

    executed_calls: List[int] = []

    async def _fake_execute_step(
        session_id: str,
        step: Any,
        approved: bool = False,
        instruction: str = "",
    ) -> StepExecutionResult:
        executed_calls.append(step.step_number)
        if step.step_number == 1 and len(executed_calls) == 1:
            return StepExecutionResult(
                step_number=1,
                action_type=step.action_type,
                target_description=step.target_description,
                status="login_required",
                duration_ms=45,
                approval_reason="Login Required: website requires sign-in authentication at 'https://portal.example.com/signin'.",
                current_url="https://portal.example.com/signin",
                extracted_data=[
                    {
                        "login_url": "https://portal.example.com/signin",
                        "has_otp": False,
                        "has_captcha": False,
                    }
                ],
            )
        return StepExecutionResult(
            step_number=step.step_number,
            action_type=step.action_type,
            target_description=step.target_description,
            status="completed",
            duration_ms=30,
            current_url="https://portal.example.com/dashboard",
            structured_extraction=(
                StructuredExtractionResult(
                    type="key_value",
                    records=[{"title": "Dashboard Summary", "value": "OK"}],
                    total_extracted=1,
                    warnings=[],
                )
                if step.action_type == "extract"
                else None
            ),
            extracted_data=[{"title": "Dashboard Summary", "value": "OK"}] if step.action_type == "extract" else None,
        )

    fake_browser.execute_step = AsyncMock(side_effect=_fake_execute_step)

    auth_state = {"calls": 0}

    async def _fake_check_auth(sid: str, pre_login_url: str = "") -> Dict[str, Any]:
        assert sid == session_id
        auth_state["calls"] += 1
        if auth_state["calls"] == 1:
            return {
                "authenticated": False,
                "error": "Incorrect password",
                "current_url": "https://portal.example.com/signin",
            }
        return {
            "authenticated": True,
            "error": None,
            "current_url": "https://portal.example.com/dashboard",
        }

    fake_browser.check_session_auth_status = AsyncMock(side_effect=_fake_check_auth)

    orchestrator = TaskOrchestrator(ai_router=MagicMock(), browser_engine=fake_browser)
    app.dependency_overrides[get_task_orchestrator] = lambda: orchestrator
    try:
        # 1. Run task -> pauses on step 1 with login_required and preserves session_id
        run_resp = client.post(f"/api/tasks/{task.id}/run")
        assert run_resp.status_code == 200
        paused = run_resp.json()
        assert paused["status"] == "login_required"
        assert paused["sessionId"] == session_id
        assert paused["pendingApprovalStep"] == 2
        fake_browser.create_session.assert_awaited_once()
        fake_browser.close_session.assert_not_awaited()
        fake_browser.stop_session.assert_not_awaited()

        # 2. Failed login attempt -> remains login_required and explains error
        fail_resp = client.post(f"/api/tasks/{task.id}/auth-status")
        assert fail_resp.status_code == 200
        fail_data = fail_resp.json()
        assert fail_data["authenticated"] is False
        assert fail_data["resumed"] is False
        assert "Incorrect password" in fail_data["message"]
        assert fail_data["task"]["status"] == "login_required"
        assert fail_data["task"]["sessionId"] == session_id

        # 3. Successful login -> automatically resumes on the SAME session_id from step 1 and completes
        ok_resp = client.post(f"/api/tasks/{task.id}/auth-status")
        assert ok_resp.status_code == 200
        ok_data = ok_resp.json()
        assert ok_data["authenticated"] is True
        assert ok_data["resumed"] is True
        assert ok_data["task"]["status"] == "completed", ok_data["task"].get("errorMessage")
        assert ok_data["task"]["sessionId"] == session_id
        assert fake_browser.create_session.await_count == 1
        assert executed_calls == [1, 2]
    finally:
        app.dependency_overrides.clear()


def test_auth_status_enforces_task_ownership(
    client: TestClient, db_session: Session
) -> None:
    owner = User(email="owner@example.com", password_hash="x", display_name="Owner")
    other = User(email="other@example.com", password_hash="y", display_name="Other")
    db_session.add_all([owner, other])
    db_session.commit()
    db_session.refresh(owner)
    db_session.refresh(other)

    task = Task(
        prompt="Private portal task",
        mode="autonomous",
        status="login_required",
        session_id=None,
        user_id=owner.id,
        created_at=datetime.now(timezone.utc),
    )
    db_session.add(task)
    db_session.commit()
    db_session.refresh(task)

    app.dependency_overrides[get_optional_current_user] = lambda: other
    try:
        resp = client.post(f"/api/tasks/{task.id}/auth-status")
        assert resp.status_code == 403
    finally:
        app.dependency_overrides.clear()
