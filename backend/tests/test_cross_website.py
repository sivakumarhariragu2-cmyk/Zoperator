from types import SimpleNamespace
from typing import Any, Dict, List

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api.routes.tasks import get_task_orchestrator
from app.main import app as fastapi_app
from app.models.execution_log import ExecutionLog
from app.models.task import Task
from app.schemas.extraction import StructuredExtractionResult
from app.schemas.plan import PlannedStep, TaskExecutionPlan
from app.services.browser_engine import (
    BrowserActionError,
    BrowserTimeoutError,
    PlaywrightBrowserEngine,
)
from app.services.cross_website import (
    build_cross_website_search_query,
    is_individual_product_url,
    normalize_memory_unit,
    normalize_price_value,
    normalize_rating_value,
    normalize_record_fields,
    validate_cross_website_urls,
)
from app.services.task_orchestrator import TaskOrchestrator


def test_cross_website_url_validation_and_normalization() -> None:
    urls = validate_cross_website_urls(
        [
            "[Amazon](https://www.amazon.in/dp/B001)",
            "<https://www.flipkart.com/oppo-a78>",
            "https://www.amazon.in/dp/B001/",  # duplicate
        ]
    )
    assert urls == [
        "https://www.amazon.in/dp/B001",
        "https://www.flipkart.com/oppo-a78",
    ]

    try:
        validate_cross_website_urls(["https://example.com"])
        assert False, "Expected ValueError for single URL"
    except ValueError as exc:
        assert "at least 2" in str(exc).lower()

    try:
        validate_cross_website_urls(["ftp://bad.com", "https://good.com"])
        assert False, "Expected ValueError for non-http scheme"
    except ValueError as exc:
        assert "invalid website url" in str(exc).lower()

    assert normalize_price_value("Rs. 16,499") == "₹16,499"
    assert normalize_price_value("₹15,999") == "₹15,999"
    assert normalize_memory_unit("8gb") == "8 GB"
    assert normalize_memory_unit("128 GB") == "128 GB"
    assert normalize_rating_value("4.3 stars") == "4.3 / 5"

    rec = normalize_record_fields(
        {
            "title": "OPPO A78 5G",
            "price": "Rs. 16,499",
            "description": "8GB RAM, 128GB Storage, 4.4★",
            "url": "https://www.flipkart.com/oppo-a78",
        },
        website_url="https://www.flipkart.com/search?q=oppo",
    )
    assert rec.original_values["price"] == "Rs. 16,499"
    assert rec.normalized_values["price"] == "₹16,499"
    assert rec.normalized_values["ram"] == "8 GB"
    assert rec.normalized_values["storage"] == "128 GB"
    assert rec.normalized_values["rating"] == "4.4 / 5"
    assert rec.record_url == "https://www.flipkart.com/oppo-a78"


def _make_fake_orchestrator(site_payloads: Dict[str, Any]):
    class FakeAIRouter:
        async def generate_plan(self, _prompt: str) -> TaskExecutionPlan:
            return TaskExecutionPlan(
                task_objective="Compare OPPO A78 across websites",
                ordered_steps=[
                    PlannedStep(
                        step_number=1,
                        action_type="navigate",
                        target_description="https://www.amazon.in",
                        expected_outcome="Load site",
                        verification_criteria="Site loaded",
                    ),
                    PlannedStep(
                        step_number=2,
                        action_type="extract",
                        target_description="div.product-card",
                        expected_outcome="Extract product specs",
                        verification_criteria="Specs extracted",
                    ),
                ],
                verification_criteria=["Products extracted and compared"],
                provider="gemini",
            )

    class FakeBrowserEngine:
        def __init__(self) -> None:
            self._sessions: Dict[str, str] = {}
            self._counter = 0
            self.closed: List[str] = []

        async def create_session(
            self,
            headless: bool = True,
            label: str = "",
            engine: str = "chromium",
            block_heavy_resources: bool = False,
        ):
            self._counter += 1
            sid = f"sess-{self._counter}"
            self._sessions[sid] = ""
            return SimpleNamespace(id=sid, status="active")

        async def close_session(self, session_id: str) -> None:
            self.closed.append(session_id)

        async def execute_step(self, session_id: str, step: PlannedStep, **_kwargs):
            if step.action_type == "navigate":
                self._sessions[session_id] = step.target_description
                spec = site_payloads[step.target_description]
                if isinstance(spec, Exception):
                    raise spec
                return SimpleNamespace(status="completed", current_url=step.target_description)
            url = self._sessions[session_id]
            spec = site_payloads[url]
            if isinstance(spec, Exception):
                raise spec
            return SimpleNamespace(
                status="completed",
                structured_extraction=StructuredExtractionResult(
                    type="product",
                    records=spec,
                    total_extracted=len(spec),
                ),
                extracted_data=spec,
            )

    return TaskOrchestrator(ai_router=FakeAIRouter(), browser_engine=FakeBrowserEngine())


def test_cross_website_compare_conflicts_duplicates_missing_and_history(
    client: TestClient,
) -> None:
    orch = _make_fake_orchestrator(
        {
            "https://www.amazon.in/oppo": [
                {
                    "title": "OPPO A78 5G",
                    "price": "₹15,999",
                    "ram": "8GB",
                    "storage": "128GB",
                    "rating": "4.3 / 5",
                    "url": "https://www.amazon.in/dp/OPPOA78",
                }
            ],
            "https://www.flipkart.com/oppo": [
                {
                    "title": "OPPO A78 5G",
                    "price": "Rs. 16,499",
                    "ram": "8 GB",
                    "url": "https://www.flipkart.com/oppo-a78",
                },
                # Duplicate record within same response
                {
                    "title": "OPPO A78 5G",
                    "price": "Rs. 16,499",
                    "url": "https://www.flipkart.com/oppo-a78",
                },
            ],
        }
    )
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orch
    try:
        resp = client.post(
            "/api/cross-website/compare",
            json={
                "objective": "Compare OPPO A78 prices across Amazon and Flipkart",
                "urls": [
                    "https://www.amazon.in/oppo",
                    "https://www.flipkart.com/oppo",
                ],
                "fields": ["price", "ram", "storage", "rating", "url"],
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        rep = body["report"]
        assert body["status"] == "completed"
        assert rep["outcome"] == "success"
        assert len(rep["siteResults"]) == 2
        assert len(rep["duplicates"]) == 1
        assert any(
            m["websiteLabel"] == "flipkart.com" and m["field"] == "storage"
            for m in rep["missingValues"]
        )
        price_conflict = next(c for c in rep["conflictingValues"] if c["field"] == "price")
        assert price_conflict["valuesBySite"]["amazon.in"] == "₹15,999"
        assert price_conflict["valuesBySite"]["flipkart.com"] == "₹16,499"

        # Persisted in GET /api/cross-website/tasks & /tasks/{id}
        list_resp = client.get("/api/cross-website/tasks")
        assert list_resp.status_code == 200
        assert len(list_resp.json()) == 1
        detail_resp = client.get(f"/api/cross-website/tasks/{body['taskId']}")
        assert detail_resp.status_code == 200
        assert detail_resp.json()["taskId"] == body["taskId"]
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_cross_website_partial_success_isolates_captcha_and_failures(
    client: TestClient,
) -> None:
    orch = _make_fake_orchestrator(
        {
            "https://www.amazon.in/oppo": [
                {
                    "title": "OPPO A78",
                    "price": "₹15,999",
                    "url": "https://www.amazon.in/dp/OPPOA78",
                }
            ],
            "https://www.croma.com/oppo": BrowserActionError(
                "CAPTCHA anti-bot protection detected on croma.com"
            ),
        }
    )
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orch
    try:
        resp = client.post(
            "/api/cross-website/compare",
            json={
                "objective": "Compare OPPO A78 prices",
                "urls": [
                    "https://www.amazon.in/oppo",
                    "https://www.croma.com/oppo",
                ],
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        rep = body["report"]
        assert body["status"] == "partial_success"
        assert rep["outcome"] == "partial_success"
        statuses = {s["websiteLabel"]: s["status"] for s in rep["siteResults"]}
        assert statuses["amazon.in"] == "completed"
        assert statuses["croma.com"] == "blocked"
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_cross_website_rejects_excel_actions_and_handles_pending_or_failed_navigation(
    client: TestClient, db_session
) -> None:
    from app.models.execution_log import ExecutionLog
    from sqlalchemy import select

    class MixedExcelAIRouter:
        async def generate_plan(self, _prompt: str) -> TaskExecutionPlan:
            return TaskExecutionPlan(
                task_objective="Compare across sites",
                ordered_steps=[
                    PlannedStep(
                        step_number=1,
                        action_type="navigate",
                        target_description="https://www.amazon.in",
                        expected_outcome="Load site",
                        verification_criteria="Loaded",
                    ),
                    PlannedStep(
                        step_number=2,
                        action_type="extract",
                        target_description="div.product-card",
                        expected_outcome="Extract products",
                        verification_criteria="Extracted",
                    ),
                    PlannedStep(
                        step_number=3,
                        action_type="excel_create",
                        target_description="Report.xlsx",
                        expected_outcome="Create Excel",
                        verification_criteria="Created",
                    ),
                    PlannedStep(
                        step_number=4,
                        action_type="excel_save",
                        target_description="Report.xlsx",
                        expected_outcome="Save Excel",
                        verification_criteria="Saved",
                    ),
                ],
                verification_criteria=["Compared"],
                provider="gemini",
            )

    extract_called_for: List[str] = []

    class TrackingBrowserEngine:
        def __init__(self, mode: str) -> None:
            self._sessions: Dict[str, str] = {}
            self._counter = 0
            self._mode = mode

        async def create_session(
            self,
            headless: bool = True,
            label: str = "",
            engine: str = "chromium",
            block_heavy_resources: bool = False,
        ):
            self._counter += 1
            sid = f"sess-track-{self._counter}"
            self._sessions[sid] = ""
            return SimpleNamespace(id=sid, status="active")

        async def close_session(self, session_id: str) -> None:
            return None

        async def execute_step(self, session_id: str, step: PlannedStep, **_kwargs):
            if step.action_type.startswith("excel_"):
                raise AssertionError("Excel action MUST NOT execute in Cross-Website mode")
            if step.action_type == "navigate":
                self._sessions[session_id] = step.target_description
                if "amazon.in" in step.target_description and self._mode == "nav_fail":
                    raise BrowserActionError("Search result link not found on amazon.in")
                return SimpleNamespace(status="completed", current_url=step.target_description)

            url = self._sessions[session_id]
            extract_called_for.append(url)
            if self._mode == "all_pending":
                return SimpleNamespace(status="pending", structured_extraction=None, extracted_data=[])
            return SimpleNamespace(
                status="completed",
                structured_extraction=StructuredExtractionResult(
                    type="product",
                    records=[{"title": "OPPO A78", "price": "₹16,499", "url": url}],
                    total_extracted=1,
                ),
                extracted_data=[],
            )

    # Case 1: Excel actions rejected, Amazon nav fails (extract skipped), Flipkart succeeds -> partial_success
    orch1 = TaskOrchestrator(
        ai_router=MixedExcelAIRouter(),
        browser_engine=TrackingBrowserEngine("nav_fail"),
    )
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orch1
    try:
        r1 = client.post(
            "/api/cross-website/compare",
            json={
                "objective": "Compare OPPO A78",
                "urls": ["https://www.amazon.in/oppo-a78", "https://www.flipkart.com/oppo-a78"],
            },
        )
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["status"] == "partial_success"
        assert b1["report"]["outcome"] == "partial_success"
        # Extract was NOT called for failed Amazon navigation
        assert extract_called_for == ["https://www.flipkart.com/oppo-a78"]
        site_map = {s["websiteLabel"]: s for s in b1["report"]["siteResults"]}
        assert site_map["amazon.in"]["status"] == "failed"
        assert "Search result link not found" in site_map["amazon.in"]["errorMessage"]
        assert site_map["flipkart.com"]["status"] == "completed"

        # Rejection of excel_* logged
        # Rejection of excel_* logged AND stripped from persisted task.plan_json
        from app.models.task import Task

        persisted_task = db_session.get(Task, b1["taskId"])
        assert persisted_task is not None
        plan_actions = [
            s["action_type"] for s in persisted_task.plan_json["ordered_steps"]
        ]
        assert not any(a.startswith("excel_") for a in plan_actions)

        logs = list(
            db_session.scalars(
                select(ExecutionLog).where(
                    ExecutionLog.task_id == b1["taskId"],
                    ExecutionLog.level == "WARNING",
                )
            ).all()
        )
        assert len(logs) == 1
        assert "excel_create" in logs[0].metadata_json["rejected_actions"]

        # Case 2: Pending extraction on all sites -> failed (never treated as extracted data)
        orch2 = TaskOrchestrator(
            ai_router=MixedExcelAIRouter(),
            browser_engine=TrackingBrowserEngine("all_pending"),
        )
        fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orch2
        r2 = client.post(
            "/api/cross-website/compare",
            json={
                "objective": "Compare OPPO A78",
                "urls": ["https://www.amazon.in/oppo", "https://www.flipkart.com/oppo"],
            },
        )
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["status"] == "failed"
        assert b2["report"]["outcome"] == "failed"
        assert all(s["status"] == "failed" for s in b2["report"]["siteResults"])
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_navigate_http2_protocol_error_retries_with_commit_and_isolates_persistent_failure(
    client: TestClient,
) -> None:
    import asyncio
    from playwright.async_api import Error as PlaywrightError
    from app.services.browser_engine import PlaywrightBrowserEngine

    # 1. Unit test: BrowserEngine retries ERR_HTTP2_PROTOCOL_ERROR using wait_until='commit'
    goto_calls: List[str] = []

    class FakeLocator:
        async def count(self) -> int:
            return 1

    class FakePage:
        url = "https://www.nykaa.com/oppo"

        def is_closed(self) -> bool:
            return False

        def locator(self, _sel: str):
            return FakeLocator()

        async def content(self) -> str:
            return "<html><body><h1>Nykaa</h1></body></html>"

        async def inner_text(self, *_args, **_kwargs) -> str:
            return "Nykaa"

        async def title(self) -> str:
            return "Nykaa"

        def locator(self, selector: str) -> Any:
            async def _count() -> int:
                return 1

            return SimpleNamespace(count=_count)

        async def wait_for_load_state(self, *_args, **_kwargs) -> None:
            return None

        async def goto(self, _url: str, wait_until: str = "domcontentloaded", **_kwargs):
            goto_calls.append(wait_until)
            if wait_until == "domcontentloaded":
                raise PlaywrightError("Page.goto: net::ERR_HTTP2_PROTOCOL_ERROR at https://www.nykaa.com")
            return SimpleNamespace(status=200)

    engine = PlaywrightBrowserEngine(headless=True)
    engine._sessions["sess-h2"] = SimpleNamespace(
        id="sess-h2",
        page=FakePage(),
        status="active",
        current_url="",
        page_title="",
    )

    async def noop_start():
        return None

    async def noop_refresh(_handle):
        return None

    engine.start = noop_start  # type: ignore[method-assign]
    engine._refresh_handle_metadata = noop_refresh  # type: ignore[method-assign]

    res = asyncio.run(
        engine._execute_step_impl(
            "sess-h2",
            PlannedStep(
                step_number=1,
                action_type="navigate",
                target_description="https://www.nykaa.com/oppo",
                expected_outcome="Load Nykaa",
                verification_criteria="Loaded",
            ),
        )
    )
    assert res.status == "completed"
    assert goto_calls == ["domcontentloaded", "commit"]
    assert any("ERR_HTTP2_PROTOCOL_ERROR" in n for n in res.recovery_notes)

    # 2. Cross-Website isolation when HTTP/2 error persists on Nykaa while Amazon succeeds
    orch = _make_fake_orchestrator(
        {
            "https://www.nykaa.com/oppo": BrowserActionError(
                "net::ERR_HTTP2_PROTOCOL_ERROR at https://www.nykaa.com/oppo"
            ),
            "https://www.amazon.in/oppo": [
                {
                    "title": "OPPO A78",
                    "price": "₹15,999",
                    "url": "https://www.amazon.in/dp/OPPOA78",
                }
            ],
        }
    )
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orch
    try:
        resp = client.post(
            "/api/cross-website/compare",
            json={
                "objective": "Compare OPPO A78 prices",
                "urls": ["https://www.nykaa.com/oppo", "https://www.amazon.in/oppo"],
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "partial_success"
        site_map = {s["websiteLabel"]: s for s in body["report"]["siteResults"]}
        assert site_map["nykaa.com"]["status"] == "failed"
        assert "ERR_HTTP2_PROTOCOL_ERROR" in site_map["nykaa.com"]["errorMessage"]
        assert site_map["amazon.in"]["status"] == "completed"
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_cross_website_rejects_invalid_urls_with_422(client: TestClient) -> None:
    resp = client.post(
        "/api/cross-website/compare",
        json={
            "objective": "Compare prices",
            "urls": ["https://amazon.in"],
        },
    )
    assert resp.status_code == 422


def test_cross_website_replay_strips_forbidden_excel_and_continues_after_nykaa_failure(
    client: TestClient,
    db_session: Session,
) -> None:
    historical_plan = {
        "task_objective": "Compare OPPO A78 across Nykaa and Flipkart",
        "provider": "gemini",
        "model": "gemini-2.5-flash",
        "requires_human_approval": False,
        "approval_reason": None,
        "ordered_steps": [
            {
                "step_number": 1,
                "action_type": "navigate",
                "target_description": "https://www.nykaa.com/oppo",
                "expected_outcome": "Open Nykaa",
                "verification_criteria": "Loaded",
                "requires_approval": False,
            },
            {
                "step_number": 2,
                "action_type": "extract",
                "target_description": "div.product",
                "expected_outcome": "Extract OPPO A78",
                "verification_criteria": "Products extracted",
                "requires_approval": False,
            },
            {
                "step_number": 3,
                "action_type": "excel_create",
                "target_description": "Compare.xlsx",
                "expected_outcome": "Create workbook",
                "verification_criteria": "Workbook created",
                "requires_approval": False,
            },
            {
                "step_number": 4,
                "action_type": "excel_write",
                "target_description": "Sheet1!A1",
                "expected_outcome": "Write rows",
                "verification_criteria": "Rows written",
                "requires_approval": False,
            },
            {
                "step_number": 5,
                "action_type": "excel_save",
                "target_description": "Compare.xlsx",
                "expected_outcome": "Save workbook",
                "verification_criteria": "Workbook saved",
                "requires_approval": False,
            },
        ],
        "verification_criteria": ["Extracted comparison data"],
    }

    source_task = Task(
        prompt="[Cross-Website] Compare OPPO A78 prices | URLs: https://www.nykaa.com/oppo, https://www.flipkart.com/oppo",
        mode="cross_website",
        status="failed",
        headless=True,
        max_steps=15,
        strict_verification=True,
        plan_json=historical_plan,
        structured_results_json={
            "cross_website_report": {
                "objective": "Compare OPPO A78 prices",
                "urls": [
                    "https://www.nykaa.com/oppo",
                    "https://www.flipkart.com/oppo",
                ],
                "requested_fields": ["title", "price", "url"],
            }
        },
    )
    db_session.add(source_task)
    db_session.commit()
    db_session.refresh(source_task)
    source_task_id = source_task.id

    orch = _make_fake_orchestrator(
        {
            "https://www.nykaa.com/oppo": BrowserActionError(
                "net::ERR_HTTP2_PROTOCOL_ERROR at https://www.nykaa.com/oppo"
            ),
            "https://www.flipkart.com/oppo": [
                {
                    "title": "OPPO A78 5G",
                    "price": "₹17,499",
                    "url": "https://www.flipkart.com/oppo-a78",
                }
            ],
        }
    )

    def _forbid_planner(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("AI planner must not be called during deterministic replay")

    def _forbid_excel(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Excel engine must not be called during Cross-Website replay")

    orch.ai_router.generate_plan = _forbid_planner
    orch.excel_engine = SimpleNamespace(
        execute_step=_forbid_excel,
        create_workbook=_forbid_excel,
        write_cells=_forbid_excel,
        save_workbook=_forbid_excel,
    )

    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orch
    try:
        resp = client.post(f"/api/tasks/{source_task_id}/replay")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["parentTaskId"] == source_task_id
        assert body["status"] == "partial_success"

        replay_task = body["task"]
        replay_id = body["replayTaskId"]
        replay_actions = [
            s["action_type"] for s in replay_task["plan"]["ordered_steps"]
        ]
        assert not any(a.startswith("excel_") for a in replay_actions)
        assert replay_actions == ["navigate", "extract"]

        cw_detail = client.get(f"/api/cross-website/tasks/{replay_id}")
        assert cw_detail.status_code == 200, cw_detail.text
        report = cw_detail.json()["report"]
        site_map = {s["websiteLabel"]: s for s in report["siteResults"]}
        assert site_map["nykaa.com"]["status"] == "failed"
        assert "ERR_HTTP2_PROTOCOL_ERROR" in site_map["nykaa.com"]["errorMessage"]
        assert site_map["flipkart.com"]["status"] == "completed"
        assert site_map["flipkart.com"]["records"][0]["originalValues"]["title"] == "OPPO A78 5G"

        # Original historical task must remain untouched
        db_session.expire_all()
        reloaded_source = db_session.get(Task, source_task_id)
        assert reloaded_source is not None
        assert len(reloaded_source.plan_json["ordered_steps"]) == 5

        logs = (
            db_session.query(ExecutionLog)
            .filter(ExecutionLog.task_id == replay_id)
            .all()
        )
        assert any(
            log.level == "WARNING" and "excel_create" in log.message
            for log in logs
        )
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_browser_engine_http1_fallback_after_persistent_http2_error() -> None:
    import asyncio
    from playwright.async_api import Error as PlaywrightError

    engine = PlaywrightBrowserEngine(headless=True)

    class _FakePageHTTP2Fail:
        url = "about:blank"

        def is_closed(self) -> bool:
            return False

        async def goto(self, url: str, wait_until: str = "domcontentloaded", timeout: int = 30000) -> Any:
            raise PlaywrightError("Page.goto: net::ERR_HTTP2_PROTOCOL_ERROR at " + url)

        async def title(self) -> str:
            return ""

    class _FakePageHTTP1Success:
        def __init__(self) -> None:
            self.url = "about:blank"

        def is_closed(self) -> bool:
            return False

        def set_default_navigation_timeout(self, timeout: int) -> None:
            pass

        def set_default_timeout(self, timeout: int) -> None:
            pass

        async def goto(self, url: str, wait_until: str = "domcontentloaded", timeout: int = 30000) -> Any:
            self.url = url
            return SimpleNamespace(status=200)

        async def title(self) -> str:
            return "Nykaa"

        def locator(self, selector: str) -> Any:
            async def _count() -> int:
                return 1

            return SimpleNamespace(count=_count)

    http1_page = _FakePageHTTP1Success()

    class _FakeOldContext:
        async def close(self) -> None:
            pass

    class _FakeHTTP1Context:
        async def new_page(self) -> Any:
            return http1_page

    class _FakeHTTP1Browser:
        def is_connected(self) -> bool:
            return True

        async def new_context(self, **kwargs: Any) -> Any:
            return _FakeHTTP1Context()

        async def close(self) -> None:
            pass

    launch_calls: List[List[str]] = []

    class _FakeChromium:
        async def launch(self, headless: bool = True, args: List[str] | None = None) -> Any:
            launch_calls.append(list(args or []))
            return _FakeHTTP1Browser()

    engine._playwright = SimpleNamespace(chromium=_FakeChromium())  # type: ignore[assignment]
    handle = SimpleNamespace(
        session_id="sess-http1-test",
        context=_FakeOldContext(),
        page=_FakePageHTTP2Fail(),
        current_url="about:blank",
        page_title="",
        status="active",
        last_activity_at=None,
    )
    engine._sessions[handle.session_id] = handle  # type: ignore[assignment]

    step = PlannedStep(
        step_number=1,
        action_type="navigate",
        target_description="https://www.nykaa.com/oppo",
        expected_outcome="Navigate to Nykaa",
        verification_criteria="Nykaa loads",
        requires_approval=False,
    )

    res = asyncio.run(engine._execute_step_impl(handle.session_id, step))
    assert res.status == "completed"
    assert res.current_url == "https://www.nykaa.com/oppo"
    assert res.page_title == "Nykaa"
    assert launch_calls and "--disable-http2" in launch_calls[0]
    assert any("--disable-http2" in note for note in res.recovery_notes)


def test_cross_website_navigation_uses_commit_and_bounded_dom_timeout() -> None:
    import asyncio
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError

    engine = PlaywrightBrowserEngine(headless=True)
    goto_calls: List[Dict[str, Any]] = []
    wait_calls: List[Dict[str, Any]] = []

    class _FakeSlowPage:
        url = "https://www.slow-shop.example"

        def is_closed(self) -> bool:
            return False

        async def goto(self, url: str, wait_until: str = "domcontentloaded", timeout: int = 30000) -> Any:
            goto_calls.append({"url": url, "wait_until": wait_until, "timeout": timeout})
            return SimpleNamespace(status=200)

        async def wait_for_load_state(self, state: str = "domcontentloaded", timeout: int = 10000) -> None:
            wait_calls.append({"state": state, "timeout": timeout})
            raise PlaywrightTimeoutError("Timeout 10000ms exceeded waiting for domcontentloaded")

        def locator(self, selector: str) -> Any:
            async def _count() -> int:
                return 0

            return SimpleNamespace(count=_count)

        async def title(self) -> str:
            return ""

    handle = SimpleNamespace(
        session_id="sess-cw-slow",
        label="Cross-Web slow-shop.example",
        context=SimpleNamespace(),
        page=_FakeSlowPage(),
        current_url="about:blank",
        page_title="",
        status="active",
        last_activity_at=None,
    )
    engine._sessions[handle.session_id] = handle  # type: ignore[assignment]

    step = PlannedStep(
        step_number=1,
        action_type="navigate",
        target_description="https://www.slow-shop.example",
        expected_outcome="Navigate to slow shop",
        verification_criteria="Loaded",
        requires_approval=False,
    )

    try:
        asyncio.run(engine._execute_step_impl(handle.session_id, step))
        assert False, "Expected BrowserTimeoutError when slow site DOM does not become ready"
    except BrowserTimeoutError as exc:
        assert "10000ms" in str(exc)

    assert goto_calls and goto_calls[0]["wait_until"] == "commit"
    assert wait_calls and wait_calls[0]["state"] == "domcontentloaded"
    assert wait_calls[0]["timeout"] <= 10000


def test_cross_website_navigation_timeout_fails_only_slow_site_and_continues(
    client: TestClient,
) -> None:
    orch = _make_fake_orchestrator(
        {
            "https://www.slow-site.example/oppo": BrowserTimeoutError(
                "Cross-Website navigation to 'https://www.slow-site.example/oppo' timed out waiting for DOM readiness after 10000ms."
            ),
            "https://www.flipkart.com/oppo": [
                {
                    "title": "OPPO A78 5G",
                    "price": "₹17,499",
                    "url": "https://www.flipkart.com/oppo-a78",
                }
            ],
        }
    )
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orch
    try:
        resp = client.post(
            "/api/cross-website/compare",
            json={
                "objective": "Compare OPPO A78 prices",
                "urls": [
                    "https://www.slow-site.example/oppo",
                    "https://www.flipkart.com/oppo",
                ],
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "partial_success"
        site_map = {s["websiteLabel"]: s for s in body["report"]["siteResults"]}
        assert site_map["slow-site.example"]["status"] == "failed"
        assert "timed out" in site_map["slow-site.example"]["errorMessage"].lower()
        assert site_map["flipkart.com"]["status"] == "completed"
        assert site_map["flipkart.com"]["records"][0]["originalValues"]["title"] == "OPPO A78 5G"
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_cross_website_filters_irrelevant_products_incomplete_titles_and_homepage_urls(
    client: TestClient,
) -> None:
    orch = _make_fake_orchestrator(
        {
            "https://www.amazon.in/s?k=oppo+a78": [
                # 1. Incomplete generic brand title -> must be excluded
                {
                    "title": "OPPO",
                    "price": "₹15,999",
                    "url": "https://www.amazon.in/dp/B0GENERIC",
                },
                # 2. Homepage URL -> must be excluded
                {
                    "title": "OPPO A78 5G",
                    "price": "₹15,999",
                    "url": "https://www.amazon.in/",
                },
                # 3. Irrelevant product -> must be excluded
                {
                    "title": "Samsung Galaxy S24 5G",
                    "price": "₹74,999",
                    "url": "https://www.amazon.in/dp/B0SAMSUNGS24",
                },
                # 4. Valid matching product with missing rating & availability -> must be kept with null fields
                {
                    "title": "OPPO A78 5G (Glowing Black, 8GB RAM, 128GB Storage)",
                    "price": "₹15,999",
                    "url": "https://www.amazon.in/dp/B0OPPOA78",
                },
            ],
            "https://www.flipkart.com/search?q=oppo+a78": [
                # Only an irrelevant product -> Flipkart must fail honestly rather than polluting report
                {
                    "title": "OPPO A58 4G",
                    "price": "₹13,999",
                    "url": "https://www.flipkart.com/oppo-a58-4g/p/itm123",
                }
            ],
        }
    )
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orch
    try:
        resp = client.post(
            "/api/cross-website/compare",
            json={
                "objective": "Compare OPPO A78 prices across Amazon and Flipkart",
                "urls": [
                    "https://www.amazon.in/s?k=oppo+a78",
                    "https://www.flipkart.com/search?q=oppo+a78",
                ],
                "fields": ["price", "rating", "availability", "url"],
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "partial_success"
        site_map = {s["websiteLabel"]: s for s in body["report"]["siteResults"]}

        # Amazon keeps only the 1 valid matching product with individual product URL
        amazon_recs = site_map["amazon.in"]["records"]
        assert len(amazon_recs) == 1
        assert amazon_recs[0]["originalValues"]["title"] == "OPPO A78 5G (Glowing Black, 8GB RAM, 128GB Storage)"
        assert amazon_recs[0]["recordUrl"] == "https://www.amazon.in/dp/B0OPPOA78"
        assert amazon_recs[0]["normalizedValues"]["price"] == "₹15,999"
        # Missing rating & availability remain null (never fabricated)
        assert amazon_recs[0]["normalizedValues"]["rating"] is None
        assert amazon_recs[0]["normalizedValues"]["availability"] is None

        # Flipkart excluded the irrelevant OPPO A58 product and failed/not_found honestly
        assert site_map["flipkart.com"]["status"] in ("not_found", "failed")
        assert site_map["flipkart.com"]["records"] == []
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_cross_website_normalize_preserves_availability_and_rejects_homepage_fallback() -> None:
    rec = normalize_record_fields(
        {
            "title": "OPPO A78 5G (Glowing Blue, 128 GB)",
            "price": "16499",
            "currency": "INR",
            "rating": "4.4 stars",
            "availability": "In Stock",
            "url": "https://www.croma.com/",
        },
        website_url="https://www.croma.com/",
        requested_fields=["price", "rating", "availability", "url"],
    )
    assert rec.record_url is None
    assert rec.normalized_values["url"] is None
    assert rec.normalized_values["price"] == "₹16,499"
    assert rec.normalized_values["rating"] == "4.4 / 5"
    assert rec.normalized_values["availability"] == "In Stock"


def test_cross_website_resolves_known_names_deduplicates_and_rejects_unknown_names(
    client: TestClient,
) -> None:
    # 1. Known website names without URLs resolve to official URLs
    resolved = validate_cross_website_urls(["Flipkart", "Amazon", "Nykaa"])
    assert resolved == [
        "https://www.flipkart.com/",
        "https://www.amazon.in/",
        "https://www.nykaa.com/",
    ]

    # 2. Mixed name + URL + www/non-www deduplicate cleanly
    mixed = validate_cross_website_urls(
        ["Flipkart", "https://www.flipkart.com/", "https://flipkart.com", "Amazon"]
    )
    assert mixed == [
        "https://www.flipkart.com/",
        "https://www.amazon.in/",
    ]

    # 3. Duplicate name + URL leaving only 1 distinct website is rejected
    try:
        validate_cross_website_urls(["Flipkart", "https://www.flipkart.com/"])
        assert False, "Expected ValueError when only 1 distinct website remains"
    except ValueError as exc:
        assert "at least 2" in str(exc).lower()

    # 4. Unknown website name asks user for URL instead of guessing
    try:
        validate_cross_website_urls(["Flipkart", "UnknownLocalShop"])
        assert False, "Expected ValueError for unknown website name"
    except ValueError as exc:
        msg = str(exc).lower()
        assert "unknown website" in msg
        assert "full url" in msg

    # 5. API endpoint returns 422 asking user for URL on unknown website name
    resp = client.post(
        "/api/cross-website/compare",
        json={
            "objective": "Compare OPPO A78 prices",
            "urls": ["Flipkart", "UnknownLocalShop"],
        },
    )
    assert resp.status_code == 422
    assert "full url" in resp.json()["detail"].lower()

    # 6. API endpoint accepts known website names without URLs
    orch = _make_fake_orchestrator(
        {
            "https://www.flipkart.com/": [
                {
                    "title": "OPPO A78 5G (Black, 128 GB)",
                    "price": "₹17,499",
                    "url": "https://www.flipkart.com/oppo-a78-5g/p/itm1",
                }
            ],
            "https://www.amazon.in/": [
                {
                    "title": "OPPO A78 5G (Black, 128 GB)",
                    "price": "₹15,999",
                    "url": "https://www.amazon.in/dp/B0OPPOA78",
                }
            ],
        }
    )
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orch
    try:
        ok_resp = client.post(
            "/api/cross-website/compare",
            json={
                "objective": "Compare OPPO A78 prices",
                "urls": ["Flipkart", "Amazon"],
            },
        )
        assert ok_resp.status_code == 200, ok_resp.text
        body = ok_resp.json()
        assert body["status"] == "completed"
        assert body["report"]["urls"] == [
            "https://www.flipkart.com/",
            "https://www.amazon.in/",
        ]
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_cross_website_rejects_generic_category_brand_links_and_non_numeric_prices() -> None:
    # Generic, brand, category, and search URLs must NOT be treated as product pages
    assert not is_individual_product_url("https://www.amazon.in/")
    assert not is_individual_product_url("https://www.amazon.in/s?k=iphone+15")
    assert not is_individual_product_url("https://www.flipkart.com/search?q=iphone+15")
    assert not is_individual_product_url("https://www.croma.com/apple")
    assert not is_individual_product_url("https://www.croma.com/brand/apple")
    assert not is_individual_product_url("https://www.flipkart.com/category/mobiles")

    # Real individual product URLs must be accepted
    assert is_individual_product_url("https://www.amazon.in/dp/B0CHX2F5QT")
    assert is_individual_product_url("https://www.flipkart.com/apple-iphone-15-black-128-gb/p/itm6ac")
    assert is_individual_product_url("https://www.croma.com/apple-iphone-15-128gb-black/p/300652")

    # Search query derivation strips site names & comparison verbs
    assert (
        build_cross_website_search_query(
            "Compare Apple iPhone 15 128GB prices across Amazon, Flipkart and Croma",
            urls=["https://www.amazon.in/", "https://www.flipkart.com/", "https://www.croma.com/"],
        )
        == "Apple iPhone 15 128GB"
    )

    # Non-numeric / placeholder prices must validate to None (null), never fabricated
    assert normalize_price_value("Coming Soon") is None
    assert normalize_price_value("Out of Stock") is None
    assert normalize_price_value("₹0") is None
    assert normalize_price_value("Free") is None
    assert normalize_price_value("₹69,900") == "₹69,900"


def test_cross_website_three_site_comparison_with_missing_price_and_site_grouping(
    client: TestClient,
) -> None:
    orch = _make_fake_orchestrator(
        {
            "https://www.amazon.in/": [
                {
                    "title": "Apple iPhone 15 (128 GB) - Black",
                    "price": "₹69,900",
                    "rating": "4.5 out of 5 stars",
                    "availability": "In Stock",
                    "url": "https://www.amazon.in/dp/B0CHX2F5QT",
                }
            ],
            "https://www.flipkart.com/": [
                {
                    "title": "Apple iPhone 15 (Black, 128 GB)",
                    "price": "Currently unavailable",
                    "rating": "4.6",
                    "availability": "Out of Stock",
                    "url": "https://www.flipkart.com/apple-iphone-15-black-128-gb/p/itm6ac",
                }
            ],
            "https://www.croma.com/": [
                {
                    "title": "Apple iPhone 15 (128GB, Black)",
                    "price": "₹71,490",
                    "rating": "4.4 / 5",
                    "availability": "In Stock",
                    "url": "https://www.croma.com/apple-iphone-15-128gb-black/p/300652",
                }
            ],
        }
    )
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orch
    try:
        resp = client.post(
            "/api/cross-website/compare",
            json={
                "objective": "Compare Apple iPhone 15 128GB prices across Amazon, Flipkart and Croma",
                "urls": ["Amazon", "Flipkart", "Croma"],
                "fields": ["price", "rating", "availability", "url"],
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed"
        rep = body["report"]
        assert len(rep["siteResults"]) == 3

        site_map = {s["websiteLabel"]: s for s in rep["siteResults"]}
        assert site_map["amazon.in"]["records"][0]["normalizedValues"]["price"] == "₹69,900"
        assert site_map["amazon.in"]["records"][0]["recordUrl"] == "https://www.amazon.in/dp/B0CHX2F5QT"

        # Flipkart non-numeric price must be stored as null and reported in missingValues
        assert site_map["flipkart.com"]["records"][0]["normalizedValues"]["price"] is None
        assert any(
            m["websiteLabel"] == "flipkart.com" and m["field"] == "price"
            for m in rep["missingValues"]
        )

        assert site_map["croma.com"]["records"][0]["normalizedValues"]["price"] == "₹71,490"
        assert site_map["croma.com"]["records"][0]["recordUrl"] == "https://www.croma.com/apple-iphone-15-128gb-black/p/300652"
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_cross_website_mocked_dom_price_extraction_flipkart_amazon_croma() -> None:
    import asyncio

    def _make_pdp_page(pdp_url: str, title_txt: str, dom_map: Dict[str, Dict[str, Any]]):
        class _FakeLoc:
            def __init__(self, spec: Optional[Dict[str, Any]]) -> None:
                self._spec = spec

            @property
            def first(self) -> "_FakeLoc":
                return self

            async def count(self) -> int:
                return 1 if self._spec is not None else 0

            async def inner_text(self) -> str:
                return (self._spec or {}).get("inner_text", "")

            async def text_content(self) -> str:
                return (self._spec or {}).get("text_content", "")

            async def get_attribute(self, name: str) -> Optional[str]:
                return (self._spec or {}).get(name)

        class _FakePDPPage:
            url = pdp_url

            def is_closed(self) -> bool:
                return False

            async def title(self) -> str:
                return title_txt

            async def evaluate(self, _script: str) -> Any:
                return ""

            def locator(self, selector: str) -> _FakeLoc:
                return _FakeLoc(dom_map.get(selector))

        return _FakePDPPage()

    # 1. Flipkart live-verified selector div.v1zwn21n.v1zwn20._1psv1zeb9._1psv1ze0
    fk_engine = PlaywrightBrowserEngine(headless=True)
    fk_page = _make_pdp_page(
        "https://www.flipkart.com/apple-iphone-15-black-128-gb/p/itm3234701b0863a",
        "Apple iPhone 15 (Black, 128 GB)",
        {
            "h1": {"inner_text": "Apple iPhone 15 (Black, 128 GB)"},
            "div.v1zwn21n.v1zwn20._1psv1zeb9._1psv1ze0": {"inner_text": "₹69,999"},
        },
    )
    fk_engine._sessions["s-fk"] = SimpleNamespace(  # type: ignore[assignment]
        session_id="s-fk", status="active", page=fk_page, context=SimpleNamespace()
    )
    fk_res = asyncio.run(
        fk_engine._cross_website_search_and_extract_impl(
            "s-fk",
            site_url="https://www.flipkart.com/",
            search_query="Apple iPhone 15 128GB",
            keywords=["apple", "iphone", "15", "128gb"],
        )
    )
    assert fk_res.records[0]["title"] == "Apple iPhone 15 (Black, 128 GB)"
    assert fk_res.records[0]["price"] == "₹69,999"
    assert normalize_price_value(fk_res.records[0]["price"]) == "₹69,999"

    # 2. Amazon hidden .a-offscreen (inner_text="" but text_content="₹69,900.00")
    amz_engine = PlaywrightBrowserEngine(headless=True)
    amz_page = _make_pdp_page(
        "https://www.amazon.in/Apple-iPhone-15-128-GB/dp/B0CHX2F5QT",
        "Apple iPhone 15 (128 GB) - Black",
        {
            "#productTitle": {"inner_text": "Apple iPhone 15 (128 GB) - Black"},
            "#corePriceDisplay_desktop_feature_div .a-price.priceToPay .a-offscreen": {
                "inner_text": "",
                "text_content": "₹69,900.00",
            },
            "#availability span": {"inner_text": "In stock"},
        },
    )
    amz_engine._sessions["s-amz"] = SimpleNamespace(  # type: ignore[assignment]
        session_id="s-amz", status="active", page=amz_page, context=SimpleNamespace()
    )
    amz_res = asyncio.run(
        amz_engine._cross_website_search_and_extract_impl(
            "s-amz",
            site_url="https://www.amazon.in/",
            search_query="Apple iPhone 15 128GB",
            keywords=["apple", "iphone", "15", "128gb"],
        )
    )
    assert amz_res.records[0]["price"] == "₹69,900.00"
    assert normalize_price_value(amz_res.records[0]["price"]) == "₹69,900"

    # 3. Croma span#pdp-product-price & missing price -> null
    cro_engine = PlaywrightBrowserEngine(headless=True)
    cro_page = _make_pdp_page(
        "https://www.croma.com/apple-iphone-15-128gb-black/p/300652",
        "Apple iPhone 15 (128GB, Black)",
        {
            "h1.pd-title": {"inner_text": "Apple iPhone 15 (128GB, Black)"},
            "span#pdp-product-price": {"inner_text": "₹71,490"},
        },
    )
    cro_engine._sessions["s-cro"] = SimpleNamespace(  # type: ignore[assignment]
        session_id="s-cro", status="active", page=cro_page, context=SimpleNamespace()
    )
    cro_res = asyncio.run(
        cro_engine._cross_website_search_and_extract_impl(
            "s-cro",
            site_url="https://www.croma.com/",
            search_query="Apple iPhone 15 128GB",
            keywords=["apple", "iphone", "15", "128gb"],
        )
    )
    assert cro_res.records[0]["price"] == "₹71,490"

    # Missing price returns None (never fabricated)
    cro_page_no_price = _make_pdp_page(
        "https://www.croma.com/apple-iphone-15-128gb-black/p/300652",
        "Apple iPhone 15 (128GB, Black)",
        {"h1.pd-title": {"inner_text": "Apple iPhone 15 (128GB, Black)"}},
    )
    cro_engine._sessions["s-cro"].page = cro_page_no_price  # type: ignore[attr-defined]
    no_price_res = asyncio.run(
        cro_engine._cross_website_search_and_extract_impl(
            "s-cro",
            site_url="https://www.croma.com/",
            search_query="Apple iPhone 15 128GB",
            keywords=["apple", "iphone", "15", "128gb"],
        )
    )
    assert no_price_res.records[0]["price"] is None


def test_cross_website_e2e_rejects_generic_links_and_selects_only_matching_product() -> None:
    import asyncio

    engine = PlaywrightBrowserEngine(headless=True)
    navigated_urls: List[str] = []

    class _FakeLoc:
        def __init__(self, text: str = "", href: str = "") -> None:
            self._text = text
            self._href = href

        @property
        def first(self) -> "_FakeLoc":
            return self

        async def count(self) -> int:
            return 1 if self._text else 0

        async def is_visible(self) -> bool:
            return False

        async def inner_text(self) -> str:
            return self._text

        async def get_attribute(self, name: str) -> Optional[str]:
            return self._href if name == "href" else None

    class _FakeSearchAndPDPPage:
        def __init__(self) -> None:
            self.url = "https://www.flipkart.com/search?q=Apple+iPhone+15+128GB"

        def is_closed(self) -> bool:
            return False

        async def title(self) -> str:
            return "Apple iPhone 15 (Black, 128 GB)"

        async def evaluate(self, script: str) -> Any:
            if "querySelectorAll" in script:
                return [
                    {"href": "https://www.flipkart.com/apple", "text": "Apple Store"},
                    {"href": "https://www.flipkart.com/category/mobiles", "text": "Mobiles"},
                    {"href": "https://www.flipkart.com/search?q=Apple+iPhone+15+128GB", "text": "Apple iPhone 15 128GB"},
                    {
                        "href": "https://www.flipkart.com/apple-iphone-16-pro-128-gb/p/itm999?q=Apple+iPhone+15+128GB",
                        "text": "Apple iPhone 16 Pro (128 GB) 15.49 cm display",
                    },
                    {
                        "href": "https://www.flipkart.com/apple-iphone-15-black-128-gb/p/itm3234701b0863a?q=Apple+iPhone+15+128GB",
                        "text": "Apple iPhone 15 (Black, 128 GB)",
                    },
                ]
            return ""

        def locator(self, selector: str) -> _FakeLoc:
            if "apple-iphone-15-black-128-gb" in selector:
                return _FakeLoc(
                    "Apple iPhone 15 (Black, 128 GB)",
                    href="https://www.flipkart.com/apple-iphone-15-black-128-gb/p/itm3234701b0863a",
                )
            if selector == "h1":
                return _FakeLoc("Apple iPhone 15 (Black, 128 GB)")
            if selector == "div.v1zwn21n.v1zwn20._1psv1zeb9._1psv1ze0":
                return _FakeLoc("₹69,999")
            return _FakeLoc("")

    page = _FakeSearchAndPDPPage()

    async def _fake_exec(session_id: str, step: PlannedStep, **_kwargs: Any) -> Any:
        navigated_urls.append(step.target_description)
        page.url = step.target_description
        return SimpleNamespace(status="completed", error_message=None)

    engine._execute_step_impl = _fake_exec  # type: ignore[method-assign]
    engine._sessions["s-e2e"] = SimpleNamespace(  # type: ignore[assignment]
        session_id="s-e2e", status="active", page=page, context=SimpleNamespace()
    )

    res = asyncio.run(
        engine._cross_website_search_and_extract_impl(
            "s-e2e",
            site_url="https://www.flipkart.com/",
            search_query="Apple iPhone 15 128GB",
            keywords=["apple", "iphone", "15", "128gb"],
        )
    )
    assert len(navigated_urls) >= 1
    assert "apple-iphone-15-black-128-gb/p/itm3234701b0863a" in navigated_urls[-1]
    assert res.records[0]["title"] == "Apple iPhone 15 (Black, 128 GB)"
    assert res.records[0]["price"] == "₹69,999"


def test_cross_website_outdated_flipkart_selector_fallback_and_exact_black_variant() -> None:
    import asyncio
    from app.services.cross_website import record_matches_product_keywords, score_product_candidate

    # 1. Exact variant matching: Black 128GB rejects Blue and ranks standard 15 above 15 Plus
    kws = ["apple", "iphone", "15", "128gb", "black"]
    assert not record_matches_product_keywords(
        {"title": "Apple iPhone 15 (Blue, 128 GB)", "url": "https://www.flipkart.com/apple-iphone-15-blue-128-gb/p/itm2"},
        kws,
    )
    assert record_matches_product_keywords(
        {"title": "Apple iPhone 15 (Black, 128 GB)", "url": "https://www.flipkart.com/apple-iphone-15-black-128-gb/p/itm1"},
        kws,
    )
    assert score_product_candidate(
        "Apple iPhone 15 (Black, 128 GB)",
        "https://www.flipkart.com/apple-iphone-15-black-128-gb/p/itm1",
        kws,
    ) > score_product_candidate(
        "Apple iPhone 15 Plus (Black, 128 GB)",
        "https://www.flipkart.com/apple-iphone-15-plus-black-128-gb/p/itm3",
        kws,
    )

    # 2. _resolve_locator fallback when outdated 'div[data-id] a._1fQZEK, div[data-id] a.CGtC98' is missing
    engine = PlaywrightBrowserEngine(headless=True)
    recovery_trace: List[str] = []

    class _FakeFallbackLoc:
        def __init__(self, count_val: int, href: str = "") -> None:
            self._count = count_val
            self._href = href

        @property
        def first(self) -> "_FakeFallbackLoc":
            return self

        async def count(self) -> int:
            return self._count

        async def is_visible(self) -> bool:
            return self._count > 0

        async def get_attribute(self, name: str) -> Optional[str]:
            return self._href if name == "href" else None

    class _FakePage:
        url = "https://www.flipkart.com/search?q=Apple+iPhone+15+128GB+Black"

        async def title(self) -> str:
            return "Apple iPhone 15 128GB Black - Flipkart"

        async def content(self) -> str:
            return "<html><body><div>Apple iPhone 15 (Black, 128 GB)</div></body></html>"

        async def wait_for_load_state(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def evaluate(self, script: str, *args: Any, **kwargs: Any) -> Any:
            if "captcha" in (script or "").lower() or "robot" in (script or "").lower() or "innertext" in (script or "").lower() and "buttons" not in (script or "").lower():
                return ""
            return {"buttons": [], "inputs": [], "headings": [], "links": [], "url": self.url, "title": "Search"}

        def get_by_role(self, *args: Any, **kwargs: Any) -> _FakeFallbackLoc:
            return _FakeFallbackLoc(0)

        def get_by_label(self, *args: Any, **kwargs: Any) -> _FakeFallbackLoc:
            return _FakeFallbackLoc(0)

        def get_by_text(self, *args: Any, **kwargs: Any) -> _FakeFallbackLoc:
            return _FakeFallbackLoc(0)

        def locator(self, selector: str) -> _FakeFallbackLoc:
            if selector == "div[data-id] a[href*='/p/']":
                return _FakeFallbackLoc(1, "/apple-iphone-15-black-128-gb/p/itm3234701b0863a")
            return _FakeFallbackLoc(0)

    resolved = asyncio.run(
        engine._resolve_locator(
            _FakePage(),  # type: ignore[arg-type]
            "div[data-id] a._1fQZEK, div[data-id] a.CGtC98",
            action_type="click",
            recovery_trace=recovery_trace,
        )
    )
    assert asyncio.run(resolved.count()) == 1
    assert any("Fallback product-link recovery" in r for r in recovery_trace)


def test_cross_website_preserves_completed_not_found_blocked_and_lowest_observed_price(
    client: TestClient,
) -> None:
    orch = _make_fake_orchestrator(
        {
            "https://www.flipkart.com/": [
                {
                    "title": "Apple iPhone 15 (Black, 128 GB)",
                    "price": "₹69,999",
                    "url": "https://www.flipkart.com/apple-iphone-15-black-128-gb/p/itm3234701b0863a",
                }
            ],
            "https://www.amazon.in/": BrowserActionError(
                "No matching individual product page found for 'Apple iPhone 15 128GB Black' on amazon.in."
            ),
            "https://www.croma.com/": BrowserActionError(
                "Access restricted / blocked by retailer ('https://www.croma.com/' returned HTTP 403)"
            ),
        }
    )
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orch
    try:
        resp = client.post(
            "/api/cross-website/compare",
            json={
                "objective": "Compare Apple iPhone 15 128GB Black across Flipkart, Amazon and Croma",
                "urls": ["Flipkart", "Amazon", "Croma"],
                "fields": ["price", "rating", "availability", "url"],
            },
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "partial_success"
        rep = body["report"]
        assert rep["outcome"] == "partial_success"

        site_map = {s["websiteLabel"]: s for s in rep["siteResults"]}
        assert site_map["flipkart.com"]["status"] == "completed"
        assert site_map["flipkart.com"]["records"][0]["normalizedValues"]["price"] == "₹69,999"

        assert site_map["amazon.in"]["status"] == "not_found"
        assert site_map["amazon.in"]["records"] == []

        assert site_map["croma.com"]["status"] == "blocked"
        assert site_map["croma.com"]["records"] == []

        # Missing values reported for Flipkart's unavailable rating & availability
        missing_fields = {(m["websiteLabel"], m["field"]) for m in rep["missingValues"]}
        assert ("flipkart.com", "rating") in missing_fields
        assert ("flipkart.com", "availability") in missing_fields

        # Single valid price -> lowest observed price, NOT confirmed cheapest overall
        lowest = rep["lowestPrice"]
        assert lowest is not None
        assert lowest["websiteLabel"] == "flipkart.com"
        assert lowest["price"] == "₹69,999"
        assert lowest["validPriceCount"] == 1
        assert lowest["isConfirmedCheapestOverall"] is False
        assert "lowest observed price" in lowest["label"].lower()
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_fresh_natural_language_comparison_and_replay_both_use_dedicated_cross_website_engine(
    client: TestClient,
) -> None:
    orch = _make_fake_orchestrator(
        {
            "https://www.flipkart.com/": [
                {
                    "title": "Apple iPhone 15 (Black, 128 GB)",
                    "price": "₹69,999",
                    "url": "https://www.flipkart.com/apple-iphone-15-black-128-gb/p/itm3234701b0863a",
                }
            ],
            "https://www.amazon.in/": BrowserActionError(
                "No matching individual product page found for 'Apple iPhone 15 128GB Black' on amazon.in."
            ),
            "https://www.croma.com/": BrowserActionError(
                "Access restricted / blocked by retailer ('https://www.croma.com/' returned HTTP 403)"
            ),
        }
    )

    # Ensure Bing or generic sequential run_task steps are NEVER used
    orig_execute = orch.browser_engine.execute_step

    async def _guarded_execute(session_id: str, step: PlannedStep, **kwargs: Any):
        if "bing.com" in (step.target_description or "").lower():
            raise AssertionError("Bing must NEVER be used in Cross-Website mode")
        return await orig_execute(session_id, step, **kwargs)

    orch.browser_engine.execute_step = _guarded_execute  # type: ignore[method-assign]

    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orch
    try:
        # 1. Fresh natural-language task via POST /api/tasks -> POST /api/tasks/{id}/run
        create_resp = client.post(
            "/api/tasks",
            json={
                "prompt": "Compare Apple iPhone 15 128GB Black across Flipkart, Amazon and Croma",
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        created = create_resp.json()
        assert created["mode"] == "cross_website"
        assert created["status"] == "queued"

        run_resp = client.post(f"/api/tasks/{created['id']}/run")
        assert run_resp.status_code == 200, run_resp.text
        ran = run_resp.json()
        assert ran["mode"] == "cross_website"
        assert ran["status"] == "partial_success"

        cw_detail = client.get(f"/api/cross-website/tasks/{created['id']}")
        assert cw_detail.status_code == 200, cw_detail.text
        site_map = {s["websiteLabel"]: s for s in cw_detail.json()["report"]["siteResults"]}
        assert site_map["flipkart.com"]["status"] == "completed"
        assert site_map["amazon.in"]["status"] == "not_found"
        assert site_map["croma.com"]["status"] == "blocked"

        # 2. Replay the task -> must also use dedicated Cross-Website path without AI planner or Bing
        def _forbid_planner(*_a: Any, **_kw: Any) -> Any:
            raise AssertionError("AI planner must not be called on replay")

        orch.ai_router.generate_plan = _forbid_planner  # type: ignore[method-assign]
        replay_resp = client.post(f"/api/tasks/{created['id']}/replay")
        assert replay_resp.status_code == 200, replay_resp.text
        replayed = replay_resp.json()
        assert replayed["status"] == "partial_success"
        assert replayed["task"]["mode"] == "cross_website"

        # 3. Re-run with AI (POST /api/tasks with mode='cross_website') must NOT return 422
        rerun_resp = client.post(
            "/api/tasks",
            json={
                "prompt": created["prompt"],
                "mode": created["mode"],
            },
        )
        assert rerun_resp.status_code == 201, rerun_resp.text
        assert rerun_resp.json()["mode"] == "cross_website"

        # 4. Invalid execution mode still fails validation with 422
        invalid_resp = client.post(
            "/api/tasks",
            json={"prompt": "Open example.com", "mode": "invalid_mode"},
        )
        assert invalid_resp.status_code == 422
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_cross_website_dedicated_engine_does_not_hang_in_planning_on_slow_ai_planner(
    client: TestClient,
) -> None:
    class _ForbidPlanner:
        async def generate_plan(self, _prompt: str) -> TaskExecutionPlan:
            raise AssertionError("AI planner must not block dedicated Cross-Website engine")

    class _DedicatedBrowserEngine:
        def __init__(self) -> None:
            self._sessions: Dict[str, str] = {}
            self._counter = 0

        async def create_session(
            self,
            headless: bool = True,
            label: str = "",
            engine: str = "chromium",
            block_heavy_resources: bool = False,
        ):
            self._counter += 1
            sid = f"sess-ded-{self._counter}"
            self._sessions[sid] = ""
            return SimpleNamespace(id=sid, status="active")

        async def close_session(self, session_id: str) -> None:
            return None

        async def execute_step(self, session_id: str, step: PlannedStep, **_kwargs: Any):
            if step.action_type == "navigate":
                self._sessions[session_id] = step.target_description
            return SimpleNamespace(status="completed", current_url=step.target_description)

        async def cross_website_search_and_extract(
            self,
            session_id: str,
            *,
            site_url: str,
            search_query: str,
            keywords: List[str],
        ) -> StructuredExtractionResult:
            if "flipkart." in site_url:
                return StructuredExtractionResult(
                    type="product",
                    records=[
                        {
                            "title": "OnePlus 12 (Silky Black, 256 GB)",
                            "price": "₹64,999",
                            "url": "https://www.flipkart.com/oneplus-12-silky-black-256-gb/p/itm123",
                        }
                    ],
                    total_extracted=1,
                )
            if "amazon." in site_url:
                raise BrowserActionError(
                    "No matching individual product page found for 'OnePlus 12 256GB Silky Black' on amazon.in."
                )
            raise BrowserActionError(
                "Access restricted / blocked by retailer ('https://www.croma.com/' returned HTTP 403)"
            )

    orch = TaskOrchestrator(
        ai_router=_ForbidPlanner(),  # type: ignore[arg-type]
        browser_engine=_DedicatedBrowserEngine(),  # type: ignore[arg-type]
    )
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orch
    try:
        c_resp = client.post(
            "/api/tasks",
            json={
                "prompt": "Compare OnePlus 12 (256GB, Silky Black) across Flipkart, Amazon India and Croma",
            },
        )
        assert c_resp.status_code == 201, c_resp.text
        tid = c_resp.json()["id"]

        r_resp = client.post(f"/api/tasks/{tid}/run")
        assert r_resp.status_code == 200, r_resp.text
        ran = r_resp.json()
        assert ran["status"] == "partial_success"
        assert ran["plan"]["provider"] == "deterministic"
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_cross_website_extracts_clean_subject_from_multipara_prompt_and_preserves_history(
    client: TestClient,
) -> None:
    from app.services.cross_website import (
        detect_cross_website_intent,
        extract_clean_comparison_subject,
    )

    full_prompt = (
        "Compare Samsung Galaxy S24 (256GB, Onyx Black) across Flipkart, Amazon India and Croma.\n\n"
        "Extract exact product name, selling price, MRP, rating, availability and individual product URL.\n\n"
        "Rules:\n"
        "- Match only Samsung Galaxy S24, 256GB, Onyx Black.\n"
        "- Use dedicated Cross-Website execution.\n"
        "- Do not use Bing or Google.\n"
        "- Report NOT FOUND or BLOCKED honestly.\n"
        "- Never invent missing prices."
    )

    detected = detect_cross_website_intent(full_prompt)
    assert detected is not None
    clean_obj, urls = detected
    assert clean_obj == "Samsung Galaxy S24 256GB Onyx Black"
    assert urls == [
        "https://www.flipkart.com/",
        "https://www.amazon.in/",
        "https://www.croma.com/",
    ]
    assert (
        build_cross_website_search_query(clean_obj, urls=urls)
        == "Samsung Galaxy S24 256GB Onyx Black"
    )
    assert (
        extract_clean_comparison_subject(full_prompt, urls=urls)
        == "Samsung Galaxy S24 256GB Onyx Black"
    )

    received_queries: Dict[str, str] = {}

    class _RecordingDedicatedBrowserEngine:
        def __init__(self) -> None:
            self._sessions: Dict[str, str] = {}
            self._counter = 0

        async def create_session(
            self,
            headless: bool = True,
            label: str = "",
            engine: str = "chromium",
            block_heavy_resources: bool = False,
        ):
            self._counter += 1
            sid = f"sess-rec-{self._counter}"
            self._sessions[sid] = ""
            return SimpleNamespace(id=sid, status="active")

        async def close_session(self, session_id: str) -> None:
            return None

        async def execute_step(self, session_id: str, step: PlannedStep, **_kwargs: Any):
            if step.action_type == "navigate":
                self._sessions[session_id] = step.target_description
            return SimpleNamespace(status="completed", current_url=step.target_description)

        async def cross_website_search_and_extract(
            self,
            session_id: str,
            *,
            site_url: str,
            search_query: str,
            keywords: List[str],
        ) -> StructuredExtractionResult:
            received_queries[site_url] = search_query
            if "flipkart." in site_url:
                return StructuredExtractionResult(
                    type="product",
                    records=[
                        {
                            "title": "Samsung Galaxy S24 5G (Onyx Black, 256 GB)",
                            "price": "₹74,999",
                            "url": "https://www.flipkart.com/samsung-galaxy-s24-5g-onyx-black-256-gb/p/itm1",
                        }
                    ],
                    total_extracted=1,
                )
            if "amazon." in site_url:
                return StructuredExtractionResult(
                    type="product",
                    records=[
                        {
                            "title": "Samsung Galaxy S24 5G AI Smartphone (Onyx Black, 8GB, 256GB Storage)",
                            "price": "₹72,999",
                            "url": "https://www.amazon.in/dp/B0CS5Z1234",
                        }
                    ],
                    total_extracted=1,
                )
            raise BrowserActionError(
                "Access restricted / blocked by retailer ('https://www.croma.com/' returned HTTP 403)"
            )

    orch = TaskOrchestrator(
        ai_router=SimpleNamespace(),  # type: ignore[arg-type]
        browser_engine=_RecordingDedicatedBrowserEngine(),  # type: ignore[arg-type]
    )
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orch
    try:
        c_resp = client.post("/api/tasks", json={"prompt": full_prompt})
        assert c_resp.status_code == 201, c_resp.text
        created = c_resp.json()
        # Original prompt preserved unchanged in task history
        assert created["prompt"] == full_prompt
        assert created["mode"] == "cross_website"

        r_resp = client.post(f"/api/tasks/{created['id']}/run")
        assert r_resp.status_code == 200, r_resp.text
        ran = r_resp.json()
        assert ran["prompt"] == full_prompt
        assert ran["status"] == "partial_success"

        # Flipkart, Amazon, and Croma all received only the clean product query
        assert received_queries == {
            "https://www.flipkart.com/": "Samsung Galaxy S24 256GB Onyx Black",
            "https://www.amazon.in/": "Samsung Galaxy S24 256GB Onyx Black",
            "https://www.croma.com/": "Samsung Galaxy S24 256GB Onyx Black",
        }

        cw_detail = client.get(f"/api/cross-website/tasks/{created['id']}")
        assert cw_detail.status_code == 200
        site_map = {s["websiteLabel"]: s for s in cw_detail.json()["report"]["siteResults"]}
        assert site_map["flipkart.com"]["status"] == "completed"
        assert site_map["amazon.in"]["status"] == "completed"
        assert site_map["croma.com"]["status"] == "blocked"
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_cross_website_s24_rejects_s24_plus_ultra_fe_and_normalizes_rating_mrp_nulls() -> None:
    from app.services.cross_website import record_matches_product_keywords

    kws = ["samsung", "galaxy", "s24", "256gb", "onyx", "black"]

    # 1. Exact model matching: S24 must NEVER match S24+, S24 Ultra, or S24 FE
    assert not record_matches_product_keywords(
        {
            "title": "Samsung Galaxy S24+ 5G (Onyx Black, 256 GB)",
            "url": "https://www.flipkart.com/samsung-galaxy-s24-plus-5g-onyx-black-256-gb/p/itm1",
        },
        kws,
    )
    assert not record_matches_product_keywords(
        {
            "title": "Samsung Galaxy S24+ (Onyx Black, 256 GB)",
            "url": "https://www.flipkart.com/samsung-galaxy-s24-5g-onyx-black-256-gb/p/itm2",
        },
        kws,
    )
    assert not record_matches_product_keywords(
        {
            "title": "Samsung Galaxy S24 Ultra (Onyx Black, 256 GB)",
            "url": "https://www.amazon.in/dp/B0ULTRA",
        },
        kws,
    )
    assert not record_matches_product_keywords(
        {
            "title": "Samsung Galaxy S24 FE (Onyx Black, 256 GB)",
            "url": "https://www.amazon.in/dp/B0FE",
        },
        kws,
    )
    assert record_matches_product_keywords(
        {
            "title": "Samsung Galaxy S24 5G (Onyx Black, 256 GB)",
            "url": "https://www.flipkart.com/samsung-galaxy-s24-5g-onyx-black-256-gb/p/itm3",
        },
        kws,
    )

    # 2. Rating normalization: "4.4 out of 5 stars" -> "4.4 / 5", NEVER "5 / 5"
    assert normalize_rating_value("4.4 out of 5 stars") == "4.4 / 5"
    assert normalize_rating_value("4.3 out of 5") == "4.3 / 5"

    # 3. Missing MRP, availability, rating remain null; present MRP is normalized
    rec_missing = normalize_record_fields(
        {
            "title": "Samsung Galaxy S24 5G (Onyx Black, 256 GB)",
            "price": "₹74,999",
            "url": "https://www.flipkart.com/samsung-galaxy-s24-5g-onyx-black-256-gb/p/itm3",
        },
        website_url="https://www.flipkart.com/",
        requested_fields=["price", "mrp", "rating", "availability", "url"],
    )
    assert rec_missing.normalized_values["mrp"] is None
    assert rec_missing.normalized_values["rating"] is None
    assert rec_missing.normalized_values["availability"] is None

    rec_present = normalize_record_fields(
        {
            "title": "Samsung Galaxy S24 5G AI Smartphone (Onyx Black, 8GB, 256GB Storage)",
            "price": "₹72,999.00",
            "mrp": "₹79,999.00",
            "rating": "4.4 out of 5 stars",
            "availability": "In stock",
            "url": "https://www.amazon.in/dp/B0CS5Z1234",
        },
        website_url="https://www.amazon.in/",
        requested_fields=["price", "mrp", "rating", "availability", "url"],
    )
    assert rec_present.normalized_values["price"] == "₹72,999"
    assert rec_present.normalized_values["mrp"] == "₹79,999"
    assert rec_present.normalized_values["rating"] == "4.4 / 5"
    assert rec_present.normalized_values["availability"] == "In stock"


def test_cross_website_one_record_comparison_counts_and_unavailable_retailers() -> None:
    from app.schemas.cross_website import CrossWebsiteSiteResult, NormalizedComparisonRecord
    from app.services.cross_website import (
        build_comparison_report,
        extract_product_keywords,
        record_matches_product_keywords,
        score_product_candidate,
    )

    flipkart_rec = NormalizedComparisonRecord(
        website_url="https://www.flipkart.com/",
        website_label="flipkart.com",
        record_url="https://www.flipkart.com/samsung-galaxy-s25-ultra-5g/p/itm9beb2f2beaa5e",
        original_values={"title": "Samsung Galaxy S25 Ultra 5G (Titanium Whitesilver, 256 GB)", "price": "₹91,499"},
        normalized_values={
            "title": "Samsung Galaxy S25 Ultra 5G (Titanium Whitesilver, 256 GB)",
            "price": "₹91,499",
            "mrp": None,
            "url": "https://www.flipkart.com/samsung-galaxy-s25-ultra-5g/p/itm9beb2f2beaa5e",
        },
    )
    report = build_comparison_report(
        task_id="task-test-counts",
        objective="Samsung Galaxy S25 Ultra 256GB",
        urls=["https://www.flipkart.com/", "https://www.amazon.in/", "https://www.croma.com/"],
        requested_fields=["title", "price", "mrp", "url"],
        site_results=[
            CrossWebsiteSiteResult(
                website_url="https://www.flipkart.com/",
                website_label="flipkart.com",
                status="completed",
                verification_passed=True,
                records=[flipkart_rec],
            ),
            CrossWebsiteSiteResult(
                website_url="https://www.amazon.in/",
                website_label="amazon.in",
                status="not_found",
                error_message="No matching individual product page found",
                verification_passed=False,
                records=[],
            ),
            CrossWebsiteSiteResult(
                website_url="https://www.croma.com/",
                website_label="croma.com",
                status="blocked",
                error_message="HTTP 403",
                verification_passed=False,
                records=[],
            ),
        ],
    )

    assert report.outcome == "partial_success"
    assert report.attempted_count == 3
    assert report.successful_count == 1
    assert report.blocked_count == 1
    assert report.failed_count == 1
    assert report.unavailable_retailers == ["amazon.in", "croma.com"]
    assert len(report.missing_values) > 0
    reasons = {(m.website_label, m.field, m.reason) for m in report.missing_values}
    assert ("flipkart.com", "mrp", "missing_field") in reasons
    assert ("amazon.in", "price", "retailer_unavailable") in reasons
    assert ("croma.com", "price", "retailer_blocked") in reasons
    assert report.lowest_price is not None
    assert report.lowest_price.is_confirmed_cheapest_overall is False
    assert report.lowest_price.valid_price_count == 1

    # Exact model matching for Samsung Galaxy S25 Ultra 256GB (Amazon card text with split h2 + title + img alt)
    kws = extract_product_keywords("Samsung Galaxy S25 Ultra 256GB")
    assert record_matches_product_keywords(
        {
            "title": "Samsung Galaxy S25 Ultra 5G AI Smartphone (Titanium Black, 12GB RAM, 256GB Storage), QHD+ Dynamic AMOLED 2X",
            "url": "https://www.amazon.in/Samsung-Smartphone-Titanium/dp/B0DSKNQW8F",
        },
        kws,
    )
    assert not record_matches_product_keywords(
        {
            "title": "Samsung Galaxy S25 Ultra 5G AI Smartphone (Titanium Jadegreen, 12GB RAM, 512GB Storage)",
            "url": "https://www.amazon.in/Samsung-Smartphone-Titanium/dp/B0DF6LZHWC",
        },
        kws,
    )
    assert not record_matches_product_keywords(
        {
            "title": "Samsung Galaxy S25 5G (256GB)",
            "url": "https://www.amazon.in/Samsung-Galaxy-S25/dp/B0TEST",
        },
        kws,
    )
    assert score_product_candidate(
        "Samsung Galaxy S25 Ultra 5G 256GB",
        "https://www.amazon.in/dp/B0DSKNQW8F",
        kws,
    ) > 0


def test_cross_website_orchestrator_handles_browser_action_error_without_name_error(
    client: TestClient,
    db_session: Session,
) -> None:
    """Ensure run_cross_website_task imports and catches BrowserActionError cleanly when a site fails navigation/filtering."""
    from types import SimpleNamespace
    from app.api.routes.tasks import get_task_orchestrator
    from app.main import app as fastapi_app
    from app.schemas.extraction import StructuredExtractionResult
    from app.services.browser_engine import BrowserActionError
    from app.services.task_orchestrator import TaskOrchestrator

    class _FakeMultiSiteBrowser:
        async def create_session(
            self,
            headless: bool = True,
            label: str = "",
            engine: str = "chromium",
            block_heavy_resources: bool = False,
        ):
            return SimpleNamespace(id=f"sess-{label}", status="active")

        async def close_session(self, session_id: str) -> None:
            return None

        async def execute_step(self, session_id: str, step: Any, **_kw: Any):
            if "amazon.in" in step.target_description:
                # Non-completed nav_res triggers `raise BrowserActionError(...)` in TaskOrchestrator
                return SimpleNamespace(
                    status="failed",
                    error_message="Navigation timed out on amazon.in",
                    current_url=step.target_description,
                )
            if "croma.com" in step.target_description:
                raise BrowserActionError("Access restricted / blocked by retailer ('https://www.croma.com/' returned HTTP 403)")
            return SimpleNamespace(status="completed", current_url=step.target_description)

        async def cross_website_search_and_extract(
            self,
            *,
            session_id: str,
            site_url: str,
            search_query: str,
            keywords: List[str],
        ) -> StructuredExtractionResult:
            return StructuredExtractionResult(
                type="product",
                records=[
                    {
                        "title": "Samsung Galaxy S25 Ultra 5G (Titanium Whitesilver, 256 GB)",
                        "price": "₹91,499",
                        "mrp": "₹1,29,999",
                        "rating": "4.6",
                        "availability": "In Stock",
                        "url": "https://www.flipkart.com/samsung-galaxy-s25-ultra-5g/p/itm9beb2f2beaa5e",
                    }
                ],
                total_extracted=1,
            )

    orch = TaskOrchestrator(
        ai_router=SimpleNamespace(),  # type: ignore[arg-type]
        browser_engine=_FakeMultiSiteBrowser(),  # type: ignore[arg-type]
    )
    fastapi_app.dependency_overrides[get_task_orchestrator] = lambda: orch
    try:
        res = client.post(
            "/api/cross-website/compare",
            json={
                "objective": "Samsung Galaxy S25 Ultra 256GB",
                "urls": ["https://www.flipkart.com/", "https://www.amazon.in/", "https://www.croma.com/"],
                "fields": ["title", "price", "mrp", "rating", "availability", "url"],
            },
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["status"] == "partial_success"
        rep = body["report"]
        assert rep["attemptedCount"] == 3
        assert rep["successfulCount"] == 1
        assert rep["blockedCount"] == 1
        assert rep["failedCount"] == 1
        by_site = {sr["websiteLabel"]: sr for sr in rep["siteResults"]}
        assert by_site["flipkart.com"]["status"] == "completed"
        assert by_site["amazon.in"]["status"] == "failed"
        assert "Navigation timed out" in (by_site["amazon.in"]["errorMessage"] or "")
        assert by_site["croma.com"]["status"] == "blocked"
        assert rep["lowestPrice"]["isConfirmedCheapestOverall"] is False
    finally:
        fastapi_app.dependency_overrides.pop(get_task_orchestrator, None)


def test_cross_website_flipkart_and_amazon_rating_review_discount_accuracy() -> None:
    from app.services.cross_website import (
        calculate_discount_percent,
        normalize_record_fields,
        normalize_review_count,
    )

    # 1. Amazon rating string '4.5 out of 5 stars 191' + placeholder 'There are 0 customer reviews.'
    amz = normalize_record_fields(
        {
            "title": "Samsung Galaxy S25 Ultra 5G AI Smartphone (Titanium JetBlack, 12GB RAM, 256GB Storage)",
            "price": "₹1,04,999.00",
            "mrp": "₹1,29,999",
            "rating": "4.5 out of 5 stars 191",
            "review_count": "There are 0 customer reviews.",
            "availability": "In stock",
            "url": "https://www.amazon.in/dp/B0DFVHBGDG",
        },
        website_url="https://www.amazon.in/",
        requested_fields=["price", "mrp", "discount", "rating", "review_count", "availability", "url"],
    )
    assert amz.normalized_values["price"] == "₹1,04,999"
    assert amz.normalized_values["mrp"] == "₹1,29,999"
    assert amz.normalized_values["rating"] == "4.5 / 5"
    assert amz.normalized_values["review_count"] == 191
    assert amz.normalized_values["discount"] == "19%"
    assert amz.normalized_values["availability"] == "In stock"
    assert amz.normalized_values["extraction_timestamp"]

    # 2. Flipkart ratings/reviews string & missing MRP -> discount remains None, never 0%
    fk = normalize_record_fields(
        {
            "title": "Samsung Galaxy S25 Ultra 5G (Titanium Whitesilver, 256 GB)",
            "price": "₹91,499",
            "rating": "4.6",
            "review_count": "1,234 Ratings & 56 Reviews",
            "url": "https://www.flipkart.com/samsung-galaxy-s25-ultra-5g/p/itm9beb2f2beaa5e",
        },
        website_url="https://www.flipkart.com/",
        requested_fields=["price", "mrp", "discount", "rating", "review_count", "availability", "url"],
    )
    assert fk.normalized_values["rating"] == "4.6 / 5"
    assert fk.normalized_values["review_count"] == 1234
    assert fk.normalized_values["mrp"] is None
    assert fk.normalized_values["discount"] is None
    assert fk.normalized_values["availability"] is None

    # 3. Missing values never become 0
    assert normalize_review_count(None, None) is None
    assert normalize_review_count("There are 0 customer reviews.", "4.2 out of 5 stars") is None
    assert calculate_discount_percent("₹91,499", None) is None
    assert calculate_discount_percent("₹1,00,000", "₹90,000") is None
