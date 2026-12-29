from abc import ABC, abstractmethod
import asyncio
import base64
from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import re
import socket
import sys
import threading
import time
from typing import Any, Coroutine, Dict, List, Optional, Set, TypeVar
from urllib.parse import urlparse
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
    detect_auth_completed,
    detect_captcha_or_antibot,
    detect_mandatory_login,
    extract_explicit_href_target,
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


def _is_amazon_domain(url: str) -> bool:
    """Return True for Amazon regional domains (amazon.in, amazon.com, amazon.co.uk, etc.)."""
    host = (urlparse(url or "").netloc or "").lower().split(":", 1)[0]
    if not host:
        return False
    return host == "amazon.com" or host.startswith("amazon.") or ".amazon." in host


def _is_amazon_search_target(target_description: str, expected_outcome: str = "") -> bool:
    """Return True when a step targets Amazon's search box."""
    hay = f"{target_description} {expected_outcome}".lower()
    return any(
        token in hay
        for token in (
            "twotabsearchtextbox",
            "field-keywords",
            "nav-search-keywords",
            "search",
        )
    )


def _is_amazon_submit_target(target_description: str, expected_outcome: str = "") -> bool:
    """Return True when a click step targets Amazon's search submit button."""
    hay = f"{target_description} {expected_outcome}".lower()
    return any(
        token in hay
        for token in (
            "nav-search-submit-button",
            "nav-search-submit",
            "submit",
            "search",
            "go",
        )
    )


def _query_tokens_match_amazon_results(query: str, current_url: str, page_text: str) -> bool:
    """Verify that loaded Amazon search results or URL correspond to the requested query."""
    tokens = [t.lower() for t in re.findall(r"[a-z0-9]+", query or "") if len(t) >= 2]
    if not tokens:
        return True
    url_low = (current_url or "").lower()
    text_low = (page_text or "").lower()
    combined = f"{url_low} {text_low}"
    matched = sum(1 for tok in tokens if tok in combined)
    required = 1 if len(tokens) == 1 else max(1, (len(tokens) + 1) // 2)
    return matched >= required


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
        self._http1_browser: Optional[Browser] = None
        self._extra_browsers: Dict[str, Browser] = {}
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

    @staticmethod
    def _find_linux_chromium_executable(
        bundled_path: Optional[str],
        headless: bool,
    ) -> Optional[str]:
        """
        Discover Playwright Chromium or system Chromium on Linux without ever
        falling back to Windows/Edge channels.
        """
        import shutil

        if bundled_path and os.path.exists(bundled_path):
            return bundled_path

        cache_roots: List[Path] = []
        env_pw_path = (os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or "").strip()
        if env_pw_path and env_pw_path != "0":
            cache_roots.append(Path(env_pw_path))
        cache_roots.append(Path("/ms-playwright"))
        try:
            import playwright as _pw_pkg

            local_browsers = (
                Path(_pw_pkg.__file__).resolve().parent
                / "driver"
                / "package"
                / ".local-browsers"
            )
            cache_roots.append(local_browsers)
        except Exception:
            pass
        cache_roots.extend(
            [
                Path("/opt/render/.cache/ms-playwright"),
                Path("/opt/render/project/src/.pw-browsers"),
                Path.home() / ".cache" / "ms-playwright",
                Path("/root/.cache/ms-playwright"),
                Path("/tmp/ms-playwright"),
            ]
        )

        patterns = (
            [
                "chromium_headless_shell-*/chrome-linux*/headless_shell",
                "chromium-*/chrome-linux*/headless_shell",
                "chromium-*/chrome-linux*/chrome",
            ]
            if headless
            else ["chromium-*/chrome-linux*/chrome"]
        )

        for root in cache_roots:
            if not root.is_dir():
                continue
            for pat in patterns:
                matches = sorted(root.glob(pat), reverse=True)
                for candidate in matches:
                    if candidate.is_file():
                        return str(candidate)

        return (
            shutil.which("chromium")
            or shutil.which("chromium-browser")
            or shutil.which("google-chrome")
        )

    @staticmethod
    def _ensure_linux_browsers_path() -> None:
        """Align runtime PLAYWRIGHT_BROWSERS_PATH with Docker /ms-playwright when present."""
        if sys.platform != "win32" and Path("/ms-playwright").is_dir():
            cur = (os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or "").strip()
            if cur in ("", "0"):
                os.environ["PLAYWRIGHT_BROWSERS_PATH"] = "/ms-playwright"

    def log_startup_browser_status(self) -> Optional[str]:
        """Verify Chromium binary availability at startup without dynamic installation."""
        self._ensure_linux_browsers_path()
        if sys.platform != "win32":
            exe = self._find_linux_chromium_executable(None, self.headless)
            if exe:
                logger.info(
                    "Startup browser check: Chromium found at '%s' (PLAYWRIGHT_BROWSERS_PATH='%s')",
                    exe,
                    os.environ.get("PLAYWRIGHT_BROWSERS_PATH", ""),
                )
            else:
                logger.warning(
                    "Startup browser check: Chromium executable not found (PLAYWRIGHT_BROWSERS_PATH='%s')",
                    os.environ.get("PLAYWRIGHT_BROWSERS_PATH", ""),
                )
            return exe
        return None

    async def start(self) -> None:
        """Start Playwright and launch Chromium (bundled, or system Chrome/Edge fallback)."""
        await self._run_pw(self._start_impl())

    async def _start_impl(self) -> None:
        self._ensure_linux_browsers_path()
        if self._browser is not None and self._browser.is_connected():
            return
        try:
            if self._playwright is None:
                self._playwright = await async_playwright().start()

            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.bind(("127.0.0.1", 0))
                cdp_port = sock.getsockname()[1]
            launch_args = [f"--remote-debugging-port={cdp_port}"]
            if sys.platform != "win32":
                launch_args.extend(["--no-sandbox", "--disable-dev-shm-usage"])

            bundled_path = self._playwright.chromium.executable_path
            if sys.platform != "win32":
                exe_path = self._find_linux_chromium_executable(bundled_path, self.headless)
                if not exe_path:
                    raise BrowserCrashError(
                        "Playwright Chromium executable is missing on Linux "
                        f"(checked bundled='{bundled_path}', "
                        f"PLAYWRIGHT_BROWSERS_PATH='{os.environ.get('PLAYWRIGHT_BROWSERS_PATH', '')}', "
                        "/opt/render/.cache/ms-playwright, and system PATH). "
                        "On Render, set PLAYWRIGHT_BROWSERS_PATH=0 so build-time "
                        "'playwright install chromium' persists into runtime."
                    )
                try:
                    if bundled_path and exe_path == bundled_path:
                        self._browser = await self._playwright.chromium.launch(
                            headless=self.headless, args=launch_args
                        )
                    else:
                        logger.info("Launching Linux Chromium from discovered path: %s", exe_path)
                        self._browser = await self._playwright.chromium.launch(
                            executable_path=exe_path,
                            headless=self.headless,
                            args=launch_args,
                        )
                except PlaywrightError as launch_exc:
                    err_s = str(launch_exc)
                    if any(
                        tok in err_s.lower()
                        for tok in (
                            "shared libraries",
                            "missing dependencies",
                            "libnss",
                            "libatk",
                            "libgbm",
                            "libasound",
                        )
                    ):
                        raise BrowserCrashError(
                            f"Chromium binary found at '{exe_path}' but Linux shared libraries are missing: {launch_exc}. "
                            "Install system dependencies (e.g., 'playwright install-deps chromium' or Playwright Docker image)."
                        ) from launch_exc
                    raise
            elif bundled_path and os.path.exists(bundled_path):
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

        if self._http1_browser is not None:
            try:
                await self._http1_browser.close()
            except Exception:
                pass
            self._http1_browser = None

        for b_key, b_inst in list(self._extra_browsers.items()):
            try:
                await b_inst.close()
            except Exception:
                pass
            self._extra_browsers.pop(b_key, None)

        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception:
                pass
            self._playwright = None

    _ENGINE_DISPLAY_NAMES = {
        "chromium": "Chromium",
        "firefox": "Firefox",
        "webkit": "WebKit",
        "msedge": "Microsoft Edge",
    }

    @classmethod
    def _normalize_engine_name(cls, engine: Optional[str]) -> str:
        raw = (engine or "chromium").strip().lower()
        aliases = {
            "chrome": "chromium",
            "edge": "msedge",
            "microsoft edge": "msedge",
        }
        normalized = aliases.get(raw, raw)
        if normalized not in cls._ENGINE_DISPLAY_NAMES:
            raise BrowserActionError(
                f"Unsupported browser engine '{engine}'. Supported: {sorted(cls._ENGINE_DISPLAY_NAMES)}"
            )
        return normalized

    async def detect_browser_engines(self) -> List[Dict[str, Any]]:
        return await self._run_pw(self._detect_browser_engines_impl())

    async def _detect_browser_engines_impl(self) -> List[Dict[str, Any]]:
        import shutil

        self._ensure_linux_browsers_path()
        if self._playwright is None:
            self._playwright = await async_playwright().start()

        results: List[Dict[str, Any]] = []
        for eng_key in ("chromium", "firefox", "webkit"):
            browser_type = getattr(self._playwright, eng_key)
            bundled = browser_type.executable_path
            if eng_key == "chromium" and sys.platform != "win32":
                exe = self._find_linux_chromium_executable(bundled, self.headless)
                avail = bool(exe and os.path.exists(exe))
                reason = None if avail else "Playwright Chromium binary not installed on Linux."
            else:
                exe = bundled
                avail = bool(exe and os.path.exists(exe))
                reason = (
                    None
                    if avail
                    else f"{self._ENGINE_DISPLAY_NAMES[eng_key]} binary not installed. Run 'playwright install {eng_key}'."
                )
            results.append(
                {
                    "engine": eng_key,
                    "display_name": self._ENGINE_DISPLAY_NAMES[eng_key],
                    "available": avail,
                    "reason": reason,
                    "executable_path": exe if avail else None,
                }
            )

        # Genuine Microsoft Edge detection (never label Chromium as Edge)
        edge_exe: Optional[str] = None
        if sys.platform == "win32":
            for cand in (
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                shutil.which("msedge"),
            ):
                if cand and os.path.exists(cand):
                    edge_exe = cand
                    break
        else:
            edge_exe = shutil.which("microsoft-edge") or shutil.which("msedge")
        results.append(
            {
                "engine": "msedge",
                "display_name": "Microsoft Edge",
                "available": bool(edge_exe),
                "reason": None if edge_exe else "Microsoft Edge binary is not installed on this host.",
                "executable_path": edge_exe,
            }
        )
        return results

    async def _get_or_launch_engine_browser(self, engine_key: str) -> Browser:
        if engine_key == "chromium":
            await self._start_impl()
            assert self._browser is not None
            return self._browser

        existing = self._extra_browsers.get(engine_key)
        if existing is not None and existing.is_connected():
            return existing

        self._ensure_linux_browsers_path()
        if self._playwright is None:
            self._playwright = await async_playwright().start()

        launch_args: List[str] = []
        if sys.platform != "win32" and engine_key in ("chromium", "msedge"):
            launch_args.extend(["--no-sandbox", "--disable-dev-shm-usage"])

        try:
            if engine_key == "firefox":
                exe = self._playwright.firefox.executable_path
                if not exe or not os.path.exists(exe):
                    raise BrowserCrashError(
                        "Firefox Playwright binary is not installed. Run 'playwright install firefox'."
                    )
                browser = await self._playwright.firefox.launch(headless=self.headless)
            elif engine_key == "webkit":
                exe = self._playwright.webkit.executable_path
                if not exe or not os.path.exists(exe):
                    raise BrowserCrashError(
                        "WebKit Playwright binary is not installed. Run 'playwright install webkit'."
                    )
                browser = await self._playwright.webkit.launch(headless=self.headless)
            elif engine_key == "msedge":
                browser = await self._playwright.chromium.launch(
                    channel="msedge",
                    headless=self.headless,
                    args=launch_args,
                )
            else:
                raise BrowserActionError(f"Unsupported browser engine '{engine_key}'.")
        except BrowserEngineError:
            raise
        except PlaywrightError as exc:
            raise BrowserCrashError(
                f"Failed to launch {self._ENGINE_DISPLAY_NAMES.get(engine_key, engine_key)}: {exc}"
            ) from exc

        self._extra_browsers[engine_key] = browser
        return browser

    async def create_session(
        self,
        headless: Optional[bool] = None,
        label: str = "Managed Chromium Session",
        engine: str = "chromium",
        block_heavy_resources: bool = False,
    ) -> BrowserSessionHandle:
        """Provision a new isolated BrowserContext + Page for the requested genuine engine."""
        return await self._run_pw(
            self._create_session_impl(
                headless=headless,
                label=label,
                engine=engine,
                block_heavy_resources=block_heavy_resources,
            )
        )

    async def _create_session_impl(
        self,
        headless: Optional[bool] = None,
        label: str = "Managed Chromium Session",
        engine: str = "chromium",
        block_heavy_resources: bool = False,
    ) -> BrowserSessionHandle:
        engine_key = self._normalize_engine_name(engine)
        if headless is not None and headless != self.headless and self._browser is None and not self._extra_browsers:
            self.headless = headless
        target_browser = await self._get_or_launch_engine_browser(engine_key)

        try:
            context = await target_browser.new_context(
                viewport={"width": self.viewport_width, "height": self.viewport_height}
            )
            if block_heavy_resources:
                _ad_hosts = (
                    "googletagmanager.com",
                    "google-analytics.com",
                    "doubleclick.net",
                    "amazon-adsystem.com",
                    "connect.facebook.net",
                    "hotjar.com",
                    "clarity.ms",
                )

                async def _abort_heavy(route) -> None:
                    try:
                        req = route.request
                        if req.resource_type in ("image", "media", "font") or any(
                            h in req.url.lower() for h in _ad_hosts
                        ):
                            await route.abort()
                            return
                    except Exception:
                        pass
                    await route.continue_()

                await context.route("**/*", _abort_heavy)

            page = await context.new_page()
            page.set_default_navigation_timeout(self.navigation_timeout_ms)
            page.set_default_timeout(self.action_timeout_ms)
        except PlaywrightError as exc:
            raise BrowserCrashError(f"Failed to create {engine_key} browser context: {exc}") from exc

        session_id = f"sess-{uuid.uuid4().hex[:12]}"
        handle = BrowserSessionHandle(
            id=session_id,
            label=label,
            engine=self._ENGINE_DISPLAY_NAMES[engine_key],
            status="active",
            headless=self.headless,
            viewport=f"{self.viewport_width}x{self.viewport_height}",
            context=context,
            page=page,
            current_url=page.url if page.url != "about:blank" else "",
            page_title="",
        )
        self._sessions[session_id] = handle
        logger.info("Created %s browser session %s", handle.engine, session_id)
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

    async def check_session_auth_status(
        self,
        session_id: str,
        pre_login_url: str = "",
    ) -> Dict[str, Any]:
        return await self._run_pw(
            self._check_session_auth_status_impl(session_id, pre_login_url=pre_login_url)
        )

    async def _check_session_auth_status_impl(
        self,
        session_id: str,
        pre_login_url: str = "",
    ) -> Dict[str, Any]:
        handle = self.get_session(session_id)
        if handle.page.is_closed():
            handle.status = "terminated"
            raise BrowserCrashError(f"Browser page for session '{session_id}' closed unexpectedly.")
        await self._refresh_handle_metadata(handle)
        auth_res = await detect_auth_completed(handle.page, pre_login_url=pre_login_url)
        return {
            "authenticated": bool(auth_res.get("authenticated")),
            "error": auth_res.get("error"),
            "current_url": handle.current_url,
            "page_title": handle.page_title,
        }

    async def interact_session(
        self,
        session_id: str,
        *,
        action: str,
        x: Optional[float] = None,
        y: Optional[float] = None,
        text: Optional[str] = None,
        key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Forward direct user interaction (click/type/key) to an active session without storing text."""
        return await self._run_pw(
            self._interact_session_impl(
                session_id=session_id,
                action=action,
                x=x,
                y=y,
                text=text,
                key=key,
            )
        )

    async def _interact_session_impl(
        self,
        session_id: str,
        *,
        action: str,
        x: Optional[float] = None,
        y: Optional[float] = None,
        text: Optional[str] = None,
        key: Optional[str] = None,
    ) -> Dict[str, Any]:
        handle = self.get_session(session_id)
        if handle.page.is_closed():
            handle.status = "terminated"
            raise BrowserCrashError(f"Browser page for session '{session_id}' closed unexpectedly.")
        page = handle.page
        act = (action or "").strip().lower()
        if act == "click" and x is not None and y is not None:
            await page.mouse.click(float(x), float(y))
            await page.wait_for_timeout(300)
        elif act == "type" and text is not None:
            await page.keyboard.type(text)
            await page.wait_for_timeout(150)
        elif act == "key" and key:
            await page.keyboard.press(key)
            await page.wait_for_timeout(350)
        else:
            raise BrowserActionError(f"Unsupported session interaction '{action}'.")
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=3000)
        except PlaywrightTimeoutError:
            pass
        return await self._capture_screenshot_impl(session_id)

    async def capture_screenshot(self, session_id: str) -> Dict[str, Any]:
        return await self._run_pw(self._capture_screenshot_impl(session_id))

    async def _capture_screenshot_impl(self, session_id: str) -> Dict[str, Any]:
        handle = self.get_session(session_id)
        if handle.page.is_closed():
            handle.status = "terminated"
            raise BrowserCrashError(f"Browser page for session '{session_id}' closed unexpectedly.")
        try:
            png_bytes = await handle.page.screenshot(type="png", timeout=10000)
            await self._refresh_handle_metadata(handle)
            return {
                "session_id": session_id,
                "image_base64": base64.b64encode(png_bytes).decode("ascii"),
                "mime_type": "image/png",
                "current_url": handle.current_url,
                "page_title": handle.page_title,
                "captured_at": datetime.now(timezone.utc),
            }
        except PlaywrightTimeoutError as exc:
            raise BrowserActionError(
                f"Screenshot timed out for session '{session_id}'.",
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            ) from exc
        except PlaywrightError as exc:
            raise BrowserActionError(f"Screenshot failed for session '{session_id}': {exc}") from exc

    async def run_cross_browser_check(
        self,
        url: str,
        engines: List[str],
        headless: Optional[bool] = None,
    ) -> List[Dict[str, Any]]:
        return await self._run_pw(
            self._run_cross_browser_check_impl(url=url, engines=engines, headless=headless)
        )

    async def _run_cross_browser_check_impl(
        self,
        url: str,
        engines: List[str],
        headless: Optional[bool] = None,
    ) -> List[Dict[str, Any]]:
        cleaned_url = url.strip()
        if not re.match(r"^(?:https?|file)://", cleaned_url, re.IGNORECASE):
            cleaned_url = f"https://{cleaned_url}"

        availability = {
            item["engine"]: item for item in await self._detect_browser_engines_impl()
        }
        results: List[Dict[str, Any]] = []

        for raw_eng in engines:
            t0 = time.perf_counter()
            try:
                eng_key = self._normalize_engine_name(raw_eng)
            except BrowserActionError as exc:
                results.append(
                    {
                        "engine": str(raw_eng),
                        "display_name": str(raw_eng),
                        "status": "unavailable",
                        "duration_ms": int((time.perf_counter() - t0) * 1000),
                        "verified": False,
                        "error": exc.message,
                    }
                )
                continue

            info = availability.get(eng_key, {})
            display_name = info.get("display_name") or self._ENGINE_DISPLAY_NAMES[eng_key]
            if not info.get("available"):
                results.append(
                    {
                        "engine": eng_key,
                        "display_name": display_name,
                        "status": "unavailable",
                        "duration_ms": int((time.perf_counter() - t0) * 1000),
                        "verified": False,
                        "error": info.get("reason") or f"{display_name} is not available on this host.",
                    }
                )
                continue

            handle: Optional[BrowserSessionHandle] = None
            try:
                handle = await self._create_session_impl(
                    headless=headless,
                    label=f"Cross-Browser {display_name}",
                    engine=eng_key,
                )
                await handle.page.goto(
                    cleaned_url,
                    wait_until="domcontentloaded",
                    timeout=min(self.navigation_timeout_ms, 20000),
                )
                extracted = await handle.page.evaluate(
                    """() => {
                        const h1 = document.querySelector('h1');
                        const bodyText = (document.body ? document.body.innerText : '').trim().replace(/\\s+/g, ' ');
                        return {
                            title: (document.title || '').trim(),
                            heading: h1 ? (h1.innerText || '').trim().slice(0, 140) : '',
                            textSnippet: bodyText.slice(0, 240),
                            linksCount: document.querySelectorAll('a[href]').length,
                            finalUrl: window.location.href,
                        };
                    }"""
                )
                title = (extracted.get("title") or "").strip()
                snippet = (extracted.get("textSnippet") or "").strip()
                verified = bool(title or snippet)
                if not verified:
                    raise BrowserActionError(
                        f"{display_name} loaded '{cleaned_url}' but returned empty title and body."
                    )
                results.append(
                    {
                        "engine": eng_key,
                        "display_name": display_name,
                        "status": "passed",
                        "final_url": extracted.get("finalUrl") or handle.page.url,
                        "page_title": title,
                        "heading": extracted.get("heading") or None,
                        "text_snippet": snippet,
                        "links_count": int(extracted.get("linksCount") or 0),
                        "duration_ms": int((time.perf_counter() - t0) * 1000),
                        "verified": True,
                        "error": None,
                    }
                )
            except Exception as exc:
                results.append(
                    {
                        "engine": eng_key,
                        "display_name": display_name,
                        "status": "failed",
                        "final_url": handle.page.url if handle and not handle.page.is_closed() else None,
                        "duration_ms": int((time.perf_counter() - t0) * 1000),
                        "verified": False,
                        "error": getattr(exc, "message", None) or str(exc),
                    }
                )
            finally:
                if handle is not None:
                    try:
                        await self._close_session_impl(handle.id)
                    except Exception:
                        pass

        return results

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

        # Fallback product-link discovery when outdated e-commerce selectors fail
        if action_type == "click" and any(
            marker in candidate.lower()
            for marker in ("data-id", "_1fqzek", "cgtc98", "/p/", "/dp/", "s-link-style", "product")
        ):
            from app.services.cross_website import is_individual_product_url

            page_url_low = (page.url or "").lower()
            fb_selectors: List[str] = []
            if "flipkart." in page_url_low:
                fb_selectors.extend(["div[data-id] a[href*='/p/']", "a.k7wcnx[href*='/p/']", "a[href*='/p/']"])
            elif "amazon." in page_url_low:
                fb_selectors.extend(
                    ["div[data-component-type='s-search-result'] a[href*='/dp/']", "a[href*='/dp/']", "a[href*='/gp/product/']"]
                )
            elif "croma." in page_url_low:
                fb_selectors.extend(["a[href*='/p/']", "li.product-item a[href]"])
            else:
                fb_selectors.extend(["a[href*='/p/']", "a[href*='/dp/']", "a[href*='/product/']"])

            for fb_sel in fb_selectors:
                try:
                    fb_loc = page.locator(fb_sel).first
                    if await fb_loc.count() > 0 and await fb_loc.is_visible():
                        href = (await fb_loc.get_attribute("href") or "").strip()
                        if href.startswith("/"):
                            from urllib.parse import urljoin

                            href = urljoin(page.url or "", href)
                        if href and is_individual_product_url(href):
                            logger.info("Product-link fallback %s '%s' -> '%s'", action_type, candidate, fb_sel)
                            if recovery_trace is not None:
                                recovery_trace.append(f"Fallback product-link recovery '{candidate}' -> '{fb_sel}'")
                            return fb_loc
                except PlaywrightError:
                    continue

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

    async def _capture_amazon_failure_diagnostics(
        self,
        page: Page,
        *,
        stage: str,
        timings_ms: Dict[str, Any],
        task_id: Optional[str] = None,
    ) -> Dict[str, str]:
        """Capture and save redacted Playwright diagnostics on search/action failure."""
        from app.services.diagnostics import save_failure_diagnostics

        url = page.url or ""
        title = ""
        ready_state = ""
        total_cards = 0
        visible_cards = 0
        html: Optional[str] = None
        screenshot_bytes: Optional[bytes] = None
        try:
            title = await page.title()
        except Exception:
            pass
        try:
            counts = await page.evaluate(
                """() => {
                    const cards = Array.from(document.querySelectorAll("div[data-component-type='s-search-result'], .s-main-slot .s-result-item"));
                    const vis = cards.filter(el => {
                        const st = window.getComputedStyle(el);
                        const r = el.getBoundingClientRect();
                        return st.display !== 'none' && st.visibility !== 'hidden' && r.width > 0 && r.height > 0;
                    });
                    return { readyState: document.readyState || '', total: cards.length, visible: vis.length };
                }"""
            )
            if isinstance(counts, dict):
                ready_state = str(counts.get("readyState") or "")
                total_cards = int(counts.get("total") or 0)
                visible_cards = int(counts.get("visible") or 0)
        except Exception:
            pass
        try:
            html = await page.content()
        except Exception:
            pass
        try:
            screenshot_bytes = await page.screenshot(full_page=False)
        except Exception:
            pass

        return save_failure_diagnostics(
            engine="playwright",
            stage=stage,
            task_id=task_id,
            url=url,
            title=title,
            ready_state=ready_state,
            total_cards=total_cards,
            visible_cards=visible_cards,
            html=html,
            screenshot_bytes=screenshot_bytes,
            timings_ms=timings_ms,
        )

    async def _submit_and_verify_amazon_search(
        self,
        page: Page,
        search_locator: Locator,
        query: str,
        recovery_notes: List[str],
        timings_ms: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Submit an Amazon search via button or Enter, wait for results, and verify query match."""
        timings = timings_ms if timings_ms is not None else {}
        t_sub = time.perf_counter()
        submitted = False
        submit_candidates = [
            page.locator("input#nav-search-submit-button"),
            page.locator("#nav-search-submit-button"),
            page.locator("input[type='submit'][value='Go']"),
            page.get_by_role("button", name="Go"),
        ]
        for btn in submit_candidates:
            try:
                first_btn = btn.first
                if await first_btn.count() > 0 and await first_btn.is_visible() and await first_btn.is_enabled():
                    await first_btn.click(timeout=self.action_timeout_ms, no_wait_after=True)
                    submitted = True
                    break
            except PlaywrightError:
                continue

        if not submitted:
            await search_locator.press("Enter", no_wait_after=True)
        timings["submission_ms"] = int((time.perf_counter() - t_sub) * 1000)

        t_nav = time.perf_counter()
        try:
            await page.wait_for_url("**/s?**", timeout=self.navigation_timeout_ms)
        except PlaywrightTimeoutError:
            pass
        timings["navigation_wait_ms"] = int((time.perf_counter() - t_nav) * 1000)

        t_dom = time.perf_counter()
        try:
            await page.wait_for_load_state(
                "domcontentloaded", timeout=min(self.navigation_timeout_ms, 8000)
            )
        except PlaywrightTimeoutError:
            pass
        timings["post_submit_dom_ms"] = int((time.perf_counter() - t_dom) * 1000)

        captcha_reason = await detect_captcha_or_antibot(page)
        if captcha_reason:
            diag = await self._capture_amazon_failure_diagnostics(
                page, stage="amazon_captcha_after_submit", timings_ms=timings
            )
            recovery_notes.append(f"timings_ms={timings}; diagnostics={diag.get('jsonPath', '')}")
            raise BrowserActionError(
                f"{captcha_reason}; stopped safely without attempting bypass."
            )

        t_res = time.perf_counter()
        result_selectors = [
            "div[data-component-type='s-search-result']",
            ".s-main-slot .s-result-item",
            "#search .s-main-slot",
        ]
        visible_result = False
        results_text = ""
        for sel in result_selectors:
            try:
                loc = page.locator(sel).first
                await loc.wait_for(state="visible", timeout=min(self.navigation_timeout_ms, 8000))
                if await loc.is_visible():
                    visible_result = True
                    results_text = (await loc.inner_text() or "").strip()
                    break
            except (PlaywrightTimeoutError, PlaywrightError):
                continue
        timings["result_detection_ms"] = int((time.perf_counter() - t_res) * 1000)

        if not visible_result:
            t_fail = time.perf_counter()
            diag = await self._capture_amazon_failure_diagnostics(
                page, stage="amazon_results_not_visible", timings_ms=timings
            )
            timings["failure_handling_ms"] = int((time.perf_counter() - t_fail) * 1000)
            logger.warning(
                "Amazon search results not visible for '%s' url=%s timings_ms=%s diagnostics=%s",
                query,
                page.url,
                timings,
                diag.get("jsonPath"),
            )
            raise BrowserActionError(
                f"Amazon search results did not become visible for query '{query}' "
                f"(url={page.url}, timings_ms={timings}, diag={diag.get('jsonPath', 'n/a')})."
            )

        if not _query_tokens_match_amazon_results(query, page.url or "", results_text):
            diag = await self._capture_amazon_failure_diagnostics(
                page, stage="amazon_results_mismatch", timings_ms=timings
            )
            raise BrowserActionError(
                f"Amazon search results at '{page.url}' did not correspond to query '{query}' "
                f"(diag={diag.get('jsonPath', 'n/a')})."
            )

        recovery_notes.append(
            f"Amazon search submitted and verified visible results for '{query}' (timings_ms={timings})."
        )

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
        wait_until: Optional[str] = None,
        timeout_ms: Optional[int] = None,
        max_5xx_retries: Optional[int] = None,
    ) -> StepExecutionResult:
        """Execute a single PlannedStep on the target session's real Chromium page."""
        return await self._run_pw(
            self._execute_step_impl(
                session_id=session_id,
                step=step,
                approved=approved,
                instruction=instruction,
                wait_until=wait_until,
                timeout_ms=timeout_ms,
                max_5xx_retries=max_5xx_retries,
            )
        )

    async def _execute_step_impl(
        self,
        session_id: str,
        step: PlannedStep,
        approved: bool = False,
        instruction: str = "",
        wait_until: Optional[str] = None,
        timeout_ms: Optional[int] = None,
        max_5xx_retries: Optional[int] = None,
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

        if step.action_type in ("click", "type", "select", "extract", "verify", "assert"):
            login_info = await detect_mandatory_login(
                page, expected_action_target=step.target_description
            )
            if login_info is not None:
                await self._refresh_handle_metadata(handle)
                return StepExecutionResult(
                    step_number=step.step_number,
                    action_type=step.action_type,
                    target_description=step.target_description,
                    status="login_required",
                    duration_ms=int((time.perf_counter() - started) * 1000),
                    current_url=handle.current_url,
                    page_title=handle.page_title,
                    approval_reason=login_info["reason"],
                )

        try:
            if step.action_type == "navigate":
                url = step.target_description.strip()
                nav_timeout = timeout_ms if timeout_ms is not None else max(self.navigation_timeout_ms, 30000)
                is_cross_website = (
                    wait_until == "commit"
                    or str(getattr(handle, "label", "") or "").startswith("Cross-Web ")
                )
                is_google_form = "docs.google.com/forms" in url.lower() or "forms.gle" in url.lower()
                initial_wait_until = wait_until or (
                    "commit" if (is_cross_website or is_google_form) else "domcontentloaded"
                )
                try:
                    response = await page.goto(
                        url,
                        wait_until=initial_wait_until,
                        timeout=nav_timeout,
                    )
                except PlaywrightError as nav_exc:
                    err_txt = str(nav_exc)
                    if "ERR_HTTP2_PROTOCOL_ERROR" in err_txt or "ERR_HTTP2_PING_FAILED" in err_txt:
                        logger.warning(
                            "HTTP/2 protocol error navigating to '%s'; retrying with commit fallback: %s",
                            url,
                            err_txt,
                        )
                        recovery_notes.append(
                            "Retried navigation after ERR_HTTP2_PROTOCOL_ERROR using commit wait_until"
                        )
                        await asyncio.sleep(0.5)
                        try:
                            response = await page.goto(
                                url,
                                wait_until="commit",
                                timeout=nav_timeout,
                            )
                            try:
                                await page.wait_for_load_state(
                                    "domcontentloaded",
                                    timeout=min(nav_timeout, 8000),
                                )
                            except PlaywrightTimeoutError:
                                pass
                        except PlaywrightError as commit_exc:
                            commit_err_txt = str(commit_exc)
                            if (
                                "ERR_HTTP2_PROTOCOL_ERROR" in commit_err_txt
                                or "ERR_HTTP2_PING_FAILED" in commit_err_txt
                            ) and self._playwright is not None:
                                logger.warning(
                                    "HTTP/2 commit fallback failed for '%s'; retrying with --disable-http2 browser: %s",
                                    url,
                                    commit_err_txt,
                                )
                                if self._http1_browser is None or not self._http1_browser.is_connected():
                                    self._http1_browser = await self._playwright.chromium.launch(
                                        headless=self.headless,
                                        args=[
                                            "--disable-http2",
                                            "--disable-blink-features=AutomationControlled",
                                            "--no-sandbox",
                                        ],
                                    )
                                http1_context = await self._http1_browser.new_context(
                                    viewport={
                                        "width": self.viewport_width,
                                        "height": self.viewport_height,
                                    }
                                )
                                http1_page = await http1_context.new_page()
                                http1_page.set_default_navigation_timeout(nav_timeout)
                                http1_page.set_default_timeout(self.action_timeout_ms)
                                old_context = handle.context
                                handle.context = http1_context
                                handle.page = http1_page
                                page = http1_page
                                try:
                                    await old_context.close()
                                except Exception:
                                    pass
                                recovery_notes.append(
                                    "Retried navigation with HTTP/1.1 (--disable-http2) fallback after persistent ERR_HTTP2_PROTOCOL_ERROR"
                                )
                                response = await page.goto(
                                    url,
                                    wait_until=initial_wait_until,
                                    timeout=nav_timeout,
                                )
                            else:
                                raise
                    elif "ERR_ABORTED" in err_txt:
                        logger.warning(
                            "Navigation to '%s' aborted by concurrent redirect/navigation; settling and retrying once: %s",
                            url,
                            err_txt,
                        )
                        await asyncio.sleep(0.6)
                        try:
                            await page.wait_for_load_state(
                                "domcontentloaded",
                                timeout=min(nav_timeout, 5000),
                            )
                        except PlaywrightTimeoutError:
                            pass
                        cur_u = (page.url or "").strip()
                        if url.split("?")[0].rstrip("/") not in cur_u:
                            response = await page.goto(
                                url,
                                wait_until="domcontentloaded",
                                timeout=nav_timeout,
                            )
                    else:
                        raise
                if response is not None and response.status in (502, 503, 504):
                    retry_backoffs = (1.5,) if max_5xx_retries == 1 else (1.5, 3.0)
                    for retry_idx, backoff_s in enumerate(retry_backoffs, start=1):
                        if initial_wait_until == "commit":
                            try:
                                await page.wait_for_load_state("domcontentloaded", timeout=3000)
                            except PlaywrightTimeoutError:
                                pass
                        try:
                            body_snippet = (
                                await page.evaluate(
                                    "() => ((document.title || '') + ' ' + (document.body ? document.body.innerText.slice(0, 500) : '')).toLowerCase()"
                                )
                                or ""
                            )
                        except Exception:
                            body_snippet = ""
                        if any(
                            marker in body_snippet
                            for marker in ("captcha", "verify you are human", "robot check", "automated access")
                        ):
                            raise BrowserActionError(
                                f"CAPTCHA / anti-bot challenge detected on '{url}' (HTTP {response.status})."
                            )
                        logger.warning(
                            "Transient HTTP %s navigating to '%s'; bounded retry %d/2 after %.1fs",
                            response.status,
                            url,
                            retry_idx,
                            backoff_s,
                        )
                        await asyncio.sleep(backoff_s)
                        response = await page.goto(
                            url,
                            wait_until=initial_wait_until,
                            timeout=nav_timeout,
                        )
                        if response is None or response.status < 400:
                            recovery_notes.append(
                                f"Recovered from transient HTTP 503/5xx on '{url}' after {retry_idx} bounded retry(ies)"
                            )
                            break
                if response is not None and response.status >= 400:
                    if response.status == 403:
                        raise BrowserActionError(
                            f"Access restricted / blocked by retailer ('{url}' returned HTTP 403)"
                        )
                    if response.status == 429:
                        raise BrowserActionError(
                            f"Access rate-limited by retailer (HTTP 429). Product details could not be verified. ({url})"
                        )
                    raise BrowserActionError(
                        f"Navigation to '{url}' returned HTTP {response.status}"
                    )
                if is_cross_website:
                    dom_wait_timeout = min(nav_timeout, 10000)
                    try:
                        await page.wait_for_load_state(
                            "domcontentloaded",
                            timeout=dom_wait_timeout,
                        )
                    except PlaywrightTimeoutError as dom_exc:
                        has_ready_dom = False
                        try:
                            has_ready_dom = await page.locator("input, button, h1").count() > 0
                        except Exception:
                            has_ready_dom = False
                        if not has_ready_dom:
                            raise BrowserTimeoutError(
                                f"Cross-Website navigation to '{url}' timed out waiting for DOM readiness after {dom_wait_timeout}ms."
                            ) from dom_exc
                        recovery_notes.append(
                            f"DOM readiness wait exceeded {dom_wait_timeout}ms on '{url}', proceeding with interactive DOM"
                        )
                else:
                    # Ensure streamed/hydrated SPA pages have initial interactive DOM ready
                    try:
                        if await page.locator("input, button, h1").count() == 0:
                            await page.wait_for_load_state(
                                "load", timeout=min(self.navigation_timeout_ms, 5000)
                            )
                    except PlaywrightTimeoutError:
                        pass
                    login_info = await detect_mandatory_login(page)
                    if login_info is not None:
                        await self._refresh_handle_metadata(handle)
                        return StepExecutionResult(
                            step_number=step.step_number,
                            action_type=step.action_type,
                            target_description=step.target_description,
                            status="login_required",
                            duration_ms=int((time.perf_counter() - started) * 1000),
                            current_url=handle.current_url,
                            page_title=handle.page_title,
                            approval_reason=login_info["reason"],
                        )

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
                elif (
                    _is_amazon_domain(page.url or "")
                    and "/s?" in (page.url or "").lower()
                    and _is_amazon_submit_target(step.target_description, step.expected_outcome)
                ):
                    # Search was already submitted and results page is active
                    results_loc = page.locator(
                        "div[data-component-type='s-search-result'], .s-main-slot, #search"
                    ).first
                    if await results_loc.count() > 0 and await results_loc.is_visible():
                        recovery_notes.append(
                            f"Amazon search results already loaded at '{page.url}'; skipped redundant submit click."
                        )
                    else:
                        raise BrowserActionError(
                            f"Amazon search results did not become visible at '{page.url}'."
                        )
                else:
                    async def _do_click(loc: Locator) -> None:
                        before_pages = len(page.context.pages)
                        await loc.click(timeout=self.action_timeout_ms, no_wait_after=True)
                        await page.wait_for_timeout(250)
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

                    explicit_href = extract_explicit_href_target(step.target_description)
                    is_wiki_article_target = bool(
                        explicit_href
                        and explicit_href.lower().startswith("/wiki/")
                        and "wikipedia.org" in (page.url or "").lower()
                    )

                    if is_wiki_article_target and explicit_href:
                        parsed_cur = urlparse(page.url or "")
                        if parsed_cur.path in ("", "/"):
                            try:
                                await page.wait_for_load_state("domcontentloaded", timeout=4000)
                                await page.wait_for_timeout(400)
                            except PlaywrightTimeoutError:
                                pass

                    if is_wiki_article_target and explicit_href and explicit_href.lower() in (page.url or "").lower():
                        recovery_notes.append(f"Already at target Wikipedia URL: {page.url}")
                    else:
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
                            if not submitted and is_wiki_article_target and explicit_href:
                                parsed_cur = urlparse(page.url or "")
                                netloc = (parsed_cur.netloc or "").lower()
                                wiki_host = "en.wikipedia.org" if netloc in ("", "www.wikipedia.org", "wikipedia.org") else parsed_cur.netloc
                                target_url = f"https://{wiki_host}{explicit_href}"
                                await page.goto(
                                    target_url,
                                    wait_until="domcontentloaded",
                                    timeout=self.navigation_timeout_ms,
                                )
                                recovery_notes.append(
                                    f"Navigated directly to exact Wikipedia article '{target_url}'"
                                )
                                submitted = True
                            if not submitted:
                                raise

                    if explicit_href and explicit_href.lower().startswith("/wiki/"):
                        final_url = handle.page.url or ""
                        if explicit_href.lower() not in final_url.lower():
                            raise BrowserActionError(
                                f"Navigation destination mismatch: expected '{explicit_href}' in URL, got '{final_url}'"
                            )

            elif step.action_type == "type":
                value = step.input_value if step.input_value is not None else ""
                if "flipkart." in (page.url or "").lower():
                    try:
                        close_btn = page.locator("button.b3wTlE, span._30XB9F, button:has-text('✕')").first
                        if await close_btn.count() > 0 and await close_btn.is_visible():
                            await close_btn.click(timeout=1500)
                    except Exception:
                        pass

                is_amazon_search = (
                    _is_amazon_domain(page.url or "")
                    and _is_amazon_search_target(step.target_description, step.expected_outcome)
                )
                amz_timings: Dict[str, Any] = {}
                if is_amazon_search:
                    t_pre = time.perf_counter()
                    try:
                        await page.wait_for_load_state(
                            "domcontentloaded",
                            timeout=min(self.navigation_timeout_ms, 10000),
                        )
                    except PlaywrightTimeoutError:
                        pass
                    amz_timings["pre_input_dom_ms"] = int((time.perf_counter() - t_pre) * 1000)
                    captcha_reason = await detect_captcha_or_antibot(page)
                    if captcha_reason:
                        await self._capture_amazon_failure_diagnostics(
                            page, stage="amazon_captcha_before_input", timings_ms=amz_timings
                        )
                        raise BrowserActionError(
                            f"{captcha_reason}; stopped safely without attempting bypass."
                        )

                async def _do_type(loc: Locator) -> None:
                    t_inp = time.perf_counter()
                    await loc.wait_for(state="visible", timeout=self.action_timeout_ms)
                    await loc.fill(value, timeout=self.action_timeout_ms)
                    if is_amazon_search:
                        amz_timings["input_ms"] = int((time.perf_counter() - t_inp) * 1000)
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
                    elif is_amazon_search:
                        await self._submit_and_verify_amazon_search(
                            page, loc, value, recovery_notes, timings_ms=amz_timings
                        )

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
                extract_timeout_ms = max(self.action_timeout_ms, 10000)
                page.set_default_timeout(extract_timeout_ms)
                try:
                    if instruction:
                        structured_extraction = await extract_structured_universal(
                            page,
                            step.target_description,
                            instruction=instruction,
                            wait_timeout_ms=extract_timeout_ms,
                        )
                        if not structured_extraction.records:
                            from app.services.cross_website import is_individual_product_url

                            if is_individual_product_url(page.url or ""):
                                try:
                                    structured_extraction = await self._extract_pdp_record_from_page(
                                        page, site_url=page.url or "", max_attempts=2
                                    )
                                    recovery_notes.append(
                                        f"Recovered product extraction on '{page.url}' using site-specific PDP fallback after empty selector '{step.target_description}'"
                                    )
                                except BrowserEngineError:
                                    pass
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
                finally:
                    page.set_default_timeout(self.action_timeout_ms)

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

    async def cross_website_search_and_extract(
        self,
        session_id: str,
        *,
        site_url: str,
        search_query: str,
        keywords: List[str],
        stage_logs: Optional[List[str]] = None,
    ) -> StructuredExtractionResult:
        """Search a site for an exact product, open its product page, and extract price/details."""
        return await self._run_pw(
            self._cross_website_search_and_extract_impl(
                session_id=session_id,
                site_url=site_url,
                search_query=search_query,
                keywords=keywords,
                stage_logs=stage_logs,
            )
        )

    async def _cross_website_search_and_extract_impl(
        self,
        session_id: str,
        *,
        site_url: str,
        search_query: str,
        keywords: List[str],
        stage_logs: Optional[List[str]] = None,
    ) -> StructuredExtractionResult:
        from app.services.cross_website import (
            is_individual_product_url,
            normalize_price_value,
            record_matches_product_keywords,
            score_product_candidate,
            site_label_from_url,
        )

        handle = self.get_session(session_id)
        if handle.status != "active":
            raise BrowserActionError(
                f"Browser session '{session_id}' is not active (status={handle.status})."
            )
        if handle.page.is_closed():
            handle.status = "terminated"
            raise BrowserCrashError(f"Browser page for session '{session_id}' is closed.")

        page = handle.page
        site_label = site_label_from_url(site_url)
        current_url = (page.url or site_url or "").strip()

        # 0. Honest anti-bot / Access Denied check (never bypass)
        try:
            page_title_low = ((await asyncio.wait_for(page.title(), timeout=5.0)) or "").lower()
            body_head = (
                await asyncio.wait_for(
                    page.evaluate(
                        "() => (document.body && document.body.innerText) ? document.body.innerText.slice(0, 600) : ''"
                    ),
                    timeout=5.0,
                )
                or ""
            ).lower()
            if (
                "access denied" in page_title_low
                or "access denied" in body_head
                or "you don't have permission to access" in body_head
            ):
                raise BrowserActionError(
                    f"Access denied / anti-bot protection on {site_label}."
                )
            if any(
                marker in body_head
                for marker in (
                    "captcha",
                    "verify you are human",
                    "robot check",
                    "automated access",
                    "click the button below to continue shopping",
                )
            ):
                raise BrowserActionError(
                    f"CAPTCHA / anti-bot challenge detected on {site_label}."
                )
        except BrowserActionError:
            raise
        except Exception:
            pass

        # 1. If we are on a homepage / storefront / search page, search and open a matching product page
        if search_query and not is_individual_product_url(current_url):
            already_on_search = "/s?" in current_url.lower() or "/search?" in current_url.lower()
            if already_on_search:
                if "amazon." in site_label:
                    try:
                        await page.locator('div[data-component-type="s-search-result"]').first.wait_for(
                            state="attached", timeout=4500
                        )
                    except Exception:
                        pass
                elif "flipkart." in site_label:
                    try:
                        await page.locator('div[data-id] a[href*="/p/"], a[href*="/p/"]').first.wait_for(
                            state="attached", timeout=4500
                        )
                    except Exception:
                        pass
                search_input = None
            else:
                if "flipkart." in site_label:
                    try:
                        close_btn = page.locator("button.b3wTlE, span._30XB9F, button:has-text('✕')").first
                        if await close_btn.count() > 0 and await close_btn.is_visible():
                            await close_btn.click(timeout=1500)
                            await asyncio.sleep(0.3)
                    except Exception:
                        pass
                    try:
                        await page.locator("input[name='q'], input[title*='Search' i]").first.wait_for(
                            state="visible", timeout=3000
                        )
                    except Exception:
                        pass

                search_selectors: List[str] = []
                if "amazon." in site_label:
                    search_selectors.extend(["input#twotabsearchtextbox", "input[name='field-keywords']"])
                elif "flipkart." in site_label:
                    search_selectors.extend(["input[name='q']", "input[title*='Search' i]"])
                elif "croma." in site_label:
                    search_selectors.extend(["input#searchV2", "input[placeholder*='looking for' i]"])
                search_selectors.extend(
                    [
                        "input[type='search']",
                        "input[placeholder*='Search' i]",
                        "input[aria-label*='Search' i]",
                        "[role='searchbox']",
                    ]
                )

                search_input = None
                for sel in search_selectors:
                    try:
                        loc = page.locator(sel)
                        cnt = await loc.count()
                        if cnt == 0:
                            continue
                        if cnt == 1:
                            try:
                                await loc.first.wait_for(state="visible", timeout=2500)
                            except PlaywrightTimeoutError:
                                pass
                        for idx in range(min(cnt, 4)):
                            cand = loc.nth(idx)
                            if await cand.is_visible():
                                search_input = cand
                                break
                        if search_input is not None:
                            break
                    except Exception:
                        continue

            if search_input is not None:
                try:
                    prev_url = page.url
                    await search_input.fill(search_query, timeout=min(self.action_timeout_ms, 5000))
                    await search_input.press("Enter", no_wait_after=True)
                    try:
                        await page.wait_for_url(lambda u: u != prev_url, timeout=6000)
                    except PlaywrightTimeoutError:
                        pass
                    try:
                        await page.wait_for_load_state("domcontentloaded", timeout=10000)
                    except PlaywrightTimeoutError:
                        pass
                    await asyncio.sleep(2.0)
                except Exception as search_exc:
                    logger.warning(
                        "Homepage search input interaction failed on %s (%s); will try direct search URL fallback.",
                        site_label,
                        search_exc,
                    )

            async def _collect_candidate_links() -> List[Dict[str, str]]:
                try:
                    return await page.evaluate(
                        """() => {
                            const seen = new Set();
                            const els = [
                                ...document.querySelectorAll('div[data-id] a[href*="/p/"], a.k7wcnx[href*="/p/"], div[data-component-type="s-search-result"] a[href*="/dp/"], a[href*="/dp/"], a[href*="/gp/product/"], a[href*="/p/"], a[href*="/product/"]'),
                                ...document.querySelectorAll('a[href]')
                            ];
                            const out = [];
                            for (const a of els) {
                                if (seen.has(a)) continue;
                                seen.add(a);
                                let txt = (a.innerText || a.getAttribute('title') || a.getAttribute('aria-label') || '').trim();
                                const amzCard = a.closest('div[data-component-type="s-search-result"]');
                                if (amzCard) {
                                    const h2Txt = (amzCard.querySelector('h2')?.innerText || '').trim();
                                    const imgAlt = (amzCard.querySelector('img[alt]')?.getAttribute('alt') || '').trim();
                                    if (txt.length < 15) {
                                        txt = (amzCard.innerText || '').trim().slice(0, 280);
                                    } else {
                                        const parts = [h2Txt, txt, imgAlt].filter(Boolean);
                                        txt = parts.join(' ').slice(0, 320);
                                    }
                                } else {
                                    const fkCard = a.closest('div[data-id]');
                                    if (fkCard && txt.length < 15) {
                                        txt = (fkCard.innerText || '').trim().slice(0, 280);
                                    }
                                }
                                out.push({
                                    href: a.href || '',
                                    text: txt
                                });
                                if (out.length >= 200) break;
                            }
                            return out;
                        }"""
                    )
                except Exception:
                    return []

            t_collect = time.perf_counter()
            raw_links = await _collect_candidate_links()

            def _pick_best_product_url(links: List[Dict[str, str]]) -> Optional[str]:
                best_u: Optional[str] = None
                best_sc = -10000
                for link in links or []:
                    href = str(link.get("href") or "").strip()
                    text = re.sub(r"\s+", " ", str(link.get("text") or "").strip())
                    if not href or not is_individual_product_url(href):
                        continue
                    if site_label_from_url(href) != site_label:
                        continue
                    if not record_matches_product_keywords({"title": text, "url": href}, keywords):
                        continue
                    sc = score_product_candidate(text, href, keywords)
                    if sc > best_sc:
                        best_sc = sc
                        best_u = href
                return best_u

            best_url = _pick_best_product_url(raw_links)
            if stage_logs is not None:
                stage_logs.append(
                    f"Search link extraction on {site_label}: {len(raw_links)} link(s) scanned, "
                    f"match={'found' if best_url else 'none'} ({int((time.perf_counter() - t_collect) * 1000)}ms)"
                )

            # Fallback to direct search URL (page 1, then page 2) if homepage search input failed or returned no matching product
            if not best_url and ("flipkart." in site_label or "amazon." in site_label):
                from urllib.parse import quote_plus

                base_search = (
                    f"https://www.amazon.in/s?k={quote_plus(search_query)}"
                    if "amazon." in site_label
                    else f"https://www.flipkart.com/search?q={quote_plus(search_query)}"
                )
                candidate_search_urls = []
                if (page.url or "").rstrip("/") != base_search.rstrip("/"):
                    candidate_search_urls.append(base_search)
                candidate_search_urls.append(f"{base_search}&page=2")

                page1_loaded = "/s?" in current_url.lower() or "/search?" in current_url.lower()
                for search_url_try in candidate_search_urls:
                    t_search_nav = time.perf_counter()
                    try:
                        await self._execute_step_impl(
                            session_id=session_id,
                            step=PlannedStep(
                                step_number=2,
                                action_type="navigate",
                                target_description=search_url_try,
                                expected_outcome=f"Search {site_label} for {search_query}",
                                verification_criteria="Search results loaded",
                            ),
                            approved=True,
                            wait_until="commit",
                            timeout_ms=15000,
                            max_5xx_retries=1,
                        )
                    except BrowserActionError as search_nav_exc:
                        if stage_logs is not None:
                            stage_logs.append(
                                f"Search fallback navigation failed for '{search_url_try}' "
                                f"({int((time.perf_counter() - t_search_nav) * 1000)}ms): {search_nav_exc.message}"
                            )
                        if page1_loaded and "&page=2" in search_url_try:
                            break
                        raise
                    if stage_logs is not None:
                        stage_logs.append(
                            f"Search fallback navigation '{search_url_try}' completed "
                            f"({int((time.perf_counter() - t_search_nav) * 1000)}ms)"
                        )
                    page = handle.page
                    if "amazon." in site_label:
                        try:
                            await page.locator('div[data-component-type="s-search-result"]').first.wait_for(
                                state="attached", timeout=4500
                            )
                        except PlaywrightTimeoutError:
                            pass
                    elif "flipkart." in site_label:
                        try:
                            await page.locator('div[data-id] a[href*="/p/"], a[href*="/p/"]').first.wait_for(
                                state="attached", timeout=4500
                            )
                        except PlaywrightTimeoutError:
                            pass
                    await asyncio.sleep(0.4)
                    try:
                        s_body = (
                            await asyncio.wait_for(
                                page.evaluate(
                                    "() => ((document.title || '') + ' ' + (document.body ? document.body.innerText.slice(0, 600) : '')).toLowerCase()"
                                ),
                                timeout=4.0,
                            )
                            or ""
                        )
                        if any(
                            marker in s_body
                            for marker in (
                                "captcha",
                                "verify you are human",
                                "robot check",
                                "automated access",
                                "click the button below to continue shopping",
                            )
                        ):
                            raise BrowserActionError(
                                f"CAPTCHA / anti-bot challenge detected on {site_label}."
                            )
                    except BrowserActionError:
                        raise
                    except Exception:
                        pass
                    page1_loaded = True
                    raw_links = await _collect_candidate_links()
                    best_url = _pick_best_product_url(raw_links)
                    if best_url:
                        break

            if not best_url:
                raise BrowserActionError(
                    f"No matching individual product page found for '{search_query}' on {site_label}."
                )

            # Verify matching element exists on page and its href is an individual product URL before navigating
            try:
                from urllib.parse import urlparse as _urlparse

                parsed_best = _urlparse(best_url)
                best_path = parsed_best.path or ""
                if best_path:
                    anchor_loc = page.locator(f"a[href*='{best_path}']").first
                    if await anchor_loc.count() == 0:
                        raise BrowserActionError(
                            f"Matched product link '{best_url}' is no longer present on {site_label}."
                        )
                    verified_href = (await anchor_loc.get_attribute("href") or best_url).strip()
                    if verified_href.startswith("/"):
                        from urllib.parse import urljoin

                        verified_href = urljoin(page.url or site_url, verified_href)
                    if not is_individual_product_url(verified_href):
                        raise BrowserActionError(
                            f"Matched link '{verified_href}' is not an individual product URL."
                        )
            except BrowserActionError:
                raise
            except Exception:
                pass

            t_pdp_nav = time.perf_counter()
            nav_res = await self._execute_step_impl(
                session_id=session_id,
                step=PlannedStep(
                    step_number=2,
                    action_type="navigate",
                    target_description=best_url,
                    expected_outcome=f"Open product page on {site_label}",
                    verification_criteria="Product page loaded",
                ),
                approved=True,
                wait_until="commit",
                timeout_ms=15000,
                max_5xx_retries=1,
            )
            if nav_res.status != "completed":
                raise BrowserActionError(
                    nav_res.error_message or f"Failed to open product page on {site_label}."
                )
            if stage_logs is not None:
                stage_logs.append(
                    f"Product-detail page navigation on {site_label} completed "
                    f"({int((time.perf_counter() - t_pdp_nav) * 1000)}ms): {best_url}"
                )
            page = handle.page
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=5000)
            except PlaywrightTimeoutError:
                pass
            await asyncio.sleep(0.3)

        # 2. Extract product fields using site-specific selectors + universal fallbacks with bounded retries
        t_ext = time.perf_counter()
        ext_res = await self._extract_pdp_record_from_page(
            page, site_url=current_url, max_attempts=2
        )
        if stage_logs is not None:
            stage_logs.append(
                f"Product information extraction on {site_label} completed "
                f"({int((time.perf_counter() - t_ext) * 1000)}ms)"
            )
        return ext_res

    async def _extract_pdp_record_from_page(
        self,
        page: Page,
        *,
        site_url: str,
        max_attempts: int = 2,
    ) -> StructuredExtractionResult:
        from app.services.cross_website import (
            is_individual_product_url,
            normalize_price_value,
            site_label_from_url,
        )

        final_url = (page.url or site_url or "").strip()
        site_label = site_label_from_url(final_url or site_url)

        async def _first_text(selectors: List[str], *, allow_hidden_text: bool = False) -> Optional[str]:
            for sel in selectors:
                try:
                    loc = page.locator(sel).first
                    if await loc.count() == 0:
                        continue
                    if sel.startswith("meta"):
                        val = (await loc.get_attribute("content", timeout=2000) or "").strip()
                    else:
                        val = re.sub(r"\s+", " ", (await loc.inner_text(timeout=2000) or "").strip())
                        if not val and (allow_hidden_text or ".a-offscreen" in sel or "[itemprop=" in sel):
                            val = re.sub(r"\s+", " ", (await loc.text_content(timeout=2000) or "").strip())
                    if val:
                        return val
                except Exception:
                    continue
            return None

        title_selectors: List[str] = []
        price_selectors: List[str] = []
        mrp_selectors: List[str] = []
        rating_selectors: List[str] = []
        review_count_selectors: List[str] = []
        avail_selectors: List[str] = []

        if "amazon." in site_label:
            title_selectors.extend(["#productTitle", "h1#title span"])
            price_selectors.extend(
                [
                    "#corePriceDisplay_desktop_feature_div .a-price.priceToPay .a-offscreen",
                    ".a-price.priceToPay .a-offscreen",
                    "#corePriceDisplay_desktop_feature_div .a-price .a-offscreen",
                    "#priceblock_ourprice",
                    "#priceblock_dealprice",
                    ".a-price .a-offscreen",
                    "#corePriceDisplay_desktop_feature_div .a-price-whole",
                    ".a-price-whole",
                ]
            )
            mrp_selectors.extend(
                [
                    "#corePriceDisplay_desktop_feature_div .basisPrice .a-offscreen",
                    ".basisPrice .a-offscreen",
                    ".a-price.a-text-price .a-offscreen",
                    "span[data-a-strike='true'] .a-offscreen",
                ]
            )
            rating_selectors.extend(
                [
                    "#acrPopover [data-hook='rating-out-of-text']",
                    "span[data-hook='rating-out-of-text']",
                    "#acrPopover .a-icon-alt",
                ]
            )
            review_count_selectors.extend(
                [
                    "#acrCustomerReviewText",
                    "span[data-hook='total-review-count']",
                ]
            )
            avail_selectors.extend(["#availability span", "#availability"])
        elif "flipkart." in site_label:
            title_selectors.extend(["h1", "span.VU-ZEz", "span.B_NuCI", "h1._6EBuvT"])
            price_selectors.extend(
                [
                    "div.v1zwn21n.v1zwn20._1psv1zeb9._1psv1ze0",
                    "div.v1zwn21n.v1zwn20",
                    "div.Nx9bqj.CxhGGd",
                    "div.Nx9bqj",
                    "div._30jeq3._16Jk6d",
                    "div._30jeq3",
                ]
            )
            mrp_selectors.extend(
                [
                    "div.yRaY8j.A6\\+E6v",
                    "div.yRaY8j",
                    "div._3I9_wc._2p6lqe",
                    "div._3I9_wc",
                    "div.v1zwn21o.v1zwn29._1psv1zeb9._1psv1ze0",
                    "div.v1zwn21n.v1zwn2a._1psv1zeb9._1psv1ze0._1psv1ze2c",
                ]
            )
            rating_selectors.extend(
                [
                    "div.XQDdHH",
                    "div._3LWZlK",
                    "div.v1zwn21n.v1zwn2a._1psv1zeb9._1psv1ze0._1psv1zei3",
                    "div.v1zwn21n.v1zwn2b._1psv1zeb9._1psv1ze0._1psv1zei3",
                ]
            )
            review_count_selectors.extend(["span.Wphh3N", "span._2_R_DZ"])
            avail_selectors.extend(["div.Z8JjpR", "div._16FRp0", "button._2KpZ6l._2U9uOA"])
        elif "croma." in site_label:
            title_selectors.extend(["h1.pd-title", "h1[data-testid='product-title']"])
            price_selectors.extend(
                [
                    "span#pdp-product-price",
                    "span.amount[data-testid='new-price']",
                    "span.amount",
                    "[data-testid='price']",
                ]
            )
            mrp_selectors.extend([".old-price", "#old-price"])
            rating_selectors.extend(["span.cp-rating", "[data-testid='rating']"])
            review_count_selectors.extend(["span.cp-review-count", "[data-testid='review-count']"])
            avail_selectors.extend([".stock-status", "[data-testid='availability']"])

        title_selectors.extend(["h1", "[itemprop='name']", "meta[property='og:title']"])
        price_selectors.extend(["[itemprop='price']", "[data-testid*='price' i]", "[class*='price' i]"])
        rating_selectors.extend(["[itemprop='ratingValue']", "[aria-label*='out of 5' i]", "[class*='rating' i]"])
        review_count_selectors.extend(["[itemprop='reviewCount']"])
        avail_selectors.extend(["[itemprop='availability']", "#availability", "[class*='stock' i]"])

        title: Optional[str] = None
        raw_price: Optional[str] = None
        raw_mrp: Optional[str] = None
        rating: Optional[str] = None
        review_count: Optional[str] = None
        availability: Optional[str] = None

        for attempt in range(max_attempts):
            title = await _first_text(title_selectors)
            raw_price = None
            for p_sel in price_selectors:
                cand = await _first_text([p_sel], allow_hidden_text=(".a-offscreen" in p_sel or "[itemprop=" in p_sel))
                if cand:
                    cand_clean = cand.rstrip(".").strip()
                    if ".a-price-whole" in p_sel and cand_clean and not any(sym in cand_clean for sym in ("₹", "$", "€", "Rs")):
                        cand_clean = f"₹{cand_clean}"
                    if normalize_price_value(cand_clean) is not None:
                        raw_price = cand_clean
                        break

            # Visible currency DOM fallback if site-specific & generic CSS selectors missed
            if raw_price is None:
                try:
                    visible_prices = await page.evaluate(
                        """() => {
                            const out = [];
                            const rx = /^(?:₹|Rs\\.?|\\$|€)\\s*[0-9,]+(?:\\.\\d{1,2})?$/i;
                            const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT);
                            let node;
                            while ((node = walker.nextNode()) && out.length < 10) {
                                if (node.children.length !== 0) continue;
                                const txt = (node.innerText || '').trim();
                                if (!rx.test(txt)) continue;
                                const style = window.getComputedStyle(node);
                                if (style.textDecorationLine && style.textDecorationLine.includes('line-through')) continue;
                                const rect = node.getBoundingClientRect();
                                if (rect.width > 0 && rect.height > 0 && rect.top >= 0 && rect.top < 900) {
                                    out.push(txt);
                                }
                            }
                            return out;
                        }"""
                    )
                    for vp in visible_prices or []:
                        if normalize_price_value(vp) is not None:
                            raw_price = vp.strip()
                            break
                except Exception:
                    pass

            raw_mrp = None
            from app.services.dom_intelligence import parse_price_and_currency as _parse_p

            sell_num_s, _ = _parse_p(raw_price or "")
            sell_num = float(sell_num_s) if sell_num_s else 0.0
            for m_sel in mrp_selectors:
                m_cand = await _first_text([m_sel], allow_hidden_text=(".a-offscreen" in m_sel))
                if m_cand and normalize_price_value(m_cand) is not None:
                    m_num_s, _ = _parse_p(m_cand)
                    m_num = float(m_num_s) if m_num_s else 0.0
                    if m_num > sell_num:
                        raw_mrp = m_cand.strip()
                        break
            if raw_mrp is None:
                try:
                    strike_prices = await page.evaluate(
                        """() => {
                            const out = [];
                            const rx = /^(?:₹|Rs\\.?|\\$|€)\\s*[0-9,]+(?:\\.\\d{1,2})?$/i;
                            const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT);
                            let node;
                            while ((node = walker.nextNode()) && out.length < 5) {
                                if (node.children.length !== 0) continue;
                                const txt = (node.innerText || '').trim();
                                if (!rx.test(txt)) continue;
                                const style = window.getComputedStyle(node);
                                if (!style.textDecorationLine || !style.textDecorationLine.includes('line-through')) continue;
                                const rect = node.getBoundingClientRect();
                                if (rect.width > 0 && rect.height > 0 && rect.top >= 0 && rect.top < 900) {
                                    out.push(txt);
                                }
                            }
                            return out;
                        }"""
                    )
                    for sp in strike_prices or []:
                        if normalize_price_value(sp) is not None and sp.strip() != raw_price:
                            raw_mrp = sp.strip()
                            break
                except Exception:
                    pass

            rating = await _first_text(rating_selectors, allow_hidden_text=True)
            review_count = await _first_text(review_count_selectors, allow_hidden_text=True)
            availability = await _first_text(avail_selectors)

            # Flipkart / Amazon visible text fallbacks for review count & availability
            if not review_count or not availability:
                try:
                    pdp_meta = await page.evaluate(
                        """() => {
                            const txt = (document.body && document.body.innerText) ? document.body.innerText.slice(0, 6000) : '';
                            const fkRev = txt.match(/([0-9,]+)\\s+Ratings?\\s*&\\s*([0-9,]+)\\s+Reviews?/i);
                            const unavail = /\\b(Currently unavailable|Sold Out|Out of [Ss]tock)\\b/i.test(txt);
                            const buyBtn = Array.from(document.querySelectorAll('button, input[type="submit"]')).some(
                                el => /\\b(Add to [Cc]art|Buy [Nn]ow)\\b/i.test((el.innerText || el.value || '').trim())
                            );
                            return {
                                fkReviews: fkRev ? `${fkRev[1]} Ratings & ${fkRev[2]} Reviews` : null,
                                unavail,
                                buyBtn
                            };
                        }"""
                    )
                    if not review_count and pdp_meta.get("fkReviews"):
                        review_count = pdp_meta["fkReviews"]
                    if not availability:
                        if pdp_meta.get("unavail"):
                            availability = "Out of stock"
                        elif pdp_meta.get("buyBtn"):
                            availability = "In stock"
                except Exception:
                    pass

            if title and raw_price is not None:
                break
            if attempt < max_attempts - 1:
                await asyncio.sleep(1.0)

        final_url = (page.url or site_url or "").strip()
        if not title:
            try:
                body_head = (
                    await page.evaluate(
                        "() => ((document.title || '') + ' ' + (document.body ? document.body.innerText.slice(0, 800) : '')).toLowerCase()"
                    )
                    or ""
                )
                if any(
                    marker in body_head
                    for marker in (
                        "captcha",
                        "verify you are human",
                        "robot check",
                        "automated access",
                        "click the button below to continue shopping",
                    )
                ):
                    raise BrowserActionError(
                        f"CAPTCHA / anti-bot challenge detected on {site_label}."
                    )
            except BrowserActionError:
                raise
            except Exception:
                pass

        if not title or not is_individual_product_url(final_url):
            raise BrowserActionError(
                f"Could not extract a valid individual product record from {site_label}."
            )

        record: Dict[str, Any] = {
            "title": title,
            "price": raw_price,
            "mrp": raw_mrp,
            "rating": rating,
            "review_count": review_count,
            "availability": availability,
            "url": final_url,
        }
        return StructuredExtractionResult(
            type="product",
            records=[record],
            total_extracted=1,
        )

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
