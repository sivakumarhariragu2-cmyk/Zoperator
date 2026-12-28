import asyncio
from pathlib import Path
import sys
from typing import AsyncIterator

from fastapi.testclient import TestClient
import pytest

from app.schemas.plan import PlannedStep, TaskExecutionPlan
from app.services.browser_engine import (
    BrowserActionError,
    BrowserCrashError,
    BrowserSessionNotFoundError,
    BrowserTimeoutError,
    PlaywrightBrowserEngine,
    get_browser_engine,
    requires_human_approval,
)

SAMPLE_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Z-Operator Local Test Page</title>
  <style>
    body { height: 2200px; font-family: sans-serif; }
    #footer-anchor { margin-top: 1500px; }
  </style>
</head>
<body>
  <h1 id="main-heading">Operator Test Console</h1>
  <label for="search-input">Query</label>
  <input id="search-input" type="text" placeholder="Enter query" />
  <button id="submit-btn" type="button" onclick="document.getElementById('status').textContent = 'Submitted: ' + document.getElementById('search-input').value;">
    Run Query
  </button>
  <div id="status">Idle</div>
  <ul id="items">
    <li class="item">Alpha Item</li>
    <li class="item">Beta Item</li>
  </ul>
  <div id="footer-anchor">Bottom Section</div>
</body>
</html>
"""


@pytest.fixture()
def local_html_url(tmp_path: Path) -> str:
    html_file = tmp_path / "test_page.html"
    html_file.write_text(SAMPLE_HTML, encoding="utf-8")
    return html_file.as_uri()


def _make_plan(steps: list[PlannedStep]) -> TaskExecutionPlan:
    return TaskExecutionPlan(
        task_objective="Local browser execution verification",
        ordered_steps=steps,
        verification_criteria=["All steps completed without error"],
    )


def test_supported_actions_against_local_html(local_html_url: str) -> None:
    async def _run() -> None:
        engine = PlaywrightBrowserEngine(
            headless=True,
            navigation_timeout_ms=10000,
            action_timeout_ms=4000,
        )
        try:
            session = await engine.create_session(label="Local HTML Test")
            assert session.status == "active"

            plan = _make_plan(
                [
                    PlannedStep(
                        step_number=1,
                        action_type="navigate",
                        target_description=local_html_url,
                        expected_outcome="Local page loads",
                        verification_criteria="Title matches",
                    ),
                    PlannedStep(
                        step_number=2,
                        action_type="type",
                        target_description="#search-input",
                        input_value="emerald",
                        expected_outcome="Input populated",
                        verification_criteria="Value is emerald",
                    ),
                    PlannedStep(
                        step_number=3,
                        action_type="click",
                        target_description="#submit-btn",
                        expected_outcome="Status updates",
                        verification_criteria="Status shows Submitted: emerald",
                    ),
                    PlannedStep(
                        step_number=4,
                        action_type="extract",
                        target_description="#status",
                        expected_outcome="Extracted status text",
                        verification_criteria="Contains Submitted: emerald",
                    ),
                    PlannedStep(
                        step_number=5,
                        action_type="scroll",
                        target_description="#footer-anchor",
                        expected_outcome="Scrolled to footer",
                        verification_criteria="Footer visible",
                    ),
                    PlannedStep(
                        step_number=6,
                        action_type="verify",
                        target_description="#footer-anchor",
                        expected_outcome="Footer anchor visible",
                        verification_criteria="Footer element is visible",
                    ),
                ]
            )

            result = await engine.execute_plan(session.id, plan)
            assert result.status == "completed"
            assert result.awaiting_approval is False
            assert len(result.step_results) == 6
            assert all(s.status == "completed" for s in result.step_results)
            assert result.step_results[3].extracted_data == ["Submitted: emerald"]
            assert result.step_results[0].page_title == "Z-Operator Local Test Page"
        finally:
            await engine.close_all()

    asyncio.run(_run())


def test_missing_element_fails_and_never_reports_success(local_html_url: str) -> None:
    async def _run() -> None:
        engine = PlaywrightBrowserEngine(headless=True, action_timeout_ms=1000)
        try:
            session = await engine.create_session()
            plan = _make_plan(
                [
                    PlannedStep(
                        step_number=1,
                        action_type="navigate",
                        target_description=local_html_url,
                        expected_outcome="Page loads",
                        verification_criteria="Loaded",
                    ),
                    PlannedStep(
                        step_number=2,
                        action_type="click",
                        target_description="#does-not-exist",
                        expected_outcome="Should fail",
                        verification_criteria="N/A",
                    ),
                ]
            )
            result = await engine.execute_plan(session.id, plan)
            assert result.status == "failed"
            assert result.error_message is not None
            assert result.step_results[-1].status == "failed"
        finally:
            await engine.close_all()

    asyncio.run(_run())


def test_navigation_and_action_timeouts_and_crash_handling(local_html_url: str) -> None:
    async def _run() -> None:
        engine = PlaywrightBrowserEngine(
            headless=True,
            navigation_timeout_ms=1000,
            action_timeout_ms=250,
        )
        try:
            session = await engine.create_session()
            await engine.execute_step(
                session.id,
                PlannedStep(
                    step_number=1,
                    action_type="navigate",
                    target_description=local_html_url,
                    expected_outcome="Loaded",
                    verification_criteria="Loaded",
                ),
            )

            # Force a hidden element to trigger Playwright wait_for timeout
            await session.page.evaluate(
                "document.getElementById('status').style.display = 'none';"
            )
            with pytest.raises(BrowserTimeoutError):
                await engine.execute_step(
                    session.id,
                    PlannedStep(
                        step_number=2,
                        action_type="verify",
                        target_description="#status",
                        expected_outcome="Visible",
                        verification_criteria="Visible",
                    ),
                )

            # Simulate unexpected page close / crash
            await session.page.close()
            with pytest.raises(BrowserCrashError):
                await engine.execute_step(
                    session.id,
                    PlannedStep(
                        step_number=3,
                        action_type="scroll",
                        target_description="down",
                        expected_outcome="Scrolled",
                        verification_criteria="Scrolled",
                    ),
                )
        finally:
            await engine.close_all()

    asyncio.run(_run())


def test_human_approval_gate_blocks_sensitive_action_until_approved(
    local_html_url: str,
) -> None:
    sensitive_step = PlannedStep(
        step_number=2,
        action_type="click",
        target_description="#submit-btn",
        expected_outcome="Submit payment checkout form",
        verification_criteria="Payment submitted",
    )
    assert requires_human_approval(sensitive_step) is not None

    async def _run() -> None:
        engine = PlaywrightBrowserEngine(headless=True)
        try:
            session = await engine.create_session()
            plan = _make_plan(
                [
                    PlannedStep(
                        step_number=1,
                        action_type="navigate",
                        target_description=local_html_url,
                        expected_outcome="Page loads",
                        verification_criteria="Loaded",
                    ),
                    sensitive_step,
                ]
            )

            # Without approval: must pause and NOT execute step 2
            paused = await engine.execute_plan(session.id, plan)
            assert paused.status == "awaiting_approval"
            assert paused.awaiting_approval is True
            assert paused.pending_approval_step == 2
            assert paused.step_results[1].status == "awaiting_approval"

            # With explicit human approval: step 2 proceeds
            completed = await engine.execute_plan(
                session.id, plan, approved_steps={2}
            )
            assert completed.status == "completed"
            assert completed.awaiting_approval is False
            assert completed.step_results[1].status == "completed"
        finally:
            await engine.close_all()

    asyncio.run(_run())


def test_session_lifecycle_and_task_execute_api(
    client: TestClient, local_html_url: str
) -> None:
    # 1. Start session via API
    start_resp = client.post(
        "/api/sessions",
        json={"label": "Integration Browser", "headless": True},
    )
    assert start_resp.status_code == 201
    session_data = start_resp.json()
    session_id = session_data["id"]
    assert session_data["status"] == "active"

    # 2. Inspect session via API
    inspect_resp = client.get(f"/api/sessions/{session_id}")
    assert inspect_resp.status_code == 200
    assert inspect_resp.json()["id"] == session_id

    # 3. Create task and execute it in the active session
    create_task_resp = client.post(
        "/api/tasks",
        json={"prompt": "Extract items from local HTML page", "mode": "autonomous"},
    )
    assert create_task_resp.status_code == 201
    task_id = create_task_resp.json()["id"]

    exec_resp = client.post(
        f"/api/tasks/{task_id}/execute",
        json={
            "session_id": session_id,
            "plan": {
                "task_objective": "Open local HTML and extract list items",
                "ordered_steps": [
                    {
                        "step_number": 1,
                        "action_type": "navigate",
                        "target_description": local_html_url,
                        "expected_outcome": "Loaded",
                        "verification_criteria": "Loaded",
                    },
                    {
                        "step_number": 2,
                        "action_type": "extract",
                        "target_description": "#items .item",
                        "expected_outcome": "Two items extracted",
                        "verification_criteria": "Alpha and Beta present",
                    },
                ],
                "verification_criteria": ["Items extracted"],
            },
        },
    )
    assert exec_resp.status_code == 200
    executed = exec_resp.json()
    assert executed["status"] == "completed"
    assert len(executed["steps"]) == 2
    assert "Alpha Item" in (executed["steps"][1]["note"] or "")

    # 4. Stop session via API
    stop_resp = client.post(f"/api/sessions/{session_id}/stop")
    assert stop_resp.status_code == 200
    assert stop_resp.json()["status"] == "terminated"

    # Ensure engine cleaned up
    with pytest.raises(BrowserSessionNotFoundError):
        get_browser_engine().get_session(session_id)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows SelectorEventLoop test")
def test_browser_engine_runs_on_windows_selector_event_loop(local_html_url: str) -> None:
    """Regression: PlaywrightBrowserEngine must work when uvicorn --reload uses SelectorEventLoop."""
    loop = asyncio.SelectorEventLoop()

    async def _run() -> None:
        engine = PlaywrightBrowserEngine(headless=True)
        try:
            session = await engine.create_session(label="SelectorLoop Test")
            res = await engine.execute_step(
                session.id,
                PlannedStep(
                    step_number=1,
                    action_type="navigate",
                    target_description=local_html_url,
                    expected_outcome="Loaded",
                    verification_criteria="Loaded",
                ),
            )
            assert res.status == "completed"
        finally:
            await engine.close_all()

    try:
        loop.run_until_complete(_run())
    finally:
        loop.close()


def _make_mocked_nav_engine(
    statuses: list[int],
    body_snippet: str = "service temporarily unavailable",
):
    """Build a PlaywrightBrowserEngine with a mocked session/page for HTTP 503 retry tests."""
    from types import SimpleNamespace
    from app.services.browser_engine import BrowserSessionHandle

    goto_calls: list[str] = []

    class _FakeLocator:
        @property
        def first(self):
            return self

        async def count(self) -> int:
            return 1

    class _FakePage:
        url = "https://www.amazon.in/s?k=test"

        def is_closed(self) -> bool:
            return False

        async def goto(self, url: str, **_kw):
            idx = min(len(goto_calls), len(statuses) - 1)
            goto_calls.append(url)
            return SimpleNamespace(status=statuses[idx])

        async def evaluate(self, _script: str):
            return body_snippet

        async def title(self) -> str:
            return "Amazon.in"

        async def wait_for_load_state(self, *_a, **_kw) -> None:
            return None

        def locator(self, _sel: str):
            return _FakeLocator()

    engine = PlaywrightBrowserEngine(headless=True)
    handle = BrowserSessionHandle(
        id="sess-mock-503",
        label="Mock503",
        engine="playwright",
        status="active",
        headless=True,
        viewport="1280x800",
        context=SimpleNamespace(),
        page=_FakePage(),
    )
    engine._sessions[handle.id] = handle
    return engine, handle.id, goto_calls


def test_transient_http_503_recovers_on_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.services.browser_engine as be_mod

    sleep_calls: list[float] = []

    async def _fast_sleep(delay: float) -> None:
        sleep_calls.append(delay)

    monkeypatch.setattr(be_mod.asyncio, "sleep", _fast_sleep)
    engine, sid, goto_calls = _make_mocked_nav_engine([503, 200])

    step = PlannedStep(
        step_number=1,
        action_type="navigate",
        target_description="https://www.amazon.in/s?k=test",
        expected_outcome="Search page loads",
        verification_criteria="Loaded",
    )
    res = asyncio.run(engine._execute_step_impl(sid, step, approved=True))
    assert res.status == "completed"
    assert len(goto_calls) == 2
    assert sleep_calls == [1.5]
    assert any("Recovered from transient HTTP 503" in n for n in res.recovery_notes)


def test_persistent_http_503_stops_after_two_retries_and_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.services.browser_engine as be_mod
    from app.services.browser_engine import BrowserActionError

    sleep_calls: list[float] = []

    async def _fast_sleep(delay: float) -> None:
        sleep_calls.append(delay)

    monkeypatch.setattr(be_mod.asyncio, "sleep", _fast_sleep)
    engine, sid, goto_calls = _make_mocked_nav_engine([503, 503, 503])

    step = PlannedStep(
        step_number=1,
        action_type="navigate",
        target_description="https://www.amazon.in/s?k=test",
        expected_outcome="Search page loads",
        verification_criteria="Loaded",
    )
    with pytest.raises(BrowserActionError, match="returned HTTP 503"):
        asyncio.run(engine._execute_step_impl(sid, step, approved=True))

    assert len(goto_calls) == 3  # 1 initial + 2 retries
    assert sleep_calls == [1.5, 3.0]


def test_http_503_with_captcha_skips_retry_immediately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.services.browser_engine as be_mod
    from app.services.browser_engine import BrowserActionError

    sleep_calls: list[float] = []

    async def _fast_sleep(delay: float) -> None:
        sleep_calls.append(delay)

    monkeypatch.setattr(be_mod.asyncio, "sleep", _fast_sleep)
    engine, sid, goto_calls = _make_mocked_nav_engine(
        [503, 200],
        body_snippet="robot check: enter the characters you see below captcha",
    )

    step = PlannedStep(
        step_number=1,
        action_type="navigate",
        target_description="https://www.amazon.in/s?k=test",
        expected_outcome="Search page loads",
        verification_criteria="Loaded",
    )
    with pytest.raises(BrowserActionError, match="CAPTCHA / anti-bot challenge detected"):
        asyncio.run(engine._execute_step_impl(sid, step, approved=True))

    assert len(goto_calls) == 1  # No retries attempted
    assert sleep_calls == []


def test_linux_browser_launch_uses_chromium_and_never_msedge(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import shutil
    from types import SimpleNamespace
    from playwright.async_api import Error as PlaywrightError
    import app.services.browser_engine as be_mod
    from app.services.browser_engine import BrowserCrashError

    launch_calls: list[dict] = []

    class _FakeChromium:
        executable_path = "/root/.cache/ms-playwright/chromium/chrome"

        async def launch(self, **kwargs):
            launch_calls.append(kwargs)
            return SimpleNamespace(is_connected=lambda: True, close=lambda: None)

    class _FakePW:
        chromium = _FakeChromium()

        async def stop(self):
            return None

    class _FakeStart:
        async def start(self):
            return _FakePW()

    monkeypatch.setattr(be_mod.sys, "platform", "linux")
    monkeypatch.setattr(be_mod, "async_playwright", lambda: _FakeStart())
    monkeypatch.setattr(be_mod.os.path, "exists", lambda _p: True)

    engine = PlaywrightBrowserEngine(headless=True)
    asyncio.run(engine._start_impl())
    assert len(launch_calls) == 1
    assert "channel" not in launch_calls[0]
    assert "--no-sandbox" in launch_calls[0]["args"]
    assert "--disable-dev-shm-usage" in launch_calls[0]["args"]

    # Cache discovery via PLAYWRIGHT_BROWSERS_PATH when bundled_path does not exist
    launch_calls.clear()
    pw_cache = tmp_path / "ms-playwright"
    shell_bin = pw_cache / "chromium_headless_shell-1260" / "chrome-linux" / "headless_shell"
    shell_bin.parent.mkdir(parents=True)
    shell_bin.write_text("", encoding="utf-8")
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(pw_cache))
    monkeypatch.setattr(be_mod.os.path, "exists", lambda _p: False)

    engine_cache = PlaywrightBrowserEngine(headless=True)
    asyncio.run(engine_cache._start_impl())
    assert len(launch_calls) == 1
    assert launch_calls[0]["executable_path"] == str(shell_bin)

    # Shared-library failure must be reported separately from missing-executable error
    class _LibFailChromium:
        executable_path = "/root/.cache/ms-playwright/chromium/chrome"

        async def launch(self, **kwargs):
            raise PlaywrightError("error while loading shared libraries: libnss3.so")

    class _LibFailPW:
        chromium = _LibFailChromium()

    class _LibFailStart:
        async def start(self):
            return _LibFailPW()

    monkeypatch.setattr(be_mod, "async_playwright", lambda: _LibFailStart())
    monkeypatch.setattr(be_mod.os.path, "exists", lambda _p: True)
    engine_lib = PlaywrightBrowserEngine(headless=True)
    with pytest.raises(BrowserCrashError, match="Linux shared libraries are missing"):
        asyncio.run(engine_lib._start_impl())

    # Missing Playwright Chromium on Linux must raise actionable PLAYWRIGHT_BROWSERS_PATH=0 error, never try msedge
    monkeypatch.setattr(be_mod, "async_playwright", lambda: _FakeStart())
    monkeypatch.setattr(be_mod.os.path, "exists", lambda _p: False)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "missing-cache"))
    monkeypatch.setattr(
        be_mod.PlaywrightBrowserEngine,
        "_find_linux_chromium_executable",
        staticmethod(lambda _b, _h: None),
    )
    monkeypatch.setattr(shutil, "which", lambda _name: None)

    engine2 = PlaywrightBrowserEngine(headless=True)
    with pytest.raises(BrowserCrashError, match="PLAYWRIGHT_BROWSERS_PATH=0"):
        asyncio.run(engine2._start_impl())
