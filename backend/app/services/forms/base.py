from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional, Tuple
from playwright.async_api import Page

from app.services.forms.models import (
    FormActionResult,
    FormFieldVerification,
    FormInspectionResult,
    FormQuestion,
    FormSubmitResult,
)


class BaseFormPlatformAdapter(ABC):
    """Abstract adapter for form platforms (Google Forms, Microsoft Forms, etc.)."""

    platform_name: str = "generic"

    @abstractmethod
    def supports_url(self, url: str) -> bool:
        """Return True if this adapter handles the given form URL."""

    @abstractmethod
    async def wait_until_ready(self, page: Page, timeout_ms: int = 15000) -> None:
        """Wait for delayed form rendering / dynamic DOM hydration."""

    @abstractmethod
    async def inspect_form(self, page: Page) -> FormInspectionResult:
        """Inspect rendered DOM and accessibility tree to extract form metadata."""

    @abstractmethod
    async def fill_question(
        self,
        page: Page,
        question: FormQuestion,
        value: Any,
        timeout_ms: int = 10000,
    ) -> FormActionResult:
        """Map a discovered question to its interactive control and fill/select value."""

    @abstractmethod
    async def verify_question(
        self,
        page: Page,
        question: FormQuestion,
        expected_value: Any,
    ) -> FormFieldVerification:
        """Verify actual DOM control state matches expected value."""

    @abstractmethod
    async def has_submit_control(self, page: Page) -> Tuple[bool, Optional[str]]:
        """Detect whether a submit button is present without clicking it."""

    @abstractmethod
    async def submit_form(self, page: Page, timeout_ms: int = 12000) -> FormSubmitResult:
        """Click Submit using accessible controls and wait for real confirmation."""
