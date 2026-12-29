import asyncio
import json
import logging
from typing import Any, Dict, Optional

import groq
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

logger = logging.getLogger("zoperator.ai.groq")

GROQ_SYSTEM_INSTRUCTION = """You are Z-Operator's autonomous task planner (supporting both browser automation and Windows desktop Microsoft Excel automation).
Convert the user's natural-language instruction into a single JSON object matching this exact schema:
{
  "task_objective": "string (clear summary of the goal)",
  "ordered_steps": [
    {
      "step_number": 1,
      "action_type": "navigate | click | type | select | extract | wait | scroll | verify | assert | excel_create | excel_open | excel_write | excel_read | excel_format | excel_save | excel_verify",
      "target_description": "string (URL, CSS selector, or Excel sheet/cell/range/file target)",
      "expected_outcome": "string",
      "verification_criteria": "string",
      "input_value": "optional string or null"
    }
  ],
  "verification_criteria": ["non-empty list of overall verification criteria strings"]
}
Rules:
- Return ONLY a single valid JSON object (no markdown fences, no commentary, no prose).
- You are ONLY a planner generating a JSON plan; do NOT execute actions and NEVER refuse with prose.
- `step_number` must be sequential starting at 1.
- `action_type` must be strictly one of:
  * Browser: navigate, click, type, select, extract, wait, scroll, verify, assert
  * Excel: excel_create, excel_open, excel_write, excel_read, excel_format, excel_save, excel_verify
- For general web search/research tasks where the user does not explicitly request Google, use https://www.bing.com (search box `#sb_form_q`).
- CRITICAL `target_description` format rules:
  * For browser `navigate`: `target_description` MUST be the exact full URL (e.g., "https://example.com"), NEVER "Browser address bar" or prose. NEVER invent or guess placeholder URLs (such as `https://forms.gle/sample-form-link`, `example.com/form`, or `your-form-url`). Preserve any user-provided URL verbatim.
  * For Google Forms: do NOT assume every form contains text, radio, checkbox, and dropdown fields; inspect the actual form DOM first and never submit without human approval.
  * For browser `click`, `type`, `extract`, `verify`: `target_description` MUST be a non-empty valid CSS selector (e.g., "h1", "#submit-btn") or exact visible button/link text, NEVER an empty string, a descriptive sentence, or an invented variable name like "extracted_titles".
  * For browser `wait` and `scroll`: `target_description` MUST NEVER be empty (e.g. use "1500ms" or a selector for `wait`, and "page" for `scroll`).
  * Use a SINGLE `extract` step to capture paired fields (e.g. title, price, URL) from repeated items — do NOT emit duplicate `extract` steps with the same selector.
  * For Excel actions: put the sheet/cell/range/workbook target in `target_description` (e.g., "Internship Tracker", "A1:D1", "A2:D4", "Internship_Tracker.xlsx") and values/format/file path in `input_value`."""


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


def _extract_json_object(raw_text: str) -> str:
    """Strip markdown fences and isolate the outermost JSON object if surrounded by prose."""
    cleaned = _strip_markdown_fences(raw_text)
    if cleaned.startswith("{") and cleaned.endswith("}"):
        return cleaned
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        return cleaned[start : end + 1]
    return cleaned


class GroqProvider(BaseAIProvider):
    """Official Groq API provider for structured browser task planning."""

    provider_name = "groq"

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
        client: Optional[Any] = None,
    ) -> None:
        settings: Settings = get_settings()
        self.api_key = (api_key if api_key is not None else settings.groq_api_key).strip()
        self.model = (
            (model if model is not None else settings.groq_model).strip()
            or "openai/gpt-oss-20b"
        )
        self.timeout_seconds = (
            timeout_seconds if timeout_seconds is not None else settings.ai_timeout_seconds
        )
        self._client = client

    def _get_client(self) -> Any:
        if not self.api_key:
            raise AIMissingCredentialsError(self.provider_name)
        if self._client is None:
            self._client = groq.AsyncGroq(
                api_key=self.api_key,
                timeout=self.timeout_seconds,
            )
        return self._client

    def _build_user_prompt(
        self, instruction: str, context: Optional[Dict[str, Any]] = None
    ) -> str:
        if not context:
            return f"Task instruction:\n{instruction}"
        serialized_context = json.dumps(context, default=str)
        return f"Task instruction:\n{instruction}\n\nContext:\n{serialized_context}"

    async def _request_completion(
        self,
        client: Any,
        messages: list[Dict[str, str]],
        use_json_mode: bool,
    ) -> Any:
        kwargs: Dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.1,
            "max_completion_tokens": 4096,
        }
        if use_json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        return await asyncio.wait_for(
            client.chat.completions.create(**kwargs),
            timeout=self.timeout_seconds,
        )

    async def generate_plan(
        self, instruction: str, context: Optional[Dict[str, Any]] = None
    ) -> TaskExecutionPlan:
        client = self._get_client()
        user_prompt = self._build_user_prompt(instruction, context)
        messages: list[Dict[str, str]] = [
            {"role": "system", "content": GROQ_SYSTEM_INSTRUCTION},
            {"role": "user", "content": user_prompt},
        ]

        last_invalid_error: Optional[AIInvalidResponseError] = None
        for attempt in range(2):
            use_json_mode = attempt == 0
            try:
                response = await self._request_completion(
                    client=client,
                    messages=messages,
                    use_json_mode=use_json_mode,
                )
            except (asyncio.TimeoutError, TimeoutError, groq.APITimeoutError) as exc:
                raise AITimeoutError(self.provider_name, self.timeout_seconds) from exc
            except groq.RateLimitError as exc:
                raise AIRateLimitError(self.provider_name, str(exc)) from exc
            except groq.APIConnectionError as exc:
                raise AIProviderError(
                    f"Groq connection error: {exc}",
                    status_code=503,
                    provider=self.provider_name,
                    retryable=True,
                ) from exc
            except groq.APIStatusError as exc:
                status_code = getattr(exc, "status_code", 502)
                if status_code == 429:
                    raise AIRateLimitError(self.provider_name, str(exc)) from exc
                err_text = str(exc)
                if (
                    attempt == 0
                    and status_code == 400
                    and "json_validate_failed" in err_text.lower()
                ):
                    logger.warning(
                        "Groq json_validate_failed on attempt 1 (model=%s); retrying without response_format",
                        self.model,
                    )
                    last_invalid_error = AIInvalidResponseError(
                        self.provider_name, f"Groq json_validate_failed: {err_text}"
                    )
                    continue
                raise AIProviderError(
                    f"Groq API error: {exc}",
                    status_code=status_code,
                    provider=self.provider_name,
                    retryable=status_code in RETRYABLE_STATUS_CODES,
                ) from exc
            except Exception as exc:
                if "timeout" in str(exc).lower():
                    raise AITimeoutError(self.provider_name, self.timeout_seconds) from exc
                raise AIProviderError(
                    f"Groq request failed: {exc}",
                    provider=self.provider_name,
                    retryable=True,
                ) from exc

            choices = getattr(response, "choices", None) or []
            raw_text = (
                getattr(getattr(choices[0], "message", None), "content", None)
                if choices
                else None
            )
            if not raw_text or not raw_text.strip():
                last_invalid_error = AIInvalidResponseError(
                    self.provider_name, "Empty response body"
                )
                if attempt == 0:
                    logger.warning("Groq returned empty content on attempt 1; retrying once")
                    continue
                raise last_invalid_error

            cleaned = _extract_json_object(raw_text)
            try:
                payload = json.loads(cleaned)
            except json.JSONDecodeError as exc:
                last_invalid_error = AIInvalidResponseError(
                    self.provider_name, f"Malformed JSON ({exc.msg})"
                )
                if attempt == 0:
                    logger.warning("Groq returned malformed JSON on attempt 1; retrying once")
                    messages = [
                        {"role": "system", "content": GROQ_SYSTEM_INSTRUCTION},
                        {
                            "role": "user",
                            "content": f"{user_prompt}\n\nIMPORTANT: Your previous response was not valid JSON ({exc.msg}). Output ONLY a single valid JSON object matching TaskExecutionPlan.",
                        },
                    ]
                    continue
                raise last_invalid_error from exc

            if isinstance(payload, dict):
                payload["provider"] = self.provider_name
                payload["model"] = self.model

            try:
                return TaskExecutionPlan.model_validate(payload)
            except ValidationError as exc:
                last_invalid_error = AIInvalidResponseError(
                    self.provider_name, f"Schema validation failed: {exc.errors()}"
                )
                if attempt == 0:
                    logger.warning("Groq failed schema validation on attempt 1; retrying once")
                    messages = [
                        {"role": "system", "content": GROQ_SYSTEM_INSTRUCTION},
                        {
                            "role": "user",
                            "content": f"{user_prompt}\n\nIMPORTANT: Ensure the JSON strictly matches TaskExecutionPlan (sequential step_number starting at 1, valid action_type, non-empty verification_criteria).",
                        },
                    ]
                    continue
                raise last_invalid_error from exc

        assert last_invalid_error is not None
        raise last_invalid_error
