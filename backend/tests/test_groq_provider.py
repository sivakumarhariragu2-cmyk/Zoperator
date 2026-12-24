import asyncio
import json
from types import SimpleNamespace
from typing import Any, Dict

import groq
import httpx
import pytest

from app.core.config import get_settings
from app.schemas.plan import TaskExecutionPlan
from app.services.ai_router import (
    AIInvalidResponseError,
    AIMissingCredentialsError,
    AIProviderError,
    AIProviderRouter,
    AIRateLimitError,
    AITimeoutError,
)
from app.services.gemini_provider import GeminiProvider
from app.services.groq_provider import GroqProvider


class _StubCompletions:
    def __init__(self, handler) -> None:
        self._handler = handler

    async def create(self, **kwargs):
        return await self._handler(**kwargs)


class _StubGroqClient:
    def __init__(self, handler) -> None:
        self.chat = SimpleNamespace(completions=_StubCompletions(handler))


class _StubGeminiModels:
    def __init__(self, handler) -> None:
        self._handler = handler

    async def generate_content(self, **kwargs):
        return await self._handler(**kwargs)


class _StubGeminiClient:
    def __init__(self, handler) -> None:
        self.aio = SimpleNamespace(models=_StubGeminiModels(handler))


def _valid_plan_dict() -> Dict[str, Any]:
    return {
        "task_objective": "Open example.com and verify heading visibility.",
        "ordered_steps": [
            {
                "step_number": 1,
                "action_type": "navigate",
                "target_description": "https://example.com",
                "expected_outcome": "Page loads cleanly.",
                "verification_criteria": "HTTP 200 and main heading visible.",
            },
            {
                "step_number": 2,
                "action_type": "verify",
                "target_description": "Main h1 heading",
                "expected_outcome": "Heading text is present.",
                "verification_criteria": "Element h1 is visible in DOM.",
            },
        ],
        "verification_criteria": ["Main heading is visible"],
    }


def _groq_response(content: str) -> Any:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
    )


def test_groq_provider_parses_and_validates_plan() -> None:
    async def handler(**_kwargs):
        return _groq_response(json.dumps(_valid_plan_dict()))

    provider = GroqProvider(
        api_key="test-groq-key",
        model="openai/gpt-oss-20b",
        client=_StubGroqClient(handler),
    )
    plan = asyncio.run(provider.generate_plan("Open example.com"))
    assert isinstance(plan, TaskExecutionPlan)
    assert plan.provider == "groq"
    assert plan.model == "openai/gpt-oss-20b"
    assert len(plan.ordered_steps) == 2


def test_groq_provider_missing_key_raises() -> None:
    provider = GroqProvider(api_key="")
    with pytest.raises(AIMissingCredentialsError):
        asyncio.run(provider.generate_plan("Open example.com"))


def test_groq_provider_invalid_response_raises_non_retryable() -> None:
    async def empty_handler(**_kwargs):
        return _groq_response("   ")

    provider_empty = GroqProvider(api_key="test-key", client=_StubGroqClient(empty_handler))
    with pytest.raises(AIInvalidResponseError) as exc_empty:
        asyncio.run(provider_empty.generate_plan("Open example.com"))
    assert exc_empty.value.retryable is False

    async def bad_json_handler(**_kwargs):
        return _groq_response("{broken json")

    provider_bad = GroqProvider(api_key="test-key", client=_StubGroqClient(bad_json_handler))
    with pytest.raises(AIInvalidResponseError):
        asyncio.run(provider_bad.generate_plan("Open example.com"))


def test_groq_provider_timeout_and_rate_limit_and_invalid_key() -> None:
    async def timeout_handler(**_kwargs):
        await asyncio.sleep(0.2)
        return _groq_response("{}")

    provider_to = GroqProvider(
        api_key="test-key",
        timeout_seconds=0.02,
        client=_StubGroqClient(timeout_handler),
    )
    with pytest.raises(AITimeoutError) as exc_to:
        asyncio.run(provider_to.generate_plan("Open example.com"))
    assert exc_to.value.retryable is True

    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")

    async def rate_limit_handler(**_kwargs):
        resp = httpx.Response(429, request=req)
        raise groq.RateLimitError("Rate limit exceeded", response=resp, body=None)

    provider_rl = GroqProvider(api_key="test-key", client=_StubGroqClient(rate_limit_handler))
    with pytest.raises(AIRateLimitError) as exc_rl:
        asyncio.run(provider_rl.generate_plan("Open example.com"))
    assert exc_rl.value.retryable is True

    async def auth_err_handler(**_kwargs):
        resp = httpx.Response(401, request=req)
        raise groq.APIStatusError("Invalid API Key", response=resp, body=None)

    provider_auth = GroqProvider(api_key="bad-key", client=_StubGroqClient(auth_err_handler))
    with pytest.raises(AIProviderError) as exc_auth:
        asyncio.run(provider_auth.generate_plan("Open example.com"))
    assert exc_auth.value.status_code == 401
    assert exc_auth.value.retryable is False


def test_fallback_gemini_503_and_429_to_groq_success() -> None:
    from google.genai import errors as genai_errors

    async def gemini_503(**_kwargs):
        raise genai_errors.APIError(503, {"error": {"message": "Unavailable"}})

    async def gemini_429(**_kwargs):
        raise genai_errors.APIError(429, {"error": {"message": "Quota exceeded"}})

    async def groq_ok(**_kwargs):
        return _groq_response(json.dumps(_valid_plan_dict()))

    groq_provider = GroqProvider(api_key="test-groq", client=_StubGroqClient(groq_ok))

    router_503 = AIProviderRouter(
        primary=GeminiProvider(api_key="test-gem", client=_StubGeminiClient(gemini_503)),
        fallbacks=[groq_provider],
    )
    plan_503 = asyncio.run(router_503.plan_task("Open example.com"))
    assert plan_503.provider == "groq"

    router_429 = AIProviderRouter(
        primary=GeminiProvider(api_key="test-gem", client=_StubGeminiClient(gemini_429)),
        fallbacks=[groq_provider],
    )
    plan_429 = asyncio.run(router_429.plan_task("Open example.com"))
    assert plan_429.provider == "groq"


def test_router_does_not_fallback_on_invalid_task_or_schema_error() -> None:
    called_fallback = False

    async def gemini_bad_schema(**_kwargs):
        return SimpleNamespace(text=json.dumps({"task_objective": "Missing steps"}))

    async def groq_should_not_run(**_kwargs):
        nonlocal called_fallback
        called_fallback = True
        return _groq_response(json.dumps(_valid_plan_dict()))

    router = AIProviderRouter(
        primary=GeminiProvider(api_key="test-gem", client=_StubGeminiClient(gemini_bad_schema)),
        fallbacks=[GroqProvider(api_key="test-groq", client=_StubGroqClient(groq_should_not_run))],
    )

    with pytest.raises(AIInvalidResponseError):
        asyncio.run(router.plan_task("Open example.com"))
    assert called_fallback is False

    with pytest.raises(AIProviderError) as empty_exc:
        asyncio.run(router.plan_task("   "))
    assert empty_exc.value.status_code == 400
    assert called_fallback is False


def test_router_total_provider_failure_raises_without_fabricating() -> None:
    from google.genai import errors as genai_errors

    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")

    async def gemini_503(**_kwargs):
        raise genai_errors.APIError(503, {"error": {"message": "Unavailable"}})

    async def groq_429(**_kwargs):
        resp = httpx.Response(429, request=req)
        raise groq.RateLimitError("Rate limit", response=resp, body=None)

    router = AIProviderRouter(
        primary=GeminiProvider(api_key="test-gem", client=_StubGeminiClient(gemini_503)),
        fallbacks=[GroqProvider(api_key="test-groq", client=_StubGroqClient(groq_429))],
    )

    with pytest.raises(AIRateLimitError) as exc:
        asyncio.run(router.plan_task("Open example.com"))
    assert exc.value.provider == "groq"


@pytest.mark.skipif(
    not get_settings().groq_api_key.strip(),
    reason="GROQ_API_KEY not configured in environment/.env",
)
@pytest.mark.parametrize(
    "prompt",
    [
        "Open https://news.ycombinator.com, extract the top 5 story titles and URLs, and verify 5 items were captured.",
        "Navigate to https://example.com/login, fill in username and password fields, click Sign In, and verify the dashboard header appears.",
        "Open https://playwright.dev/docs/intro, scroll to the installation section, and verify the npm install command is visible.",
    ],
)
def test_groq_real_api_smoke_three_prompts(prompt: str) -> None:
    provider = GroqProvider()
    plan = asyncio.run(provider.generate_plan(prompt))
    assert plan.provider == "groq"
    assert plan.model == get_settings().groq_model
    assert plan.task_objective
    assert len(plan.ordered_steps) >= 1
    assert len(plan.verification_criteria) >= 1


def test_groq_retries_without_response_format_on_json_validate_failed() -> None:
    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    calls = []

    async def handler(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            resp = httpx.Response(
                400,
                request=req,
                json={
                    "error": {
                        "message": "Failed to validate JSON.",
                        "code": "json_validate_failed",
                        "failed_generation": "",
                    }
                },
            )
            raise groq.BadRequestError(
                "Error code: 400 - {'error': {'code': 'json_validate_failed', 'failed_generation': ''}}",
                response=resp,
                body=None,
            )
        return _groq_response(f"Here is the plan:\n```json\n{json.dumps(_valid_plan_dict())}\n```")

    provider = GroqProvider(
        api_key="test-groq-key",
        model="openai/gpt-oss-20b",
        client=_StubGroqClient(handler),
    )
    plan = asyncio.run(provider.generate_plan("Open example.com"))
    assert len(calls) == 2
    assert calls[0].get("response_format") == {"type": "json_object"}
    assert "response_format" not in calls[1]
    assert calls[0].get("max_completion_tokens") == 4096
    assert plan.provider == "groq"


def test_groq_bounded_retry_on_empty_and_malformed_json_raises_invalid() -> None:
    empty_calls = 0

    async def empty_handler(**_kwargs):
        nonlocal empty_calls
        empty_calls += 1
        return _groq_response("   ")

    p_empty = GroqProvider(api_key="test-groq-key", client=_StubGroqClient(empty_handler))
    with pytest.raises(AIInvalidResponseError, match="Empty response body"):
        asyncio.run(p_empty.generate_plan("Open example.com"))
    assert empty_calls == 2

    malformed_calls = 0

    async def malformed_handler(**_kwargs):
        nonlocal malformed_calls
        malformed_calls += 1
        return _groq_response("{not valid json")

    p_bad = GroqProvider(api_key="test-groq-key", client=_StubGroqClient(malformed_handler))
    with pytest.raises(AIInvalidResponseError, match="Malformed JSON"):
        asyncio.run(p_bad.generate_plan("Open example.com"))
    assert malformed_calls == 2


def test_groq_excel_task_planning_schema() -> None:
    excel_plan = {
        "task_objective": "Create Internship Tracker workbook with headers, 3 records, formatting, and save.",
        "ordered_steps": [
            {
                "step_number": 1,
                "action_type": "excel_create",
                "target_description": "Internship Tracker",
                "expected_outcome": "Workbook and sheet created.",
                "verification_criteria": "Sheet named Internship Tracker exists.",
            },
            {
                "step_number": 2,
                "action_type": "excel_write",
                "target_description": "A1:D1",
                "input_value": '[["Name", "Company", "Role", "Status"]]',
                "expected_outcome": "Header columns written.",
                "verification_criteria": "A1:D1 contains Name, Company, Role, Status.",
            },
            {
                "step_number": 3,
                "action_type": "excel_format",
                "target_description": "A1:D1",
                "input_value": "bold=true",
                "expected_outcome": "Header row formatted.",
                "verification_criteria": "A1:D1 font is bold.",
            },
            {
                "step_number": 4,
                "action_type": "excel_save",
                "target_description": "Internship_Tracker.xlsx",
                "expected_outcome": "Workbook saved.",
                "verification_criteria": "File exists on disk.",
            },
        ],
        "verification_criteria": ["Internship Tracker saved with 3 sample records"],
    }

    async def handler(**_kwargs):
        return _groq_response(json.dumps(excel_plan))

    provider = GroqProvider(api_key="test-groq-key", client=_StubGroqClient(handler))
    plan = asyncio.run(
        provider.generate_plan(
            "Create an Excel sheet named Internship Tracker. Add columns Name, Company, Role and Status."
        )
    )
    assert plan.ordered_steps[0].action_type == "excel_create"
    assert plan.ordered_steps[2].action_type == "excel_format"
    assert plan.ordered_steps[3].action_type == "excel_save"
