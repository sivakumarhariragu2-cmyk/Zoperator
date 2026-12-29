import asyncio
import json
from types import SimpleNamespace
from typing import Any, Dict, Optional

from google.genai import errors as genai_errors
import pytest
from pydantic import ValidationError

from app.core.config import get_settings
from app.schemas.plan import TaskExecutionPlan
from app.services.ai_router import (
    AIInvalidResponseError,
    AIMissingCredentialsError,
    AIProviderError,
    AIProviderRouter,
    AIRateLimitError,
    AITimeoutError,
    BaseAIProvider,
)
from app.services.gemini_provider import GeminiProvider


class _StubModels:
    def __init__(self, handler) -> None:
        self._handler = handler

    async def generate_content(self, **kwargs):
        return await self._handler(**kwargs)


class _StubClient:
    def __init__(self, handler) -> None:
        self.aio = SimpleNamespace(models=_StubModels(handler))


def _valid_plan_dict() -> Dict[str, Any]:
    return {
        "task_objective": "Open the pricing page and verify annual billing toggle.",
        "ordered_steps": [
            {
                "step_number": 1,
                "action_type": "navigate",
                "target_description": "https://example.com/pricing",
                "expected_outcome": "Pricing page loads with plan cards visible.",
                "verification_criteria": "HTTP 200 and heading 'Pricing' visible.",
            },
            {
                "step_number": 2,
                "action_type": "verify",
                "target_description": "Annual billing toggle",
                "expected_outcome": "Toggle is interactive and updates prices.",
                "verification_criteria": "Displayed prices reflect annual discount.",
            },
        ],
        "verification_criteria": [
            "Pricing page rendered without errors",
            "Annual billing state verified",
        ],
    }


def test_plan_schema_validates_structured_plan() -> None:
    plan = TaskExecutionPlan.model_validate(_valid_plan_dict())
    assert plan.task_objective.startswith("Open the pricing page")
    assert len(plan.ordered_steps) == 2
    assert plan.ordered_steps[0].action_type == "navigate"


def test_plan_schema_rejects_non_sequential_steps() -> None:
    bad = _valid_plan_dict()
    bad["ordered_steps"][1]["step_number"] = 5
    with pytest.raises(ValidationError):
        TaskExecutionPlan.model_validate(bad)


def test_plan_schema_rejects_invalid_action_type() -> None:
    bad = _valid_plan_dict()
    bad["ordered_steps"][0]["action_type"] = "delete_database"
    with pytest.raises(ValidationError):
        TaskExecutionPlan.model_validate(bad)


def test_gemini_provider_missing_api_key_raises() -> None:
    provider = GeminiProvider(api_key="")
    with pytest.raises(AIMissingCredentialsError):
        asyncio.run(provider.generate_plan("Open example.com"))


def test_gemini_provider_handles_valid_json_response() -> None:
    async def handler(**_kwargs):
        return SimpleNamespace(text=json.dumps(_valid_plan_dict()))

    provider = GeminiProvider(
        api_key="test-key",
        model="gemini-2.5-flash",
        client=_StubClient(handler),
    )
    plan = asyncio.run(provider.generate_plan("Verify pricing page"))
    assert plan.provider == "gemini"
    assert plan.model == "gemini-2.5-flash"
    assert len(plan.ordered_steps) == 2


def test_gemini_provider_rejects_empty_and_malformed_json() -> None:
    async def empty_handler(**_kwargs):
        return SimpleNamespace(text="   ")

    provider_empty = GeminiProvider(api_key="test-key", client=_StubClient(empty_handler))
    with pytest.raises(AIInvalidResponseError):
        asyncio.run(provider_empty.generate_plan("Open example.com"))

    async def bad_json_handler(**_kwargs):
        return SimpleNamespace(text="{not-valid-json")

    provider_bad_json = GeminiProvider(api_key="test-key", client=_StubClient(bad_json_handler))
    with pytest.raises(AIInvalidResponseError):
        asyncio.run(provider_bad_json.generate_plan("Open example.com"))


def test_gemini_provider_rejects_schema_mismatch() -> None:
    async def mismatch_handler(**_kwargs):
        return SimpleNamespace(text=json.dumps({"task_objective": "Missing steps"}))

    provider = GeminiProvider(api_key="test-key", client=_StubClient(mismatch_handler))
    with pytest.raises(AIInvalidResponseError):
        asyncio.run(provider.generate_plan("Open example.com"))


def test_gemini_provider_handles_timeout() -> None:
    async def slow_handler(**_kwargs):
        await asyncio.sleep(0.2)
        return SimpleNamespace(text="{}")

    provider = GeminiProvider(
        api_key="test-key",
        timeout_seconds=0.02,
        client=_StubClient(slow_handler),
    )
    with pytest.raises(AITimeoutError):
        asyncio.run(provider.generate_plan("Open example.com"))


def test_gemini_provider_handles_rate_limit_and_api_errors() -> None:
    async def rate_limit_handler(**_kwargs):
        raise genai_errors.APIError(429, {"error": {"message": "Quota exceeded"}})

    provider_429 = GeminiProvider(api_key="test-key", client=_StubClient(rate_limit_handler))
    with pytest.raises(AIRateLimitError):
        asyncio.run(provider_429.generate_plan("Open example.com"))

    async def server_err_handler(**_kwargs):
        raise genai_errors.APIError(500, {"error": {"message": "Internal error"}})

    provider_500 = GeminiProvider(api_key="test-key", client=_StubClient(server_err_handler))
    with pytest.raises(AIProviderError):
        asyncio.run(provider_500.generate_plan("Open example.com"))


def test_router_supports_fallback_without_fabricating_on_total_failure() -> None:
    class _FailingPrimary(BaseAIProvider):
        provider_name = "gemini"

        async def generate_plan(
            self, instruction: str, context: Optional[Dict[str, Any]] = None
        ) -> TaskExecutionPlan:
            raise AIRateLimitError("gemini")

    class _FallbackProvider(BaseAIProvider):
        provider_name = "groq"

        async def generate_plan(
            self, instruction: str, context: Optional[Dict[str, Any]] = None
        ) -> TaskExecutionPlan:
            data = _valid_plan_dict()
            data["provider"] = "groq"
            return TaskExecutionPlan.model_validate(data)

    router_ok = AIProviderRouter(primary=_FailingPrimary(), fallbacks=[_FallbackProvider()])
    plan = asyncio.run(router_ok.plan_task("Verify pricing page"))
    assert plan.provider == "groq"

    router_fail = AIProviderRouter(primary=_FailingPrimary(), fallbacks=[])
    with pytest.raises(AIRateLimitError):
        asyncio.run(router_fail.plan_task("Verify pricing page"))


def test_plan_schema_normalizes_empty_and_whitespace_target_descriptions() -> None:
    payload = {
        "task_objective": "Wait, scroll, extract, and verify page content.",
        "ordered_steps": [
            {
                "step_number": 1,
                "action_type": "navigate",
                "target_description": "https://example.com",
                "expected_outcome": "Page loads.",
                "verification_criteria": "URL is example.com.",
            },
            {
                "step_number": 2,
                "action_type": "wait",
                "target_description": "",
                "input_value": "2000ms",
                "expected_outcome": "Wait completes.",
                "verification_criteria": "Page settled.",
            },
            {
                "step_number": 3,
                "action_type": "scroll",
                "target_description": "   ",
                "expected_outcome": "Page scrolled.",
                "verification_criteria": "Scroll position changed.",
            },
            {
                "step_number": 4,
                "action_type": "extract",
                "target_description": "",
                "expected_outcome": "Content extracted.",
                "verification_criteria": "Records returned.",
            },
            {
                "step_number": 5,
                "action_type": "verify",
                "target_description": "\t  \n",
                "expected_outcome": "Content verified.",
                "verification_criteria": "Expected elements present.",
            },
        ],
        "verification_criteria": ["All steps completed"],
    }
    plan = TaskExecutionPlan.model_validate(payload)
    assert plan.ordered_steps[1].target_description == "2000ms"
    assert plan.ordered_steps[2].target_description == "page"
    assert plan.ordered_steps[3].target_description == "body"
    assert plan.ordered_steps[4].target_description == "page content"


def test_plan_schema_rejects_empty_target_description_for_navigate() -> None:
    bad = _valid_plan_dict()
    bad["ordered_steps"][0]["target_description"] = "   "
    with pytest.raises(ValidationError):
        TaskExecutionPlan.model_validate(bad)


def test_plan_schema_rejects_completely_empty_step() -> None:
    bad = _valid_plan_dict()
    bad["ordered_steps"][1] = {
        "step_number": 2,
        "action_type": "click",
        "target_description": "",
        "expected_outcome": "",
        "verification_criteria": "",
    }
    with pytest.raises(ValidationError):
        TaskExecutionPlan.model_validate(bad)


def test_gemini_provider_normalizes_empty_wait_target_description() -> None:
    payload = _valid_plan_dict()
    payload["ordered_steps"].append(
        {
            "step_number": 3,
            "action_type": "wait",
            "target_description": "",
            "input_value": "1500ms",
            "expected_outcome": "Wait completes.",
            "verification_criteria": "DOM ready.",
        }
    )

    async def handler(**_kwargs):
        return SimpleNamespace(text=json.dumps(payload))

    provider = GeminiProvider(
        api_key="test-key",
        model="gemini-2.5-flash",
        client=_StubClient(handler),
    )
    plan = asyncio.run(provider.generate_plan("Open pricing page and wait"))
    assert len(plan.ordered_steps) == 3
    assert plan.ordered_steps[2].target_description == "1500ms"


@pytest.mark.skipif(
    not get_settings().gemini_api_key.strip(),
    reason="GEMINI_API_KEY not configured in environment/.env",
)
def test_gemini_real_api_smoke() -> None:
    provider = GeminiProvider()
    plan = asyncio.run(
        provider.generate_plan("Open https://example.com and verify the main heading is visible.")
    )
    assert plan.task_objective
    assert len(plan.ordered_steps) >= 1
    assert len(plan.verification_criteria) >= 1
