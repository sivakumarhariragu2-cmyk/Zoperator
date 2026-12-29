from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Dict, List

import pytest
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from app.schemas.plan import PlannedStep
from app.services.browser_engine import (
    BrowserActionError,
    BrowserSessionHandle,
    PlaywrightBrowserEngine,
    _is_amazon_domain,
    _query_tokens_match_amazon_results,
)
from app.services.dom_intelligence import resolve_adaptive_locator


class _FakeLocator:
    def __init__(
        self,
        *,
        visible: bool = False,
        enabled: bool = True,
        text: str = "",
        on_click=None,
        on_press=None,
        on_fill=None,
    ) -> None:
        self._visible = visible
        self._enabled = enabled
        self._text = text
        self._on_click = on_click
        self._on_press = on_press
        self._on_fill = on_fill
        self.filled_values: List[str] = []

    @property
    def first(self) -> "_FakeLocator":
        return self

    async def count(self) -> int:
        return 1 if self._visible else 0

    def nth(self, _idx: int) -> "_FakeLocator":
        return self

    async def is_visible(self) -> bool:
        return self._visible

    async def is_enabled(self) -> bool:
        return self._enabled

    async def wait_for(self, state: str = "visible", timeout: int = 5000) -> None:
        if state == "visible" and not self._visible:
            raise PlaywrightTimeoutError(f"Timeout {timeout}ms exceeded waiting for locator")

    async def fill(self, value: str, timeout: int = 5000) -> None:
        self.filled_values.append(value)
        if self._on_fill:
            self._on_fill(value)

    async def click(self, timeout: int = 5000, no_wait_after: bool = False) -> None:
        if self._on_click:
            self._on_click()

    async def press(self, key: str, no_wait_after: bool = False) -> None:
        if self._on_press:
            self._on_press(key)

    async def inner_text(self) -> str:
        return self._text


class _FakeAmazonPage:
    def __init__(
        self,
        *,
        url: str = "https://www.amazon.in/",
        title: str = "Online Shopping site in India: Amazon.in",
        locators: Dict[str, _FakeLocator] | None = None,
        roles: Dict[str, _FakeLocator] | None = None,
        placeholders: Dict[str, _FakeLocator] | None = None,
        labels: Dict[str, _FakeLocator] | None = None,
        body_text: str = "Welcome to Amazon.in",
        submit_url: str = "https://www.amazon.in/s?k=Samsung+Galaxy+S24",
        result_text: str = "Samsung Galaxy S24 5G (Onyx Black, 256 GB)",
        show_results_after_submit: bool = True,
    ) -> None:
        self.url = url
        self._title = title
        self._locators = locators or {}
        self._roles = roles or {}
        self._placeholders = placeholders or {}
        self._labels = labels or {}
        self._body_text = body_text
        self._submit_url = submit_url
        self._result_text = result_text
        self._show_results_after_submit = show_results_after_submit
        self.submitted = False
        self.context = SimpleNamespace(pages=[self])

    def is_closed(self) -> bool:
        return False

    async def title(self) -> str:
        return self._title

    async def wait_for_load_state(self, state: str = "domcontentloaded", timeout: int = 5000) -> None:
        return None

    async def wait_for_url(self, pattern: str, timeout: int = 5000) -> None:
        return None

    async def evaluate(self, script: str, *_args):
        if "hasPassword" in script:
            return {
                "hasPassword": False,
                "hasOtp": False,
                "explicitPrompt": False,
                "targetAccessible": True,
                "mainTextLen": 500,
                "hasSearchOrProducts": True,
                "title": self._title,
            }
        return None

    def _mark_submitted(self) -> None:
        self.submitted = True
        self.url = self._submit_url
        if self._show_results_after_submit:
            self._locators["div[data-component-type='s-search-result']"] = _FakeLocator(
                visible=True,
                text=self._result_text,
            )

    def locator(self, selector: str) -> _FakeLocator:
        if selector in self._locators:
            return self._locators[selector]
        return _FakeLocator(visible=False)

    def get_by_role(self, role: str, name: str | None = None) -> _FakeLocator:
        key = f"{role}:{name}" if name else role
        return self._roles.get(key) or self._roles.get(role) or _FakeLocator(visible=False)

    def get_by_placeholder(self, text: str, exact: bool = False) -> _FakeLocator:
        return self._placeholders.get(text, _FakeLocator(visible=False))

    def get_by_label(self, text: str, exact: bool = False) -> _FakeLocator:
        return self._labels.get(text, _FakeLocator(visible=False))

    def get_by_text(self, text: str, exact: bool = False) -> _FakeLocator:
        return _FakeLocator(visible=False)


def test_amazon_domain_and_query_matching_helpers() -> None:
    assert _is_amazon_domain("https://www.amazon.in/") is True
    assert _is_amazon_domain("https://amazon.co.uk/dp/B000") is True
    assert _is_amazon_domain("https://www.amazon.com/") is True
    assert _is_amazon_domain("https://www.flipkart.com/") is False

    assert _query_tokens_match_amazon_results(
        "Samsung Galaxy S24",
        "https://www.amazon.in/s?k=Samsung+Galaxy+S24",
        "Samsung Galaxy S24 5G",
    )
    assert not _query_tokens_match_amazon_results(
        "Samsung Galaxy S24",
        "https://www.amazon.in/s?k=unrelated",
        "Kitchen Blender",
    )


def test_resolve_adaptive_locator_falls_back_when_twotabsearchtextbox_missing() -> None:
    fallback_box = _FakeLocator(visible=True, enabled=True)
    page = _FakeAmazonPage(
        url="https://www.amazon.in/",
        locators={"input#twotabsearchtextbox": _FakeLocator(visible=False)},
        placeholders={"Search Amazon": fallback_box},
    )
    trace: List[str] = []
    loc = asyncio.run(
        resolve_adaptive_locator(
            page,  # type: ignore[arg-type]
            "#twotabsearchtextbox",
            action_type="type",
            wait_timeout_ms=50,
            recovery_trace=trace,
        )
    )
    assert loc is fallback_box
    assert any("Amazon search-box fallback" in item for item in trace)


def test_amazon_search_type_step_fills_submits_and_verifies_results() -> None:
    search_box = _FakeLocator(visible=True, enabled=True)
    page: _FakeAmazonPage

    def _on_submit() -> None:
        page._mark_submitted()

    submit_btn = _FakeLocator(visible=True, enabled=True, on_click=_on_submit)
    page = _FakeAmazonPage(
        url="https://www.amazon.in/",
        locators={
            "#twotabsearchtextbox": _FakeLocator(visible=False),
            "input[name='field-keywords']": search_box,
            "input#nav-search-submit-button": submit_btn,
        },
        submit_url="https://www.amazon.in/s?k=Samsung+Galaxy+S24",
        result_text="Samsung Galaxy S24 5G (Onyx Black, 256 GB)",
        show_results_after_submit=True,
    )

    engine = PlaywrightBrowserEngine(action_timeout_ms=200, navigation_timeout_ms=500)
    engine._sessions["sess-amz"] = BrowserSessionHandle(
        id="sess-amz",
        label="Task",
        engine="chromium",
        status="active",
        headless=True,
        viewport="1440x900",
        page=page,  # type: ignore[arg-type]
        context=page.context,  # type: ignore[arg-type]
        current_url=page.url,
        page_title=page._title,
    )

    step = PlannedStep(
        step_number=2,
        action_type="type",
        target_description="#twotabsearchtextbox",
        input_value="Samsung Galaxy S24",
        expected_outcome="Search for Samsung Galaxy S24 on Amazon",
        verification_criteria="Search results are visible",
    )

    result = asyncio.run(engine._execute_step_impl("sess-amz", step))
    assert result.status == "completed"
    assert search_box.filled_values == ["Samsung Galaxy S24"]
    assert page.submitted is True
    assert "/s?k=Samsung+Galaxy+S24" in result.current_url


def test_amazon_search_fails_when_results_not_visible() -> None:
    search_box = _FakeLocator(visible=True, enabled=True)
    page: _FakeAmazonPage

    def _on_enter(_key: str) -> None:
        page._mark_submitted()

    search_box._on_press = _on_enter
    page = _FakeAmazonPage(
        url="https://www.amazon.co.uk/",
        roles={"searchbox": search_box},
        submit_url="https://www.amazon.co.uk/s?k=wireless+mouse",
        show_results_after_submit=False,
    )

    engine = PlaywrightBrowserEngine(action_timeout_ms=100, navigation_timeout_ms=200)
    engine._sessions["sess-amz-2"] = BrowserSessionHandle(
        id="sess-amz-2",
        label="Task",
        engine="chromium",
        status="active",
        headless=True,
        viewport="1440x900",
        page=page,  # type: ignore[arg-type]
        context=page.context,  # type: ignore[arg-type]
        current_url=page.url,
        page_title=page._title,
    )

    step = PlannedStep(
        step_number=2,
        action_type="type",
        target_description="#twotabsearchtextbox",
        input_value="wireless mouse",
        expected_outcome="Search for wireless mouse",
        verification_criteria="Results visible",
    )

    with pytest.raises(BrowserActionError) as exc_info:
        asyncio.run(engine._execute_step_impl("sess-amz-2", step))
    assert "did not become visible" in str(exc_info.value)
