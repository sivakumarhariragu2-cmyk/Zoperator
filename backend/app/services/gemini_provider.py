import asyncio
import json
import logging
from typing import Any, Dict, Optional

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.schemas.plan import TaskExecutionPlan
from app.services.ai_router import (
    AIInvalidResponseError,
    AIMissingCredentialsError,
    AIProviderError,
    AIRateLimitError,
    AITimeoutError,
    BaseAIProvider,
    RETRYABLE_STATUS_CODES,
)

logger = logging.getLogger("zoperator.ai.gemini")

SYSTEM_INSTRUCTION = """You are Z-Operator's autonomous task planner (supporting both browser automation and Windows desktop Microsoft Excel automation).
Convert the user's natural-language instruction into a structured JSON execution plan.
Rules:
- You are ONLY a planner generating a JSON plan; do NOT execute any actions and NEVER refuse with prose.
- Return valid JSON matching the requested schema.
- Provide a clear `task_objective`.
- Provide sequential `ordered_steps` starting at `step_number: 1`.
- Each step must specify `action_type`, `target_description`, `expected_outcome`, `verification_criteria`, and optional `input_value`.
- Allowed `action_type` values:
  * Browser: navigate, click, type, select, extract, wait, scroll, verify, assert
  * Excel: excel_create, excel_open, excel_write, excel_read, excel_format, excel_save, excel_verify
- CRITICAL `target_description` format rules:
  * For browser `navigate`: `target_description` MUST be the exact full URL (e.g., "https://example.com"), NEVER "Browser address bar" or prose. NEVER invent or guess placeholder URLs (such as `https://forms.gle/sample-form-link`, `example.com/form`, or `your-form-url`). Preserve any user-provided URL verbatim.
  * For general web search/research tasks where the user does not explicitly request Google, use https://www.bing.com (search box `#sb_form_q`).
  * For Google Forms: do NOT assume every form contains text, radio, checkbox, and dropdown fields; inspect the actual form DOM first and never submit without human approval.
  * For browser `click`, `type`, `extract`, `verify`: `target_description` MUST be a non-empty valid CSS selector (e.g., "h1", "#submit-btn", "input[name='email']") or exact visible button/link text (e.g., "Submit Payment"), NEVER an empty string, a descriptive sentence, or an invented variable name like "extracted_titles".
  * For browser `wait` and `scroll`: `target_description` MUST NEVER be empty (e.g. use "1500ms" or a selector for `wait`, and "page" for `scroll`).
  * Use a SINGLE `extract` step to capture paired fields (e.g. title, price, URL) from repeated items — do NOT emit duplicate `extract` steps with the same selector.
  * For Excel actions (`excel_create`, `excel_open`, `excel_write`, `excel_read`, `excel_format`, `excel_save`, `excel_verify`): put the sheet/cell/range or workbook target in `target_description` (e.g., "Internship Tracker", "A1:D1", "A2:D4", "Internship_Tracker.xlsx") and put values/formulas/format/file path in `input_value`.
- Provide overall `verification_criteria` as a non-empty list of strings."""


def _strip_markdown_fences(raw_text: str) -> str:
    text = raw_text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text


class GeminiProvider(BaseAIProvider):
    """Official Google Gemini API provider for structured task planning."""

    provider_name = "gemini"

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
        client: Optional[Any] = None,
    ) -> None:
        settings: Settings = get_settings()
        self.api_key = (api_key if api_key is not None else settings.gemini_api_key).strip()
        self.model = (model if model is not None else settings.gemini_model).strip() or "gemini-3.5-flash-lite"
        self.timeout_seconds = (
            timeout_seconds if timeout_seconds is not None else settings.ai_timeout_seconds
        )
        self._client = client

    def _get_client(self) -> Any:
        if not self.api_key:
            raise AIMissingCredentialsError(self.provider_name)
        if self._client is None:
            self._client = genai.Client(
                api_key=self.api_key,
                http_options=genai_types.HttpOptions(
                    timeout=int(max(self.timeout_seconds, 1.0) * 1000)
                ),
            )
        return self._client

    def _build_user_prompt(
        self, instruction: str, context: Optional[Dict[str, Any]] = None
    ) -> str:
        if not context:
            return f"Task instruction:\n{instruction}"
        serialized_context = json.dumps(context, default=str)
        return f"Task instruction:\n{instruction}\n\nContext:\n{serialized_context}"

    async def generate_plan(
        self, instruction: str, context: Optional[Dict[str, Any]] = None
    ) -> TaskExecutionPlan:
        client = self._get_client()
        prompt_text = self._build_user_prompt(instruction, context)

        config = genai_types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            response_mime_type="application/json",
            response_schema=TaskExecutionPlan,
            temperature=0.1,
        )

        try:
            response = await asyncio.wait_for(
                client.aio.models.generate_content(
                    model=self.model,
                    contents=prompt_text,
                    config=config,
                ),
                timeout=self.timeout_seconds,
            )
        except (asyncio.TimeoutError, TimeoutError) as exc:
            raise AITimeoutError(self.provider_name, self.timeout_seconds) from exc
        except genai_errors.APIError as exc:
            status_code = getattr(exc, "code", None)
            if status_code == 429:
                raise AIRateLimitError(self.provider_name, str(exc)) from exc
            is_retryable = status_code in RETRYABLE_STATUS_CODES
            raise AIProviderError(
                f"Gemini API error: {exc}",
                status_code=status_code if isinstance(status_code, int) else 502,
                provider=self.provider_name,
                retryable=is_retryable,
            ) from exc
        except Exception as exc:
            if "timeout" in str(exc).lower():
                raise AITimeoutError(self.provider_name, self.timeout_seconds) from exc
            raise AIProviderError(
                f"Gemini request failed: {exc}",
                provider=self.provider_name,
                retryable=True,
            ) from exc

        raw_text = getattr(response, "text", None)
        if not raw_text or not raw_text.strip():
            raise AIInvalidResponseError(self.provider_name, "Empty response body")

        cleaned = _strip_markdown_fences(raw_text)
        try:
            payload = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise AIInvalidResponseError(
                self.provider_name, f"Malformed JSON ({exc.msg})"
            ) from exc

        if isinstance(payload, dict):
            payload["provider"] = self.provider_name
            payload["model"] = self.model

        try:
            return TaskExecutionPlan.model_validate(payload)
        except ValidationError as exc:
            raise AIInvalidResponseError(
                self.provider_name, f"Schema validation failed: {exc.errors()}"
            ) from exc
