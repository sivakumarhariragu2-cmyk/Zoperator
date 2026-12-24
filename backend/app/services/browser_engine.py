from abc import ABC, abstractmethod
import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging
import os
import re
import socket
import sys
import threading
import time
from typing import Any, Coroutine, Dict, List, Optional, Set, TypeVar
import uuid

from fastapi import status
from playwright.async_api import (
    Browser,
    BrowserContext,
    Error as PlaywrightError,
    Locator,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)

from app.core.config import Settings, get_settings
from app.core.exceptions import AppError
from app.schemas.extraction import StructuredExtractionResult
from app.schemas.plan import PlannedStep, TaskExecutionPlan
from app.services.dom_intelligence import (
    detect_captcha_or_antibot,
    extract_structured_universal,
    extract_universal,
    inspect_dom_summary,
    resolve_adaptive_locator,
)
from app.services.stagehand_layer import StagehandAssistant

logger = logging.getLogger("zoperator.browser")
_T = TypeVar("_T")

SENSITIVE_ACTION_PATTERNS = (
    r"\bpay(?:ment|ing)?\b",
    r"\bcheckout\b",
    r"\bpurchase\b",
    r"\bsubmit\s+order\b",
    r"\bplace\s+order\b",
    r"\btransfer\b",
    r"\bwire\b",
    r"\bdelete\b",
    r"\bremove\s+account\b",
    r"\bclose\s+account\b",
    r"\bpassword\b",
    r"\bcredential\b",
    r"\botp\b",
    r"\b2fa\b",
    r"\bcredit\s*card\b",
)
_SENSITIVE_RE = re.compile("|".join(SENSITIVE_ACTION_PATTERNS), re.IGNORECASE)


def requires_human_approval(step: PlannedStep) -> Optional[str]:
    """
    Return a human-readable reason if a planned step touches sensitive operations
    (payments, account deletion, credentials, etc.). Never bypassed automatically.
    """
    if step.action_type in ("navigate", "scroll", "extract", "verify"):
        # Read-only / navigation steps are non-destructive unless explicitly deleting/paying via URL
        if step.action_type == "navigate":
            return None
    haystack = " ".join(
        filter(
            None,
            [
                step.target_description,
                step.expected_outcome,
                step.verification_criteria,
                step.input_value,
            ],
        )
    )
    match = _SENSITIVE_RE.search(haystack)
    if match:
        return f"Sensitive action detected ('{match.group(0)}') in step {step.step_number}."
    if step.action_type in ("click", "type") and re.search(r"\bsubmit\b", haystack, re.IGNORECASE):
        if "search" not in haystack.lower():
            return f"Form submission ('submit') in step {step.step_number} requires human approval."
    return None


class BrowserEngineError(AppError):
    """Base error for Playwright browser execution failures."""

    def __init__(
        self,
        message: str,
        status_code: int = status.HTTP_502_BAD_GATEWAY,
    ) -> None:
        super().__init__(message=message, status_code=status_code)


class BrowserSessionNotFoundError(BrowserEngineError):
    """Raised when a requested browser session ID does not exist or is closed."""

    def __init__(self, session_id: str) -> None:
        super().__init__(
            message=f"Browser session '{session_id}' not found",
            status_code=status.HTTP_404_NOT_FOUND,
        )


class BrowserTimeoutError(BrowserEngineError):
    """Raised when navigation or an element action exceeds its timeout."""

    def __init__(self, message: str) -> None:
        super().__init__(
            message=message,
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
        )


class BrowserActionError(BrowserEngineError):
    """Raised when a browser action fails (missing element, HTTP >= 400, etc.)."""

    def __init__(self, message: str) -> None:
        super().__init__(
            message=message,
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        )


class BrowserCrashError(BrowserEngineError):
    """Raised when the browser context or page crashes or closes unexpectedly."""

    def __init__(self, message: str) -> None:
        super().__init__(
            message=message,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )


@dataclass
class BrowserSessionHandle:
    """In-memory handle for a live Playwright browser session."""

    id: str
    label: str
    engine: str
    status: str
    headless: bool
    viewport: str
    context: BrowserContext
    page: Page
    current_url: str = ""
    page_title: str = ""
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    last_heartbeat: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "engine": self.engine,
            "status": self.status,
            "current_url": self.current_url,
            "page_title": self.page_title,
            "viewport": self.viewport,
            "last_heartbeat": self.last_heartbeat,
        }


@dataclass
class StepExecutionResult:
    """Structured outcome of executing a single PlannedStep in Playwright."""

    step_number: int
    action_type: str
    target_description: str
    status: str  # completed | failed | awaiting_approval
    duration_ms: int
    current_url: str = ""
    page_title: str = ""
    extracted_data: Optional[List[Any]] = None
    structured_extraction: Optional[StructuredExtractionResult] = None
    error_message: Optional[str] = None
    approval_reason: Optional[str] = None
    recovery_notes: List[str] = field(default_factory=list)


@dataclass
class PlanExecutionResult:
    """Structured outcome of executing a TaskExecutionPlan sequentially."""

    session_id: str
    status: str  # completed | failed | awaiting_approval
    step_results: List[StepExecutionResult]
    duration_ms: int
    awaiting_approval: bool = False
    pending_approval_step: Optional[int] = None
    approval_reason: Optional[str] = None
    error_message: Optional[str] = None


class BrowserEngineAdapter(ABC):
    """Abstract interface for Playwright browser lifecycle management."""

    @abstractmethod
    async def create_session(
        self, headless: Optional[bool] = None, label: str = "Managed Chromium Session"
    ) -> BrowserSessionHandle:
        """Provision an isolated browser context and return its handle."""
        raise NotImplementedError

    @abstractmethod
    async def close_session(self, session_id: str) -> BrowserSessionHandle:
        """Close an active browser context."""
        raise NotImplementedError


class PlaywrightBrowserEngine(BrowserEngineAdapter):
    """Real Playwright Chromium execution engine with lifecycle and safety gates."""

    def __init__(
        self,
        headless: Optional[bool] = None,
        navigation_timeout_ms: Optional[int] = None,
        action_timeout_ms: Optional[int] = None,
        viewport_width: Optional[int] = None,
        viewport_height: Optional[int] = None,
        stagehand_assistant: Optional[StagehandAssistant] = None,
    ) -> None:
        settings: Settings = get_settings()
        self.headless = settings.playwright_headless if headless is None else headless
        self.navigation_timeout_ms = (
            navigation_timeout_ms
            if navigation_timeout_ms is not None
            else settings.browser_navigation_timeout_ms
        )
        self.action_timeout_ms = (
            action_timeout_ms
            if action_timeout_ms is not None
            else settings.browser_action_timeout_ms
        )
        self.viewport_width = (
            viewport_width if viewport_width is not None else settings.browser_viewport_width
        )
        self.viewport_height = (
            viewport_height if viewport_height is not None else settings.browser_viewport_height
        )

        self._playwright: Optional[Playwright] = None
        self._browser: Optional[Browser] = None
        self._sessions: Dict[str, BrowserSessionHandle] = {}
        self._dedicated_loop: Optional[asyncio.AbstractEventLoop] = None
        self._loop_thread: Optional[threading.Thread] = None
        self._cdp_url: Optional[str] = None
        self.stagehand_assistant = stagehand_assistant or StagehandAssistant()

    def _ensure_playwright_loop(self) -> Optional[asyncio.AbstractEventLoop]:
        """
        On Windows with SelectorEventLoop (e.g. `uvicorn --reload`), subprocesses
        raise NotImplementedError. Run Playwright on a dedicated ProactorEventLoop thread.
        """
        if self._dedicated_loop is not None and self._dedicated_loop.is_running():
            return self._dedicated_loop
        if sys.platform == "win32":
            running = asyncio.get_running_loop()
            if isinstance(running, asyncio.SelectorEventLoop):
                ready_evt = threading.Event()
                loop_holder: Dict[str, asyncio.AbstractEventLoop] = {}

                def _thread_main() -> None:
                    loop = asyncio.ProactorEventLoop()
                    asyncio.set_event_loop(loop)
                    loop_holder["loop"] = loop
                    ready_evt.set()
                    loop.run_forever()
                    loop.close()

                t = threading.Thread(
                    target=_thread_main,
                    name="zoperator-playwright-loop",
                    daemon=True,
                )
                t.start()
                ready_evt.wait(timeout=5.0)
                self._dedicated_loop = loop_holder["loop"]
                self._loop_thread = t
                return self._dedicated_loop
        return None

    async def _run_pw(self, coro: Coroutine[Any, Any, _T]) -> _T:
        loop = self._ensure_playwright_loop()
        if loop is not None:
            return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coro, loop))
        return await coro

    async def start(self) -> None:
        """Start Playwright and launch Chromium (bundled, or system Chrome/Edge fallback)."""
        await self._run_pw(self._start_impl())

    async def _start_impl(self) -> None:
        if self._browser is not None and self._browser.is_connected():
            return
        try:
            if self._playwright is None:
                self._playwright = await async_playwright().start()

            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.bind(("127.0.0.1", 0))
                cdp_port = sock.getsockname()[1]
            launch_args = [f"--remote-debugging-port={cdp_port}"]

            bundled_path = self._playwright.chromium.executable_path
            if bundled_path and os.path.exists(bundled_path):
                self._browser = await self._playwright.chromium.launch(
                    headless=self.headless, args=launch_args
                )
            else:
                try:
                    self._browser = await self._playwright.chromium.launch(
                        channel="chrome", headless=self.headless, args=launch_args
                    )
                except PlaywrightError:
                    self._browser = await self._playwright.chromium.launch(
                        channel="msedge", headless=self.headless, args=launch_args
                    )
            self._cdp_url = f"http://127.0.0.1:{cdp_port}"
            logger.info("Playwright Chromium started (headless=%s, cdp_port=%s)", self.headless, cdp_port)
        except PlaywrightError as exc:
            raise BrowserCrashError(f"Failed to launch Chromium: {exc}") from exc

    async def close_all(self) -> None:
        """Close all active sessions, browser, and Playwright runtime."""
        await self._run_pw(self._close_all_impl())
        if self._dedicated_loop is not None:
            self._dedicated_loop.call_soon_threadsafe(self._dedicated_loop.stop)
            if self._loop_thread is not None:
                self._loop_thread.join(timeout=3.0)
            self._dedicated_loop = None
            self._loop_thread = None

    async def _close_all_impl(self) -> None:
        for session_id in list(self._sessions.keys()):
            try:
                await self._close_session_impl(session_id)
            except Exception as exc:
                logger.warning("Error closing session %s during shutdown: %s", session_id, exc)

        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception:
                pass
            self._browser = None

        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception:
                pass
            self._playwright = None

    async def create_session(
        self,
        headless: Optional[bool] = None,
        label: str = "Managed Chromium Session",
    ) -> BrowserSessionHandle:
        """Provision a new isolated BrowserContext + Page."""
        return await self._run_pw(self._create_session_impl(headless=headless, label=label))

    async def _create_session_impl(
        self,
        headless: Optional[bool] = None,
        label: str = "Managed Chromium Session",
    ) -> BrowserSessionHandle:
        if headless is not None and headless != self.headless and self._browser is None:
            self.headless = headless
        await self._start_impl()
        assert self._browser is not None

        try:
            context = await self._browser.new_context(
                viewport={"width": self.viewport_width, "height": self.viewport_height}
            )
            page = await context.new_page()
            page.set_default_navigation_timeout(self.navigation_timeout_ms)
            page.set_default_timeout(self.action_timeout_ms)
        except PlaywrightError as exc:
            raise BrowserCrashError(f"Failed to create browser context: {exc}") from exc

        session_id = f"sess-{uuid.uuid4().hex[:12]}"
        handle = BrowserSessionHandle(
            id=session_id,
            label=label,
            engine="Chromium",
            status="active",
            headless=self.headless,
            viewport=f"{self.viewport_width}x{self.viewport_height}",
            context=context,
            page=page,
            current_url=page.url if page.url != "about:blank" else "",
            page_title="",
        )
        self._sessions[session_id] = handle
        logger.info("Created browser session %s", session_id)
        return handle

    def has_session(self, session_id: str) -> bool:
        return session_id in self._sessions

    def get_session(self, session_id: str) -> BrowserSessionHandle:
        handle = self._sessions.get(session_id)
        if handle is None:
            raise BrowserSessionNotFoundError(session_id)
        return handle

    def list_sessions(self) -> List[BrowserSessionHandle]:
        return list(self._sessions.values())

    async def inspect_session(self, session_id: str) -> BrowserSessionHandle:
        return await self._run_pw(self._inspect_session_impl(session_id))

    async def _inspect_session_impl(self, session_id: str) -> BrowserSessionHandle:
        handle = self.get_session(session_id)
        await self._refresh_handle_metadata(handle)
        return handle

    async def navigate_session(self, session_id: str, url: str) -> BrowserSessionHandle:
        return await self._run_pw(self._navigate_session_impl(session_id, url))

    async def _navigate_session_impl(self, session_id: str, url: str) -> BrowserSessionHandle:
        handle = self.get_session(session_id)
        if handle.page.is_closed():
            handle.status = "terminated"
            raise BrowserCrashError(f"Browser page for session '{session_id}' closed unexpectedly.")
        cleaned = url.strip()
        if not re.match(r"^(?:https?|file)://", cleaned, re.IGNORECASE):
            cleaned = f"https://{cleaned}"
        try:
            await handle.page.goto(
                cleaned,
                wait_until="domcontentloaded",
                timeout=self.navigation_timeout_ms,
            )
            await self._refresh_handle_metadata(handle)
            return handle
        except PlaywrightTimeoutError as exc:
            raise BrowserActionError(
                f"Navigation timed out for '{cleaned}'.",
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            ) from exc
        except PlaywrightError as exc:
            raise BrowserActionError(f"Navigation failed for '{cleaned}': {exc}") from exc

    async def refresh_session(self, session_id: str) -> BrowserSessionHandle:
        return await self._run_pw(self._refresh_session_impl(session_id))

    async def _refresh_session_impl(self, session_id: str) -> BrowserSessionHandle:
        handle = self.get_session(session_id)
        if handle.page.is_closed():
            handle.status = "terminated"
            raise BrowserCrashError(f"Browser page for session '{session_id}' closed unexpectedly.")
        try:
            if handle.page.url and handle.page.url != "about:blank":
                await handle.page.reload(
                    wait_until="domcontentloaded",
                    timeout=self.navigation_timeout_ms,
                )
            await self._refresh_handle_metadata(handle)
            return handle
        except PlaywrightTimeoutError as exc:
            raise BrowserActionError(
                f"Page refresh timed out for session '{session_id}'.",
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            ) from exc
        except PlaywrightError as exc:
            raise BrowserActionError(f"Page refresh failed for session '{session_id}': {exc}") from exc

    async def close_session(self, session_id: str) -> BrowserSessionHandle:
        return await self._run_pw(self._close_session_impl(session_id))

    async def _close_session_impl(self, session_id: str) -> BrowserSessionHandle:
        handle = self.get_session(session_id)
        try:
            await handle.context.close()
        except PlaywrightError as exc:
            logger.warning("Context close warning for %s: %s", session_id, exc)
        handle.status = "terminated"
        handle.last_heartbeat = datetime.now(timezone.utc)
        self._sessions.pop(session_id, None)
        logger.info("Closed browser session %s", session_id)
        return handle

    async def _refresh_handle_metadata(self, handle: BrowserSessionHandle) -> None:
        if handle.page.is_closed():
            handle.status = "terminated"
            raise BrowserCrashError(f"Browser page for session '{handle.id}' closed unexpectedly.")
        try:
            handle.current_url = "" if handle.page.url == "about:blank" else handle.page.url
            handle.page_title = await handle.page.title()
            handle.last_heartbeat = datetime.now(timezone.utc)
        except PlaywrightError as exc:
            handle.status = "terminated"
            raise BrowserCrashError(f"Browser session '{handle.id}' crashed: {exc}") from exc

    async def inspect_page_dom(self, session_id: str) -> Dict[str, Any]:
        """Inspect the live DOM structure of a session's active page."""
        return await self._run_pw(self._inspect_page_dom_impl(session_id))

    async def _inspect_page_dom_impl(self, session_id: str) -> Dict[str, Any]:
        handle = self.get_session(session_id)
        if handle.page.is_closed():
            handle.status = "terminated"
            raise BrowserCrashError(f"Browser page for session '{session_id}' closed unexpectedly.")
        summary = await inspect_dom_summary(handle.page)
        try:
            summary["links"] = await handle.page.locator("a[href]").count()
        except PlaywrightError:
            summary["links"] = 0
        return summary

    async def _resolve_locator(
        self,
        page: Page,
        target: str,
        action_type: str = "click",
        recovery_trace: Optional[List[str]] = None,
    ) -> Locator:
        """
        Resolve a target selector or natural-language description using the
        Universal Adaptive Selector Engine with self-healing DOM re-inspection.
        """
        candidate = target.strip()
        if not candidate:
            raise BrowserActionError("Target description/selector must not be empty.")

        locator = await resolve_adaptive_locator(
            page,
            candidate,
            action_type=action_type,
            wait_timeout_ms=min(self.action_timeout_ms, 5000),
            recovery_trace=recovery_trace,
        )
        if locator is not None:
            return locator

        captcha_reason = await detect_captcha_or_antibot(page)
        if captcha_reason:
            raise BrowserActionError(
                f"{captcha_reason}; stopped safely without attempting bypass."
            )

        if (
            self.stagehand_assistant.is_available()
            and (page.url or "").lower().startswith(("http://", "https://"))
        ):
            sh_sel = await self.stagehand_assistant.discover_selector(
                page.url,
                candidate,
                action_type=action_type,
                headless=self.headless,
                cdp_url=self._cdp_url,
            )
            if sh_sel:
                try:
                    sh_loc = page.locator(sh_sel).first
                    if await sh_loc.count() > 0 and await sh_loc.is_visible():
                        logger.info("Stagehand healed %s '%s' -> '%s'", action_type, candidate, sh_sel)
                        if recovery_trace is not None:
                            recovery_trace.append(f"Stagehand DOM recovery '{candidate}' -> '{sh_sel}'")
                        return sh_loc
                except PlaywrightError:
                    pass

        # Capture safe DOM diagnostics (URL, title, counts — never cookies or secrets)
        diag_summary = ""
        try:
            summary = await inspect_dom_summary(page)
            diag_summary = (
                f" [url={summary.get('url', '')}, title={summary.get('title', '')!r}, "
                f"inputs={len(summary.get('inputs', []))}, "
                f"buttons={len(summary.get('buttons', []))}, "
                f"headings={len(summary.get('headings', []))}]"
            )
            logger.warning("Locator failed for '%s' (%s)%s", candidate, action_type, diag_summary)
        except PlaywrightError:
            pass

        raise BrowserActionError(f"Element not found for target: '{candidate}'{diag_summary}")

    async def _is_locator_unblocked(self, page: Page, locator: Locator) -> bool:
        """Verify that the target locator's center point is not covered by an unrelated overlay."""
        try:
            box = await locator.bounding_box()
            if not box:
                return False
            cx = box["x"] + box["width"] / 2.0
            cy = box["y"] + box["height"] / 2.0
            return await locator.evaluate(
                """(el, pt) => {
                    const hit = document.elementFromPoint(pt.x, pt.y);
                    if (!hit) return false;
                    return el === hit || el.contains(hit) || hit.contains(el);
                }""",
                {"x": cx, "y": cy},
            )
        except PlaywrightError:
            return False

    async def _dismiss_blocking_overlay(self, page: Page, locator: Locator) -> bool:
        """
        Inspect the element intercepting pointer events at `locator`'s center,
        dismiss the modal/popup via its close control (or Escape), and verify
        that `locator` is no longer blocked before returning True.
        """
        try:
            box = await locator.bounding_box()
            if not box:
                return False
            cx = box["x"] + box["width"] / 2.0
            cy = box["y"] + box["height"] / 2.0
            clicked_close = await page.evaluate(
                """(pt) => {
                    const hit = document.elementFromPoint(pt.x, pt.y);
                    if (!hit) return false;
                    const modal = hit.closest('[role="dialog"], [aria-modal="true"]') || hit;
                    const closeRe = /^(?:✕|×|✖|x|close|dismiss|skip|no thanks|not now|maybe later|cancel)$/i;
                    const candidates = Array.from(
                        modal.querySelectorAll('button, [role="button"], a, span, div')
                    );
                    for (const el of candidates) {
                        const st = window.getComputedStyle(el);
                        if (!st || st.display === 'none' || st.visibility === 'hidden') continue;
                        const r = el.getBoundingClientRect();
                        if (r.width === 0 || r.height === 0) continue;
                        const txt = (el.innerText || '').replace(/\\s+/g, ' ').trim();
                        const aria = (el.getAttribute('aria-label') || el.getAttribute('title') || '').trim();
                        if (closeRe.test(txt) || closeRe.test(aria)) {
                            el.click();
                            return true;
                        }
                    }
                    return false;
                }""",
                {"x": cx, "y": cy},
            )
            if not clicked_close:
                await page.keyboard.press("Escape")
            await page.wait_for_timeout(350)
            return await self._is_locator_unblocked(page, locator)
        except PlaywrightError:
            return False

    async def _perform_with_retry(
        self,
        page: Page,
        target: str,
        action_type: str,
        runner,
        max_attempts: int = 2,
        recovery_trace: Optional[List[str]] = None,
    ) -> None:
        """Resolve an adaptive locator and retry once with DOM re-inspection / overlay dismissal."""
        last_err: Optional[Exception] = None
        for attempt in range(max_attempts):
            locator = await self._resolve_locator(
                page, target, action_type=action_type, recovery_trace=recovery_trace
            )
            try:
                await runner(locator)
                return
            except (PlaywrightTimeoutError, PlaywrightError) as exc:
                last_err = exc
                msg = str(exc)
                if "intercepts pointer events" in msg and attempt < max_attempts - 1:
                    unblocked = await self._dismiss_blocking_overlay(page, locator)
                    if unblocked:
                        logger.info("Dismissed blocking overlay before retrying %s '%s'", action_type, target)
                        if recovery_trace is not None:
                            recovery_trace.append(f"Dismissed blocking overlay before retrying {action_type} '{target}'")
                        continue
                    raise BrowserActionError(
                        f"Element '{target}' is blocked by an overlay that could not be dismissed."
                    ) from exc
                if isinstance(exc, PlaywrightTimeoutError):
                    raise
                if attempt < max_attempts - 1:
                    await page.wait_for_timeout(200)
                    continue
                raise
        if last_err is not None:
            raise last_err

    async def execute_step(
        self,
        session_id: str,
        step: PlannedStep,
        approved: bool = False,
        instruction: str = "",
    ) -> StepExecutionResult:
        """Execute a single PlannedStep on the target session's real Chromium page."""
        return await self._run_pw(
            self._execute_step_impl(
                session_id=session_id,
                step=step,
                approved=approved,
                instruction=instruction,
            )
        )

    async def _execute_step_impl(
        self,
        session_id: str,
        step: PlannedStep,
        approved: bool = False,
        instruction: str = "",
    ) -> StepExecutionResult:
        handle = self.get_session(session_id)
        if handle.status != "active":
            raise BrowserActionError(
                f"Browser session '{session_id}' is not active (status={handle.status})."
            )
        if handle.page.is_closed():
            handle.status = "terminated"
            raise BrowserCrashError(f"Browser page for session '{session_id}' is closed.")

        approval_reason = requires_human_approval(step)
        if approval_reason and not approved:
            return StepExecutionResult(
                step_number=step.step_number,
                action_type=step.action_type,
                target_description=step.target_description,
                status="awaiting_approval",
                duration_ms=0,
                current_url=handle.current_url,
                page_title=handle.page_title,
                approval_reason=approval_reason,
            )

        started = time.perf_counter()
        page = handle.page
        extracted: Optional[List[Any]] = None
        structured_extraction: Optional[StructuredExtractionResult] = None
        recovery_notes: List[str] = []

        try:
            if step.action_type == "navigate":
                url = step.target_description.strip()
                response = await page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=max(self.navigation_timeout_ms, 30000),
                )
                if response is not None and response.status >= 400:
                    raise BrowserActionError(
                        f"Navigation to '{url}' returned HTTP {response.status}"
                    )
                # Ensure streamed/hydrated SPA pages have initial interactive DOM ready
                try:
                    if await page.locator("input, button, h1").count() == 0:
                        await page.wait_for_load_state(
                            "load", timeout=min(self.navigation_timeout_ms, 5000)
                        )
                except PlaywrightTimeoutError:
                    pass

            elif step.action_type == "click":
                if (
                    "bing.com" in (page.url or "").lower()
                    and step.target_description.strip() in ("#sb_form_go", "button[type='submit']", "input[type='submit']")
                ):
                    if "/search" not in (page.url or "").lower():
                        q_loc = page.locator("#sb_form_q, input[name='q'], textarea[name='q']").first
                        if await q_loc.count() > 0:
                            await q_loc.press("Enter")
                            try:
                                await page.wait_for_url("**/search**", timeout=self.navigation_timeout_ms)
                            except PlaywrightTimeoutError:
                                pass
                else:
                    async def _do_click(loc: Locator) -> None:
                        before_pages = len(page.context.pages)
                        await loc.click(timeout=self.action_timeout_ms, no_wait_after=True)
                        if len(page.context.pages) > before_pages:
                            new_tab = page.context.pages[-1]
                            handle.page = new_tab
                            try:
                                await new_tab.wait_for_load_state(
                                    "domcontentloaded", timeout=self.navigation_timeout_ms
                                )
                            except PlaywrightTimeoutError:
                                pass
                        else:
                            try:
                                await page.wait_for_load_state(
                                    "domcontentloaded", timeout=self.navigation_timeout_ms
                                )
                            except PlaywrightTimeoutError:
                                pass

                    try:
                        await self._perform_with_retry(
                            page,
                            step.target_description,
                            "click",
                            _do_click,
                            recovery_trace=recovery_notes,
                        )
                    except BrowserActionError:
                        # Universal fallback for search/submit buttons: submit via Enter on active searchbox
                        submitted = False
                        if any(k in f"{step.target_description} {step.expected_outcome}".lower() for k in ("search", "submit")):
                            q_loc = page.locator("input[type='search'], [role='searchbox'], [role='combobox'], input[name='q'], textarea[name='q']").first
                            if await q_loc.count() > 0 and await q_loc.is_visible():
                                await q_loc.focus()
                                await q_loc.press("Enter", no_wait_after=True)
                                try:
                                    await page.wait_for_load_state("domcontentloaded", timeout=self.navigation_timeout_ms)
                                except PlaywrightTimeoutError:
                                    pass
                                submitted = True
                        if not submitted:
                            raise

            elif step.action_type == "type":
                value = step.input_value if step.input_value is not None else ""

                async def _do_type(loc: Locator) -> None:
                    await loc.fill(value, timeout=self.action_timeout_ms)
                    if (
                        "bing.com" in (page.url or "").lower()
                        and "/search" not in (page.url or "").lower()
                        and (
                            step.target_description.strip() in ("#sb_form_q", "input[name='q']", "textarea[name='q']")
                            or "search" in step.target_description.lower()
                            or "search" in step.expected_outcome.lower()
                        )
                    ):
                        await loc.press("Enter", no_wait_after=True)
                        try:
                            await page.wait_for_url("**/search**", timeout=self.navigation_timeout_ms)
                        except PlaywrightTimeoutError:
                            pass

                await self._perform_with_retry(
                    page,
                    step.target_description,
                    "type",
                    _do_type,
                    recovery_trace=recovery_notes,
                )

            elif step.action_type == "select":
                value = step.input_value if step.input_value is not None else ""
                await self._perform_with_retry(
                    page,
                    step.target_description,
                    "select",
                    lambda loc: loc.select_option(value, timeout=self.action_timeout_ms),
                    recovery_trace=recovery_notes,
                )

            elif step.action_type == "scroll":
                target = step.target_description.strip()
                if target.lower() in ("page", "down", "window", "bottom", ""):
                    await page.evaluate("window.scrollBy(0, 600)")
                else:
                    try:
                        locator = await self._resolve_locator(
                            page, target, action_type="scroll"
                        )
                        await locator.scroll_into_view_if_needed(timeout=self.action_timeout_ms)
                    except BrowserActionError:
                        # Scroll down if target is descriptive rather than a specific element
                        await page.evaluate("window.scrollBy(0, 600)")

            elif step.action_type == "extract":
                if instruction:
                    structured_extraction = await extract_structured_universal(
                        page,
                        step.target_description,
                        instruction=instruction,
                        wait_timeout_ms=min(self.action_timeout_ms, 3000),
                    )
                    if (
                        not structured_extraction.records
                        and self.stagehand_assistant.is_available()
                        and (page.url or "").lower().startswith(("http://", "https://"))
                        and "/sorry/" not in (page.url or "").lower()
                    ):
                        sh_items = await self.stagehand_assistant.intelligent_extract(
                            page.url,
                            instruction,
                            headless=self.headless,
                            cdp_url=self._cdp_url,
                        )
                        if sh_items:
                            req_cnt = structured_extraction.requested_count
                            if req_cnt and req_cnt > 0:
                                sh_items = sh_items[:req_cnt]
                            structured_extraction = StructuredExtractionResult(
                                type="product" if any(i.get("price") for i in sh_items) else "generic",
                                records=sh_items,
                                total_extracted=len(sh_items),
                                requested_count=req_cnt,
                            )
                    if not structured_extraction.records:
                        raise BrowserActionError(
                            f"No content extracted for target: '{step.target_description}'"
                        )
                    extracted = structured_extraction.records
                else:
                    extracted = await extract_universal(page, step.target_description)
                    if not extracted:
                        raise BrowserActionError(
                            f"No content extracted for target: '{step.target_description}'"
                        )

            elif step.action_type in ("verify", "assert"):
                locator = await self._resolve_locator(
                    page,
                    step.target_description,
                    action_type="verify",
                    recovery_trace=recovery_notes,
                )
                await locator.wait_for(state="visible", timeout=self.action_timeout_ms)
                if "enabled" in f"{step.target_description} {step.expected_outcome} {step.verification_criteria}".lower():
                    if not await locator.is_enabled():
                        raise BrowserActionError(
                            f"Element '{step.target_description}' is visible but disabled."
                        )
                if step.input_value is not None and step.input_value.strip():
                    expected_val = step.input_value.strip()
                    tag = await locator.evaluate("el => el.tagName.toLowerCase()")
                    role = (await locator.get_attribute("role") or "").lower()
                    if tag in ("input", "textarea", "select"):
                        inp_type = (await locator.get_attribute("type") or "").lower()
                        if inp_type in ("radio", "checkbox"):
                            checked = await locator.is_checked()
                            if expected_val.lower() in ("true", "checked", "yes", "1") and not checked:
                                raise BrowserActionError(
                                    f"Form control '{step.target_description}' is not checked."
                                )
                        else:
                            actual_val = (await locator.input_value()).strip()
                            if actual_val != expected_val:
                                raise BrowserActionError(
                                    f"Form value mismatch for '{step.target_description}': expected '{expected_val}', got '{actual_val}'."
                                )
                    elif role in ("radio", "checkbox"):
                        aria_checked = (await locator.get_attribute("aria-checked") or "").lower()
                        if expected_val.lower() in ("true", "checked", "yes", "1") and aria_checked != "true":
                            raise BrowserActionError(
                                f"Form option '{step.target_description}' is not selected (aria-checked={aria_checked!r})."
                            )
                    elif role == "listbox":
                        actual_txt = re.sub(r"\s+", " ", await locator.inner_text()).strip()
                        if expected_val.lower() not in actual_txt.lower():
                            raise BrowserActionError(
                                f"Dropdown '{step.target_description}' expected '{expected_val}', got '{actual_txt}'."
                            )

            elif step.action_type == "wait":
                target = step.target_description.strip()
                dur_match = re.match(r"^(\d+(?:\.\d+)?)\s*(ms|s)?$", target, re.IGNORECASE)
                if dur_match:
                    val = float(dur_match.group(1))
                    unit = (dur_match.group(2) or "s").lower()
                    ms = int(val if unit == "ms" else val * 1000)
                    await page.wait_for_timeout(min(ms, self.navigation_timeout_ms))
                else:
                    locator = await self._resolve_locator(page, target)
                    await locator.wait_for(state="visible", timeout=self.action_timeout_ms)
                if step.input_value is not None and step.input_value.strip():
                    expected_val = step.input_value.strip()
                    tag = await locator.evaluate("el => el.tagName.toLowerCase()")
                    role = (await locator.get_attribute("role") or "").lower()
                    if tag in ("input", "textarea", "select"):
                        inp_type = (await locator.get_attribute("type") or "").lower()
                        if inp_type in ("radio", "checkbox"):
                            checked = await locator.is_checked()
                            if expected_val.lower() in ("true", "checked", "yes", "1") and not checked:
                                raise BrowserActionError(
                                    f"Form control '{step.target_description}' is not checked."
                                )
                        else:
                            actual_val = (await locator.input_value()).strip()
                            if actual_val != expected_val:
                                raise BrowserActionError(
                                    f"Form value mismatch for '{step.target_description}': expected '{expected_val}', got '{actual_val}'."
                                )
                    elif role in ("radio", "checkbox"):
                        aria_checked = (await locator.get_attribute("aria-checked") or "").lower()
                        if expected_val.lower() in ("true", "checked", "yes", "1") and aria_checked != "true":
                            raise BrowserActionError(
                                f"Form option '{step.target_description}' is not selected (aria-checked={aria_checked!r})."
                            )
                    elif role == "listbox":
                        actual_txt = re.sub(r"\s+", " ", await locator.inner_text()).strip()
                        if expected_val.lower() not in actual_txt.lower():
                            raise BrowserActionError(
                                f"Dropdown '{step.target_description}' expected '{expected_val}', got '{actual_txt}'."
                            )

            else:
                raise BrowserActionError(
                    f"Unsupported browser action type: '{step.action_type}'"
                )

            await self._refresh_handle_metadata(handle)
            duration_ms = int((time.perf_counter() - started) * 1000)
            return StepExecutionResult(
                step_number=step.step_number,
                action_type=step.action_type,
                target_description=step.target_description,
                status="completed",
                duration_ms=duration_ms,
                current_url=handle.current_url,
                page_title=handle.page_title,
                extracted_data=extracted,
                structured_extraction=structured_extraction,
                recovery_notes=recovery_notes,
            )

        except PlaywrightTimeoutError as exc:
            raise BrowserTimeoutError(
                f"Step {step.step_number} ({step.action_type}) timed out: {exc}"
            ) from exc
        except BrowserEngineError:
            raise
        except PlaywrightError as exc:
            msg = str(exc)
            if "closed" in msg.lower() or "crashed" in msg.lower() or "target" in msg.lower():
                handle.status = "terminated"
                raise BrowserCrashError(
                    f"Browser crashed during step {step.step_number}: {msg}"
                ) from exc
            raise BrowserActionError(
                f"Step {step.step_number} ({step.action_type}) failed: {msg}"
            ) from exc

    async def execute_plan(
        self,
        session_id: str,
        plan: TaskExecutionPlan,
        approved_steps: Optional[Set[int]] = None,
    ) -> PlanExecutionResult:
        """Execute a validated TaskExecutionPlan sequentially without skipping failures."""
        started = time.perf_counter()
        approved = approved_steps or set()
        results: List[StepExecutionResult] = []

        for step in plan.ordered_steps:
            try:
                step_result = await self.execute_step(
                    session_id=session_id,
                    step=step,
                    approved=step.step_number in approved,
                )
            except BrowserEngineError as exc:
                duration_ms = int((time.perf_counter() - started) * 1000)
                results.append(
                    StepExecutionResult(
                        step_number=step.step_number,
                        action_type=step.action_type,
                        target_description=step.target_description,
                        status="failed",
                        duration_ms=duration_ms,
                        error_message=exc.message,
                    )
                )
                return PlanExecutionResult(
                    session_id=session_id,
                    status="failed",
                    step_results=results,
                    duration_ms=duration_ms,
                    error_message=exc.message,
                )

            results.append(step_result)
            if step_result.status == "awaiting_approval":
                duration_ms = int((time.perf_counter() - started) * 1000)
                return PlanExecutionResult(
                    session_id=session_id,
                    status="awaiting_approval",
                    step_results=results,
                    duration_ms=duration_ms,
                    awaiting_approval=True,
                    pending_approval_step=step.step_number,
                    approval_reason=step_result.approval_reason,
                )

        duration_ms = int((time.perf_counter() - started) * 1000)
        return PlanExecutionResult(
            session_id=session_id,
            status="completed",
            step_results=results,
            duration_ms=duration_ms,
        )


_engine_singleton: Optional[PlaywrightBrowserEngine] = None


def get_browser_engine() -> PlaywrightBrowserEngine:
    """Return the shared PlaywrightBrowserEngine instance."""
    global _engine_singleton
    if _engine_singleton is None:
        _engine_singleton = PlaywrightBrowserEngine()
    return _engine_singleton
