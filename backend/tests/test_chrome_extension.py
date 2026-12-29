import asyncio
import json
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api.routes.tasks import get_task_orchestrator
from app.main import app
from app.models.task import Task
from app.schemas.plan import PlannedStep, TaskExecutionPlan
from app.services.extension_bridge import ExtensionBridge, get_extension_bridge
from app.services.task_orchestrator import TaskOrchestrator


def test_extension_pairing_heartbeat_and_disconnect(client: TestClient) -> None:
    bridge = ExtensionBridge()
    app.dependency_overrides[get_extension_bridge] = lambda: bridge
    try:
        # Initially disconnected
        st0 = client.get("/api/extension/status")
        assert st0.status_code == 200
        assert st0.json()["connected"] is False

        # Start pairing
        p_start = client.post("/api/extension/pair/start")
        assert p_start.status_code == 200
        code = p_start.json()["pairingCode"]
        assert len(code) == 6

        # Wrong code fails
        bad = client.post("/api/extension/pair/complete", json={"pairing_code": "WRONG1"})
        assert bad.status_code == 400

        # Valid code pairs and issues signed token
        p_ok = client.post(
            "/api/extension/pair/complete",
            json={
                "pairing_code": code,
                "extension_version": "1.0.0",
                "browser_name": "Chrome",
                "active_tab_url": "https://www.amazon.in/",
                "active_tab_title": "Amazon.in",
            },
        )
        assert p_ok.status_code == 200
        token = p_ok.json()["extensionToken"]

        # Pairing code is single-use
        reuse = client.post("/api/extension/pair/complete", json={"pairing_code": code})
        assert reuse.status_code == 400

        # Heartbeat updates active tab
        hb = client.post(
            "/api/extension/heartbeat",
            json={"active_tab_url": "https://www.amazon.in/s?k=shoes", "active_tab_title": "Amazon.in : shoes"},
            headers={"X-Extension-Token": token},
        )
        assert hb.status_code == 200
        assert hb.json()["connected"] is True
        assert hb.json()["activeTabUrl"] == "https://www.amazon.in/s?k=shoes"

        # Missing token rejected
        unauth = client.get("/api/extension/commands/next")
        assert unauth.status_code == 401

        # Disconnect
        disc = client.post("/api/extension/disconnect", headers={"X-Extension-Token": token})
        assert disc.status_code == 200
        assert disc.json()["connected"] is False
    finally:
        app.dependency_overrides.pop(get_extension_bridge, None)


def test_chrome_extension_amazon_extraction_url_verification_and_login_resume(
    client: TestClient, db_session: Session
) -> None:
    bridge = ExtensionBridge()
    pair = bridge.start_pairing()
    paired = bridge.complete_pairing(
        pair["pairing_code"],
        active_tab_url="https://www.amazon.in/",
        active_tab_title="Amazon.in",
    )
    ext_id = paired["extension_id"]

    # 1. Create task with chrome_extension engine
    create_resp = client.post(
        "/api/tasks",
        json={
            "prompt": "Open https://www.amazon.in/, search for shoes, and extract 5 products",
            "mode": "autonomous",
            "browser_engine": "chrome_extension",
        },
    )
    assert create_resp.status_code == 201
    task_id = create_resp.json()["id"]
    assert create_resp.json()["browserEngine"] == "chrome_extension"

    # Pre-populate deterministic plan via orchestrator AI mock
    fake_ai = MagicMock()
    fake_ai.plan_task = AsyncMock(
        return_value=TaskExecutionPlan(
            task_objective="Search shoes on Amazon.in and extract 5 products",
            ordered_steps=[
                PlannedStep(
                    step_number=1,
                    action_type="navigate",
                    target_description="https://www.amazon.in/",
                    expected_outcome="Open Amazon India",
                    verification_criteria="Amazon loaded",
                ),
                PlannedStep(
                    step_number=2,
                    action_type="type",
                    target_description="search box",
                    input_value="shoes",
                    expected_outcome="Search shoes",
                    verification_criteria="Results loaded",
                ),
                PlannedStep(
                    step_number=3,
                    action_type="extract",
                    target_description="s-search-result",
                    expected_outcome="Extract 5 shoes",
                    verification_criteria="5 products extracted",
                ),
            ],
            verification_criteria=["5 verified shoe products extracted"],
            provider="gemini",
        )
    )

    orch = TaskOrchestrator(
        ai_router=fake_ai,
        browser_engine=MagicMock(),
        extension_bridge=bridge,
    )

    # Mock dispatch_command to simulate extension polling & responding:
    # First run: step 1 navigate completes, step 2 hits login_required
    # Second check_auth: fails once, then succeeds -> resumes step 2 & step 3!
    real_urls = [
        f"https://www.amazon.in/Shoe-{i}/dp/B0TEST000{i}" for i in range(1, 6)
    ]
    hallucinated_url = "https://www.amazon.in/Fake/dp/B0FAKE9999"

    calls: List[str] = []
    auth_checks = {"count": 0}

    async def _fake_dispatch(
        task_id: str,
        step_number: int,
        action: str,
        target: str = "",
        value: str | None = None,
        expected_outcome: str = "",
        user_id: str | None = None,
        timeout_seconds: float = 45.0,
    ) -> Any:
        from app.schemas.extension import ExtensionCommandResultRequest

        calls.append(f"{step_number}:{action}")
        if action == "navigate":
            return ExtensionCommandResultRequest(
                status="completed",
                current_url="https://www.amazon.in/",
                page_title="Amazon.in",
            )
        if action == "type" and calls.count("2:type") == 1:
            return ExtensionCommandResultRequest(
                status="login_required",
                current_url="https://www.amazon.in/ap/signin",
                login_reason="Login Required: please sign in directly in Chrome.",
            )
        if action == "check_auth":
            auth_checks["count"] += 1
            if auth_checks["count"] == 1:
                return ExtensionCommandResultRequest(
                    status="login_required",
                    authenticated=False,
                    current_url="https://www.amazon.in/ap/signin",
                    login_reason="Still on sign-in page",
                )
            return ExtensionCommandResultRequest(
                status="completed",
                authenticated=True,
                current_url="https://www.amazon.in/",
            )
        if action == "type":
            return ExtensionCommandResultRequest(
                status="completed",
                current_url="https://www.amazon.in/s?k=shoes",
                page_title="Amazon.in : shoes",
            )
        if action == "extract":
            # Put an unverified URL first so it is explicitly checked and rejected before reaching limit=5
            records = [
                {
                    "asin": "B0FAKE9999",
                    "product_name": "Hallucinated Shoe",
                    "current_price": "₹999",
                    "rating": "5.0",
                    "review_count": "1",
                    "product_url": hallucinated_url,
                    "availability": "In Stock",
                }
            ]
            records.extend(
                [
                    {
                        "asin": f"B0TEST000{i}",
                        "product_name": f"Running Shoe {i}",
                        "current_price": f"₹{500 + i * 100}",
                        "rating": "4.2 out of 5 stars",
                        "review_count": "(1.2K)",
                        "product_url": real_urls[i - 1],
                        "availability": "NOT FOUND",
                    }
                    for i in range(1, 6)
                ]
            )
            return ExtensionCommandResultRequest(
                status="completed",
                current_url="https://www.amazon.in/s?k=shoes",
                page_title="Amazon.in : shoes",
                record_type="product",
                dom_hrefs=real_urls,
                extracted_data=records,
            )
        return ExtensionCommandResultRequest(status="completed")

    bridge.dispatch_command = _fake_dispatch  # type: ignore[method-assign]
    app.dependency_overrides[get_task_orchestrator] = lambda: orch
    try:
        # Run 1 -> pauses for login on step 2
        r1 = client.post(f"/api/tasks/{task_id}/run")
        assert r1.status_code == 200
        assert r1.json()["status"] == "login_required"
        assert r1.json()["pendingApprovalStep"] == 2

        # Auth check 1 -> still not logged in
        a1 = client.post(f"/api/tasks/{task_id}/auth-status")
        assert a1.status_code == 200
        assert a1.json()["authenticated"] is False
        assert a1.json()["resumed"] is False
        assert a1.json()["task"]["status"] == "login_required"

        # Auth check 2 -> authenticated -> auto-resumes same task_id from step 2 and completes!
        a2 = client.post(f"/api/tasks/{task_id}/auth-status")
        assert a2.status_code == 200
        assert a2.json()["authenticated"] is True
        assert a2.json()["resumed"] is True
        final_task = a2.json()["task"]
        assert final_task["id"] == task_id
        assert final_task["status"] == "completed"
        sr = final_task["structuredResults"]
        assert sr["totalExtracted"] == 5
        assert all(r["url_verified_in_dom"] is True for r in sr["records"])
        assert all(r["product_url"] in real_urls for r in sr["records"])
        assert any("Rejected 1 unverified" in w for w in sr["warnings"])
    finally:
        app.dependency_overrides.pop(get_task_orchestrator, None)


def test_chrome_extension_sensitive_action_approval_and_disconnected_error(
    client: TestClient, db_session: Session
) -> None:
    bridge = ExtensionBridge()
    orch = TaskOrchestrator(
        ai_router=MagicMock(),
        browser_engine=MagicMock(),
        extension_bridge=bridge,
    )

    # 1. Disconnected extension fails cleanly
    t_disc = Task(
        prompt="Open amazon.in",
        mode="autonomous",
        browser_engine="chrome_extension",
        status="queued",
    )
    db_session.add(t_disc)
    db_session.commit()
    db_session.refresh(t_disc)

    app.dependency_overrides[get_task_orchestrator] = lambda: orch
    try:
        r_disc = client.post(f"/api/tasks/{t_disc.id}/run")
        assert r_disc.status_code == 200
        assert r_disc.json()["status"] == "failed"
        assert "not connected" in (r_disc.json()["errorMessage"] or "").lower()

        # 2. Sensitive purchase/payment step requires human approval
        pair = bridge.start_pairing()
        bridge.complete_pairing(pair["pairing_code"], active_tab_url="https://www.amazon.in/")
        t_pay = Task(
            prompt="Proceed to checkout and place order",
            mode="autonomous",
            browser_engine="chrome_extension",
            status="queued",
            plan_json={
                "task_objective": "Checkout",
                "ordered_steps": [
                    {
                        "step_number": 1,
                        "action_type": "click",
                        "target_description": "Proceed to Checkout and Pay",
                        "expected_outcome": "Payment initiated",
                        "verification_criteria": "Checkout page",
                    }
                ],
                "verification_criteria": ["Approved"],
                "provider": "gemini",
            },
        )
        db_session.add(t_pay)
        db_session.commit()
        db_session.refresh(t_pay)

        r_pay = client.post(f"/api/tasks/{t_pay.id}/run")
        assert r_pay.status_code == 200
        assert r_pay.json()["status"] == "awaiting_approval"
        assert r_pay.json()["pendingApprovalStep"] == 1
    finally:
        app.dependency_overrides.pop(get_task_orchestrator, None)


def test_chrome_extension_task_queues_via_bridge_and_never_enters_playwright_or_browser_use(
    client: TestClient, db_session: Session
) -> None:
    bridge = ExtensionBridge()
    app.dependency_overrides[get_extension_bridge] = lambda: bridge

    pair = bridge.start_pairing()
    paired = bridge.complete_pairing(
        pair["pairing_code"],
        active_tab_url="https://www.amazon.in/",
        active_tab_title="Amazon.in",
    )
    ext_token = paired["extension_token"]

    fake_ai = MagicMock()
    fake_ai.plan_task = AsyncMock(
        return_value=TaskExecutionPlan(
            task_objective="Read active Amazon tab",
            ordered_steps=[
                PlannedStep(
                    step_number=1,
                    action_type="verify",
                    target_description="https://www.amazon.in/",
                    expected_outcome="Page read",
                    verification_criteria="Title present",
                )
            ],
            verification_criteria=["Page read"],
            provider="gemini",
        )
    )
    fake_pw = MagicMock()
    fake_pw.create_session = AsyncMock()
    fake_pw.execute_step = AsyncMock()
    fake_bu = MagicMock()
    fake_bu.run_task = AsyncMock()

    orch = TaskOrchestrator(
        ai_router=fake_ai,
        browser_engine=fake_pw,
        browser_use_engine=fake_bu,
        extension_bridge=bridge,
    )
    app.dependency_overrides[get_task_orchestrator] = lambda: orch

    try:
        create_resp = client.post(
            "/api/tasks",
            json={
                "prompt": "Read the current Amazon page title",
                "mode": "autonomous",
                "browser_engine": "chrome_extension",
            },
        )
        assert create_resp.status_code == 201
        task_id = create_resp.json()["id"]
        assert create_resp.json()["browserEngine"] == "chrome_extension"

        import threading

        def _extension_worker() -> None:
            for _ in range(30):
                nxt = client.get(
                    "/api/extension/commands/next",
                    headers={"X-Extension-Token": ext_token},
                )
                if nxt.status_code == 200:
                    payload = nxt.json()
                    assert "hasCommand" in payload
                    if payload["hasCommand"]:
                        cmd = payload["command"]
                        client.post(
                            f"/api/extension/commands/{cmd['commandId']}/result",
                            json={
                                "status": "completed",
                                "current_url": "https://www.amazon.in/",
                                "page_title": "Amazon.in",
                                "note": "Read via Chrome Extension",
                            },
                            headers={"X-Extension-Token": ext_token},
                        )
                        return

        t = threading.Thread(target=_extension_worker, daemon=True)
        t.start()

        run_resp = client.post(f"/api/tasks/{task_id}/run")
        t.join(timeout=5.0)
        assert run_resp.status_code == 200
        body = run_resp.json()
        assert body["status"] == "completed"
        assert body["browserEngine"] == "chrome_extension"
        fake_pw.create_session.assert_not_awaited()
        fake_pw.execute_step.assert_not_awaited()
        fake_bu.run_task.assert_not_awaited()
    finally:
        app.dependency_overrides.pop(get_task_orchestrator, None)
        app.dependency_overrides.pop(get_extension_bridge, None)


def test_chrome_extension_navigate_command_receives_success_response(
    client: TestClient,
) -> None:
    bridge = ExtensionBridge()
    app.dependency_overrides[get_extension_bridge] = lambda: bridge

    pair = bridge.start_pairing()
    paired = bridge.complete_pairing(
        pair["pairing_code"],
        active_tab_url="about:blank",
        active_tab_title="New Tab",
    )
    ext_token = paired["extension_token"]

    fake_ai = MagicMock()
    fake_ai.plan_task = AsyncMock(
        return_value=TaskExecutionPlan(
            task_objective="Navigate to Amazon India",
            ordered_steps=[
                PlannedStep(
                    step_number=1,
                    action_type="navigate",
                    target_description="https://www.amazon.in/",
                    expected_outcome="Amazon India loaded",
                    verification_criteria="URL is amazon.in",
                )
            ],
            verification_criteria=["Amazon India loaded"],
            provider="gemini",
        )
    )
    orch = TaskOrchestrator(
        ai_router=fake_ai,
        browser_engine=MagicMock(),
        extension_bridge=bridge,
    )
    app.dependency_overrides[get_task_orchestrator] = lambda: orch

    try:
        create_resp = client.post(
            "/api/tasks",
            json={
                "prompt": "Open https://www.amazon.in/",
                "mode": "autonomous",
                "browser_engine": "chrome_extension",
            },
        )
        assert create_resp.status_code == 201
        task_id = create_resp.json()["id"]

        import threading

        observed_cmd: Dict[str, Any] = {}

        def _nav_worker() -> None:
            for _ in range(40):
                nxt = client.get(
                    "/api/extension/commands/next",
                    headers={"X-Extension-Token": ext_token},
                )
                if nxt.status_code == 200 and nxt.json().get("hasCommand"):
                    cmd = nxt.json()["command"]
                    observed_cmd.update(cmd)
                    client.post(
                        f"/api/extension/commands/{cmd['commandId']}/result",
                        json={
                            "status": "completed",
                            "current_url": "https://www.amazon.in/",
                            "page_title": "Online Shopping site in India: Shop Online for Mobiles, Books, Watches, Shoes and More - Amazon.in",
                            "note": "Navigated to https://www.amazon.in/",
                        },
                        headers={"X-Extension-Token": ext_token},
                    )
                    return

        t = threading.Thread(target=_nav_worker, daemon=True)
        t.start()

        run_resp = client.post(f"/api/tasks/{task_id}/run")
        t.join(timeout=5.0)
        assert run_resp.status_code == 200
        body = run_resp.json()
        assert body["status"] == "completed"
        assert observed_cmd["action"] == "navigate"
        assert observed_cmd["target"] == "https://www.amazon.in/"
        assert body["targetUrl"] == "https://www.amazon.in/"
    finally:
        app.dependency_overrides.pop(get_task_orchestrator, None)
        app.dependency_overrides.pop(get_extension_bridge, None)


def test_chrome_extension_generic_dom_extraction_preserves_fields_and_handles_empty_failure(
    client: TestClient, db_session: Session
) -> None:
    bridge = ExtensionBridge()
    pair = bridge.start_pairing()
    bridge.complete_pairing(
        pair["pairing_code"],
        active_tab_url="https://www.amazon.in/",
        active_tab_title="Amazon.in",
    )

    fake_ai = MagicMock()
    fake_ai.plan_task = AsyncMock(
        return_value=TaskExecutionPlan(
            task_objective="Extract headings, links, and search placeholder",
            ordered_steps=[
                PlannedStep(
                    step_number=1,
                    action_type="extract",
                    target_description="body",
                    expected_outcome="Structured DOM extracted",
                    verification_criteria="Headings and search placeholder extracted",
                )
            ],
            verification_criteria=["Structured DOM extracted"],
            provider="gemini",
        )
    )
    orch = TaskOrchestrator(
        ai_router=fake_ai,
        browser_engine=MagicMock(),
        extension_bridge=bridge,
    )
    app.dependency_overrides[get_task_orchestrator] = lambda: orch

    from app.schemas.extension import ExtensionCommandResultRequest

    async def _dispatch_generic(**_kwargs: Any) -> Any:
        return ExtensionCommandResultRequest(
            status="completed",
            current_url="https://www.amazon.in/",
            page_title="Online Shopping site in India - Amazon.in",
            record_type="generic",
            dom_hrefs=["https://www.amazon.in/", "https://www.amazon.in/gp/bestsellers"],
            extracted_data=[
                {
                    "title": "Online Shopping site in India - Amazon.in",
                    "url": "https://www.amazon.in/",
                    "price": "NOT FOUND",
                    "description": "Amazon India homepage",
                    "headings": ["Deals of the Day", "Top Categories"],
                    "search_placeholder": "Search Amazon.in",
                    "buttons": ["Search", "Sign in"],
                    "links": [{"text": "Best Sellers", "url": "https://www.amazon.in/gp/bestsellers"}],
                    "inputs": [{"type": "text", "name": "field-keywords", "placeholder": "Search Amazon.in"}],
                    "tables": [],
                    "visible_text": "Deals of the Day Top Categories",
                }
            ],
        )

    bridge.dispatch_command = _dispatch_generic  # type: ignore[method-assign]
    try:
        c1 = client.post(
            "/api/tasks",
            json={
                "prompt": "Extract page title, headings, links, and search placeholder",
                "mode": "autonomous",
                "browser_engine": "chrome_extension",
            },
        )
        assert c1.status_code == 201
        r1 = client.post(f"/api/tasks/{c1.json()['id']}/run")
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["status"] == "completed"
        rec = b1["structuredResults"]["records"][0]
        assert rec["headings"] == ["Deals of the Day", "Top Categories"]
        assert rec["search_placeholder"] == "Search Amazon.in"
        assert rec["buttons"] == ["Search", "Sign in"]
        assert rec["links"][0]["url"] == "https://www.amazon.in/gp/bestsellers"

        # Empty/failed extraction must fail honestly and never report completed
        async def _dispatch_empty(**_kwargs: Any) -> Any:
            return ExtensionCommandResultRequest(
                status="failed",
                current_url="about:blank",
                error_message="No structured DOM records found on the current page.",
            )

        bridge.dispatch_command = _dispatch_empty  # type: ignore[method-assign]
        c2 = client.post(
            "/api/tasks",
            json={
                "prompt": "Extract content from empty tab",
                "mode": "autonomous",
                "browser_engine": "chrome_extension",
            },
        )
        r2 = client.post(f"/api/tasks/{c2.json()['id']}/run")
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["status"] == "failed"
        assert "No structured DOM records found" in (b2["errorMessage"] or "")
        assert b2["verifications"][0]["status"] == "failed"
    finally:
        app.dependency_overrides.pop(get_task_orchestrator, None)


def test_chrome_extension_wait_dispatch_clamping_ordering_and_timeout(
    client: TestClient, db_session: Session
) -> None:
    from app.services.extension_bridge import ExtensionError

    bridge = ExtensionBridge()
    app.dependency_overrides[get_extension_bridge] = lambda: bridge

    pair = bridge.start_pairing()
    paired = bridge.complete_pairing(
        pair["pairing_code"],
        active_tab_url="https://www.amazon.in/",
        active_tab_title="Amazon.in",
    )
    ext_token = paired["extension_token"]

    fake_ai = MagicMock()
    fake_ai.plan_task = AsyncMock(
        return_value=TaskExecutionPlan(
            task_objective="Navigate, wait with capped duration, and extract",
            ordered_steps=[
                PlannedStep(
                    step_number=1,
                    action_type="navigate",
                    target_description="https://www.amazon.in/",
                    expected_outcome="Amazon loaded",
                    verification_criteria="Loaded",
                ),
                PlannedStep(
                    step_number=2,
                    action_type="wait",
                    target_description="999999ms",
                    input_value="999999ms",
                    expected_outcome="Wait for content",
                    verification_criteria="Wait complete",
                ),
                PlannedStep(
                    step_number=3,
                    action_type="extract",
                    target_description="body",
                    expected_outcome="Extracted",
                    verification_criteria="Records extracted",
                ),
            ],
            verification_criteria=["Completed wait before extract"],
            provider="gemini",
        )
    )
    orch = TaskOrchestrator(
        ai_router=fake_ai,
        browser_engine=MagicMock(),
        extension_bridge=bridge,
    )
    app.dependency_overrides[get_task_orchestrator] = lambda: orch

    try:
        c1 = client.post(
            "/api/tasks",
            json={
                "prompt": "Open https://www.amazon.in/, wait, and extract title",
                "mode": "autonomous",
                "browser_engine": "chrome_extension",
            },
        )
        assert c1.status_code == 201
        tid1 = c1.json()["id"]

        import threading

        seen_steps: List[str] = []
        observed_wait_value: List[Any] = []

        def _worker() -> None:
            for _ in range(120):
                nxt = client.get(
                    "/api/extension/commands/next",
                    headers={"X-Extension-Token": ext_token},
                )
                if nxt.status_code == 200 and nxt.json().get("hasCommand"):
                    cmd = nxt.json()["command"]
                    seen_steps.append(f"{cmd['stepNumber']}:{cmd['action']}")
                    if cmd["action"] == "wait":
                        observed_wait_value.append(cmd.get("value"))
                    payload: Dict[str, Any] = {
                        "status": "completed",
                        "current_url": "https://www.amazon.in/",
                        "page_title": "Amazon.in",
                        "note": f"Done {cmd['action']}",
                    }
                    if cmd["action"] == "extract":
                        payload["record_type"] = "generic"
                        payload["dom_hrefs"] = ["https://www.amazon.in/"]
                        payload["extracted_data"] = [
                            {
                                "title": "Amazon.in",
                                "url": "https://www.amazon.in/",
                                "price": "NOT FOUND",
                                "description": "Amazon India",
                            }
                        ]
                    client.post(
                        f"/api/extension/commands/{cmd['commandId']}/result",
                        json=payload,
                        headers={"X-Extension-Token": ext_token},
                    )
                    if cmd["action"] == "extract":
                        return

        t = threading.Thread(target=_worker, daemon=True)
        t.start()

        r1 = client.post(f"/api/tasks/{tid1}/run")
        t.join(timeout=5.0)
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["status"] == "completed"
        assert seen_steps == ["1:navigate", "2:wait", "3:extract"]
        # Strictly capped to 15000ms
        assert observed_wait_value == ["15000ms"]

        # Verify wait timeout fails honestly without Playwright fallback
        async def _timeout_dispatch(**_kwargs: Any) -> Any:
            raise ExtensionError("Chrome Extension did not respond within 45s for step 2 (wait).", status_code=504)

        bridge.dispatch_command = _timeout_dispatch  # type: ignore[method-assign]
        c2 = client.post(
            "/api/tasks",
            json={
                "prompt": "Open https://www.amazon.in/, wait, and extract title",
                "mode": "autonomous",
                "browser_engine": "chrome_extension",
            },
        )
        r2 = client.post(f"/api/tasks/{c2.json()['id']}/run")
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["status"] == "failed"
        assert "timed out" in (b2["errorMessage"] or "").lower() or "did not respond" in (b2["errorMessage"] or "").lower()
    finally:
        app.dependency_overrides.pop(get_task_orchestrator, None)
        app.dependency_overrides.pop(get_extension_bridge, None)


def test_chrome_extension_multiple_typed_records_counts_and_dedup(
    client: TestClient,
) -> None:
    bridge = ExtensionBridge()
    pair = bridge.start_pairing()
    bridge.complete_pairing(
        pair["pairing_code"],
        active_tab_url="https://www.amazon.in/",
        active_tab_title="Amazon.in",
    )

    fake_ai = MagicMock()
    fake_ai.plan_task = AsyncMock(
        return_value=TaskExecutionPlan(
            task_objective="Extract page metadata, headings, search input, links, and buttons",
            ordered_steps=[
                PlannedStep(
                    step_number=1,
                    action_type="extract",
                    target_description="body",
                    expected_outcome="Structured records extracted",
                    verification_criteria="Multiple typed records returned",
                )
            ],
            verification_criteria=["Structured records extracted"],
            provider="gemini",
        )
    )
    orch = TaskOrchestrator(
        ai_router=fake_ai,
        browser_engine=MagicMock(),
        extension_bridge=bridge,
    )
    app.dependency_overrides[get_task_orchestrator] = lambda: orch

    from app.schemas.extension import ExtensionCommandResultRequest

    link_urls = [f"https://www.amazon.in/cat-{i}" for i in range(1, 11)]

    async def _dispatch_multi(**_kwargs: Any) -> Any:
        records = [
            {
                "record_type": "page_metadata",
                "title": "Online Shopping site in India - Amazon.in",
                "url": "https://www.amazon.in/",
                "price": "NOT FOUND",
                "search_placeholder": "Search Amazon.in",
                "headings_status": "FOUND",
                "buttons_status": "NOT FOUND",
                "visible_text": "Amazon India Homepage",
                "description": "Amazon India Homepage",
            },
            {
                "record_type": "heading",
                "tag": "h2",
                "title": "Deals of the Day",
                "url": "NOT FOUND",
                "price": "NOT FOUND",
                "description": "Visible h2 heading",
            },
            # Duplicate heading should be deduplicated
            {
                "record_type": "heading",
                "tag": "h2",
                "title": "Deals of the Day",
                "url": "NOT FOUND",
                "price": "NOT FOUND",
                "description": "Visible h2 heading",
            },
            {
                "record_type": "search_input",
                "input_type": "text",
                "name": "field-keywords",
                "placeholder": "Search Amazon.in",
                "title": "Search Amazon.in",
                "url": "NOT FOUND",
                "price": "NOT FOUND",
                "description": "Search input",
            },
        ]
        for idx, u in enumerate(link_urls, 1):
            records.append(
                {
                    "record_type": "link",
                    "title": f"Category {idx}",
                    "url": u,
                    "price": "NOT FOUND",
                    "description": "Visible page link",
                }
            )
        return ExtensionCommandResultRequest(
            status="completed",
            current_url="https://www.amazon.in/",
            page_title="Online Shopping site in India - Amazon.in",
            record_type="generic",
            dom_hrefs=["https://www.amazon.in/", *link_urls],
            extracted_data=records,
        )

    bridge.dispatch_command = _dispatch_multi  # type: ignore[method-assign]
    try:
        c = client.post(
            "/api/tasks",
            json={
                "prompt": "Extract title, headings, search input, and links from Amazon",
                "mode": "autonomous",
                "browser_engine": "chrome_extension",
            },
        )
        assert c.status_code == 201
        r = client.post(f"/api/tasks/{c.json()['id']}/run")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "completed"
        sr = body["structuredResults"]
        # 1 page_metadata + 1 deduplicated heading + 1 search_input + 10 links = 13 records
        assert sr["totalExtracted"] == 13
        assert sr["requestedCount"] is None
        types = [rec["record_type"] for rec in sr["records"]]
        assert types.count("page_metadata") == 1
        assert types.count("heading") == 1
        assert types.count("search_input") == 1
        assert types.count("link") == 10
        assert sr["records"][0]["buttons_status"] == "NOT FOUND"
    finally:
        app.dependency_overrides.pop(get_task_orchestrator, None)


def test_chrome_extension_product_extract_followed_by_verify_extracted_records(
    client: TestClient,
) -> None:
    bridge = ExtensionBridge()
    pair = bridge.start_pairing()
    bridge.complete_pairing(
        pair["pairing_code"],
        active_tab_url="https://www.amazon.in/s?k=shoes",
        active_tab_title="Amazon.in : shoes",
    )

    fake_ai = MagicMock()
    fake_ai.plan_task = AsyncMock(
        return_value=TaskExecutionPlan(
            task_objective="Extract 5 shoes and verify extracted product records",
            ordered_steps=[
                PlannedStep(
                    step_number=1,
                    action_type="extract",
                    target_description=".s-result-item[data-component-type='s-search-result']",
                    expected_outcome="Extract 5 products",
                    verification_criteria="5 products extracted",
                ),
                PlannedStep(
                    step_number=2,
                    action_type="verify",
                    target_description="extracted product records",
                    expected_outcome="Verify 5 products",
                    verification_criteria="5 records present",
                ),
            ],
            verification_criteria=["5 products extracted and verified"],
            provider="gemini",
        )
    )
    orch = TaskOrchestrator(
        ai_router=fake_ai,
        browser_engine=MagicMock(),
        extension_bridge=bridge,
    )
    app.dependency_overrides[get_task_orchestrator] = lambda: orch

    from app.schemas.extension import ExtensionCommandResultRequest

    dispatched_actions: List[str] = []
    real_urls = [f"https://www.amazon.in/Shoe-{i}/dp/B0PROD000{i}" for i in range(1, 6)]

    async def _dispatch(**kwargs: Any) -> Any:
        dispatched_actions.append(kwargs["action"])
        return ExtensionCommandResultRequest(
            status="completed",
            current_url="https://www.amazon.in/s?k=shoes",
            page_title="Amazon.in : shoes",
            record_type="product",
            dom_hrefs=real_urls,
            extracted_data=[
                {
                    "asin": f"B0PROD000{i}",
                    "product_name": f"Product Shoe {i}",
                    "current_price": f"₹{600 + i * 50}",
                    "mrp": f"₹{1200 + i * 50}",
                    "rating": "4.3 out of 5 stars",
                    "review_count": "(2.1K)",
                    "product_url": real_urls[i - 1],
                    "availability": "NOT FOUND",
                }
                for i in range(1, 6)
            ],
        )

    bridge.dispatch_command = _dispatch  # type: ignore[method-assign]
    try:
        c = client.post(
            "/api/tasks",
            json={
                "prompt": "Extract 5 shoes from Amazon and verify extracted product records",
                "mode": "autonomous",
                "browser_engine": "chrome_extension",
            },
        )
        assert c.status_code == 201
        r = client.post(f"/api/tasks/{c.json()['id']}/run")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "completed"
        # Step 2 verify must NOT be sent to the webpage DOM
        assert dispatched_actions == ["extract"]
        assert len(body["extractedData"]) == 5
        assert body["structuredResults"]["totalExtracted"] == 5
        assert body["structuredResults"]["records"][0]["mrp"] == "₹1250"
        assert body["structuredResults"]["records"][0]["availability"] == "NOT FOUND"
    finally:
        app.dependency_overrides.pop(get_task_orchestrator, None)


def test_chrome_extension_amazon_excel_task_never_falls_back_to_playwright_and_uses_search_url_fallback(
    client: TestClient,
    tmp_path,
) -> None:
    from app.schemas.extension import ExtensionCommandResultRequest
    from app.services.excel_engine import ExcelAutomationEngine

    bridge = ExtensionBridge()
    pair = bridge.start_pairing()
    bridge.complete_pairing(
        pair["pairing_code"],
        active_tab_url="https://www.amazon.in/",
        active_tab_title="Amazon.in",
    )

    fake_ai = MagicMock()
    fake_ai.plan_task = AsyncMock(
        return_value=TaskExecutionPlan(
            task_objective="Search for shoes on Amazon.in and save to Excel",
            ordered_steps=[
                PlannedStep(
                    step_number=1,
                    action_type="navigate",
                    target_description="https://www.amazon.in",
                    expected_outcome="Amazon.in loads",
                    verification_criteria="Amazon.in loaded",
                ),
                PlannedStep(
                    step_number=2,
                    action_type="type",
                    target_description="#twotabsearchtextbox",
                    input_value="shoe",
                    expected_outcome="Search for shoe",
                    verification_criteria="Results loaded",
                ),
                PlannedStep(
                    step_number=3,
                    action_type="extract",
                    target_description="div[data-component-type='s-search-result']",
                    expected_outcome="5 shoes extracted",
                    verification_criteria="5 shoes extracted",
                ),
                PlannedStep(
                    step_number=4,
                    action_type="excel_create",
                    target_description=str(tmp_path / "shoe_demo.xlsx"),
                    input_value="Shoes",
                    expected_outcome="Workbook created",
                    verification_criteria="Workbook created",
                ),
                PlannedStep(
                    step_number=5,
                    action_type="excel_save",
                    target_description=str(tmp_path / "shoe_demo.xlsx"),
                    expected_outcome="Workbook saved",
                    verification_criteria="Workbook saved",
                ),
            ],
            verification_criteria=["5 shoes extracted and saved"],
            provider="gemini",
        )
    )
    fake_browser = MagicMock()
    excel_engine = ExcelAutomationEngine(use_com=False, allowed_roots=[str(tmp_path)])
    orch = TaskOrchestrator(
        ai_router=fake_ai,
        browser_engine=fake_browser,
        extension_bridge=bridge,
        excel_engine=excel_engine,
    )
    app.dependency_overrides[get_task_orchestrator] = lambda: orch

    dispatched: list[tuple[str, str]] = []
    real_urls = [f"https://www.amazon.in/dp/B0SHOE000{i}" for i in range(1, 6)]

    async def _dispatch(**kwargs):
        action = kwargs["action"]
        target = kwargs["target"]
        dispatched.append((action, target))
        if action == "navigate" and target == "https://www.amazon.in":
            return ExtensionCommandResultRequest(
                status="completed",
                current_url="https://www.amazon.in/",
                page_title="Amazon.in",
            )
        if action == "type":
            return ExtensionCommandResultRequest(
                status="failed",
                current_url="https://www.amazon.in/",
                page_title="Amazon.in",
                error_message="Input field not found for '#twotabsearchtextbox'.",
            )
        if action == "navigate" and "amazon.in/s?k=shoe" in target:
            return ExtensionCommandResultRequest(
                status="completed",
                current_url="https://www.amazon.in/s?k=shoe",
                page_title="Amazon.in : shoe",
            )
        return ExtensionCommandResultRequest(
            status="completed",
            current_url="https://www.amazon.in/s?k=shoe",
            page_title="Amazon.in : shoe",
            record_type="product",
            dom_hrefs=real_urls,
            extracted_data=[
                {
                    "asin": f"B0SHOE000{i}",
                    "product_name": f"Running Shoe {i}",
                    "current_price": f"₹{999 + i * 100}",
                    "rating": "4.3 out of 5 stars",
                    "product_url": real_urls[i - 1],
                }
                for i in range(1, 6)
            ],
        )

    bridge.dispatch_command = _dispatch  # type: ignore[method-assign]
    try:
        c = client.post(
            "/api/tasks",
            json={
                "prompt": "Open Amazon, search for shoe, extract top 5 shoes and save to Excel shoe demo.xlsx",
                "mode": "autonomous",
                "browser_engine": "chrome_extension",
            },
        )
        assert c.status_code == 201
        r = client.post(f"/api/tasks/{c.json()['id']}/run")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "completed"
        fake_browser.create_session.assert_not_called()
        assert ("navigate", "https://www.amazon.in/s?k=shoe") in dispatched
        assert (tmp_path / "shoe_demo.xlsx").is_file()
    finally:
        app.dependency_overrides.pop(get_task_orchestrator, None)


def test_chrome_extension_amazon_captcha_stops_before_extract_and_excel(
    client: TestClient,
    tmp_path,
) -> None:
    from app.schemas.extension import ExtensionCommandResultRequest

    bridge = ExtensionBridge()
    pair = bridge.start_pairing()
    bridge.complete_pairing(
        pair["pairing_code"],
        active_tab_url="https://www.amazon.in/",
        active_tab_title="Robot Check",
    )

    fake_ai = MagicMock()
    fake_ai.plan_task = AsyncMock(
        return_value=TaskExecutionPlan(
            task_objective="Search Amazon.in and save to Excel",
            ordered_steps=[
                PlannedStep(
                    step_number=1,
                    action_type="navigate",
                    target_description="https://www.amazon.in",
                    expected_outcome="Amazon.in loads",
                    verification_criteria="Amazon.in loaded",
                ),
                PlannedStep(
                    step_number=2,
                    action_type="type",
                    target_description="#twotabsearchtextbox",
                    input_value="shoe",
                    expected_outcome="Search for shoe",
                    verification_criteria="Results loaded",
                ),
                PlannedStep(
                    step_number=3,
                    action_type="extract",
                    target_description="div[data-component-type='s-search-result']",
                    expected_outcome="5 shoes extracted",
                    verification_criteria="5 shoes extracted",
                ),
                PlannedStep(
                    step_number=4,
                    action_type="excel_create",
                    target_description=str(tmp_path / "should_not_exist.xlsx"),
                    expected_outcome="Workbook created",
                    verification_criteria="Workbook created",
                ),
            ],
            verification_criteria=["5 shoes extracted and saved"],
            provider="gemini",
        )
    )
    orch = TaskOrchestrator(
        ai_router=fake_ai,
        browser_engine=MagicMock(),
        extension_bridge=bridge,
    )
    app.dependency_overrides[get_task_orchestrator] = lambda: orch

    dispatched: list[str] = []

    async def _dispatch(**kwargs):
        dispatched.append(kwargs["action"])
        if kwargs["action"] == "navigate":
            return ExtensionCommandResultRequest(
                status="completed",
                current_url="https://www.amazon.in/",
                page_title="Amazon.in",
            )
        return ExtensionCommandResultRequest(
            status="blocked",
            current_url="https://www.amazon.in/errors/validateCaptcha",
            page_title="Robot Check",
            error_message="CAPTCHA or anti-bot verification detected on page.",
        )

    bridge.dispatch_command = _dispatch  # type: ignore[method-assign]
    try:
        c = client.post(
            "/api/tasks",
            json={
                "prompt": "Open Amazon, search for shoe, extract top 5 and save to Excel",
                "mode": "autonomous",
                "browser_engine": "chrome_extension",
            },
        )
        assert c.status_code == 201
        r = client.post(f"/api/tasks/{c.json()['id']}/run")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "failed"
        assert "CAPTCHA" in (body["errorMessage"] or "")
        assert dispatched == ["navigate", "type"]
        assert not (tmp_path / "should_not_exist.xlsx").exists()
    finally:
        app.dependency_overrides.pop(get_task_orchestrator, None)


def test_extension_bridge_emits_finished_task_ids_on_next_poll(client: TestClient) -> None:
    from app.api.routes.extension import get_extension_bridge

    bridge = ExtensionBridge()
    app.dependency_overrides[get_extension_bridge] = lambda: bridge
    try:
        pair = bridge.start_pairing()
        token = bridge.complete_pairing(
            pair["pairing_code"],
            active_tab_url="https://www.amazon.in/",
            active_tab_title="Amazon.in",
        )["extension_token"]

        bridge.mark_task_finished("task-pin-cleanup-1")
        resp1 = client.get("/api/extension/commands/next", headers={"X-Extension-Token": token})
        assert resp1.status_code == 200
        assert resp1.json()["finishedTaskIds"] == ["task-pin-cleanup-1"]

        resp2 = client.get("/api/extension/commands/next", headers={"X-Extension-Token": token})
        assert resp2.status_code == 200
        assert resp2.json()["finishedTaskIds"] == []
    finally:
        app.dependency_overrides.pop(get_extension_bridge, None)
