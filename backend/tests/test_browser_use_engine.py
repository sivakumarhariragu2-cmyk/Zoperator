import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api.routes.tasks import get_task_orchestrator
from app.core.config import Settings
from app.main import app
from app.models.task import Task
from app.services.browser_engine import StepExecutionResult
from app.services.browser_use_engine import (
    BrowserUseEngine,
    BrowserUseExecutionResult,
    BrowserUseUnavailableError,
)
from app.services.task_orchestrator import TaskOrchestrator


def _make_settings(**overrides: Any) -> Settings:
    defaults: Dict[str, Any] = {
        "gemini_api_key": "test-gemini-key",
        "gemini_model": "gemini-3.5-flash-lite",
        "groq_api_key": "test-groq-key",
        "groq_model": "openai/gpt-oss-20b",
        "browser_use_enabled": True,
        "browser_use_max_steps": 12,
    }
    defaults.update(overrides)
    return Settings(_env_file=None, **defaults)


def test_browser_use_initialization_and_availability() -> None:
    engine = BrowserUseEngine(settings=_make_settings())
    assert engine.is_available() is True

    disabled_engine = BrowserUseEngine(settings=_make_settings(browser_use_enabled=False))
    assert disabled_engine.is_available() is False

    no_keys_engine = BrowserUseEngine(
        settings=_make_settings(gemini_api_key="", groq_api_key="")
    )
    assert no_keys_engine.is_available() is False


def test_browser_use_gemini_and_groq_configuration() -> None:
    fake_bu = {
        "ChatGoogle": MagicMock(return_value="gemini-llm"),
        "ChatOpenAI": MagicMock(return_value="groq-llm"),
    }

    # Primary: Gemini
    engine = BrowserUseEngine(settings=_make_settings())
    llm, provider, model = engine._build_llm(fake_bu)
    assert llm == "gemini-llm"
    assert provider == "gemini"
    assert model == "gemini-3.5-flash-lite"
    fake_bu["ChatGoogle"].assert_called_once_with(
        model="gemini-3.5-flash-lite", api_key="test-gemini-key"
    )

    # Fallback: Groq when Gemini key missing or preferred
    llm_g, prov_g, mod_g = engine._build_llm(fake_bu, prefer_provider="groq")
    assert llm_g == "groq-llm"
    assert prov_g == "groq"
    assert mod_g == "openai/gpt-oss-20b"
    fake_bu["ChatOpenAI"].assert_called_once_with(
        model="openai/gpt-oss-20b",
        api_key="test-groq-key",
        base_url="https://api.groq.com/api/openai/v1",
    )


def test_dom_extraction_and_url_verification_rejects_hallucinations_and_duplicates() -> None:
    valid_url_1 = "https://www.amazon.in/Bata-Shoes/dp/B0B7JPSBVB/ref=sr_1_1"
    valid_url_2 = "https://www.amazon.in/Puma-Sneaker/dp/B09RGJCVW6/ref=sr_1_2"
    hallucinated_url = "https://www.amazon.in/Fake-Shoe/dp/B09XYZ1234/ref=sr_1_9"

    raw_dom = {
        "record_type": "product",
        "page_url": "https://www.amazon.in/s?k=shoes",
        "page_title": "Amazon.in : shoes",
        "dom_hrefs": [valid_url_1, valid_url_2],
        "records": [
            {
                "asin": "B0B7JPSBVB",
                "product_name": "Men's Slip-on Walking Shoe",
                "current_price": "₹674",
                "rating": "4.0 out of 5 stars",
                "review_count": "(4.2K)",
                "product_url": valid_url_1,
                "availability": "",
            },
            # Duplicate ASIN should be rejected
            {
                "asin": "B0B7JPSBVB",
                "product_name": "Duplicate Bata Shoe",
                "current_price": "₹674",
                "rating": "4.0 out of 5 stars",
                "review_count": "(4.2K)",
                "product_url": valid_url_1,
                "availability": "In stock",
            },
            # Hallucinated URL not in dom_hrefs should be rejected
            {
                "asin": "B09XYZ1234",
                "product_name": "Hallucinated Shoe",
                "current_price": "₹999",
                "rating": "5.0",
                "review_count": "10",
                "product_url": hallucinated_url,
                "availability": "In stock",
            },
            {
                "asin": "B09RGJCVW6",
                "product_name": "Mens Dazzler Sneaker",
                "current_price": "₹1,549",
                "rating": "",
                "review_count": "(10.9K)",
                "product_url": valid_url_2,
                "availability": "In stock",
            },
        ],
    }

    report = BrowserUseEngine.validate_and_normalize_records(raw_dom, limit=5)
    assert report["all_urls_verified"] is True
    assert len(report["verified_records"]) == 2
    assert len(report["rejected_candidates"]) == 2
    assert report["verified_records"][0]["availability"] == "NOT FOUND"
    assert report["verified_records"][1]["rating"] == "NOT FOUND"
    reasons = {r["reason"] for r in report["rejected_candidates"]}
    assert reasons == {"duplicate_product", "url_not_in_actual_dom_hrefs"}


@pytest.mark.anyio
async def test_browser_use_navigation_search_shared_cdp_and_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = BrowserUseEngine(settings=_make_settings())
    browser_calls: List[Dict[str, Any]] = []
    stop_mock = AsyncMock(return_value=None)

    class _FakeBrowser:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            browser_calls.append({"args": args, "kwargs": kwargs})

        async def stop(self) -> None:
            await stop_mock()

    valid_url = "https://www.amazon.in/Test-Shoe/dp/B0B7JPSBVB"

    class _FakeAgent:
        def __init__(self, **kwargs: Any) -> None:
            self.workspace = Path(kwargs["workspace"])

        async def run(self, max_steps: int = 12) -> Any:
            (self.workspace / "dom_extract.json").write_text(
                json.dumps(
                    {
                        "record_type": "product",
                        "page_url": "https://www.amazon.in/s?k=shoes",
                        "page_title": "Amazon.in : shoes",
                        "dom_hrefs": [valid_url],
                        "records": [
                            {
                                "asin": "B0B7JPSBVB",
                                "product_name": "Test Shoe",
                                "current_price": "₹674",
                                "rating": "4.0 out of 5 stars",
                                "review_count": "(4.2K)",
                                "product_url": valid_url,
                                "availability": "NOT FOUND",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            return SimpleNamespace(
                number_of_steps=lambda: 4,
                errors=lambda: [],
                usage={"input": 100, "output": 20},
                structured_output=SimpleNamespace(
                    model_dump=lambda: {
                        "status": "READY",
                        "detail": "Extracted",
                        "dom_extract_file": "dom_extract.json",
                    }
                ),
            )

    monkeypatch.setattr(
        engine,
        "_import_browser_use",
        lambda: {
            "Agent": _FakeAgent,
            "Browser": _FakeBrowser,
            "ChatGoogle": MagicMock(return_value="gemini-llm"),
            "ChatOpenAI": MagicMock(return_value="groq-llm"),
        },
    )

    res = await engine.run_task(
        instruction="Open amazon.in, search for shoes, and extract 5 products",
        target_url="https://www.amazon.in/",
        cdp_url="http://127.0.0.1:9222",
    )

    assert res.status == "completed"
    assert res.steps_taken == 4
    assert res.llm_calls == 4
    assert len(res.extracted_data) == 1
    assert res.extracted_data[0]["product_url"] == valid_url
    assert res.url_verification["all_urls_verified"] is True
    assert browser_calls[0]["kwargs"]["cdp_url"] == "http://127.0.0.1:9222"
    assert browser_calls[0]["kwargs"]["keep_alive"] is True
    stop_mock.assert_awaited_once()


@pytest.mark.anyio
async def test_browser_use_timeout_and_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = BrowserUseEngine(settings=_make_settings())
    stop_mock = AsyncMock(return_value=None)

    class _FakeBrowser:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def stop(self) -> None:
            await stop_mock()

    class _SlowAgent:
        def __init__(self, **kwargs: Any) -> None:
            pass

        async def run(self, max_steps: int = 12) -> Any:
            await asyncio.sleep(5)

    monkeypatch.setattr(
        engine,
        "_import_browser_use",
        lambda: {
            "Agent": _SlowAgent,
            "Browser": _FakeBrowser,
            "ChatGoogle": MagicMock(return_value="gemini-llm"),
            "ChatOpenAI": MagicMock(return_value="groq-llm"),
        },
    )

    res = await engine.run_task(
        instruction="Slow task",
        timeout_seconds=0.05,
    )
    assert res.status == "failed"
    assert "timed out" in (res.error_message or "").lower()
    stop_mock.assert_awaited_once()


def test_orchestrator_login_pause_fallback_and_specialized_routing(
    client: TestClient, db_session: Session
) -> None:
    # 1. Login pause via BrowserUseEngine
    task_login = Task(
        prompt="Open portal.example.com and export dashboard",
        mode="autonomous",
        browser_engine="browser_use",
        status="queued",
    )
    db_session.add(task_login)
    db_session.commit()
    db_session.refresh(task_login)

    fake_bu = MagicMock()
    fake_bu.run_task = AsyncMock(
        return_value=BrowserUseExecutionResult(
            status="login_required",
            duration_ms=120,
            steps_taken=2,
            llm_calls=2,
            provider="gemini",
            model="gemini-3.5-flash-lite",
            current_url="https://portal.example.com/signin",
            login_reason="Login Required: sign-in form detected.",
        )
    )
    orch = TaskOrchestrator(
        ai_router=MagicMock(),
        browser_engine=MagicMock(),
        browser_use_engine=fake_bu,
    )
    app.dependency_overrides[get_task_orchestrator] = lambda: orch
    try:
        resp = client.post(f"/api/tasks/{task_login.id}/run")
        assert resp.status_code == 200
        assert resp.json()["status"] == "login_required"
        assert resp.json()["browserEngine"] == "browser_use"
    finally:
        app.dependency_overrides.pop(get_task_orchestrator, None)

    # 2. Playwright fallback when BrowserUseUnavailableError is raised
    task_fb = Task(
        prompt="Open example.com",
        mode="autonomous",
        browser_engine="browser_use",
        status="queued",
        plan_json={
            "task_objective": "Open example.com",
            "ordered_steps": [
                {
                    "step_number": 1,
                    "action_type": "navigate",
                    "target_description": "https://example.com",
                    "expected_outcome": "Loaded",
                    "verification_criteria": "Title visible",
                }
            ],
            "verification_criteria": ["Loaded"],
            "provider": "deterministic",
        },
    )
    db_session.add(task_fb)
    db_session.commit()
    db_session.refresh(task_fb)

    fake_bu_unavail = MagicMock()
    fake_bu_unavail.run_task = AsyncMock(
        side_effect=BrowserUseUnavailableError("browser-use unavailable")
    )
    fake_pw = MagicMock()
    fake_sess = MagicMock(
        id="sess-pw-fb",
        label="Fallback",
        engine="chromium",
        status="running",
        current_url="https://example.com",
        page_title="Example",
        viewport="1366x768",
        last_heartbeat=task_fb.created_at,
    )
    fake_pw.create_session = AsyncMock(return_value=fake_sess)
    fake_pw.close_session = AsyncMock(return_value=None)
    fake_pw.execute_step = AsyncMock(
        return_value=StepExecutionResult(
            step_number=1,
            action_type="navigate",
            target_description="https://example.com",
            status="completed",
            duration_ms=20,
            current_url="https://example.com",
        )
    )
    orch_fb = TaskOrchestrator(
        ai_router=MagicMock(),
        browser_engine=fake_pw,
        browser_use_engine=fake_bu_unavail,
    )
    app.dependency_overrides[get_task_orchestrator] = lambda: orch_fb
    try:
        resp_fb = client.post(f"/api/tasks/{task_fb.id}/run")
        assert resp_fb.status_code == 200
        assert resp_fb.json()["status"] == "completed"
        fake_pw.create_session.assert_awaited_once()
    finally:
        app.dependency_overrides.pop(get_task_orchestrator, None)

    # 3. Specialized workflows (e.g. Excel / Gmail) never route to BrowserUseEngine
    task_excel = Task(
        prompt="Create an Excel workbook report.xlsx",
        mode="autonomous",
        browser_engine="browser_use",
        status="queued",
        plan_json={
            "task_objective": "Create Excel",
            "ordered_steps": [
                {
                    "step_number": 1,
                    "action_type": "verify",
                    "target_description": "done",
                    "expected_outcome": "done",
                    "verification_criteria": "done",
                }
            ],
            "verification_criteria": ["done"],
            "provider": "deterministic",
        },
    )
    db_session.add(task_excel)
    db_session.commit()
    db_session.refresh(task_excel)

    fake_bu_never = MagicMock()
    fake_bu_never.run_task = AsyncMock()
    orch_spec = TaskOrchestrator(
        ai_router=MagicMock(),
        browser_engine=fake_pw,
        browser_use_engine=fake_bu_never,
    )
    app.dependency_overrides[get_task_orchestrator] = lambda: orch_spec
    try:
        client.post(f"/api/tasks/{task_excel.id}/run")
        fake_bu_never.run_task.assert_not_awaited()
    finally:
        app.dependency_overrides.pop(get_task_orchestrator, None)
