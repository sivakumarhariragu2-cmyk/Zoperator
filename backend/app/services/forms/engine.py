from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional
from playwright.async_api import Page

from app.services.forms.base import BaseFormPlatformAdapter
from app.services.forms.generic_web import GenericWebFormsAdapter
from app.services.forms.google_forms import GoogleFormsAdapter
from app.services.forms.models import (
    FormActionResult,
    FormExecutionReport,
    FormFieldVerification,
    FormInspectionResult,
    FormQuestion,
    FormSubmitResult,
)

logger = logging.getLogger("zoperator.forms.engine")


def _norm_tokens(text: str) -> List[str]:
    return re.findall(r"[a-z0-9]+", (text or "").lower())


class UniversalFormEngine:
    """Platform-agnostic Form Intelligence Engine with pluggable platform adapters."""

    def __init__(self, adapters: Optional[List[BaseFormPlatformAdapter]] = None) -> None:
        self._adapters: List[BaseFormPlatformAdapter] = list(
            adapters if adapters is not None else [GoogleFormsAdapter(), GenericWebFormsAdapter()]
        )

    def register_adapter(self, adapter: BaseFormPlatformAdapter) -> None:
        self._adapters.append(adapter)

    def select_adapter(self, url: str) -> BaseFormPlatformAdapter:
        for adapter in self._adapters:
            if adapter.supports_url(url):
                return adapter
        return self._adapters[0]

    @staticmethod
    def extract_field_values_from_prompt(prompt: str) -> Dict[str, Any]:
        """Parse explicit user-supplied `Key: Value` pairs from natural-language prompts."""
        values: Dict[str, Any] = {}
        for raw_line in (prompt or "").splitlines():
            line = raw_line.strip()
            # Match bullet/numbered key: value lines like "- What is your name?: Hari"
            m = re.match(r"^(?:[-*•]|\d+\.)\s*([A-Za-z0-9 _/()'?,.-]{2,80}?)\s*:\s*(.+)$", line)
            if not m:
                continue
            key = m.group(1).strip()
            val = m.group(2).strip()
            if not key or not val:
                continue
            if re.match(r"^https?://", val, re.IGNORECASE):
                continue
            # Preserve comma-separated lists as list or string; fill_question handles both
            values[key] = val
        return values

    @staticmethod
    def match_value_for_question(question: FormQuestion, field_map: Dict[str, Any]) -> Any:
        """Match a question label to the closest user-provided field key."""
        if not field_map:
            return None
        q_norm = " ".join(_norm_tokens(question.label))
        if not q_norm:
            return None

        # 1. Exact normalized match
        for k, v in field_map.items():
            if " ".join(_norm_tokens(k)) == q_norm:
                return v

        # 2. Substring match
        for k, v in field_map.items():
            k_norm = " ".join(_norm_tokens(k))
            if k_norm and (k_norm in q_norm or q_norm in k_norm):
                return v

        # 3. Token overlap score (excluding generic question stopwords)
        stopwords = {"what", "is", "your", "are", "you", "the", "a", "an", "do", "have", "any", "or", "will", "be", "of", "how", "many", "can"}
        q_tokens = set(_norm_tokens(question.label)) - stopwords
        best_score = 0.0
        best_val: Any = None
        for k, v in field_map.items():
            k_tokens = set(_norm_tokens(k)) - stopwords
            if not k_tokens:
                continue
            overlap = len(q_tokens & k_tokens)
            score = overlap / max(len(k_tokens), len(q_tokens), 1)
            if overlap >= 1 and score >= 0.5 and score > best_score:
                best_score = score
                best_val = v
        return best_val

    async def run_form_workflow(
        self,
        page: Page,
        url: str,
        prompt: str,
        field_values: Optional[Dict[str, Any]] = None,
        confidence_threshold: float = 0.5,
        timeout_ms: int = 12000,
    ) -> FormExecutionReport:
        """Inspect form, fill matched fields dynamically, verify controls, and pause before submit."""
        adapter = self.select_adapter(url)
        await adapter.wait_until_ready(page, timeout_ms=timeout_ms)
        inspection: FormInspectionResult = await adapter.inspect_form(page)

        if any("requires signing in" in w.lower() for w in inspection.warnings):
            return FormExecutionReport(
                platform=adapter.platform_name,
                url=page.url or url,
                form_title=inspection.title,
                inspection=inspection,
                paused_for_human=True,
                pause_reason=(
                    "This Google Form requires signing in to a Google account. "
                    "All form inputs and Submit are disabled until a user signs in."
                ),
                awaiting_submit_approval=False,
                submit_button_found=inspection.has_submit_button,
                all_verifications_passed=False,
            )

        if len(inspection.questions) == 0 or inspection.confidence < confidence_threshold:
            return FormExecutionReport(
                platform=adapter.platform_name,
                url=page.url or url,
                form_title=inspection.title,
                inspection=inspection,
                paused_for_human=True,
                pause_reason=(
                    "Form structure could not be confidently identified "
                    f"(questions={len(inspection.questions)}, confidence={inspection.confidence}). "
                    "Pausing for human intervention."
                ),
                awaiting_submit_approval=False,
                submit_button_found=inspection.has_submit_button,
                all_verifications_passed=False,
            )

        supplied = dict(field_values or self.extract_field_values_from_prompt(prompt))
        actions: List[FormActionResult] = []
        verifications: List[FormFieldVerification] = []
        unsupported_controls: List[str] = []
        unanswered_required: List[str] = []

        for question in inspection.questions:
            if not question.supported or question.question_type in ("file_upload", "unknown"):
                reason = question.unsupported_reason or f"Unsupported control ({question.question_type})"
                unsupported_controls.append(f"{question.label}: {reason}")
                if question.required:
                    unanswered_required.append(f"{question.label} ({question.question_type})")
                actions.append(
                    FormActionResult(
                        question_id=question.question_id,
                        label=question.label,
                        question_type=question.question_type,
                        status="unsupported",
                        note=reason,
                    )
                )
                verifications.append(
                    FormFieldVerification(
                        question_id=question.question_id,
                        label=question.label,
                        question_type=question.question_type,
                        passed=False,
                        status="unsupported",
                        note=reason,
                    )
                )
                continue

            val = self.match_value_for_question(question, supplied)
            action_res = await adapter.fill_question(page, question, val, timeout_ms=timeout_ms)
            actions.append(action_res)

            if action_res.status == "filled":
                ver_res = await adapter.verify_question(page, question, action_res.actual_value or val)
                verifications.append(ver_res)
                if question.required and not ver_res.passed:
                    unanswered_required.append(f"{question.label} ({question.question_type})")
            elif action_res.status == "failed":
                if question.required:
                    unanswered_required.append(f"{question.label} ({question.question_type})")
                verifications.append(
                    FormFieldVerification(
                        question_id=question.question_id,
                        label=question.label,
                        question_type=question.question_type,
                        expected_value=val,
                        actual_value=None,
                        passed=False,
                        status="failed",
                        note=action_res.note,
                    )
                )
            else:
                if question.required:
                    req_note = f"Required question '{question.label}' is missing an answer."
                    opts_hint = (
                        f" [options: {', '.join(o.label for o in question.options)}]"
                        if question.options
                        else ""
                    )
                    unanswered_required.append(f"{question.label} ({question.question_type}){opts_hint}")
                    verifications.append(
                        FormFieldVerification(
                            question_id=question.question_id,
                            label=question.label,
                            question_type=question.question_type,
                            expected_value=val,
                            actual_value=None,
                            passed=False,
                            status="failed",
                            note=req_note,
                        )
                    )
                else:
                    verifications.append(
                        FormFieldVerification(
                            question_id=question.question_id,
                            label=question.label,
                            question_type=question.question_type,
                            expected_value=val,
                            actual_value=None,
                            passed=False,
                            status="skipped",
                            note=action_res.note or "Missing answer (optional).",
                        )
                    )

        submit_found, _ = await adapter.has_submit_control(page)
        failed_ver = any(v.status == "failed" or (not v.passed and v.status != "skipped") for v in verifications)
        verified_count = sum(1 for v in verifications if v.status == "verified" and v.passed)

        if unanswered_required:
            return FormExecutionReport(
                platform=adapter.platform_name,
                url=page.url or url,
                form_title=inspection.title,
                inspection=inspection,
                actions=actions,
                verifications=verifications,
                unsupported_controls=unsupported_controls,
                paused_for_human=True,
                pause_reason=(
                    "Missing answers for required question(s): "
                    + "; ".join(unanswered_required)
                    + ". Please provide these answers in Task Centre before requesting approval."
                ),
                awaiting_submit_approval=False,
                submit_button_found=submit_found,
                all_verifications_passed=False,
            )

        all_passed = not failed_ver and (verified_count > 0 or len(supplied) == 0)
        return FormExecutionReport(
            platform=adapter.platform_name,
            url=page.url or url,
            form_title=inspection.title,
            inspection=inspection,
            actions=actions,
            verifications=verifications,
            unsupported_controls=unsupported_controls,
            paused_for_human=False,
            awaiting_submit_approval=(submit_found and all_passed),
            submit_button_found=submit_found,
            all_verifications_passed=all_passed,
        )

    async def submit_form(
        self,
        page: Page,
        url: str,
        timeout_ms: int = 12000,
    ) -> FormSubmitResult:
        """Execute post-approval submission via the matching platform adapter."""
        adapter = self.select_adapter(url)
        return await adapter.submit_form(page, timeout_ms=timeout_ms)
